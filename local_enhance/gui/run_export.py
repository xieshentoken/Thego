"""Package a saved run in the native result-import layout."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from fastapi import HTTPException

from optimizer.cad_mesh import METADATA, RUN_MESH, SOURCE, SURFACE

from .cases import read_case_config
from .run_history import ARTIFACTS, NAMES, SUMMARIES, has_manufacturing_csv, run_names
from .run_import import MAX_EXPANDED, MAX_UPLOAD, MIB
from .uniform_history import attach_comparison


def filename_component(name: str, fallback: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]', "-", name).strip(" .")
    return cleaned[:80].rstrip(" .") or fallback


def portable_config(source: Path, case: Path, files: dict[PurePosixPath, Path | bytes]) -> dict:
    config = read_case_config(source)
    config.pop("project_id", None)
    boundary = config.get("exterior")
    if isinstance(boundary, dict) and boundary.get("model") == "csv" and isinstance(boundary.get("csv"), str):
        csv = (case / boundary["csv"]).resolve()
        physical_case = case.resolve()
        if csv.is_relative_to(physical_case) and csv.suffix.lower() == ".csv" and csv.is_file():
            relative = PurePosixPath(csv.relative_to(physical_case).as_posix())
            if all(part and ":" not in part and "\\" not in part for part in relative.parts):
                files[PurePosixPath("case") / relative] = csv
                boundary["csv"] = str(relative)
    return config


def build_run_zip(summary_file: Path, case_config: Path) -> tuple[Path, str]:
    mode = SUMMARIES[summary_file.name]
    folder = summary_file.parent
    case = case_config.parent
    root = PurePosixPath("case")
    run = root / "results" / filename_component(folder.name, mode)
    entries: dict[PurePosixPath, Path | bytes] = {}

    def add_file(source: Path, dest: PurePosixPath, *, required: bool = True) -> None:
        if source.is_symlink():
            raise HTTPException(409, f"{source.name} is a symbolic link.")
        if source.is_file():
            entries[dest] = source
        elif required:
            raise HTTPException(422, f"This run is missing {source.name}.")

    def add_json(dest: PurePosixPath, value: dict) -> None:
        data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        if len(data) > 16 * MIB:
            raise HTTPException(413, f"{dest.name} exceeds the 16 MiB import limit.")
        entries[dest] = data

    temp: Path | None = None
    complete = False
    try:
        config = portable_config(case_config, case, entries)
        snapshot = folder / "config.json"
        if snapshot.is_symlink():
            raise HTTPException(409, "The run configuration is a symbolic link.")
        saved_config = portable_config(snapshot, case, entries) if snapshot.is_file() else config
        is_step = saved_config.get("cad") is not None
        if is_step != (config.get("cad") is not None):
            raise HTTPException(422, "The saved run and its case disagree on the geometry type.")
        add_json(root / "config.json", config)
        if snapshot.is_file():
            add_json(run / "config.json", saved_config)
        if is_step:
            for name in (SOURCE, METADATA, SURFACE):
                add_file(case / name, root / name)
            add_file(folder / RUN_MESH, run / RUN_MESH)

        summary = read_case_config(summary_file)
        if summary.get("mode") != mode or not isinstance(summary.get("verified_final"), dict):
            raise HTTPException(422, "The saved summary does not contain a completed result for this mode.")
        saved_settings = snapshot.is_file() and summary.get("config_source") != "case_fallback"
        attach_comparison(summary, summary_file, case, saved_config if saved_settings else None)
        include_manufacturing = has_manufacturing_csv(summary)
        summary.pop("project_id", None)
        summary["files"] = {}
        for key, pattern in ARTIFACTS.items():
            if key == "summary" or (key == "manufacturing_csv" and not include_manufacturing):
                continue
            name = pattern.format(mode)
            add_file(folder / name, run / name, required=key in ("history", "vd_csv"))
            if key != "log" and run / name in entries:
                summary["files"][key] = str((run / name).relative_to(root))
        add_json(run / summary_file.name, summary)
        for name in ("run_manifest.json", "tools.json"):
            add_file(folder / name, run / name, required=False)
        label = run_names(folder).get(mode)
        if isinstance(label, str) and label:
            add_json(run / NAMES, {mode: label})
        name = filename_component(label if isinstance(label, str) else folder.name, "thego-run")
        download_name = f"{name}.zip" if name.lower().endswith(mode) else f"{name}-{mode}.zip"

        sizes = [item.stat().st_size if isinstance(item, Path) else len(item) for item in entries.values()]
        if sum(sizes) > MAX_EXPANDED:
            raise HTTPException(413, "These result files exceed the 768 MiB unpacked import limit.")
        for dest, source in entries.items():
            if isinstance(source, Path) and dest.suffix == ".npz":
                with ZipFile(source) as arrays:
                    if sum(info.file_size for info in arrays.infolist()) > MAX_UPLOAD:
                        raise HTTPException(413, f"The arrays in {source.name} exceed the 256 MiB import limit.")
        with tempfile.NamedTemporaryFile(prefix="thego-run-", suffix=".zip", delete=False) as output:
            temp = Path(output.name)
            with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=3) as zipfile:
                for dest, source in entries.items():
                    if isinstance(source, Path):
                        zipfile.write(source, str(dest))
                    else:
                        zipfile.writestr(str(dest), source)
        if temp.stat().st_size > MAX_UPLOAD:
            raise HTTPException(413, "The resulting ZIP exceeds the 256 MiB import limit.")
        complete = True
        return temp, download_name
    except (BadZipFile, ValueError) as exc:
        raise HTTPException(422, "A saved result file is invalid.") from exc
    except OSError as exc:
        raise HTTPException(409, "Could not package the saved result files.") from exc
    finally:
        # The download response owns the temporary file after a successful build.
        if temp is not None and not complete:
            temp.unlink(missing_ok=True)
