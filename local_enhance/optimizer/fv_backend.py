"""Python reference finite-volume backend (numpy/scipy).

Solves exactly the same discrete problem as ``gradThermalOptFoam`` on the
block-structured mesh produced by :mod:`optimizer.geometry`, so that the full
workbench (pre-checks, MMA, continuation, VTK output) runs and can be tested
without an OpenFOAM installation, and so that the OpenFOAM solver has a
cell-by-cell reference.

Discretisation (cell-centred FV, orthogonal hexahedra):

* internal face conductance  G_f = A_f / (d_P/kappa_P + d_N/kappa_N)
  (series resistance = "harmonic" face conductivity, exact for layered media)
* exterior faces: nonlinear Robin  kappa_P/d_P (T_P - T_f) = h (T_f - T_ref)
  + eps sigma (T_f^4 - T_amb^4), solved for the face temperature T_f
* Newton iterations on the cell temperatures; the converged Jacobian is
  symmetric (unless kappa depends on T), so the adjoint reuses its factorisation.
  Linear problems (no radiation, kappa(T) off) take exactly one factorisation.
* Transient (``analysis.type = "transient"``): Backward Euler on the enthalpy,
  V (H(T^n) - H(T^{n-1}))/dt + K T^n + B(T^n) - s_n Q = 0, which conserves
  energy exactly also with c_p(T); exact reverse-mode discrete adjoint over the
  stored trajectory; one LU per distinct dt when the step operator is linear.

Sensitivities are the exact discrete derivatives of this system (verified by
finite differences in ``tests/test_adjoint_fd.py``).
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import splu

from .backend import Backend, Evaluation
from .config import Config
from .exterior import exterior_bc
from .energy import surface_rates, transient_rates
from .geometry import (PATCH_CHIP_BOTTOM, PATCH_EXTERIOR, ZONE_CHIP, ZONE_HS, ZONE_TIM,
                       build_layout, power_density)
from .ks import ks_aggregate, ks_aggregate_spacetime
from .projection import MultiLevelProjection, design_processing, filtered_fraction
from .uniform_comparison import physics_id
from .vtk_export import write_vtk_hex

SIGMA = 5.670374419e-8
log = logging.getLogger("optimizer")


class SolverDivergence(RuntimeError):
    pass


class FVBackend(Backend):
    comparison_source = "Thego finite volume · prescribed boundary"

    def comparison_physics_id(self) -> str:
        return physics_id(self.cfg, self.comparison_source,
                          (*self.nodes, self.ijk, self.zone, self.q, self.bC, self.h, self.Tref, self.eps))

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.mat = cfg.material
        self.layout = lay = build_layout(cfg)
        self.nodes = tuple(lay.nodes(a) for a in range(3))
        zone3 = lay.cell_zone()
        act = zone3 > 0
        self.grid_shape = zone3.shape
        n = int(act.sum())
        self.n_cells = n
        idx = -np.ones(zone3.shape, dtype=np.int64)
        idx[act] = np.arange(n)
        ijk = np.stack(np.nonzero(act), axis=1)  # C-order, consistent with idx
        self.ijk = ijk
        widths = [np.diff(nd) for nd in self.nodes]
        w = np.stack([widths[a][ijk[:, a]] for a in range(3)], axis=1)
        self.centre = np.stack([self.nodes[a][ijk[:, a]] + 0.5 * w[:, a] for a in range(3)], axis=1)
        self.V = w.prod(axis=1)
        self.zone = zone3[act]

        # ---------------------------------------------------------- faces
        actp = np.pad(act, 1)
        idxp = np.pad(idx, 1, constant_values=-1)
        fP, fN, fA, fdP, fdN = [], [], [], [], []
        bC, bA, bd, bn, bpatch = [], [], [], [], []
        for ax in range(3):
            o1, o2 = [a for a in range(3) if a != ax]
            sa = [slice(None)] * 3
            sb = [slice(None)] * 3
            sa[ax] = slice(0, -1)
            sb[ax] = slice(1, None)
            A_, B_ = actp[tuple(sa)], actp[tuple(sb)]
            ia, ib = idxp[tuple(sa)], idxp[tuple(sb)]
            m = A_ & B_
            P, N = ia[m], ib[m]
            fP.append(P)
            fN.append(N)
            fA.append(w[P, o1] * w[P, o2])
            fdP.append(0.5 * w[P, ax])
            fdN.append(0.5 * w[N, ax])
            for sign, mask, cells in ((+1, A_ & ~B_, ia), (-1, ~A_ & B_, ib)):
                c = cells[mask]
                bC.append(c)
                bA.append(w[c, o1] * w[c, o2])
                bd.append(0.5 * w[c, ax])
                nv = np.zeros((len(c), 3))
                nv[:, ax] = sign
                bn.append(nv)
                pt = np.full(len(c), PATCH_EXTERIOR, dtype=np.int8)
                if ax == 2 and sign < 0:
                    pt[ijk[c, 2] == 0] = PATCH_CHIP_BOTTOM
                bpatch.append(pt)
        cat = np.concatenate
        self.fP, self.fN, self.fA, self.fdP, self.fdN = (cat(a) for a in (fP, fN, fA, fdP, fdN))
        self.bC, self.bA, self.bd = cat(bC), cat(bA), cat(bd)
        self.bnormal = cat(bn)
        self.bpatch = cat(bpatch)
        self.bcentre = self.centre[self.bC] + self.bnormal * self.bd[:, None]

        # ------------------------------------------------- frozen exterior BC
        self.h, self.Tref, self.eps = exterior_bc(cfg, lay, self.bcentre, self.bnormal, self.bpatch)
        self.T_amb = cfg.T_amb

        # --------------------------------------------- sources & fixed kappa
        self.q = power_density(cfg, self.centre, self.V, self.zone)
        self.Qcell = self.q * self.V
        self.kappa_fixed = np.zeros(n)
        self.kappa_fixed[self.zone == ZONE_CHIP] = cfg.k_chip
        self.kappa_fixed[self.zone == ZONE_TIM] = cfg.k_tim_eff
        self.hs = np.nonzero(self.zone == ZONE_HS)[0]
        self.chip = np.nonzero(self.zone == ZONE_CHIP)[0]
        self.V_design = self.V[self.hs]
        self.zone_cells = {z: np.nonzero(self.zone == z)[0] for z in (ZONE_CHIP, ZONE_TIM, ZONE_HS)}
        self.chip_mat, self.tim_mat = cfg.chip_material, cfg.tim_material
        m = cfg["materials"]
        self.cte_chip = float(m.get("cte_chip_ppm", 2.6)) * 1e-6
        self.cte_tim = float(m["tim1"].get("cte_ppm", 30.0)) * 1e-6
        self.ks_beta = cfg.ks_beta
        self.n_factorizations = 0

        # ----------------------------------------------- Helmholtz PDE filter
        r = cfg.filter_radius
        self._filter_lu = None
        if r > 0.0:
            loc = -np.ones(n, dtype=np.int64)
            loc[self.hs] = np.arange(len(self.hs))
            a, b = loc[self.fP], loc[self.fN]
            m = (a >= 0) & (b >= 0)
            g = r * r * self.fA[m] / (self.fdP[m] + self.fdN[m])
            a, b = a[m], b[m]
            nh = len(self.hs)
            Lmat = sp.coo_matrix((np.concatenate([g, g, -g, -g]),
                                  (np.concatenate([a, b, a, b]), np.concatenate([a, b, b, a]))),
                                 shape=(nh, nh))
            Af = (sp.diags(self.V_design) + Lmat).tocsc()
            self._filter_lu = splu(Af)

        sol = cfg["solver"]
        self.tol = float(sol["nonlinear_tol"])
        self.maxit = int(sol["max_nonlinear_iter"])
        self._T_warm: np.ndarray | None = None

    def design_adjacency(self):
        """(i, j, face area) between face-adjacent design cells (design-local indices)."""
        loc = -np.ones(self.n_cells, dtype=np.int64)
        loc[self.hs] = np.arange(len(self.hs))
        a, b = loc[self.fP], loc[self.fN]
        m = (a >= 0) & (b >= 0)
        return a[m], b[m], self.fA[m]

    # ================================================================ filter
    def filter_forward(self, x: np.ndarray) -> np.ndarray:
        if self._filter_lu is None:
            return np.array(x, dtype=float)
        filtered = self._filter_lu.solve(self.V_design * x)
        if "composite_v_max" in self.cfg.opt or self.cfg.allow_pure_diamond or np.any(filtered >= 1.0):
            return filtered_fraction(x, filtered, self.design_adjacency)
        return filtered

    def filter_backward(self, g: np.ndarray) -> np.ndarray:
        """Chain rule through the (self-adjoint) Helmholtz filter: dJ/dx = V A^-1 dJ/dx~."""
        if self._filter_lu is None:
            return np.array(g, dtype=float)
        sol = self._filter_lu.solve(np.asarray(g, dtype=float))
        return self.V_design[:, None] * sol if sol.ndim == 2 else self.V_design * sol

    # ================================================================ physics
    def _boundary_flux(self, TP: np.ndarray, kP: np.ndarray):
        """Solve the face balance for T_f; return q (W/m^2), dq/dT_P, dq/dkappa_P, T_f."""
        h, Tr, eps, d = self.h, self.Tref, self.eps, self.bd
        es = eps * SIGMA
        c = kP / d
        Ta4 = self.T_amb**4
        Tf = np.maximum(np.maximum(TP, Tr), self.T_amb)  # right of the root -> monotone Newton
        for _ in range(100):
            f = h * (Tf - Tr) + es * (Tf**4 - Ta4) - c * (TP - Tf)
            fp = h + 4.0 * es * Tf**3 + c
            dTf = f / fp
            Tf = Tf - dTf
            if np.max(np.abs(dTf)) < 1e-13 * max(1.0, float(np.max(np.abs(Tf)))):
                break
        H = h + 4.0 * es * Tf**3
        q = c * (TP - Tf)
        dq_dT = c * H / (H + c)
        dq_dk = H * (TP - Tf) / (d * (H + c))
        return q, dq_dT, dq_dk, Tf

    def _conductance(self, kappa: np.ndarray):
        kP, kN = kappa[self.fP], kappa[self.fN]
        R = self.fdP / kP + self.fdN / kN
        G = self.fA / R
        dG_dkP = G * G * self.fdP / (self.fA * kP * kP)
        dG_dkN = G * G * self.fdN / (self.fA * kN * kN)
        return G, dG_dkP, dG_dkN

    def _laplacian(self, G: np.ndarray) -> sp.csr_matrix:
        P, N, n = self.fP, self.fN, self.n_cells
        return sp.coo_matrix((np.concatenate([G, G, -G, -G]),
                              (np.concatenate([P, N, P, N]), np.concatenate([P, N, N, P]))),
                             shape=(n, n)).tocsr()

    # ---------------------------------------------------------------- properties
    def _kappa(self, vp: np.ndarray, T: np.ndarray):
        """Cell conductivity and d kappa/dT (zero unless the composite is temperature dependent)."""
        kappa = self.kappa_fixed.copy()
        dk_dT = np.zeros(self.n_cells)
        if self.mat.kappa_T_dependent:
            kappa[self.hs] = self.mat.kappa(vp, T[self.hs])
            dk_dT[self.hs] = self.mat.dkappa_dT(vp, T[self.hs])
        else:
            kappa[self.hs] = self.mat.kappa(vp)
        return kappa, dk_dT

    def _dkappa_dv(self, vp: np.ndarray, T: np.ndarray) -> np.ndarray:
        return self.mat.dkappa(vp, T[self.hs] if self.mat.kappa_T_dependent else None)

    def _enthalpy(self, vp: np.ndarray, T: np.ndarray):
        """Volumetric enthalpy H (J/m^3) and capacity C = dH/dT per cell."""
        H = np.empty(self.n_cells)
        C = np.empty(self.n_cells)
        for zone, m in ((ZONE_CHIP, self.chip_mat), (ZONE_TIM, self.tim_mat)):
            idx = self.zone_cells[zone]
            H[idx] = m.enthalpy(T[idx])
            C[idx] = m.rho_cp(T[idx])
        H[self.hs] = self.mat.enthalpy(vp, T[self.hs])
        C[self.hs] = self.mat.rho_cp(vp, T[self.hs])
        return H, C

    @property
    def linear(self) -> bool:
        """No radiation and temperature-independent conductivity: one Newton step is exact."""
        return not np.any(self.eps > 0) and not self.mat.kappa_T_dependent

    # ---------------------------------------------------------------- residual
    def _residual(self, T: np.ndarray, vp: np.ndarray, scale: float = 1.0, *, jacobian: bool = True):
        """Steady conduction residual R(T) = K T + B(T) - s Q and its Jacobian dR/dT."""
        n = self.n_cells
        kappa, dk_dT = self._kappa(vp, T)
        G, dG_dkP, dG_dkN = self._conductance(kappa)
        P, N = self.fP, self.fN
        dTf = T[P] - T[N]
        flux = G * dTf
        q, dq_dT, dq_dk, face_T = self._boundary_flux(T[self.bC], kappa[self.bC])
        R = (np.bincount(P, flux, minlength=n) - np.bincount(N, flux, minlength=n)
             + np.bincount(self.bC, self.bA * q, minlength=n) - scale * self.Qcell)
        aux = {"kappa": kappa, "dG_dkP": dG_dkP, "dG_dkN": dG_dkN, "dq_dk": dq_dk, "face_T": face_T}
        if not jacobian:
            return R, None, aux
        diag = np.bincount(self.bC, self.bA * (dq_dT + dq_dk * dk_dT[self.bC]), minlength=n)
        J = self._laplacian(G) + sp.diags(diag)
        if self.mat.kappa_T_dependent:  # non-symmetric part from kappa(T)
            a = dG_dkP * dk_dT[P] * dTf
            b = dG_dkN * dk_dT[N] * dTf
            J = J + sp.coo_matrix((np.concatenate([a, b, -a, -b]),
                                   (np.concatenate([P, P, N, N]), np.concatenate([P, N, P, N]))),
                                  shape=(n, n)).tocsr()
        return R, J.tocsc(), aux

    def _dR_dkappa_dot(self, T: np.ndarray, lam: np.ndarray, aux: dict) -> np.ndarray:
        """lam^T dR/dkappa_i for every cell (conduction faces + Robin faces)."""
        n = self.n_cells
        prod = (T[self.fP] - T[self.fN]) * (lam[self.fP] - lam[self.fN])
        return (np.bincount(self.fP, aux["dG_dkP"] * prod, minlength=n)
                + np.bincount(self.fN, aux["dG_dkN"] * prod, minlength=n)
                + np.bincount(self.bC, self.bA * aux["dq_dk"] * lam[self.bC], minlength=n))

    def _newton(self, T: np.ndarray, vp: np.ndarray, scale: float, cap: tuple | None = None):
        """Solve R(T) (+ V (H(T) - H_prev)/dt) = 0.  Returns (T, LU of the final Jacobian)."""
        lu = None
        prev = np.inf
        for _ in range(self.maxit):
            R, J, _ = self._residual(T, vp, scale)
            if cap is not None:
                H_prev, dt = cap
                H, C = self._enthalpy(vp, T)
                R = R + self.V * (H - H_prev) / dt
                J = (J + sp.diags(self.V * C / dt)).tocsc()
            self.n_factorizations += 1
            lu = splu(J)
            dT = lu.solve(-R)
            T = T + dT
            if not np.all(np.isfinite(T)):
                raise SolverDivergence("primal Newton iteration produced non-finite temperatures")
            step = float(np.max(np.abs(dT)))
            if step < self.tol or (self.linear and (cap is None or self.mat_linear_capacity)):
                return T, lu
            if step < 1e3 * self.tol and step >= 0.5 * prev:  # stalled at round-off
                return T, lu
            prev = step
        raise SolverDivergence(f"primal solve not converged in {self.maxit} Newton iterations "
                               f"(last max|dT| = {np.max(np.abs(dT)):.3e} K)")

    @property
    def mat_linear_capacity(self) -> bool:
        return not self.mat.cp_T_dependent and all(m.heat.constant for m in (self.chip_mat, self.tim_mat))

    def solve_primal(self, kappa_or_vp: np.ndarray):
        """Steady solve for a physical design field (kept for API compatibility)."""
        vp = kappa_or_vp
        T0 = self._T_warm.copy() if self._T_warm is not None else np.full(self.n_cells, self.T_amb + 10.0)
        T, lu = self._newton(T0, vp, 1.0)
        self._T_warm = T.copy()
        return T, lu

    # ============================================================== evaluate
    def kappa_from_vd(self, vd_phys: np.ndarray) -> np.ndarray:
        kappa = self.kappa_fixed.copy()
        kappa[self.hs] = self.mat.kappa(vd_phys)
        return kappa

    def _property_fields(self, vp: np.ndarray, T: np.ndarray) -> dict:
        """rho, cp, rho_cp and CTE per cell for VTK/CSV hand-off (CalculiX, CFD)."""
        rho = np.empty(self.n_cells)
        rho_cp = np.empty(self.n_cells)
        cte = np.empty(self.n_cells)
        for zone, m, a in ((ZONE_CHIP, self.chip_mat, self.cte_chip), (ZONE_TIM, self.tim_mat, self.cte_tim)):
            idx = self.zone_cells[zone]
            rho[idx] = m.rho_value
            rho_cp[idx] = m.rho_cp(T[idx])
            cte[idx] = a
        rho[self.hs] = self.mat.rho(vp)
        rho_cp[self.hs] = self.mat.rho_cp(vp, T[self.hs])
        cte[self.hs] = self.mat.cte(vp)
        cp = np.divide(rho_cp, rho, out=np.zeros_like(rho_cp), where=rho > 0)
        return {"rho": rho, "cp": cp, "rho_cp": rho_cp, "cte_ppm": cte * 1e6}

    def evaluate(self, x, proj: MultiLevelProjection | None = None, *, need_grad=True, apply_filter=True):
        x = np.asarray(x, dtype=float)
        if x.shape != (self.n_design,):
            raise ValueError(f"design vector must have shape ({self.n_design},), got {x.shape}")
        apply_filter, proj = design_processing(self.cfg, x, apply_filter, proj)
        xf = self.filter_forward(x) if apply_filter else x.copy()
        if proj is not None and proj.active:
            vp, dvp = proj(xf)
        else:
            vp, dvp = xf.copy(), np.ones_like(xf)
        if self.cfg.transient:
            ev, g_phys = self._evaluate_transient(vp, need_grad)
        else:
            ev, g_phys = self._evaluate_steady(vp, need_grad)
        fields = ev.fields
        for name, val in (("vd_raw", x), ("vd_filt", xf), ("vd_phys", vp)):
            full = np.zeros(self.n_cells)
            full[self.hs] = val
            fields[name] = full
        fields.update({"zone": self.zone.astype(float), "q": self.q})
        fields.update(self._property_fields(vp, fields["T"]))
        if not need_grad:
            return ev
        g = np.stack([g_phys, self.V_design], axis=1) * dvp[:, None]
        g_x = self.filter_backward(g) if apply_filter else g
        ev.dTks_dx, ev.dV_dx = g_x[:, 0], g_x[:, 1]
        sens = np.zeros(self.n_cells)
        sens[self.hs] = ev.dTks_dx
        fields["dTKS_dvd"] = sens
        return ev

    # ---------------------------------------------------------------- steady
    def energy_ledger(self, ev):
        sources = {"Chip": float(self.Qcell.sum())}
        ext = self.cfg["exterior"]
        kind = "forced-air" if ext["model"] == "correlation" and ext["U_air"] > 0 else "convection"
        if ev.transient is not None:
            return transient_rates("fv", sources, kind, ev.transient)
        tf = ev.boundary_temperature
        conv = self.bA * self.h * (tf - self.Tref)
        rad = self.bA * self.eps * SIGMA * (tf**4 - self.T_amb**4) if self.eps.any() else None
        return surface_rates("fv", sources, kind, conv, rad, self.bpatch,
                             {PATCH_EXTERIOR: "Exterior", PATCH_CHIP_BOTTOM: "Chip bottom"})

    def _evaluate_steady(self, vp: np.ndarray, need_grad: bool):
        T, lu = self.solve_primal(vp)
        _, _, aux = self._residual(T, vp, jacobian=False)
        Tc, Vc = T[self.chip], self.V[self.chip]
        T_ks, dks = ks_aggregate(Tc, Vc, self.ks_beta, self.cfg.ks_form)
        ev = Evaluation(T_ks=float(T_ks), T_max=float(Tc.max()), V_dia=float(self.V_design @ vp), vd_phys=vp,
                        fields={"T": T, "kappa": aux["kappa"]}, boundary_temperature=aux["face_T"])
        if not need_grad:
            return ev, None
        rhs = np.zeros(self.n_cells)
        rhs[self.chip] = dks
        lam = lu.solve(rhs, trans="T")  # J^T lam = dT_KS/dT (J symmetric unless kappa(T))
        dJ_dk = -self._dR_dkappa_dot(T, lam, aux)
        ev.fields["lambda"] = lam
        return ev, dJ_dk[self.hs] * self._dkappa_dv(vp, T)

    # ---------------------------------------------------------------- transient
    def _evaluate_transient(self, vp: np.ndarray, need_grad: bool):
        cfg, n = self.cfg, self.n_cells
        t = cfg.time_points()
        dt = np.diff(t)
        s = cfg.step_power_scale(t)
        steps = len(dt)
        if (steps + 1) * n > 5e7:
            log.warning("Transient trajectory storage: %d steps x %d cells = %.0f MB",
                        steps + 1, n, (steps + 1) * n * 8 / 1e6)
        steady_start = cfg.analysis.get("initial_condition", "uniform") == "steady"
        if steady_start:
            T0, lu0 = self._newton(np.full(n, cfg.T_init), vp, float(cfg.analysis.get("baseline_power_scale", 0.0)))
        else:
            T0, lu0 = np.full(n, cfg.T_init), None
        T_hist = np.empty((steps + 1, n))
        T_hist[0] = T0
        linear = self.linear and self.mat_linear_capacity
        lu_cache: dict[float, object] = {}
        Q_out = np.empty(steps)
        storage = np.empty(steps)
        radiation = np.empty(steps) if self.eps.any() else None
        H_prev, C0 = self._enthalpy(vp, T0)
        for k in range(steps):
            if linear:
                key = round(float(dt[k]), 15)
                if key not in lu_cache:
                    _, J, _ = self._residual(T_hist[k], vp, s[k])
                    self.n_factorizations += 1
                    lu_cache[key] = splu((J + sp.diags(self.V * C0 / dt[k])).tocsc())
                R, _, _ = self._residual(T_hist[k], vp, s[k], jacobian=False)
                # linear: R(T_new) = R(T_old) + (J + VC/dt)(T_new - T_old), capacity term zero at T_old
                T_hist[k + 1] = T_hist[k] + lu_cache[key].solve(-R)
            else:
                T_hist[k + 1], _ = self._newton(T_hist[k].copy(), vp, s[k], cap=(H_prev, dt[k]))
            H_new, _ = self._enthalpy(vp, T_hist[k + 1])
            storage[k] = self.V @ (H_new - H_prev) / dt[k]
            H_prev = H_new
            R_end, _, aux = self._residual(T_hist[k + 1], vp, s[k], jacobian=False)
            if radiation is not None:
                radiation[k] = self.bA @ (self.eps * SIGMA * (aux["face_T"]**4 - self.T_amb**4))
            Q_out[k] = float(R_end.sum() + s[k] * self.Qcell.sum())  # conduction terms cancel in the sum

        Tc = T_hist[1:, self.chip]
        window = t[1:] >= float(cfg.analysis.get("ks_window_start", 0.0)) - 1e-15
        T_ks, dks, (n_pk, _) = ks_aggregate_spacetime(Tc, self.V[self.chip], dt, self.ks_beta, cfg.ks_form,
                                                      tau=cfg.ks_time_scale(t), window=window)
        peak = np.where(window, Tc.max(axis=1), -np.inf)
        T_pk = T_hist[1 + n_pk]
        kappa_pk, _ = self._kappa(vp, T_pk)
        trace_ks = np.array([ks_aggregate(row, self.V[self.chip], self.ks_beta, cfg.ks_form)[0] for row in Tc])
        ev = Evaluation(T_ks=float(T_ks), T_max=float(peak.max()), V_dia=float(self.V_design @ vp), vd_phys=vp,
                        fields={"T": T_pk, "kappa": kappa_pk, "T_end": T_hist[-1]})
        ev.transient = {"t": t[1:], "power_scale": cfg.power_scale(t[1:]), "step_power_scale": s,
                        "T_max_trace": Tc.max(axis=1), "T_ks_trace": trace_ks, "t_peak": float(t[1 + n_pk]),
                        "energy_in": float(np.sum(dt * s) * self.Qcell.sum()),
                        "energy_out": float(np.sum(dt * Q_out)), "Q_out_trace": Q_out,
                        "storage_trace": storage, "radiation_trace": radiation,
                        "energy_stored": float(self.V @ (self._enthalpy(vp, T_hist[-1])[0]
                                                         - self._enthalpy(vp, T_hist[0])[0]))}
        if not need_grad:
            return ev, None

        # ---- reverse sweep: (V C^n/dt_n + J^n)^T lam^n = g^n + V C^n/dt_{n+1} lam^{n+1}
        g_phys = np.zeros(self.n_design)
        lam_next = np.zeros(n)
        Cn_next = None
        for k in range(steps - 1, -1, -1):
            Tn, Tp = T_hist[k + 1], T_hist[k]
            Hn, Cn = self._enthalpy(vp, Tn)
            rhs = np.zeros(n)
            rhs[self.chip] = dks[k]
            if k < steps - 1:
                rhs += self.V * Cn / dt[k + 1] * lam_next
            _, J, aux = self._residual(Tn, vp, s[k], jacobian=not linear)
            if linear:
                lam = lu_cache[round(float(dt[k]), 15)].solve(rhs)
            else:
                self.n_factorizations += 1
                lam = splu((J + sp.diags(self.V * Cn / dt[k])).tocsc()).solve(rhs, trans="T")
            dJ_dk = -self._dR_dkappa_dot(Tn, lam, aux)
            g_phys += dJ_dk[self.hs] * self._dkappa_dv(vp, Tn)
            dH = self.mat.denthalpy_dv(vp, Tn[self.hs]) - self.mat.denthalpy_dv(vp, Tp[self.hs])
            g_phys -= lam[self.hs] * self.V_design * dH / dt[k]
            lam_next = lam
        if steady_start:
            # T^0 solves the steady baseline: J0^T lam0 = V C(T^0)/dt_1 lam^1
            _, C0 = self._enthalpy(vp, T0)
            if lu0 is None:
                _, J0, _ = self._residual(T0, vp, 0.0)
                self.n_factorizations += 1
                lu0 = splu(J0)
            lam0 = lu0.solve(self.V * C0 / dt[0] * lam_next, trans="T")
            _, _, aux0 = self._residual(T0, vp, jacobian=False)
            g_phys += -self._dR_dkappa_dot(T0, lam0, aux0)[self.hs] * self._dkappa_dv(vp, T0)
        ev.fields["lambda"] = lam_next
        return ev, g_phys

    # ================================================================ export
    def export_vtk(self, path: Path, ev: Evaluation, x=None) -> Path:
        return write_vtk_hex(Path(path), self.nodes, self.ijk, ev.fields)
