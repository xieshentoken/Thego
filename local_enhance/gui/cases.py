"""Case catalog, display names and recoverable deletion."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Annotated, Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StringConstraints

from optimizer.config import ConfigError, load_config

from .projects import CASE_LOCK, ProjectStore


def case_config_path(root: Path, case: str) -> Path:
    return ProjectStore(root).folder(case) / "config.json"


def read_case_config(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "Case not found.") from exc
    except ValueError as exc:
        raise HTTPException(422, "The case configuration is not valid JSON.") from exc
    if not isinstance(raw, dict):
        raise HTTPException(422, "The case configuration must be a JSON object.")
    return raw


def case_display_name(raw: dict, case: str) -> str:
    name = raw.get("name")
    return name if isinstance(name, str) and name.strip() else case


def atomic_json(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fh:
        temp = Path(fh.name)
        try:
            json.dump(value, fh, indent=2, allow_nan=False)
            fh.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def move_to_case_trash(root: Path, case: str) -> None:
    ProjectStore(root).trash_case(case)


def require_workbench_origin(request: Request) -> None:
    if request.headers.get("origin") not in (None, str(request.base_url).rstrip("/")):
        raise HTTPException(403, "This action must come from the workbench origin.")


class RenameCase(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


def create_case_router(root: Callable[[], Path], remove: Callable[[str], None]) -> APIRouter:
    router = APIRouter(prefix="/api/cases")

    @router.get("")
    def list_cases() -> list[dict]:
        out = []
        with CASE_LOCK:
            for folder, project_id in ProjectStore(root()).catalog():
                case = folder.name
                try:
                    raw = read_case_config(folder / "config.json")
                except (HTTPException, OSError):
                    continue
                out.append({"case": case, "name": case_display_name(raw, case), "project_id": project_id,
                            "comment": raw.get("_comment", "")})
        return out

    @router.get("/{case}")
    def get_case(case: str) -> dict:
        with CASE_LOCK:
            raw = read_case_config(case_config_path(root(), case))
            raw["name"] = case_display_name(raw, case)
            try:
                return {**load_config(None, raw, for_history=True).raw, "project_id": ProjectStore(root()).owner(case)}
            except (ConfigError, ValueError, TypeError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc

    @router.patch("/{case}")
    def rename_case(case: str, body: RenameCase, request: Request) -> dict:
        require_workbench_origin(request)
        if any(ord(char) < 32 or ord(char) == 127 for char in body.name):
            raise HTTPException(422, "Use a single-line case name.")
        with CASE_LOCK:
            ProjectStore(root()).writable_case(case)
            path = case_config_path(root(), case)
            raw = read_case_config(path)
            raw["name"] = body.name
            try:
                atomic_json(path, raw)
            except OSError as exc:
                raise HTTPException(409, "Could not save the case name.") from exc
        return {"case": case, "name": body.name}

    @router.delete("/{case}")
    def delete_case(case: str, request: Request) -> dict:
        require_workbench_origin(request)
        remove(case)
        return {"case": case}

    return router
