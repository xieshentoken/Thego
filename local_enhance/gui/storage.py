"""Project storage API and offline maintenance entry point."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, StrictBool, Field

from .cases import require_workbench_origin
from . import storage_catalog as catalog
from . import project_archive as portable
from . import retention, storage_location
from .projects import CASE_LOCK, ProjectStore, _write
from .run_history import list_runs
from .storage_root import MARKER, file_hash

class Location(BaseModel):
    path: str = Field(max_length=2048)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    automatic: StrictBool
    keep_workspace: StrictBool


def details(root, pid, force=False):
    info = catalog.index(root, pid, force)
    seal = catalog.project_folder(root, pid) / portable.SEAL
    info["archive"] = json.loads(seal.read_text()) if seal.is_file() else None
    info["runs"] = []
    for r in list_runs(root):
        if r.get("project_id") != pid:
            continue
        p = root / r["path"]
        work = p.parent
        checkpoint = r.get("kind") == "checkpoint"
        tool = "OpenFOAM" if checkpoint else "Thego"
        receipt = work / "tools.json"
        recorded = json.loads(receipt.read_text()) if receipt.is_file() and not receipt.is_symlink() else {}
        cloud = (work / "colab-return.json").is_file()
        transfer = None
        if checkpoint:
            transfer = "Retained"
            manifest = work / "transfer-v1/manifest.json"
            if r["accepted"] and not r["reference_only"] and manifest.is_file():
                transfer = "Packaged"
        info["runs"].append(dict(case=r["case"], stage=r.get("stage",r.get("mode")),
            tool=recorded.get("tool",tool), version=recorded.get("version","Unknown"),
            location=recorded.get("location","Colab" if cloud else "Unknown"),
            source=r["path"], transfer=transfer, peak=r.get("T_max"), accepted=r.get("accepted")))
    return info


def maintain(root, project_id=None):
    if not (root / MARKER).is_file():
        raise ValueError("An initialized data volume is required.")
    store = ProjectStore(root)
    policy = retention.settings(root)
    jobs = list_runs(root)
    report = dict(retired_bytes=0, transfers=0, deferred=[], cloned=0, uploads=0, projects={})
    for item in store.list():
        pid = item["id"]
        if project_id and pid != project_id:
            continue
        if (catalog.project_folder(root, pid) / portable.SEAL).is_file():
            continue
        for row in jobs:
            if (row.get("project_id") != pid or row.get("kind") != "checkpoint"
                    or not row["accepted"] or row["reference_only"]):
                continue
            try:
                size = retention.compact(root, row, keep=policy["keep_workspace"])
                report["transfers"] += 1
                report["retired_bytes"] += size
            except (OSError, ValueError, HTTPException, RuntimeError, KeyError, TypeError, BadZipFile) as exc:
                report["deferred"].append({"path": row["path"], "error": str(exc)})
        report["cloned"] += retention.share_inputs(root, [store.folder(c) for c in item["cases"]])
        report["projects"][pid] = catalog.refresh(root, pid)
    for path in root.glob(".colab-state/*/job.json"):
        if path.resolve() != path:
            continue
        job = json.loads(path.read_text())
        if job.get("project_id") in report["projects"]:
            report["uploads"] += retention.retire_upload(root, path.parent, job)
    return report


@contextmanager
def operation(request):
    require_workbench_origin(request)
    try:
        yield
    except (ValueError, OSError, KeyError, TypeError, BadZipFile, RuntimeError, AttributeError, EOFError) as exc:
        raise HTTPException(422, f"Storage operation failed. {exc}") from exc


def router(get_root, run_lock, protect, control=None):
    api = APIRouter(prefix="/api/storage")

    if control:
        control.routes(api, get_root, run_lock, operation)

    def idle(root, pid):
        store = ProjectStore(root)
        store.project(pid)
        for folder, owner in store.catalog():
            if owner == pid:
                protect(folder.name, folder)

    @api.get("")
    def overview(request: Request):
        with operation(request), CASE_LOCK:
            root = get_root()
            pending = catalog.APP / storage_location.REQUEST
            return {"path":str(root),"available":shutil.disk_usage(root).free,
                    "pending":json.loads(pending.read_text())["to"] if pending.is_file() else None,
                    "failed":pending.with_suffix(".failed").exists(),
                    "managed":(root/MARKER).is_file(),"settings":retention.settings(root),
                    "projects":[{"id":r["id"],"name":r["name"]} for r in ProjectStore(root).list()]}

    @api.put("/location")
    def location(payload: Location, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            if (request.url.hostname not in ("127.0.0.1","localhost","::1")
                    or request.headers.get("origin") != str(request.base_url).rstrip("/")):
                raise HTTPException(403, "Select a location from the local workbench.")
            reply = storage_location.schedule(get_root(),payload.path)
            (catalog.APP / storage_location.REQUEST.with_suffix(".failed")).unlink(missing_ok=True)
            return reply

    @api.put("/settings")
    def settings(payload: Policy, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            _write(get_root() / "storage-settings.json", payload.model_dump())
            return payload

    @api.post("/import")
    def upload(file: UploadFile, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            return portable.import_archive(get_root(), file.file)

    @api.get("/{pid}")
    def show(pid: str, request: Request, refresh: bool=False):
        with operation(request), CASE_LOCK:
            return details(get_root(),pid,refresh)

    @api.get("/{pid}/download")
    def download(pid: str, request: Request, path: str):
        with operation(request), CASE_LOCK:
            root = get_root()
            home = catalog.project_folder(root,pid)
            item = next((x for x in catalog.index(root,pid)["artifacts"] if x["path"]==path),None)
            p = home / path
            if (not item or not p.is_relative_to(home) or p.resolve()!=p or not p.is_file()
                    or file_hash(p)!=item["sha256"]):
                raise HTTPException(409, "File missing or changed. Refresh the project index.")
            name = p.name
            if p.name == "source.step" and (p.parent / "step.json").is_file():
                name = Path(json.loads((p.parent / "step.json").read_text()).get("filename") or name).name
            elif p.name == "original":
                name = Path(json.loads((p.parent / "source.json").read_text())["filename"]).name
            return FileResponse(p, filename=name,media_type="application/octet-stream")

    @api.get("/{pid}/archive")
    def snapshot(pid: str, request: Request):
        with operation(request), CASE_LOCK:
            path = portable.archive_file(get_root(),pid)
            return FileResponse(path,filename=path.name,media_type="application/zip")

    @api.post("/{pid}/archive")
    def archive(pid: str, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            root = get_root()
            idle(root,pid)
            return portable.archive(root,pid)

    @api.post("/{pid}/restore")
    def restore(pid: str, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            root = get_root()
            idle(root,pid)
            portable.restore(root,pid)
            return {"state":"Reanalysis"}

    @api.post("/{pid}/prepare")
    def prepare(pid: str, request: Request):
        with operation(request), run_lock, CASE_LOCK:
            root = get_root()
            idle(root,pid)
            portable.require_active(root,pid)
            return maintain(root,pid)
    return api


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prepare an offline data volume for Reanalysis.")
    parser.add_argument("root",type=Path)
    opts = parser.parse_args()
    if (catalog.APP / ".command-state/server.pid").exists():
        parser.error("Stop the managed server first.")
    print(json.dumps(maintain(opts.root.resolve(strict=True)),indent=2))
