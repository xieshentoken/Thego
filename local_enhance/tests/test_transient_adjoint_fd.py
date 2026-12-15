"""v0.03b / v0.04 transient analysis: energy conservation, exact discrete adjoint, LU reuse.

Backward Euler on the enthalpy H(v, T); space-time KS over chip cells and steps.
The reverse sweep (including the capacity term and the steady-start adjoint) is
checked against central finite differences for the Python FV and the CAD FEM backends.
"""
import numpy as np
import pytest

from optimizer.fv_backend import FVBackend
from optimizer.mma_driver import prechecks
from optimizer.projection import MultiLevelProjection

from .cad_fixtures import cad_backend
from .conftest import coarse_cfg
from .test_adjoint_fd import _fd_check

PULSE = {"type": "pulse", "t_on": 0.0, "t_off": 0.15, "peak_scale": 2.0, "base_scale": 0.4}
LINEAR = {"exterior": {"radiation": False}}


def _transient(analysis=None, **extra):
    a = {"type": "transient", "t_end": 0.3, "dt": 0.05, "ks_time_scale": 0.05}
    a.update(analysis or {})
    over = {"analysis": a, "power": {"waveform": PULSE}}
    for k, v in extra.items():
        over[k] = {**over.get(k, {}), **v}
    return coarse_cfg(**over)


