"""Physical overlays. Keep scalar samples intact through sectioning and comparison."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Literal

import numpy as np

from . import catalog, ccx

Overlay = Literal["native", "velocity", "displacement", "axis1", "axis3", "ellipsoid", "shear", "traction"]
AXES = ("axis1", "axis3", "ellipsoid")
TRACTIONS = ("shear", "traction")


def needs_tensor(src, q):
    """Validate combinations before entering the shared, unprojected field cache."""
    mode = q.overlay
    if mode == "native":
        return False
    if src["solver"] == catalog.CFD:
        if mode == "velocity" and q.region.startswith("fluid:") and q.field in ("p", "p_rgh", "speed", "T"):
            return False
    elif src["solver"] == catalog.CCX:
        if q.field in ccx.BONDED and mode in TRACTIONS:
            return False
        if q.region.startswith("body:") and q.field in (*ccx.STRESS, *ccx.SLICE_STRESS):
            if mode == "displacement":
                return False
            if mode in AXES or (q.plane and mode in TRACTIONS):
                return True
    raise ValueError(f"Overlay {mode} unavailable for {q.region}/{q.field}.")


def velocity(base, source):
    if (
        source.vectors is None
        or source.unit != "m/s"
        or base.location != source.location
        or base.topology != source.topology
        or not np.array_equal(base.ids, source.ids)
        or not np.array_equal(base.xyz, source.xyz)
    ):
        raise ValueError("Velocity needs matching U components at the scalar samples.")
    return replace(
        base, vectors=source.vectors, vector_unit=source.unit, note=base.note + " Velocity from U · m/s."
    ).validate()


def _motion(f):
    if f.displacement is None:
        raise ValueError("Missing nodal displacement.")
    if f.location == "cell":
        return 1000 * f.displacement[f.cells].mean(axis=1)
    # A tetrahedron can intersect a plane in a quad. Integrate the linear
    # displacement over both triangles to sample at its true area centroid.
    xyz = f.points[f.triangles]
    area = np.linalg.norm(np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), axis=1) / 2
    u = np.zeros_like(f.xyz)
    np.add.at(u, f.samples[:, 0], f.displacement[f.triangles].mean(axis=1) * area[:, None])
    return 1000 * u / f.weights[:, None]


def project(f, q):
    """Resolve vectors before B−A. Preserve tensor components for principal axes."""
    mode = q.overlay
    if mode in AXES:
        return replace(f, vectors=None, vector_unit="MPa")
    if mode == "displacement":
        return replace(
            f, vectors=_motion(f), vector_unit="µm", note=f.note + " Displacement at centroids · µm."
        ).validate()
    if mode in TRACTIONS:
        if q.field in ccx.STRESS:
            stress = ccx.slice_stress(replace(f, values=f.extras["Sxx"]), "slice_" + mode, q.plane)
            f = replace(f, extras=stress.extras)
        prefix = "shear_" if mode == "shear" else "t"
        v = np.column_stack([f.extras[prefix + c] for c in "xyz"])
        return replace(f, vectors=v, vector_unit="MPa", note=f.note + f" Overlay · {mode}.").validate()
    return f


def _eigensystem(tensors):
    """Independent symmetric 3x3 problems. Keep LAPACK and the original sample order."""
    if len(tensors) < 200_000:
        return np.linalg.eigh(tensors)
    values = np.empty(tensors.shape[:2])
    axes = np.empty(tensors.shape)

    def solve(start):
        block = slice(start, start + 65536)
        values[block], axes[block] = np.linalg.eigh(tensors[block])

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(solve, range(0, len(tensors), 65536)))
    return values, axes


def principal(f, mode, delta=False, *, display_only=False):
    """Diagonalise σ (or Δσ). Repeated eigenspaces have no unique axis."""
    extra = f.extras.copy()
    tensor = np.stack([[extra["S" + "".join(sorted((i, j)))] for j in "xyz"] for i in "xyz"])
    values, axes = _eigensystem(tensor.transpose(2, 0, 1))
    del tensor
    values, axes = values[:, ::-1], axes[:, :, ::-1]
    peak = np.max(np.abs(values), axis=1)
    distinct = -np.diff(values, axis=1) > (1e-12 + 1e-8 * peak[:, None])
    valid = (distinct[:, 0], distinct.all(axis=1), distinct[:, 1])
    for i, unique in enumerate(valid):
        if display_only and mode != "ellipsoid" and i + 1 != int(mode[-1]):
            continue
        v = axes[:, :, i].copy()
        # Canonical sign for reproducible CSV output, never an arrow direction.
        major = v[np.arange(len(v)), np.abs(v).argmax(axis=1)]
        v[major < 0] *= -1
        v[~unique] = 0
        extra[f"sigma{i+1}_MPa"] = values[:, i]
        extra[f"axis{i+1}_valid"] = unique
        for j, c in enumerate("xyz"):
            extra[f"e{i+1}{c}"] = v[:, j]
    if mode == "ellipsoid":
        extra["glyph_MPa"] = peak
    else:
        idx = 0 if mode == "axis1" else 2
        extra["glyph_MPa"] = np.where(valid[idx], np.abs(values[:, idx]), 0)
    source = "σB − σA" if delta else "σ"
    note = f" Principal axes of {source} · ± equivalent. Repeated axes suppressed (valid = 0)."
    return replace(f, extras=extra, note=f.note + note, vector_unit="MPa").validate()
