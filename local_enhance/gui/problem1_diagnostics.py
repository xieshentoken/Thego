"""Read saved Problem 1 diagnostics without evaluating a thermal model."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Annotated, Literal
from zipfile import BadZipFile

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from optimizer.cad_mesh import CadMesh
from optimizer.cht.binding import digest
from optimizer.cht.problem1_diagnostic import DIRECTORY
from optimizer.config import load_config

from .cad_cases import case_folder
from .cases import CASE_LOCK, read_case_config, require_workbench_origin
from .projects import ProjectStore

STUDY_ID = re.compile(r"[0-9a-f]{12}")
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Variant = Literal["copper", "uniform", "candidate"]


class View(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    key: Variant
    label: Annotated[str, Field(min_length=1)]
    source: Annotated[str, Field(min_length=1)]
    peak_K: Annotated[FiniteFloat, Field(gt=0)]
    kind: Literal["fem", "checkpoint"]
    fraction: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None
    path: str | None = None


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    version: Literal[1] | None = None
    case: str
    study: str
    status: Literal["precheck_unmet", "ks_margin", "final_unmet"]
    reason: Annotated[str, Field(min_length=1)]
    temperature_limit_K: Annotated[FiniteFloat, Field(gt=0)]
    peak_K: Annotated[FiniteFloat, Field(gt=0)]
    over_limit_K: Annotated[FiniteFloat, Field(ge=0)]
    baseline_iteration: Annotated[FiniteFloat, Field(ge=0)]
    views: Annotated[list[View], Field(max_length=3)]
    generation: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    mother_sha256: SHA256 | None = None
    original_run: str | None = None


class OpenView(BaseModel):
    variant: Variant


def read_diagnosis(root: Path, case: Path, study_id: str) -> tuple[dict, Path] | None:
    """Return the public record and timestamp source for one study."""
    from .problem1_diagnostic_history import legacy_problem1_diagnostic

    workspace = case / "cht-workflow"
    study = workspace / study_id
    if not STUDY_ID.fullmatch(study_id) or workspace.is_symlink() or study.is_symlink() or not study.is_dir():
        return None
    archive = study / DIRECTORY
    manifest = archive / "manifest.json"
    native = manifest.is_file()
    if archive.is_symlink() or manifest.is_symlink():
        raise HTTPException(422, "The Problem 1 diagnostic archive contains a symbolic link.")
    if native:
        raw = read_case_config(manifest)
    else:
        raw = legacy_problem1_diagnostic(root, case.name, study_id)
        if raw is None:
            return None
    try:
        record = Diagnosis.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(422, "The saved Problem 1 diagnostic is invalid.") from exc
    if (record.case != case.name or record.study != study_id
            or not math.isclose(record.over_limit_K, max(0, record.peak_K - record.temperature_limit_K), abs_tol=1e-6)
            or len({view.key for view in record.views}) != len(record.views)):
        raise HTTPException(422, "The Problem 1 diagnostic does not match this study.")
    if native and (record.version != 1 or not record.generation or not record.mother_sha256
                   or any(view.kind != "fem" for view in record.views)):
        raise HTTPException(422, "The Problem 1 diagnostic has invalid data sources.")
    if record.original_run:
        expected_run = f"cases/{case.name}/results/cht-{study_id}-problem1/summary_problem1.json"
        if record.original_run != expected_run:
            raise HTTPException(422, "The diagnostic refers to another study's optimisation result.")
    value = record.model_dump(exclude_unset=True)
    try:
        json.dumps(value, allow_nan=False)
    except ValueError as exc:
        raise HTTPException(422, "The diagnostic contains invalid numerical values.") from exc
    return value, manifest if native else study / "stages.json"


def diagnosis_for_study(root: Path, case: Path, study_id: str) -> dict | None:
    """Treat an invalid optional diagnostic as unavailable in the stage overview."""
    try:
        entry = read_diagnosis(root, case, study_id)
        return entry[0] if entry else None
    except (HTTPException, OSError, ValueError):
        return None


def diagnostic_runs(root: Path, case: Path, project_id: str | None):
    workspace = case / "cht-workflow"
    if not workspace.is_dir() or workspace.is_symlink():
        return
    for study in workspace.iterdir():
        if not STUDY_ID.fullmatch(study.name):
            continue
        try:
            entry = read_diagnosis(root, case, study.name)
            if entry is None:
                continue
            diagnostic, source = entry
            mtime = source.stat().st_mtime
        except (HTTPException, OSError, ValueError):
            continue
        yield {"kind": "problem1-diagnostic", "case": case.name, "study": study.name,
               "project_id": project_id, "mode": "problem1", "stage": "problem1",
               "path": f"cases/{case.name}/cht-workflow/{study.name}/{DIRECTORY}",
               "name": "Problem 1 · Diagnosis", "mtime": mtime, "T_max": diagnostic["peak_K"], "ok": False,
               "diagnostic_status": diagnostic["status"], "workflow_test": diagnostic.get("workflow_test", False)}


def open_fem_view(case: Path, diagnostic: dict, variant: Variant):
    view = next((view for view in diagnostic["views"] if view["key"] == variant), None)
    if view is None or view["kind"] != "fem":
        raise HTTPException(404, "This diagnostic has no archived Thego field for that view.")
    study = case / "cht-workflow" / diagnostic["study"]
    folder = study / DIRECTORY / diagnostic["generation"]
    mesh_path, fields_path, config_path = study / "mother.npz", folder / f"{variant}.npz", folder / "config.json"
    if folder.is_symlink() or any(path.is_symlink() or not path.is_file()
                                  for path in (mesh_path, fields_path, config_path)):
        raise HTTPException(404, "The diagnostic field, mesh or configuration is unavailable.")
    try:
        if digest(mesh_path) != diagnostic["mother_sha256"]:
            raise HTTPException(409, "The diagnostic field does not match the saved mother mesh.")
        mesh = CadMesh.open(mesh_path)
        config = load_config(None, read_case_config(config_path), for_history=True)
        config.path = case / "config.json"
        with np.load(fields_path, allow_pickle=False) as data:
            temperature = np.asarray(data["T"], dtype=float)
            fraction = np.asarray(data["vd"], dtype=float)
        expected = (len(mesh.tetrahedra),)
        if (temperature.shape != expected or fraction.shape != expected
                or not np.all(np.isfinite(temperature) & (temperature > 0))
                or not np.all(np.isfinite(fraction) & (fraction >= 0) & (fraction <= 1))):
            raise ValueError("Invalid diagnostic field values or cell count.")
    except (BadZipFile, OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
        raise HTTPException(422, "The diagnostic does not contain readable cell fields.") from exc
    return folder, config, mesh, {"T": temperature, "vd_phys": fraction}, view


def create_problem1_diagnostic_router(root, open_view, run_lock):
    router = APIRouter(prefix="/api/cht-diagnostics")

    def load(case_id: str, study_id: str):
        case = case_folder(root(), case_id)
        entry = read_diagnosis(root(), case, study_id)
        if entry is None:
            raise HTTPException(404, "No Problem 1 diagnostic is saved for this study.")
        return case, entry[0]

    @router.get("/{case_id}/{study_id}")
    def diagnostic(case_id: str, study_id: str):
        with CASE_LOCK:
            _, value = load(case_id, study_id)
            return value

    @router.post("/{case_id}/{study_id}/open")
    def open_diagnostic(case_id: str, study_id: str, body: OpenView, request: Request):
        require_workbench_origin(request)
        with run_lock, CASE_LOCK:
            case, value = load(case_id, study_id)
            return open_view(case, ProjectStore(root()).owner(case_id), value, body.variant)

    return router
