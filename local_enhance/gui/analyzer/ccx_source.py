"""Read the archived CalculiX analysis without starting a solver or a FEM replay."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from math import prod
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np

from optimizer.cad_mesh import CadMesh
from optimizer.cht.shared_mesh import require
from optimizer.mechanics import analyzer

# Shared CHT grids can exceed the separate STEP meshing budget. Keep archive reads bounded.
MAX_RESULT_ELEMENTS = 1_000_000


@dataclass
class Source:
    mesh: CadMesh
    volume: np.ndarray
    patches: list[analyzer.Patch]
    names: dict[int, str]
    fields: dict[str, np.ndarray]
    unavailable: np.ndarray
    warnings: list[str]
    settings: dict
    metrics: dict
    report: dict


def _read(root, name, expected=None, limit=16 << 20):
    path = root / name
    require(path.resolve() == path and path.is_file(), f"Missing or unsafe {name}.")
    require(path.stat().st_size <= limit, f"{name} exceeds the supported file size.")
    raw = path.read_bytes()
    if expected is not None:
        require(sha256(raw).hexdigest() == expected, f"Changed {name}. Reopen the original result.")
    return raw


def _arrays(raw):
    """Bound sizes before loading NPY members, including their declared array shape."""
    chosen = {"points", "cells", "entity", "S", "E", "T", "vd", "U", "fixed"}
    with ZipFile(BytesIO(raw)) as zipfile:
        names = zipfile.namelist()
        require(len(names) == len(set(names)) <= 64, "Duplicate or unexpected fields.npz members.")
        require(sum(info.file_size for info in zipfile.infolist()) <= 512 << 20, "Oversized fields.npz.")
        arrays = {}
        for key in sorted(chosen):
            if f"{key}.npy" not in names:
                continue
            info = zipfile.getinfo(f"{key}.npy")
            with zipfile.open(info) as f:
                version = np.lib.format.read_magic(f)
                require(version in ((1, 0), (2, 0)), f"Unsupported {key} NPY format.")
                read = (
                    np.lib.format.read_array_header_1_0
                    if version == (1, 0)
                    else np.lib.format.read_array_header_2_0
                )
                shape, _, dtype = read(f)
                require(
                    dtype.kind in ("iu" if key in ("cells", "entity") else "fiu")
                    and len(shape) in (1, 2)
                    and all(i >= 0 for i in shape)
                    and prod(shape) * dtype.itemsize == info.file_size - f.tell(),
                    f"Invalid {key} shape or dtype.",
                )
            a = np.load(BytesIO(zipfile.read(info)), allow_pickle=False)
            require(np.isfinite(a).all(), f"Non-finite {key} values in fields.npz.")
            arrays[key] = a.astype(np.int64 if key in ("cells", "entity") else np.float64, copy=False)
    return arrays


def _mesh(a):
    points, cells, tags = a["points"], a["cells"], a["entity"]
    require(
        points.ndim == 2 and points.shape[1] == 3 and 4 <= len(points) <= 4 * MAX_RESULT_ELEMENTS,
        "Invalid structural node coordinates.",
    )
    require(
        cells.ndim == 2
        and cells.shape[1] == 4
        and 1 <= len(cells) <= MAX_RESULT_ELEMENTS
        and cells.min() >= 0
        and cells.max() < len(points),
        "Invalid C3D4 connectivity.",
    )
    require(tags.shape == (len(cells),) and tags.min() > 0, "Invalid element regions.")
    for key, shape in {
        "S": (len(cells), 6),
        "E": (len(cells), 6),
        "T": (len(points),),
        "vd": (len(cells),),
        "U": points.shape,
    }.items():
        require(key not in a or a[key].shape == shape, f"Invalid {key} dimensions in fields.npz.")
    require("T" not in a or (a["T"] > 0).all(), "Invalid temperatures in K.")
    require("vd" not in a or ((a["vd"] >= 0) & (a["vd"] <= 1)).all(), "Invalid diamond fractions.")
    return CadMesh(points, cells, tags)


def _blocked(mesh, arrays, settings, root, report, prefix, warnings):
    blocked = np.zeros(len(mesh.points_mm), dtype=bool)
    if "fixed" not in arrays or "supports" not in settings:
        warnings.append("Incomplete restraint record. Bonded force recovery unavailable.")
        return ~blocked
    fixed = arrays["fixed"]
    if fixed.size:
        require(
            fixed.ndim == 2
            and fixed.shape[1] == 3
            and (fixed[:, 0] >= 0).all()
            and (fixed[:, 0] < len(blocked)).all()
            and (fixed[:, 0] == np.floor(fixed[:, 0])).all()
            and np.isin(fixed[:, 1], [1, 2, 3]).all(),
            "Invalid restraint nodes.",
        )
        blocked[fixed[:, 0].astype(int)] = True
    if any(s["type"] in ("pressure", "preload") for s in settings["supports"]):
        # Thego assembles pressure and preload as nodal forces in the deck.
        key = prefix + "solve.inp"
        if key not in report["files"] or not (root / key).is_file():
            warnings.append("Load locations unavailable. Bonded force recovery disabled.")
            return np.ones_like(blocked)
        deck = _read(root, key, report["files"][key], 256 << 20).decode()
        require("*CLOAD" in deck, "Missing applied load records in deck.")
        for block in deck.split("*CLOAD")[1:]:
            for line in block.split("*", 1)[0].strip().splitlines():
                node = int(line.split(",")[0]) - 1
                require(0 <= node < len(blocked), "Invalid CLOAD node.")
                blocked[node] = True
    return blocked


def _open(src):
    root, case = Path(src["folder"]), Path(src["case_dir"])
    report = json.loads(_read(root, "analysis.json"))
    require(report["case"] == src["case"] and report["id"] == root.name, "Wrong analysis identity.")
    require(src["stage"] in ("result", "prediction", "recheck"), "Unknown structural stage.")
    recheck = src["stage"] == "recheck"
    if recheck:
        require(report.get("verification"), "No independent structural recheck in this record.")
    prefix = "recheck/" if recheck else ""
    metrics = report["verification"]["metrics"] if recheck else report["prediction"]
    settings = report["request"]["settings"]
    warnings = []
    key = prefix + "fields.npz"
    expected = report["files"].get(key)
    require(isinstance(expected, str) and len(expected) == 64, f"Missing {key} checksum.")
    arrays = _arrays(_read(root, key, expected, 512 << 20))
    mesh = _mesh(arrays)
    materials = settings["materials"]
    tags = list(map(int, np.unique(mesh.entity)))
    require(set(map(int, materials)) == set(tags), "Structural entity list does not match material cards.")
    step_sha = report.get("inputs", {}).get("step.json")
    if (case / "step.json").is_file():
        records = json.loads(_read(case, "step.json", step_sha))["solids"]
        labels = {int(r["id"]): str(r["name"]).strip() for r in records}
        require(len(labels) == len(records) and set(tags) <= set(labels), "STEP solid identities differ.")
        if not step_sha:
            warnings.append("Legacy STEP metadata has no original checksum.")
    else:
        labels = {tag: f"Solid {tag}" for tag in tags}
        warnings.append("Missing STEP metadata. Showing original solid IDs.")
    names = {tag: labels[tag] or f"Solid {tag}" for tag in tags}
    duplicates = {name for name, n in Counter(names.values()).items() if n > 1}
    names = {tag: f"{name} [{tag}]" if name in duplicates else name for tag, name in names.items()}
    require(len(set(names.values())) == len(tags), "Ambiguous solid labels.")
    require(all(len(label) <= 1024 for label in names.values()), "Oversized solid label.")
    if settings.get("contact"):
        warnings.append("Split contact has no bonded traction. Separated sides are individual surfaces.")
    if settings.get("basis") != "engineering":
        warnings.append("Demonstration only. Illustrative materials or restraints.")
    if settings.get("reference_K") is not None:
        tref = float(settings["reference_K"])
        require(np.isfinite(tref) and tref > 0, "Invalid stress-free reference temperature.")
    for k in ("S", "E", "U", "vd", "T"):
        if k not in arrays:
            warnings.append(f"{key} lacks {k}. Dependent fields unavailable.")
    volume = analyzer.volumes(mesh)
    boundaries = list(analyzer.patches(mesh, names, volume))
    blocked = _blocked(mesh, arrays, settings, root, report, prefix, warnings)
    unavailable = analyzer.unavailable_nodes(mesh, boundaries, blocked)
    return Source(mesh, volume, boundaries, names, arrays, unavailable, warnings, settings, metrics, report)


def read(src):
    try:
        return _open(src)
    except (
        BadZipFile,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        EOFError,
    ) as exc:
        raise ValueError(f"CalculiX {src.get('stage', '')} · {exc}") from exc


def transfer_paths(src, report=None):
    """Only the frozen, hash-bound transfer used by this exact structural analysis."""
    if src["stage"] == "recheck":
        return []
    if report is None:
        if not (src["folder"] / "analysis.json").is_file():
            return []
        report = json.loads(_read(src["folder"], "analysis.json"))
    kind = report.get("request", {}).get("source")
    if kind not in ("baseline", "verification"):
        return []
    inputs = report.get("inputs", {})
    stage = "baseline" if kind == "baseline" else "verify-problem[12]"
    paths = [key for key in inputs if re.fullmatch(
        rf"cht-workflow/[0-9a-f]{{12}}/{stage}/transfer-v1/solid\.npz", key)]
    if len(paths) != 1:
        return []
    study = Path(paths[0]).parents[2]
    keys = [paths[0], str(study / "binding.json"), str(study / "baseline/input-snapshot.json")]
    if not all(isinstance(inputs.get(key), str) and len(inputs[key]) == 64 for key in keys):
        return []
    return [src["case_dir"] / key for key in keys]


@dataclass
class ThermalSource:
    ds: Source
    kappa: np.ndarray
    materials: dict

    @property
    def size(self):
        arrays = [self.kappa, self.ds.volume, self.ds.unavailable, *self.ds.fields.values()]
        for patch in self.ds.patches:
            arrays.extend([patch.faces, patch.owners, patch.neighbors, patch.area, patch.normal, patch.nodes])
        return sum(a.nbytes for a in arrays)


def thermal_source(src, ds=None):
    from optimizer.cht.binding import digest
    from .foam_source import npz

    ds = read(src) if ds is None else ds
    paths = transfer_paths(src, ds.report)
    require(paths and "T" in ds.fields and "vd" in ds.fields, "Missing linked thermal transfer.")
    solid, binding, snapshot = paths
    case = src["case_dir"]
    hashes = ds.report["inputs"]

    def metadata(path):
        key = str(path.relative_to(case))
        return json.loads(_read(case, key, hashes[key], 32 << 20))

    require(solid.resolve() == solid and solid.is_file() and solid.stat().st_size <= 2 << 30
            and digest(solid) == hashes[str(solid.relative_to(case))], "Changed thermal transfer archive.")
    data = npz(solid, ["points_mm", "tetrahedra", "entity", "nodes_K", "fraction", "kappa"])
    require(all(np.array_equal(data[k], getattr(ds.mesh, k)) for k in ("points_mm", "tetrahedra", "entity"))
            and np.array_equal(data["nodes_K"], ds.fields["T"])
            and np.array_equal(data["fraction"], ds.fields.get("vd"))
            and data["kappa"].shape == ds.mesh.entity.shape, "Structural input differs from thermal transfer.")
    tags = metadata(binding)["tags"]
    materials = metadata(snapshot)["materials"]
    require(len(set(tags.values())) == len(tags), "Ambiguous thermal region.")
    by_tag = {tag: materials[name] for name, tag in tags.items() if tag in ds.names}
    require(by_tag.keys() == ds.names.keys(), "Incomplete thermal region assignments.")
    return ThermalSource(ds, data["kappa"], by_tag)
