"""Reproduce a saved physical STEP design and package selected engineering inputs."""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from typing import Literal
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from optimizer.cad_mesh import SOURCE, read_metadata
from optimizer.config import Config, ConfigError
from optimizer.fv_backend import SolverDivergence
from optimizer.manufacturing_export import write_voxel_distribution
from optimizer.voxel_map import VoxelBackend

from . import thermal_sources
from .cases import require_workbench_origin
from .island_results import IslandChange, file_version, load_study, replay_inputs, supports_islands
from .run_export import filename_component


ExportFormat = Literal["step", "openfoam", "calculix"]
FORMATS = ("step", "openfoam", "calculix")


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formats: list[ExportFormat] = Field(min_length=1, max_length=3)
    change: IslandChange | None = None
    mechanics: dict | None = None
    temperature_source: thermal_sources.ThermalSource | None = None


@dataclass(frozen=True)
class ExportDesign:
    case: Path
    run: Path
    mode: str
    cfg: Config
    summary: dict
    backend: VoxelBackend
    v: np.ndarray
    cell_v: np.ndarray
    fields: dict
    metrics: dict


def engineering_export_formats(job) -> list[str]:
    if supports_islands(job):
        return list(FORMATS)
    return ["calculix"] if thermal_sources.supports_tetra(job) else []


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _replay(job, cfg, paths: list[Path], change: IslandChange | None) -> tuple[ExportDesign, list[dict]]:
    study = load_study(cfg, paths, job.mode)
    v, changes = study.v.copy(), []
    if change is not None:
        v, details = study.design(change.threshold, change.region_id, change.action, change.fraction,
                                  change.edge, change.equal_mass)
        changes = [
            {"voxel_id": int(index), "before": before, "after": after}
            for index, before, after in details["changes"]
        ]
    backend = study.backend
    evaluation = backend.evaluate(v, None, need_grad=False, apply_filter=False)
    volume = float(evaluation.V_dia * 1e9)
    margin = study.limit - (evaluation.T_max if job.mode == "problem1" else volume)
    metrics = {
        "T_max_K": evaluation.T_max,
        "T_KS_K": evaluation.T_ks,
        "mass_g": float(study.voxel_grams(v).sum()),
        "volume_mm3": volume,
        "margin": margin,
        "satisfied": bool(margin >= -study.tolerance),
    }
    summary = json.loads(paths[3].read_text(encoding="utf-8"))
    return ExportDesign(cfg.base_dir, job.out_dir, job.mode, cfg, summary, backend, v,
                        evaluation.fields["vd_phys"], evaluation.fields, metrics), changes


def _write_format(kind: ExportFormat, folder: Path, design: ExportDesign | thermal_sources.ThermalDesign,
                  mechanics: dict | None) -> dict:
    target = folder / kind
    target.mkdir()
    if kind == "step":
        from optimizer.engineering_step import write_step

        return write_step(target, design)
    if kind == "openfoam":
        from optimizer.engineering_foam import write_openfoam

        return write_openfoam(target, design)
    from optimizer.engineering_ccx import write_calculix

    return write_calculix(target / "thermal_stress.inp", design, mechanics)


