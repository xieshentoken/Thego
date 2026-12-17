"""One recoverable Finder item per operation. Never emulate Trash with a directory."""
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
from datetime import datetime

from fastapi import HTTPException

from .cases import atomic_json, read_case_config
from .run_history import NAMES, run_names
from .storage_catalog import invalidate

log = logging.getLogger(__name__)
MANIFEST = "Restore.json"


def reject(message):
    raise HTTPException(409, message)


class UnconfirmedMove(HTTPException):
    """The package left its source but macOS did not acknowledge completion."""


def native_move(folder):
    if sys.platform != "darwin":
        reject("macOS Trash is unavailable on this computer.")
    result = None
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", str(Path(__file__).with_name("macos_trash.js")), str(folder)],
            capture_output=True, text=True, timeout=60)
        if result.returncode or result.stdout.strip() != "moved":
            log.error("FileManager status %s: %s", result.returncode, result.stderr[:500])
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("FileManager could not finish: %s", exc)
    # The OS may have completed the rename before the helper exited.
    try:
        folder.lstat()
    except FileNotFoundError:
        if result and result.returncode == 0 and result.stdout.strip() == "moved":
            return
        raise UnconfirmedMove(409, "No confirmation from macOS. Check Trash for " + folder.name)
    reject("macOS could not move the files to Trash. Check disk permissions and try again.")


def inspect_path(path):
    """Measure without ever walking through a symlink."""
    digest = hashlib.sha256()
    count = size = 0

    def visit(file, relative):
        nonlocal count, size
        info = file.lstat()
        if stat.S_ISDIR(info.st_mode):
            digest.update(repr((relative, 'dir')).encode())
            for child in sorted(file.iterdir()):
                if child.name == ".DS_Store" and child.is_file() and not child.is_symlink():
                    continue  # Finder may create a view preference while inspecting Trash.
                visit(child, relative + '/' + child.name)
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            count += 1
            size += info.st_size
            digest.update(repr((relative, info.st_mode, info.st_size, info.st_mtime_ns,
                                os.readlink(file) if file.is_symlink() else None)).encode())
        else:
            reject("Unsupported item in the selection.")
    if path.is_symlink():
        reject("Cannot move a linked selection.")
    visit(path, "")
    return {"files": count, "bytes": size, "fingerprint": digest.hexdigest()}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def checked(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or ".." in path.parts or path.resolve() != path:
        reject("Unsafe or linked storage path.")
    return path


def signature(root, data, create=False):
    workspace = checked(root, "workspace")
    key = checked(root, "workspace/trash.key")
    if create:
        workspace.mkdir(mode=0o700, exist_ok=True)
        if not key.exists():
            with key.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(secrets.token_bytes(32))
    if not key.is_file() or key.stat().st_size != 32:
        reject("The original storage key is unavailable.")
    return hmac.new(key.read_bytes(), digest(data).encode(), "sha256").hexdigest()


def read_package(root, folder):
    meta = read_case_config(checked(folder, MANIFEST))
    stamp = meta.pop("signature", None)
    if not isinstance(stamp, str) or not stamp.isascii() or not hmac.compare_digest(signature(root, meta), stamp):
        reject("This folder does not match the original Trash record.")
    return meta


def move(source, target):
    if target.exists() or target.is_symlink() or not target.parent.is_dir():
        reject("Cannot overwrite or recreate a missing destination. Check " + target.name)
    source.rename(target)


def metadata(store, data, restore):
    record = data["project"]
    kind = data["kind"]
    if kind in ("case", "project"):
        store.trash_members(record, data["cases"], whole=kind == "project", restore=restore)
    if data.get("shared"):
        folder = checked(store.root, data["shared"])
        names = run_names(folder)
        if restore:
            names[data["mode"]] = data["name"]
        else:
            names.pop(data["mode"], None)
        atomic_json(folder / NAMES, names)


def paths(root, folder, data, restoring=False):
    if data["kind"] == "unused" and restoring:
        return [(checked(root, "Recovered - " + folder.name), checked(folder, data["items"][0]["item"]))]
    return [(checked(root, row["path"]), checked(folder, row["item"])) for row in data["items"]]


def rollback(store, folder, data, restoring):
    for original, packed in reversed(paths(store.root, folder, data, restoring)):
        source, target = (original, packed) if restoring else (packed, original)
        if source.exists():
            move(source, target)
        elif not target.exists():
            reject("Missing data during recovery. Check " + folder.name)
    metadata(store, data, not restoring)


def finish(folder):
    # Only our manifest and an empty wrapper may be removed.
    (folder / MANIFEST).unlink()
    if not any(folder.iterdir()):
        folder.rmdir()


def recover(store):
    journal = checked(store.root, "workspace/trash-pending.json")
    if journal.exists():
        entry = read_case_config(journal)
        name = entry["folder"]
        if not name.startswith("Thego - ") or Path(name).name != name:
            reject("Invalid pending Trash operation.")
        folder = checked(store.root, name)
        if folder.exists():
            data = read_package(store.root, folder)
            rollback(store, folder, data, entry["restoring"])
            journal.unlink()
            if not entry["restoring"]:
                finish(folder)
        else:
            journal.unlink()


def transact(store, folder, data, restoring):
    journal = checked(store.root, "workspace/trash-pending.json")
    pairs = paths(store.root, folder, data, restoring)
    invalidate(store.root, (data["project"] or {}).get("id"))
    atomic_json(journal, {"folder": folder.name, "restoring": restoring})
    try:
        for original, packed in pairs:
            if restoring:
                move(packed, original)
            else:
                move(original, packed)
        metadata(store, data, restoring)
        if not restoring:
            native_move(folder)
    except UnconfirmedMove:
        journal.unlink()
        raise
    except Exception:
        try:
            rollback(store, folder, data, restoring)
            journal.unlink()
            if not restoring:
                finish(folder)
        except Exception as exc:
            log.exception("Trash recovery incomplete")
            raise HTTPException(409, "Recovery pending in the visible data folder " + folder.name) from exc
        raise
    journal.unlink()
    if restoring:
        finish(folder)


def send(store, data):
    label = "".join(c if c.isalnum() or c in " -_." else "-" for c in data["label"]).strip()
    name = "Thego - " + label.encode()[:135].decode(errors="ignore") + datetime.now().strftime(" - %Y%m%d-%H%M%S - ")
    folder = store.root / (name + secrets.token_hex(4))
    stamp = signature(store.root, data, create=True)
    folder.mkdir(mode=0o700)
    atomic_json(folder / MANIFEST, {**data, "signature": stamp})
    transact(store, folder, data, False)
    return folder.name
