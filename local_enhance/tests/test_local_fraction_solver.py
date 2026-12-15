"""Local recipe limits on the verified physical design fields."""
import numpy as np
import pytest

from optimizer.cad_mesh import CadMesh
from optimizer.fv_backend import FVBackend
from optimizer.local_fraction import local_fraction_stats
from optimizer.mma_driver import InfeasibleProblem, OptResult, finalize, prechecks, run_problem1, run_problem2
from optimizer.projection import MultiLevelProjection, filtered_fraction, snap_to_levels
from optimizer.uniform_comparison import same_fraction
from optimizer.voxel_map import VoxelBackend

from .cad_fixtures import box_mesh, cad_backend
from .conftest import coarse_cfg


def test_problem1_all_mode_automatic_target_uses_eligible_recipes(tmp_path):
    cfg = coarse_cfg(optimization={"v_min": 0.31, "v_max": 0.60, "v_min_mode": "all",
                                   "problem1": {"K_j": {"between_bounds": 0.4}}})
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem1")
    assert pre["v_low"] == cfg.v_min
    assert pre["T_max_best"] < pre["T_max_low"] < pre["T_max_Cu"]
    assert pre["K_j"] == pytest.approx(0.4 * pre["T_max_low"] + 0.6 * pre["T_max_best"])
    res = run_problem1(backend, cfg, pre)
    final = finalize(backend, cfg, res, tmp_path)["verified_final"]
    assert final["constraint_satisfied"]
    assert final["local_fraction"]["within_bounds"] and not final["local_fraction"]["has_zero"]
    assert final["quantized_to"] is None


@pytest.mark.parametrize("levels", [None, [0.0, 0.3, 0.6]])
def test_problem1_repairs_gap_or_snap_and_rechecks_true_peak(levels, tmp_path):
    cfg = coarse_cfg(optimization={"v_min": 0.3, "v_max": 0.6, "v_min_mode": "filled"},
                     manufacturing={"design_voxel_size_mm": 4.0},
                     output={"quantize_levels": levels})
    backend = VoxelBackend(FVBackend(cfg), cfg)
    raw = np.resize([0.12, 0.36, 0.41], backend.n_design)
    relaxed = backend.evaluate(raw, need_grad=False, apply_filter=False)
    nearest = np.resize([0.0, 0.36, 0.41] if levels is None else [0.0, 0.3, 0.3], backend.n_design)
    nearest_peak = backend.evaluate(nearest, need_grad=False, apply_filter=False).T_max
    cfg.opt["problem1"]["K_j"] = (relaxed.T_max + nearest_peak) / 2
    pre = prechecks(backend, cfg, "problem1")
    assert nearest_peak > pre["K_j"] + 0.01
    summary = finalize(backend, cfg, OptResult("problem1", raw, relaxed, [], pre), tmp_path)
    final = summary["verified_final"]
    voxel_data = np.genfromtxt(summary["files"]["manufacturing_csv"], delimiter=",", names=True)
    recipes = voxel_data["diamond_volume_fraction"]
    positive = recipes[recipes > 0.0]
    assert final["constraint_satisfied"]
    assert final["T_max"] < nearest_peak
    assert final["local_fraction"]["within_bounds"]
    assert positive.size > 0 and positive.min() >= cfg.v_min and positive.max() <= cfg.v_max
    assert final["local_fraction"]["mean"] == pytest.approx(np.average(recipes, weights=voxel_data["volume_mm3"]))
    if levels is None:
        assert final["quantized_to"] is None
        assert np.any(recipes == 0.36) or np.any(recipes == 0.41)
    else:
        assert set(recipes) <= set(levels)
        assert final["quantization_repair"]["kind"] == "temperature"


