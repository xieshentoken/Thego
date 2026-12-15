"""Local upload, persistence, and presentation of STEP-backed cases."""
from __future__ import annotations

import hashlib
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np
from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from optimizer.cad_mesh import (METADATA, SOURCE, CadMesh, entity_interfaces, read_metadata, run_worker,
                                surface_payload, tetrahedron_faces)
from optimizer.cad_setup import (CadSetup, cad_cell_zones, cad_setup, composite, material_defaults,
                                 readiness_issues, required_material_fields, resolved_materials)
from optimizer.config import Config, ConfigError, load_config, new_case_optimization
from optimizer.materials import MaterialPrecheckError
from optimizer.voxel_map import rve_report
from plugin.thermal_registry.profile_store import ProfileStore

from .cases import CASE_LOCK, atomic_json, case_config_path, case_display_name, read_case_config

from .projects import ProjectStore

MAX_STEP_BYTES = 64 * 1024 * 1024


def case_folder(root: Path, case: str) -> Path:
    if not re.fullmatch(r"step_[0-9a-f]{12}", case):
        raise HTTPException(404, "STEP case not found")
    folder = case_config_path(root, case).parent
    if (folder / SOURCE).is_symlink() or not (folder / SOURCE).is_file():
        raise HTTPException(404, "STEP case not found")
    return folder


def store_step(upload: UploadFile, target: Path) -> str:
    fingerprint = hashlib.sha256()
    size = 0
    with target.open("xb") as fh:
        while chunk := upload.file.read(1024 * 1024):
            if size == 0 and not chunk.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"ISO-10303-21;"):
                raise HTTPException(422, "Select an ISO 10303 STEP file.")
            size += len(chunk)
            if size > MAX_STEP_BYTES:
                raise HTTPException(413, "STEP files are limited to 64 MiB.")
            fingerprint.update(chunk)
            fh.write(chunk)
    if not size:
        raise HTTPException(422, "The STEP file is empty.")
    return fingerprint.hexdigest()


def create_cad_router(root: Callable[[], Path]) -> APIRouter:
    router = APIRouter(prefix="/api/cad")

    @router.post("/import", status_code=201)
    def import_case(file: UploadFile, request: Request, project_id: str | None = Form(None)) -> dict:
        if request.headers.get("origin") not in (None, str(request.base_url).rstrip("/")):
            raise HTTPException(403, "STEP files must be imported from the workbench origin.")
        name = Path(file.filename or "model.step").name
        if Path(name).suffix.lower() not in (".step", ".stp"):
            raise HTTPException(422, "Choose a .step or .stp file.")
        if file.size is not None and file.size > MAX_STEP_BYTES:
            raise HTTPException(413, "STEP files are limited to 64 MiB.")
        case = f"step_{uuid.uuid4().hex[:12]}"
        store = ProjectStore(root())
        if project_id is not None:
            store.project(project_id)
        with tempfile.TemporaryDirectory(prefix=".step-", dir=store.root) as staging:
            folder = Path(staging)
            digest = store_step(file, folder / SOURCE)
            try:
                run_worker("inspect", folder / SOURCE, folder)
                metadata = read_metadata(folder)
            except ConfigError as exc:
                raise HTTPException(422, str(exc)) from exc
            metadata.update({"filename": name, "sha256": digest})
            atomic_json(folder / METADATA, metadata)
            optimization = new_case_optimization()
            config = {
                "name": Path(name).stem,
                "exterior": {"model": "uniform"},
                "optimization": optimization,
                "cad": {
                    "mesh_size_mm": metadata["suggested_size_mm"],
                    "parts": {str(solid["id"]): {"role": None, "material": {}} for solid in metadata["solids"]},
                },
            }
            atomic_json(folder / "config.json", config)
            store.publish(folder, case, project_id)
        return {"case": case, "project_id": project_id, **metadata}

    @router.get("/{case}/metadata")
    def metadata(case: str) -> dict:
        folder = case_folder(root(), case)
        try:
            defaults = material_defaults(load_config(folder / "config.json", for_history=True))
        except ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {**read_metadata(folder), "material_defaults": defaults}

    @router.get("/{case}/surface")
    def surface(case: str) -> dict:
        return surface_payload(case_folder(root(), case))

    @router.get("/{case}/source")
    def get_source(case: str) -> FileResponse:
        folder = case_folder(root(), case)
        return FileResponse(folder / SOURCE, media_type="application/step", filename=read_metadata(folder)["filename"])

    @router.put("/{case}/setup")
    def save_setup(case: str, config: dict[str, Any]) -> dict:
        with CASE_LOCK:
            folder = case_folder(root(), case)
            ProjectStore(root()).writable_case(case)
            path = folder / "config.json"
            try:
                cfg = load_config(None, config)
                setup = cad_setup(cfg, read_metadata(folder))
                cfg.raw["cad"] = setup.model_dump(mode="json")
                if cfg["backend"] != "python" or cfg["exterior"]["model"] not in ("uniform", "csv"):
                    raise ConfigError("STEP cases require the Python backend and uniform or CSV exterior data.")
                if isinstance(config.get("_comment"), str):
                    cfg.raw["_comment"] = config["_comment"]
                cfg.raw["name"] = case_display_name(read_case_config(path), case)
                ProfileStore(root()).compact_legacy_assignments(cfg.raw)
                atomic_json(path, cfg.raw)
            except (ConfigError, ValueError, TypeError, KeyError, OverflowError) as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"case": case}

    return router


