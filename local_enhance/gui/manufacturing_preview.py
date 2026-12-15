"""Manufacturing voxel and RVE diagnostics for the parametric preview."""
from __future__ import annotations

import numpy as np

from optimizer.config import Config
from optimizer.geometry import ZONE_HS
from optimizer.voxel_map import VoxelBackend, rve_report


class LatticeDesign:
    """Design cells of the parametric lattice without a solver (voxel and RVE previews)."""

    def __init__(self, nodes: list[np.ndarray], zone3: np.ndarray):
        idx = np.argwhere(zone3 == ZONE_HS)
        w = [np.diff(n) for n in nodes]
        c = [0.5 * (n[:-1] + n[1:]) for n in nodes]
        self.centre = np.column_stack([c[a][idx[:, a]] for a in range(3)])
        self.V_design = w[0][idx[:, 0]] * w[1][idx[:, 1]] * w[2][idx[:, 2]]
        self.n_design = len(idx)
        self.hs = np.arange(self.n_design)
        lookup = -np.ones(zone3.shape, dtype=np.int64)
        lookup[tuple(idx.T)] = self.hs
        a_l, b_l, area = [], [], []
        for ax in range(3):
            o1, o2 = [k for k in range(3) if k != ax]
            nb = idx.copy()
            nb[:, ax] += 1
            inside = nb[:, ax] < zone3.shape[ax]
            j = np.full(self.n_design, -1)
            j[inside] = lookup[tuple(nb[inside].T)]
            m = j >= 0
            a_l.append(self.hs[m])
            b_l.append(j[m])
            area.append(w[o1][idx[m, o1]] * w[o2][idx[m, o2]])
        self._adj = tuple(np.concatenate(x) for x in (a_l, b_l, area))

    def design_adjacency(self):
        return self._adj


def manufacturing_preview(cfg: Config, nodes: list[np.ndarray], zone3: np.ndarray, mode: str) -> dict:
    """Exact voxel count and the Stage 0 RVE check, on the lattice (no solve)."""
    design = LatticeDesign(nodes, zone3)
    out: dict = {"n_design": design.n_design, "n_voxels": None, "mesh_required": False,
                 "voxel_size_mm": cfg.manufacturing["design_voxel_size_mm"]}
    backend = design
    if design.n_design and cfg.manufacturing.get("design_voxel_size_mm") is not None:
        backend = VoxelBackend(design, cfg)
        out["n_voxels"] = backend.n_vox
    out["rve"] = rve_report(cfg, mode, {"": cfg.material}, backend if design.n_design else None)
    return out
