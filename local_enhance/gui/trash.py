"""Plan removals from server-owned identities, not caller-supplied filesystem paths."""
from pathlib import Path
import re
import subprocess
import secrets
import time
from collections import OrderedDict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import study_removal
from . import system_trash as system
from .analyzer import studies
from .cases import case_display_name, read_case_config, require_workbench_origin
from .colab_jobs import STATE_DIR, TERMINAL
from .projects import CASE_LOCK, ProjectStore
from .run_history import SUMMARIES, find_run, run_names, run_removal
from .system_trash import checked, digest, inspect_path, reject


class Selection(BaseModel):
    kind: Literal["case", "project", "run", "unused", "study"]
    target: str


class Confirmed(Selection):
    token: str


class Returned(BaseModel):
    token: str


def caches(store, workers):
    base = checked(store.root, STATE_DIR)
    if not base.exists():
        return
    for folder in base.iterdir():
        if not re.fullmatch("[0-9a-f]{32}", folder.name):
            continue
        filename = checked(base, folder.name + "/job.json")
        if not filename.is_file():
            continue
        job = read_case_config(filename)
        identity = job.get("identity") or {}
        key = identity.get("case")
        if (identity.get("job") != folder.name or not isinstance(key, str) or not key
                or key.startswith(".") or Path(key).name != key):
            reject("Invalid Colab job identity. Check " + folder.name)
        worker = workers.get(folder)
        safe = job.get("state") in TERMINAL - {"untracked"} and not (worker and worker.is_alive())
        yield key, folder, safe


def unused(store, workers):
    for base, label in ((".case-trash", "Legacy case"), (".run-trash", "Legacy run")):
        home = checked(store.root, base)
        if home.is_dir():
            for path in home.iterdir():
                if path.is_dir() and not path.is_symlink():
                    yield label + " · " + path.name, path
    known = {key for row in store.list() for key in row["cases"]}
    for case, folder, safe in caches(store, workers):
        alias = store.cases / case
        if safe and case not in known and not alias.exists() and not alias.is_symlink():
            yield "Colab · " + case + " · " + folder.name[:8], folder


def returned(store):
    for folder in store.root.glob("Thego - *"):
        if folder.is_dir() and not folder.is_symlink() and (folder / system.MANIFEST).is_file():
            yield digest(folder.name), folder


def plan(store, kind, target, protect, workers):
    root = store.root
    data = dict(kind=kind, target=target, project=None, cases=[], items=[])

    def add(path, item):
        relative = str(path.relative_to(root))
        data["items"].append(dict(path=relative, item=item, **inspect_path(checked(root, relative))))

    if kind == "unused":
        for label, path in unused(store, workers):
            if digest(str(path.relative_to(root))) == target:
                data["label"] = label
                add(path, "Unused files")
                return data
        reject("This item is no longer unused.")

    if kind == "project":
        pid = store.project(target)["id"]
        record = next(p for p in store.list() if p["id"] == pid)
        keys = record["cases"]
        home = store.projects / record["name"]
        if {p.name for p in (home / "cases").iterdir() if not p.name.startswith(".")} != set(keys):
            reject("Check unregistered case files before removing this project.")
        data["label"] = "Project - " + record["name"]
    else:
        if kind == "study":
            members = studies.resolve(root, target)
            key = members[0]["case"]
        elif kind == "run":
            path = find_run(root, target)
            key = path.relative_to(root).parts[1]
        else:
            key = target
        keys = [key]
        pid = store.owner(key)
        record = next((p for p in store.list() if p["id"] == pid), None)
        name = case_display_name(read_case_config(store.folder(key) / "config.json"), key)
        data["label"] = (record["name"] + " - " if record else "") + name

    store.writable(pid)
    data.update(project=record, cases=keys)
    for key in keys:
        folder = store.folder(key)
        if store.owner(key) != pid:
            reject("The selected case changed projects.")
        protect(key, folder)

    if kind == "study":
        for case, _, safe in caches(store, workers):
            if case == key and not safe:
                reject("Finish or reconcile the Colab job before moving this study.")
        data["label"] += " - Study " + members[0]["study"]
        for item, label in study_removal.review(store, members):
            add(item, label)
        return data
    if kind == "run":
        files, name, shared = run_removal(path)
        data.update(name=name, mode=SUMMARIES[path.name])
        data["label"] += " - " + str(name) + " - " + data["mode"]
        if shared:
            data["shared"] = str(path.parent.resolve().relative_to(root))
        for item in files:
            add(item.resolve(), "Run" if item == path.parent else item.name)
        return data
    if kind == "project":
        add(home, "Project")
        archive = checked(root, "archive/" + pid)
        if archive.exists():
            add(archive, "Snapshots")
    else:
        add(folder.resolve(), "Case")
    for key, cache, safe in caches(store, workers):
        if key in keys:
            if not safe:
                reject("Finish or reconcile the Colab job before moving this case.")
            add(cache, "Colab - " + cache.name)
    return data


