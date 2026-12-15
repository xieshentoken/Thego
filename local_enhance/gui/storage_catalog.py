"""Rebuildable project index. Only approved data files can be downloaded through this API."""
from __future__ import annotations

from contextlib import closing
import hashlib
from importlib import metadata
import json
import logging
import os
from pathlib import Path
import platform
import sqlite3
import time

from .projects import ProjectStore, _write
from .storage_root import APP, file_hash, MARKER
from .thermal_archive import PACKAGE

log = logging.getLogger(__name__)
INPUTS = ("source.step", "inputs/*/*", "imported-boundary/*", "cht-workflow/*/strict.tar.gz",
          "cht-workflow/*/mother.msh.gz", "cht-workflow/*/operating-input", "cht-workflow/*/materials.csv",
          "cht-workflow/*/flow-inputs/*.csv", "cht-workflow/*/flow-inputs/*.json")
SHARED = ("cht-workflow/*/mother.npz", "results/**/cad_mesh.npz", "results/**/continuous_problem*.npz")
DOCUMENTS = ("config.json", "step.json", "results/**/config.json", "results/**/summary_problem*.json",
             "results/**/tools*.json", "results/**/colab-return.json", "results/**/input-wall.csv",
             "cht-workflow/*/input-names.json", "cht-workflow/*/binding.json", "cht-workflow/*/conditions.json", "cht-workflow/*/stages.json",
             "cht-workflow/*/*-snapshot.json", "cht-workflow/*/*/input-snapshot.json",
             "cht-workflow/*/*/audit.json", "cht-workflow/*/*/tools.json", "cht-workflow/*/*/colab-return.json",
             "cht-workflow/*/*/transfer-v1/manifest.json", "mechanics/*/analysis.json",
             "mechanics/*/tools.json", "mechanics/*/request.json")


def matching(folder, patterns):
    for pattern in patterns:
        for p in sorted(folder.glob(pattern)):
            if p.is_file() and p.resolve() == p:
                yield p


def originals(folder, internal=False):
    yield from matching(folder.resolve(), INPUTS + (SHARED if internal else ()))


def preserve_upload(folder, filename, file):
    """Preserve bytes after parsing succeeds. Never use an upload name as a path."""
    folder = folder.resolve()
    file.seek(0)
    checksum = hashlib.file_digest(file, "sha256").hexdigest()
    target = folder / "inputs" / checksum
    if target.resolve() != target:
        raise ValueError("Unexpected input link.")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = target / "original"
    if not path.exists():
        import shutil
        import tempfile
        file.seek(0)
        with tempfile.TemporaryDirectory(dir=target) as scratch:
            tmp = Path(scratch) / "input"
            with tmp.open("wb") as f:
                shutil.copyfileobj(file, f)
            if file_hash(tmp) != checksum:
                raise ValueError("The imported file changed.")
            tmp.replace(path)
    if path.is_symlink() or file_hash(path) != checksum:
        raise ValueError("Damaged original file.")
    _write(target / "source.json", {"filename": Path(filename or "original").name, "sha256": checksum})
    file.seek(0)


def record_tools(folder, tool, start=None, *, location="Local", status="done", cores=None,
                 version=None, name="tools.json", worker=None):
    """Record actual execution. No credentials, CLI environment or connection configuration."""
    try:
        package = hashlib.sha256()
        for base in ("gui", "optimizer", "plugin"):
            for path in sorted((APP / base).rglob("*.py")):
                if not path.is_symlink() and "data" not in path.relative_to(APP).parts:
                    package.update(path.relative_to(APP).as_posix().encode())
                    package.update(path.read_bytes())
        stamp = time.time()
        runtime = {}
        if location.lower() == "local":
            runtime["Python"] = platform.python_version()
            for lib in ("numpy", "scipy", "gmsh"):
                try:
                    runtime[lib] = metadata.version(lib)
                except metadata.PackageNotFoundError:
                    continue
        _write(folder / name, {"tool": tool, "version": version or "Unknown",
               "thego_build_sha256": package.hexdigest(), "location": location, "libraries": runtime,
               "started": start, "finished": stamp, "status": status, "cores": cores,
               "seconds": stamp - start if start else None, "worker_sha256": worker})
    except OSError:
        log.exception("Cannot save tool provenance for %s", folder.name)


