"""In-plane material transitions for a discrete Problem 2 design."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.optimize import Bounds, LinearConstraint, milp


def validate(spec):
    if spec is None:
        return
    if not isinstance(spec, dict) or set(spec) - {"mode", "jump_pp", "weight_K"}:
        raise ValueError("Expected a material gradient mode, jump_pp and optional weight_K.")
    mode = spec.get("mode")
    if mode not in ("hard", "soft"):
        raise ValueError("Choose hard or soft XY gradient control.")
    for key, limit in (("jump_pp", 100), ("weight_K", 10000)):
        value = spec.get(key, 1.0 if key == "weight_K" else None)
        if type(value) not in (int, float) or not 0 < value <= limit:
            raise ValueError(f"Invalid XY gradient {key}. Choose a positive value up to {limit}.")


def xy_edges(voxel, layer, a, b, area):
    """Aggregate real shared faces, excluding cross-layer and non-design contacts."""
    i, j = voxel[a], voxel[b]
    use = (layer[a] == layer[b]) & (i != j) & (i >= 0) & (j >= 0) & (area > 0)
    n = int(voxel.max()) + 1
    m = sparse.coo_matrix((area[use], (i[use], j[use])), shape=(n, n)).tocsr()
    upper = sparse.triu(m + m.T, k=1, format="coo")
    return upper.row, upper.col, upper.data


@dataclass(frozen=True)
class Gradient:
    a: np.ndarray
    b: np.ndarray
    area: np.ndarray
    hard: bool
    limit: float
    weight: float

    @classmethod
    def for_run(cls, backend, cfg):
        spec = cfg.opt["problem2"].get("xy_gradient")
        if spec is None:
            return None
        validate(spec)
        edges = getattr(backend, "xy_edges", None)
        if edges is None or not len(edges[0]):
            raise ValueError("XY gradient requires face-connected design voxels in the same Z layer.")
        if 1.0 in cfg.levels:
            raise ValueError("XY control currently supports composite recipes without pure diamond inserts.")
        return cls(*edges, spec["mode"] == "hard", spec["jump_pp"] / 100, spec.get("weight_K", 1.0))

    def penalty(self, v):
        """Kelvin and derivative w.r.t. physical fractions. Hard runs also guide MMA toward feasibility."""
        d = v[self.a] - v[self.b]
        if self.hard:
            d = np.sign(d) * np.maximum(abs(d) - self.limit, 0.0)
        coeff = self.weight * self.area / self.area.sum()
        flux = 2 * coeff * d
        grad = np.bincount(self.a, flux, len(v)) - np.bincount(self.b, flux, len(v))
        return float(coeff @ (d * d)), grad

    def audit(self, v):
        jump = abs(v[self.a] - v[self.b])
        over = jump > self.limit + 1e-10
        return {
            "mode": "hard" if self.hard else "soft",
            "direction": "XY",
            "limit_pp": self.limit * 100,
            "weight_K": self.weight,
            "pairs": len(jump),
            "max_jump_pp": float(jump.max() * 100),
            "violations": int(over.sum()),
            "over_area_mm2": float(self.area[over].sum() * 1e6),
            "penalty_K": self.penalty(v)[0],
        }

    def repair(self, target, volumes, levels, budget):
        """Project onto the feasible label set with V-weighted squared distortion.

        Each binary indicates reaching the next recipe. Nested thresholds allow
        unequal spacing and sharp implications on both ends of each shared face.
        """
        lv = np.asarray(levels, float)
        volume = np.asarray(volumes, float)
        n, k = len(volume), len(lv) - 1
        if (
            k < 0
            or not np.isfinite(lv).all()
            or target.shape != (n,)
            or not np.isfinite(target).all()
            or not np.isfinite(volume).all()
            or np.any(volume <= 0)
            or not np.isfinite(budget)
            or np.any(np.diff(lv) <= 0)
        ):
            raise ValueError("Invalid discrete gradient repair inputs.")
        if budget < lv[0] * volume.sum() - 1e-18:
            raise ValueError("The minimum recipe exceeds the diamond budget.")
        if k == 0:
            return np.full(n, lv[0])
        # One joint solve. A per-cell budget reduction can reintroduce forbidden jumps.
        ids = np.arange(n * k).reshape(n, k)
        left, right = [ids[:, 1:].ravel()], [ids[:, :-1].ravel()]
        if self.hard:
            for t, level in enumerate(lv[1:]):
                minimum = np.searchsorted(lv, level - self.limit - 1e-10)
                if minimum:
                    for i, j in ((self.a, self.b), (self.b, self.a)):
                        left.append(ids[i, t])
                        right.append(ids[j, minimum - 1])
        left, right = np.concatenate(left), np.concatenate(right)
        rows = np.arange(len(left))
        matrix = sparse.coo_matrix(
            (np.tile([1.0, -1.0], len(rows)), (np.repeat(rows, 2), np.column_stack((left, right)).ravel())),
            shape=(len(rows), n * k),
        )
        # Scale volume to mean voxel units for HiGHS feasibility tolerances.
        rel = volume / volume.mean()
        cost = np.diff((lv - target[:, None]) ** 2, axis=1) * rel[:, None]
        mass = (rel[:, None] * np.diff(lv)).ravel()
        cap = (budget - lv[0] * volume.sum()) / volume.mean()
        constraints = LinearConstraint(
            sparse.vstack((matrix, sparse.csr_matrix(mass))),
            -np.inf,
            np.r_[np.zeros(len(rows)), max(0.0, cap)],
        )
        ans = milp(
            cost.ravel(),
            integrality=1,
            bounds=Bounds(0, 1),
            constraints=constraints,
            options={"time_limit": 60.0, "mip_rel_gap": 1e-5},
        )
        if ans.x is None or ans.status not in (0, 1):
            raise ValueError(f"Gradient repair could not find a feasible design: {ans.message}")
        bits = ans.x.reshape(n, k)
        if not np.allclose(bits, np.round(bits), rtol=0, atol=1e-6):
            raise ValueError("Gradient repair returned fractional labels.")
        v = lv[(bits > 0.5).sum(axis=1)]
        if volume @ v > budget + max(1e-18, budget * 1e-9) or (self.hard and self.audit(v)["violations"]):
            raise ValueError("Discrete gradient or budget verification failed.")
        return v