def restore(store, token, protect):
    folder = next((p for t, p in returned(store) if t == token), None)
    if not folder:
        reject("Use Put Back in Finder first.")
    data = system.read_package(store.root, folder)
    record = data["project"]
    pid = record["id"] if record else None
    if data["kind"] == "project":
        if any(p["id"] == pid or p["name"].casefold() == record["name"].casefold() for p in store.list()):
            reject("A project already uses this name or ID.")
    elif pid:
        store.writable(pid)
        if store.project(pid)["name"] != record["name"]:
            reject("Restore the original project name first.")
    for key in data["cases"]:
        if data["kind"] in ("run", "study"):
            if store.owner(key) != pid:
                reject("The run belongs to a different project.")
            protect(key, store.folder(key))
            if data["kind"] == "study":
                case = store.folder(key).resolve(strict=True)
                if checked(store.root, data["items"][0]["path"]).parent != case / "cht-workflow":
                    reject("The original study location changed.")
            if data.get("shared") and data["mode"] in run_names(checked(store.root, data["shared"])):
                reject("This run already has a new name.")
        else:
            alias = store.cases / key
            if alias.exists() or alias.is_symlink() or any(key in p["cases"] for p in store.list()):
                reject("A case already uses this identifier.")
    for row, (original, item) in zip(data["items"], system.paths(store.root, folder, data, restoring=True)):
        if original.exists() or not original.parent.is_dir():
            reject("Original location occupied or unavailable. Nothing was overwritten.")
        if inspect_path(item)["fingerprint"] != row["fingerprint"]:
            reject("Returned files changed. Inspect " + row["item"] + " in Finder.")
    system.transact(store, folder, data, True)
    return {"restored": data["label"]}


class Trash:
    def __init__(self, root, lock, protect, workers, evict):
        self.root, self.lock, self.protect, self.workers, self.evict = root, lock, protect, workers, evict
        self.study_reviews = OrderedDict()

    def process(self, kind, target, token=None, *, preview=False):
        store = ProjectStore(self.root())
        with self.lock, store.trash_lock():
            system.recover(store)
            data = plan(store, kind, target, self.protect, self.workers())
            if kind == "study":
                if preview:
                    token = secrets.token_hex(32)
                    self.study_reviews[token] = (digest(data), time.monotonic() + 300)
                    if len(self.study_reviews) > 64:
                        self.study_reviews.popitem(last=False)
                else:
                    approved = self.study_reviews.pop(token, None)
                    if not approved or time.monotonic() > approved[1]:
                        reject("Study review expired. Review the selection again.")
                    token = approved[0]
            if preview:
                return dict(label=data["label"], items=data["items"], cases=data["cases"],
                            token=token if kind == "study" else digest(data))
            if token is not None and token != digest(data):
                reject("The files changed. Review the selection again.")
            name = system.send(store, data)
            jobs = [] if kind == "study" else self.evict(data)
            return {"trash": name, "jobs": jobs, "case": target if kind == "case" else None,
                    "path": target if kind == "run" else None}

    def router(self):
        api = APIRouter(prefix="/api/trash")

        @api.post("/preview")
        def preview(body: Selection, request: Request):
            require_workbench_origin(request)
            return self.process(body.kind, body.target, preview=True)

        @api.post("/move")
        def send(body: Confirmed, request: Request):
            require_workbench_origin(request)
            return self.process(body.kind, body.target, body.token)

        @api.get("/unused")
        def inventory():
            with self.lock, CASE_LOCK:
                store = ProjectStore(self.root())
                return {"unused": [dict(label=name, target=digest(str(path.relative_to(store.root))),
                                        **inspect_path(path)) for name, path in unused(store, self.workers())],
                        "returned": [dict(token=t, label=p.name) for t, p in returned(store)]}

        @api.post("/restore")
        def put_back(body: Returned, request: Request):
            require_workbench_origin(request)
            store = ProjectStore(self.root())
            with self.lock, store.trash_lock():
                system.recover(store)
                return restore(store, body.token, self.protect)

        @api.post("/open")
        def open_trash(request: Request):
            require_workbench_origin(request)
            try:
                subprocess.run(["/usr/bin/open", str(Path.home() / ".Trash")], check=True, timeout=8)
            except (OSError, subprocess.SubprocessError) as exc:
                raise HTTPException(409, "Open Trash from the Dock.") from exc
            return {"opened": True}
        return api
