"""Store project membership and verify compatibility paths for archived cases."""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

MANIFEST = ".project.json"
TRANSACTION = ".transaction.json"
CASE_LOCK = threading.RLock()
IDENTIFIER = re.compile(r"[0-9a-f]{32}")


def _present(path: Path) -> bool:
    return os.path.lexists(path)


def _directory(path: Path) -> bool:
    return not path.is_symlink() and path.is_dir()


def _case_id(case: str) -> bool:
    return (isinstance(case, str) and bool(case) and not case.startswith(".") and
            not any(char in case for char in ("/", "\\", "\x00")))


def _name(value: str) -> str:
    name = unicodedata.normalize("NFC", value.strip())
    forbidden = '\\/:*?"<>|'
    if (not name or len(name) > 120 or len(name.encode()) > 240 or name.startswith(".") or name.endswith(".")
            or any(ord(char) < 32 or ord(char) == 127 or char in forbidden for char in name)
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".")[0], re.IGNORECASE)):
        raise HTTPException(422, "Enter a valid project folder name of up to 120 characters.")
    return name


def _read(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("not a plain file")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("not an object")
        return value
    except (OSError, ValueError) as exc:
        raise HTTPException(409, f"Cannot read project data from {path.name}.") from exc


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(value, output, indent=2, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            _sync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _public(record: dict) -> dict:
    return {"id": record["id"], "name": record["name"]}


class ProjectStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.projects = self.root / "projects"
        self.cases = self.root / "cases"
        self.journal = self.projects / TRANSACTION

    def _catalog(self) -> dict[str, dict]:
        if not _present(self.projects):
            return {}
        if not _directory(self.projects):
            raise HTTPException(409, "The project catalog must be a directory.")
        records = {}
        seen_cases = set()
        seen_names = set()
        for folder in sorted(self.projects.iterdir()):
            manifest = folder / MANIFEST
            if folder.name.startswith(".") or not _directory(folder) or not _present(manifest):
                continue
            record = _read(manifest)
            name = record.get("name")
            project_id = record.get("id")
            cases = record.get("cases")
            if (not isinstance(name, str) or _name(name) != name or
                    unicodedata.normalize("NFC", folder.name) != name or
                    not isinstance(project_id, str) or not IDENTIFIER.fullmatch(project_id) or
                    not isinstance(cases, list) or not all(_case_id(case) for case in cases) or
                    len(set(cases)) != len(cases) or project_id in records or seen_cases.intersection(cases) or
                    name.casefold() in seen_names or not _directory(folder / "cases")):
                raise HTTPException(409, f"Invalid project metadata for {folder.name}.")
            records[project_id] = record
            seen_cases.update(cases)
            seen_names.add(name.casefold())
        return records

    def _records(self) -> dict[str, dict]:
        if _present(self.journal):
            raise HTTPException(409, "Project storage has a pending transaction. Recover it before continuing.")
        return self._catalog()

    @staticmethod
    def _get(records: dict, project_id: str) -> dict:
        if project_id not in records:
            raise HTTPException(404, "Project not found.")
        return records[project_id]

    def list(self) -> list[dict]:
        with CASE_LOCK:
            return list(self._records().values())

    def project(self, project_id: str) -> dict:
        with CASE_LOCK:
            return _public(self._get(self._records(), project_id))

    def writable(self, project_id):
        if project_id:
            info = self.project(project_id)
            if (self.projects / info["name"] / ".archive.json").exists():
                raise HTTPException(409, "Restore the project in Storage before changing its thermal data.")

    def writable_case(self, case):
        self.writable(self.owner(case))

    def _target(self, name: str, case: str) -> Path:
        return self.projects / name / "cases" / case

    def _link(self, name: str, case: str) -> str:
        return os.path.relpath(self._target(name, case), self.cases)

    def _member(self, case: str, records: dict) -> tuple[Path, str | None]:
        if not _case_id(case) or not _directory(self.cases):
            raise HTTPException(404, "Case not found.")
        path = self.cases / case
        config = path / "config.json"
        record = next((entry for entry in records.values() if case in entry["cases"]), None)
        if record:
            target = self._target(record["name"], case)
            if (not path.is_symlink() or os.readlink(path) != self._link(record["name"], case) or
                    not _directory(target)):
                raise HTTPException(404, "Case not found.")
        elif not _directory(path):
            raise HTTPException(404, "Case not found.")
        if config.is_symlink() or not config.is_file():
            raise HTTPException(404, "Case not found.")
        return path, record["id"] if record else None

    def folder(self, case: str) -> Path:
        with CASE_LOCK:
            return self._member(case, self._records())[0]

    def owner(self, case: str) -> str | None:
        with CASE_LOCK:
            return self._member(case, self._records())[1]

    def catalog(self) -> list[tuple[Path, str | None]]:
        with CASE_LOCK:
            records = self._records()
            if not _directory(self.cases):
                return []
            members = []
            for path in sorted(self.cases.iterdir()):
                try:
                    members.append(self._member(path.name, records))
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
            return members

    @contextmanager
    def _file_lock(self, access: int):
        self.projects.mkdir(exist_ok=True)
        if not _directory(self.projects):
            raise HTTPException(409, "The project catalog must be a directory.")
        fd = os.open(self.projects / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise HTTPException(409, "Invalid project storage lock.")
            try:
                fcntl.flock(lock, access | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HTTPException(409, "Project storage is in use by another process.") from exc
            yield

    @contextmanager
    def _edit(self):
        with CASE_LOCK:
            try:
                with self._file_lock(fcntl.LOCK_EX):
                    self._recover()
                    yield
            except OSError as exc:
                raise HTTPException(409, "The project files could not be updated. Recover pending changes and retry.") from exc

    def migration_lock(self):
        """Exclude CLI jobs and project edits for the duration of a data copy."""
        return self._file_lock(fcntl.LOCK_EX)

    @contextmanager
    def cli_case(self, case: str):
        with self._file_lock(fcntl.LOCK_SH):
            self.writable_case(case)
            yield self.folder(case) / "config.json"

    def _available(self, name: str, *, previous: str | None = None) -> None:
        for folder in self.projects.iterdir():
            entry = unicodedata.normalize("NFC", folder.name)
            if entry != previous and entry.casefold() == name.casefold():
                raise HTTPException(409, "A project or directory with that name already exists.")

    def create(self, value: str) -> dict:
        name = _name(value)
        with self._edit():
            self._available(name)
            record = {"id": uuid.uuid4().hex, "name": name, "cases": []}
            with tempfile.TemporaryDirectory(prefix=".project-", dir=self.projects) as temp:
                staging = Path(temp)
                (staging / "cases").mkdir()
                _write(staging / MANIFEST, record)
                self._move(staging, self.projects / name)
            return _public(record)

    def remove_empty(self, project_id: str) -> None:
        with self._edit():
            record = self._get(self._catalog(), project_id)
            folder = self.projects / record["name"]
            if record["cases"] or any((folder / "cases").iterdir()) or {p.name for p in folder.iterdir()} != {"cases", MANIFEST}:
                raise HTTPException(409, "The project directory is not empty.")
            with tempfile.TemporaryDirectory(prefix=".empty-", dir=self.projects) as temp:
                removed = Path(temp) / "project"
                self._move(folder, removed)

    def rename(self, project_id: str, value: str) -> dict:
        name = _name(value)
        with self._edit():
            record = self._get(self._catalog(), project_id)
            self.writable(project_id)
            old = record["name"]
            if old != name:
                self._available(name, previous=old)
                for case in record["cases"]:
                    self._member(case, {project_id: record})
                self._commit({"op": "rename", "id": project_id, "old": old, "name": name, "token": uuid.uuid4().hex})
            return {"id": project_id, "name": name}

    def assign(self, case: str, project_id: str) -> dict:
        with self._edit():
            records = self._catalog()
            self.writable(project_id)
            record = self._get(records, project_id)
            _, owner = self._member(case, records)
            if owner != project_id:
                if owner is not None:
                    raise HTTPException(409, "This case already belongs to another project.")
                if _present(self._target(record["name"], case)):
                    raise HTTPException(409, "The project already contains a directory with this case ID.")
                self._commit({"op": "assign", "id": project_id, "name": record["name"], "case": case})
            return {"case": case, "project_id": project_id}

    def unassign(self, case: str, expected_project_id: str) -> dict:
        with self._edit():
            records = self._catalog()
            self.writable(expected_project_id)
            record = self._get(records, expected_project_id)
            _, owner = self._member(case, records)
            if owner is not None:
                if owner != expected_project_id:
                    raise HTTPException(409, "This case belongs to another project.")
                self._commit({"op": "unassign", "id": owner, "name": record["name"], "case": case})
            return {"case": case, "project_id": None}

    def publish(self, staging: Path, case: str, project_id: str | None = None) -> None:
        if not _case_id(case):
            raise HTTPException(422, "Invalid case ID.")
        with CASE_LOCK:
            try:
                self.cases.mkdir(exist_ok=True)
                if not _directory(self.cases) or _present(self.cases / case):
                    raise HTTPException(409, "The case catalog cannot accept this case ID.")
                if project_id is None:
                    self._records()
                    self._move(staging, self.cases / case)
                    return
                with self._edit():
                    self.writable(project_id)
                    record = self._get(self._catalog(), project_id)
                    if not _directory(self.cases) or _present(self.cases / case):
                        raise HTTPException(409, "The case catalog cannot accept this case ID.")
                    if _present(self._target(record["name"], case)):
                        raise HTTPException(409, "The project already contains a directory with this case ID.")
                    token = uuid.uuid4().hex
                    incoming = self.projects / f".incoming-{token}"
                    self._move(staging, incoming)
                    try:
                        self._commit({"op": "publish", "id": project_id, "name": record["name"], "case": case, "token": token})
                    except (HTTPException, OSError):
                        if not _present(self.journal) and _directory(incoming):
                            incoming.rename(staging)
                        raise
            except OSError as exc:
                raise HTTPException(409, "Could not publish the imported case.") from exc

    def trash_lock(self):
        """Serialize file moves with project edits and CLI computations."""
        return self._edit()

    def trash_members(self, record, cases, *, whole, restore):
        """Update generated aliases and membership while holding trash_lock."""
        if not record:
            return
        name = record["name"]
        if not whole:
            path = self.projects / name / MANIFEST
            current = _read(path)
            if current["id"] != record["id"]:
                raise HTTPException(409, "The original project changed.")
            updated = [key for key in current["cases"] if key not in cases]
            if restore:
                for key in cases:
                    updated.insert(record["cases"].index(key), key)
            if updated != current["cases"]:
                _write(path, {**current, "cases": updated})
        for key in cases:
            if restore:
                self._alias(key, name)
            else:
                self._remove_alias(key, name)

    @staticmethod
    def _move(source: Path, dest: Path) -> None:
        if _present(source) or not _directory(dest):
            if not _directory(source) or _present(dest):
                raise HTTPException(409, f"Cannot safely move {source.name} to {dest.name}.")
            source.rename(dest)
        _sync_dir(dest.parent)
        if source.parent != dest.parent:
            _sync_dir(source.parent)

    def _alias(self, case: str, name: str, previous: str | None = None, token: str | None = None) -> None:
        path = self.cases / case
        target = self._link(name, case)
        if not _present(path):
            path.symlink_to(target, target_is_directory=True)
        elif not path.is_symlink() or os.readlink(path) != target:
            if previous is None or not path.is_symlink() or os.readlink(path) != self._link(previous, case):
                raise HTTPException(409, f"Unexpected case alias for {case}.")
            # The pending rename owns this staging link. Recovery reuses it
            # if the process ended between creating and replacing the link.
            temporary = self.cases / f".link-{token}"
            if not _present(temporary):
                temporary.symlink_to(target, target_is_directory=True)
            elif not temporary.is_symlink() or os.readlink(temporary) != target:
                raise HTTPException(409, f"Unexpected staging link for {case}.")
            temporary.replace(path)
        _sync_dir(self.cases)

    def _remove_alias(self, case: str, name: str) -> None:
        path = self.cases / case
        if path.is_symlink() and os.readlink(path) == self._link(name, case):
            path.unlink()
            _sync_dir(self.cases)

    def _commit(self, data: dict) -> None:
        _write(self.journal, data)
        self._recover()

    def recover(self) -> None:
        with CASE_LOCK:
            if _present(self.journal):
                with self._edit():
                    pass

    def _recover(self) -> None:
        if not _present(self.journal):
            return
        data = _read(self.journal)
        op, name, case, token = (data.get(key) for key in ("op", "name", "case", "token"))
        project_id = data.get("id")
        if (not isinstance(name, str) or _name(name) != name or
                not isinstance(project_id, str) or not IDENTIFIER.fullmatch(project_id) or
                (op != "rename" and (not _directory(self.cases) or not _case_id(case))) or
                (op in ("rename", "trash", "publish") and (not isinstance(token, str) or not IDENTIFIER.fullmatch(token)))):
            raise HTTPException(409, "Invalid pending project transaction.")
        if op == "rename":
            self._recover_rename(data, name, token)
        else:
            self._recover_case(data, op, name, case, token)
        self.journal.unlink()
        _sync_dir(self.projects)

    def _recover_rename(self, data: dict, name: str, token: str) -> None:
        old = data.get("old")
        if not isinstance(old, str) or _name(old) != old or old == name:
            raise HTTPException(409, "Invalid previous project name.")
        source, target = self.projects / old, self.projects / name
        staging = self.projects / f".rename-{token}"
        # A temporary name keeps case-only renames portable across case-insensitive APFS.
        actual = {unicodedata.normalize("NFC", path.name) for path in self.projects.iterdir()}
        location = source if old in actual else staging if staging.name in actual else target
        if not _directory(location) or not _directory(location / "cases"):
            raise HTTPException(409, "The pending project's directory is missing.")
        record = _read(location / MANIFEST)
        if (record.get("id") != data.get("id") or record.get("name") not in (old, name) or
                not isinstance(record.get("cases"), list) or not all(_case_id(case) for case in record["cases"])):
            raise HTTPException(409, "The pending project's identity changed.")
        if record["cases"] and not _directory(self.cases):
            raise HTTPException(409, "The case catalog must be a directory.")
        if location == source:
            self._move(source, staging)
            location = staging
        if location == staging:
            self._move(staging, target)
        for case in record["cases"]:
            if not _directory(target / "cases" / case):
                raise HTTPException(409, f"Missing archived case {case}.")
            self._alias(case, name, previous=old, token=token)
        if record["name"] != name:
            _write(target / MANIFEST, {**record, "name": name})

    def _recover_case(self, data: dict, op: str, name: str, case: str, token: str | None) -> None:
        folder = self.projects / name
        if not _directory(folder) or not _directory(folder / "cases"):
            raise HTTPException(409, "The pending project is missing.")
        record = self._get(self._catalog(), data.get("id"))
        if record["name"] != name:
            raise HTTPException(409, "The pending project's identity changed.")
        alias, target = self.cases / case, self._target(name, case)
        cases = record["cases"]
        if op in ("assign", "publish"):
            source = alias if op == "assign" else self.projects / f".incoming-{token}"
            if op != "assign" or not alias.is_symlink():
                self._move(source, target)
            elif not _directory(target):
                raise HTTPException(409, "The pending case's directory is missing.")
            self._alias(case, name)
            updated = sorted(set(cases) | {case})
        elif op in ("unassign", "trash"):
            trash = self.root / ".case-trash"
            if op == "trash" and not _directory(trash):
                raise HTTPException(409, "The case trash is missing.")
            if alias.is_symlink() and os.readlink(alias) != self._link(name, case):
                raise HTTPException(409, f"Unexpected case alias for {case}.")
            self._remove_alias(case, name)
            self._move(target, alias if op == "unassign" else trash / f"{case}--{token}")
            updated = [member for member in cases if member != case]
        else:
            raise HTTPException(409, "Unknown pending project transaction.")
        if cases != updated:
            _write(folder / MANIFEST, {**record, "cases": updated})


class ProjectName(BaseModel):
    name: str


class ProjectCase(BaseModel):
    case: str


def create_project_router(root: Callable[[], Path], rename, assign) -> APIRouter:
    from .cases import require_workbench_origin

    router = APIRouter(prefix="/api/projects")

    @router.get("")
    def list_projects():
        return [_public(record) for record in ProjectStore(root()).list()]

    @router.post("", status_code=201)
    def create_project(body: ProjectName, request: Request):
        require_workbench_origin(request)
        return ProjectStore(root()).create(body.name)

    @router.patch("/{project_id}")
    def rename_project(project_id: str, body: ProjectName, request: Request):
        require_workbench_origin(request)
        return rename(project_id, body.name)

    @router.post("/{project_id}/cases")
    def assign_case(project_id: str, body: ProjectCase, request: Request):
        require_workbench_origin(request)
        return assign(body.case, project_id)

    return router
