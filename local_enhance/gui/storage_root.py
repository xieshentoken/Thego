"""Select a pinned data volume and migrate a stopped installation by verified copy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import uuid

from .projects import ProjectStore, _write

APP = Path(__file__).resolve().parents[1]
PIN = Path(".command-state/data-root.json")
MARKER = ".thego-data.json"
LEGACY = ("projects", "cases", ".case-trash", ".run-trash", ".colab-state",
          ".plugin-state", "plugin/data", "results")
MANAGED = LEGACY + ("assets", "archive", "workspace", "storage-settings.json")


def data_root(app=APP):
    override = os.environ.get("THEGO_DATA_ROOT")
    pin = app / PIN
    if not override and not os.path.lexists(pin):
        if (app.parent / "Thego Data" / MARKER).is_file() and not (app / "cases").exists():
            raise RuntimeError("Restore the data root pin or explicitly activate the existing volume.")
        return app
    config = {} if override else json.loads(pin.read_text())
    target = Path(override or config["path"])
    if not target.is_absolute() or not target.is_dir() or target.is_symlink():
        raise RuntimeError("The Thego data volume is unavailable. Reconnect it before launching.")
    marker = json.loads((target / MARKER).read_text())
    if (marker.get("schema") != 1 or not marker.get("id") or
            any(not (target / key).is_dir() or (target / key).is_symlink() for key in ("cases","projects")) or
            (not override and config.get("id") != marker["id"])):
        raise RuntimeError("Unexpected Thego data volume identity.")
    return target.resolve()


def initialize(target):
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("cases", "projects", "assets", "archive", "workspace", "cache"):
        (target / name).mkdir(mode=0o700)
    _write(target / MARKER, {"schema": 1, "id": uuid.uuid4().hex})


def file_hash(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def inventory(root, *, measure=False, advance=None):
    """Include hidden records, empty directories and links. Never follow aliases."""
    def visit(p):
        name = p.relative_to(root).as_posix()
        meta = p.lstat()
        if stat.S_ISLNK(meta.st_mode):
            link = os.readlink(p)
            if os.path.isabs(link):
                raise ValueError(f"Absolute link: {name}")
            try:
                target = p.resolve(strict=True)
            except FileNotFoundError:
                # OpenFOAM may retire the shared time folder while retaining
                # processor diagnostics. Preserve the link text, never its referent.
                step = p.parent.name
                base = p.parents[2]
                if (p.name != "uniform" or not re.fullmatch(r"processor[0-9]+", p.parents[1].name)
                        or not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?", step)
                        or link != f"../../{step}/uniform" or not base.is_relative_to(root)
                        or p.resolve() != base / step / "uniform"):
                    raise ValueError(f"Broken link: {name}") from None
                yield name, "missing-uniform:" + link
                return
            if not target.is_relative_to(root):
                raise ValueError(f"External link: {name}")
            yield name, "link:" + link
        elif stat.S_ISREG(meta.st_mode):
            yield name, meta.st_size if measure else file_hash(p)
            if advance:
                advance(meta.st_size)
        elif stat.S_ISDIR(meta.st_mode):
            yield name, "dir"
            for child in sorted(p.iterdir()):
                yield from visit(child)
        else:
            raise ValueError(f"Unexpected file type: {name}")
    for key in MANAGED:
        if os.path.lexists(root / key):
            yield from visit(root / key)


def check(root):
    store = ProjectStore(root)
    projects = store.list()
    for item in projects:
        for case in item["cases"]:
            store.folder(case)
    from .run_history import list_runs
    return {"projects": len(projects), "cases": sum(len(x["cases"]) for x in projects),
            "runs": len(list_runs(root))}


def migrate(source, target, progress=None):
    source, target = source.resolve(strict=True), target.resolve()
    if target.resolve().is_relative_to(source) or source.is_relative_to(target.resolve()):
        raise ValueError("Choose a separate data directory outside the application.")
    if not (source / "cases").is_dir() or (source / "projects/.transaction.json").exists():
        raise ValueError("Missing case store or unfinished project transaction.")
    original = check(source)
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    keys = MANAGED if (source / MARKER).is_file() else LEGACY
    def tick(phase, amount=0):
        if progress:
            progress(phase, amount)

    tick("copying")
    def copy_file(src, dst):
        result = shutil.copy2(src, dst)
        tick("copying", os.stat(src).st_size)
        return result

    for name in keys:
        p, q = source / name, target / name
        if not p.exists():
            continue
        if p.is_symlink() or p.resolve() != p:
            raise ValueError(f"Unexpected redirected store: {name}")
        q.parent.mkdir(mode=0o700, exist_ok=True)
        if sys.platform == "darwin" and source.stat().st_dev == target.stat().st_dev:
            subprocess.run(["/bin/cp", "-cRp", str(p), str(q)], check=True)
            # A single clone operation can finish an entire project tree.
            tick("copying", p.stat().st_size if p.is_file() else
                 sum(os.lstat(os.path.join(base, f)).st_size for base, _, files in os.walk(q)
                     for f in files if not os.path.islink(os.path.join(base, f))))
        elif p.is_dir():
            shutil.copytree(p, q, symlinks=True, copy_function=copy_file)
        else:
            copy_file(p, q)
    tick("hashing")
    left = dict(inventory(source, advance=lambda n: tick("hashing", n)))
    tick("verifying")
    right = dict(inventory(target, advance=lambda n: tick("verifying", n)))
    if left != right or check(target) != original:
        raise RuntimeError("Copy did not match the original. Activation blocked.")
    for name in ("assets", "archive", "workspace", "cache"):
        (target / name).mkdir(mode=0o700, exist_ok=True)
    _write(target / MARKER, {"schema": 1, "id": uuid.uuid4().hex,
                             "verified_entries": len(left),
                             "tree_sha256": hashlib.sha256(json.dumps(left, sort_keys=True).encode()).hexdigest()})
    return dict(original, entries=len(left))


def activate(app, target):
    target = target.resolve(strict=True)
    marker = json.loads((target / MARKER).read_text())
    if marker["schema"] != 1 or not marker["id"]:
        raise ValueError("Invalid store")
    report = check(target)
    (app / PIN).parent.mkdir(mode=0o700, exist_ok=True)
    _write(app / PIN, {"path": str(target), "id": marker["id"]})
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "copy", "activate", "check"])
    parser.add_argument("target", type=Path)
    parser.add_argument("--source", type=Path)
    options = parser.parse_args()
    if options.action in ("copy", "activate") and (APP / ".command-state/server.pid").exists():
        parser.error("Stop the managed service before copying or changing its data volume.")
    if options.action == "copy":
        print(migrate(options.source or data_root(), options.target))
    elif options.action == "activate":
        print(activate(APP, options.target))
    elif options.action == "init":
        initialize(options.target)
    else:
        print(check(options.target))
