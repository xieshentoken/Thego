"""Finite-difference verification of the adjoint sensitivities (coarse 3D mesh).

The Python reference backend is always tested.  The OpenFOAM solver
``gradThermalOptFoam`` is tested with the identical procedure when it is on
PATH (compile with ``wmake`` in solver/gradThermalOptFoam), and is
additionally cross-checked against the Python backend on the same mesh.
"""
import re
import shutil
from pathlib import Path

import numpy as np
import pytest

from optimizer.fv_backend import FVBackend
from optimizer.projection import MultiLevelProjection

from .conftest import coarse_cfg


def _fd_check(backend, x, proj, apply_filter=True, n_cells=6, e=1e-3, seed=0):
    ev = backend.evaluate(x, proj, apply_filter=apply_filter)
    rng = np.random.default_rng(seed)
    # 1) directional derivative along a random direction (robust, all cells at once)
    d = rng.standard_normal(backend.n_design)
    fp = backend.evaluate(x + e * d, proj, need_grad=False, apply_filter=apply_filter)
    fm = backend.evaluate(x - e * d, proj, need_grad=False, apply_filter=apply_filter)
    fd_T = (fp.T_ks - fm.T_ks) / (2 * e)
    fd_V = (fp.V_dia - fm.V_dia) / (2 * e)
    assert ev.dTks_dx @ d == pytest.approx(fd_T, rel=2e-4)
    # V is linear in x unless the projection is active (then O(e^2) FD truncation)
    assert ev.dV_dx @ d == pytest.approx(fd_V, rel=2e-4 if proj is not None and proj.active else 1e-8)
    # 2) individual cells with the largest sensitivities
    for i in np.argsort(-np.abs(ev.dTks_dx))[:n_cells]:
        xp, xm = x.copy(), x.copy()
        xp[i] += e
        xm[i] -= e
        fd = (backend.evaluate(xp, proj, need_grad=False, apply_filter=apply_filter).T_ks
              - backend.evaluate(xm, proj, need_grad=False, apply_filter=apply_filter).T_ks) / (2 * e)
        assert ev.dTks_dx[i] == pytest.approx(fd, rel=2e-3)
    return ev


@pytest.mark.parametrize("radiation", [False, True])
@pytest.mark.parametrize("beta", [None, 4.0])
def test_python_adjoint_fd(radiation, beta):
    cfg = coarse_cfg(exterior={"radiation": radiation, "emissivity": 0.9})
    b = FVBackend(cfg)
    x = np.random.default_rng(1).uniform(0.05, 0.55, b.n_design)
    proj = MultiLevelProjection(tuple(cfg.levels), beta)
    ev = _fd_check(b, x, proj)
    assert np.all(ev.dTks_dx <= 1e-12)  # more diamond never heats the chip
    assert np.all(ev.dV_dx >= 0)


def test_python_adjoint_fd_without_filter():
    cfg = coarse_cfg(optimization={"filter_radius": 0.0})
    b = FVBackend(cfg)
    x = np.random.default_rng(2).uniform(0.05, 0.55, b.n_design)
    _fd_check(b, x, None)
    _fd_check(b, x, None, apply_filter=False)


def test_python_energy_balance(cfg):
    b = FVBackend(cfg)
    ev = b.evaluate(np.full(b.n_design, 0.3), None, need_grad=False)
    T, k = ev.fields["T"], ev.fields["kappa"]
    q, *_ = b._boundary_flux(T[b.bC], k[b.bC])
    assert (b.bA * q).sum() == pytest.approx(b.Qcell.sum(), rel=1e-9)
    assert b.Qcell.sum() == pytest.approx(cfg["power"]["Q_chip"], rel=1e-12)


# ---------------------------------------------------------------- OpenFOAM
needs_openfoam = pytest.mark.skipif(
    shutil.which("gradThermalOptFoam") is None or shutil.which("blockMesh") is None,
    reason="OpenFOAM / gradThermalOptFoam not available on PATH",
)


def test_openfoam_steady_operators_keep_positive_diffusion_form():
    """Numerical parity alone cannot distinguish opposite signs of an entire system."""
    solver = Path(__file__).resolve().parents[1] / "solver/gradThermalOptFoam/gradThermalOptFoam.C"
    source = re.sub(r"\s+", "", solver.read_text())
    for matrix, field, rhs in (
        ("TEqn", "T", "scale*qVol"),
        ("lEqn", "lambda", "ksSrc"),
        ("l0", "lambda", "ksSrc"),
    ):
        assert f"fvScalarMatrix{matrix}(-fvm::laplacian(kappaf,{field})=={rhs});" in source