@pytest.mark.parametrize("mode", ["filled", "all"])
def test_problem2_levels_budget_and_statistics_on_clipped_design(mode, tmp_path):
    parts = {1: {"role": "chip"}, 2: {"role": "heatsink", "design_z_max_mm": 3.1}}
    cad, cfg = cad_backend({"optimization": {"v_min": 0.2, "v_max": 0.53, "v_min_mode": mode,
                                             "problem2": {"V_budget": {"fraction_of_max": 0.55}}},
                            "manufacturing": {"design_voxel_size_mm": 2.0}}, parts=parts)
    backend = VoxelBackend(cad, cfg)
    pre = prechecks(backend, cfg, "problem2")
    assert pre["V_min_dia_mm3"] == pytest.approx((0.2 if mode == "all" else 0.0) * backend.V_hs * 1e9)
    res = run_problem2(backend, cfg, pre, max_iter=5)
    summary = finalize(backend, cfg, res, tmp_path)
    final = summary["verified_final"]
    assert final["constraint_satisfied"]
    assert final["V_dia_mm3"] <= pre["V_budget_mm3"]
    distribution = np.genfromtxt(summary["files"]["manufacturing_csv"], delimiter=",", names=True)
    recipes = distribution["diamond_volume_fraction"]
    local = final["local_fraction"]
    assert local["within_bounds"] and local["min_mode"] == mode
    assert np.all(np.min(np.abs(recipes[:, None] - np.asarray(cfg.levels)), axis=1) <= 1e-12)
    assert local["minimum"] == pytest.approx(recipes.min())
    assert local["maximum"] == pytest.approx(recipes.max())
    assert local["minimum_positive"] == pytest.approx(recipes[recipes > 0.0].min())
    assert local["has_zero"] == bool(np.any(recipes == 0.0))
    assert local["mean"] == pytest.approx(final["V_dia_mm3"] / pre["V_hs_mm3"])
    if mode == "all":
        assert not local["has_zero"]
        cells = np.genfromtxt(summary["files"]["vd_csv"], delimiter=",", names=True)
        assert np.any(cells["voxel_id"] < 0.0)
        assert np.all(cells["vd"][cells["voxel_id"] < 0.0] == 0.0)


def test_problem2_budget_below_all_mode_floor_fails_before_thermal_evaluation(monkeypatch):
    cfg = coarse_cfg(optimization={"v_min": 0.3, "v_max": 0.5, "v_min_mode": "all",
                                   "problem2": {"V_budget": {"fraction_of_max": 0.55}}})
    backend = FVBackend(cfg)
    monkeypatch.setattr(backend, "evaluate", lambda *args, **kwargs: pytest.fail("unexpected thermal solve"))
    with pytest.raises(InfeasibleProblem, match="below the minimum diamond volume"):
        prechecks(backend, cfg, "problem2")


def test_problem2_recovers_from_all_zero_snap_with_a_verified_cooling_step(tmp_path):
    cfg = coarse_cfg(optimization={"v_min": 0.7, "v_max": 0.72, "v_min_mode": "filled",
                                   "problem2": {"V_budget": {"fraction_of_max": 0.005}}},
                     manufacturing={"design_voxel_size_mm": 3.0, "min_voxel_fill": 0.0})
    backend = VoxelBackend(FVBackend(cfg), cfg)
    pre = prechecks(backend, cfg, "problem2")
    res = run_problem2(backend, cfg, pre, max_iter=1)
    assert not res.trivial
    assert not np.any(snap_to_levels(res.ev.vd_phys, cfg.levels))
    final = finalize(backend, cfg, res, tmp_path)["verified_final"]
    assert final["constraint_satisfied"]
    assert final["T_max"] < pre["T_max_Cu"] and final["T_KS"] < pre["T_KS_Cu"]
    assert final["local_fraction"]["minimum_positive"] == cfg.v_min
    assert 0.0 < final["V_dia_mm3"] <= pre["V_budget_mm3"]


@pytest.mark.parametrize("fraction", [0.0, 0.28])
@pytest.mark.parametrize("mode,runner", [("problem1", run_problem1), ("problem2", run_problem2)])
def test_fixed_recipe_bypasses_mma(fraction, mode, runner, tmp_path):
    cfg = coarse_cfg(optimization={"v_min": fraction, "v_max": fraction, "v_min_mode": "all",
                                   "problem2": {"V_budget": {"fraction_of_max": 1.0}}},
                     materials={"porosity_max": 0.01})
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, mode)
    res = runner(backend, cfg, pre)
    assert res.trivial and not res.history
    final = finalize(backend, cfg, res, tmp_path)["verified_final"]
    assert final["constraint_satisfied"]
    assert final["local_fraction"] == {
        "minimum": fraction, "maximum": fraction, "minimum_positive": fraction or None,
        "mean": pytest.approx(fraction), "has_zero": fraction == 0.0, "within_bounds": True,
        "allowed_min": fraction, "allowed_max": fraction, "min_mode": "all",
    }


