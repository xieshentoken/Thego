"""Small display-only STEP surfaces, resolved from saved results, never from client paths."""
from __future__ import annotations

import re
import struct
from io import BytesIO
from zipfile import ZipFile

import numpy as np

from optimizer.cad_mesh import METADATA, SURFACE
from .catalog import LEGACY, public, read

MAX_BYTES = 16 << 20
MAX_POINTS = 180_000
MAX_FACES = 300_000


def geometry_key(row):
    """Only advertise geometry if the study (or legacy manifest) binds this STEP."""
    case = row.get("case_dir")
    if row.get("imported") or not case:
        return None
    study = row.get("study")
    try:
        if isinstance(study, str) and re.fullmatch("[0-9a-f]{12}", study):
            digest = read(case / "cht-workflow" / study / "binding.json").get("source_sha256")
        elif row.get("stage") == "legacy":
            digest = read(case / LEGACY).get("cadSha256")
        else:
            return None
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return None
        if read(case / METADATA).get("sha256") != digest:
            return None
        surface = case / SURFACE
        if surface.resolve() == surface and surface.is_file() and surface.stat().st_size <= MAX_BYTES:
            return digest
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def listing(rows):
    keys = {}
    for row in rows:
        item = public(row)
        identity = row.get("case_dir"), str(row.get("study")), row.get("stage") == "legacy"
        if identity not in keys:
            keys[identity] = geometry_key(row)
        item["preview"] = keys[identity]
        yield item


def surface_bytes(row, key):
    if not key or geometry_key(row) != key:
        raise ValueError("No matching STEP surface for this result.")
    path = row["case_dir"] / SURFACE
    with ZipFile(path) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_BYTES:
            raise ValueError("STEP surface exceeds the preview limit.")
        # A bounded in-memory file prevents oversized array headers allocating large buffers.
        points, faces = (np.load(BytesIO(archive.read(k + ".npy")), allow_pickle=False)
                         for k in ("points", "faces"))
    if not (points.ndim == faces.ndim == 2 and points.shape[1] == faces.shape[1] == 3
            and 0 < len(points) <= MAX_POINTS and 0 < len(faces) <= MAX_FACES
            and points.dtype.kind in "fiu" and faces.dtype.kind in "iu"
            and faces.min() >= 0 and faces.max() < len(points) and np.isfinite(points).all()):
        raise ValueError("Invalid STEP display mesh.")
    # Center before reducing precision for parts far from the STEP origin.
    points = points.astype(np.float64)
    lo, hi = points.min(axis=0), points.max(axis=0)
    span = (hi - lo).max()
    if not np.isfinite(span) or span <= 0:
        raise ValueError("Invalid STEP bounds.")
    xyz = ((points - lo) / span - (hi - lo) / span * .5).astype("<f4")
    return struct.pack("<II", len(points), len(faces)) + xyz.tobytes() + faces.astype("<u4").tobytes()
