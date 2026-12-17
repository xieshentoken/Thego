"""Read native Thego result ZIPs and publish a validated case copy."""
from __future__ import annotations

import hashlib
import json
import shutil
import stat
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Callable
from zipfile import BadZipFile, ZipFile, ZipInfo

from fastapi import HTTPException, UploadFile

from optimizer.cad_mesh import METADATA, RUN_MESH, SOURCE, SURFACE, surface_payload
from optimizer.colab_packet import file_hash

from .cases import atomic_json
from .projects import ProjectStore
from .run_history import ARTIFACTS, MODES, NAMES, SUMMARIES, has_manufacturing_csv
from .uniform_history import SIDECAR, sidecar_comparison, validate_comparison

MIB = 1024 * 1024
MAX_UPLOAD = 256 * MIB
MAX_EXPANDED = 768 * MIB


class ResultArchive:
    def __init__(self, zipfile: ZipFile):
        self.zipfile = zipfile
        self.files: dict[PurePosixPath, ZipInfo] = {}
        self.extracted_bytes = 0
        entries = zipfile.infolist()
        if len(entries) > 20000:
            raise HTTPException(413, "The archive contains too many entries.")
        for entry in entries:
            name = entry.filename
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise HTTPException(422, "The archive contains an unsafe file path or symbolic link.")
            if entry.is_dir() or path.parts[:1] == ("__MACOSX",) or path.name.startswith("._"):
                continue
            if path in self.files:
                raise HTTPException(422, "The archive contains duplicate file paths.")
            self.files[path] = entry

    def json(self, path: PurePosixPath) -> dict:
        entry = self.files[path]
        if entry.file_size > 16 * MIB:
            raise HTTPException(413, "A result JSON file exceeds 16 MiB.")
        value = json.loads(self.zipfile.read(entry))
        if not isinstance(value, dict):
            raise ValueError(f"{path.name} must be a JSON object")
        return value

    def copy(self, path: PurePosixPath, target: Path) -> None:
        if path not in self.files:
            raise HTTPException(422, f"The archive is missing {path.name}.")
        entry = self.files[path]
        self.extracted_bytes += entry.file_size
        if self.extracted_bytes > MAX_EXPANDED:
            raise HTTPException(413, "The unpacked result files exceed 768 MiB.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.zipfile.open(entry) as source, target.open("xb") as output:
            shutil.copyfileobj(source, output, length=MIB)
        if target.suffix == ".npz":
            with ZipFile(target) as arrays:
                if sum(info.file_size for info in arrays.infolist()) > MAX_UPLOAD:
                    raise HTTPException(413, f"The arrays in {path.name} exceed 256 MiB.")


def archive_case(archive: ResultArchive) -> tuple[PurePosixPath, list[PurePosixPath], bool]:
    runs = sorted(path for path in archive.files if path.name in SUMMARIES)
    if not runs:
        raise HTTPException(422, "The ZIP must contain a Thego summary_problem1.json or summary_problem2.json.")
    roots = {results.parent for run in runs for results in run.parents
             if results.name == "results" and results.parent / "config.json" in archive.files}
    if len(roots) == 1:
        root = roots.pop()
        if all(run.is_relative_to(root / "results") for run in runs):
            return root, runs, True
    if not roots and len({run.parent for run in runs}) == 1:
        return runs[0].parent, runs, False
    raise HTTPException(422, "Put the results for one Thego case in each ZIP.")


def portable_config(archive: ResultArchive, source: PurePosixPath, root: PurePosixPath, dest: Path) -> dict:
    if source not in archive.files:
        raise HTTPException(422, "Include config.json with the saved results.")
    config = archive.json(source)
    config.pop("project_id", None)
    config.pop("openfoam", None)  # executable paths belong to this installation
    config.setdefault("output", {})["dir"] = "results"
    exterior = config.get("exterior", {})
    if not isinstance(exterior, dict):
        raise ValueError("exterior must be an object")
    if exterior.get("model") == "csv":
        entered = PurePosixPath(str(exterior.get("csv", "")).replace("\\", "/"))
        if (entered.suffix.lower() == ".csv" and not entered.is_absolute()
                and ".." not in entered.parts and root / entered in archive.files):
            target = dest / "imported-boundary" / entered
            if not target.exists():
                archive.copy(root / entered, target)
            exterior["csv"] = str(target.relative_to(dest))
        else:
            exterior["csv"] = "imported-boundary/missing-wall-data.csv"
    return config


def stage_case(archive: ResultArchive, dest: Path, fallback_name: str) -> tuple[str, list[Path]]:
    root, runs, nested = archive_case(archive)
    config = portable_config(archive, root / "config.json", root, dest)
    is_step = config.get("cad") is not None
    if is_step:
        if any(root / name not in archive.files for name in (SOURCE, METADATA, SURFACE)):
            raise HTTPException(422, "For STEP results, include the case's source.step, step.json and step_surface.npz.")
        for name in (SOURCE, METADATA, SURFACE):
            archive.copy(root / name, dest / name)
        geometry = archive.json(root / METADATA)
        with (dest / SOURCE).open("rb") as source:
            if not source.read(1024).lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"ISO-10303-21;"):
                raise ValueError("source.step is not an ISO STEP file")
            source.seek(0)
            if geometry.get("sha256") and hashlib.file_digest(source, "sha256").hexdigest() != geometry["sha256"]:
                raise ValueError("source.step does not match step.json")
        surface_payload(dest)
    raw_name = config.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        config["name"] = root.name or fallback_name or "Imported result"
    atomic_json(dest / "config.json", config)

    saved = []
    for run in runs:
        mode = SUMMARIES[run.name]
        folder = dest / run.parent.relative_to(root) if nested else dest / "results" / (root.name or "imported-run")
        snapshot = run.parent / "config.json"
        if not (folder / "config.json").exists():
            run_config = portable_config(archive, snapshot, root, dest) if snapshot in archive.files else config
            if (run_config.get("cad") is not None) != is_step:
                raise ValueError("run configuration disagrees with its case type")
            folder.mkdir(parents=True, exist_ok=True)
            atomic_json(folder / "config.json", run_config)
            if is_step:
                archive.copy(run.parent / RUN_MESH, folder / RUN_MESH)
            for name in ("run_manifest.json", "tools.json"):
                if run.parent / name in archive.files:
                    archive.copy(run.parent / name, folder / name)
            from . import provenance
            provenance.read(folder)
            if run.parent / NAMES in archive.files:
                labels = archive.json(run.parent / NAMES)
                atomic_json(folder / NAMES, {key: text for key, text in labels.items()
                                             if key in MODES and isinstance(text, str) and 0 < len(text) <= 120})
        summary = archive.json(run)
        if summary.get("mode") != mode or not isinstance(summary.get("verified_final"), dict):
            raise ValueError(f"{run.name} is not a completed {mode} result")
        if snapshot not in archive.files:
            summary["config_source"] = "case_fallback"
        sidecar = run.parent / SIDECAR.format(mode)
        if "uniform_comparison" in summary:
            summary["uniform_comparison"] = validate_comparison(summary["uniform_comparison"], summary)
        elif sidecar in archive.files:
            summary["uniform_comparison"] = sidecar_comparison(
                archive.json(sidecar), archive.zipfile.read(archive.files[run]), summary)
        files = {}
        continuous = summary.get("continuous_design")
        if continuous is not None and not isinstance(continuous, dict):
            raise ValueError("The continuous field metadata is invalid.")
        for key, pattern in ARTIFACTS.items():
            if key == "manufacturing_csv" and not has_manufacturing_csv(summary):
                continue
            name = pattern.format(mode)
            if key == "continuous" and not summary.get("continuous_design"):
                continue
            if key in ("vd_csv", "history", "continuous") or (key != "summary" and run.parent / name in archive.files):
                archive.copy(run.parent / name, folder / name)
                if key == "continuous" and file_hash(folder / name) != summary["continuous_design"].get("sha256"):
                    raise ValueError("The saved continuous field does not match the result summary.")
                if key != "log":
                    files[key] = str((folder / name).relative_to(dest))
        summary.pop("project_id", None)
        summary["files"] = files
        atomic_json(folder / run.name, summary)
        saved.append((folder / run.name).relative_to(dest))
    return ("step_" if is_step else "imported_") + uuid.uuid4().hex[:12], saved


