"""MMA on an analytic problem, and short end-to-end runs of both problems + CLI."""
import json

import numpy as np
import pytest

from optimizer.fv_backend import FVBackend
from optimizer.mma import MMA
from optimizer.mma_driver import finalize, prechecks, run_problem1, run_problem2
from optimizer.openfoam_backend import block_mesh_dict
from optimizer.geometry import build_layout
from optimizer.run import main

from .conftest import COARSE


@pytest.mark.parametrize("x0", [2.0, 15.0])  # infeasible and feasible starts
def test_mma_analytic(x0):
    # min sum(x)  s.t.  sum(a/x) <= 1  ->  x_j = sqrt(a_j) * sum(sqrt(a))  (in [4.3, 10.5])
    a = np.array([1.0, 2.0, 0.5, 3.0, 1.5])
    x_opt = np.sqrt(a) * np.sqrt(a).sum()
    n = len(a)
    mma = MMA(n, 1.0, 20.0, move=0.5)
    x = np.full(n, x0)
    for _ in range(300):
        g = (a / x).sum() - 1.0
        xn = mma.update(x, x.sum(), np.ones(n), g, -a / x**2)
        if np.max(np.abs(xn - x)) < 1e-9:
            x = xn
            break
        x = xn
    np.testing.assert_allclose(x, x_opt, rtol=1e-8)
    assert (a / x).sum() <= 1.0 + 1e-9


def test_problem1_end_to_end(cfg, tmp_path):
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem1")
    res = run_problem1(b, cfg, pre)
    h = res.history
    assert h[0].V_frac == pytest.approx(1.0)
    assert h[-1].V_frac < 0.9  # diamond is removed ...
    assert res.ev.T_ks <= pre["K_j"] + 0.05  # ... while (nearly) respecting the limit
    s = finalize(b, cfg, res, tmp_path)
    assert s["verified_final"]["T_KS"] == pytest.approx(res.ev.T_ks, abs=1e-9)  # continuous: no snapping
    assert (tmp_path / "result_problem1.vtk").stat().st_size > 0
    assert (tmp_path / "history_problem1.csv").read_text().count("\n") == len(h) + 1


def test_problem2_end_to_end(cfg, tmp_path):
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem2")
    res = run_problem2(b, cfg, pre)
    h = res.history
    assert h[-1].T_KS < h[0].T_KS  # redistribution beats the uniform start
    assert any(r.phase == "proj" and r.beta_proj == 16.0 for r in h)
    assert h[-1].grayness < h[0].grayness
    assert res.ev.V_dia * 1e9 <= pre["V_budget_mm3"] * 1.002
    s = finalize(b, cfg, res, tmp_path)
    levels = [float(k) for k in s["bom"]["composite_volume_per_level_mm3"]]
    assert levels == cfg.levels
    vd = np.loadtxt(tmp_path / "vd_final_problem2.csv", delimiter=",", skiprows=1)[:, 4]
    assert set(np.round(vd, 12)) <= set(cfg.levels)


def test_cli(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(COARSE))
    out = tmp_path / "out"
    assert main(["--config", str(cfg_path), "--mode", "problem2", "--max-iter", "6", "--out", str(out)]) == 0
    s = json.loads((out / "summary_problem2.json").read_text())
    assert s["mode"] == "problem2" and s["backend"] == "python"
    bad = json.loads(json.dumps(COARSE))
    bad["materials"] = {"d_um": 1.0}
    cfg_path.write_text(json.dumps(bad))
    assert main(["--config", str(cfg_path), "--mode", "problem1", "--out", str(out)]) == 3


def test_cli_logs_voxel_design_variable_count(tmp_path, caplog):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({**COARSE, "manufacturing": {"design_voxel_size_mm": 4.0}}))
    caplog.set_level("INFO", logger="optimizer")
    out = tmp_path / "out"
    assert main(["--config", str(cfg_path), "--mode", "problem2", "--max-iter", "2", "--out", str(out)]) == 0
    pre = json.loads((out / "summary_problem2.json").read_text())["stage0"]
    assert f"{pre['n_cells']} cells, {pre['n_voxels']} design voxels | exterior model" in caplog.text


def test_blockmesh_dict_matches_python_mesh(cfg):
    import re

    lay = build_layout(cfg)
    txt = block_mesh_dict(lay)
    cells = sum(int(a) * int(b) * int(c) for a, b, c in re.findall(r"\) \w+ \((\d+) (\d+) (\d+)\)", txt))
    assert cells == FVBackend(cfg).n_cells
    assert "defaultPatch" in txt and "chipBottom" in txt
