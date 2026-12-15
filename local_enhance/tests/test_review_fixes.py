"""Regression tests for the review fixes:

* sum-form KS (upper bound) and the Problem 1 limit on the TRUE peak T_max
* stop rule on the physical design with persistence and a per-stage minimum
* constraint-aware quantisation (budget / temperature repair)
* fin-channel radiation view factors and blockage-consistent air heating
* Python-backend size warning
"""
import logging

import numpy as np
import pytest

from optimizer.backend import python_size_warning
from optimizer.exterior import channel_view_factors, radiation_view_factor
from optimizer.fv_backend import FVBackend
from optimizer.ks import ks_aggregate
from optimizer.mma_driver import (_StopRule, finalize, prechecks, repair_budget, repair_temperature, run_problem1,
                                  run_problem2)
from optimizer.projection import snap_to_levels

from .conftest import coarse_cfg

SIGMA = 5.670374419e-8


# ---------------------------------------------------------------- KS
@pytest.mark.parametrize("beta", [1.0, 5.0, 20.0])
def test_ks_sum_is_upper_bound_and_mean_is_lower_bound(beta):
    rng = np.random.default_rng(0)
    T = 340 + 10 * rng.random(64)
    V = 0.5 + rng.random(64)
    t_sum, g_sum = ks_aggregate(T, V, beta, "sum")
    t_mean, g_mean = ks_aggregate(T, V, beta, "mean")
    assert T.max() <= t_sum <= T.max() + np.log(len(T)) / beta + 1e-12
    assert T.max() - np.log(V.sum() / V.min()) / beta - 1e-12 <= t_mean <= T.max()
    assert g_sum.sum() == pytest.approx(1.0) and g_mean.sum() == pytest.approx(1.0)
    e = 1e-5
    for i in (0, 17, int(T.argmax())):
        Tp, Tm = T.copy(), T.copy()
        Tp[i] += e
        Tm[i] -= e
        fd = (ks_aggregate(Tp, V, beta, "sum")[0] - ks_aggregate(Tm, V, beta, "sum")[0]) / (2 * e)
        assert g_sum[i] == pytest.approx(fd, rel=1e-5, abs=1e-8)


def test_ks_form_validated():
    with pytest.raises(Exception, match="ks_form"):
        FVBackend(coarse_cfg(optimization={"ks_form": "median"}))


def test_problem1_meets_limit_on_true_peak():
    cfg = coarse_cfg()
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem1")
    assert pre["T_max_vmax"] < pre["K_j"] < pre["T_max_Cu"]  # K_j on the T_max bounds
    res = run_problem1(b, cfg, pre)
    assert res.ev.T_max <= res.ev.T_ks + 1e-9  # sum form is an upper bound
    assert res.ev.T_max <= pre["K_j"] + 0.01


def test_final_check_uses_t_max_even_with_mean_form(tmp_path):
    cfg = coarse_cfg(optimization={"ks_form": "mean", "problem1": {"max_iter": 12}})
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem1")
    res = run_problem1(b, cfg, pre)
    vf = finalize(b, cfg, res, tmp_path)["verified_final"]
    assert vf["ks_form"] == "mean"
    assert vf["constraint_satisfied"] == (vf["T_max"] <= vf["K_j"] + 0.01)
    assert vf["T_max_margin_K"] == pytest.approx(vf["K_j"] - vf["T_max"])
    assert vf["T_KS_margin_K"] == pytest.approx(vf["K_j"] - vf["T_KS"])


def _tight_limit():
    # K_j between T_max(v_max) and T_KS(v_max) at beta = 0.2 without tightening
    fixed = {"ks_beta": 0.2, "ks_beta_max": 0.2}
    cfg = coarse_cfg(optimization={**fixed, "problem1": {"K_j": 1.0e4}})  # far limit: just get the bounds
    pre = prechecks(FVBackend(cfg), cfg, "problem1")
    # T_max(v_max) < K_j < min(T_max(Cu), T_KS(v_max)): not trivial, physically feasible, KS-infeasible
    assert pre["T_max_vmax"] < min(pre["T_max_Cu"], pre["T_KS_vmax"])
    return (pre["T_max_vmax"] + min(pre["T_max_Cu"], pre["T_KS_vmax"])) / 2


def test_ks_margin_too_tight_is_reported():
    """beta capped and the shift disabled: the KS margin is reported as infeasible."""
    from optimizer.mma_driver import InfeasibleProblem

    cfg = coarse_cfg(optimization={"ks_beta": 0.2, "ks_beta_max": 0.2,
                                   "problem1": {"K_j": _tight_limit(), "ks_adaptive_shift": False}})
    with pytest.raises(InfeasibleProblem, match="KS smoothing margin"):
        prechecks(FVBackend(cfg), cfg, "problem1")


