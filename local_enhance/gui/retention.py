"""Reanalysis retention rules. Cleanup is gated on a verified, re-opened thermal package."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
from zipfile import BadZipFile
import tempfile

from fastapi import HTTPException

from .projects import _write
from .storage_root import MARKER, file_hash
from .thermal_archive import PACKAGE, prepare
from .run_history import read_checkpoint

log = logging.getLogger(__name__)


def settings(root):
    path = root / "storage-settings.json"
    return json.loads(path.read_text()) if path.is_file() else {"automatic": True, "keep_workspace": False}


def compact(root, item, *, keep=False):
    work = (root / item["path"]).parent.resolve()
    folder = prepare(root, item)
    if (folder / "compact.json").is_file() or keep or not item.get("has_fields"):
        return 0
    # Re-run the reader, including all archived cell-to-node projections and the recipe checks.
    prepare(root, item)
    if not (work / "visualization-v1/manifest.json").is_file():
        return 0
    case = work.parents[2]
    record = json.loads((folder / "manifest.json").read_text())
    # Only duplicate topology is removed. Preserve original fields, C/V for design
    # writeback, final fluid fields and every historical or inconclusive attempt.
    selected = []
    prefix = Path("cht-workflow", item["study"], item["stage"], "constant")
    for rel in record["workspace"]:
        key = Path(rel)
        if not key.is_relative_to(prefix):
            continue
        source = case / key
        canonical = work.parent / "mesh" / key.relative_to(prefix.parent)
        if (source.resolve() != source or canonical.resolve() != canonical or
                file_hash(source) != record["inputs"][rel] or file_hash(canonical) != record["inputs"][rel]):
            raise ValueError("Mesh changed during retention.")
        selected.append(source)
    for p in work.iterdir():
        if (p.is_dir() and not p.is_symlink() and
                (re.fullmatch(r"processor[0-9]+", p.name) or
                 (re.fullmatch("[1-9][0-9]*", p.name) and int(p.name) < item["iteration"]))):
            selected.append(p)
    # Journal first. The reader works with all, some or none of the redundant copies.
    paths = [p.relative_to(work).as_posix() for p in selected]
    journal = folder / "compact.json"
    _write(journal, {"pending": paths})
    total = 0
    for path in selected:
        if path.is_dir():
            total += sum(f.stat().st_size for f in path.rglob("*") if not f.is_symlink() and f.is_file())
            shutil.rmtree(path)
        else:
            total += path.stat().st_size
            path.unlink()
    _write(journal, {"retired": paths, "logical_bytes": total})
    return total


def finish_stage(root, case, study, stage):
    if not (root / MARKER).exists() or stage not in {"baseline", "verify-problem1", "verify-problem2"}:
        return
    key = f"cases/{case}/cht-workflow/{study}/{stage}/audit.json"
    try:
        item = read_checkpoint(root, key)
        # Block studies keep their original fields. They have no FEM mother grid.
        if json.loads((root/key).parents[1].joinpath("binding.json").read_text()).get("mesh_kind") == "standalone-block":
            return
        if item["accepted"] and not item["reference_only"]:
            cfg = settings(root)
            compact(root, item, keep=cfg["keep_workspace"] or not cfg["automatic"])
    except (OSError, HTTPException, ValueError, RuntimeError, KeyError, TypeError, BadZipFile) as exc:
        log.warning("Thermal archive pending for %s: %s", key, exc)


def retire_upload(root, directory, job):
    from optimizer.colab_packet import part_name, validate_parts
    if (job["state"] != "done" or job.get("warnings") or not job.get("results")
            or not (root / MARKER).is_file() or not settings(root)["automatic"]):
        return 0
    for result in job["results"].values():
        key = Path(result["path"])
        if not (root / key).resolve().is_relative_to(root) or not (root / key).is_file():
            return 0
        receipt = (root / key).parent / "colab-return.json"
        if not receipt.is_file() or receipt.is_symlink():
            return 0
        record = json.loads(receipt.read_text())
        if record.get("job") != directory.name or record.get("input") != job["request"]["input"]["sha256"]:
            return 0
    parts = validate_parts(job["request"]["input"])
    paths = [directory / part_name("input", i) for i in range(len(parts))]
    if any(p.is_symlink() or not p.is_file() or file_hash(p) != spec["sha256"]
           for p, spec in zip(paths, parts)):
        return 0
    total = sum(p.stat().st_size for p in paths)
    for p in paths:
        p.unlink()
    return total


def share_inputs(root, folders):
    """APFS clone exact matches only. Never hard-link user-editable records."""
    from .storage_catalog import originals
    import sys
    import ctypes
    if sys.platform != "darwin":
        return 0
    clone = ctypes.CDLL(None, use_errno=True).clonefile
    saved = 0
    for folder in folders:
        for p in originals(folder, internal=True):
            if p.stat().st_size < 65536:
                continue
            checksum = file_hash(p)
            assets = root / "assets" / checksum[:2]
            assets.mkdir(parents=True, mode=0o700, exist_ok=True)
            shared = assets / checksum
            if not shared.exists():
                if clone(os.fsencode(p), os.fsencode(shared), 0):
                    continue
            if shared.is_symlink() or file_hash(shared) != checksum:
                raise ValueError("Asset library fingerprint mismatch.")
            with tempfile.TemporaryDirectory(dir=p.parent) as td:
                tmp = Path(td) / "copy"
                if clone(os.fsencode(shared), os.fsencode(tmp), 0):
                    continue
                if file_hash(tmp) != checksum or file_hash(p) != checksum:
                    raise ValueError("Input changed during asset sharing.")
                shutil.copystat(p, tmp)
                os.replace(tmp, p)
                saved += 1
    return saved