def _zip_files(folder: Path, members: list[Path]) -> Path:
    target = None
    try:
        with NamedTemporaryFile(prefix="thego-engineering-", suffix=".zip", delete=False) as stream:
            target = Path(stream.name)
            with ZipFile(stream, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
                for member in members:
                    archive.write(member, member.relative_to(folder).as_posix())
    except BaseException:
        if target is not None:
            target.unlink(missing_ok=True)
        raise
    return target


def _tetra_package(inputs, request: ExportRequest):
    if request.formats != ["calculix"] or request.change is not None or request.mechanics is None:
        raise ConfigError("Tetrahedral thermal transfer only supports CalculiX without voxel edits.")
    source = request.temperature_source or "final"
    design = thermal_sources.resolve(inputs, source)
    with TemporaryDirectory(prefix="thego-thermal-") as tmp:
        folder = Path(tmp)
        reference = folder / "reference" / SOURCE
        reference.parent.mkdir()
        shutil.copyfile(inputs.case / SOURCE, reference)
        if _sha256(reference) != inputs.hashes[SOURCE]:
            raise ConfigError("STEP changed during export.")
        receipt = _write_format("calculix", folder, design, request.mechanics)
        backend = design.backend
        cells = np.arange(1, len(design.cell_v) + 1)
        np.savetxt(folder / "material.csv", np.column_stack([cells, backend.mesh.entity, design.cell_v]),
                   delimiter=",", fmt=["%d", "%d", "%.17g"], header="element,entity,diamond_fraction", comments="")
        np.savetxt(folder / "temperature.csv", np.column_stack([np.arange(1, backend.n_nodes + 1),
                   backend.temperature]), delimiter=",", fmt=["%d", "%.17g"], header="node,T_K", comments="")
        members = sorted(p for p in folder.rglob("*") if p.is_file())
        manifest = {
            "schema_version": 2,
            "source": {"case": inputs.case.name, "run": inputs.run.relative_to(inputs.case).as_posix(),
                       "mode": inputs.mode, "study": inputs.link["study_id"] if inputs.link else None,
                       "input_sha256": inputs.hashes},
            "transfer": design.report,
            "verification": {"external_solver_runs": "not_run_by_export"},
            "formats": {"calculix": receipt},
            "files": {p.relative_to(folder).as_posix(): _sha256(p) for p in members},
        }
        path = folder / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        archive = _zip_files(folder, [path, *members])
        try:
            inputs.verify()
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
    label = filename_component(inputs.case.name, "thego")
    suffix = source if inputs.mode == source else f"{inputs.mode}-{source}"
    return archive, f"{label}-{suffix}-thermal.zip", design.report


def _build(job, request: ExportRequest):
    if len(set(request.formats)) != len(request.formats):
        raise ConfigError("Select each export format once.")
    if ("calculix" in request.formats) != (request.mechanics is not None):
        raise ConfigError("Select CalculiX and provide the material and support inputs together.")
    if thermal_sources.supports_tetra(job):
        return _tetra_package(thermal_sources.Inputs.for_job(job), request)
    if request.temperature_source is not None:
        raise ConfigError("Temperature source selection requires a solid tetrahedral design.")
    cfg, paths = replay_inputs(job)
    source_version = file_version(paths)
    if request.change is not None and request.change.source != source_version:
        raise HTTPException(409, "The saved run changed. Evaluate the island change again.")
    source_step = cfg.base_dir / SOURCE
    if source_step.is_symlink() or not source_step.is_file():
        raise ConfigError("The original STEP reference is unavailable.")
    watched_paths = [*paths, source_step]
    watched_version = file_version(watched_paths)
    if source_version != file_version(paths):
        raise HTTPException(409, "The saved run changed. Reopen the result and try again.")

    with TemporaryDirectory(prefix="thego-engineering-build-") as tmp:
        folder = Path(tmp)
        reference = folder / "reference" / SOURCE
        reference.parent.mkdir()
        shutil.copyfile(source_step, reference)
        cad_hash = _sha256(reference)
        imported_hash = read_metadata(cfg.base_dir).get("sha256")
        if imported_hash and cad_hash != imported_hash:
            raise ConfigError("The STEP reference differs from the geometry recorded at import.")
        design, changes = _replay(job, cfg, paths, request.change)
        write_voxel_distribution(folder / "manufacturing.csv", design.backend, design.v, precision=17)
        receipts = {kind: _write_format(kind, folder, design, request.mechanics) for kind in request.formats}
        members = sorted(path for path in folder.rglob("*") if path.is_file())
        hashes = {
            key: _sha256(path)
            for key, path in zip(("run_config", "mesh", "manufacturing", "run_summary", "step_metadata",
                                  "wet_wall_boundary"), paths)
        }
        manifest = {
            "schema_version": 1,
            "source": {
                "case": design.case.name,
                "run": design.run.resolve().relative_to(design.case).as_posix(),
                "mode": design.mode,
                "replay_version": source_version,
                "input_sha256": hashes,
                "step_sha256": cad_hash,
                "step_import_fingerprint_matched": True if imported_hash else None,
                "thermal_load_fingerprinted": bool(design.summary["verified_final"].get("thermal_load_sha256")),
            },
            "design": {
                "kind": "island_change" if request.change is not None else "original",
                "voxel_fraction_sha256": hashlib.sha256(design.v.astype("<f8", copy=False).tobytes()).hexdigest(),
                "voxel_fraction_encoding": "float64 little-endian by ascending voxel_id",
                "change": request.change.model_dump(mode="json") if request.change is not None else None,
                "changes": changes,
                "metrics": design.metrics,
            },
            "units": {"temperature": "K", "manufacturing_coordinates": "mm",
                      "diamond_mass": "g", "diamond_volume": "mm3", "volume_fraction": "1",
                      "margin": "K" if design.mode == "problem1" else "mm3"},
            "verification": {"source_baseline": "reproduced", "exported_design": "steady_thermal_replay",
                             "external_solver_runs": "not_run_by_export"},
            "formats": receipts,
            "files": {path.relative_to(folder).as_posix(): _sha256(path) for path in members},
        }
        manifest_path = folder / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                 encoding="utf-8")
        archive = _zip_files(folder, [manifest_path, *members])
        try:
            if watched_version != file_version(watched_paths):
                raise HTTPException(409, "The saved run or STEP reference changed during export. Try again.")
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
    label = filename_component(design.case.name, "thego")
    variant = manifest["design"]["kind"].replace("_", "-")
    return archive, f"{label}-{design.mode}-{variant}-engineering.zip", None