CASES = {
    "a_linear_uniform": dict(exterior={"radiation": False}),
    "b_radiation": dict(exterior={"radiation": True, "emissivity": 0.9}),
    "c_steady_start": dict(analysis={"initial_condition": "steady", "baseline_power_scale": 0.5},
                           exterior={"radiation": False}),
    "d_nonuniform_dt": dict(analysis={"time_steps": [0.01, 0.03, 0.07, 0.15, 0.2, 0.3]},
                            exterior={"radiation": False}),
    "e_T_dependent": dict(materials={"kd_T_exponent": -1.0, "kCu_T_coeff": -1e-4, "porosity_max": 0.03,
                                     "cp_Cu": [385.0, 0.1], "cp_d": [510.0, 1.5]},
                          analysis={"initial_condition": "steady", "baseline_power_scale": 0.3}),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_fv_transient_adjoint_fd(case):
    over = dict(CASES[case])
    cfg = _transient(over.pop("analysis", None), **over)
    b = FVBackend(cfg)
    x = np.random.default_rng(4).uniform(0.05, 0.55, b.n_design)
    # e = 1e-4: the projected design has O(e^2) truncation of ~5e-4 relative at e = 1e-3
    ev = _fd_check(b, x, MultiLevelProjection(tuple(cfg.levels), 4.0), n_cells=4, e=1e-4)
    assert ev.transient is not None and len(ev.transient["t"]) == len(cfg.time_points()) - 1


@pytest.mark.parametrize("case", ["a_linear_uniform", "b_radiation", "e_T_dependent"])
def test_fv_transient_energy_is_conserved(case):
    over = dict(CASES[case])
    cfg = _transient(over.pop("analysis", None), **over)
    b = FVBackend(cfg)
    ev = b.evaluate(np.random.default_rng(1).uniform(0, 0.6, b.n_design), None, need_grad=False)
    tr = ev.transient
    balance = tr["energy_in"] - tr["energy_out"] - tr["energy_stored"]
    assert abs(balance) <= 1e-9 * tr["energy_in"]
    assert tr["T_max_trace"].max() == pytest.approx(ev.T_max)
    assert ev.T_ks >= ev.T_max - 1e-9  # sum-form space-time KS is an upper bound


def test_space_time_ks_converges_with_refinement():
    """dt/tau weights: halving dt leaves the KS bias T_KS - T_max nearly unchanged.

    With unit weights per step the bias would grow by log(2)/beta for every halving of dt.
    """
    bias = []
    for dt in (0.02, 0.01):
        b = FVBackend(_transient({"dt": dt, "t_end": 0.2}, **LINEAR))
        ev = b.evaluate(np.full(b.n_design, 0.3), None, need_grad=False)
        bias.append(ev.T_ks - ev.T_max)
    assert abs(bias[0] - bias[1]) < 0.25 * np.log(2.0) / b.ks_beta


def test_linear_transient_factorizes_once_per_step_length():
    b = FVBackend(_transient(None, **LINEAR))
    x = np.full(b.n_design, 0.3)
    b.n_factorizations = 0
    b.evaluate(x, None)
    assert b.n_factorizations == 1           # one dt -> one LU for the primal AND the reverse sweep
    b2 = FVBackend(_transient({"time_steps": [0.05, 0.1, 0.2, 0.3]}, **LINEAR))
    b2.n_factorizations = 0
    b2.evaluate(np.full(b2.n_design, 0.3), None)
    assert b2.n_factorizations == 2          # dt = 0.05 and 0.1


def test_transient_power_waveform_drives_the_trace():
    b = FVBackend(_transient(None, **LINEAR))
    tr = b.evaluate(np.full(b.n_design, 0.3), None, need_grad=False).transient
    on = tr["t"] <= 0.15 + 1e-12
    assert np.all(tr["step_power_scale"][on] == pytest.approx(2.0))
    assert np.all(tr["step_power_scale"][~on] == pytest.approx(0.4))
    assert tr["t_peak"] == pytest.approx(0.15)   # heating stops when the pulse ends


def test_stage0_transient_uniform_sweep():
    from unittest.mock import patch

    cfg = _transient({"bound_samples": 4}, **LINEAR)
    b = FVBackend(cfg)
    with patch.object(b, "evaluate", wraps=b.evaluate) as evaluate:
        pre = prechecks(b, cfg, "problem2")
    sweep = pre["uniform_sweep"]
    assert len(sweep) == 4 and sweep[0][0] == 0.0
    assert evaluate.call_count == len(sweep)
    assert [float(call.args[0][0]) for call in evaluate.call_args_list] == [row[0] for row in sweep]
    assert pre["T_KS_vmax"] == sweep[-1][2]
    assert pre["T_max_best"] == pytest.approx(min(row[1] for row in sweep))
    assert pre["analysis"] == "transient"


def test_stage0_transient_sweep_uses_the_effective_ks_beta():
    cfg = _transient({"bound_samples": 4}, optimization={"ks_beta": 0.5, "ks_beta_max": 50}, **LINEAR)
    backend = FVBackend(cfg)
    pre = prechecks(backend, cfg, "problem1")
    assert pre["ks_beta_effective"] > cfg.ks_beta
    reference = FVBackend(cfg)
    reference.configure_ks_beta(pre["ks_beta_effective"])
    sweep = pre["uniform_sweep"]
    for v, peak, ks in sweep:
        ev = reference.evaluate(np.full(reference.n_design, v), need_grad=False, apply_filter=False)
        assert ks == pytest.approx(ev.T_ks, abs=1e-8)
        assert peak == pytest.approx(ev.T_max, abs=1e-8)
    assert pre["T_KS_Cu"] == sweep[0][2]
    assert pre["T_KS_vmax"] == sweep[-1][2]
    assert pre["T_KS_best"] == next(ks for v, _, ks in sweep if v == pre["v_best"])


# ----------------------------------------------------------------- CAD FEM
@pytest.mark.parametrize("analysis", [
    {},
    {"initial_condition": "steady", "baseline_power_scale": 0.5},
    {"time_steps": [0.02, 0.05, 0.1, 0.2]},
])
def test_cad_transient_adjoint_fd_and_energy(analysis):
    a = {"type": "transient", "t_end": 0.2, "dt": 0.04, "ks_time_scale": 0.04, **analysis}
    b, cfg = cad_backend({"analysis": a, "power": {"waveform": PULSE}})
    x = np.random.default_rng(6).uniform(0.05, 0.55, b.n_design)
    _fd_check(b, x, None, n_cells=4)
    tr = b.evaluate(x, None, need_grad=False).transient
    assert abs(tr["energy_in"] - tr["energy_out"] - tr["energy_stored"]) <= 1e-9 * tr["energy_in"]


def test_cad_transient_temperature_dependent_fd():
    b, cfg = cad_backend({"analysis": {"type": "transient", "t_end": 0.12, "dt": 0.04, "ks_time_scale": 0.04},
                          "materials": {"kd_T_exponent": -1.0, "cp_d": [510.0, 1.5]},
                          "power": {"waveform": PULSE}})
    x = np.random.default_rng(8).uniform(0.05, 0.55, b.n_design)
    _fd_check(b, x, None, n_cells=3)


def test_saved_card_curves_transient_adjoint_and_balance():
    curves = {"k": {"kind": "table", "points": [[240,155],[299,145],[900,90]]},
              "rho": {"kind": "table", "points": [[240,2350],[300,2325],[900,2200]]},
              "cp": {"kind": "polynomial", "range_K": [250,900], "reference_K": 295, "coefficients": [700,1,.001]}}
    b, _ = cad_backend({"analysis": {"type":"transient", "t_end":.12, "dt":.04, "ks_time_scale":.04}},
                       parts={1: {"role":"chip", "curves":curves}, 2: {"role":"heatsink"}})
    x = np.random.default_rng(8).uniform(.05,.55,b.n_design)
    result = _fd_check(b,x,None,n_cells=2)
    trace = result.transient
    assert trace["energy_in"] - trace["energy_out"] == pytest.approx(trace["energy_stored"], rel=1e-9)
    mat = b.curve_groups[0][1]
    assert mat.conductivity_at(299)[0] == pytest.approx(145)
    assert (mat.enthalpy(301.001)-mat.enthalpy(300.999))/.002 == pytest.approx(mat.rho_cp(301))
    with pytest.raises(ValueError, match="outside material range"):
        mat.conductivity_at(249)
