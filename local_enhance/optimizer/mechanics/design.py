"""Mirror-constrained design groups and volume-weighted projected search."""

from typing import Literal

import numpy as np
from pydantic import Field
from scipy.spatial import cKDTree

from ..cht.shared_mesh import require
from ..cht.solver import Cancelled
from .model import Input, Positive


class Search(Input):
    kind: Literal["saved", "copper", "uniform", "problem1", "problem2", "problem3"] = "saved"
    symmetry: Literal["none", "x", "y", "xy", "plane"] = "none"
    plane: tuple[float, float, float, float] = (0, 1, 0, 0)
    pitch_mm: Positive = 1
    percent: float = Field(default=40, gt=0, le=100)
    limit_K: Positive = 360
    max_vm: Positive = 300
    max_principal: Positive = 300
    max_warp: Positive = 25
    iterations: int = Field(default=3, ge=1, le=50)
    verify: bool = False
    cfd_steps: int = Field(default=150, ge=5, le=5000)


def covered(xyz, queries):
    """Point-in-tetrahedron tests with exact bounding-box fallback for slender cells."""
    ref = xyz[:, 0]
    matrix = np.linalg.inv((xyz[:, 1:] - ref[:, None]).transpose(0, 2, 1))
    tree = cKDTree(xyz.mean(axis=1))
    low, high = xyz.min(axis=1) - 1e-8, xyz.max(axis=1) + 1e-8

    def inside(q, idx):
        w = np.einsum("...ij,...j->...i", matrix[idx], q - ref[idx])
        return (w.min(axis=-1) >= -1e-7) & (w.sum(axis=-1) <= 1 + 1e-7)

    for first in range(0, len(queries), 2048):
        q = queries[first : first + 2048]
        idx = tree.query(q, k=min(len(xyz), 24))[1].reshape(len(q), -1)
        missing = ~inside(q[:, None], idx).any(axis=1)
        for point in q[missing]:
            subset = np.flatnonzero(((low <= point) & (high >= point)).all(axis=1))
            if not inside(point, subset).any():
                return False
    return True


def partition(backend, spec):
    points = backend.centre[backend.hs] * 1000
    if spec.symmetry == "none":
        return np.arange(len(points)), []
    mesh = backend.mesh
    xyz = mesh.points_mm[mesh.tetrahedra[backend.hs]]
    bounds = xyz.reshape(-1, 3)
    centre = (bounds.min(axis=0) + bounds.max(axis=0)) / 2
    if spec.symmetry == "plane":
        normal = np.array(spec.plane[:3])
        length = np.linalg.norm(normal)
        require(length > 1e-10, "Enter a nonzero plane normal.")
        planes = [(normal / length, spec.plane[3] / length)]
    else:
        planes = [(np.eye(3)[k], centre[k]) for k in range(3) if "xyz"[k] in spec.symmetry]
    tags = mesh.entity[backend.hs]
    folded = points.copy()
    for normal, offset in planes:

        def reflect(q, normal=normal, offset=offset):
            return q - 2 * (q @ normal - offset)[:, None] * normal

        for tag in np.unique(tags):
            subset = xyz[tags == tag]
            require(
                covered(subset, reflect(points[tags == tag])),
                f"Solid {tag} has incomplete mirror coverage. Adjust the plane or design region.",
            )
        below = folded @ normal < offset
        folded[below] = reflect(folded[below])
    origin = centre if spec.symmetry != "plane" else planes[0][0] * planes[0][1]
    index = np.floor((folded - origin) / spec.pitch_mm + 1e-9)
    _, group = np.unique(np.column_stack((tags, index)), axis=0, return_inverse=True)
    return group.ravel(), [{"normal": n.tolist(), "offset_mm": float(v)} for n, v in planes]


def constrain(x, volume, limit, lo, hi):
    require(volume.sum() * lo <= limit + 1e-9, "Budget below minimum loading.")
    a, b = 0.0, max(0.0, float(x.max() - lo))
    if np.clip(x, lo, hi) @ volume <= limit:
        return np.clip(x, lo, hi)
    for _ in range(48):
        mid = (a + b) / 2
        if np.clip(x - mid, lo, hi) @ volume > limit:
            a = mid
        else:
            b = mid
    return np.clip(x - b, lo, hi)


def quantize(x, volume, limit, levels):
    """Round once per orbit. Spend remaining volume by largest rounding benefit."""
    idx = np.searchsorted(levels, x + 1e-12, side="right") - 1
    require((idx >= 0).all(), "Loading below the first recipe.")
    v = levels[idx].copy()
    cost = (levels[np.minimum(idx + 1, len(levels) - 1)] - v) * volume
    room = limit - v @ volume
    require(room >= -1e-7, "Infeasible discrete loading.")
    benefit = np.divide((x - v) * volume, cost, out=np.zeros_like(x), where=cost > 0)
    for i in np.argsort(-benefit, kind="stable"):
        if benefit[i] <= 1e-9:
            break
        if cost[i] <= room + 1e-12:
            v[i] = levels[idx[i] + 1]
            room -= cost[i]
    return v


