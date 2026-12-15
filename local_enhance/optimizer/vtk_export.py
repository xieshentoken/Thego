"""Minimal legacy-VTK writer (no VTK/pyvista dependency) for ParaView inspection."""
from __future__ import annotations

from pathlib import Path

import numpy as np


def write_vtk_hex(path: Path, nodes: tuple[np.ndarray, np.ndarray, np.ndarray], ijk: np.ndarray,
                  cell_fields: dict[str, np.ndarray], title: str = "gradThermalOpt") -> Path:
    """Write active hexahedra of a tensor-product lattice as an ASCII unstructured grid."""
    xn, yn, zn = nodes
    ny1, nz1 = len(yn), len(zn)
    # only write points referenced by active cells
    i, j, k = ijk[:, 0], ijk[:, 1], ijk[:, 2]

    def pid(a, b, c):
        return (a * ny1 + b) * nz1 + c

    conn = np.stack([pid(i, j, k), pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i, j + 1, k),
                     pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j + 1, k + 1), pid(i, j + 1, k + 1)],
                    axis=1)
    used, inv = np.unique(conn, return_inverse=True)
    conn = inv.reshape(conn.shape)
    pa = used // (ny1 * nz1)
    pb = (used // nz1) % ny1
    pc = used % nz1
    pts = np.stack([xn[pa], yn[pb], zn[pc]], axis=1)
    return write_vtk_grid(path, pts, conn, 12, cell_fields, title)


def write_vtk_grid(path: Path, pts: np.ndarray, conn: np.ndarray, cell_type: int,
                   cell_fields: dict[str, np.ndarray], title: str = "gradThermalOpt") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nc = len(conn)
    width = conn.shape[1]
    with open(path, "w", encoding="ascii") as fh:
        fh.write(f"# vtk DataFile Version 3.0\n{title}\nASCII\nDATASET UNSTRUCTURED_GRID\n")
        fh.write(f"POINTS {len(pts)} double\n")
        np.savetxt(fh, pts, fmt="%.9g")
        fh.write(f"CELLS {nc} {nc * (width + 1)}\n")
        np.savetxt(fh, np.hstack([np.full((nc, 1), width), conn]), fmt="%d")
        fh.write(f"CELL_TYPES {nc}\n")
        np.savetxt(fh, np.full(nc, cell_type), fmt="%d")
        fh.write(f"CELL_DATA {nc}\n")
        for name, val in cell_fields.items():
            val = np.asarray(val, dtype=float)
            if val.shape != (nc,):
                continue
            fh.write(f"SCALARS {name} double 1\nLOOKUP_TABLE default\n")
            np.savetxt(fh, val, fmt="%.17g" if name.startswith("vd_") else "%.9g")
    return path
