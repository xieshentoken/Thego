"""Lossless checkpoint projection, independent of OpenFOAM time and processor trees."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
import tempfile
from zipfile import ZipFile

import numpy as np

from optimizer.cht.binding import digest
from optimizer.cht.shared_mesh import require
from optimizer.cht.temperature_transfer import project
from optimizer.engineering_ccx import structural_snapshot
from .projects import _write

PACKAGE = "transfer-v1"


def relocated_summary(files, path, expected, current):
    """Accept only byte-reversible output path relocation. Never open the old paths."""
    if path != getattr(files, "summary_path", None) or not re.fullmatch("[a-f0-9]{64}", expected):
        return False
    root = next((p for p in files.case.parents if (p / ".thego-data.json").is_file()), None)
    if root is None:
        return False
    proof = root / "plugin/data/thermal_relocations" / (expected + ".json")
    if not proof.is_file() or proof.resolve() != proof:
        return False
    record = json.loads(proof.read_bytes())
    prefix = record["original_prefix"]
    if record["sha256"] != current or not prefix.endswith("/cases/" + files.case.name + "/"):
        return False
    doc = json.loads(path.read_bytes())
    if not doc.get("files") or any(not isinstance(v, str) or Path(v).is_absolute()
                                   or ".." in Path(v).parts for v in doc["files"].values()):
        return False
    doc["files"] = {k: prefix + v for k, v in doc["files"].items()}
    return hashlib.sha256(json.dumps(doc, indent=2).encode()).hexdigest() == expected


def load(files, work, binding, backend, fields, source, audit):
    directory = work / PACKAGE
    record = files.read(directory / "manifest.json")
    require(record["schema"] == 1 and record["study"] == files.study.name
            and record["stage"] == work.name and record["iteration"] == audit["iteration"]
            and record["source"] == source and record["regions"] == binding["solids"],
            "Mismatched archived thermal source.")
    if source == "verification":
        require(record["recipe"] == files.summary_path.relative_to(files.case).as_posix(),
                "The thermal package belongs to a different design.")
    for key, expected in record["inputs"].items():
        p = files.case / key
        require(p.is_relative_to(files.case) and ".." not in p.parts, "Unsafe thermal reference.")
        # A future completed stage may extend stages.json. Inputs.checkpoint verifies the live entries.
        if p == files.study / "stages.json":
            continue
        if not p.exists() and not p.is_symlink() and key in record["workspace"] and (directory / "compact.json").is_file():
            continue
        files.track(p)
        current = files.hashes[key]
        require(current == expected or relocated_summary(files, p, expected, current),
                f"Archived thermal dependency changed: {p.name}")
    path = files.track(directory / "solid.npz")
    require(digest(path) == record["sha256"], "Damaged thermal transfer data.")
    with ZipFile(path) as z:
        require(sum(x.file_size for x in z.infolist()) <= 4 * 1024**3, "Thermal package is too large.")
    with np.load(path, allow_pickle=False) as z:
        grid = backend.mesh
        for key in ("points_mm", "tetrahedra", "entity"):
            require(np.array_equal(z[key], getattr(grid, key)), "Different structural mesh.")
        require(np.allclose(z["fraction"], fields["vd_phys"], rtol=0, atol=1e-10)
                and np.allclose(z["kappa"], fields["kappa"], rtol=1e-8, atol=1e-7),
                "Different material distribution.")
        chunks = []
        for i, name in enumerate(binding["solids"]):
            parent, shape, volume, temp = [z[f"r{i}_{k}"] for k in ("parent", "shape", "volume", "T_K")]
            require(np.all(volume > 0) and np.allclose(shape.sum(axis=1), 1), "Invalid projection weights.")
            if f"r{i}_writeback" in z:
                require(np.allclose(z[f"r{i}_writeback"], fields["kappa"][parent], rtol=1e-8, atol=1e-9),
                        "Incorrect archived conductivity writeback.")
            chunks.append((name, binding["tags"][name], parent, shape, volume, temp))
        nodes, projection = project(grid, chunks)
        require(np.allclose(nodes, z["nodes_K"], rtol=0, atol=1e-8), "Thermal projection changed.")
        for name, peak in (audit.get("chip_peaks_K") or {audit["region"]: audit["peak_K"]}).items():
            require(np.isclose(projection["regions"][name]["max_K"], peak, rtol=0, atol=1e-5),
                    "Thermal archive disagrees with audited temperatures.")
        report = record["report"].copy()
        report.update(projection)
        return z["nodes_K"], report


def prepare(root, item):
    from .thermal_sources import Inputs, resolve
    stage = item["stage"]
    source = "baseline" if stage == "baseline" else "verification"
    files = Inputs.for_checkpoint(root, item["path"], item["iteration"], source)
    work = files.study / stage
    folder = work / PACKAGE
    if folder.is_symlink():
        raise ValueError("Unsafe transfer folder.")
    files.capture = {}
    design = resolve(files, source)
    backend = design.backend
    structural_snapshot(backend, design)
    files.verify()
    if folder.is_dir():
        return folder
    grid = backend.mesh
    data = dict(points_mm=grid.points_mm, tetrahedra=grid.tetrahedra, entity=grid.entity,
                nodes_K=backend.temperature, fraction=design.cell_v, kappa=design.fields["kappa"],
                **files.capture)
    prefix = work.relative_to(files.case)
    removable = [k for k in files.hashes if Path(k).is_relative_to(prefix / str(item["iteration"]))
                 or Path(k).is_relative_to(prefix / "constant")]
    with tempfile.TemporaryDirectory(dir=work, prefix=".transfer-") as tmp:
        staging = Path(tmp) / PACKAGE
        staging.mkdir()
        path = staging / "solid.npz"
        np.savez_compressed(path, **data)
        with np.load(path, allow_pickle=False) as z:
            require(all(np.array_equal(v, z[k]) for k, v in data.items()), "Lossless transfer failed.")
        _write(staging / "manifest.json", dict(
            schema=1, source=source, study=files.study.name, stage=stage, iteration=item["iteration"],
            recipe=files.summary_path.relative_to(files.case).as_posix() if source == "verification" else None,
            regions=files.read(files.study / "binding.json")["solids"], inputs=files.hashes,
            workspace=removable, report=design.report, sha256=digest(path),
            units={"points": "mm", "volume": "m3", "temperature": "K", "fraction": "1"}))
        files.verify()
        staging.rename(folder)
    return folder
