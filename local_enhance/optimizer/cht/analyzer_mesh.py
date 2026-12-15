"""Geometry for read-only OpenFOAM analysis, independent of rendered surfaces."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .foam_data import field_values, mesh_list, patch_values
from .shared_mesh import require, tetrahedra

DIMENSIONS = {
    "betavSolid": (0, 0, 0, 0, 0, 0, 0),
    "T": (0, 0, 0, 1, 0, 0, 0),
    "U": (0, 1, -1, 0, 0, 0, 0),
    "p": (1, -1, -2, 0, 0, 0, 0),
    "p_rgh": (1, -1, -2, 0, 0, 0, 0),
    "wallHeatFlux": (1, 0, -3, 0, 0, 0, 0),
    "qr": (1, 0, -3, 0, 0, 0, 0),
}
MESH_FILES = ("points", "faces", "owner", "neighbour")


def header(text, field, location):
    """Only accept the field, unit and location whose semantics were advertised."""
    cls = "volVectorField" if field == "U" else "volScalarField"
    dims = re.search(r"\bdimensions\s*\[([^\]]+)\]\s*;", text)
    loc = re.search(r'\blocation\s+"([^"]+)"\s*;', text)
    require(
        re.search(r"\bobject\s+" + re.escape(field) + r"\s*;", text)
        and re.search(r"\bclass\s+" + cls + r"\s*;", text)
        and re.search(r"\bformat\s+ascii\s*;", text)
        and (not loc or loc[1] == location),
        f"{location}/{field}: wrong field, region, step or encoding.",
    )
    require(
        dims and tuple(int(d) for d in dims[1].split()) == DIMENSIONS[field],
        f"{location}/{field}: unexpected dimensions, cannot infer units.",
    )


def read_field(path: Path, count: int, patch: str | None = None):
    """Keep native double precision. Parse explicit patch values separately."""
    text = path.read_text()
    header(text, path.name, path.parent.parent.name + "/" + path.parent.name)
    width = 3 if path.name == "U" else 1
    if patch is not None:
        return patch_values(text, patch, count, width)
    return field_values(text, "internalField", count, width)


def area_average(pressure, area):
    p, a = np.asarray(pressure), np.asarray(area)
    require(
        len(p)
        and p.ndim == 1
        and p.shape == a.shape
        and np.isfinite(p).all()
        and np.isfinite(a).all()
        and (a > 0).all(),
        "Invalid pressure samples or port area.",
    )
    return float(np.average(p, weights=a))


def split_faces(points, faces):
    """Split quads on a geometric diagonal that survives vertex renumbering."""
    if faces.shape[1] == 3:
        return faces, np.arange(len(faces))
    require(faces.shape[1] == 4, "Expected triangular or quadrilateral faces.")
    v = points[faces]
    pivot = np.lexsort(v.transpose(2, 0, 1)[::-1])[:, 0]
    rotated = np.take_along_axis(faces, (pivot[:, None] + np.arange(4)) % 4, axis=1)
    return rotated[:, [0, 1, 2, 0, 2, 3]].reshape(-1, 3), np.repeat(np.arange(len(faces)), 2)


def face_geometry(points, faces):
    """Area and outward area vector of each oriented patch face (mm²)."""
    q = points[faces]
    vector = np.cross(q[:, 1] - q[:, 0], q[:, -1] - q[:, 0])
    if faces.shape[1] == 4:
        vector += np.cross(q[:, 2] - q[:, 1], q[:, 3] - q[:, 1])
    weight = np.linalg.norm(vector, axis=1)
    require((weight > 0).all() and np.isfinite(weight).all(), "Degenerate face.")
    return q.mean(axis=1), weight / 2, vector / weight[:, None]


def _hexes(faces, owner, neighbour, count):
    """Recover VTK hexahedron order from the oriented boundary of every cell."""
    ids = np.concatenate((owner, neighbour))
    adjacent = np.concatenate((np.arange(len(owner)), np.arange(len(neighbour))))
    require((np.bincount(ids, minlength=count) == 6).all(), "Invalid number of hex faces.")
    order = np.argsort(ids, kind="stable").reshape(-1, 6)
    result = np.empty((count, 8), dtype=np.int32)
    for start in range(0, count, 32768):
        sl = slice(start, start + 32768)
        idx = order[sl]
        shell = faces[adjacent[idx]]
        # OpenFOAM first face is outward for an owner and inward for a neighbour.
        # Follow an inward winding around its perimeter, then the four crossing edges.
        base = shell[:, 0].copy()
        flip = idx[:, 0] < len(owner)
        base[flip] = base[flip, ::-1]
        laterals = shell[:, 1:]
        bottom = (laterals[..., None] == base[:, None, None, :]).any(axis=-1)
        require(
            (np.sort(bottom.sum(axis=2), axis=1) == [0, 2, 2, 2, 2]).all(),
            "Non-hexahedral cell in OpenFOAM grid.",
        )
        top = np.roll(laterals, -1, axis=2)
        edge = bottom & ~np.roll(bottom, -1, axis=2)
        for k in range(4):
            here = laterals == base[:, k, None, None]
            next_to = here & edge
            prev_to = here & ~np.roll(bottom, 1, axis=2)
            targets = np.where(next_to, top, np.where(prev_to, np.roll(laterals, 1, axis=2), -1))
            other = targets.max(axis=(1, 2))
            require(
                ((targets >= 0).sum(axis=(1, 2)) == 2).all()
                and np.all((targets == -1) | (targets == other[:, None, None])),
                "Inconsistent transverse hex edges.",
            )
            result[sl, k + 4] = other
        result[sl, :4] = base
    require((np.diff(np.sort(result, axis=1)) > 0).all(), "Repeated cell vertex.")
    return result


def _integrate(points, faces, owner, neighbour, cells):
    """Integrate face pyramids around the cell interior in mm and mm³."""
    origin = points[cells].mean(axis=1)
    volume = np.zeros(len(cells))
    moment = np.zeros_like(origin)
    for addresses in (owner, neighbour):
        for start in range(0, len(addresses), 32768):
            idx = slice(start, min(start + 32768, len(addresses)))
            tags = addresses[idx]
            corners = points[faces[idx]] - origin[tags, None]
            center = corners.mean(axis=1)
            following = np.roll(corners, -1, axis=1)
            weights = np.einsum("ijk,ik->ij", np.cross(corners, following), center) / 6
            if addresses is neighbour:
                weights *= -1
            require((weights.sum(axis=1) > 0).all(), "Incorrect OpenFOAM face winding.")
            offset = np.einsum("ij,ijk->ik", weights, corners + following + center[:, None]) / 4
            np.add.at(volume, tags, weights.sum(axis=1))
            np.add.at(moment, tags, offset)
    require((volume > 0).all(), "Invalid OpenFOAM cell volume.")
    return origin + moment / volume[:, None], volume


@dataclass
class Volume:
    points: np.ndarray
    cells: np.ndarray
    xyz: np.ndarray
    weights: np.ndarray
    surface: np.ndarray
    samples: np.ndarray
    topology: str = ""
    addressing: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None


def _canonical(points, faces, owner, neighbour, xyz, groups):
    """Hash location, winding and adjacency, independent of local cell and vertex IDs."""

    def ranks(coords):
        key = np.lexsort(np.round(coords, 9).T[::-1])
        return np.argsort(key).astype(np.int32)

    vertex, cell = ranks(points), ranks(xyz)
    index = vertex[faces]
    ids = np.arange(index.shape[1])
    # Reverse the face winding when the lexicographically later cell is the owner.
    n = len(neighbour)
    left, right = cell[owner], cell[neighbour]
    flip = left[:n] > right
    index[:n][flip] = index[:n][flip, ::-1]
    ordered = np.take_along_axis(index, (index.argmin(axis=1)[:, None] + ids) % len(ids), axis=1)
    h = hashlib.sha256()
    h.update(np.ascontiguousarray(points[np.argsort(vertex)], dtype="<f8"))

    def add(arr):
        h.update(np.ascontiguousarray(arr[np.lexsort(arr.T[::-1])], dtype="<i4"))

    add(np.column_stack((np.minimum(left[:n], right), np.maximum(left[:n], right), ordered[:n])))
    for name, meta in sorted(groups.items()):
        sl = slice(int(meta["startFace"]), int(meta["startFace"]) + int(meta["nFaces"]))
        label = (name, meta["type"], meta.get("sampleRegion"), meta.get("samplePatch"))
        h.update(repr(label).encode())
        add(np.column_stack((left[sl], ordered[sl])))
    return h.hexdigest()


def native_mesh(files, groups, count):
    points = mesh_list(files["points"]) * 1000
    ff = mesh_list(files["faces"], np.int64)
    owner = mesh_list(files["owner"], np.int64).ravel()
    if files["neighbour"].stat().st_size <= 4096 and re.search(
        rb"(?m)^\s*0\s*\(\s*\)", files["neighbour"].read_bytes()
    ):
        neighbour = np.empty(0, dtype=np.int64)
    else:
        neighbour = mesh_list(files["neighbour"], np.int64).ravel()
    require(points.shape[1] == 3 and np.isfinite(points).all(), "Invalid OpenFOAM vertex coordinates.")
    require(
        len(ff) == len(owner)
        and len(neighbour) <= len(owner)
        and ff.shape[1] in (4, 5)
        and (ff[:, 0] == ff.shape[1] - 1).all(),
        "Unsupported OpenFOAM face topology.",
    )
    faces = ff[:, 1:].astype(np.int32)
    require(
        (ff[:, 1:] >= 0).all()
        and (ff[:, 1:] < len(points)).all()
        and (np.diff(np.sort(faces, axis=1)) > 0).all(),
        "Invalid face vertices.",
    )
    require(
        all(((arr >= 0) & (arr < count)).all() for arr in (owner, neighbour)),
        "Incorrect OpenFOAM region cell IDs.",
    )
    end = len(neighbour)
    for meta in sorted(groups.values(), key=lambda d: int(d["startFace"])):
        require(int(meta["startFace"]) == end and int(meta["nFaces"]) >= 0, "Invalid boundary face ranges.")
        end += int(meta["nFaces"])
    require(end == len(owner), "Incomplete OpenFOAM boundary definitions.")
    cells = (
        tetrahedra(faces, owner, neighbour) if faces.shape[1] == 3 else _hexes(faces, owner, neighbour, count)
    )
    require(len(cells) == count, "Wrong region cell count.")
    xyz, weights = _integrate(points, faces, owner, neighbour, cells)
    topology = _canonical(points, faces, owner, neighbour, xyz, groups)
    surface, local = split_faces(points, faces[len(neighbour) :])
    return Volume(points, cells, xyz, weights, surface, owner[len(neighbour) + local], topology,
                  (faces, owner, neighbour))
