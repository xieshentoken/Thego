"""Exact scalar and overlay extents on hidden parts sharing one validated mesh."""
from __future__ import annotations

import numpy as np

from . import ccx, overlays
from .compare import subtract, verify_unique
from .types import Field


def eligible(q):
    return (not q.plane and not q.side and q.field in ccx.STRESS and
            q.overlay in ("native", *overlays.AXES) and all(r.startswith("body:") for r in q.regions))


def row(q, region, datasets, extent):
    """Called only with the same mesh object and identical tag names for A and B.

    A shared ordered mesh proves identical topology, sampling and integration
    weights. Check unique positions as for a full match, without sorting node
    stars, constructing surface triangles or retaining any hidden volume.
    """
    ds = datasets["a"]
    tag = next((tag for tag, name in ds.names.items() if region == "body:" + name), None)
    if tag is None or not any(tag in (p.tag, p.other) for p in ds.patches):
        raise ValueError("Unknown or empty body.")
    mesh = ds.mesh
    ids = np.flatnonzero(mesh.entity == tag)
    cells = mesh.tetrahedra[ids]
    nodes = np.unique(cells)
    points = mesh.points_mm[nodes]
    xyz = mesh.points_mm[cells].mean(axis=1)
    if q.b:
        verify_unique(xyz)
        verify_unique(points)
    plots = {}
    for role, source in datasets.items():
        extras = {}
        if q.overlay in overlays.AXES:
            stress = source.fields["S"][ids]
            extras = {"S" + c: stress[:, j] for j, c in enumerate(ccx.COMPONENTS)}
        displacement = source.fields["U"][nodes] if "U" in source.fields else None
        plots[role] = Field(xyz, ccx.cell_value(source, q.field, ids), ccx.LABELS[q.field][1], "cell",
                            points=points, displacement=displacement, extras=extras).validate()
    if q.b:
        plots["delta"] = subtract(plots["a"], plots["b"]).validate()
    if q.overlay in overlays.AXES:
        plots = {k: overlays.principal(f, q.overlay, k == "delta", display_only=True)
                 for k, f in plots.items()}
    return dict(region=region, **{role: extent(f) for role, f in plots.items()})
