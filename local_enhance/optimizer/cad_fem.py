"""Linear tetrahedral conduction and its discrete adjoint for imported solids (v0.04).

Steady:     K(kappa) T + B(T) - s Q = 0          (P1 FEM, nodal Robin/radiation)
Transient:  M(H(T^n) - H(T^{n-1}))/dt + K T^n + B(T^n) - s_n Q = 0
            with a lumped nodal enthalpy H_a(T_a) = sum_{e owns a} V_e/4 H_e(v_e, T_a)
Element conductivity kappa_e(v_e, T_e) uses the element-mean temperature
T_e = mean of its 4 nodes when the composite is temperature dependent; the
Newton Jacobian then gains the non-symmetric term (K_e T_e) dkappa_e/dT / 4.
Adjoints are exact discrete (reverse sweep for transient); linear problems
factorise once (steady) or once per distinct dt (transient).
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import sys

import numpy as np
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

from .backend import Backend, Evaluation
from .cad_mesh import CadMesh, entity_interfaces, tetrahedron_faces
from .cad_setup import (
    CadSetup, DIRECTIONAL_K, cad_cell_zones, composite, directional_conductivity,
    fixed_material, fluid_ids, resolved_materials,
)
from .config import Config, ConfigError
from .curve_material import CurveMaterial
from .exterior import exterior_bc
from .energy import ledger, surface_rates, transient_rates
from .fv_backend import SIGMA, SolverDivergence
from .geometry import PATCH_EXTERIOR, ZONE_CHIP, ZONE_HS, power_density
from .ks import ks_aggregate, ks_aggregate_spacetime
from .projection import MultiLevelProjection, design_processing, filtered_fraction
from .uniform_comparison import physics_id
from .vtk_export import write_vtk_grid

log = logging.getLogger("optimizer")
ASPECT_WARN = 30.0


def _steady_factor(matrix):
    """Choose the platform solver only for steady linear CHT systems."""
    mode = os.getenv("THEGO_STEADY_CHOLESKY", "auto")
    if sys.platform == "darwin" and mode in ("auto", "1"):
        from .apple_cholesky import Cholesky
        try:
            return Cholesky(matrix)
        except OSError as exc:
            if mode == "1":
                raise
            log.warning("Accelerate wrapper unavailable, using SuperLU: %s", exc)
    if sys.platform == "linux" and mode in ("auto", "1"):
        from .linux_fem import steady_factor
        return steady_factor(matrix)
    return splu(matrix)


def tetra_aspect(points: np.ndarray, cells: np.ndarray, volume: np.ndarray) -> np.ndarray:
    """Max edge / (2 sqrt(6) inradius): 1 for a regular tetrahedron, large for slivers and flat cells."""
    v = points[cells]
    edges = [v[:, i] - v[:, j] for i, j in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))]
    longest = np.max(np.stack([np.linalg.norm(e, axis=1) for e in edges], axis=1), axis=1)
    faces = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))
    area = sum(np.linalg.norm(np.cross(v[:, b] - v[:, a], v[:, c] - v[:, a]), axis=1) / 2 for a, b, c in faces)
    inradius = 3.0 * volume / area
    return longest / (2.0 * np.sqrt(6.0) * inradius)


class CadBackend(Backend):
    def __init__(self, cfg: Config, setup: CadSetup, mesh: CadMesh):
        self.cfg, self.mesh = cfg, mesh
        self.part_setup = setup
        self.ks_beta = cfg.ks_beta
        self.n_factorizations = 0
        self.points = mesh.points_mm * 1e-3
        self.cells = mesh.tetrahedra
        self.n_cells, self.n_nodes = len(self.cells), len(self.points)
        vertices = self.points[self.cells]
        self.centre = vertices.mean(axis=1)
        edges = vertices[:, 1:] - vertices[:, :1]
        self.V = np.abs(np.linalg.det(edges)) / 6
        if not np.all(np.isfinite(self.V) & (self.V > 0)):
            raise ConfigError("The STEP mesh contains a degenerate tetrahedron.")
        gradients = np.linalg.inv(edges).transpose(0, 2, 1)
        gradients = np.concatenate([-gradients.sum(axis=1, keepdims=True), gradients], axis=1)
        self.unit_stiffness = self.V[:, None, None] * (gradients @ gradients.transpose(0, 2, 1))
        self.rows = np.repeat(self.cells, 4, axis=1).ravel()
        self.cols = np.tile(self.cells, (1, 4)).ravel()

        self.faces, self.owners, contacts = tetrahedron_faces(mesh)
        self.contacts = contacts
        self.interfaces = entity_interfaces(mesh, contacts)
        self.coolant = bool(fluid_ids(setup))
        ids = sorted(setup.parts.keys() - set(fluid_ids(setup)))
        owners = np.searchsorted(ids, mesh.entity)
        a, b = owners[contacts].T
        graph = sp.coo_matrix((np.ones(len(a)), (a, b)), shape=(len(ids), len(ids)))
        if connected_components(graph.tocsr(), directed=False, return_labels=False) != 1:
            raise ConfigError("STEP solids must form a connected thermal assembly with shared faces.")
        self.heatsink = np.array([setup.parts[tag].role == "heatsink" for tag in ids])[owners]
        self.zone = cad_cell_zones(setup, mesh)
        self.hs = np.flatnonzero(self.zone == ZONE_HS)
        self.chip = np.flatnonzero(self.zone == ZONE_CHIP)
        self.V_design = self.V[self.hs]
        self.k_fixed = np.zeros(self.n_cells)
        self.curve_groups = []
        self.fixed_groups = []  # (element indices, FixedMaterial)
        self.composites = {}
        self.design_regions = {}
        self.excluded_heatsink_cells = {}
        for tag, values in resolved_materials(setup, cfg).items():
            part = setup.parts[tag]
            if part.role == "fluid":
                continue
            mask = mesh.entity == tag
            if part.role == "heatsink":
                design = mask[self.hs]
                self.design_regions[tag] = design
                self.composites[str(tag)] = composite(values, part.composite_model, cfg, part.lfa_table, part.bindings)
                if part.design_z_max_mm is not None:
                    excluded = np.flatnonzero(mask & (self.zone != ZONE_HS))
                    if excluded.size:
                        self.excluded_heatsink_cells[tag] = excluded
            else:
                if part.curves:
                    mat = CurveMaterial(values, part.curves, cfg.T_ref, tag)
                    self.curve_groups.append((np.flatnonzero(mask), mat))
                else:
                    mat = fixed_material(values, cfg)
                self.k_fixed[mask] = mat.k
                self.fixed_groups.append((np.flatnonzero(mask), mat))
                if any(axis in values for axis in DIRECTIONAL_K):
                    scale = np.asarray(directional_conductivity(values)) / mat.k
                    local_gradients = gradients[mask]
                    self.unit_stiffness[mask] = self.V[mask, None, None] * (
                        (local_gradients * scale) @ local_gradients.transpose(0, 2, 1))

        self.q = self._power_density(setup)
        self.source = self.accumulate(self.cells, self.q * self.V / 4)
        chip_measure = self.accumulate(self.cells[self.chip], self.V[self.chip] / 4)
        self.chip_nodes = np.flatnonzero(chip_measure)
        self.chip_weights = chip_measure[self.chip_nodes]
        self._set_exterior()
        self.filter_lu = self._build_filter(contacts)
        self.temperature = np.full(self.n_nodes, cfg.T_amb)
        self.mesh_quality = self._mesh_quality(ids)

    # ------------------------------------------------------------------ setup helpers
    def accumulate(self, nodes: np.ndarray, weights: np.ndarray) -> np.ndarray:
        return np.bincount(nodes.ravel(), np.repeat(weights, nodes.shape[1]), minlength=self.n_nodes)

    def _scatter(self, nodal_per_cell: np.ndarray) -> np.ndarray:
        """Sum (n_cells, 4) per-element nodal contributions onto the nodes."""
        return np.bincount(self.cells.ravel(), nodal_per_cell.ravel(), minlength=self.n_nodes)

    def _mesh_quality(self, ids: list[int]) -> dict:
        """D3: per-solid tetrahedron aspect ratio; warn for thin layers meshed too coarsely."""
        aspect = tetra_aspect(self.points, self.cells, self.V)
        report = {}
        for tag in ids:
            m = self.mesh.entity == tag
            if not m.any():
                continue
            p95 = float(np.percentile(aspect[m], 95))
            report[str(tag)] = {"aspect_p95": p95, "aspect_max": float(aspect[m].max()), "cells": int(m.sum())}
            if p95 > ASPECT_WARN:
                log.warning("Mesh | solid %s: 95%% of its tetrahedra have aspect ratio <= %.0f (limit %.0f). "
                            "Thin layers need a finer local mesh, or model the layer as a contact resistance.",
                            tag, p95, ASPECT_WARN)
        return report

    def _power_density(self, setup: CadSetup) -> np.ndarray:
        powers = {tag: part.power_W for tag, part in setup.parts.items() if part.power_W is not None}
        chip_powers = any(setup.parts[tag].role == "chip" for tag in powers)
        q = (np.zeros(self.n_cells) if chip_powers else
             power_density(self.cfg, self.centre, self.V, self.zone))
        for tag, power in powers.items():
            mask = self.mesh.entity == tag
            q[mask] = power / self.V[mask].sum()
        return q

    def _set_exterior(self) -> None:
        if self.coolant:
            wet = {tuple(face) for face in np.sort(self.mesh.wet_faces, axis=1)}
            selected = np.array([tuple(face) in wet for face in np.sort(self.faces, axis=1)])
            if selected.sum() != len(wet) or not wet:
                raise ConfigError("The STEP mesh lost one or more coolant-wall faces.")
            faces = self.faces[selected]
        else:
            selected = self.heatsink[self.owners]
            faces = self.faces[selected]
        xyz = self.points[faces]
        cross = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
        double_area = np.linalg.norm(cross, axis=1)
        h, tref, eps = exterior_bc(self.cfg, None, xyz.mean(axis=1), cross / double_area[:, None],
                                   np.full(len(faces), PATCH_EXTERIOR))
        if self.coolant:
            eps[:] = 0
        if not all(np.all(np.isfinite(v)) for v in (h, tref, eps)) or np.any(h < 0) or np.any(eps < 0):
            raise ConfigError("STEP convection and emissivity must be nonnegative and finite.")
        area = double_area / 6  # one third of each triangle area per node
        self.h = self.accumulate(faces, area * h)
        self.ht = self.accumulate(faces, area * h * tref)
        self.radiation = self.accumulate(faces, area * eps * SIGMA)
        self.surface = (faces, self.mesh.entity[self.owners[selected]], area, h, tref, eps)
        if not (self.h.any() or self.radiation.any()):
            raise ConfigError("STEP case needs convection or radiation on an exposed heatsink face.")

    def thermal_load_signature(self) -> str:
        """Fingerprint the heat source and the boundary coefficients actually used on this mesh."""
        digest = hashlib.sha256()
        for values in (self.source, self.h, self.ht, self.radiation):
            digest.update(np.ascontiguousarray(values, dtype="<f8").tobytes())
        return digest.hexdigest()

    @property
    def comparison_source(self) -> str:
        return "Thego FEM · frozen wet wall" if self.coolant else "Thego FEM · prescribed boundary"

    def comparison_physics_id(self) -> str:
        # unit_stiffness includes the actual region-wise tensors from transferred CHT studies.
        return physics_id(self.cfg, self.comparison_source,
                          (self.points, self.cells, self.mesh.entity, self.zone, self.unit_stiffness,
                           self.source, self.h, self.ht, self.radiation),
                          parts=self.part_setup.model_dump(mode="json"))

    def design_adjacency(self):
        """(i, j, shared area) between face-adjacent design elements (design-local indices)."""
        loc = np.full(self.n_cells, -1)
        loc[self.hs] = np.arange(self.n_design)
        c = self.contacts[(loc[self.contacts] >= 0).all(axis=1)]
        a, b = c.T
        shared = self.cells[a][(self.cells[a, :, None] == self.cells[b, None, :]).any(axis=2)].reshape(-1, 3)
        xyz = self.points[shared]
        area = np.linalg.norm(np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), axis=1) / 2
        return loc[a], loc[b], area

    def _build_filter(self, contacts: np.ndarray):
        r = self.cfg.filter_radius
        if r == 0:
            return None
        a, b, area = self.design_adjacency()
        g = r**2 * area / np.linalg.norm(self.centre[self.hs[a]] - self.centre[self.hs[b]], axis=1)
        lap = sp.coo_matrix((np.concatenate([g, g, -g, -g]),
                             (np.concatenate([a, b, a, b]), np.concatenate([a, b, b, a]))),
                            shape=(self.n_design, self.n_design))
        return splu((sp.diags(self.V_design) + lap).tocsc())

    # ------------------------------------------------------------------ material state
    @property
    def kappa_T_dependent(self) -> bool:
        return bool(self.curve_groups) or any(m.kappa_T_dependent for m in self.composites.values())

    @property
    def linear(self) -> bool:
        return not self.radiation.any() and not self.kappa_T_dependent

    @property
    def linear_capacity(self) -> bool:
        return (not self.curve_groups and not any(m.cp_T_dependent for m in self.composites.values())
                and all(m.heat.constant for _, m in self.fixed_groups))

    def _composite_cells(self, vp: np.ndarray):
        for tag, design in self.design_regions.items():
            material = self.composites[str(tag)]
            yield self.hs[design], material, vp[design], design
            if tag in self.excluded_heatsink_cells:
                yield self.excluded_heatsink_cells[tag], material, 0.0, None

    def _kappa(self, vp: np.ndarray, T: np.ndarray):
        """Element conductivity, d kappa/dT_e and d kappa/dv (design elements) at element-mean T."""
        kappa = self.k_fixed.copy()
        dk_dT = np.zeros(self.n_cells)
        dk_dv = np.empty(self.n_design)
        Te = T[self.cells].mean(axis=1)
        for idx, mat in self.curve_groups:
            kappa[idx], dk_dT[idx] = mat.conductivity_at(Te[idx])
        for el, mat, v, design in self._composite_cells(vp):
            Tm = Te[el] if mat.kappa_T_dependent else None
            kappa[el] = mat.kappa(v, Tm)
            if design is not None:
                dk_dv[design] = mat.dkappa(v, Tm)
            if mat.kappa_T_dependent:
                dk_dT[el] = mat.dkappa_dT(v, Tm)
        return kappa, dk_dT, dk_dv

    def _enthalpy(self, vp: np.ndarray, T: np.ndarray):
        """Lumped nodal enthalpy H, capacity C and per-design-element dH/dv at each of its nodes."""
        Tn = T[self.cells]  # (E, 4)
        Hl = np.zeros((self.n_cells, 4))
        Cl = np.zeros((self.n_cells, 4))
        dHdv = np.zeros((self.n_design, 4))
        for idx, mat in self.fixed_groups:
            Hl[idx] = mat.enthalpy(Tn[idx])
            Cl[idx] = mat.rho_cp(Tn[idx])
        for el, mat, v, design in self._composite_cells(vp):
            v = np.asarray(v)[..., None]
            Hl[el] = mat.enthalpy(v, Tn[el])
            Cl[el] = mat.rho_cp(v, Tn[el])
            if design is not None:
                dHdv[design] = mat.denthalpy_dv(v, Tn[el])
        w = (self.V / 4)[:, None]
        return self._scatter(w * Hl), self._scatter(w * Cl), dHdv

    # ------------------------------------------------------------------ residual
    def _residual(self, T: np.ndarray, vp: np.ndarray, scale: float = 1.0, *, jacobian: bool = True):
        kappa, dk_dT, dk_dv = self._kappa(vp, T)
        stiffness = sp.coo_matrix(((self.unit_stiffness * kappa[:, None, None]).ravel(), (self.rows, self.cols)),
                                  shape=(self.n_nodes, self.n_nodes)).tocsc()
        Ta = self.cfg.T_amb
        flux = self.h * T - self.ht + self.radiation * (T**4 - Ta**4)
        R = stiffness @ T + flux - scale * self.source
        aux = {"kappa": kappa, "dk_dv": dk_dv}
        if not jacobian:
            return R, None, aux
        J = stiffness + sp.diags(self.h + 4 * self.radiation * T**3, format="csc")
        if self.kappa_T_dependent:
            KuT = np.einsum("eij,ej->ei", self.unit_stiffness, T[self.cells])  # (E, 4)
            local = KuT[:, :, None] * (dk_dT / 4)[:, None, None] * np.ones((1, 1, 4))
            J = J + sp.coo_matrix((local.ravel(), (self.rows, self.cols)), shape=J.shape).tocsc()
        return R, J.tocsc(), aux

    def _lam_dR_dkappa(self, T: np.ndarray, lam: np.ndarray) -> np.ndarray:
        """lam^T dR/dkappa_e for every element."""
        return np.einsum("ei,eij,ej->e", lam[self.cells], self.unit_stiffness, T[self.cells])

    def _newton(self, T: np.ndarray, vp: np.ndarray, scale: float, cap: tuple | None = None):
        tol = float(self.cfg["solver"]["nonlinear_tol"])
        prev = np.inf
        for _ in range(int(self.cfg["solver"]["max_nonlinear_iter"])):
            R, J, _ = self._residual(T, vp, scale)
            if cap is not None:
                H_prev, dt = cap
                H, C, _ = self._enthalpy(vp, T)
                R = R + (H - H_prev) / dt
                J = (J + sp.diags(C / dt)).tocsc()
            self.n_factorizations += 1
            if cap is None and self.linear and hasattr(self, "recipe_binding"):
                factor = _steady_factor(J)
            else:
                factor = splu(J)
            delta = factor.solve(-R)
            T = T + delta
            if not np.all(np.isfinite(T)):
                break
            step = float(np.linalg.norm(delta, np.inf))
            if step < tol or (self.linear and (cap is None or self.linear_capacity)):
                return T, factor
            if step < 1e3 * tol and step >= 0.5 * prev:
                return T, factor
            prev = step
        raise SolverDivergence("The tetrahedral thermal solve did not converge.")

    def design_materials(self, cfg: Config) -> dict:
        return self.composites

    def cell_material_amounts(self, cfg: Config, vd: np.ndarray):
        solid = np.empty(self.n_design)
        filler = np.empty(self.n_design)
        matrix = np.empty(self.n_design)
        for tag, design in self.design_regions.items():
            mat = self.composites[str(tag)]
            v = vd[design]
            volume = (1.0 - mat.porosity(v)) * self.V_design[design]
            solid[design] = volume
            filler[design] = volume * v * mat.rho_d
            matrix[design] = volume * (1.0 - v) * mat.rho_Cu
        return solid, filler, matrix

    def _property_fields(self, vp: np.ndarray, T_el: np.ndarray) -> dict:
        rho = np.zeros(self.n_cells)
        rho_cp = np.zeros(self.n_cells)
        cte = np.zeros(self.n_cells)
        for idx, mat in self.fixed_groups:
            rho[idx] = mat.density(mat.checked(T_el[idx])) if isinstance(mat, CurveMaterial) else mat.rho_value
            rho_cp[idx] = mat.rho_cp(T_el[idx])
            cte[idx] = mat.cte
        for el, mat, v, _ in self._composite_cells(vp):
            rho[el] = mat.rho(v,T_el[el])
            rho_cp[el] = mat.rho_cp(v, T_el[el])
            cte[el] = mat.cte(v)
        cp = np.divide(rho_cp, rho, out=np.zeros_like(rho_cp), where=rho > 0)
        return {"rho": rho, "cp": cp, "rho_cp": rho_cp, "cte_ppm": cte * 1e6}

    # ------------------------------------------------------------------ evaluate
    def evaluate(self, x: np.ndarray, proj: MultiLevelProjection | None = None, *,
                 need_grad: bool = True, apply_filter: bool = True) -> Evaluation:
        x = np.asarray(x, dtype=float)
        apply_filter, proj = design_processing(self.cfg, x, apply_filter, proj)
        filt = self.filter_lu if apply_filter else None
        xf = filt.solve(self.V_design * x) if filt else x
        if filt and ("composite_v_max" in self.cfg.opt or self.cfg.allow_pure_diamond or np.any(xf >= 1.0)):
            xf = filtered_fraction(x, xf, self.design_adjacency)
        vp, derivative = proj(xf) if (proj is not None and proj.active) else (xf, np.ones_like(xf))
        if self.cfg.transient:
            result, g_phys = self._evaluate_transient(vp, need_grad)
        else:
            result, g_phys = self._evaluate_steady(vp, need_grad)
        fields = result.fields
        fields.update({"zone": self.zone, "entity": self.mesh.entity, "q": self.q})
        for name, values in (("vd_raw", x), ("vd_filt", xf), ("vd_phys", vp)):
            fields[name] = np.zeros(self.n_cells)
            fields[name][self.hs] = values
        fields.update(self._property_fields(vp, fields["T"]))
        if need_grad:
            sensitivity = np.column_stack([g_phys, self.V_design]) * derivative[:, None]
            if filt:
                sensitivity = self.V_design[:, None] * filt.solve(sensitivity)
            result.dTks_dx, result.dV_dx = sensitivity.T
            fields["dTKS_dvd"] = np.zeros(self.n_cells)
            fields["dTKS_dvd"][self.hs] = result.dTks_dx
        return result

    def energy_ledger(self, ev):
        tags = self.mesh.entity
        lookup = getattr(self, "recipe_binding", {}).get("tags", {})
        names = {tag: key for key, tag in lookup.items()}
        powered = self.q != 0
        ids, indices = np.unique(tags[powered], return_inverse=True)
        watts = np.bincount(indices, (self.V * self.q)[powered])
        sources = {names.get(int(tag), f"Part {tag}"): float(w) for tag, w in zip(ids, watts, strict=True)}
        kind = "liquid" if self.coolant else "convection"
        if ev.transient is not None:
            return transient_rates("fem", sources, kind, ev.transient)
        t = ev.boundary_temperature
        if hasattr(self, "recipe_binding"):
            outgoing = float((self.h * t - self.ht).sum())
            return ledger("frozen", self.source.sum(), outgoing, {"effective": outgoing}, sources=sources)
        faces, groups, area, h, tref, eps = self.surface
        tf = t[faces]
        conv = area * h * (tf.sum(axis=1) - 3 * tref)
        rad = area * eps * SIGMA * ((tf**4).sum(axis=1) - 3 * self.cfg.T_amb**4) if eps.any() else None
        return surface_rates("fem", sources, kind, conv, rad, groups, names)

    def _evaluate_steady(self, vp: np.ndarray, need_grad: bool):
        temperature, factor = self._newton(self.temperature.copy(), vp, 1.0)
        self.temperature = temperature.copy()
        _, _, aux = self._residual(temperature, vp, jacobian=False)
        chip_T = temperature[self.chip_nodes]
        Tks, dks = ks_aggregate(chip_T, self.chip_weights, self.ks_beta, self.cfg.ks_form)
        result = Evaluation(T_ks=float(Tks), T_max=float(chip_T.max()), V_dia=float(self.V_design @ vp), vd_phys=vp,
                            fields={"T": temperature[self.cells].mean(axis=1), "kappa": aux["kappa"]},
                            boundary_temperature=temperature)
        if not need_grad:
            return result, None
        rhs = np.zeros(self.n_nodes)
        rhs[self.chip_nodes] = dks
        adjoint = factor.solve(rhs, trans="T")
        dTdk = -self._lam_dR_dkappa(temperature, adjoint)
        result.fields["lambda"] = adjoint[self.cells].mean(axis=1)
        return result, dTdk[self.hs] * aux["dk_dv"]

    def _evaluate_transient(self, vp: np.ndarray, need_grad: bool):
        cfg = self.cfg
        t = cfg.time_points()
        dt = np.diff(t)
        s = cfg.step_power_scale(t)
        steps, n = len(dt), self.n_nodes
        steady_start = cfg.analysis.get("initial_condition", "uniform") == "steady"
        if steady_start:
            T0, lu0 = self._newton(np.full(n, cfg.T_init), vp, float(cfg.analysis.get("baseline_power_scale", 0.0)))
        else:
            T0, lu0 = np.full(n, cfg.T_init), None
        T_hist = np.empty((steps + 1, n))
        T_hist[0] = T0
        linear = self.linear and self.linear_capacity
        lu_cache: dict[float, object] = {}
        H_prev, C0, _ = self._enthalpy(vp, T0)
        Q_out = np.empty(steps)
        storage = np.empty(steps)
        radiation = np.empty(steps) if self.radiation.any() else None
        for k in range(steps):
            if linear:
                key = round(float(dt[k]), 15)
                if key not in lu_cache:
                    _, J, _ = self._residual(T_hist[k], vp, s[k])
                    self.n_factorizations += 1
                    lu_cache[key] = splu((J + sp.diags(C0 / dt[k])).tocsc())
                R, _, _ = self._residual(T_hist[k], vp, s[k], jacobian=False)
                T_hist[k + 1] = T_hist[k] + lu_cache[key].solve(-R)
            else:
                T_hist[k + 1], _ = self._newton(T_hist[k].copy(), vp, s[k], cap=(H_prev, dt[k]))
            H_new, _, _ = self._enthalpy(vp, T_hist[k + 1])
            storage[k] = (H_new - H_prev).sum() / dt[k]
            H_prev = H_new
            if radiation is not None:
                radiation[k] = self.radiation @ (T_hist[k + 1]**4 - cfg.T_amb**4)
            R_end, _, _ = self._residual(T_hist[k + 1], vp, s[k], jacobian=False)
            Q_out[k] = float(R_end.sum() + s[k] * self.source.sum())

        Tc = T_hist[1:, self.chip_nodes]
        window = t[1:] >= float(cfg.analysis.get("ks_window_start", 0.0)) - 1e-15
        Tks, dks, (n_pk, _) = ks_aggregate_spacetime(Tc, self.chip_weights, dt, self.ks_beta, cfg.ks_form,
                                                     tau=cfg.ks_time_scale(t), window=window)
        peak = np.where(window, Tc.max(axis=1), -np.inf)
        T_pk = T_hist[1 + n_pk]
        kappa_pk, _, _ = self._kappa(vp, T_pk)
        trace_ks = np.array([ks_aggregate(row, self.chip_weights, self.ks_beta, cfg.ks_form)[0] for row in Tc])
        result = Evaluation(T_ks=float(Tks), T_max=float(peak.max()), V_dia=float(self.V_design @ vp), vd_phys=vp,
                            fields={"T": T_pk[self.cells].mean(axis=1), "kappa": kappa_pk,
                                    "T_end": T_hist[-1][self.cells].mean(axis=1)})
        H_end, _, _ = self._enthalpy(vp, T_hist[-1])
        H_0, _, _ = self._enthalpy(vp, T_hist[0])
        result.transient = {"t": t[1:], "power_scale": cfg.power_scale(t[1:]), "step_power_scale": s,
                            "T_max_trace": Tc.max(axis=1), "T_ks_trace": trace_ks, "t_peak": float(t[1 + n_pk]),
                            "energy_in": float(np.sum(dt * s) * self.source.sum()),
                            "energy_out": float(np.sum(dt * Q_out)), "Q_out_trace": Q_out,
                            "storage_trace": storage, "radiation_trace": radiation,
                            "energy_stored": float((H_end - H_0).sum())}
        if not need_grad:
            return result, None

        g_phys = np.zeros(self.n_design)
        lam_next = np.zeros(n)
        Vq = (self.V_design / 4)[:, None]
        cells_hs = self.cells[self.hs]
        for k in range(steps - 1, -1, -1):
            Tn, Tp = T_hist[k + 1], T_hist[k]
            _, Cn, dH_n = self._enthalpy(vp, Tn)
            _, _, dH_p = self._enthalpy(vp, Tp)
            rhs = np.zeros(n)
            rhs[self.chip_nodes] = dks[k]
            if k < steps - 1:
                rhs += Cn / dt[k + 1] * lam_next
            _, J, aux = self._residual(Tn, vp, s[k], jacobian=not linear)
            if linear:
                lam = lu_cache[round(float(dt[k]), 15)].solve(rhs)
            else:
                self.n_factorizations += 1
                lam = splu((J + sp.diags(Cn / dt[k])).tocsc()).solve(rhs, trans="T")
            g_phys += -self._lam_dR_dkappa(Tn, lam)[self.hs] * aux["dk_dv"]
            g_phys -= np.sum(lam[cells_hs] * Vq * (dH_n - dH_p), axis=1) / dt[k]
            lam_next = lam
        if steady_start:
            _, C0, _ = self._enthalpy(vp, T0)
            if lu0 is None:
                _, J0, _ = self._residual(T0, vp, 0.0)
                self.n_factorizations += 1
                lu0 = splu(J0)
            lam0 = lu0.solve(C0 / dt[0] * lam_next, trans="T")
            _, _, aux0 = self._residual(T0, vp, jacobian=False)
            g_phys += -self._lam_dR_dkappa(T0, lam0)[self.hs] * aux0["dk_dv"]
        result.fields["lambda"] = lam_next[self.cells].mean(axis=1)
        return result, g_phys

    def export_vtk(self, path: Path, ev: Evaluation, x: np.ndarray) -> Path:
        return write_vtk_grid(path, self.points, self.cells, 10, ev.fields)
