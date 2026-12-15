"""Synthetic STEP-like assemblies for CadBackend tests (no gmsh needed).

A structured box is split into conforming tetrahedra (6 per hex, Kuhn split along
the main diagonal): a chip block (solid 1) under a heat-sink slab (solid 2).
"""
from __future__ import annotations

import numpy as np

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import CadMesh
from optimizer.cad_setup import CadSetup
from optimizer.config import _deep_merge, load_config

KUHN = ((0, 1, 3, 7), (0, 1, 5, 7), (0, 2, 3, 7), (0, 2, 6, 7), (0, 4, 5, 7), (0, 4, 6, 7))

BASE = {
    "name": "cad_fixture",
    "exterior": {"model": "uniform", "h_uniform": 80.0, "radiation": False},
    "power": {"Q_chip": 6.0, "hotspots": []},
    "optimization": {"filter_radius": 1.2, "ks_beta": 2.0},
    "solver": {"nonlinear_tol": 1e-11},
}


def box_mesh(n=(6, 6, 4), size_mm=(6.0, 6.0, 4.0), chip=(2, 4)) -> CadMesh:
    nx, ny, nz = n
    xs, ys, zs = (np.linspace(0, s, k + 1) for s, k in zip(size_mm, n))
    pts = np.array([[x, y, z] for x in xs for y in ys for z in zs])

    def pid(i, j, k):
        return (i * (ny + 1) + j) * (nz + 1) + k

    tets, entity = [], []
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                is_chip = k == 0 and chip[0] <= i < chip[1] and chip[0] <= j < chip[1]
                if k == 0 and not is_chip:
                    continue  # only the chip occupies the bottom layer
                corner = [pid(i + (b & 1), j + ((b >> 1) & 1), k + ((b >> 2) & 1)) for b in range(8)]
                for t in KUHN:
                    tets.append([corner[c] for c in t])
                    entity.append(1 if is_chip else 2)
    used = np.unique(np.array(tets))
    remap = -np.ones(len(pts), dtype=int)
    remap[used] = np.arange(len(used))
    return CadMesh(pts[used], remap[np.array(tets)], np.array(entity))


def cad_backend(overrides: dict | None = None, *, parts: dict | None = None, mesh: CadMesh | None = None):
    cfg = load_config(None, _deep_merge(BASE, overrides or {}))
    setup = CadSetup.model_validate({"mesh_size_mm": 1.0, "parts": parts or {
        1: {"role": "chip"}, 2: {"role": "heatsink"}}})
    return CadBackend(cfg, setup, mesh or box_mesh()), cfg
