"""v0.03a workstream A: manufacturing design voxels decoupled from the PDE mesh."""
import json

import numpy as np
import pytest
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from optimizer.config import ConfigError
from optimizer.fv_backend import FVBackend
from optimizer.mma_driver import finalize, prechecks, rve_check, run_problem2
from optimizer.projection import MultiLevelProjection
from optimizer.voxel_map import VoxelBackend

from .cad_fixtures import box_mesh, cad_backend
from .conftest import coarse_cfg
from .test_adjoint_fd import _fd_check


def _vox(size=4.0, **mf):
    cfg = coarse_cfg(manufacturing={"design_voxel_size_mm": size, "rve_policy": "off", **mf})
    return VoxelBackend(FVBackend(cfg), cfg), cfg


def test_voxels_partition_the_design_cells():
    vb, cfg = _vox()
    inner = vb.inner
    assert 1 < vb.n_vox < inner.n_design
    assert vb.M.shape == (inner.n_design, vb.n_vox)
    np.testing.assert_allclose(np.asarray(vb.M.sum(axis=1)).ravel(), 1.0)   # each cell in exactly one voxel
    assert vb.V_design.sum() == pytest.approx(inner.V_design.sum(), rel=1e-12)


def test_voxels_never_span_disconnected_material():
    """Large voxels over the fins: every voxel's cells stay face-connected (no voxel across a gap)."""
    vb, _ = _vox(size=12.0, min_voxel_fill=0.0)
    ia, ib, _ = vb.inner.design_adjacency()
    for k in range(vb.n_vox):
        cells = np.flatnonzero(vb.cell_voxel == k)
        if len(cells) < 2:
            continue
        pos = -np.ones(vb.inner.n_design, dtype=int)
        pos[cells] = np.arange(len(cells))
        keep = (pos[ia] >= 0) & (pos[ib] >= 0)
        g = coo_matrix((np.ones(keep.sum()), (pos[ia[keep]], pos[ib[keep]])), shape=(len(cells),) * 2)
        assert connected_components(g, directed=False)[0] == 1, k


def test_small_voxels_are_merged():
    vb0, _ = _vox(size=3.0, min_voxel_fill=0.0)
    vb, cfg = _vox(size=3.0, min_voxel_fill=0.5)
    assert vb.n_vox <= vb0.n_vox
    assert vb.V_design.min() >= 0.5 * 27e-9 - 1e-18 or vb.n_vox == 1


@pytest.mark.parametrize("beta", [None, 4.0])
def test_voxel_gradient_fd_fv(beta):
    vb, cfg = _vox()
    x = np.random.default_rng(2).uniform(0.05, 0.55, vb.n_vox)
    proj = MultiLevelProjection(tuple(cfg.levels), beta)
    _fd_check(vb, x, proj, n_cells=4, e=1e-4)
    _fd_check(vb, x, None, apply_filter=False, n_cells=3)


def test_voxel_gradient_fd_cad():
    inner, cfg = cad_backend({"manufacturing": {"design_voxel_size_mm": 2.0, "rve_policy": "off"}})
    vb = VoxelBackend(inner, cfg)
    assert 1 < vb.n_vox < inner.n_design
    x = np.random.default_rng(3).uniform(0.05, 0.55, vb.n_vox)
    _fd_check(vb, x, None, n_cells=3)


def test_voxel_fields_and_cell_design():
    vb, _ = _vox()
    x = np.linspace(0.0, 0.6, vb.n_vox)
    ev = vb.evaluate(x, None, need_grad=False, apply_filter=False)
    hs = vb.inner.hs
    np.testing.assert_allclose(ev.fields["vd_raw"][hs], x[vb.cell_voxel])
    np.testing.assert_allclose(vb.cell_design(x), x[vb.cell_voxel])
    assert set(np.unique(ev.fields["voxel_id"][hs]).astype(int)) == set(range(vb.n_vox))


