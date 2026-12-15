"""Physical plane cuts in undeformed mm space, preserving source discontinuities."""

from __future__ import annotations

from dataclasses import replace
from itertools import combinations

import numpy as np

from .types import Field


class EmptySection(ValueError):
    """A valid plane misses the region, or touches only a point or edge."""

    def __init__(self):
        super().__init__("Plane does not cut a nonzero area in this region.")


# VTK tetrahedron and VTK_HEXAHEDRON. Only source edges are sampled, never a
# nearest-neighbour lookup in the assembled cloud of unrelated regions.
_EDGES = {
    4: np.asarray(list(combinations(range(4), 2))),
    8: np.asarray(
        [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]]
    ),
}


def _intersection(cells, distance):
    """Return global edge/vertex addresses and the originating cell of each hit."""
    sign = np.sign(distance).astype(np.int8)
    labels = sign[cells]
    selected = (labels.min(1) <= 0) & (labels.max(1) >= 0)
    original = np.flatnonzero(selected)
    labels, c = labels[selected], cells[selected]
    if (labels == 0).all(1).any():
        raise ValueError("Degenerate volume cell in section plane.")
    low, high = _EDGES[c.shape[1]].T
    i, j = np.nonzero(labels[:, low] * labels[:, high] < 0)
    a, b = np.nonzero(labels == 0)
    vertex = c[a, b]
    # A vertex lying in the plane is represented once as a zero-length edge.
    intersections = np.column_stack((np.r_[vertex, c[i, low[j]]], np.r_[vertex, c[i, high[j]]]))
    parent = np.r_[a, i]
    counts = np.bincount(parent, minlength=len(c))
    use = counts >= 3
    # A cut along a shared face has two owners. Choose the positive side when
    # present, and keep an exterior face even when only its negative side exists.
    owners = {}
    for k in np.flatnonzero(use & (np.bincount(i, minlength=len(c)) == 0)):
        key = tuple(sorted(c[k, labels[k] == 0]))
        if key in owners:
            if labels[k].max() == 0:
                use[k] = False
                continue
            use[owners[key]] = False
        owners[key] = k
    if not use.any():
        raise EmptySection()
    mask = use[parent]
    edges, inverse = np.unique(np.sort(intersections[mask], axis=1), axis=0, return_inverse=True)
    return original[parent[mask]], edges.T, inverse.ravel()


def _triangulate(normal, xyz, parent, index):
    """Wind each convex polygon around its own centre, then make a triangle fan."""
    cells, group, sizes = np.unique(parent, return_inverse=True, return_counts=True)
    group = group.ravel()
    centres = np.zeros((len(cells), 3))
    np.add.at(centres, group, xyz[index])
    rel = xyz[index] - centres[group] / sizes[group, None]
    u = np.cross(normal, np.eye(3)[np.argmin(abs(normal))])
    v = np.cross(normal, u)
    angle = np.arctan2(rel @ v, rel @ u)
    order = np.lexsort((angle, group))
    ordered = index[order]
    # Use the same physical fan apex under source element/node renumbering.
    start = sizes.cumsum() - sizes
    rank = np.arange(len(order)) - start[group[order]]
    apex = np.lexsort((*xyz[ordered].T[::-1], group[order]))[start]
    shifted = (rank + apex[group[order]] - start[group[order]]) % sizes[group[order]]
    ordered = ordered[start[group[order]] + shifted]
    owner = np.repeat(np.arange(len(cells)), sizes - 2)
    j = np.flatnonzero((rank >= 1) & (rank < sizes[group[order]] - 1))
    tri = np.column_stack((ordered[start[owner]], ordered[j], ordered[j + 1]))
    a, b, c = xyz[tri].transpose(1, 0, 2)
    areas = np.cross(b - a, c - a) @ normal / 2
    if not (areas > 0).all():
        raise ValueError("Degenerate or non-convex section. Try another plane.")
    return cells, owner, tri, areas


