import numpy as np
import pytest

from optimizer.config import ConfigError
from optimizer.fv_backend import FVBackend
from optimizer.material_gradient import Gradient, xy_edges
from optimizer.mma_driver import finalize, prechecks, run_problem2
from optimizer.projection import MultiLevelProjection
from optimizer.voxel_map import VoxelBackend

from .conftest import coarse_cfg


def setup_mode(mode="hard", jump=20):
    opt = {"levels": [0, 0.2, 0.4, 0.6, 0.8], "xy_gradient": {"mode": mode, "jump_pp": jump, "weight_K": 2}}
    cfg = coarse_cfg(
        manufacturing={"design_voxel_size_mm": 4.0, "rve_policy": "off"},
        optimization={"problem2": opt, "v_max": 0.8, "composite_v_max": 0.8, "allow_pure_diamond": False},
    )
    return VoxelBackend(FVBackend(cfg), cfg), cfg


def test_in_plane_faces():
    a, b, area = xy_edges(
        np.array([0, 1, 0, 2, -1]),
        np.array([0, 0, 0, 1, 0]),
        np.array([0, 1, 1, 1]),
        np.array([1, 2, 3, 4]),
        np.arange(1.0, 5.0),
    )
    assert (a.tolist(), b.tolist(), area.tolist()) == ([0], [1], [3.0])


@pytest.mark.parametrize("mode", ["hard", "soft"])
def test_chain_and_export(mode, tmp_path):
    b, cfg = setup_mode(mode)
    g = Gradient.for_run(b, cfg)
    rng = np.random.default_rng(5)
    x = rng.uniform(0, 0.8, b.n_design)
    dx = rng.normal(size=len(x))
    proj = MultiLevelProjection(cfg.levels, 4.0)
    ev = b.evaluate(x, proj)
    val, grad = g.penalty(ev.vd_phys)
    assert val > 0
    step = 1e-6
    up, down = [g.penalty(b.evaluate(x + t * dx, proj).vd_phys)[0] for t in [step, -step]]
    assert b.pullback(x, proj, grad) @ dx == pytest.approx((up - down) / (2 * step), abs=1e-7)
    pre = prechecks(b, cfg, "problem2")
    res = run_problem2(b, cfg, pre, max_iter=3)
    report = finalize(b, cfg, res, tmp_path)["verified_final"]
    assert report["constraint_satisfied"]
    if mode == "hard":
        assert report["xy_gradient"]["violations"] == 0
    assert report["xy_gradient"]["mode"] == mode


def test_uneven_ladder_repair():
    g = Gradient(np.arange(3), np.arange(1, 4), np.ones(3), True, 0.35, 1.0)
    v = g.repair(np.array([0.8, 0.1, 0.0, 0.6]), np.array([1.0, 2.0, 1.0, 3.0]), [0, 0.2, 0.5, 0.8], 1.6)
    assert g.audit(v)["violations"] == 0
    assert 0 < v @ [1, 2, 1, 3] <= 1.6
    with pytest.raises(ValueError):
        g.repair(v, np.ones(4), [0.2, 0.8], 0.1)


@pytest.mark.parametrize("mode,jump", [("bad", 40), ("hard", True), ("soft", -1), ("hard", np.nan)])
def test_invalid(mode, jump):
    with pytest.raises(ConfigError):
        setup_mode(mode, jump)
