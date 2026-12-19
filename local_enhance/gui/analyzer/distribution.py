"""Read-only pane statistics on aligned solver samples, before display decimation."""

from dataclasses import replace

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from . import ccx, export
from .section import unit_normal
from .service import Region, Selection
from .visible_area import Eye, surface_weights


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    selection: Selection
    regions: list[Region] = Field(min_length=1, max_length=256)
    revision: dict[str, str | None]
    eye: Eye | None = None
    basis: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None


def moments(x, w):
    # A shifted, two-pass population moment also handles constant fields.
    mean = float(x[0] + np.average(x - x[0], weights=w))
    dx = x - mean
    sigma = float(np.sqrt(np.average(dx * dx, weights=w)))
    radius = 3 * sigma
    return {
        "mean": mean,
        "sigma": sigma,
        "radius": radius,
        "lower": mean - radius,
        "upper": mean + radius,
        "coverage": 100 * float(w[np.abs(dx) <= radius].sum() / w.sum()),
    }


def distribution(x, w):
    result = moments(x, w)
    order = x.argsort()
    sums = w[order].cumsum()
    p01, p99 = x[order[np.searchsorted(sums, sums[-1] * np.array([0.01, 0.99]))]]
    result.update(
        min=float(x.min()),
        max=float(x.max()),
        p01=float(p01),
        p99=float(p99),
        positive=float(100 * w[x > 0].sum() / w.sum()),
        negative=float(100 * w[x < 0].sum() / w.sum()),
    )
    return result


def directions(f, field, overlay, tensor, basis):
    """Signed vector components or dᵀ T d. Never average unsigned eigenvectors."""
    unit = f.vector_unit or f.unit
    if f.vectors is not None:
        label = {"µm": "Displacement", "m/s": "Velocity", "W/m²": "Heat flux"}.get(unit)
        if not label:
            label = (
                "Traction"
                if overlay == "traction" or (overlay == "native" and field in ("traction", "slice_traction"))
                else "Shear"
            )
        return label, unit, f.vectors if basis is None else f.vectors @ basis.T
    if field in ccx.UX and f.displacement is not None and f.unit == "µm":
        u = f.displacement * 1000
        return "Displacement", f.unit, u if basis is None else u @ basis.T
    if tensor is None:
        return None
    label = "Normal strain" if field in ccx.STRAIN else "Normal stress"
    if basis is None:
        return label, f.unit, tensor[:, :3]
    # CalculiX order xx yy zz xy yz xz. Off-diagonals are tensor shear.
    x, y, z = basis.T
    transform = np.stack([x * x, y * y, z * z, 2 * x * y, 2 * y * z, 2 * x * z])
    return label, f.unit, tensor @ transform


def _tensor(f, q, dataset):
    if f.vectors is not None or q.field not in (*ccx.STRESS, *ccx.STRAIN):
        return None
    strain = q.field in ccx.STRAIN
    names = ["S" + axis for axis in ccx.COMPONENTS]
    if not strain and all(name in f.extras for name in names):
        return np.column_stack([f.extras[name] for name in names])
    # Section faces and patches retain their original one-based owner element IDs.
    source = dataset()["E" if strain else "S"]
    if f.ids.min() < 1 or f.ids.max() > len(source):
        raise ValueError("Invalid tensor owner element.")
    values = source[f.ids - 1, :6]
    if strain:
        values *= 1e6
    return values


