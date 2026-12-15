"""Clip only non-design tetrahedra at the plane where the native pin geometry begins."""

from __future__ import annotations

import numpy as np

_TETRA_FACES = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]]
_PLANE_TOLERANCE_MM = 1e-9


def clip_material_mesh(points: np.ndarray, tets: np.ndarray, parts: np.ndarray,
                       limits: dict[int, float]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return lower-domain connectivity, source element indices, and volumes in mm³."""
    keep = np.ones(len(tets), dtype=bool)
    points = points.copy()
    additions = []
    clipped_tets = []
    clipped_parents = []
    for part, limit in limits.items():
        subset = np.flatnonzero(parts == part)
        xyz = points[tets[subset], 2]
        on_plane = np.abs(xyz - limit) <= _PLANE_TOLERANCE_MM
        points[tets[subset][on_plane], 2] = limit
        below = ((xyz < limit) & ~on_plane).any(axis=1)
        above = ((xyz > limit) & ~on_plane).any(axis=1)
        keep[subset[above]] = False
        cuts = {}

        def coordinates(index):
            return points[index] if index < len(points) else additions[index - len(points)]

        def append(point):
            additions.append(point)
            return len(points) + len(additions) - 1

        def intersection(a, b):
            if points[a, 2] == limit:
                return a
            if points[b, 2] == limit:
                return b
            lo, hi = sorted((a, b))
            key = (lo, hi)
            if key not in cuts:
                start, end = points[[lo, hi]]
                cut = start + (end - start) * ((limit - start[2]) / (end[2] - start[2]))
                cut[2] = limit
                cuts[key] = append(cut)
            return cuts[key]

        for cell in subset[above & below]:
            tet = tets[cell]
            faces = []
            cap = set()
            for face_ids in _TETRA_FACES:
                triangle = tet[face_ids]
                polygon = []
                for a, b in zip(triangle, np.roll(triangle, -1), strict=True):
                    if points[a, 2] <= limit:
                        polygon.append(a)
                    if (points[a, 2] < limit < points[b, 2] or points[b, 2] < limit < points[a, 2]):
                        polygon.append(intersection(a, b))
                if len(polygon) >= 3:
                    faces.append(polygon)
                cap.update(i for i in polygon if coordinates(i)[2] == limit)
            polygon = sorted(cap)
            if len(polygon) < 3:
                raise ValueError("STEP clipping produced an incomplete section polygon.")
            xy = np.array([coordinates(i)[:2] for i in polygon])
            offset = xy - xy.mean(axis=0)
            rotation = np.argsort(np.arctan2(offset[:, 1], offset[:, 0]))
            faces.append([polygon[i] for i in rotation])
            nodes = sorted({point for face in faces for point in face})
            centre = append(np.mean([coordinates(i) for i in nodes], axis=0))
            for face in faces:
                # The same diagonal on both tetrahedra preserves a conforming boundary.
                anchor = face.index(min(face))
                face = face[anchor:] + face[:anchor]
                for index in range(1, len(face) - 1):
                    clipped_tets.append([centre, face[0], face[index], face[index + 1]])
                    clipped_parents.append(cell)

    parents = np.r_[np.flatnonzero(keep), np.asarray(clipped_parents, dtype=int)]
    if additions:
        points = np.vstack((points, additions))
    cells = np.vstack((tets[keep], np.asarray(clipped_tets, dtype=int).reshape(-1, 4)))
    xyz = points[cells]
    volumes = np.abs(np.linalg.det(xyz[:, 1:] - xyz[:, :1])) / 6
    if np.any(volumes <= 0):
        raise ValueError("STEP clipping produced a degenerate tetrahedron.")
    return points, cells, parents, volumes