def unit_normal(plane):
    if len(plane) != 4:
        raise ValueError("A plane requires a normal and an optional offset in mm.")
    n = np.asarray(plane[:3], dtype=np.float64)
    norm = np.linalg.norm(n)
    if n.shape != (3,) or not np.isfinite(norm) or norm == 0:
        raise ValueError("Choose a finite nonzero section normal.")
    return n / norm


def section(f: Field, plane: list[float | None]) -> tuple[Field, float]:
    """Cut at dot(unit_normal, x_mm) == offset_mm. Missing offset centres A."""
    n = unit_normal(plane)
    f = replace(f).validate()
    if f.cells is None or f.cells.shape[1] not in _EDGES or f.location not in ("node", "cell"):
        raise ValueError("A section requires a tetrahedral or hexahedral volume region.")
    if f.location == "cell" and len(f.cells) != len(f.values):
        raise ValueError("Missing cell field addresses.")
    if f.location == "node" and not np.array_equal(f.points, f.xyz):
        raise ValueError("Missing nodal field addresses.")

    projection = f.points @ n
    offset = float((projection.max() + projection.min()) / 2 if plane[3] is None else plane[3])
    if not np.isfinite(offset):
        raise ValueError("Choose a finite plane offset in mm.")
    distance = projection - offset
    # The spatial matcher resolves coordinates to 1e-8 mm. Treat CAD nodes
    # within that distance as a single on-plane vertex, rather than several
    # ambiguous edge intersections. Do not merge different original nodes.
    tolerance = max(1e-8, np.finfo(float).eps * max(abs(projection).max(), abs(offset)) * 64)
    distance[abs(distance) <= tolerance] = 0
    parent, (a, b), index = _intersection(f.cells, distance)
    fraction = np.divide(distance[a], distance[a] - distance[b], out=np.zeros(len(a)), where=a != b)

    def interpolate(data):
        if data is None:
            return None
        t = fraction if data.ndim == 1 else fraction[:, None]
        return data[a] + t * (data[b] - data[a])

    xyz = interpolate(f.points)
    xyz += (offset - xyz @ n)[:, None] * n
    cells, owner, tri, area = _triangulate(n, xyz, parent, index)
    common = dict(
        points=xyz,
        triangles=tri,
        displacement=interpolate(f.displacement),
        topology=f.topology,
        basis=f.basis,
        vector_unit=f.vector_unit,
    )
    if f.location == "cell":
        weights = np.bincount(owner, area)
        centres = np.zeros((len(cells), 3))
        np.add.at(centres, owner, xyz[tri].mean(axis=1) * area[:, None])
        cut = Field(
            centres / weights[:, None],
            f.values[cells],
            f.unit,
            "face",
            weights=weights,
            vectors=None if f.vectors is None else f.vectors[cells],
            ids=f.ids[cells],
            samples=np.repeat(owner[:, None], 3, axis=1),
            extras={k: val[cells] for k, val in f.extras.items()},
            note=f"{f.note} Section · cell constants, original IDs, +normal side at shared faces.".strip(),
            **common,
        )
    else:
        weights = np.bincount(tri.ravel(), np.repeat(area / 3, 3))
        sources = {k: interpolate(val) for k, val in f.extras.items()}
        sources.update(edge_start=f.ids[a], edge_end=f.ids[b], edge_fraction=fraction)
        ids = np.where(a == b, f.ids[a].astype(np.int64), -np.arange(1, len(a) + 1))
        vectors = interpolate(f.vectors)
        # Displacements can cancel inside an edge. An independent scalar
        # field, e.g. temperature, still uses its own linear interpolant.
        values = np.linalg.norm(vectors, axis=1) if f.vector_magnitude else interpolate(f.values)
        cut = Field(
            xyz,
            values,
            f.unit,
            "node",
            weights=weights,
            vectors=vectors,
            ids=ids,
            extras=sources,
            note=f"{f.note} Section · linear edge interpolation. Negative IDs are edge samples.".strip(),
            **common,
        )
    return cut.validate(), offset