def summarize(parts, eye, basis, reference=None, checkpoint=None):
    fields = [p[0] for p in parts]
    units = {f.unit for f in fields}
    weights = {export.weight_unit(f) for f in fields}
    if len(units) != 1 or (not eye and len(weights) != 1):
        raise ValueError("Incompatible measures. Select like regions.")
    if eye:
        measures = reference if reference is not None else surface_weights(fields, eye, checkpoint)
        weight = "mm²"
    else:
        measures = [f.weights if f.weights is not None else np.ones(len(f.values)) for f in fields]
        weight = weights.pop()
    keep = [w > 0 for w in measures]
    w = np.concatenate([v[k] for v, k in zip(measures, keep)])
    if not len(w):
        raise ValueError("No visible samples.")
    x = np.concatenate([f.values[k] for f, k in zip(fields, keep)])
    result = {
        "count": len(x),
        "unit": units.pop(),
        "weight": weight,
        "total": float(w.sum()),
        "colour": distribution(x, w),
        "axes": {},
    }
    kinds = {None if p is None else p[:2] for _, p in parts}
    if len(kinds) == 1 and None not in kinds:
        result["quantity"], result["axisUnit"] = kinds.pop()
        for j, name in enumerate("XYZ" if basis is None else "UV"):
            v = np.concatenate([d[2][k, j] for (_, d), k in zip(parts, keep)])
            result["axes"][name] = moments(v, w)
    return result, measures


def compute(service, body, checkpoint):
    checkpoint()
    first = body.selection
    if first.plane and first.plane[3] is None:
        raise ValueError("Select a fixed section offset.")
    if len(set(body.regions)) != len(body.regions) or body.regions[0] != first.region:
        raise ValueError("Expected unique selected regions.")
    if body.eye and first.plane:
        raise ValueError("Use section area for a slice.")
    basis = None
    if body.basis:
        basis = np.array(body.basis)
        if (
            not first.plane
            or not np.allclose(basis @ basis.T, np.eye(2), atol=1e-7)
            or np.linalg.norm(basis @ unit_normal(first.plane)) > 1e-7
        ):
            raise ValueError("Invalid in-plane axes.")
    if service.revisions(first) != body.revision:
        raise ValueError("Results changed. Refresh the selection.")
    groups, datasets = {}, {}
    for region in body.regions:
        checkpoint()
        q = first.model_copy(update={"region": region})
        with service.lock:
            info, plots, sources = service.view(q, defer=True)
            if info["revision"] != body.revision:
                raise ValueError("Results changed. Refresh the selection.")
            if (
                q.field in ("speed", *ccx.UX)
                and plots["a"].unit == "m/s"
                and plots["a"].vectors is None
                and all(
                    any(
                        r["id"] == region and any(t["id"] == "U" for t in r["fields"])
                        for r in sources[k]["regions"]
                    )
                    for k in plots
                    if k != "delta"
                )
            ):
                _, velocity, _ = service.view(q.model_copy(update={"field": "U"}), defer=True)
                plots = {k: replace(f, vectors=velocity[k].vectors) for k, f in plots.items()}

            def dataset(key):
                if key not in datasets:
                    datasets[key] = service.tensor_fields(key)
                return datasets[key]

            tensors = {
                k: _tensor(f, q, lambda q=q, k=k: dataset(getattr(q, k)))
                for k, f in plots.items()
                if k != "delta"
            }
        if "delta" in plots and tensors["a"] is not None:
            tensors["delta"] = tensors["b"] - tensors["a"]
        for role, f in plots.items():
            d = directions(f, q.field, q.overlay, tensors.get(role), basis)
            groups.setdefault(role, []).append((f, d))
    result = {}
    reference = None
    for role in ("a", "b", "delta"):
        if len(groups.get(role, [])) != len(body.regions):
            continue
        checkpoint()
        # Aligned undeformed surfaces have identical visibility. A is the
        # reference for pointwise differences, even with deformation enabled.
        reuse = role == "delta" or (
            body.eye
            and not body.eye.deform
            and role == "b"
            and len(groups.get("delta", [])) == len(body.regions)
        )
        result[role], measures = summarize(
            groups[role], body.eye, basis, reference if reuse else None, checkpoint
        )
        if role == "a":
            reference = measures
    if service.revisions(first) != body.revision:
        raise ValueError("Results changed. Refresh the selection.")
    return result
