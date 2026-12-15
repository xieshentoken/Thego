"""Exercise the OpenFOAM backend's Python side without an OpenFOAM installation.

Stand-in ``blockMesh`` / ``gradThermalOptFoam`` executables are generated that
honour the same file contract as the real solver (meshInfo/*.dat, 0/ inputs,
system/optimizationDict, 1/ outputs, optResults.dat) but compute with the
Python reference backend in a *permuted* cell order.  This verifies case
writing, field formatting/parsing, patch splitting and cell ordering of
``optimizer.openfoam_backend``.  The physics of the real C++ solver is tested
by ``test_adjoint_fd.py`` when OpenFOAM is available.
"""
import json
import os
import shlex
import stat
import sys
import textwrap

import numpy as np
import pytest

from optimizer.fv_backend import FVBackend
from optimizer.mma_driver import finalize, prechecks, run_problem2
from optimizer.openfoam_backend import OpenFOAMBackend
from optimizer.projection import MultiLevelProjection

from .conftest import COARSE, ROOT, coarse_cfg

FAKE_SOLVER = textwrap.dedent('''\
    import os, re, sys
    from pathlib import Path
    sys.path.insert(0, {root!r})
    import numpy as np
    from optimizer.config import load_config
    from optimizer.fv_backend import FVBackend
    from optimizer.geometry import PATCH_NAMES
    from optimizer.openfoam_io import read_internal_field, read_patch_values, write_vol_scalar_field
    from optimizer.projection import MultiLevelProjection

    case = Path(sys.argv[sys.argv.index("-case") + 1])
    b = FVBackend(load_config(os.environ["FAKE_FOAM_CONFIG"]))
    n = b.n_cells
    perm = np.random.default_rng(7).permutation(n)   # "OpenFOAM" cell i = python cell perm[i]
    if "-writeMeshInfo" in sys.argv:
        d = case / "meshInfo"; d.mkdir(exist_ok=True)
        np.savetxt(d / "cells.dat", np.column_stack([b.centre[perm], b.V[perm], b.zone[perm]]),
                   header="cx cy cz V zoneId")
        for code, name in PATCH_NAMES.items():
            m = np.nonzero(b.bpatch == code)[0][::-1]          # reversed face order
            np.savetxt(d / f"patch_{{name}}.dat",
                       np.column_stack([b.bcentre[m], b.bnormal[m], b.bA[m]]), header="cx cy cz nx ny nz magSf")
        sys.exit(0)

    # the frozen exterior data written by the backend must match, face by face
    for code, name in PATCH_NAMES.items():
        m = np.nonzero(b.bpatch == code)[0][::-1]
        for fld, ref in (("hExt", b.h), ("TrefExt", b.Tref), ("epsExt", b.eps)):
            got = read_patch_values(case / "0" / fld, name, len(m))
            assert np.allclose(got, ref[m], rtol=1e-11, atol=1e-12), (fld, name)
    q = read_internal_field(case / "0" / "qVol", n)
    assert np.allclose(q, b.q[perm], rtol=1e-11)

    od = (case / "system" / "optimizationDict").read_text()
    flag = lambda key: re.search(key + r"\\s+(true|false);", od).group(1) == "true"
    num = lambda key: float(re.search(r"\\b" + key + r"\\s+([-+0-9.eE]+);", od).group(1))
    lst = lambda key: np.array(re.search(key + r"\\s+\\(([^)]*)\\)", od).group(1).split(), dtype=float)
    levels = tuple(float(v) for v in re.search(r"levels\\s+\\(([^)]*)\\)", od).group(1).split())
    # material tables: kappa(v), rho_cp(v) with exact derivatives (what the C++ interpolates)
    for name, f, df in (("kappaTable", b.mat.kappa, b.mat.dkappa), ("capacityTable", b.mat.rho_cp, b.mat.drho_cp)):
        blk = re.search(name + r"\\s*\\{{([^}}]*)\\}}", od).group(1)
        tv, tf, tdf = (np.array(re.search(k + r"\\s+\\(([^)]*)\\)", blk).group(1).split(), dtype=float)
                       for k in ("v", "f", "df"))
        assert np.allclose(tf, f(tv), rtol=1e-13) and np.allclose(tdf, df(tv), rtol=1e-12), name
    b.ks_beta = num("ksBeta")
    if flag("transient"):
        assert np.allclose(lst("times"), b.cfg.time_points(), rtol=1e-14)
        assert np.allclose(lst("powerScale"), b.cfg.step_power_scale(b.cfg.time_points()), rtol=1e-14)
    proj = MultiLevelProjection(levels, num("beta")) if flag("active") else None
    adj = flag("computeAdjoint")
    vd = np.empty(n); vd[perm] = read_internal_field(case / "0" / "vd", n)
    ev = b.evaluate(vd[b.hs], proj, need_grad=adj, apply_filter=flag("applyFilter"))

    out = case / "1"; out.mkdir()
    full = lambda a: a[perm]
    def hsfield(vals):
        f = np.zeros(n); f[b.hs] = vals; return full(f)
    pt = {{p: {{"type": "zeroGradient"}} for p in PATCH_NAMES.values()}}
    fields = {{"T": full(ev.fields["T"]), "kappa": full(ev.fields["kappa"]),
              "vdFilt": full(ev.fields["vd_filt"]), "vdPhys": full(ev.fields["vd_phys"])}}
    if adj:
        fields.update(lambda_=full(ev.fields.get("lambda", np.zeros(n))), dTKSdvd=hsfield(ev.dTks_dx),
                      dVdvd=hsfield(ev.dV_dx))
    extra = ""
    if ev.transient is not None:
        tr = ev.transient
        fields["T_end"] = full(ev.fields["T_end"])
        np.savetxt(case / "transientTrace.dat", np.column_stack([tr["t"], tr["step_power_scale"], tr["T_max_trace"],
                   tr["T_ks_trace"], tr["Q_out_trace"]]), header="t powerScale T_max T_KS Q_out", fmt="%.17g")
        extra = f"t_peak {{float(tr['t_peak'])!r}}\\nenergy_stored {{float(tr['energy_stored'])!r}}\\n"
    for k, v in fields.items():
        k = k.rstrip("_")
        write_vol_scalar_field(out / k, k, "[0 0 0 0 0 0 0]", v, pt)
    (case / "optResults.dat").write_text(
        f"T_KS {{float(ev.T_ks)!r}}\\nT_max {{float(ev.T_max)!r}}\\nV_dia {{float(ev.V_dia)!r}}\\n" + extra + "nonlinearIterations 1\\n")
''')