def test_ks_margin_resolved_by_tightening_or_shift():
    """v0.03a D2: beta tightening removes the margin; at the beta cap the damped shift takes over."""
    K_j = _tight_limit()
    cfg = coarse_cfg(optimization={"ks_beta": 0.2, "problem1": {"K_j": K_j}})
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem1")
    assert b.ks_beta > 0.2 and not pre["ks_shift"]
    assert pre["T_KS_best"] <= K_j
    cfg = coarse_cfg(optimization={"ks_beta": 0.2, "ks_beta_max": 0.2, "problem1": {"K_j": K_j}})
    pre = prechecks(FVBackend(cfg), cfg, "problem1")
    assert pre["ks_shift"] and pre["T_KS_best"] > K_j >= pre["T_max_best"]


# ---------------------------------------------------------------- stop rule
def test_stop_rule_needs_physical_convergence_persistence_and_minimum():
    rule = _StopRule({"tol_change": 1e-2, "tol_obj": 1e-5, "stable_iters": 2, "min_stage_iter": 3}, vmax=0.6)
    v = np.full(10, 0.3)
    # objective flat but design still moving -> not converged ("or" would have stopped here)
    for k in range(4):
        v = v + 0.05 * (-1) ** k
        _, conv = rule.update(k, v, 0.5, True)
        assert not conv
    rule.reset()
    outs = [rule.update(k, np.full(10, 0.3), 0.5, True)[1] for k in range(5)]
    assert outs == [False, False, False, True, True]  # k>=3 and 2 consecutive passes
    rule.reset()
    assert not any(rule.update(k, np.full(10, 0.3), 0.5, False)[1] for k in range(6))  # infeasible never stops


def test_problem2_projection_stages_get_minimum_iterations():
    cfg = coarse_cfg(optimization={"problem2": {"iter_per_beta": 6}})
    b = FVBackend(cfg)
    res = run_problem2(b, cfg, prechecks(b, cfg, "problem2"))
    counts = {}
    for r in res.history:
        counts[(r.phase, r.beta_proj)] = counts.get((r.phase, r.beta_proj), 0) + 1
    assert all(n >= 4 for n in counts.values())  # k = 0..3 at least


# ---------------------------------------------------------------- quantisation repair
def test_budget_repair_steps_down_cheapest_cells():
    cfg = coarse_cfg()
    b = FVBackend(cfg)
    levels = cfg.levels
    v = snap_to_levels(np.random.default_rng(1).uniform(0, 0.6, b.n_design), levels)
    V0 = float(b.V_design @ v)
    budget = 0.8 * V0
    v_rep, ev, steps = repair_budget(b, v, levels, budget)
    assert ev.V_dia <= budget * (1 + 1e-12) and steps > 0
    assert np.all(v_rep <= v + 1e-12) and set(np.round(v_rep, 12)) <= set(levels)
    # the same volume removed from the MOST sensitive cells must be hotter
    g = b.evaluate(v, None, apply_filter=False).dTks_dx
    lv = np.asarray(levels)
    idx = np.abs(v[:, None] - lv).argmin(axis=1)
    cand = np.nonzero(idx > 0)[0]
    worst = cand[np.argsort(g[cand])]  # most negative sensitivity first
    v_bad = v.copy()
    removed = 0.0
    for c in worst:
        if removed >= V0 - budget:
            break
        dv = lv[idx[c]] - lv[idx[c] - 1]
        v_bad[c] -= dv
        removed += b.V_design[c] * dv
    assert ev.T_ks < b.evaluate(v_bad, None, need_grad=False, apply_filter=False).T_ks


def test_temperature_repair_steps_up_until_limit():
    cfg = coarse_cfg()
    b = FVBackend(cfg)
    levels = cfg.levels
    v = np.full(b.n_design, levels[1])
    T0 = b.evaluate(v, None, need_grad=False, apply_filter=False).T_max
    T_best = b.evaluate(np.full(b.n_design, levels[-1]), None, need_grad=False, apply_filter=False).T_max
    K_j = T0 - 0.5 * (T0 - T_best)
    v_rep, ev, steps = repair_temperature(b, v, levels, K_j)
    assert ev.T_max <= K_j and steps > 0
    assert np.all(v_rep >= v - 1e-12)


def test_problem2_final_design_respects_budget(tmp_path):
    cfg = coarse_cfg()
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem2")
    res = run_problem2(b, cfg, pre, max_iter=8)
    vf = finalize(b, cfg, res, tmp_path)["verified_final"]
    assert vf["constraint_satisfied"] and vf["V_dia_mm3"] <= pre["V_budget_mm3"] * (1 + 1e-9)


# ---------------------------------------------------------------- air side
def test_channel_view_factors_analytic():
    Fw, Fb = channel_view_factors(6.2e-3, 15e-3)
    assert Fw == pytest.approx(0.165639, abs=1e-6) and Fb == pytest.approx(0.198522, abs=1e-6)
    for s, H in ((6.2e-3, 15e-3), (2e-3, 30e-3), (10e-3, 5e-3)):
        Fw, Fb = channel_view_factors(s, H)
        # summation + reciprocity around the channel opening: F_floor + 2 (H/s) F_wall = 1
        assert Fb + 2 * H / s * Fw == pytest.approx(1.0, abs=1e-12)
    assert channel_view_factors(1e-3, 1.0)[0] < 1e-3  # very tall channel sees almost no sky


