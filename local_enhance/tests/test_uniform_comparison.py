"""Uniform reference sweeps use the same physical problem as the verified terminal design."""
import re

import numpy as np
import pytest

from optimizer.cht.optimization import TransferredBackend
from optimizer.cht.solver import Cancelled
from optimizer.fv_backend import FVBackend, SolverDivergence
from optimizer.mma_driver import finalize, prechecks, run_problem1, run_problem2
from optimizer.openfoam_backend import OpenFOAMBackend
from optimizer.uniform_comparison import uniform_comparison
from optimizer.voxel_map import VoxelBackend

from .cad_fixtures import cad_backend
from .conftest import coarse_cfg


def final_record(ev):
    return {"T_max": ev.T_max, "V_dia_mm3": ev.V_dia * 1e9, "constraint_satisfied": True}


@pytest.mark.parametrize("mode,run", [("problem1", run_problem1), ("problem2", run_problem2)])
def test_new_summary_compares_the_post_snap_design_on_the_eligible_volume(mode, run, tmp_path):
    cfg = coarse_cfg()
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, mode)
    res = run(backend, cfg, pre)
    attempted = []
    summary = finalize(backend, cfg, res, tmp_path, comparison_progress=attempted.append)
    comparison, final = summary["uniform_comparison"], summary["verified_final"]
    assert comparison["version"] == 1 and comparison["status"] == "complete"
    assert re.fullmatch("[0-9a-f]{64}", comparison["physics_id"])
    assert "finite volume" in comparison["source"]
    assert comparison["eligible_volume_mm3"] == pytest.approx(backend.V_hs * 1e9)
    assert comparison["designs"][0]["mode"] == mode
    design = comparison["designs"][0]
    assert design["T_max_K"] == final["T_max"]
    assert design["constraint_satisfied"] == final["constraint_satisfied"]
    assert design["fraction"] == pytest.approx(final["V_dia_mm3"] / pre["V_hs_mm3"], abs=1e-14)
    if mode == "problem2":
        assert final["V_dia_mm3"] != pytest.approx(pre["V_budget_mm3"])
    fractions = [row["fraction"] for row in comparison["uniform"]]
    assert fractions == sorted(set(fractions))
    assert all(v in fractions for v in np.linspace(0., cfg.v_max, 6))
    assert 0 not in attempted and cfg.v_max not in attempted
    independent = FVBackend(cfg)
    same = independent.evaluate(np.full(independent.n_design, design["fraction"]), need_grad=False, apply_filter=False)
    assert design["uniform_T_max_K"] == pytest.approx(same.T_max, abs=1e-7)
    assert any(row["fraction"] == pytest.approx(design["fraction"], abs=1e-14) and
               row["T_max_K"] == design["uniform_T_max_K"] for row in comparison["uniform"])
    exported = np.loadtxt(summary["files"]["vd_csv"], delimiter=",", skiprows=1)
    np.testing.assert_allclose(backend._T_warm, exported[:, 5], rtol=1e-8)
    assert max(exported[backend.chip, 5]) == pytest.approx(final["T_max"], abs=1e-5)


def test_transient_reuses_windowed_sweep_and_only_solves_missing_same_volume():
    cfg = coarse_cfg(analysis={"type": "transient", "dt": 0.025, "t_end": 0.10,
                               "ks_window_start": 0.075, "bound_samples": 4})
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem2")
    field = np.where(np.arange(backend.n_design) % 3, .17, .48)
    final = backend.evaluate(field, need_grad=False, apply_filter=False)
    attempted = []
    comparison = uniform_comparison(backend, cfg, pre, "problem2", final_record(final), field, attempted.append)
    design = comparison["designs"][0]
    assert attempted == [design["fraction"]]
    for v, peak, _ in pre["uniform_sweep"]:
        assert {"fraction": v, "T_max_K": peak} in comparison["uniform"]
    assert len(comparison["uniform"]) == 5
    same = FVBackend(cfg).evaluate(np.full(backend.n_design, design["fraction"]), need_grad=False, apply_filter=False)
    assert design["uniform_T_max_K"] == pytest.approx(same.T_max, abs=1e-8)


def test_cad_voxel_comparison_preserves_verified_nodal_temperature_and_real_extent():
    parts = {1: {"role": "chip"}, 2: {"role": "heatsink", "design_z_max_mm": 3.1}}
    cad, cfg = cad_backend({"manufacturing": {"design_voxel_size_mm": 2.0}}, parts=parts)
    backend = VoxelBackend(cad, cfg)
    assert backend.V_hs < cad.V[cad.mesh.entity == 2].sum()
    pre = prechecks(backend, cfg, "problem2")
    # Put diamond furthest from the heat source to exercise a placement which can run hotter.
    field = np.where(backend.voxel_centre[:, 0] < .002, cfg.v_max, 0.)
    ev = backend.evaluate(field, need_grad=False, apply_filter=False)
    temperature = cad.temperature.copy()
    comparison = uniform_comparison(backend, cfg, pre, "problem2", final_record(ev), field)
    design = comparison["designs"][0]
    assert comparison["source"] == "Thego FEM · prescribed boundary"
    assert design["fraction"] == pytest.approx(ev.V_dia / cad.V_design.sum())
    np.testing.assert_array_equal(cad.temperature, temperature)
    same = cad.evaluate(np.full(cad.n_design, design["fraction"]), need_grad=False, apply_filter=False)
    assert design["uniform_T_max_K"] == pytest.approx(same.T_max, abs=1e-8)
    assert design["uniform_T_max_K"] < ev.T_max


