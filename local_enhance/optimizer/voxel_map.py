"""Manufacturing design voxels decoupled from the PDE mesh (v0.03 workstream A).

The heat-sink design cells of any backend are grouped into manufacturing voxels
of pitch (dx, dy, dz).  One design variable per voxel is prolongated to the
cells with a sparse piecewise-constant matrix M (n_cells_design x n_vox):

    x_vox -> voxel Helmholtz filter -> projection P -> v_vox -> v_cell = M v_vox
    -> inner.evaluate(v_cell, proj=None, apply_filter=False)
    dJ/dv_vox = M^T dJ/dv_cell,  then back through P' and the self-adjoint filter.

Because the inner solver is called with the filter and projection switched off,
the wrapper works unchanged for FVBackend, CadBackend and OpenFOAMBackend.

Voxel construction
  1. bin design cells by their centre on the voxel lattice (origin = configured or
     the lower corner of the design cells);
  2. split every bin into connected components of the design-cell adjacency, so a
     voxel never spans two fins or two solids across a gap;
  3. merge voxels whose volume is below ``min_voxel_fill`` x the full voxel volume
     into the face-adjacent voxel with the largest shared area.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Mapping

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

from .material_gradient import xy_edges
from .backend import Backend, Evaluation
from .config import Config, ConfigError
from .materials import CompositeMaterial
from .projection import design_processing, filtered_fraction

log = logging.getLogger("optimizer")


def voxel_pitch_m(cfg: Config) -> np.ndarray | None:
    size = cfg.manufacturing.get("design_voxel_size_mm")
    if size is None:
        return None
    vals = [float(size)] * 3 if np.ndim(size) == 0 else [float(v) for v in size]
    return np.asarray(vals) * 1e-3


def rve_report(cfg: Config, mode: str, materials: Mapping[str, CompositeMaterial], design=None) -> dict:
    """Check configured length scales, adding cell/voxel metrics once the design mesh exists."""
    policy = cfg.manufacturing["rve_policy"]
    report = {"policy": policy, "issues": []}
    if policy == "off":
        return {**report, "status": "off"}
    levels = cfg.levels if mode == "problem2" else cfg["output"].get("quantize_levels")
    if cfg.composite_v_max == 0.0 or (levels and not any(0.0 < v < 1.0 for v in levels)):
        return {**report, "status": "not_applicable"}
    diameters = (getattr(material, "d", None) for material in materials.values())
    diameter = max((d for d in diameters if d is not None and math.isfinite(d) and d > 0), default=None)
    if diameter is None:
        return {**report, "status": "not_applicable"}

    ratio = float(cfg.manufacturing["min_rve_diameter_ratio"])
    required_mm = ratio * diameter * 1e3
    filter_mm = 2.0 * math.sqrt(3.0) * cfg.filter_radius * 1e3
    if levels and (mode == "problem2" or cfg.v_max == 1.0):
        fraction = min(v for v in levels if 0.0 < v < 1.0)
    else:
        fraction = cfg.v_min or cfg.composite_v_max
    report.update(status="checked" if design is not None else "mesh_required",
                  particle_diameter_um=diameter * 1e6, required_scale_mm=required_mm,
                  reference_fraction=fraction, filter_length_mm=filter_mm)
    pitch = voxel_pitch_m(cfg)
    if pitch is not None:
        report.update(pitch_mm=(pitch * 1e3).tolist(), min_voxel_edge_mm=float(pitch.min() * 1e3))
    if design is not None:
        volume = float(design.V_design.min())
        report.update(min_design_edge_mm=float(np.cbrt(volume) * 1e3),
                      min_particle_count=6.0 * fraction * volume / (math.pi * diameter**3))
        if hasattr(design, "rve_diagnostics"):
            report.update(design.rve_diagnostics(diameter, ratio, fraction))

    checks = [
        ("min_design_edge_mm", "smallest design element", f"{ratio:g} x particle diameter = "),
        ("filter_length_mm", "filter length 2*sqrt(3)*r", ""),
        ("min_voxel_edge_mm", "voxel pitch", ""),
    ]
    for key, name, basis in checks:
        size = report.get(key)
        if size is not None and 0 < size < required_mm - 1e-12:
            report["issues"].append(f"{name} {size:.3g} mm is below {basis}{required_mm:.3g} mm")
    return report


def rve_check(backend: Backend, cfg: Config, mode: str) -> dict:
    report = rve_report(cfg, mode, backend.design_materials(cfg), backend)
    if report["issues"]:
        msg = ("RVE check: " + ". ".join(report["issues"])
               + f". About {report['min_particle_count']:.0f} particles fit in the smallest design element.")
        if report["policy"] == "error":
            raise ConfigError(msg)
        log.warning("Stage 0 | %s", msg)
    return report


class VoxelBackend(Backend):
    def __init__(self, inner: Backend, cfg: Config):
        self.inner, self.cfg = inner, cfg
        mf = cfg.manufacturing
        self.pitch = voxel_pitch_m(cfg)
        if self.pitch is None:
            raise ValueError("VoxelBackend needs manufacturing.design_voxel_size_mm")
        centres = inner.centre[inner.hs]
        Vc = inner.V_design
        ia, ib, area = inner.design_adjacency()
        origin = (np.asarray(mf["voxel_origin_mm"], float) * 1e-3 if mf.get("voxel_origin_mm") is not None
                  else centres.min(axis=0) - 1e-9)
        bins = np.floor((centres - origin) / self.pitch).astype(np.int64)
        _, bin_id = np.unique(bins, axis=0, return_inverse=True)
        bin_id = bin_id.ravel()
        # connected components inside each bin
        same = bin_id[ia] == bin_id[ib]
        n = len(Vc)
        g = sp.coo_matrix((np.ones(int(same.sum())), (ia[same], ib[same])), shape=(n, n))
        _, label = connected_components(g.tocsr(), directed=False)
        label = self._merge_small(label, Vc, ia, ib, area, float(mf.get("min_voxel_fill", 0.3)) * float(np.prod(self.pitch)))
        _, label = np.unique(label, return_inverse=True)
        self.cell_voxel = label.ravel()
        self.n_vox = int(self.cell_voxel.max()) + 1
        if cfg.opt["problem2"].get("xy_gradient") is not None:
            self.xy_edges = xy_edges(self.cell_voxel, bins[:, 2], ia, ib, area)
        self.M = sp.csr_matrix((np.ones(n), (np.arange(n), self.cell_voxel)), shape=(n, self.n_vox))
        self.V_design = self.M.T @ Vc
        self.voxel_centre = (self.M.T @ (Vc[:, None] * centres)) / self.V_design[:, None]
        # voxel adjacency (shared area) for the voxel filter
        va, vb = self.cell_voxel[ia], self.cell_voxel[ib]
        cross = va != vb
        A = sp.coo_matrix((area[cross], (va[cross], vb[cross])), shape=(self.n_vox, self.n_vox)).tocsr()
        A = (A + A.T).tocoo()
        upper = A.row < A.col
        self.vox_a, self.vox_b, self.vox_area = A.row[upper], A.col[upper], A.data[upper]
        r = cfg.filter_radius
        self._lu = None
        if r > 0 and mf.get("voxel_filter", "voxel") == "voxel" and len(self.vox_a):
            d = np.linalg.norm(self.voxel_centre[self.vox_a] - self.voxel_centre[self.vox_b], axis=1)
            w = r * r * self.vox_area / d
            a, b = self.vox_a, self.vox_b
            L = sp.coo_matrix((np.concatenate([w, w, -w, -w]), (np.concatenate([a, b, a, b]),
                                                                np.concatenate([a, b, b, a]))),
                              shape=(self.n_vox, self.n_vox))
            self._lu = splu((sp.diags(self.V_design) + L).tocsc())

    @staticmethod
    def _merge_small(label: np.ndarray, Vc, ia, ib, area, v_min: float) -> np.ndarray:
        """Merge undersized voxels into the neighbour with the largest shared area (repeat until none)."""
        label = label.copy()
        for _ in range(50):
            vol = np.bincount(label, Vc)
            small = np.flatnonzero((vol > 0) & (vol < v_min))
            if not len(small):
                break
            la, lb = label[ia], label[ib]
            cross = la != lb
            A = sp.coo_matrix((np.concatenate([area[cross], area[cross]]),
                               (np.concatenate([la[cross], lb[cross]]), np.concatenate([lb[cross], la[cross]]))),
                              shape=(len(vol), len(vol))).tocsr()
            target = {}
            for s in small[np.argsort(vol[small])]:
                row = A.getrow(s)
                if row.nnz == 0:
                    continue
                t = int(row.indices[np.argmax(row.data)])
                while t in target:  # follow earlier merges in this pass
                    t = target[t]
                if t != s:
                    target[int(s)] = t
            if not target:
                break
            remap = np.arange(len(vol))
            for s, t in target.items():
                remap[s] = t
            for _k in range(len(target)):  # resolve chains
                nxt = remap[remap]
                if np.array_equal(nxt, remap):
                    break
                remap = nxt
            label = remap[label]
        return label

    # ------------------------------------------------------------------ delegation
    def __getattr__(self, name):
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    @property
    def n_cells(self) -> int:
        return self.inner.n_cells

    @property
    def ks_beta(self) -> float:
        return self.inner.ks_beta

    def configure_ks_beta(self, beta: float, *, max_bias_K: float | None = None) -> float:
        return self.inner.configure_ks_beta(beta, max_bias_K=max_bias_K)

    def cell_design(self, v: np.ndarray) -> np.ndarray:
        return self.M @ np.asarray(v, dtype=float)

    def design_materials(self, cfg: Config) -> dict:
        return self.inner.design_materials(cfg)

    def material_masses(self, cfg: Config, vd: np.ndarray) -> tuple[float, float]:
        return self.inner.material_masses(cfg, self.cell_design(vd))

    def voxel_material_amounts(self, vd: np.ndarray):
        volumes, diamond, _ = self.inner.cell_material_amounts(self.cfg, self.cell_design(vd))
        return self.M.T @ volumes, self.M.T @ diamond

    def export_vtk(self, path, ev: Evaluation, x: np.ndarray):
        return self.inner.export_vtk(path, ev, self.cell_design(x))

    def design_adjacency(self):
        return self.vox_a, self.vox_b, self.vox_area

    def pullback(self, x, proj, derivative):
        """Differentiate a physical-space term through the same projection and filter."""
        use_filter, proj = design_processing(self.cfg, x, True, proj)
        lu = self._lu if use_filter else None
        if proj is not None and proj.active:
            xf = lu.solve(self.V_design*x) if lu is not None else x
            if lu is not None:
                xf = filtered_fraction(x, xf, self.design_adjacency)
            derivative = derivative * proj(xf)[1]
        return self.V_design * lu.solve(derivative, trans="T") if lu is not None else derivative

    # ------------------------------------------------------------------ evaluate
    def evaluate(self, x, proj=None, *, need_grad: bool = True, apply_filter: bool = True) -> Evaluation:
        x = np.asarray(x, dtype=float)
        if x.shape != (self.n_vox,):
            raise ValueError(f"design vector must have shape ({self.n_vox},), got {x.shape}")
        apply_filter, proj = design_processing(self.cfg, x, apply_filter, proj)
        lu = self._lu if apply_filter else None
        xf = lu.solve(self.V_design * x) if lu is not None else x.copy()
        if lu is not None and ("composite_v_max" in self.cfg.opt or self.cfg.allow_pure_diamond or np.any(xf >= 1.0)):
            xf = filtered_fraction(x, xf, self.design_adjacency)
        vp, dvp = proj(xf) if (proj is not None and proj.active) else (xf.copy(), np.ones_like(xf))
        ev = self.inner.evaluate(self.M @ vp, None, need_grad=need_grad, apply_filter=False)
        ev.vd_phys = vp
        hs = self.inner.hs
        vox = np.full(self.inner.n_cells, -1.0)
        vox[hs] = self.cell_voxel
        ev.fields["voxel_id"] = vox
        for name, val in (("vd_raw", x), ("vd_filt", xf)):
            full = np.zeros(self.inner.n_cells)
            full[hs] = self.M @ val
            ev.fields[name] = full
        if need_grad:
            g = (self.M.T @ np.column_stack([ev.dTks_dx, ev.dV_dx])) * dvp[:, None]
            if lu is not None:
                g = self.V_design[:, None] * lu.solve(g)
            ev.dTks_dx, ev.dV_dx = g[:, 0], g[:, 1]
            sens = np.zeros(self.inner.n_cells)
            sens[hs] = self.M @ ev.dTks_dx
            ev.fields["dTKS_dvd"] = sens
        return ev

    # ------------------------------------------------------------------ diagnostics
    def rve_diagnostics(self, d_m: float, min_ratio: float, v_ref: float) -> dict:
        """Voxel scale versus particle diameter: edges, volumes, expected particle count."""
        eq_edge = np.cbrt(self.V_design)
        n_p = 6.0 * v_ref * self.V_design.min() / (math.pi * d_m**3)
        return {"n_voxels": self.n_vox, "pitch_mm": (self.pitch * 1e3).tolist(),
                "min_voxel_edge_mm": float(self.pitch.min() * 1e3),
                "min_voxel_volume_mm3": float(self.V_design.min() * 1e9),
                "min_equivalent_edge_mm": float(eq_edge.min() * 1e3),
                "min_particle_count": float(n_p), "required_edge_mm": float(min_ratio * d_m * 1e3)}