TRANSIENT = {"analysis": {"type": "transient", "t_end": 0.3, "dt": 0.05, "ks_time_scale": 0.05},
             "power": {"waveform": {"type": "pulse", "t_on": 0.0, "t_off": 0.12, "peak_scale": 2.0,
                                    "base_scale": 0.5}}}


def _fake_foam(tmp_path, monkeypatch, overrides=None):
    from optimizer.config import _deep_merge

    raw = _deep_merge(COARSE, overrides or {})
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(raw))
    monkeypatch.setenv("FAKE_FOAM_CONFIG", str(cfg_path))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exes = {}
    solver = bindir / "solver.py"
    solver.write_text(FAKE_SOLVER.format(root=str(ROOT)))
    invocation = shlex.join([sys.executable, str(solver)])
    for name, body in (("gradThermalOptFoam", f'#!/bin/sh\nexec {invocation} "$@"\n'),
                       ("blockMesh", "#!/bin/sh\nexit 0\n")):
        p = bindir / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        exes[name] = str(p)
    return coarse_cfg(**(overrides or {}),
                      openfoam={"solver": exes["gradThermalOptFoam"], "blockMesh": exes["blockMesh"]})


@pytest.fixture
def fake_foam(tmp_path, monkeypatch):
    return _fake_foam(tmp_path, monkeypatch)


def test_openfoam_backend_plumbing(fake_foam, tmp_path):
    cfg = fake_foam
    of = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    py = FVBackend(cfg)
    assert of.n_cells == py.n_cells and of.n_design == py.n_design
    for name in ("blockMeshDict", "controlDict", "fvSchemes", "fvSolution", "optimizationDict"):
        assert (tmp_path / "ofcase" / "system" / name).exists()

    perm = np.random.default_rng(7).permutation(py.n_cells)  # same permutation as the fake
    loc = -np.ones(py.n_cells, dtype=int)
    loc[py.hs] = np.arange(py.n_design)
    idx = loc[perm[of.hs]]  # OpenFOAM design index -> python design index
    assert np.all(idx >= 0)

    x_py = np.random.default_rng(3).uniform(0.05, 0.55, py.n_design)
    proj = MultiLevelProjection(tuple(cfg.levels), 8.0)
    e_py = py.evaluate(x_py, proj)
    e_of = of.evaluate(x_py[idx], proj)
    assert e_of.T_ks == pytest.approx(e_py.T_ks, abs=1e-9)
    assert e_of.V_dia == pytest.approx(e_py.V_dia, rel=1e-11)
    np.testing.assert_allclose(e_of.dTks_dx, e_py.dTks_dx[idx], rtol=1e-9, atol=1e-18)
    np.testing.assert_allclose(e_of.dV_dx, e_py.dV_dx[idx], rtol=1e-9)
    np.testing.assert_allclose(e_of.vd_phys, e_py.vd_phys[idx], rtol=1e-10, atol=1e-14)

    e2 = of.evaluate(x_py[idx], None, need_grad=False, apply_filter=False)
    assert e2.dTks_dx is None
    np.testing.assert_allclose(e2.vd_phys, x_py[idx], rtol=1e-11)