@needs_openfoam
def test_pure_copper_fixed_recipe_native_tables(tmp_path):
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(optimization={"v_max": 0, "problem2": {"levels": [0]}})
    native = OpenFOAMBackend(cfg, tmp_path / "pure-cu")
    python = FVBackend(cfg)
    expected = python.evaluate(np.zeros(python.n_design), None, need_grad=False)
    result = native.evaluate(np.zeros(native.n_design), None, need_grad=False)
    assert result.T_max == pytest.approx(expected.T_max, abs=1e-6)
    assert result.V_dia == 0 and np.all(result.vd_phys == 0)


@needs_openfoam
@pytest.mark.parametrize("transient", [False, True])
def test_native_pure_diamond_and_adjacent_composite(tmp_path, transient):
    from optimizer.openfoam_backend import OpenFOAMBackend
    from scipy.spatial import cKDTree

    analysis = {"type": "transient", "t_end": 0.2, "dt": 0.04} if transient else {"type": "steady"}
    cfg = coarse_cfg(optimization={"v_max": 1., "problem2": {"levels": [0, 0.5, 1]}},
                     materials={"porosity_max": 0.08, "k_d": 1650.}, analysis=analysis)
    native = OpenFOAMBackend(cfg, tmp_path / "pure-diamond")
    python = FVBackend(cfg)
    _, idx = cKDTree(python.centre[python.hs]).query(native.centre[native.hs])
    below = np.nextafter(1., 0.)
    # Include copper, adjacent composite and pure insert in a single solve.
    x = np.resize([0., below, 1.], python.n_design)
    actual = native.evaluate(x[idx], apply_filter=False)
    expected = python.evaluate(x, apply_filter=False)
    np.testing.assert_array_equal(actual.vd_phys, x[idx])
    np.testing.assert_allclose(actual.fields["kappa"][native.hs], expected.fields["kappa"][python.hs][idx])
    assert max(actual.fields["kappa"][native.hs][x[idx] == below]) < cfg.material.k_d
    assert np.all(actual.fields["kappa"][native.hs][x[idx] == 1.] == cfg.material.k_d)
    assert actual.T_max == pytest.approx(expected.T_max, abs=1e-6)
    if transient:
        np.testing.assert_allclose(actual.transient["T_max_trace"], expected.transient["T_max_trace"], atol=1e-6)
    for fraction in [below, 1.]:
        result = native.evaluate(np.full(native.n_design, fraction), need_grad=False)
        np.testing.assert_array_equal(result.vd_phys, fraction)
        np.testing.assert_allclose(result.fields["kappa"][native.hs], cfg.material.kappa(fraction))


@needs_openfoam
def test_native_separate_composite_cap_and_insert(tmp_path):
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(optimization={"composite_v_max": .65, "allow_pure_diamond": True,
                                   "problem2": {"levels": [0., .3, .65, 1.]}},
                     materials={"composite_model": "lfa_table", "lfa_table": [[.3, 500.], [.65, 730.]],
                                "porosity_max": .02, "k_d": 1650.})
    native = OpenFOAMBackend(cfg, tmp_path / "separate")
    recipes = np.resize([0., .3, .65, 1.], native.n_design)
    result = native.evaluate(recipes, need_grad=False)
    np.testing.assert_array_equal(result.vd_phys, recipes)
    np.testing.assert_allclose(result.fields["kappa"][native.hs], cfg.material.kappa(recipes), rtol=1e-6)
    assert np.all(result.fields["kappa"][native.hs][recipes == 1.] == 1650.)
    with pytest.raises(ValueError):
        native.evaluate(np.full(native.n_design, np.nextafter(.65, 1.)), need_grad=False)


@needs_openfoam
def test_native_fixed_diamond_with_partial_lfa_table(tmp_path):
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(optimization={"v_min": 1, "v_max": 1, "problem2": {"levels": [0, 1]}},
                     materials={"composite_model": "lfa_table", "lfa_table": [[0.5, 530.]], "k_d": 1700.})
    native = OpenFOAMBackend(cfg, tmp_path / "binary-lfa")
    raw = np.resize([0., 1.], native.n_design)
    result = native.evaluate(raw, need_grad=False)
    np.testing.assert_array_equal(result.vd_phys, raw)
    np.testing.assert_allclose(result.fields["kappa"][native.hs], np.where(raw == 1., 1700., cfg.material.k_cu))


@needs_openfoam
@pytest.mark.parametrize("beta", [None, 4.0])
def test_openfoam_adjoint_fd(tmp_path, beta):
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(exterior={"radiation": True})
    b = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    x = np.random.default_rng(1).uniform(0.05, 0.55, b.n_design)
    _fd_check(b, x, MultiLevelProjection(tuple(cfg.levels), beta), n_cells=3)