def import_run_archive(root: Path, file: UploadFile, validate: Callable[[Path, Path], None],
                       project_id: str | None = None) -> dict:
    name = Path(file.filename or "")
    if name.suffix.lower() != ".zip":
        raise HTTPException(422, "Choose a ZIP of Thego results.")
    if file.size is not None and file.size > MAX_UPLOAD:
        raise HTTPException(413, "Result ZIPs are limited to 256 MiB.")
    store = ProjectStore(root)
    if project_id is not None:
        store.project(project_id)
    try:
        with tempfile.TemporaryDirectory(prefix=".run-import-", dir=store.root) as temp, ZipFile(file.file) as zipped:
            dest = Path(temp)
            case, runs = stage_case(ResultArchive(zipped), dest, name.stem)
            for run in runs:
                validate(dest / run, dest / "config.json")
            from .storage_catalog import preserve_upload
            from .storage_root import MARKER
            if (root / MARKER).is_file():
                preserve_upload(dest, name, file.file)
            store.publish(dest, case, project_id)
    except (BadZipFile, ValueError, TypeError, KeyError, IndexError, RuntimeError, OverflowError,
            NotImplementedError, UnicodeError) as exc:
        raise HTTPException(422, f"Invalid Thego result ZIP. {exc}") from exc
    except OSError as exc:
        raise HTTPException(409, "Could not save the imported results.") from exc
    return {"case": case, "project_id": project_id, "runs": [str(Path("cases", case) / run) for run in runs]}
