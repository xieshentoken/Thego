"""Request an offline data-volume copy. A running service never changes its data root."""
import json
import logging
import os
from pathlib import Path

from .projects import _write
from .storage_root import APP, MARKER, PIN, activate, data_root, migrate

REQUEST = Path(".command-state/storage-copy.json")


def destination(source, value, app):
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts or not path.parent.is_dir()
            or os.path.lexists(path) or any(ord(c)<32 for c in value)):
        raise ValueError("Use an absolute path to a new folder on an available volume.")
    target = path.resolve()
    if target.is_relative_to(app) or target.is_relative_to(source):
        raise ValueError("Choose a directory outside the application and the existing data.")
    return target


def schedule(root, value, app=APP):
    if os.getenv("THEGO_DATA_ROOT") or not (app / PIN).exists() or data_root(app) != root:
        raise ValueError("This instance uses a manual data root. Use the offline copy command.")
    path = app / REQUEST
    if not value:
        path.unlink(missing_ok=True)
        return {}
    target = destination(root, value, app)
    _write(path, {"from": json.loads((root / MARKER).read_text())["id"], "to": str(target)})
    return {"to":str(target)}


def apply(app=APP):
    root = data_root(app)
    path = app / REQUEST
    request = json.loads(path.read_text())
    if request["from"] != json.loads((root / MARKER).read_text())["id"]:
        raise ValueError("Data selection changed. Copy cancelled.")
    target = destination(root, request["to"], app)
    if os.getenv("THEGO_DATA_ROOT"):
        raise ValueError("An environment override is active.")
    migrate(root,target)
    activate(app,target)
    path.unlink()


if __name__ == "__main__":
    try:
        apply()
    except Exception:
        logging.exception("Data copy did not finish. Check the selected volume and retry from Storage.")
        # Keep the old pin on a failed copy and do not resubmit a partial transfer on restart.
        if (APP / REQUEST).is_file():
            (APP / REQUEST).replace(APP / REQUEST.with_suffix(".failed"))
