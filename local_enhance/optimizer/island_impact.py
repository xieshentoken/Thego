"""Connected manufacturing regions and fixed-layout thermal comparisons on a saved STEP mesh."""
from __future__ import annotations

import hashlib
from collections import OrderedDict

import numpy as np
from scipy import sparse
from scipy.optimize import Bounds, LinearConstraint, brentq, milp, minimize_scalar
from scipy.sparse.csgraph import connected_components

from .config import ConfigError


class IslandStudy:
    def __init__(self, backend, cfg, mode: str, fractions, summary: dict):
        self.backend, self.mode = backend, mode
        self.v = np.asarray(fractions, dtype=float)
        self.vmin, self.vmax, self.min_mode = cfg.v_min, cfg.v_max, cfg.v_min_mode
        self.composite_v_max = getattr(cfg, "composite_v_max", None)
        self.allow_pure_diamond = getattr(cfg, "allow_pure_diamond", None)
        self.explicit_domain = "composite_v_max" in getattr(cfg, "opt", {})
        verified = summary["verified_final"]
        levels = verified["quantized_to"] or (cfg.levels if mode == "problem2" else [])
        self.levels = sorted(set(map(float, levels)))
        if self.vmin == 1.0 and not self.levels:
            self.levels = [0., 1.] if self.min_mode == "filled" else [1.]
        elif self.composite_v_max == 0.0 and self.allow_pure_diamond and not self.levels:
            self.levels = [0., 1.]
        if self.levels and not self.allowed(self.levels).all():
            raise ConfigError("The saved manufacturing levels include an unavailable material recipe.")
        if self.v.shape != (backend.n_vox,) or not self.allowed(self.v).all():
            raise ConfigError("Invalid fractions in the saved manufacturing distribution.")
        if self.levels and not self.matches_levels(self.v).all():
            raise ConfigError("The saved distribution contains fractions outside its manufacturing levels.")
        self.xyz = backend.voxel_centre * 1e3
        self.volume = backend.V_design * 1e9
        self.pitch = backend.pitch * 1e3
        a, b, area = backend.design_adjacency()
        edges = sparse.csr_matrix((area, (a, b)), shape=(len(self.v), len(self.v)))
        self.graph = edges.maximum(edges.T).tocsr()
        self.default_threshold = min((v for v in self.levels if v > 0), default=min(.15, self.vmax))
        self.base_mass = self.voxel_grams(self.v)
        self.mass_tol = max(1e-9, self.base_mass.sum() * 1e-8)  # grams
        self.limit = float(verified["K_j" if mode == "problem1" else "V_budget_mm3"])
        self.tolerance = (float(verified.get("constraint_tolerance_K", .01)) if mode == "problem1"
                          else self.limit * 1e-6)
        self.base = self.solve(self.v)
        for key, original, tol in (
            ("T_max_K", verified["T_max"], 1e-6), ("T_KS_K", verified["T_KS"], 1e-6),
            ("volume_mm3", verified["V_dia_mm3"], 1e-7), ("mass_g", summary["bom"]["diamond_mass_g"], 1e-8),
        ):
            if not np.isclose(self.base[key], original, rtol=0 if key.endswith("_K") else 1e-9, atol=tol):
                raise ConfigError(f"Saved baseline does not reproduce {key}. Check the original mesh, materials and boundary.")
        self.temperature = backend.inner.temperature.copy()
        self.cache = OrderedDict()

    def allowed(self, v):
        value = np.asarray(v)
        cap = self.vmax if self.composite_v_max is None else self.composite_v_max
        pure = self.vmax == 1.0 if self.allow_pure_diamond is None else self.allow_pure_diamond
        tolerance = 0.0 if self.explicit_domain else 1e-12
        composite = ((value >= 0.0) & (value < 1.0) & (value <= cap + tolerance)
                     & (value >= self.vmin - tolerance) & (self.vmin < 1.0))
        return composite | ((value == 0.0) & (self.min_mode == "filled")) | ((value == 1.0) & pure)

    def matches_levels(self, v, atol=1e-10):
        # Older exports rounded fractions. A tolerance can match two composites,
        # but only exact equality can match a pure-diamond recipe.
        values = np.asarray(v)[..., None]
        levels = np.asarray(self.levels)
        return np.any((np.abs(values - levels) < atol) & ((values == 1.0) == (levels == 1.0)), axis=-1)

    def voxel_grams(self, v):
        return self.backend.voxel_material_amounts(v)[1] * 1000

    def solve(self, v):
        if not self.allowed(v).all() or (self.levels and not self.matches_levels(v).all()):
            raise ConfigError("The proposed island design uses a recipe outside the saved material range.")
        result = self.backend.evaluate(v, None, need_grad=False, apply_filter=False)
        volume = float(result.V_dia * 1e9)
        margin = self.limit - (result.T_max if self.mode == "problem1" else volume)
        return {"T_max_K": result.T_max, "T_KS_K": result.T_ks, "mass_g": float(self.voxel_grams(v).sum()),
                "volume_mm3": volume, "margin": margin, "satisfied": bool(margin >= -self.tolerance)}

    def components(self, threshold):
        if threshold == self.vmax == 0:
            return []
        if not 0 < threshold <= self.vmax:
            raise ConfigError("The island threshold must be positive and at most the maximum diamond fraction.")
        occupied = np.flatnonzero(self.v >= threshold)
        if not occupied.size:
            return []
        _, labels = connected_components(self.graph[occupied][:, occupied], directed=False)
        order = np.argsort(labels, kind="stable")
        groups = np.split(occupied[order], np.flatnonzero(np.diff(labels[order])) + 1)
        return sorted(groups, key=lambda g: (-self.volume[g].sum(), int(g[0])))

    def describe(self, threshold):
        groups = self.components(threshold)
        return {"threshold": threshold, "mode": self.mode, "levels": self.levels, "v_max": self.vmax,
                "v_min": self.vmin, "v_min_mode": self.min_mode,
                "composite_v_max": self.composite_v_max, "allow_pure_diamond": self.allow_pure_diamond,
                "pitch_mm": self.pitch.tolist(), "baseline": self.base, "limit": self.limit,
                "tolerance": self.tolerance, "mass_tolerance_g": self.mass_tol,
                "voxels": np.column_stack((self.xyz, self.v)).tolist(),
                "regions": [{"id": int(g[0]), "voxels": g.tolist(), "volume_mm3": float(self.volume[g].sum()),
                             "mass_g": float(self.base_mass[g].sum())} for g in groups]}

    def design(self, threshold, region_id, action, fraction, edge, equal_mass):
        group = next((g for g in self.components(threshold) if g[0] == region_id), None)
        if group is None:
            raise ConfigError("Choose a region present at the current threshold.")
        outside = self.v < threshold
        neighbours = self.graph[:, group].getnnz(axis=1) > 0
        ring = np.flatnonzero(outside & neighbours)
        v = self.v.copy()
        balance = ring
        if action in ("set", "grow"):
            if fraction is None or not self.allowed(fraction):
                raise ConfigError("Choose a fraction within the saved material range.")
            if self.levels and not self.matches_levels(fraction, atol=1e-12):
                raise ConfigError("Choose one of the saved manufacturing levels.")
        if action == "remove":
            v[group] = 0
        elif action == "set":
            v[group] = fraction
        elif action == "grow":
            if fraction < threshold or not len(ring):
                raise ConfigError("Growth needs a neighbouring layer and a fraction at or above the threshold.")
            v[ring] = fraction
            balance = group
        elif action == "trim":
            boundary = group[self.graph[group][:, outside].getnnz(axis=1) > 0]
            if edge != "all":
                axis = "xyz".index(edge[0])
                pos = self.xyz[group, axis] * (1 if edge[1] == "+" else -1)
                # The exposed end band is half a nominal pitch from the extreme centroid.
                boundary = group[pos >= pos.max() - self.pitch[axis] / 2]
            v[boundary] = 0
            balance = np.setdiff1d(group, boundary)
        else:
            raise ConfigError("Unknown island modification.")
        if not self.allowed(v).all():
            raise ConfigError("This modification would violate the saved local diamond fraction limits.")
        if self.levels and 0 not in self.levels and np.any(v == 0):
            raise ConfigError("Zero is outside this run's saved manufacturing levels.")
        direct = np.flatnonzero(v != self.v)
        if not len(direct):
            raise ConfigError("This modification would leave all voxel fractions unchanged.")
        if equal_mass:
            self.balance_mass(v, balance)
            if not self.allowed(v).all():
                raise ConfigError("This equal-mass transfer would violate the saved local diamond fraction limits.")
        changed = np.flatnonzero(v != self.v)
        scope = np.union1d(group, changed)
        return v, {"changes": np.column_stack((changed, self.v[changed], v[changed])).tolist(),
                   "direct_voxels": direct.tolist(), "before_count": int(np.sum(self.v[scope] >= threshold)),
                   "after_count": int(np.sum(v[scope] >= threshold)),
                   "delta_mass_g": float(self.voxel_grams(v).sum() - self.base["mass_g"])}

    def balance_mass(self, v, ids):
        target = self.base["mass_g"]
        delta = self.voxel_grams(v).sum() - target
        if abs(delta) <= self.mass_tol:
            return
        if not len(ids):
            raise ConfigError("There are no compensation voxels for this equal-mass transfer.")
        if self.levels:
            self.balance_levels(v, ids, delta)
        elif self.allow_pure_diamond:
            self.balance_inserts(v, ids, delta)
        else:
            endpoint = (self.vmin if self.min_mode == "all" else 0.) if delta > 0 else self.vmax
            start = v[ids].copy()

            def residual(t):
                v[ids] = start + t * (endpoint - start)
                return self.voxel_grams(v).sum() - target

            right = 1.
            end = residual(right)
            # With fraction-dependent porosity, filler mass can peak before full loading.
            if delta < 0 and end < -self.mass_tol:
                peak = minimize_scalar(lambda t: -residual(t), bounds=(0., 1.), method="bounded")
                right, end = peak.x, residual(peak.x)
            if abs(end) > self.mass_tol:
                if end * delta > 0:
                    raise ConfigError("The compensation region has insufficient diamond or capacity for equal mass.")
                residual(brentq(residual, 0., right, xtol=1e-14))
        if abs(self.voxel_grams(v).sum() - target) > self.mass_tol:
            raise ConfigError("The proposed transfer exceeds the equal-mass tolerance.")

    def balance_inserts(self, v, ids, delta):
        """Select whole inserts, then interpolate only inside the composite mass intervals."""
        original = v[ids].copy()
        target = self.voxel_grams(v)[ids].sum() - delta
        cap = self.composite_v_max
        increasing = delta < 0.0
        lo = np.maximum(original, self.vmin) if increasing else np.full_like(original, self.vmin)
        hi = np.full_like(original, cap) if increasing else np.minimum(original, cap)
        can_mix = lo <= hi
        lo[~can_mix] = hi[~can_mix] = self.vmin

        def mass(values):
            v[ids] = values
            return self.voxel_grams(v)[ids]

        pure_mass = mass(1.0)
        low_mass, high_mass = mass(lo), mass(hi)
        # Porosity can make the mass curve turn down before the composite cap.
        # The mass of each voxel is a sum of concave power laws on this interval.
        if np.any(mass(hi - 1e-6 * (hi - lo)) > high_mass):
            left, right = lo.copy(), hi.copy()
            for _ in range(36):
                a, b = left + (right - left) / 3.0, right - (right - left) / 3.0
                rising = mass(a) < mass(b)
                left, right = np.where(rising, a, left), np.where(rising, right, b)
            peak = (left + right) / 2.0
            peak_mass = mass(peak)
            lo = np.where(low_mass <= high_mass, lo, hi)
            low_mass = np.minimum(low_mass, high_mass)
            hi = np.where(peak_mass > high_mass, peak, hi)
            high_mass = np.maximum(peak_mass, high_mass)

        # Two binary choices per voxel, with neither selected meaning pure copper.
        can_be_zero = (self.vmin == 0.0 or self.min_mode == "filled") & ((original == 0.0) | (not increasing))
        can_insert = (original == 1.0) | increasing
        upper = np.column_stack((can_mix, can_insert)).ravel().astype(int)
        select = sparse.kron(sparse.eye(len(ids)), np.ones(2), format="csr")
        minimum = np.column_stack((low_mass, pure_mass)).ravel() / self.mass_tol
        maximum = np.column_stack((high_mass, pure_mass)).ravel() / self.mass_tol
        constraints = [LinearConstraint(select, (~can_be_zero).astype(int), 1),
                       LinearConstraint(minimum, -np.inf, target / self.mass_tol + 1),
                       LinearConstraint(maximum, target / self.mass_tol - 1, np.inf)]
        nearest = np.clip(original, np.minimum(lo, hi), np.maximum(lo, hi))
        distance = np.column_stack((nearest - original, 1.0 - original))
        cost = (distance**2 - original[:, None]**2).ravel()
        result = milp(cost, integrality=np.ones(cost.size), bounds=Bounds(0, upper),
                      constraints=constraints, options={"time_limit": 2.0})
        if result.x is None:
            if result.status == 1:
                raise ConfigError("The equal-mass search for pure inserts timed out. Try a smaller region.")
            raise ConfigError("No equal-mass transfer fits the composite range and available pure inserts.")
        mix, pure = (result.x.reshape(-1, 2) > 0.5).T
        start = np.where(pure, 1.0, np.where(mix, lo, 0.0))
        end = np.where(pure, 1.0, np.where(mix, hi, 0.0))

        def residual(t):
            values = np.clip(start + t * (end - start), np.minimum(start, end), np.maximum(start, end))
            return mass(values).sum() - target

        initial = residual(0.0)
        if abs(initial) <= self.mass_tol:
            return
        terminal = residual(1.0)
        if abs(terminal) <= self.mass_tol:
            return
        if initial * terminal > 0.0:
            raise ConfigError("The selected inserts and composite range cannot meet the equal-mass tolerance.")
        residual(brentq(residual, 0.0, 1.0, xtol=1e-14))

    def balance_levels(self, v, ids, delta):
        # One saved level per compensation voxel. Use actual solid mass including porosity.
        levels = np.array(self.levels)
        original = v[ids].copy()
        allowed = (levels <= original[:, None]) if delta > 0 else (levels >= original[:, None])
        mass = self.voxel_grams(v)[ids]
        steps = []
        for level in levels:
            v[ids] = level
            steps.append(self.voxel_grams(v)[ids] - mass)
        v[ids] = original
        steps = np.array(steps).T
        lo = np.min(np.where(allowed, steps, np.inf), axis=1).sum()
        hi = np.max(np.where(allowed, steps, -np.inf), axis=1).sum()
        if not lo - self.mass_tol <= -delta <= hi + self.mass_tol:
            raise ConfigError("The compensation region has insufficient diamond or capacity for equal mass.")
        select = sparse.kron(sparse.eye(len(ids)), np.ones(len(levels)), format="csr")
        mass_row = steps.ravel() / self.mass_tol
        constraints = [LinearConstraint(select, 1, 1),
                       LinearConstraint(mass_row, -delta / self.mass_tol - 1, -delta / self.mass_tol + 1)]
        cost = np.square(levels - original[:, None]).ravel()
        result = milp(cost, integrality=np.ones(cost.size), bounds=Bounds(0, allowed.ravel().astype(int)),
                      constraints=constraints, options={"time_limit": 2.0})
        if result.x is None:
            if result.status == 1:
                raise ConfigError("The discrete equal-mass search timed out. Try a smaller region or a direct change.")
            raise ConfigError("No equal-mass transfer fits the saved discrete levels in the compensation region.")
        v[ids] = levels[np.argmax(result.x.reshape(len(ids), -1), axis=1)]

    def evaluate(self, v):
        key = hashlib.sha256(v.tobytes()).digest()
        if key not in self.cache:
            self.backend.inner.temperature = self.temperature.copy()
            self.cache[key] = self.solve(v)
            if len(self.cache) > 48:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        result = self.cache[key]
        return {**result, "delta_T_max_mK": (result["T_max_K"] - self.base["T_max_K"]) * 1000,
                "delta_T_KS_mK": (result["T_KS_K"] - self.base["T_KS_K"]) * 1000}
