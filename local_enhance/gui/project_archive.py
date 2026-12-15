"""Portable .thego.zip with content-addressed members. Never extract member paths directly."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import HTTPException

from .projects import CASE_LOCK, ProjectStore, _write, _case_id, _name, IDENTIFIER
from .storage_catalog import project_folder
from .storage_root import file_hash

SEAL = ".archive.json"


def require_active(root, pid):
    if pid and (project_folder(root, pid) / SEAL).exists():
        raise HTTPException(409, "Restore this archived project in Storage before editing the thermal study.")


def archive_file(root, pid):
    seal = json.loads((project_folder(root, pid) / SEAL).read_text())
    if not re.fullmatch(r"[0-9a-f]{32}", seal["revision"]):
        raise ValueError("Invalid snapshot ID.")
    path = root / "archive" / pid / (seal["revision"] + ".thego.zip")
    if path.resolve() != path or not path.is_file():
        raise ValueError("Snapshot unavailable.")
    return path


def safe_name(name):
    p = Path(name)
    if (not name or p.is_absolute() or p.as_posix() != name or ".." in p.parts or "." == name
            or "\\" in name or any(ord(x)<32 for x in name) or ":" in name):
        raise ValueError("Invalid archive name.")
    return p


def archive(root, pid):
    home = project_folder(root, pid)
    require_active(root, pid)
    folder = root / "archive" / pid
    if folder.resolve() != folder:
        raise ValueError("Unexpected archive location.")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    rev = os.urandom(16).hex()
    files, directories, links, objects = {}, [], {}, set()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / f"{rev}.thego.zip"
        with ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=3, allowZip64=True) as z:
            for p in sorted(home.rglob("*")):
                rel = p.relative_to(home).as_posix()
                if p.name == ".DS_Store":
                    continue
                safe_name(rel)
                if p.is_symlink():
                    dest = p.resolve(strict=True)
                    if not dest.is_relative_to(home) or not dest.is_dir():
                        raise ValueError("Only internal directory aliases can be archived.")
                    links[rel] = dest.relative_to(home).as_posix()
                elif p.is_dir():
                    directories.append(rel)
                elif p.is_file():
                    sha = file_hash(p)
                    if sha not in objects:
                        z.write(p, "objects/" + sha)
                        objects.add(sha)
                    files[rel] = sha
                else:
                    raise ValueError("Unsupported project file.")
            z.writestr("manifest.json", json.dumps(dict(schema=1, project=pid, files=files,
                       directories=directories, links=links), ensure_ascii=False))
        with ZipFile(path) as z:
            for sha in objects:
                with z.open("objects/" + sha) as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                        raise ValueError("Snapshot integrity check failed.")
        result = dict(revision=rev, time=time.time(), sha256=file_hash(path), bytes=path.stat().st_size,
                      files=len(files), objects=len(objects))
        path.replace(folder / path.name)
        _write(home / SEAL, result)
        return result


def restore(root, pid):
    # The live view retains all engineering results, including later structural analyses.
    marker = project_folder(root,pid) / SEAL
    if not marker.is_file():
        raise ValueError("Project is already active.")
    path = archive_file(root,pid)
    if file_hash(path) != json.loads(marker.read_text())["sha256"]:
        raise ValueError("Snapshot integrity check failed. Original project files retained.")
    marker.unlink()


def import_archive(root, stream):
    """Restore into an unused ID and name. No overwrites or imported service settings."""
    with CASE_LOCK, tempfile.TemporaryDirectory(dir=root) as scratch, ZipFile(stream) as z:
        if z.getinfo("manifest.json").file_size > 64 * 1024**2 or len(z.namelist()) != len(set(z.namelist())):
            raise ValueError("Ambiguous or oversized archive.")
        info = json.loads(z.read("manifest.json"))
        pid = info["project"]
        if info["schema"] != 1 or not IDENTIFIER.fullmatch(pid):
            raise ValueError("Unsupported project archive.")
        files, dirs, links = info["files"], info["directories"], info["links"]
        if len(files)+len(dirs)+len(links) > 500000:
            raise ValueError("Too many project files.")
        for rel in (*files, *dirs, *links):
            if rel != ".project.json" and safe_name(rel).parts[0] != "cases":
                raise ValueError("Unsupported project member.")
        if not all(re.fullmatch(r"[0-9a-f]{64}", s) for s in files.values()):
            raise ValueError("Invalid file hash.")
        if sum(z.getinfo("objects/" + s).file_size for s in files.values()) > shutil.disk_usage(root).free * .9:
            raise ValueError("Insufficient space for the restored project.")
        staging = Path(scratch) / "project"
        staging.mkdir()
        for name in sorted(dirs):
            (staging / name).mkdir()
        for key, sha in files.items():
            p = staging / key
            with z.open("objects/" + sha) as src, p.open("xb") as out:
                shutil.copyfileobj(src, out)
            if file_hash(p) != sha:
                raise ValueError("Restored asset failed SHA-256 verification.")
        meta = json.loads((staging / ".project.json").read_text())
        name = _name(meta["name"])
        target = root / "projects" / name
        if (os.path.lexists(target) or any(p["id"] == pid or p["name"].casefold() == name.casefold()
                                         for p in ProjectStore(root).list())):
            raise ValueError("Project already exists. Restore into a separate data volume.")
        cases = meta["cases"]
        if not (staging / "cases").is_dir() or (meta["id"] != pid or name != meta["name"] or len(set(cases)) != len(cases)
                or set(cases) != {p.name for p in (staging / "cases").iterdir()}):
            raise ValueError("Project identity mismatch.")
        for case in cases:
            if (not _case_id(case) or os.path.lexists(root / "cases" / case)
                    or not (staging / "cases" / case / "config.json").is_file()):
                raise ValueError("Missing case or duplicate identity.")
        for f, dest in links.items():
            p = staging / f
            other = staging / safe_name(dest)
            # Only the processor time-directory uniform links produced by OpenFOAM.
            if (p.name != "uniform" or other.name != "uniform" or not other.is_dir()
                    or not re.fullmatch(r"processor[0-9]+", p.parent.parent.name)
                    or other.resolve() != other or other.is_relative_to(p.parent)
                    or not other.is_relative_to(p.parent.parent.parent)):
                raise ValueError("Unexpected solver alias.")
            p.symlink_to(os.path.relpath(other, p.parent))
        created = []
        staging.rename(target)
        try:
            for case in cases:
                link = root / "cases" / case
                link.symlink_to(os.path.relpath(target / "cases" / case, link.parent))
                created.append(link)
            ProjectStore(root).project(pid)
        except BaseException:
            for link in created:
                link.unlink()
            target.rename(staging)
            raise
        return {"id":pid, "name":name, "cases":len(cases)}