def test_view_factor_classification_areas():
    cfg = coarse_cfg()
    b = FVBackend(cfg)
    lay = b.layout
    F = radiation_view_factor(lay, b.bcentre, b.bnormal)
    Fw, Fb = channel_view_factors(lay.fin_gap, lay.fin_height)
    n_ch = len(lay.fins) - 1
    D = lay.base_size[1]
    assert b.bA[np.isclose(F, Fw)].sum() == pytest.approx(2 * n_ch * lay.fin_height * D)
    assert b.bA[np.isclose(F, Fb)].sum() == pytest.approx(n_ch * lay.fin_gap * D)
    legacy = FVBackend(coarse_cfg(exterior={"radiation_view_factor": "one"}))
    assert np.all(legacy.eps[legacy.bpatch == 0] == pytest.approx(cfg["exterior"]["emissivity"]))


@pytest.mark.parametrize("basis", ["channel", "approach"])
def test_air_heating_uses_open_channel_area(basis):
    cfg = coarse_cfg(exterior={"velocity_basis": basis})
    b = FVBackend(cfg)
    lay, ext = b.layout, cfg["exterior"]
    W, H = lay.base_size[0], lay.fin_height
    blocked = sum(x1 - x0 for x0, x1 in lay.fins)
    rho, cp = 1.177, 1007.0
    U = float(ext["U_air"])
    mdot = rho * U * ((W - blocked) * H if basis == "channel" else W * H)
    assert b.Tref.max() - float(ext["T_in"]) == pytest.approx(cfg["power"]["Q_chip"] / (mdot * cp), rel=1e-9)


# ---------------------------------------------------------------- size warning
def test_python_size_warning(caplog):
    cfg = coarse_cfg(solver={"python_cell_warning": 100})
    assert python_size_warning(cfg, 50) is None
    assert "OpenFOAM backend" in python_size_warning(cfg, 101)
    from optimizer.run import make_backend
    with caplog.at_level(logging.WARNING, logger="optimizer"):
        make_backend(cfg, "python", None)
    assert any("exceeds the recommended" in r.message for r in caplog.records)


# ---------------------------------------------------------------- v0.03a carry-over (D1, D4, D6)
def test_linear_steady_solve_factorizes_once():
    """D1: no radiation, kappa(T) off -> one LU serves the primal and the adjoint."""
    b = FVBackend(coarse_cfg(exterior={"radiation": False}))
    b.n_factorizations = 0
    b.evaluate(np.full(b.n_design, 0.3), None)
    assert b.n_factorizations == 1
    from .cad_fixtures import cad_backend

    cad, _ = cad_backend()
    cad.n_factorizations = 0
    cad.evaluate(np.full(cad.n_design, 0.3), None)
    assert cad.n_factorizations == 1


def test_bulk_air_heating_uses_fin_channels_only():
    """D4: channel height = fin height (also when fins are lower than the base is thick)."""
    from optimizer.exterior import _AIR

    geo = {"base": {"size": [20.0, 20.0], "thickness": 5.0}, "fins": {"count": 3, "thickness": 2.0, "height": 4.0}}
    mesh = {"cells_z": {"chip": 1, "tim1": 1, "base": 2, "fins": 2}}
    cfg = coarse_cfg(geometry=geo, mesh=mesh, exterior={"radiation": False})
    b = FVBackend(cfg)
    ext = cfg["exterior"]
    lay = b.layout
    width = lay.base_size[0]
    blocked = sum(hi - lo for lo, hi in lay.fins)
    expect = cfg["power"]["Q_chip"] / (_AIR["rho"] * ext["U_air"] * (width - blocked) * 4e-3 * _AIR["cp"])
    assert b.Tref.max() - ext["T_in"] == pytest.approx(expect, rel=1e-9)


def test_plate_without_fins_has_no_bulk_heating_unless_ducted():
    cfg = coarse_cfg(geometry={"fins": {"count": 0}}, exterior={"radiation": False})
    b = FVBackend(cfg)
    assert np.all(b.Tref == cfg["exterior"]["T_in"])
    ducted = FVBackend(coarse_cfg(geometry={"fins": {"count": 0}},
                                  exterior={"radiation": False, "duct_height_mm": 10.0}))
    assert ducted.Tref.max() > cfg["exterior"]["T_in"] + 1e-3


def test_vtk_carries_thermo_mechanical_properties(tmp_path):
    b = FVBackend(coarse_cfg(materials={"porosity_max": 0.02}))
    ev = b.evaluate(np.full(b.n_design, 0.4), None, need_grad=False)
    text = b.export_vtk(tmp_path / "r.vtk", ev).read_text()
    for name in ("rho", "cp", "cte_ppm", "kappa"):
        assert f"SCALARS {name} " in text, name
    mat = b.cfg.material
    assert ev.fields["rho"][b.hs][0] == pytest.approx(float(mat.rho(0.4)))
    assert ev.fields["cte_ppm"][b.hs][0] == pytest.approx(float(mat.cte(0.4)) * 1e6)
