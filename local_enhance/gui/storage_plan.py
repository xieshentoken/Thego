"""Local folder selection and checks shared by the workbench and offline mover."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .projects import ProjectStore
from .storage_location import REQUEST, destination
from .storage_root import APP, MARKER, PIN, data_root, inventory


def choose_parent():
    if sys.platform != "darwin":
        raise ValueError("Use the absolute path field on this platform.")
    script = """
    try
        activate
        return POSIX path of (choose folder with prompt "Choose a parent folder for a new Thego Data directory")
    on error number -128
        return ""
    end try
    """
    try:
        result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True,
                                text=True, timeout=180, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Folder picker unavailable. Enter the absolute destination instead.") from exc
    value = result.stdout.removesuffix("\n")
    if not value:
        return ""
    parent = Path(value).resolve(strict=True)
    if not parent.is_dir() or not Path(value).is_absolute():
        raise ValueError("Invalid folder selection.")
    return str(parent / "Thego Data")


def managed(root, app=APP):
    if os.getenv("THEGO_DATA_ROOT") or not (app / PIN).is_file() or data_root(app) != root:
        raise ValueError("Use the managed launcher and a pinned data location.")
    if (app / REQUEST).exists():
        raise ValueError("Cancel the scheduled copy before starting a migration.")
    if (root / "projects/.transaction.json").exists():
        raise ValueError("Recover the pending project edit first.")
    return json.loads((root / MARKER).read_text())["id"]


def plan(root, value, app=APP):
    volume = managed(root, app)
    target = destination(root, value, app)
    # Resolve once more in the stopped process. A missing external disk must
    # never redirect the copy into a newly exposed mount point.
    # macOS may resolve differently cased paths to the same directory.
    protected = {(s.st_dev, s.st_ino) for folder in (root, app, app.parent / "qa")
                 if folder.is_dir() for s in (folder.stat(),)}
    for ancestor in target.parents:
        identity = ancestor.stat()
        if (identity.st_dev, identity.st_ino) in protected:
            raise ValueError("Choose a folder outside the application, current data and QA directories.")
    parent = target.parent.stat()
    with tempfile.TemporaryDirectory(prefix=".thego-write-", dir=target.parent) as probe:
        # The managed cases directory contains relative symbolic links.
        (Path(probe) / "link").symlink_to(".")
    count = size = missing = 0
    for _, entry in inventory(root, measure=True):
        if isinstance(entry, int):
            count += 1
            size += entry
        elif entry.startswith('missing-uniform:'):
            missing += 1
    free = shutil.disk_usage(target.parent).free
    if free < size:
        raise ValueError(f"Insufficient space. Need {size / 2**30:.2f} GiB, available {free / 2**30:.2f} GiB.")
    return dict(source=str(root), volume=volume, target=str(target), parent=[parent.st_dev, parent.st_ino],
                files=count, size=size, free=free, missing_uniform=missing, projects=len(ProjectStore(root).list()))