def test_voxel_designs_stay_uniform_after_snap_and_repair(tmp_path):
    vb, cfg = _vox()
    pre = prechecks(vb, cfg, "problem2")
    assert pre["n_voxels"] == vb.n_vox
    res = run_problem2(vb, cfg, pre, max_iter=6)
    s = finalize(vb, cfg, res, tmp_path)
    data = np.genfromtxt(tmp_path / "vd_final_problem2.csv", delimiter=",", names=True)
    assert {"rho", "cp", "cte_ppm", "voxel_id"} <= set(data.dtype.names)
    hs = data["voxel_id"] >= 0
    for k in np.unique(data["voxel_id"][hs]):
        vals = data["vd"][data["voxel_id"] == k]
        assert np.ptp(vals) == 0.0, k                     # one value per manufacturing voxel
    levels = np.array(cfg.levels)
    assert np.all(np.min(np.abs(data["vd"][hs][:, None] - levels[None]), axis=1) < 1e-9)
    json.dumps({k: v for k, v in s.items() if k != "final_evaluation"}, default=float)


def test_rve_check_policies(caplog):
    # fine voxels (1 mm) with 100 um particles and ratio 20: the RVE requirement (2 mm) is violated
    over = {"design_voxel_size_mm": 1.0, "min_rve_diameter_ratio": 20.0}
    cfg = coarse_cfg(manufacturing={**over, "rve_policy": "warn"})
    vb = VoxelBackend(FVBackend(cfg), cfg)
    rep = rve_check(vb, cfg, "problem2")
    assert rep["issues"] and any("voxel pitch" in i for i in rep["issues"])
    assert "RVE check" in caplog.text
    cfg_err = coarse_cfg(manufacturing={**over, "rve_policy": "error"})
    with pytest.raises(ConfigError, match="RVE check"):
        rve_check(VoxelBackend(FVBackend(cfg_err), cfg_err), cfg_err, "problem2")
    ok = coarse_cfg(manufacturing={"design_voxel_size_mm": 4.0, "min_rve_diameter_ratio": 5.0, "rve_policy": "error"})
    rep = rve_check(VoxelBackend(FVBackend(ok), ok), ok, "problem2")
    assert rep["issues"] == [] and rep["min_particle_count"] > 100


def test_rve_uses_the_largest_particle_diameter_in_a_mixed_step_assembly():
    from optimizer.cad_mesh import CadMesh

    mesh = box_mesh()
    centre_x = mesh.points_mm[mesh.tetrahedra, 0].mean(axis=1)
    entity = np.where(mesh.entity == 1, 1, 2 + (centre_x >= 2).astype(int) + (centre_x >= 4).astype(int))
    mesh = CadMesh(mesh.points_mm, mesh.tetrahedra, entity)
    backend, cfg = cad_backend(mesh=mesh, parts={
        1: {"role": "chip"},
        2: {"role": "heatsink", "material": {"d_um": 40.0}},
        3: {"role": "heatsink", "composite_model": "dem", "material": {"d_um": 250.0}},
        4: {"role": "heatsink", "composite_model": "sample", "material": {"k_sample": 575.0, "v_sample": 0.5}},
    })
    report = rve_check(backend, cfg, "problem1")
    assert report["particle_diameter_um"] == pytest.approx(250.0)
    assert report["required_scale_mm"] == pytest.approx(1.25)
    assert report["issues"]


@pytest.mark.parametrize("part", [
    {"composite_model": "sample", "material": {"k_sample": 575.0, "v_sample": 0.5}},
    {"composite_model": "lfa_table", "lfa_table": [[0.6, 650.0]]},
])
def test_rve_skips_particle_checks_for_step_material_without_a_diameter(part):
    backend, cfg = cad_backend({"manufacturing": {"rve_policy": "error", "min_rve_diameter_ratio": 100}},
                               parts={1: {"role": "chip"}, 2: {"role": "heatsink", **part}})
    assert rve_check(backend, cfg, "problem1") == {
        "policy": "error", "status": "not_applicable", "issues": [],
    }