def setup_for_case(cfg: Config) -> CadSetup:
    if cfg.path is None:
        raise ConfigError("Select the imported STEP case before choosing roles or solving.")
    return cad_setup(cfg, read_metadata(cfg.base_dir))


def preview_setup(cfg: Config, mode: str) -> dict:
    setup = setup_for_case(cfg)
    checks = []
    models = {}
    for tag, material in resolved_materials(setup, cfg).items():
        part = setup.parts[tag]
        if part.role != "heatsink" or required_material_fields(part, cfg) - part.material.keys():
            continue
        model = composite(material, part.composite_model, cfg, part.lfa_table, part.bindings)
        models[str(tag)] = model
        try:
            model.check()
            issue = ""
        except MaterialPrecheckError as exc:
            issue = str(exc).splitlines()[0]
        diameter = model.d_crit
        checks.append({"id": tag, "ok": not issue, "message": issue, "kd_eff": model.kd_eff,
                       "kappa_vmax": float(model.kappa(cfg.v_max)),
                       "d_crit_um": diameter * 1e6 if diameter is not None and np.isfinite(diameter) else None})
    issues = readiness_issues(setup, cfg)
    if any(not check["ok"] for check in checks):
        issues.append("Review the heatsink material checks.")
    rve = rve_report(cfg, mode, models)
    warnings = [f"RVE check: {issue}" for issue in rve["issues"]]
    if rve["policy"] == "error" and warnings:
        issues.append("Resolve the RVE warnings before starting the STEP run.")
    return {"cad": True, "ready": not issues, "issues": issues, "materials": checks,
            "solid_count": len(setup.parts), "cells": None, "design_cells": None,
            "manufacturing": {"n_design": None, "n_voxels": None, "mesh_required": True,
                              "voxel_size_mm": cfg.manufacturing["design_voxel_size_mm"], "rve": rve},
            "analysis": {"type": cfg.analysis["type"], "steps": cfg.time_step_count() if cfg.transient else 0},
            "warnings": warnings}


def cad_grid(mesh: CadMesh, setup: CadSetup, faces=None, owners=None, interfaces=None) -> dict:
    if interfaces is None:
        faces, owners, contacts = tetrahedron_faces(mesh)
        interfaces = entity_interfaces(mesh, contacts)
    return {"kind": "tetra", "points": np.round(mesh.points_mm, 7).tolist(), "cells": mesh.tetrahedra.tolist(),
            "zone": cad_cell_zones(setup, mesh).tolist(), "entity": mesh.entity.tolist(),
            "faces": faces.tolist(), "face_cells": owners.tolist(), "interfaces": interfaces.tolist()}