def test_identity_checks_actual_loads_mesh_materials_masks_and_time_window():
    backend, _ = cad_backend()
    signature = backend.comparison_physics_id()
    changed_goal, _ = cad_backend({"optimization": {"problem1": {"K_j": 600.}}})
    assert changed_goal.comparison_physics_id() == signature
    changed_goal.ht[0] += 1.  # identical saved config, different frozen boundary
    assert changed_goal.comparison_physics_id() != signature
    for other, _ in (cad_backend({"materials": {"k_Cu": 380.}}),
                     cad_backend(parts={1: {"role": "chip"}, 2: {"role": "heatsink", "design_z_max_mm": 3.1}}),
                     cad_backend({"analysis": {"type": "transient", "ks_window_start": .01}})):
        assert other.comparison_physics_id() != signature
    backend.points = backend.points * 1.001
    assert backend.comparison_physics_id() != signature


def test_frozen_cht_comparison_keeps_the_terminal_energy_audit_and_tensor_identity(tmp_path):
    cad, cfg = cad_backend()
    faces = cad.faces[cad.heatsink[cad.owners]]
    vertices = cad.points[faces]
    area = np.linalg.norm(np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0]), axis=1) / 2
    wall = faces, area, np.full(len(area), 80.), np.full(len(area), 300.)
    bound = {"tags": {"chip": 1, "plate": 2},
             "materials": {"chip": {"k": [120., 135., 150.], "power_W": 6.},
                           "plate": {"k": [400.] * 3, "power_W": 0.}}}
    backend = TransferredBackend(cfg, cad.part_setup, cad.mesh, bound, wall)
    result = run_problem2(backend, cfg, prechecks(backend, cfg, "problem2"), max_iter=5)
    summary = finalize(backend, cfg, result, tmp_path)
    comparison = summary["uniform_comparison"]
    assert comparison["source"] == "Thego FEM · frozen OpenFOAM wall"
    assert comparison["status"] == "complete"
    assert backend.check_energy() == pytest.approx(6.)
    assert max(backend.temperature[backend.chip_nodes]) == pytest.approx(summary["verified_final"]["T_max"], abs=1e-9)
    bound["materials"]["chip"]["k"][0] = 110.
    changed = TransferredBackend(cfg, cad.part_setup, cad.mesh, bound, wall)
    assert changed.comparison_physics_id() != comparison["physics_id"]


def test_one_failed_uniform_solve_preserves_terminal_design_and_other_reference_points(monkeypatch, tmp_path):
    cfg = coarse_cfg()
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem2")
    res = run_problem2(backend, cfg, pre)
    original = FVBackend.evaluate
    failed = False

    def fail_on_first_reference(self, x, *args, **kwargs):
        nonlocal failed
        if self is not backend and not failed:
            failed = True
            raise SolverDivergence("synthetic forward failure")
        return original(self, x, *args, **kwargs)

    monkeypatch.setattr(FVBackend, "evaluate", fail_on_first_reference)
    summary = finalize(backend, cfg, res, tmp_path)
    comparison = summary["uniform_comparison"]
    assert comparison["status"] == "partial" and "vol%" in comparison["reason"]
    assert comparison["designs"][0]["uniform_T_max_K"] is None
    assert len(comparison["uniform"]) == 6
    assert (tmp_path / "result_problem2.vtk").is_file()


@pytest.mark.parametrize("failure", [Cancelled("cancelled"), TimeoutError("deadline")])
def test_comparison_respects_job_cancellation_and_deadline(failure):
    cfg = coarse_cfg()
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem2")
    field = np.full(backend.n_design, .13)
    ev = backend.evaluate(field, need_grad=False, apply_filter=False)

    def stop(_fraction):
        raise failure

    with pytest.raises(type(failure), match=str(failure)):
        uniform_comparison(backend, cfg, pre, "problem2", final_record(ev), field, stop)


def test_terminal_uniform_case_reuses_endpoints_and_has_zero_gain():
    cfg = coarse_cfg(analysis={"type": "transient", "dt": .03, "t_end": .09, "bound_samples": 3})
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem1")
    field = np.full(backend.n_design, cfg.v_max)
    ev = backend.evaluate(field, need_grad=False, apply_filter=False)
    attempted = []
    comparison = uniform_comparison(backend, cfg, pre, "problem1", final_record(ev), field, attempted.append)
    assert attempted == []
    assert len(comparison["uniform"]) == 3
    assert comparison["designs"][0]["uniform_T_max_K"] == ev.T_max


def test_native_uniform_solves_isolate_scratch_files_from_verified_foam_case(tmp_path):
    # No native solver is needed to exercise its real workspace boundary.
    solver = OpenFOAMBackend.__new__(OpenFOAMBackend)
    solver.case = tmp_path / "ofcase"
    for name, data in (("0/T", "initial"), ("1/T", "verified"), ("constant/polyMesh/points", "mesh"),
                       ("system/optimizationDict", "verified design")):
        path = solver.case / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    with solver.uniform_workspace() as reference:
        assert reference.case != solver.case
        assert (reference.case / "0/T").read_text() == "verified"
        assert (reference.case / "constant/polyMesh/points").read_text() == "mesh"
        (reference.case / "system/optimizationDict").write_text("uniform design")
        (reference.case / "1").mkdir()
        (reference.case / "1/T").write_text("uniform result")
    assert not reference.case.exists()
    assert (solver.case / "0/T").read_text() == "initial"
    assert (solver.case / "1/T").read_text() == "verified"
    assert (solver.case / "system/optimizationDict").read_text() == "verified design"
    assert solver.comparison_physics_id() is None
