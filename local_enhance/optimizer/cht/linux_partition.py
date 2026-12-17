"""Repartition only the disposable Linux verification case, never its bound baseline."""

import os
import re
from time import monotonic

import numpy as np
from scipy.spatial import cKDTree

from ..linux_runtime import capacity
from .foam_data import mesh_list, patches
from .shared_mesh import labels, require, triangle_faces
from .shared_setup import decompose
from .setup import store


# The full-size validation case at both 230 and 240 must pass before a new split can be enabled.
# 6 and 8 ranks exceeded the 0.01 K per-source limit at 230.
QUALIFIED_RANKS = (4,)


def choose_ranks(state, host, selection, *, qualified=QUALIFIED_RANKS):
    current = state["ranks"]
    if current != 4 or state.get("mesh_kind") != "shared-tet" or state.get("cooling_mode") != "liquid":
        return current
    if selection == "original":
        return current
    if selection not in {"auto", "4", "6", "8"}:
        raise ValueError("THEGO_VERIFY_RANKS must be auto, original, 4, 6 or 8.")
    if selection != "auto":
        require(int(selection) in qualified, "Requested MPI partition has not passed verification.")
    total = sum(state["cell_counts"].values())
    if host["available_bytes"] < max(8 * 1024**3, total * 2800):
        return current
    if selection != "auto":
        ranks = int(selection)
        require(ranks <= host["cpus"], "Insufficient CPU quota for requested MPI ranks.")
        return ranks
    if 8 in qualified and total >= 1_000_000 and host["cpus"] >= 8:
        return 8
    return current


def split_centres(xyz, count):
    """Recursive coordinate bisection with a common cut through all solid/fluid regions."""
    ids = np.empty(len(xyz), dtype=np.int32)

    def bisect(index, base, n):
        if n == 1:
            ids[index] = base
            return
        subset = xyz[index]
        axis = int(np.argmax(np.ptp(subset, axis=0)))
        left = n // 2
        stop = len(index) * left // n
        order = np.argpartition(subset[:, axis], stop)
        del subset
        bisect(index[order[:stop]], base, left)
        bisect(index[order[stop:]], base + left, n - left)

    require(len(xyz) >= count and np.isfinite(xyz).all(), "Invalid cell centres.")
    bisect(np.arange(len(xyz)), 0, count)
    return ids


def match_faces(a, b):
    require(len(a) == len(b) > 0, "Unequal coupled face counts.")
    if np.array_equal(a, b):
        return np.arange(len(a))
    distances, ids = cKDTree(b).query(a)
    require(distances.max() <= 1e-10 and np.unique(ids).size == len(ids), "Unmatched coupled face.")
    return ids


def geometry(target, counts, cancel):
    centres, pending, pairs = [], {}, []
    offset = 0
    for name, n in counts.items():
        if cancel.is_set():
            from .solver import Cancelled

            raise Cancelled("Cancelled before repartitioning")
        require(
            re.fullmatch(r"body[0-9]+|coolant", name) and type(n) is int and n > 0,
            "Unexpected liquid mesh region.",
        )
        poly = target / "constant" / name / "polyMesh"
        owner, neighbour = labels(poly, "owner"), labels(poly, "neighbour")
        points, faces = mesh_list(poly / "points"), triangle_faces(poly)
        require(
            len(faces) == len(owner)
            and faces.min() >= 0
            and faces.max() < len(points)
            and owner.min() >= 0
            and neighbour.min(initial=0) >= 0,
            "Invalid mesh vertices or cells.",
        )
        # A tetrahedron's centroid is the average of its four triangular face centres.
        require(
            np.all(np.bincount(np.concatenate((owner, neighbour)), minlength=n) == 4)
            and owner.max() < n
            and neighbour.max(initial=0) < n,
            "Unexpected tetrahedral addressing.",
        )
        fc = points[faces].mean(axis=1)
        xyz = (
            np.column_stack(
                [
                    np.bincount(owner, w, minlength=n) + np.bincount(neighbour, w[: len(neighbour)], minlength=n)
                    for w in fc.T
                ]
            )
            / 4
        )
        centres.append(xyz)
        for key, patch in patches(poly / "boundary").items():
            if "sampleRegion" not in patch:
                require(patch["type"] != "mappedWall", "Missing coupled region.")
                continue
            start, size = int(patch["startFace"]), int(patch["nFaces"])
            region = slice(start, start + size)
            here, other = (name, key), (patch["sampleRegion"], patch["samplePatch"])
            require(size > 0 and start >= len(neighbour) and start + size <= len(fc), "Invalid patch size.")
            if other not in pending:
                pending[here] = other, fc[region].copy(), owner[region] + offset
            else:
                back, faces2, cells = pending.pop(other)
                require(back == here, "Asymmetric patch names.")
                pairs.append((owner[region] + offset, cells[match_faces(fc[region], faces2)]))
        offset += n
    require(not pending and pairs, "Incomplete coupled patches.")
    return np.vstack(centres), np.concatenate([p[0] for p in pairs]), np.concatenate([p[1] for p in pairs])


def balanced_ids(xyz, left, right, count):
    ids = split_centres(xyz, count)
    for _ in range(128):
        mismatch = ids[left] != ids[right]
        if not mismatch.any():
            break
        a, b = left[mismatch], right[mismatch]
        np.minimum.at(ids, a, ids[b])
        np.minimum.at(ids, b, ids[a])
    require(np.array_equal(ids[left], ids[right]), "Inconsistent MPI interface.")
    loads = np.bincount(ids, minlength=count)
    require(loads.min() > 0 and loads.max() < 1.25 * loads.mean(), "Unbalanced MPI partition.")
    return ids, loads.tolist()


def prepare(target, state, cancel, progress):
    start = monotonic()
    current = state["ranks"]
    choice = os.getenv("THEGO_VERIFY_RANKS", "auto")
    ranks = choose_ranks(state, capacity(), choice)
    if ranks == current:
        return dict(ranks=current, method="original")
    progress(f"Balancing {ranks} MPI regions and matching coupled faces")
    counts = state["cell_counts"]
    try:
        require(set(counts) == set(state["tags"]), "Mismatched region names.")
        xyz, left, right = geometry(target, counts, cancel)
        ids, loads = balanced_ids(xyz, left, right, ranks)
    except (ValueError, KeyError, IndexError, MemoryError) as error:
        if choice != "auto":
            raise
        progress(f"Keeping original MPI partition: {error}")
        return dict(ranks=current, method="original", reason=str(error))
    # All checks precede the first write. I/O errors abort this disposable job.
    offset = 0
    for name, n in counts.items():
        data = "\n".join(map(str, ids[offset : offset + n]))
        store(target, f"constant/{name}/polyMesh/cellDecomposition", f"{n}\n(\n{data}\n)", "labelList")
        decompose(target, name, ranks=ranks)
        offset += n
    decompose(target, ranks=ranks)
    return dict(
        ranks=ranks,
        method="coordinate-bisection",
        cells=loads,
        coupled_faces=len(left),
        partition_s=round(monotonic() - start, 3),
    )