def test_openfoam_backend_drives_optimizer(fake_foam, tmp_path, monkeypatch):
    cfg = fake_foam
    of = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    pre = prechecks(of, cfg, "problem2")
    res = run_problem2(of, cfg, pre, max_iter=6)
    assert res.history[-1].T_KS < res.history[0].T_KS
    monkeypatch.setattr(of, "export_vtk", lambda path, ev, x=None: path)  # foamToVTK not faked
    s = finalize(of, cfg, res, tmp_path / "out")
    assert s["verified_final"]["constraint_satisfied"] in (True, False)
    assert os.path.exists(tmp_path / "out" / "vd_final_problem2.csv")


def _design_index(of, py):
    perm = np.random.default_rng(7).permutation(py.n_cells)
    loc = -np.ones(py.n_cells, dtype=int)
    loc[py.hs] = np.arange(py.n_design)
    return loc[perm[of.hs]]


def test_openfoam_transient_plumbing(tmp_path, monkeypatch):
    """v0.04: time grid, step power, traces, t_peak, T_end and gradients pass through the case files."""
    cfg = _fake_foam(tmp_path, monkeypatch, TRANSIENT)
    assert cfg.transient
    of = OpenFOAMBackend(cfg, tmp_path / "ofcase")
    od = (tmp_path / "ofcase" / "system" / "optimizationDict").read_text()
    assert "transient       true;" in od and "capacityTable" in od and "kdEff" not in od
    py = FVBackend(cfg)
    idx = _design_index(of, py)
    x = np.random.default_rng(5).uniform(0.05, 0.55, py.n_design)
    e_py = py.evaluate(x, None)
    e_of = of.evaluate(x[idx], None)
    assert e_of.T_ks == pytest.approx(e_py.T_ks, abs=1e-9)
    np.testing.assert_allclose(e_of.dTks_dx, e_py.dTks_dx[idx], rtol=1e-8, atol=1e-16)
    tp, to = e_py.transient, e_of.transient
    assert to["t_peak"] == pytest.approx(tp["t_peak"])
    for key in ("t", "step_power_scale", "T_max_trace", "T_ks_trace", "Q_out_trace", "power_scale"):
        np.testing.assert_allclose(to[key], tp[key], rtol=1e-12, err_msg=key)
    for key in ("energy_in", "energy_out", "energy_stored"):
        assert to[key] == pytest.approx(tp[key], rel=1e-9), key
    assert "T_end" in e_of.fields and {"rho", "cp", "cte_ppm"} <= set(e_of.fields)


def test_openfoam_ks_beta_reaches_solver(fake_foam, tmp_path):
    of = OpenFOAMBackend(fake_foam, tmp_path / "ofcase")
    x = np.full(of.n_design, 0.3)
    e1 = of.evaluate(x, None, need_grad=False)
    of.configure_ks_beta(of.ks_beta * 4)
    e2 = of.evaluate(x, None, need_grad=False)
    assert e2.T_ks < e1.T_ks  # sum-form KS tightens towards T_max as beta grows
    assert "ksBeta          %.12g;" % of.ks_beta in (tmp_path / "ofcase" / "system" / "optimizationDict").read_text()


@pytest.mark.parametrize("materials", [
    {"kd_T_exponent": -1.0},
    {"cp_chip": [700.0, 0.1]},
    {"tim1": {"cp": [1000.0, 0.1]}},
])
def test_openfoam_rejects_temperature_dependent_properties(fake_foam, tmp_path, materials):
    from optimizer.openfoam_backend import OpenFOAMError

    cfg = coarse_cfg(materials=materials, openfoam=fake_foam.raw["openfoam"])
    with pytest.raises(OpenFOAMError, match="Python backend"):
        OpenFOAMBackend(cfg, tmp_path / "ofcase")
    assert not (tmp_path / "ofcase").exists()


def test_demo_openfoam_solution_uses_canonical_solver_settings():
    from optimizer.openfoam_backend import FV_SOLUTION

    assert (ROOT / "tests/fixtures/cases/demo_heatsink_3d/system/fvSolution").read_text() == FV_SOLUTION