@pytest.mark.parametrize("mode,runner,quantize", [
    ("problem1", run_problem1, None), ("problem1", run_problem1, [0.0, 0.4, 1.0]),
    ("problem2", run_problem2, None),
])
def test_pure_endpoint_competes_with_composite_recipes_and_is_reverified(mode, runner, quantize, tmp_path):
    cfg = coarse_cfg(optimization={"v_max": 1.0, "problem2": {"V_budget": {"fraction_of_max": 0.25}}},
                     manufacturing={"design_voxel_size_mm": 4.0}, output={"quantize_levels": quantize})
    backend = VoxelBackend(FVBackend(cfg), cfg)
    pre = prechecks(backend, cfg, mode)
    res = runner(backend, cfg, pre, max_iter=4)
    summary = finalize(backend, cfg, res, tmp_path)
    final = summary["verified_final"]
    data = np.genfromtxt(summary["files"]["manufacturing_csv"], delimiter=",", names=True)
    recipes = data["diamond_volume_fraction"]
    assert 0 < np.count_nonzero(recipes == 1.0) < backend.n_design
    assert final["constraint_satisfied"]
    independent = VoxelBackend(FVBackend(cfg), cfg).evaluate(recipes, need_grad=False, apply_filter=False)
    assert final["T_max"] == pytest.approx(independent.T_max, abs=1e-7)
    assert final["T_KS"] == pytest.approx(independent.T_ks, abs=1e-7)
    if mode == "problem1":
        assert final["T_max"] <= pre["K_j"] + 0.01
        if quantize is None:
            assert res.ev.vd_phys.max() < 1.0
    else:
        assert final["V_dia_mm3"] <= pre["V_budget_mm3"]


@pytest.mark.parametrize("mode,runner", [("problem1", run_problem1), ("problem2", run_problem2)])
@pytest.mark.parametrize("scope,analysis", [("filled", "steady"), ("filled", "transient"), ("all", "steady")])
def test_pure_only_domain_never_solves_an_unmeasured_composite(scope, analysis, mode, runner, monkeypatch, tmp_path):
    cfg = coarse_cfg(optimization={"v_min": 1.0, "v_max": 1.0, "v_min_mode": scope,
                                   "problem2": {"V_budget": {"fraction_of_max": 1.0 if scope == "all" else 0.25}}},
                     materials={"composite_model": "lfa_table", "lfa_table": [[0.4, 560.0]], "porosity_max": 0.15},
                     analysis={"type": analysis, "dt": 0.025, "t_end": 0.1},
                     manufacturing={"design_voxel_size_mm": 4.0, "rve_policy": "error"})
    evaluate = FVBackend.evaluate

    def checked(self, x, *args, **kwargs):
        assert not kwargs.get("apply_filter", True)
        assert np.all((x == 0.0) | (x == 1.0))
        return evaluate(self, x, *args, **kwargs)

    monkeypatch.setattr(FVBackend, "evaluate", checked)
    backend = VoxelBackend(FVBackend(cfg), cfg)
    pre = prechecks(backend, cfg, mode)
    res = runner(backend, cfg, pre)
    summary = finalize(backend, cfg, res, tmp_path)
    final, bom = summary["verified_final"], summary["bom"]
    assert final["constraint_satisfied"] and pre["rve"]["status"] == "not_applicable"
    assert final["local_fraction"]["minimum_positive"] == 1.0
    assert bom["diamond_mass_g"] == pytest.approx(final["V_dia_mm3"] * cfg.material.rho_d * 1e-6)
    if scope == "all":
        assert res.trivial and final["local_fraction"]["mean"] == 1.0
        assert bom["copper_volume_mm3"] == 0.0 and bom["copper_mass_g"] == 0.0
    else:
        assert res.history and all(rec.phase == "endpoint" for rec in res.history)
        assert final["local_fraction"]["has_zero"]
        assert summary["uniform_comparison"]["status"] == "partial"
        assert summary["uniform_comparison"]["designs"][0]["uniform_T_max_K"] is None


def test_filtered_and_exported_near_endpoint_stays_composite(tmp_path):
    cfg = coarse_cfg(optimization={"v_max": 1.0}, manufacturing={"design_voxel_size_mm": 4.0})
    backend = VoxelBackend(FVBackend(cfg), cfg)
    below = np.nextafter(1.0, 0.0)
    projection = MultiLevelProjection((0.0, 0.5, 1.0), 64.0)
    for solver in (backend.inner, backend):
        x = np.ones(solver.n_design)
        assert np.all(solver.evaluate(x, need_grad=False).vd_phys == 1.0)
        x[0] = below
        assert np.all(solver.evaluate(x, projection, need_grad=False).vd_phys < 1.0)
        assert np.all(solver.evaluate(x, need_grad=False, apply_filter=False).vd_phys == x)
    raw = np.full(backend.n_design, below)
    pre = prechecks(backend, cfg, "problem1")
    ev = backend.evaluate(raw, need_grad=False)
    summary = finalize(backend, cfg, OptResult("problem1", raw, ev, [], pre), tmp_path)
    cells = np.genfromtxt(summary["files"]["vd_csv"], delimiter=",", names=True)
    voxel_data = np.genfromtxt(summary["files"]["manufacturing_csv"], delimiter=",", names=True)
    assert np.all(cells["vd"][cells["voxel_id"] >= 0] == below)
    assert np.all(voxel_data["diamond_volume_fraction"] == below)
    assert "0.99999999999999989" in (tmp_path / "result_problem1.vtk").read_text()
    assert summary["verified_final"]["local_fraction"]["maximum"] == below
    assert summary["bom"]["copper_mass_g"] > 0.0
    assert not same_fraction(below, 1.0)
    points = {p["fraction"]: p["T_max_K"] for p in summary["uniform_comparison"]["uniform"]}
    assert points[below] > points[1.0]
    assert not local_fraction_stats([below], [1.0], allowed_min=1.0, allowed_max=1.0, min_mode="all")["within_bounds"]