def engineering_router(get_job, root=None) -> APIRouter:
    router = APIRouter()
    job_path = "/api/jobs/{jid}/engineering-export"
    lock = Lock()

    @router.get(job_path + "/temperature-sources")
    def temperatures(jid: str, request: Request):
        require_workbench_origin(request)
        try:
            return thermal_sources.choices(get_job(jid))
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise HTTPException(409, "Saved thermal sources unavailable. Reopen the result.") from exc

    @router.get(job_path + "/mechanics-template")
    def mechanics_template(jid: str, request: Request):
        require_workbench_origin(request)
        if "calculix" not in engineering_export_formats(get_job(jid)):
            raise HTTPException(409, "Open a completed steady STEP design.")
        from optimizer.engineering_ccx import mechanics_template

        return mechanics_template()

    @router.post(job_path)
    def export(jid: str, payload: ExportRequest, request: Request):
        require_workbench_origin(request)
        return reply(lambda: _build(get_job(jid), payload))

    if root is not None:
        @router.get("/api/thermal-export/mechanics-template")
        def checkpoint_template(request: Request):
            require_workbench_origin(request)
            from optimizer.engineering_ccx import mechanics_template
            return mechanics_template()

        @router.post("/api/thermal-export")
        def checkpoint_export(path: str, iteration: int, payload: ExportRequest, request: Request):
            require_workbench_origin(request)
            return reply(lambda: _tetra_package(thermal_sources.Inputs.for_checkpoint(
                root(), path, iteration, payload.temperature_source), payload))

    def reply(build):
        try:
            with lock:
                archive, filename, report = build()
        except (ConfigError, SolverDivergence, ValueError, KeyError, TypeError, IndexError, BadZipFile) as exc:
            raise HTTPException(422, f"Engineering export: {exc}") from exc
        except OSError as exc:
            raise HTTPException(409, "A saved input or export file became unavailable.") from exc
        headers = {"Cache-Control": "no-store"}
        if report:
            worst = max((r["max_abs_error_K"] for r in report.get("regions", {}).values()), default=None)
            headers["X-Thego-Transfer"] = json.dumps({
                "nodes": report["nodes"], "peak": report["nodal_max_K"], "worst": worst,
                "interface": report.get("max_interface_spread_K"), "loadCheck": report["load_check"],
            }, allow_nan=False)
        return FileResponse(archive, media_type="application/zip", filename=filename,
                            headers=headers,
                            background=BackgroundTask(archive.unlink, missing_ok=True))

    return router
