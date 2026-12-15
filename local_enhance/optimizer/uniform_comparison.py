"""Compare the verified design with physically uniform diamond loadings on its thermal model."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from contextlib import ExitStack

import numpy as np

from .projection import MAX_COMPOSITE_FRACTION
from .voxel_map import VoxelBackend

log = logging.getLogger("optimizer")


def same_fraction(a, b):
    """Allow volume summation roundoff without conflating a composite with pure diamond."""
    if a == 1.0 or b == 1.0:
        return a == b
    return math.isclose(a, b, rel_tol=2e-14)


def uniform_fractions(cfg, count: int) -> list[float]:
    """Sample the available composite interval with copper and pure diamond as distinct references."""
    if "composite_v_max" not in cfg.opt:
        if cfg.v_min == 1.0:
            return [0.0, 1.0]
        return np.linspace(0.0, cfg.v_max, count).tolist()
    fractions = {0.0, *np.linspace(cfg.v_min, cfg.composite_v_max, count).tolist()}
    if cfg.allow_pure_diamond:
        fractions.add(1.0)
    return sorted(fractions)


def physics_id(cfg, source, arrays, *, parts=None):
    """Identify the discretised comparison problem independently of the optimisation target."""
    settings = {key: cfg[key] for key in ("geometry", "mesh", "materials", "power", "exterior",
                                          "analysis", "manufacturing", "solver")}
    settings.update(version=1, source=source, v_max=cfg.v_max, parts=parts)
    if "composite_v_max" in cfg.opt:
        settings.update(composite_v_max=cfg.composite_v_max, allow_pure_diamond=cfg.allow_pure_diamond,
                        v_min=cfg.v_min, v_min_mode=cfg.v_min_mode,
                        porosity_reference_fraction=cfg.porosity_reference_fraction)
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode())
    for values in arrays:
        arr = np.ascontiguousarray(values)
        digest.update(f"|{arr.dtype.str}:{arr.shape}|".encode("ascii"))
        digest.update(arr.data)
    return digest.hexdigest()


def _uniform_peak(solver, fraction, volume_mm3):
    ev = solver.evaluate(np.full(solver.n_design, fraction), need_grad=False, apply_filter=False)
    peak = float(ev.T_max)
    if not math.isfinite(peak) or peak <= 0:
        raise ValueError("the solver returned an invalid chip peak")
    if not math.isclose(ev.V_dia * 1e9, fraction * volume_mm3, rel_tol=1e-9, abs_tol=volume_mm3 * 1e-14):
        raise ValueError("the uniform reference used a different diamond volume")
    return peak


def _complete_samples(inner, missing, volume_mm3, samples, progress):
    if not missing:
        return []
    issues = []
    with ExitStack() as stack:
        try:
            solver = stack.enter_context(inner.uniform_workspace())
        except OSError as exc:
            log.warning("Could not prepare the uniform comparison workspace: %s", exc)
            return ["solver workspace"]
        for fraction in missing:
            if progress is not None:
                progress(fraction)  # cancellation and remote deadlines belong to the parent job
            try:
                samples[fraction] = _uniform_peak(solver, fraction, volume_mm3)
            except (RuntimeError, ValueError, OSError, ArithmeticError, KeyError) as exc:
                # Each reference is independent. Preserve the successful solves and final design.
                log.warning("Uniform reference at %.9g vol%% failed: %s", fraction * 100, exc)
                issues.append(f"{fraction * 100:.5g} vol%")
    return issues


def uniform_comparison(backend, cfg, pre, mode, final, final_field, progress=None):
    volume = backend.V_hs * 1e9
    fraction = final["V_dia_mm3"] / volume
    uniform = np.all(final_field == final_field[0])
    if uniform:
        fraction = float(final_field[0])
    elif cfg.allow_pure_diamond:
        fraction = min(fraction, MAX_COMPOSITE_FRACTION)
        if np.all(final_field <= cfg.composite_v_max):
            fraction = min(fraction, cfg.composite_v_max)
    elif fraction > cfg.v_max and same_fraction(fraction, cfg.v_max):
        fraction = cfg.v_max
    # With a spatially constant physical field every eligible cell has the same
    # loading, including when the optimisation groups cells into design voxels.
    inner = backend.inner if isinstance(backend, VoxelBackend) else backend
    samples = {0.: pre["T_max_Cu"], cfg.v_max: pre["T_max_vmax"]}
    for v, peak, _ks in pre.get("uniform_sweep", ()):
        if not any(same_fraction(v, known) for known in samples):
            samples[v] = peak
    targets = list(samples) if cfg.transient else uniform_fractions(cfg, 6)

    # Ratios of summed cell volumes can differ from a prescribed fraction by a
    # few floating-point digits. Never use a neighbouring concentration as a proxy.
    below_minimum = "composite_v_max" in cfg.opt and 0.0 < fraction < cfg.v_min
    gap = below_minimum or cfg.composite_v_max < fraction < 1.0
    same = fraction if gap else next((v for v in targets if same_fraction(v, fraction)), fraction)
    if uniform:
        samples[same] = final["T_max"]
    targets = list(dict.fromkeys([same, *targets]))
    missing = [v for v in targets if v not in samples and not (gap and v == same)]
    issues = _complete_samples(inner, missing, volume, samples, progress)
    if gap:
        issues.append("the same-volume loading outside the allowed composite range")

    comparison = {
        "version": 1, "source": inner.comparison_source, "eligible_volume_mm3": volume,
        "uniform": [{"fraction": float(v), "T_max_K": peak} for v, peak in sorted(samples.items())],
        "designs": [{"mode": mode, "fraction": fraction, "V_dia_mm3": final["V_dia_mm3"],
                     "T_max_K": final["T_max"], "uniform_T_max_K": samples.get(same),
                     "constraint_satisfied": final["constraint_satisfied"]}],
        "status": "partial" if issues else "complete",
    }
    if issues:
        comparison["reason"] = "Uniform comparison unavailable for " + ", ".join(issues) + "."
    try:
        signature = inner.comparison_physics_id()
    except (ValueError, TypeError, OSError) as exc:
        log.warning("Could not fingerprint uniform comparison inputs: %s", exc)
        signature = None
    if signature:
        comparison["physics_id"] = signature
    return comparison
