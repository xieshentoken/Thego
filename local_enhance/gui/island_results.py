"""Read-only, on-demand island comparisons for a completed voxel STEP result."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import Lock
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import METADATA, RUN_MESH, CadMesh, read_metadata
from optimizer.cad_setup import cad_setup
from optimizer.config import ConfigError, load_config
from optimizer.fv_backend import SolverDivergence
from optimizer.island_impact import IslandStudy
from optimizer.manufacturing_export import MANUFACTURING_CSV
from optimizer.voxel_map import VoxelBackend

from .cases import require_workbench_origin
from .run_history import has_manufacturing_csv


class IslandChange(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source: str = Field(min_length=64, max_length=64)
    threshold: float = Field(gt=0, le=1)
    region_id: int = Field(ge=0)
    action: Literal["remove", "set", "grow", "trim"]
    fraction: float | None = Field(default=None, ge=0, le=1)
    edge: Literal["all", "x-", "x+", "y-", "y+", "z-", "z+"] = "all"
    equal_mass: bool = False


def supports_islands(job):
    return bool(job.status == "done" and job.backend_name == "python" and job.cfg.raw.get("cad")
                and not job.cfg.transient and job.cfg.manufacturing.get("design_voxel_size_mm")
                and job.cfg.path and has_manufacturing_csv(job.summary or {}))


def replay_inputs(job):
    if job.status != "done":
        raise HTTPException(409, "Island impact requires a finished result.")
    if not supports_islands(job):
        raise ConfigError("Island impact requires a steady Python STEP run with manufacturing voxels.")
    case = job.cfg.base_dir.resolve()
    folder = job.out_dir
    if not folder.resolve().is_relative_to(case / "results"):
        raise ConfigError("The saved STEP result is outside its case.")
    mode = job.mode
    snapshot = folder / "config.json"
    mesh = folder / RUN_MESH
    manufacturing = folder / MANUFACTURING_CSV.format(mode)
    summary = folder / f"summary_{mode}.json"
    paths = [snapshot, mesh, manufacturing, summary, case / METADATA]
    for path in paths:
        if not path.is_file() or path.is_symlink():
            raise ConfigError(f"Island impact requires the original {path.name}.")
    snapshot_version = file_version([snapshot])
    cfg = load_config(snapshot, for_history=True)
    if snapshot_version != file_version([snapshot]):
        raise HTTPException(409, "The saved configuration changed. Reopen Island impact.")
    cfg.path = case / "config.json"  # saved exterior paths are relative to the case
    if not cfg.raw.get("cad") or cfg.transient or not cfg.manufacturing.get("design_voxel_size_mm"):
        raise ConfigError("The saved configuration does not describe a steady voxel STEP run.")
    if cfg["exterior"]["model"] == "csv":
        boundary = (case / cfg["exterior"]["csv"]).resolve()
        if boundary.suffix.lower() != ".csv" or not boundary.is_file():
            raise ConfigError("The original wet-wall boundary CSV is unavailable.")
        paths.append(boundary)
    return cfg, paths


def file_version(paths):
    digest = hashlib.sha256()
    for path in paths:
        stat = path.stat()
        digest.update(repr((str(path.resolve()), stat.st_dev, stat.st_ino, stat.st_size,
                            stat.st_mtime_ns, stat.st_ctime_ns)).encode())
    return digest.hexdigest()


def load_study(cfg, paths, mode):
    _, mesh_path, csv, summary_path, *_ = paths
    summary = json.loads(summary_path.read_text())
    if summary["mode"] != mode or summary.get("backend", "python") != "python":
        raise ConfigError("Saved result mode or backend mismatch.")
    data = np.atleast_1d(np.genfromtxt(csv, delimiter=",", names=True))
    mesh = CadMesh.open(mesh_path)
    inner = CadBackend(cfg, cad_setup(cfg, read_metadata(cfg.base_dir)), mesh)
    backend = VoxelBackend(inner, cfg)
    signature = summary["verified_final"].get("thermal_load_sha256")
    if signature and inner.thermal_load_signature() != signature:
        raise ConfigError("The original heat load or wet-wall boundary has changed.")
    if not np.array_equal(data["voxel_id"], np.arange(backend.n_vox)):
        raise ConfigError("Saved manufacturing voxel IDs do not match the mesh.")
    xyz = np.column_stack([data[k] for k in ("x_mm", "y_mm", "z_mm")])
    if (not np.allclose(xyz, backend.voxel_centre * 1e3, rtol=1e-10, atol=1e-7) or
            not np.allclose(data["volume_mm3"], backend.V_design * 1e9, rtol=1e-9, atol=1e-8)):
        raise ConfigError("Saved manufacturing coordinates or volumes do not match the mesh.")
    backend.configure_ks_beta(summary["stage0"]["ks_beta_effective"])
    study = IslandStudy(backend, cfg, mode, data["diamond_volume_fraction"], summary)
    if not np.allclose(data["diamond_mass_g"], study.base_mass, rtol=1e-8, atol=1e-10):
        raise ConfigError("Saved manufacturing masses do not match the original material model.")
    return study


class IslandResults:
    """Keep one assembled mesh; its mutable temperature vector is used serially."""
    def __init__(self, get_job):
        self.get_job = get_job
        self.lock = Lock()
        self.version = self.study = None

    def request(self, jid, threshold=None, change=None, *, solve=False):
        try:
            with self.lock:
                job = self.get_job(jid)
                cfg, paths = replay_inputs(job)
                version = file_version(paths)
                if change and change.source != version:
                    raise HTTPException(409, "The run inputs changed. Reopen Island impact to verify the baseline.")
                if version != self.version:
                    self.version = self.study = None
                    self.study = load_study(cfg, paths, job.mode)
                    self.version = version
                study = self.study
                if change is None:
                    result = study.describe(study.default_threshold if threshold is None else threshold)
                    result["thermal_load_fingerprinted"] = bool((job.summary or {}).get("verified_final", {})
                                                                .get("thermal_load_sha256"))
                else:
                    design, result = study.design(change.threshold, change.region_id, change.action,
                                                  change.fraction, change.edge, change.equal_mass)
                    if solve:
                        result["result"] = study.evaluate(design)
                if version != file_version(paths):
                    self.version = self.study = None
                    raise HTTPException(409, "The run inputs changed during analysis. Reopen Island impact.")
                return {"source": version, **result}
        except (ConfigError, SolverDivergence, ValueError, OSError, KeyError, TypeError, IndexError) as exc:
            raise HTTPException(422, f"Island analysis: {exc}") from exc


def island_router(get_job):
    service = IslandResults(get_job)
    router = APIRouter(prefix="/api/jobs/{jid}/islands")

    @router.get("")
    def regions(jid: str, request: Request, threshold: float | None = None):
        require_workbench_origin(request)
        return service.request(jid, threshold)

    @router.post("/preview")
    def preview(jid: str, change: IslandChange, request: Request):
        require_workbench_origin(request)
        return service.request(jid, change=change)

    @router.post("/evaluate")
    def evaluate(jid: str, change: IslandChange, request: Request):
        require_workbench_origin(request)
        return service.request(jid, change=change, solve=True)

    return router
