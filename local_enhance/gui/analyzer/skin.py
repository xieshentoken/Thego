"""Lossless C3D4 skin transport. Statistics, lookups and sections use the complete volume."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field as Property

from . import ccx, overlays, wire
from .compare import stats
from .disk_cache import fingerprint
from .service import Selection
from .types import Field

MEDIA = "application/vnd.thego.skin-v1"
LAYER = "application/vnd.thego.axes-v1"


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    selection: Selection
    token: str = Property(pattern="^[0-9a-f]{64}$")


class Probe(Query):
    role: Literal["a", "b", "delta"]
    sample: int | None = Property(default=None, strict=True, ge=1)
    position: tuple[float, float, float] | None = None


def eligible(q):
    return (not q.plane and q.region.startswith("body:") and not q.side
            and ((q.field in ccx.STRESS and q.overlay in overlays.AXES)
                 or (q.field in (*ccx.STRESS, *ccx.STRAIN, "vd") and q.overlay == "native")))


def address(q, revision):
    return fingerprint("skin", q.model_dump(), revision)


def saved(q):
    return len(q.a) == 64 and (q.b is None or len(q.b) == 64)


def indices(plot):
    # Sorted original cell order, one sample per C3D4 face. No vertex clustering.
    mask = np.zeros(len(plot.values), bool)
    owners = plot.samples[:, 0]
    mask[owners] = True
    selected = np.flatnonzero(mask)
    reverse = np.empty(len(mask), dtype=np.int32)
    reverse[selected] = np.arange(len(selected), dtype=np.int32)
    return selected, reverse[owners]


def prepare(service, q, info, plots, known):
    if (q.b and "delta" not in plots or len(plots["a"].values) < 40000
            or any(f.location != "cell" or not len(f.triangles)
                   or not np.array_equal(f.samples[:, 0], f.samples[:, 1])
                   or not np.array_equal(f.samples[:, 0], f.samples[:, 2]) for f in plots.values())):
        return None
    token = address(q, info["revision"])
    ids, samples = indices(plots["a"])
    cache = service.disk if service.limit and saved(q) else None
    key = fingerprint("stats", info["revision"], q.region, q.field, info["mapping"])
    entry = cache.get(key) if cache else None
    if entry:
        statistics = entry[0]
    else:
        if len(plots) > 1 and len(plots["a"].values) >= 200000:
            with ThreadPoolExecutor(max_workers=3) as pool:
                statistics = dict(zip(plots, pool.map(stats, plots.values())))
        else:
            statistics = {role: stats(f) for role, f in plots.items()}
        if cache:
            cache.put(key, statistics)
    compact = {}
    for role, f in plots.items():
        compact[role] = replace(f, xyz=f.xyz[ids], ids=f.ids[ids], values=f.values[ids],
                                samples=samples, extras={}, cells=None, weights=None)
    with service.lock:
        service.remember(("skin", token), (plots, ids))
    meta = dict(info, skin=dict(token=token, count=len(ids), overlay=q.overlay))
    return wire.packet(meta, compact, known, per_role=statistics)


def resolve(service, request):
    q = request.selection
    if not eligible(q):
        raise ValueError("Select a structural body field.")
    with service.lock:
        if request.token != address(q, service.revisions(q)):
            raise ValueError("Result changed. Reload the field.")
        key = ("skin", request.token)
        if key in service.cache:
            service.cache.move_to_end(key)
            return service.cache[key]
        info, plots, _ = service.view(q, defer=True)
        if request.token != address(q, info["revision"]) or (q.b and "delta" not in plots):
            raise ValueError("Structural pair changed. Reload the field.")
        ids, _ = indices(plots["a"])
        service.remember(key, (plots, ids))
        return plots, ids


def layer(service, request):
    q = request.selection
    if q.overlay not in overlays.AXES:
        raise ValueError("Choose a principal axis or ellipsoid.")
    revision = service.revisions(q)
    if address(q, revision) != request.token:
        raise ValueError("Result changed. Reload the field.")
    plots, ids = resolve(service, request)
    # The selected scalar has no influence on eigendirections.
    key = fingerprint("axes", revision, q.region, q.overlay, ids, list(plots))
    cache = service.disk if service.limit and saved(q) else None
    entry = cache.get(key) if cache else None
    if entry:
        meta, arrays = entry
    else:
        meta, arrays = {}, []
        for role, f in plots.items():
            projected = overlays.principal(f, q.overlay, role == "delta", display_only=True)
            e = projected.extras
            names = []
            if q.overlay == "ellipsoid":
                names.extend("S"+c for c in ccx.COMPONENTS)
            for j in ([1, 2, 3] if q.overlay == "ellipsoid" else [int(q.overlay[-1])]):
                names.extend([f"sigma{j}_MPa", f"axis{j}_valid", *(f"e{j}{c}" for c in "xyz")])
            meta[role] = dict(names=names, peak=float(e["glyph_MPa"].max()), note=projected.note)
            for name in names:
                column = e[name][ids]
                arrays.append(column.astype("u1") if name.endswith("_valid") else column)
            del projected, e
        if cache and revision == service.revisions(q):
            cache.put(key, meta, arrays)
    if request.token != address(q, service.revisions(q)):
        raise ValueError("Result changed during axis preparation.")
    return wire.layers(request.token, meta, arrays)


def probe(service, request):
    plots, ids = resolve(service, request)
    target = plots.get(request.role)
    if target is None or (request.sample is None) == (request.position is None):
        raise ValueError("Supply one sample ID or position.")
    if request.sample is not None and request.sample > np.iinfo(np.int64).max:
        raise ValueError("Invalid sample ID.")
    if request.sample is not None:
        matches = np.flatnonzero(target.ids == request.sample)
        if len(matches) != 1:
            raise ValueError("No unique sample with this ID in the selection.")
        at = int(matches[0])
    else:
        d = target.xyz - request.position
        at = int(np.argmin(np.linalg.norm(d, axis=1)))
    index = int(np.searchsorted(ids, at))
    result = dict(token=request.token, index=index if index < len(ids) and ids[index] == at else -1)
    for role, f in plots.items():
        row = slice(at, at+1)
        one = Field(f.xyz[row], f.values[row], f.unit, f.location, ids=f.ids[row],
                    extras={k: v[row] for k, v in f.extras.items()}).validate()
        if request.selection.overlay in overlays.AXES:
            one = overlays.principal(one, request.selection.overlay, role == "delta")
        result[role] = dict(xyz=one.xyz.tolist(), ids=one.ids.tolist(), values=one.values.tolist(),
                            extras={k: v.tolist() for k, v in one.extras.items()}, unit=f.unit)
    if request.token != address(request.selection, service.revisions(request.selection)):
        raise ValueError("Result changed during lookup.")
    return result
