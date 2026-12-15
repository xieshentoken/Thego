"""Local diamond fractions on the eligible physical design units."""
from __future__ import annotations

import numpy as np

from .projection import MAX_COMPOSITE_FRACTION


def enforce_local_bounds(fractions: np.ndarray, lower: float, upper: float, min_mode: str, *,
                         composite_v_max: float | None = None) -> np.ndarray:
    """Keep continuous recipes and map the filled-only gap to its nearest endpoints."""
    bounded = np.clip(fractions, 0.0 if min_mode == "filled" else lower, upper)
    if min_mode == "filled" and lower > 0.0:
        bounded = np.where(bounded <= lower / 2, 0.0, np.maximum(bounded, lower))
    if composite_v_max is not None:
        bounded = np.where(bounded == 1.0, 1.0, np.minimum(bounded, composite_v_max))
    return bounded


def local_fraction_stats(fractions: np.ndarray, volumes: np.ndarray, *, allowed_min: float | None = None,
                         allowed_max: float | None = None, min_mode: str | None = None,
                         composite_v_max: float | None = None, allow_pure_diamond: bool | None = None) -> dict:
    """Summarise actual recipes, with a volume-weighted mean and optional bounds check."""
    values = np.asarray(fractions, dtype=float)
    weights = np.asarray(volumes, dtype=float)
    if (values.ndim != 1 or not values.size or values.shape != weights.shape
            or not np.all(np.isfinite(values)) or not np.all(np.isfinite(weights) & (weights > 0.0))):
        raise ValueError("Local fraction statistics require finite fractions and positive design volumes.")

    minimum = float(values.min())
    maximum = float(values.max())
    positive = values[values > 0.0]
    minimum_positive = float(positive.min()) if positive.size else None
    within_bounds = None
    if allowed_min is not None and allowed_max is not None and min_mode in ("filled", "all"):
        # Relative slack accounts for solver/export roundoff without treating a small nonzero limit as zero.
        floor = minimum_positive if min_mode == "filled" else minimum
        # A pure recipe and even the closest representable composite are different materials.
        ceiling_ok = maximum <= allowed_max * (1.0 + 1e-10) and (maximum < 1.0 or maximum == allowed_max == 1.0)
        lower_bound = allowed_min if allowed_min == 1.0 else allowed_min * (1.0 - 1e-10)
        within_bounds = minimum >= 0.0 and ceiling_ok and (floor is None or floor >= lower_bound)
        if composite_v_max is not None and allow_pure_diamond is not None:
            legal = (((values >= allowed_min) & (values <= composite_v_max))
                     | ((min_mode == "filled") & (values == 0.0))
                     | (allow_pure_diamond & (values == 1.0)))
            within_bounds = within_bounds and bool(np.all(legal))
    mean = minimum if minimum == maximum else float(np.average(values, weights=weights))
    if minimum < 1.0 <= mean and maximum <= 1.0:
        mean = MAX_COMPOSITE_FRACTION
    stats = {
        "minimum": minimum, "maximum": maximum, "minimum_positive": minimum_positive,
        "mean": mean, "has_zero": bool(np.any(values == 0.0)),
        "within_bounds": within_bounds, "allowed_min": allowed_min, "allowed_max": allowed_max,
        "min_mode": min_mode,
    }
    if composite_v_max is not None and allow_pure_diamond is not None:
        stats.update(composite_v_max=composite_v_max, allow_pure_diamond=allow_pure_diamond)
    return stats