def test_filter_preserves_wholly_pure_disconnected_components():
    def adjacency():
        return np.array([0, 2]), np.array([1, 3]), np.ones(2)

    raw = np.array([1.0, 1.0, 1.0, np.nextafter(1.0, 0.0)])
    corrected = filtered_fraction(raw, np.ones_like(raw), adjacency)
    assert np.all(corrected[:2] == 1.0) and np.all(corrected[2:] < 1.0)


def test_step_mixed_recipes_use_each_parts_pure_properties_and_eligible_volume(tmp_path):
    mesh = box_mesh()
    x_mm = mesh.points_mm[mesh.tetrahedra, 0].mean(axis=1)
    mesh = CadMesh(mesh.points_mm, mesh.tetrahedra, np.where((mesh.entity == 2) & (x_mm > 3.0), 3, mesh.entity))
    parts = {1: {"role": "chip"},
             2: {"role": "heatsink", "design_z_max_mm": 3.1,
                 "material": {"k_d": 1700.0, "rho_d": 3470.0, "porosity_max": 0.08}},
             3: {"role": "heatsink", "composite_model": "sample",
                 "material": {"k_sample": 575.0, "v_sample": 0.5, "k_d": 2000.0, "rho_d": 3540.0}}}
    cad, cfg = cad_backend({"optimization": {"v_max": 1.0}, "manufacturing": {"design_voxel_size_mm": 2.0}},
                           parts=parts, mesh=mesh)
    backend = VoxelBackend(cad, cfg)
    raw = np.where(backend.voxel_centre[:, 1] < 0.003, 1.0, 0.45)
    ev = backend.evaluate(raw, need_grad=False, apply_filter=False)
    pre = prechecks(backend, cfg, "problem1")
    summary = finalize(backend, cfg, OptResult("problem1", raw, ev, [], pre), tmp_path)
    cells = np.genfromtxt(summary["files"]["vd_csv"], delimiter=",", names=True)
    mass_g = 0.0
    for tag in (2, 3):
        material = parts[tag]["material"]
        mask = (mesh.entity == tag) & (cells["voxel_id"] >= 0.0)
        pure = mask & (cells["vd"] == 1.0)
        assert pure.any() and (mask & (cells["vd"] == 0.45)).any()
        assert np.all(cells["rho"][pure] == material["rho_d"])
        assert np.all(cells["kappa"][pure] == material["k_d"])
        v = cells["vd"][mask]
        porosity = np.where(v == 1.0, 0.0, material.get("porosity_max", 0.0) * v**2)
        mass_g += float(cad.V[mask] @ (v * (1.0 - porosity))) * material["rho_d"] * 1e3
    assert summary["bom"]["diamond_mass_g"] == pytest.approx(mass_g)
    excluded = (mesh.entity == 2) & (cells["voxel_id"] < 0.0)
    assert excluded.any() and np.all(cells["vd"][excluded] == 0.0)
    assert np.all(cells["kappa"][excluded] == 400.0)