def database(root):
    path = root / "catalog.sqlite"
    if path.is_symlink():
        raise ValueError("Invalid catalog.")
    db = sqlite3.connect(path, timeout=15)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS project(id TEXT PRIMARY KEY, name TEXT, refreshed REAL, bytes INTEGER);
        CREATE TABLE IF NOT EXISTS artifact(project TEXT, path TEXT, category TEXT, bytes INTEGER,
            sha256 TEXT, PRIMARY KEY(project,path));
        CREATE INDEX IF NOT EXISTS content ON artifact(sha256);
        CREATE TABLE IF NOT EXISTS dependency(project TEXT, path TEXT, parent TEXT, sha256 TEXT,
            PRIMARY KEY(project,path,parent));
    """)
    return db


def project_folder(root, pid):
    info = ProjectStore(root).project(pid)
    folder = root / "projects" / info["name"]
    if folder.resolve() != folder:
        raise ValueError("Unexpected project link.")
    return folder


def folder_size(folder):
    total = 0
    for base, _, files in os.walk(folder):
        for name in files:
            total += (Path(base) / name).lstat().st_size
    return total


def refresh(root, pid):
    home = project_folder(root, pid)
    store = ProjectStore(root)
    rows, edges = [], []
    for case in json.loads((home / ".project.json").read_text())["cases"]:
        folder = store.folder(case).resolve()
        if not folder.is_relative_to(home):
            raise ValueError("Unexpected case location.")
        for kind, patterns in (("Inputs", INPUTS), ("Design sources", SHARED), ("Records", DOCUMENTS)):
            for p in matching(folder, patterns):
                key = p.relative_to(home).as_posix()
                category = kind
                if kind == "Records":
                    if p.name.startswith("tools") or p.name == "colab-return.json":
                        category = "Tools"
                    elif p.name.startswith("summary_") or p.name == "analysis.json":
                        category = "Results"
                        doc = json.loads(p.read_text())
                        for tag in ("continuous_design", "baseline_transfer"):
                            obj = doc.get(tag) or {}
                            if obj:
                                edges.append((pid,key,tag,obj.get("sha256") or obj.get("study_id")))
                    elif p.name == "audit.json" or p.name == "stages.json":
                        category = "Validation"
                    elif p.parent.name == PACKAGE:
                        category = "Thermal transfer"
                        for ref, checksum in json.loads(p.read_text())["inputs"].items():
                            edges.append((pid, key, ref, checksum))
                    else:
                        category = "Configuration"
                rows.append((pid, key, category, p.stat().st_size, file_hash(p)))
    size = folder_size(home)
    with closing(database(root)) as db, db:
        db.execute("REPLACE INTO project VALUES(?,?,?,?)", (pid,home.name,time.time(),size))
        db.execute("DELETE FROM artifact WHERE project=?", (pid,))
        db.execute("DELETE FROM dependency WHERE project=?", (pid,))
        db.executemany("INSERT INTO artifact VALUES(?,?,?,?,?)",rows)
        db.executemany("INSERT INTO dependency VALUES(?,?,?,?)",edges)
    return size


def index(root, pid, force=False):
    home = project_folder(root, pid)
    with closing(database(root)) as db:
        row = db.execute("SELECT name,refreshed,bytes FROM project WHERE id=?", (pid,)).fetchone()
        if force or not row or row[0] != home.name or not row[1]:
            refresh(root,pid)
            row = db.execute("SELECT name,refreshed,bytes FROM project WHERE id=?", (pid,)).fetchone()
        artifacts = [{"path": key, "category": kind, "bytes": size, "sha256": sha}
                     for key,kind,size,sha in db.execute(
                         "SELECT path,category,bytes,sha256 FROM artifact WHERE project=? ORDER BY path", (pid,))]
    return {"id": pid, "name": row[0], "refreshed": row[1], "bytes": row[2], "artifacts": artifacts}