def recipes(backend, spec, reference, cancel, progress):
    """Generate physical candidates; all gradients and budgets act on whole orbits."""
    cfg = backend.cfg
    levels = np.array(sorted({float(v) for v in cfg.levels}))
    require(len(levels) >= 2 and levels[0] >= 0 and levels[-1] <= 1, "Declare discrete recipes first.")
    require(cfg.allowed_fractions(levels).all(), "Recipe outside the configured design bounds.")
    require(not cfg.allow_pure_diamond or 1.0 not in levels, "Solid inserts need a separate discrete search.")
    volume = backend.V_design * 1e9
    limit = reference * spec.percent / 100
    group, planes = partition(backend, spec)
    weight = np.bincount(group, weights=volume)
    history = []
    metadata = {
        "planes": planes,
        "variables": len(weight),
        "budget_mm3": limit,
        "reference_mm3": reference,
        "levels": levels.tolist(),
        "history": history,
        "parameterization": "folded centroid grid" if planes else "elements",
    }
    lo, hi = levels[0], levels[-1]
    seed = np.full(len(weight), min(hi, limit / weight.sum()))
    require(seed[0] >= lo - 1e-10, "Budget below minimum recipe.")

    def sample(v, gradient, phase):
        if cancel.is_set():
            raise Cancelled("Search cancelled.")
        values = v[group]
        result = backend.evaluate(values, need_grad=gradient, apply_filter=False)
        low = np.full(len(weight), np.inf)
        high = np.full(len(weight), -np.inf)
        np.minimum.at(low, group, result.vd_phys)
        np.maximum.at(high, group, result.vd_phys)
        require(
            np.allclose(result.vd_phys, values, atol=1e-10, rtol=0),
            "Physical recipe changed during evaluation.",
        )
        history.append(
            {
                "phase": phase,
                "peak_K": float(result.T_max),
                "KS_K": float(result.T_ks),
                "diamond_mm3": float(weight @ v),
                "mirror_residual": float(np.max(high - low)),
            }
        )
        progress(f"{phase} · {result.T_max:.4f} K · {weight @ v:.4f} mm³")
        return result

    x = seed.copy()
    best = x.copy()
    minimum = float("inf")
    for k in range(spec.iterations):
        ev = sample(x, True, f"Projected gradient {k + 1}")
        if ev.T_ks < minimum:
            minimum, best = ev.T_ks, x.copy()
        # dKS/dg is the sum over all member tetrahedra. Use a diagonal volume metric.
        gradient = np.bincount(group, weights=ev.dTks_dx) / weight
        scale = max(float(np.percentile(abs(gradient), 90)), 1e-12)
        x = constrain(x - 0.18 * gradient / scale / np.sqrt(1 + k), weight, limit, lo, hi)
    if sample(x, False, "Continuous check").T_ks < minimum:
        best = x.copy()
    trials = []

    def add(v):
        require(np.isin(v, levels).all() and v @ weight <= limit + 1e-7, "Invalid projected recipe.")
        if not any(np.array_equal(v, u) for u in trials):
            trials.append(v)

    discrete = quantize(best, weight, limit, levels)
    add(discrete)
    if spec.kind == "problem1":
        upper = sample(discrete, False, "Temperature feasibility")
        if upper.T_max > spec.limit_K:
            raise ValueError("No feasible recipe found within the search budget and temperature limit.")
        order = np.argsort(gradient, kind="stable")

        def prefix(n):
            candidate = np.full_like(discrete, lo)
            candidate[order[:n]] = discrete[order[:n]]
            return candidate

        left, right = 0, len(order)
        if sample(prefix(0), False, "Minimum loading").T_max <= spec.limit_K:
            right = 0
        for _ in range(min(spec.iterations + 4, 20)):
            if right - left < 2:
                break
            mid = (left + right) // 2
            if sample(prefix(mid), False, "Problem 1 · mass reduction").T_max <= spec.limit_K:
                right = mid
            else:
                left = mid
        trials = [prefix(right)]
    elif spec.kind == "problem3":
        for fraction in (0.5, 0.0):
            add(quantize(seed + fraction * (best - seed), weight, limit, levels))
        add(
            quantize(
                constrain(best * 0.75, weight, limit, lo, hi),
                weight,
                limit * 0.75 if lo == 0 else limit,
                levels,
            )
        )
    return [v[group] for v in trials], metadata
