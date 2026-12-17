"""Optional, bounded visual preview. Never creates a Field or touches probe data."""

import gzip
import json
import re
import zlib

import numpy as np

from . import catalog


def load(src, region, field):
    try:
        return _surface(src, region, field)
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OSError,
        EOFError,
        OverflowError,
        zlib.error,
        RecursionError,
        StopIteration,
    ):
        # An incomplete historical preview must not block the authoritative reader.
        return None


def _surface(src, region, field):
    if field not in ("T", "speed", "p"):
        return None
    if src["solver"] != catalog.CFD or src["stage"] not in (
        "baseline",
        "verify-problem1",
        "verify-problem2",
    ):
        return None
    work, case = src["folder"], src["case_dir"]
    if (
        not re.fullmatch("[a-f0-9]{12}", src["study"])
        or work != case / "cht-workflow" / src["study"] / src["stage"]
    ):
        return None
    binding = catalog.read(work.parent / "binding.json")
    kind, name = region.split(":") if region else ("solid", min(binding["solids"]))
    if not (
        kind == "solid"
        and name in binding["solids"]
        or kind == "fluid"
        and name == binding["air"]
    ):
        return None
    if kind == "solid" and field != "T":
        return None
    count = (binding.get("hex_counts") or binding["cell_counts"])[name]
    entity = binding["tags"][name]
    if count < 200000 or type(entity) is not int or entity < 1:
        return None
    folder = work / "visualization-v1"
    manifest = folder / "manifest.json"
    path = folder / f"{entity}.surface.json.gz"
    book = src.get("_book")
    if book:
        book.fetch(
            [
                p.relative_to(book.root).as_posix()
                for p in (manifest, path, work / "input-snapshot.json")
            ]
        )
    audit = catalog.read(work / "audit.json")
    if (
        audit["iteration"] != src["step"]
        or audit.get("mesh_sha256", binding["mesh_sha256"]) != binding["mesh_sha256"]
    ):
        return None
    snapshot = work / "input-snapshot.json"
    if (
        snapshot.exists()
        and catalog.read(snapshot).get("mesh_sha256", binding["mesh_sha256"])
        != binding["mesh_sha256"]
    ):
        return None
    meta = catalog.read(manifest)
    item = next(r for r in meta["regions"] if r["entity"] == entity)
    unit = {"T": "K", "speed": "m/s", "p": "Pa"}[field]
    checkpoint = meta["checkpoint"]
    if not (
        meta["schema"] == 1
        and meta["step"] == checkpoint["iteration"] == src["step"]
        and checkpoint["study"] == src["study"]
        and checkpoint["stage"] == src["stage"]
        and meta["cadSha256"]
        == binding["source_sha256"]
        == catalog.read(case / "step.json")["sha256"]
        and meta["units"][field] == unit
        and meta["units"]["geometry"] == "mm"
        and item["region"] == name
        and item["kind"] == kind
        and field in item["fields"]
        and item["cells"] == count
        and path.resolve() == path
        and path.stat().st_size <= 8 << 20
    ):
        return None
    with gzip.open(path) as stream:
        payload = stream.read((16 << 20) + 1)
    if len(payload) > 16 << 20:
        return None
    surface = json.loads(payload)
    points, triangles, values = (
        np.asarray(v)
        for v in (surface["points"], surface["triangles"], surface["fields"][field])
    )
    if not (
        0 < len(points) <= 180000
        and 0 < len(triangles) <= 300000
        and points.shape == (len(points), 3)
        and triangles.shape == (len(triangles), 3)
        and values.shape == (len(points),)
        and points.dtype.kind in "fiu"
        and values.dtype.kind in "fiu"
        and np.isfinite(points).all()
        and np.isfinite(values).all()
        and triangles.dtype.kind in "iu"
        and triangles.min() >= 0
        and triangles.max() < len(points)
    ):
        return None
    return {
        "field": field,
        "unit": unit,
        "region": f"{kind}:{name}",
        "points": surface["points"],
        "triangles": surface["triangles"],
        "values": surface["fields"][field],
        "stats": {"min": float(values.min()), "max": float(values.max())},
    }
