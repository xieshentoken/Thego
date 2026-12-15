"""Small, JSON-safe heat ledger shared by saved designs and checkpoint readers."""
from __future__ import annotations

import math


def finite(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    return None


def powers(items):
    return {str(name): finite(value) for name, value in items.items()}


def total(items):
    values = list(items.values())
    if not values or None in values:
        return None
    return finite(sum(values))


def reconciles(items, target):
    measured = total(items)
    return (measured is not None and target is not None
            and math.isclose(measured, target, rel_tol=1e-5, abs_tol=1e-6))


def ledger(origin, input_W, solid_W, terms, *, sources=None, boundary_W=None, boundaries=None,
           regions=None, status="model"):
    """Two nested control volumes. Never add the fluid outlet to the wet-wall sum."""
    return {
        "version": 1, "origin": origin, "status": status,
        "input_W": finite(input_W), "solid_W": finite(solid_W), "boundary_W": finite(boundary_W),
        "terms_W": powers(terms), "boundaries_W": powers(boundaries or {}),
        "sources_W": powers(sources or {}), "regions_W": {
            str(name): powers(values) for name, values in (regions or {}).items()
        },
    }



def surface_rates(origin, sources, kind, conv, rad, groups, names):
    """Integrate per-face W by part. Group IDs can be sparse STEP tags."""
    import numpy as np

    terms = {kind: float(conv.sum())}
    if rad is not None:
        terms["radiation"] = float(rad.sum())
    ids, indices = np.unique(groups, return_inverse=True)
    conv_sums = np.bincount(indices, conv)
    rad_sums = np.bincount(indices, rad) if rad is not None else np.zeros(len(ids))
    regions = {}
    for tag, q, r in zip(ids, conv_sums, rad_sums, strict=True):
        regions[names.get(int(tag), f"Part {tag}")] = {
            kind: q, **({"radiation": r} if rad is not None else {}), "net": q + r}
    return ledger(origin, total(sources), total(terms), terms, sources=sources, regions=regions)


def transient_rates(origin, sources, kind, tr):
    """Store interval powers and time-weighted averages, including independent enthalpy when available."""
    import numpy as np

    t = np.asarray(tr["t"])
    dt = np.diff(np.r_[0., t])
    power = total(sources)
    scale = np.asarray(tr["step_power_scale"])
    incoming = scale * power
    outgoing = np.asarray(tr["Q_out_trace"])
    stored = tr.get("storage_trace")
    rad = tr.get("radiation_trace")
    series = {kind: outgoing if rad is None else outgoing - rad}
    if rad is not None:
        series["radiation"] = rad
    data = {"input_W": incoming, "solid_W": outgoing, "storage_W": incoming - outgoing if stored is None else stored}
    if (not len(t) or not np.all(dt > 0) or any(a.shape != t.shape or not np.all(np.isfinite(a))
                                                for a in (*data.values(), *series.values(), t))):
        raise ValueError("Invalid energy trace or timestep sequence.")

    def mean(a):
        return float((dt @ a) / t[-1])

    record = ledger(origin, mean(incoming), mean(outgoing), {key: mean(a) for key, a in series.items()},
                    sources={name: value * mean(scale) for name, value in sources.items()})
    record.update(transient=True, storage_W=mean(data["storage_W"]), derived=stored is None,
                  energy_J={key[:-2]: float(dt @ a) for key, a in data.items()},
                  trace={"t_s": t.tolist(), **{key: a.tolist() for key, a in data.items()},
                         "terms_W": {key: a.tolist() for key, a in series.items()}})
    return record

