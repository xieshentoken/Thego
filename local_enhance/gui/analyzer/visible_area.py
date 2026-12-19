"""Visibility by surface quadrature, independent of canvas resolution and zoom."""

import numpy as np
from pydantic import BaseModel, ConfigDict, Field


class Eye(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    matrix: tuple[float, ...] = Field(min_length=9, max_length=9)
    center: tuple[float, float, float]
    distance: float | None = Field(default=None, gt=0)
    deform: float = Field(default=0, ge=0, le=10000)


def _occluded(faces, probes, checkpoint):
    """Cast depth rays. Bin triangles by projected extent to bound grid fanout."""
    xy = faces[:, :, :2]
    lo, hi = xy.min(1), xy.max(1)
    span = (hi - lo).max(1)
    visible = np.ones(len(probes), dtype=bool)
    # Each triangle covers at most four grid bins on its own level.
    level = np.frexp(np.maximum(span, np.ptp(xy, axis=(0, 1)).max() / 2**28))[1]
    origin = lo.min(0)
    for k in np.unique(level):
        if checkpoint:
            checkpoint()
        size = np.ldexp(1.0, k)
        ids = np.flatnonzero(level == k)
        left = np.floor((lo[ids] - origin) / size).astype(np.int64)
        right = np.floor((hi[ids] - origin) / size).astype(np.int64)
        stride = int((hi[:, 0].max() - origin[0]) / size) + 1
        base = left[:, 0] + stride * left[:, 1]
        dx, dy = (right > left).T
        bins = np.concatenate((base, base[dx] + 1, base[dy] + stride, base[dx & dy] + stride + 1))
        owners = np.concatenate((ids, ids[dx], ids[dy], ids[dx & dy]))
        order = bins.argsort()
        bins, owners = bins[order], owners[order]
        rays = np.flatnonzero(visible)
        u, v = np.floor((probes[rays, :2] - origin) / size).astype(np.int64).T
        keys = u + v * stride
        start = np.searchsorted(bins, keys)
        counts = np.searchsorted(bins, keys, side="right") - start
        ends = counts.cumsum()
        for offset in range(0, int(ends[-1]), 131072):
            if checkpoint and offset % 1048576 == 0:
                checkpoint()
            pos = np.arange(offset, min(offset + 131072, ends[-1]))
            j = np.searchsorted(ends, pos, side="right")
            face = owners[start[j] + pos - ends[j] + counts[j]]
            a, b, c = faces[face].transpose(1, 0, 2)
            x, y, z = (probes[rays[j]] - a).T
            bx, by, bz = (b - a).T
            cx, cy, cz = (c - a).T
            det = bx * cy - by * cx
            s, t = (x * cy - y * cx) / det, (y * bx - x * by) / det
            inside = (s >= -1e-10) & (t >= -1e-10) & (s + t <= 1 + 1e-10)
            visible[rays[j[inside & (s * bz + t * cz - z > 1e-9)]]] = False
    return ~visible


def surface_weights(fields, eye, checkpoint=None):
    rotation = np.array(eye.matrix).reshape(3, 3)
    if not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-7):
        raise ValueError("Invalid camera matrix.")
    projected, areas, samples, owners = [], [], [], []
    for i, f in enumerate(fields):
        if f.triangles is None or not len(f.triangles):
            raise ValueError("Visible area needs a triangulated surface.")
        points = f.points
        a, b, c = points[f.triangles].transpose(1, 0, 2)
        area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
        if eye.deform and f.displacement is not None:
            points = points + eye.deform * f.displacement
        tri = ((points - eye.center) @ rotation)[f.triangles]
        if eye.distance is not None:
            if np.any(tri[:, :, 2] >= eye.distance):
                raise ValueError("Fit the view before estimating visible area.")
            tri *= eye.distance / (eye.distance - tri[:, :, 2:])
        x, y = (tri[:, 1:] - tri[:, :1]).transpose(1, 2, 0)[:, :2]
        valid = (area > 0) & (np.abs(x[0] * y[1] - x[1] * y[0]) > area * 1e-12)
        projected.append(tri[valid])
        areas.append(area[valid])
        samples.append(f.samples[valid])
        owners.append(np.full(valid.sum(), i))
    faces = np.concatenate(projected)
    if not len(faces):
        raise ValueError("No visible surface from this angle.")
    # Three interior probes per triangle avoid edge ambiguity. Accumulate
    # the visible fraction in undeformed mm², never screen pixels.
    mean = faces.mean(1)
    fraction = np.zeros(len(mean))
    for corner in range(3):
        fraction += ~_occluded(faces, (mean + faces[:, corner]) / 2, checkpoint)
    area = np.concatenate(areas) * fraction / 3
    idx, part = np.concatenate(samples), np.concatenate(owners)
    return [
        np.bincount(idx[part == i].ravel(), np.repeat(area[part == i] / 3, 3), minlength=len(f.values))
        for i, f in enumerate(fields)
    ]
