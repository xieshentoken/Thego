"""Only subtract values where geometry, sampling, support, units and bases agree."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

import numpy as np
from scipy.spatial import cKDTree

from .types import Field


class Mismatch(ValueError):
    def __init__(self, reason, grade="Incompatible"):
        super().__init__(reason)
        self.grade = grade


def permutation(a, b):
    """Return indices into B for coordinates in A order. Reject every ambiguous neighbour."""
    if a.shape != b.shape:
        raise Mismatch(f"Different counts ({len(a)} vs {len(b)}). No direct mapping.")
    dist, p = cKDTree(b).query(a, k=2, distance_upper_bound=1e-8)
    miss = (~np.isfinite(dist[:, 0])).sum()
    ambiguous = np.isfinite(dist[:, 1]).sum()
    if miss or ambiguous or len(np.unique(p[:, 0])) != len(a):
        raise Mismatch(f"No unique spatial match ({miss} unmatched, {ambiguous} ambiguous).")
    return p[:, 0]


def _rows(a):
    x = np.sort(a, axis=1)
    return x[np.lexsort(x.T)]


def verify_unique(coords, certificates=None):
    # Only reuse the uniqueness check for exactly the same coordinates.
    # All other matching rules, including incidence and support, still run.
    certificate = None
    if certificates is not None and len(coords) >= 40000:
        from .disk_cache import fingerprint
        certificate = fingerprint("unique-1e-8", coords)
        if certificates.get(certificate) == (True, []):
            return
    tree = cKDTree(coords, balanced_tree=False, compact_nodes=False)
    for i in range(0, len(coords), 262144):
        dist, _ = tree.query(
            coords[i : i + 262144], k=2, distance_upper_bound=1e-8,
            workers=6 if len(coords) >= 200_000 else 1,
        )
        if np.isfinite(dist[:, 1]).any():
            raise Mismatch("Ambiguous or duplicate sample coordinates.")
    if certificate:
        certificates.put(certificate, True)


def match(a, b, *, certificates=None):
    if (a.location, a.unit, a.basis) != (b.location, b.unit, b.basis):
        raise Mismatch("Field location, unit or reference differs.")
    if (a.vectors is None) != (b.vectors is None) or a.vector_unit != b.vector_unit:
        raise Mismatch("Different vector definitions.")
    if a.topology != b.topology or (a.cells is None) != (b.cells is None):
        raise Mismatch("Different domain connectivity or boundary assignment.")
    same = (
        np.array_equal(a.xyz, b.xyz)
        and np.array_equal(a.points, b.points)
        and np.array_equal(a.cells, b.cells)
        and np.array_equal(a.triangles, b.triangles)
        and np.array_equal(a.samples, b.samples)
    )
    if same:
        for coords in (a.xyz,) if a.xyz is a.points else (a.xyz, a.points):
            verify_unique(coords, certificates)
        order = np.arange(len(a.xyz))
        verts = np.arange(len(a.points))
    else:
        order = permutation(a.xyz, b.xyz)
        verts = order if a.points is a.xyz and b.points is b.xyz else permutation(a.points, b.points)
        reverse = verts.argsort()
        if a.cells is not None:
            remap = reverse[b.cells]
            if a.location == "cell":
                valid = np.array_equal(np.sort(a.cells, 1), np.sort(remap[order], 1))
            else:
                valid = np.array_equal(_rows(a.cells), _rows(remap))
            if not valid:
                raise Mismatch("Cell-to-vertex incidence differs.")
        if a.triangles.shape != b.triangles.shape:
            raise Mismatch("Surface topology differs.")

        def pairs(triangles, samples):
            # Pair each surface corner with its physical sample, ignoring drawing order.
            return _rows(triangles.astype(np.int64) * len(a.xyz) + samples)

        if not np.array_equal(
            pairs(a.triangles, a.samples), pairs(reverse[b.triangles], order.argsort()[b.samples])
        ):
            raise Mismatch("Face or sampling assignments differ.")
    if (
        a.weights is not None
        and b.weights is not None
        and not np.allclose(a.weights, b.weights[order], rtol=1e-7, atol=1e-12)
    ):
        raise Mismatch("Different area or volume support.")
    for axis in ("nx", "ny", "nz"):
        if axis in a.extras or axis in b.extras:
            if (
                axis not in a.extras
                or axis not in b.extras
                or not np.allclose(a.extras[axis], b.extras[axis][order], atol=1e-8)
            ):
                raise Mismatch("Observation side or normal differs.")
    b_aligned = (
        b
        if same
        else replace(
            b,
            xyz=b.xyz[order],
            points=b.points[verts],
            triangles=a.triangles,
            samples=a.samples,
            cells=a.cells,
            ids=b.ids[order],
            values=b.values[order],
            vectors=None if b.vectors is None else b.vectors[order],
            weights=None if b.weights is None else b.weights[order],
            extras={k: v[order] for k, v in b.extras.items()},
            displacement=None if b.displacement is None else b.displacement[verts],
        )
    )
    digest = sha256()
    for p in (order, verts):
        digest.update(p.astype("<i8", copy=False).tobytes())
    return b_aligned, ("Exact match" if same else "Reindexed match"), digest.hexdigest()


def subtract(a, b):
    v = None if a.vectors is None else b.vectors - a.vectors
    extra = {
        k: b.extras[k] - a.extras[k]
        for k in a.extras.keys() & b.extras.keys()
        if k not in ("nx", "ny", "nz", "residual_N")
    }
    for key in ("edge_start", "edge_end", "edge_fraction"):
        if key in a.extras:
            extra[key] = a.extras[key]
    if v is not None:
        extra["vector_change_magnitude"] = np.linalg.norm(v, axis=1)
    if all(k in extra for k in ("shear_x", "shear_y", "shear_z")):
        extra["shear_vector_change"] = np.linalg.norm(np.stack([extra["shear_" + k] for k in "xyz"]), axis=0)
    return replace(
        a,
        values=b.values - a.values,
        vectors=v,
        extras=extra,
        displacement=None,
        unit="pp" if a.unit == "%" else a.unit,
        weights=a.weights if b.weights is not None else None,
        note="B − A · scalar difference" + (" · arrows show vector change" if v is not None else ""),
    )


def stats(f: Field):
    q = f.values
    lo, hi = int(q.argmin()), int(q.argmax())
    d = dict(
        count=len(q),
        min=float(q[lo]),
        max=float(q[hi]),
        minId=int(f.ids[lo]),
        maxId=int(f.ids[hi]),
        minXYZ=f.xyz[lo].tolist(),
        maxXYZ=f.xyz[hi].tolist(),
        coverage=100.0,
        mean=None,
        p95=None,
        p99=None,
        positive=None,
        negative=None,
        zero=None,
        totalWeight=None,
        integral=None,
    )
    w = f.weights
    if w is not None:
        i = np.argsort(q)
        c = np.cumsum(w[i])
        total = float(c[-1])

        def quant(p):
            return float(q[i[np.searchsorted(c, p * total)]])

        d.update(
            totalWeight=total,
            mean=float(np.average(q, weights=w)),
            p95=quant(0.95),
            p99=quant(0.99),
            positive=float(w[q > 0].sum() / total * 100),
            negative=float(w[q < 0].sum() / total * 100),
            zero=float(w[q == 0].sum() / total * 100),
        )
        if f.unit in ("W/m²", "W/m2"):
            d.update(integral=float(w @ q * 1e-6), integralUnit="W")
        if "normal_force_N" in f.extras:
            d.update(
                normalForce_N=float(f.extras["normal_force_N"].sum()),
                shearForce_N=float(np.linalg.norm([w @ f.extras["shear_" + k] for k in "xyz"])),
            )
    if f.vectors is not None:
        d.update(maxVector=float(np.linalg.norm(f.vectors, axis=1).max()))
    elif "glyph_MPa" in f.extras:
        d.update(maxVector=float(f.extras["glyph_MPa"].max()))
    return d
