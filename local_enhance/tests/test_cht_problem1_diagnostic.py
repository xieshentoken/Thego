"""A stopped Problem 1 keeps the thermal calculations that actually ran."""
import json
from threading import Event

import numpy as np
import pytest

from optimizer.cad_mesh import tetrahedron_faces
from optimizer.cad_setup import cad_setup
from optimizer.cht import optimization
from optimizer.cht.binding import digest
from optimizer.mma_driver import InfeasibleProblem, IterRecord, OptResult

from .cad_fixtures import box_mesh
from .test_cht_workflow import add_bound_case


@pytest.fixture
def study_data(tmp_path):
    (tmp_path / "cases").mkdir()
    case, study, settings = add_bound_case(tmp_path)
    raw = json.loads((case / "config.json").read_text())
    raw["cad"]["parts"]["2"]["material"].update(k_d=1800, d_um=100, R_dc=1e-8, rho_d=3510)
    raw["optimization"] = {"filter_radius": 0}
    binding = json.loads((study / "binding.json").read_text())
    mesh = box_mesh(n=(3, 3, 3), chip=(1, 2))
    faces, owners, _ = tetrahedron_faces(mesh)
    faces = faces[mesh.entity[owners] == 2]
    vertices = mesh.points_mm[faces] * 1e-3
    areas = np.linalg.norm(np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0]), axis=1) / 2
    h, tref = np.full(len(areas), 200.0), np.full(len(areas), settings["ambient_K"])
    np.savez(study / "mother.npz", points_mm=mesh.points_mm, tetrahedra=mesh.tetrahedra, entity=mesh.entity)
    (study / "baseline").mkdir()
    np.savez(study / "baseline/frozen-wall.npz", wall_faces=faces, areas=areas, h=h, tref=tref)
    np.savetxt(study / "baseline/wet-wall.csv", np.column_stack((vertices.mean(axis=1), h, tref)),
               delimiter=",", header="x,y,z,h,Tref", comments="")
    cfg = optimization.workflow_config(raw, case, study, binding, settings)
    setup = cad_setup(cfg, optimization.read_metadata(case))
    backend = optimization.TransferredBackend(cfg, setup, mesh, binding, (faces, areas, h, tref))
    copper = backend.evaluate(np.zeros(backend.n_design), need_grad=False)
    uniform = backend.evaluate(np.full(backend.n_design, cfg.v_max), need_grad=False, apply_filter=False)
    baseline = {"accepted": True, "iteration": 42, "peak_K": copper.T_max}
    return case, study, binding, settings, raw, baseline, copper, uniform


def archive(study):
    path = study / "problem1-diagnostic"
    manifest = json.loads((path / "manifest.json").read_text())
    assert manifest["case"] == study.parent.parent.name and manifest["study"] == study.name
    assert manifest["baseline_iteration"] == 42
    assert manifest["mother_sha256"] == digest(study / "mother.npz")
    return manifest, path / manifest["generation"]


@pytest.mark.parametrize("ks_only", [False, True])
def test_problem1_precheck_keeps_fem_reference_fields_without_running_mma(study_data, monkeypatch, ks_only):
    case, study, binding, settings, raw, baseline, copper, uniform = study_data
    if ks_only:
        raw["optimization"].update(ks_beta=0.1, ks_beta_max=0.1,
                                   problem1={"ks_adaptive_shift": False})
        target = (copper.T_max + uniform.T_max) / 2
    else:
        target = uniform.T_max - 10.
    settings["temperature_limit_K"] = target

    def must_not_start(*args, **kwargs):
        pytest.fail("MMA started despite the Problem 1 precheck")

    monkeypatch.setattr(optimization, "run_problem1", must_not_start)
    with pytest.raises(InfeasibleProblem, match="KS smoothing margin" if ks_only else "INFEASIBLE"):
        optimization.run_optimization(case, study, binding, settings, raw, "problem1", baseline, Event(), lambda _: None)

    saved, folder = archive(study)
    assert saved["status"] == ("ks_margin" if ks_only else "precheck_unmet")
    assert saved["temperature_limit_K"] == target
    assert saved["peak_K"] == pytest.approx(uniform.T_max)
    assert saved["over_limit_K"] == pytest.approx(0.0 if ks_only else 10.)
    assert len(saved["views"]) == 2 and not (folder / "candidate.npz").exists()
    assert not list((case / "results").rglob("summary_problem1.json"))
    for key, expected in (("copper", copper), ("uniform", uniform)):
        with np.load(folder / f"{key}.npz", allow_pickle=False) as field:
            np.testing.assert_allclose(field["T"], expected.fields["T"], atol=1e-9)
            np.testing.assert_allclose(field["vd"], expected.fields["vd_phys"], atol=1e-12)


def test_problem1_iteration_limit_keeps_candidate_and_separate_verified_final(study_data, monkeypatch):
    case, study, binding, settings, raw, baseline, copper, uniform = study_data
    settings["temperature_limit_K"] = uniform.T_max + (copper.T_max - uniform.T_max) * .2
    evaluations = []

    def capped(backend, _cfg, pre, callback):
        for i in range(2):
            x = np.resize([.3 - i * .1, .4 - i * .1], backend.n_design)
            ev = backend.evaluate(x, need_grad=False, apply_filter=False)
            record = IterRecord(i, "cont", 0., ev.T_max, ev.T_ks, ev.V_dia * 1e9, 0., 0., 1., 0., 0.)
            evaluations.append((ev, record))
            callback(record, ev)
        return OptResult("problem1", x, ev, [r for _, r in evaluations], pre, stop_reason="iteration_limit")

    monkeypatch.setattr(optimization, "run_problem1", capped)
    summary, target = optimization.run_optimization(
        case, study, binding, settings, raw, "problem1", baseline, Event(), lambda _: None,
    )
    final = summary["verified_final"]
    assert not final["constraint_satisfied"]
    saved, folder = archive(study)
    assert saved["status"] == "final_unmet" and saved["stop_reason"] == "iteration_limit"
    assert saved["peak_K"] == pytest.approx(final["T_max"])
    assert saved["over_limit_K"] == pytest.approx(final["T_max"] - settings["temperature_limit_K"])
    assert saved["original_run"] == f"cases/{case.name}/{target.relative_to(case)}/summary_problem1.json"
    assert (target / "vd_final_problem1.csv").is_file()
    candidate = next(view for view in saved["views"] if view["key"] == "candidate")
    assert candidate["iteration"] == 0
    assert candidate["peak_K"] == pytest.approx(evaluations[0][0].T_max)
    assert candidate["peak_K"] < final["T_max"]
    with np.load(folder / "candidate.npz", allow_pickle=False) as field:
        np.testing.assert_allclose(field["T"], evaluations[0][0].fields["T"], atol=1e-9)
        np.testing.assert_allclose(field["vd"], evaluations[0][0].fields["vd_phys"], atol=1e-12)