@pytest.mark.parametrize("mode,runner", [("problem1", run_problem1), ("problem2", run_problem2)])
def test_explicit_domain_competes_with_three_materials_without_crossing_the_gap(mode, runner, tmp_path):
    cfg = coarse_cfg(optimization={"composite_v_max": 0.8, "allow_pure_diamond": True,
                                   "problem2": {"V_budget": {"fraction_of_max": 0.25}}},
                     manufacturing={"design_voxel_size_mm": 4.0}, materials={"porosity_max": 0.01})
    backend = VoxelBackend(FVBackend(cfg), cfg)
    pre = prechecks(backend, cfg, mode)
    res = runner(backend, cfg, pre, max_iter=5)
    assert np.all(res.ev.vd_phys <= cfg.composite_v_max)
    summary = finalize(backend, cfg, res, tmp_path)
    final, bom = summary["verified_final"], summary["bom"]
    assert final["constraint_satisfied"] and final["local_fraction"]["within_bounds"]
    assert final["local_fraction"]["composite_v_max"] == 0.8
    assert final["local_fraction"]["allow_pure_diamond"] is True
    data = np.genfromtxt(summary["files"]["manufacturing_csv"], delimiter=",", names=True)
    v, volume = data["diamond_volume_fraction"], data["volume_mm3"]
    assert np.all(cfg.allowed_fractions(v)) and np.any(v == 0.0) and np.any(v == 1.0)
    assert np.any((v > 0.0) & (v < 1.0))
    assert bom["pure_diamond_volume_mm3"] == pytest.approx(volume[v == 1.0].sum())
    assert bom["pure_diamond_mass_g"] == pytest.approx(data["diamond_mass_g"][v == 1.0].sum())
    assert 0.0 < bom["pure_diamond_mass_g"] < bom["diamond_mass_g"]
    independent = VoxelBackend(FVBackend(cfg), cfg).evaluate(v, need_grad=False, apply_filter=False)
    assert final["T_max"] == pytest.approx(independent.T_max, abs=1e-7)
    assert final["V_dia_mm3"] == pytest.approx(independent.V_dia * 1e9)


@pytest.mark.parametrize("fraction,mode", [(0.35, "filled"), (0.8, "all")])
def test_uniform_reference_omits_both_forbidden_intervals(fraction, mode, tmp_path):
    cfg = coarse_cfg(optimization={"v_min": 0.35, "v_min_mode": mode, "composite_v_max": 0.8,
                                   "allow_pure_diamond": True},
                     materials={"composite_model": "lfa_table", "lfa_table": [[0.8, 780.0]]},
                     analysis={"type": "transient", "dt": 0.025, "t_end": 0.1})
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem1")
    assert all(v in (0.0, 1.0) or 0.35 <= v <= 0.8 for v, *_ in pre["uniform_sweep"])
    raw = np.resize([fraction, 0.0 if mode == "filled" else 1.0], backend.n_design)
    ev = backend.evaluate(raw, need_grad=False, apply_filter=False)
    summary = finalize(backend, cfg, OptResult("problem1", raw, ev, [], pre), tmp_path)
    comparison = summary["uniform_comparison"]
    assert comparison["status"] == "partial" and comparison["designs"][0]["uniform_T_max_K"] is None
    assert all(row["fraction"] in (0.0, 1.0) or 0.35 <= row["fraction"] <= 0.8
               for row in comparison["uniform"])


def test_mixed_insert_eval_keeps_recipe_identity_and_rejects_gap_across_backends():
    options = {"optimization": {"composite_v_max": 0.63, "allow_pure_diamond": True},
               "manufacturing": {"design_voxel_size_mm": 2.0}}
    cfg = coarse_cfg(**options)
    cad, cad_cfg = cad_backend(options)
    projection = MultiLevelProjection((0.0, 0.4, 1.0), 16.0)
    for backend in (FVBackend(cfg), cad, VoxelBackend(cad, cad_cfg)):
        x = np.resize([0.0, 0.53, 1.0], backend.n_design)
        ev = backend.evaluate(x, projection, need_grad=False)
        np.testing.assert_array_equal(ev.vd_phys, x)
        x[0] = np.nextafter(0.63, 1.0)
        with pytest.raises(ValueError, match="composite range"):
            backend.evaluate(x, projection, need_grad=False)


@pytest.mark.parametrize("cap", [0.0, 0.8])
def test_explicit_pure_only_purchase_checks_budget_and_fixed_recipes(cap, tmp_path):
    cfg = coarse_cfg(optimization={"composite_v_max": cap, "allow_pure_diamond": True,
                                   "problem2": {"levels": [1.0], "V_budget": {"fraction_of_max": 1.0}}},
                     output={"quantize_levels": [1.0]})
    backend = FVBackend(cfg)
    for mode, runner in (("problem1", run_problem1), ("problem2", run_problem2)):
        pre = prechecks(backend, cfg, mode)
        result = runner(backend, cfg, pre)
        summary = finalize(backend, cfg, result, tmp_path)
        assert result.trivial and not result.history
        assert summary["verified_final"]["local_fraction"]["minimum"] == 1.0
        assert summary["bom"]["copper_mass_g"] == 0.0
    cfg.opt["problem2"]["V_budget"] = {"fraction_of_max": 0.99}
    with pytest.raises(InfeasibleProblem, match="minimum diamond volume"):
        prechecks(backend, cfg, "problem2")
