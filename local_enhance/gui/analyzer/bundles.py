"""Portable, single-result packages. Never execute a solver or alter a project on import."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from .catalog import CCX, CFD, public, read

LIMIT = 1 << 30
UNPACKED = 2 << 30
SCHEMA = "thego.analyzer.v1"


def _digest(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def package_files(src):
    case, work = src["case_dir"], src["folder"]
    if src["solver"] == CCX:
        dest = work / "recheck" if src["stage"] == "recheck" else work
        files = [case / "step.json", work / "analysis.json", dest / "fields.npz"]
        from .ccx_source import transfer_paths

        transfer = transfer_paths(src)
        if all(path.is_file() for path in transfer):
            files.extend(transfer)
        supports = read(work / "analysis.json")["request"]["settings"].get("supports", [])
        if any(s.get("type") in ("pressure", "preload") for s in supports) and (dest / "solve.inp").is_file():
            files.append(dest / "solve.inp")
    else:
        from .foam_source import package_files as thermal_files

        files = thermal_files(src)
    if not files or any(not f.is_relative_to(case) or f.resolve() != f or not f.is_file() for f in files):
        raise ValueError("Invalid source file in package.")
    return {p.relative_to(case).as_posix(): p for p in files}


def build(src, target):
    entries = package_files(src)
    if sum(p.stat().st_size for p in entries.values()) > UNPACKED:
        raise ValueError("Result exceeds the 2 GiB unpacked limit.")
    manifest = {
        "schema": SCHEMA,
        "source": public(src),
        "folder": src["folder"].relative_to(src["case_dir"]).as_posix(),
        "files": {key: _digest(val) for key, val in entries.items()},
    }
    with ZipFile(target, "w", compression=ZIP_DEFLATED, compresslevel=2) as archive:
        archive.writestr("result.json", json.dumps(manifest, allow_nan=False))
        for key, f in entries.items():
            archive.write(f, "payload/" + key)
    if target.stat().st_size > LIMIT:
        raise ValueError("Package exceeds the 1 GiB import limit.")


def _read_zip(archive, case):
    entries = archive.infolist()
    names = set()
    if len(entries) > 4096 or sum(z.file_size for z in entries) > UNPACKED + (1 << 20):
        raise ValueError("Result package too large.")
    for z in entries:
        name = z.filename
        mode = z.external_attr >> 16
        if (
            not name
            or len(name) > 512
            or name != z.orig_filename
            or name.casefold() in names
            or any(p in ("", ".", "..") or ":" in p or "\\" in p for p in name.split("/"))
            or (stat.S_IFMT(mode) and not stat.S_ISREG(mode))
            or z.flag_bits & 1
            or z.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or z.file_size > LIMIT
        ):
            raise ValueError("Invalid or duplicate result entry.")
        names.add(name.casefold())
    if "result.json" not in names or archive.getinfo("result.json").file_size > 1 << 20:
        raise ValueError("Missing or invalid Thego result manifest.")
    data = json.loads(archive.read("result.json"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("files"), dict):
        raise ValueError("Unsupported result format.")
    hashes = data["files"]
    if set(archive.namelist()) != {"result.json", *("payload/" + key for key in hashes)}:
        raise ValueError("Package contents and manifest differ.")
    for key, expected in hashes.items():
        path = case / key
        if not path.resolve().is_relative_to(case) or len(path.parts) > len(case.parts) + 12:
            raise ValueError("Invalid package path.")
        path.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        with archive.open("payload/" + key) as stream, path.open("xb") as out:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                out.write(chunk)
                h.update(chunk)
        if path.stat().st_size != archive.getinfo("payload/" + key).file_size:
            raise ValueError("Truncated ZIP entry.")
        if h.hexdigest() != expected:
            raise ValueError("Hash mismatch for " + path.name)
    return data


def unpack(file, case, token):
    with ZipFile(file) as archive:
        meta = _read_zip(archive, case)
    original = meta["source"]
    relative = meta["folder"]
    if not isinstance(relative, str) or not re.fullmatch(
        r"(?:mechanics/[0-9a-f]{32}|cht|cht-workflow/[0-9a-f]{12}/(?:baseline|verify-problem[12])(?:-archive-[0-9a-f]{32})?)",
        relative,
    ):
        raise ValueError("Invalid result folder.")
    src = {
        k: original.get(k)
        for k in (
            "case",
            "project",
            "project_id",
            "solver",
            "stage",
            "step",
            "date",
            "label",
            "status",
            "version",
            "demo",
            "study",
            "analysis",
        )
    }
    if not isinstance(src["step"], (int, float, type(None))) or not all(
        src[k] is None or isinstance(src[k], str) for k in ("analysis", "study", "project_id")
    ):
        raise ValueError("Invalid result identifiers.")
    if not all(
        isinstance(src[k], str) and len(src[k]) <= 512
        for k in ("case", "project", "solver", "stage", "label", "status", "version", "date")
    ):
        raise ValueError("Incomplete result identity.")
    src.update(
        folder=case / relative,
        case_dir=case,
        id=token,
        path="import/" + token,
        parent=None,
        imported=True,
        project="Imported · " + src["project"],
    )
    if src["solver"] == CCX and relative.startswith("mechanics/") and src["stage"] in ("result", "recheck"):
        report = read(src["folder"] / "analysis.json")
        if (
            src["analysis"] != report["id"]
            or src["case"] != report["case"]
            or src["project_id"] != report.get("project_id")
            or src["step"]
            != (
                report["verification"]["iteration"]
                if src["stage"] == "recheck"
                else report["request"].get("iteration") or report.get("source", {}).get("iteration")
            )
        ):
            raise ValueError("Mismatched mechanical package.")
        src["demo"] = report["request"]["settings"]["basis"] == "demo"
        src["status"] = "Imported · " + ("Demo" if src["demo"] else str(report.get("verdict", "Unknown")))
    elif src["solver"] == CFD and (
        (relative == "cht" and src["stage"] == "legacy")
        or (
            relative.startswith("cht-workflow/")
            and src["stage"] == src["folder"].name
            and src["study"] == src["folder"].parent.name
        )
    ):
        if src["stage"] == "legacy":
            status = "Legacy · audit unknown"
            if src["step"] != read(src["folder"] / "visualization-v1" / "manifest.json")["step"]:
                raise ValueError("Wrong snapshot step.")
        else:
            audit = read(src["folder"] / "audit.json")
            status = (
                "Reference only"
                if audit.get("reference_only") is True
                else "Test only"
                if audit.get("accepted_for_test") is True
                else "Accepted"
                if audit.get("accepted") is True
                else "Unverified"
            )
            if audit.get("iteration") != src["step"]:
                raise ValueError("Mismatched audit iteration.")
        src["status"] = "Imported · " + status
        src["demo"] = False
    else:
        raise ValueError("Unrecognised package type or stage.")
    src["package_sha256"] = hashlib.sha256(json.dumps(meta["files"], sort_keys=True).encode()).hexdigest()
    if set(package_files(src)) != set(meta["files"]):
        raise ValueError("Unexpected extra result files.")
    return src


@dataclass
class Attachment:
    src: dict
    directory: TemporaryDirectory
    expires: float
    confirmed: bool = False


class Attachments:
    """Owned by one router instance. Uploaded bytes never enter the project store."""

    def __init__(self):
        self.items = {}

    def sweep(self):
        for token, item in list(self.items.items()):
            if item.expires < time.monotonic():
                self.remove(token)

    def remove(self, token):
        item = self.items.pop(token, None)
        if item:
            item.directory.cleanup()

    def preview(self, file, describe):
        self.sweep()
        if len(self.items) >= 6:
            raise ValueError("Close unused imports before opening more results.")
        directory = TemporaryDirectory(prefix="thego-analysis-")
        try:
            token = secrets.token_hex(24)
            src = unpack(file, Path(directory.name).resolve(), token)
            result = describe(src)
            json.dumps(result, allow_nan=False)
            self.items[token] = Attachment(src, directory, time.monotonic() + 900)
            return {"token": token, "source": result}
        except BaseException:
            directory.cleanup()
            raise

    def confirm(self, token):
        self.sweep()
        item = self.items.get(token)
        if not item:
            raise ValueError("Import expired. Select the file again.")
        item.confirmed = True
        item.expires = time.monotonic() + 86400
        return public(item.src)