@needs_openfoam
def test_openfoam_matches_python_backend(tmp_path):
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(exterior={"radiation": True})
    of = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    py = FVBackend(cfg)
    assert of.n_cells == py.n_cells and of.n_design == py.n_design
    # map by cell centre (cell orderings differ)
    from scipy.spatial import cKDTree

    hs_of = of.centre[of.hs]
    hs_py = py.centre[py.hs]
    _, idx = cKDTree(hs_py).query(hs_of)
    x_py = 0.3 + 0.25 * np.sin(300.0 * hs_py[:, 0]) * np.cos(200.0 * hs_py[:, 1])
    e_py = py.evaluate(x_py, None)
    e_of = of.evaluate(x_py[idx], None)
    assert e_of.T_ks == pytest.approx(e_py.T_ks, abs=1e-6)
    assert e_of.T_max == pytest.approx(e_py.T_max, abs=1e-6)
    assert e_of.V_dia == pytest.approx(e_py.V_dia, rel=1e-10)
    np.testing.assert_allclose(e_of.dTks_dx, e_py.dTks_dx[idx], rtol=1e-5, atol=1e-12)


_OF_TRANSIENT = {"analysis": {"type": "transient", "t_end": 0.2, "dt": 0.04, "ks_time_scale": 0.04,
                              "initial_condition": "steady", "baseline_power_scale": 0.3},
                 "power": {"waveform": {"type": "pulse", "t_on": 0.0, "t_off": 0.1, "peak_scale": 2.0,
                                        "base_scale": 0.3}},
                 "materials": {"composite_model": "dem", "porosity_max": 0.03}}


@needs_openfoam
def test_openfoam_transient_adjoint_fd(tmp_path):
    """v0.04 C++ transient: reverse sweep incl. capacity term and steady-start adjoint."""
    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(exterior={"radiation": True}, **_OF_TRANSIENT)
    b = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    x = np.random.default_rng(1).uniform(0.05, 0.55, b.n_design)
    _fd_check(b, x, None, n_cells=3)


@needs_openfoam
def test_openfoam_transient_matches_python_backend(tmp_path):
    from scipy.spatial import cKDTree

    from optimizer.openfoam_backend import OpenFOAMBackend

    cfg = coarse_cfg(exterior={"radiation": True}, **_OF_TRANSIENT)
    of, py = OpenFOAMBackend(cfg, tmp_path / "ofcase"), FVBackend(cfg)
    _, idx = cKDTree(py.centre[py.hs]).query(of.centre[of.hs])
    hs_py = py.centre[py.hs]
    x_py = 0.3 + 0.25 * np.sin(300.0 * hs_py[:, 0]) * np.cos(200.0 * hs_py[:, 1])
    e_py, e_of = py.evaluate(x_py, None), of.evaluate(x_py[idx], None)
    # kappa/rho_cp come from 401-point Hermite tables in C++ (relative error ~1e-13)
    assert e_of.T_ks == pytest.approx(e_py.T_ks, abs=1e-6)
    np.testing.assert_allclose(e_of.transient["T_max_trace"], e_py.transient["T_max_trace"], atol=1e-6)
    np.testing.assert_allclose(e_of.transient["Q_out_trace"], e_py.transient["Q_out_trace"], rtol=1e-6)
    assert e_of.transient["t_peak"] == pytest.approx(e_py.transient["t_peak"])
    np.testing.assert_allclose(e_of.dTks_dx, e_py.dTks_dx[idx], rtol=1e-5, atol=1e-12)


@needs_openfoam
@pytest.mark.parametrize("form", ["sum", "mean"])
def test_openfoam_transient_window_accepts_final_step_and_rejects_empty_window(tmp_path, form):
    import subprocess

    from optimizer.openfoam_backend import OpenFOAMBackend

    end = _OF_TRANSIENT["analysis"]["t_end"]
    settings = {**_OF_TRANSIENT, "analysis": {**_OF_TRANSIENT["analysis"], "ks_window_start": end}}
    cfg = coarse_cfg(optimization={"ks_form": form}, **settings)
    of = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    result = of.evaluate(np.full(of.n_design, 0.25))
    assert np.isfinite(result.T_ks)
    assert result.transient["t_peak"] == pytest.approx(end)
    assert result.T_max == pytest.approx(result.transient["T_max_trace"][-1])

    # A hand-edited OpenFOAM dictionary bypasses the Python config validator.
    dictionary = of.case / "system" / "optimizationDict"
    text, count = re.subn(r"(?m)^ksWindowStart\s+[^;]+;", f"ksWindowStart {end + 0.01};",
                          dictionary.read_text())
    assert count == 1
    dictionary.write_text(text)
    run = subprocess.run([of.exe_solver, "-case", str(of.case)], capture_output=True, text=True, timeout=30)
    assert run.returncode != 0
    assert "the KS time window contains no time step" in run.stderr + run.stdout
