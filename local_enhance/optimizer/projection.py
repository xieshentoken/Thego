"""Multi-level smoothed Heaviside projection (spec 3.3, Problem 2).

Within each interval [L_k, L_{k+1}] of the user's discrete levels the filtered
field is mapped through the standard tanh projection with threshold eta = 0.5:

    s     = (x - L_k) / (L_{k+1} - L_k)
    H(s)  = (tanh(b*eta) + tanh(b*(s - eta))) / (tanh(b*eta) + tanh(b*(1 - eta)))
    P(x)  = L_k + (L_{k+1} - L_k) * H(s)

P is continuous, monotone, maps every level onto itself, and tends to a
staircase onto the levels as b -> infinity.  ``beta=None`` (or 0) = identity.

The same formula is implemented in C++ in ``gradThermalOptFoam`` (projection.H).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


MAX_COMPOSITE_FRACTION = float(np.nextafter(1.0, 0.0))


def design_processing(cfg, x: np.ndarray, apply_filter: bool, proj):
    """Keep solid inserts out of the continuous density filter and projection."""
    if "composite_v_max" in cfg.opt:
        is_pure = x == 1.0
        composite = (x >= 0.0) & (x <= cfg.composite_v_max)
        if not np.all(composite | (cfg.allow_pure_diamond & is_pure)):
            raise ValueError("The design contains a fraction outside the composite range and permitted pure recipe.")
        if np.any(is_pure):
            return False, None
        if proj is not None and proj.levels[-1] > cfg.composite_v_max:
            levels = tuple(level for level in proj.levels if level <= cfg.composite_v_max)
            if not levels:
                raise ValueError("The projection has no recipe in the configured composite range.")
            proj = MultiLevelProjection(levels, proj.beta, proj.eta)
    if cfg.v_min == 1.0:
        return False, None
    return apply_filter, proj


def filtered_fraction(raw: np.ndarray, filtered: np.ndarray, adjacency) -> np.ndarray:
    """Enforce the filter's maximum principle at the discontinuous pure-diamond endpoint."""
    # A constant pure field must remain exactly pure. Conversely, rounding a filtered
    # composite up to 1 would silently replace its material before the final solve.
    lo, hi = raw.min(), raw.max()
    if lo == hi:
        return raw.copy()
    if hi < 1.0:
        return np.clip(filtered, lo, hi)
    # The Helmholtz inverse mixes every connected component. Exact 1 survives only
    # on components with no composite or copper input, even when the solve rounded up.
    a, b, area = adjacency()
    graph = coo_matrix((area, (a, b)), shape=(raw.size, raw.size))
    count, labels = connected_components(graph, directed=False)
    pure = np.ones(count, dtype=bool)
    pure[labels[raw < 1.0]] = False
    return np.where(pure[labels], 1.0, np.clip(filtered, lo, MAX_COMPOSITE_FRACTION))


@dataclass(frozen=True)
class MultiLevelProjection:
    levels: tuple[float, ...]
    beta: float | None = None
    eta: float = 0.5

    @property
    def active(self) -> bool:
        return self.beta is not None and self.beta > 0.0

    def __call__(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return (P(x), dP/dx) element-wise."""
        x = np.asarray(x, dtype=float)
        if len(self.levels) == 1:
            return np.full_like(x, self.levels[0]), np.zeros_like(x)
        if not self.active:
            return x.copy(), np.ones_like(x)
        lv = np.asarray(self.levels, dtype=float)
        xc = np.clip(x, lv[0], lv[-1])
        k = np.clip(np.searchsorted(lv, xc, side="right") - 1, 0, len(lv) - 2)
        lo, hi = lv[k], lv[k + 1]
        w = hi - lo
        s = (xc - lo) / w
        b, e = float(self.beta), self.eta
        den = np.tanh(b * e) + np.tanh(b * (1.0 - e))
        th = np.tanh(b * (s - e))
        y = lo + w * (np.tanh(b * e) + th) / den
        y = np.clip(y, lo, hi)
        if lv[-1] == 1.0:
            y = np.where(xc == 1.0, 1.0, np.minimum(y, MAX_COMPOSITE_FRACTION))
        dy = b * (1.0 - th**2) / den  # w * dH/ds * ds/dx, the w's cancel
        dy = np.where((x < lv[0]) | (x > lv[-1]), 0.0, dy)
        return y, dy


def snap_to_levels(x: np.ndarray, levels) -> np.ndarray:
    """Hard quantisation to the nearest level (post-processing)."""
    lv = np.asarray(levels, dtype=float)
    idx = np.abs(np.asarray(x)[:, None] - lv[None, :]).argmin(axis=1)
    return lv[idx]


def grayness(x: np.ndarray, levels, weights: np.ndarray | None = None) -> float:
    """Measure of non-discreteness in [0, 1]: 0 = every cell sits on a level.

    Uses 4 s (1 - s) inside the enclosing level interval (1 at the mid-point).
    """
    lv = np.asarray(levels, dtype=float)
    if len(lv) == 1:
        return 0.0
    xc = np.clip(np.asarray(x, dtype=float), lv[0], lv[-1])
    k = np.clip(np.searchsorted(lv, xc, side="right") - 1, 0, len(lv) - 2)
    s = (xc - lv[k]) / (lv[k + 1] - lv[k])
    g = 4.0 * s * (1.0 - s)
    if weights is None:
        return float(g.mean())
    return float((g * weights).sum() / weights.sum())
