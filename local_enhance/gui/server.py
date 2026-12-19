"""FastAPI server for the workbench GUI.

Runs the optimiser in a background thread (one job at a time) and exposes:

    GET  /                          single-page app (gui/static)
    GET  /api/cases                 case configs found under cases/*/config.json
    GET  /api/cases/{name}          one case config (merged with defaults)
    PATCH /api/cases/{name}         rename a case without changing its ID
    DELETE /api/cases/{name}        move a case to macOS Trash
    POST /api/preview               validate a config; geometry + material check (no solve)
    POST /api/run                   start a job          -> {"job": id}
    GET  /api/jobs/{id}/state       status, new log lines / iterations since cursors
    GET  /api/jobs/{id}/energy      final thermal breakdown and any matching CHT verification
    GET  /api/jobs/{id}/grid        structured lattice + active cells (sent once)
    GET  /api/jobs/{id}/fields      latest cell fields (versioned; for live views)
    GET  /api/jobs/{id}/manufacturing  download the completed manufacturing voxel CSV
    POST /api/jobs/{id}/cancel      cooperative cancel (after the current iteration)
    GET  /api/runs                  saved optimisations and OpenFOAM checkpoints
    GET  /api/runs/checkpoint       read a saved OpenFOAM audit
    GET  /api/runs/energy           signed heat rates for one OpenFOAM checkpoint
    PATCH /api/runs                 rename a saved run
    DELETE /api/runs                move saved result files to macOS Trash
    POST /api/runs/import           import a ZIP of native Thego results
    GET  /api/runs/export           download one run as a native Thego ZIP
    POST /api/runs/open             load a previous run as a finished job
"""
from __future__ import annotations

import csv
import logging
import shutil
import threading
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse
from optimizer import __version__
from . import provenance
from .local_access import LocalAccess, HOSTS
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from plugin.thermal_registry.routes import install as install_thermal_registry
from plugin.thermal_registry.snapshots import preview_notes as thermal_registry_notes
from pydantic import BaseModel

from optimizer.cad_mesh import METADATA, RUN_MESH, CadMesh
from optimizer.diamond_budget import design_parts_mm3, percentage_budget
from optimizer.cad_setup import require_ready
from optimizer.backend import python_size_warning
from optimizer.config import Config, ConfigError, load_config
from optimizer.geometry import ZONE_HS, ZONE_NAMES, build_layout
from optimizer.local_fraction import local_fraction_stats
from optimizer.materials import MaterialPrecheckError
from optimizer.mma_driver import InfeasibleProblem, finalize, prechecks, run_problem1, run_problem2

from .cad_cases import cad_grid, create_cad_router, preview_setup, setup_for_case
from .cases import (CASE_LOCK, RenameCase, atomic_json, case_config_path, create_case_router,
                    read_case_config, require_workbench_origin)
from .cht_results import create_cht_router
from .analyzer.routes import router as analyzer_router
from .cht_workflow import Workflow
from .colab_jobs import ColabJobs, ColabRun
from . import mechanics
from .engineering_export import engineering_export_formats, engineering_router
from .island_results import island_router, supports_islands
from .manufacturing_preview import manufacturing_preview
from .problem1_diagnostics import create_problem1_diagnostic_router, open_fem_view
from .projects import ProjectStore, create_project_router
from .recipe_results import RecipeRequest, family, source_inputs, source_path
from .run_export import build_run_zip
from .run_history import (ARTIFACTS, SUMMARIES, find_run, has_manufacturing_csv, list_runs,
                          read_checkpoint, rename_run)
from .run_import import import_run_archive
from .uniform_history import attach_comparison
from .energy import checkpoint_energy, design_energy

from .storage_root import data_root, MARKER
from . import storage, storage_control
from .storage_catalog import record_tools
from .trash import Trash
from . import system_trash

ROOT = data_root()
STATIC = Path(__file__).resolve().parent / "static"
log = logging.getLogger("optimizer")

@asynccontextmanager
async def server_lifespan(_app):
    store = ProjectStore(ROOT)
    store.recover()
    if (store.root / "workspace/trash-pending.json").exists():
        with store.trash_lock():
            system_trash.recover(store)
    colab_jobs.restore()
    yield


app = FastAPI(title="Conductivity Workbench", version=__version__, docs_url="/api/docs", lifespan=server_lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(create_cad_router(lambda: ROOT))
app.include_router(create_cht_router(lambda: ROOT))
app.include_router(analyzer_router(lambda: ROOT, STATIC))
install_thermal_registry(app, lambda: ROOT)


class Cancelled(Exception):
    pass


# ====================================================================== grid
def lattice(cfg: Config) -> dict:
    """Structured lattice of the case (mm) + wireframe blocks, independent of the backend."""
    lay = build_layout(cfg)
    nodes = [lay.nodes(a) for a in range(3)]
    blocks = []
    bx, by, bz = lay.breaks
    for i in range(len(bx) - 1):
        for j in range(len(by) - 1):
            for k in range(len(bz) - 1):
                z = int(lay.seg_zone[i, j, k])
                if z:
                    blocks.append({"zone": ZONE_NAMES[z],
                                   "min": [bx[i] * 1e3, by[j] * 1e3, bz[k] * 1e3],
                                   "max": [bx[i + 1] * 1e3, by[j + 1] * 1e3, bz[k + 1] * 1e3]})
    zone3 = lay.cell_zone()
    return {"layout": lay, "nodes": nodes, "blocks": blocks, "zone3": zone3}


def cell_grid_index(nodes: list[np.ndarray], centres: np.ndarray) -> np.ndarray:
    """Flat lattice index of each cell, located from its centre (works for any backend order)."""
    ijk = [np.clip(np.searchsorted(nodes[a], centres[:, a]) - 1, 0, len(nodes[a]) - 2) for a in range(3)]
    ny, nz = len(nodes[1]) - 1, len(nodes[2]) - 1
    return (ijk[0] * ny + ijk[1]) * nz + ijk[2]


def r(a: np.ndarray, nd: int) -> list:
    return np.round(np.asarray(a, dtype=float), nd).tolist()


# ====================================================================== jobs
class Job:
    def __init__(self, cfg: Config, mode: str, backend: str, max_iter: int | None, out_dir: Path):
        self.id = uuid.uuid4().hex[:10]
        self.cfg, self.mode, self.backend_name, self.max_iter, self.out_dir = cfg, mode, backend, max_iter, out_dir
        self.project_id: str | None = None
        self.status = "queued"
        self.stage = "Queued"
        self.logs: list[str] = []
        self.history: list[dict] = []
        self.pre: dict | None = None
        self.summary: dict | None = None
        self.saved_settings = True
        self.error: str | None = None
        self.started = time.time()
        self.finished: float | None = None
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.grid: dict | None = None  # public grid payload
        self.order: np.ndarray | None = None  # backend cell -> position in grid payload
        self.fields: dict[str, list] = {}
        self.fields_version = 0

    # ---------------------------------------------------------------- grid
    def set_grid(self, centres: np.ndarray, zone: np.ndarray) -> None:
        lat = lattice(self.cfg)
        flat = cell_grid_index(lat["nodes"], centres)
        order = np.argsort(flat, kind="stable")
        pos = np.empty_like(order)
        pos[order] = np.arange(len(order))
        self.order = pos
        nodes_mm = [n * 1e3 for n in lat["nodes"]]
        L = self.cfg.L * 1e3
        g = self.cfg["geometry"]
        self.grid = {
            "nodes": [r(n, 5) for n in nodes_mm],
            "shape": [len(n) - 1 for n in nodes_mm],
            "cells": flat[order].astype(int).tolist(),
            "zone": zone[order].astype(int).tolist(),
            "blocks": lat["blocks"],
            "chip": {"size": [float(v) * L for v in g["chip"]["size"]],
                     "offset": [float(v) * L for v in g["chip"].get("offset", [0, 0])]},
        }

    def set_fields(self, f: dict[str, np.ndarray]) -> None:
        if self.order is None:
            return
        out = {}
        inv = np.argsort(self.order)  # grid position -> backend cell
        if f.get("vd_phys") is not None:
            # Exactly 1 selects a different material from every smaller fraction.
            out["vd_phys"] = np.asarray(f["vd_phys"], dtype=float)[inv].tolist()
        for name, nd in (("T", 3), ("kappa", 1)):
            if name in f and f[name] is not None:
                out[name] = r(np.asarray(f[name])[inv], nd)
        with self.lock:
            self.fields = out
            self.fields_version += 1

    def set_cad_grid(self, mesh: CadMesh, faces=None, owners=None, interfaces=None) -> None:
        self.grid = cad_grid(mesh, setup_for_case(self.cfg), faces, owners, interfaces)
        self.order = np.arange(len(mesh.tetrahedra))

    def set_saved_fields(self, data: np.ndarray) -> None:
        self.set_fields({"vd_phys": data[:, 4], "T": data[:, 5], "kappa": data[:, 6]})

    def state(self, log_since: int, hist_since: int) -> dict:
        with self.lock:
            return {
                "id": self.id, "status": self.status, "stage": self.stage, "mode": self.mode,
                "backend": self.backend_name, "name": self.cfg["name"], "project_id": self.project_id,
                "elapsed": (self.finished or time.time()) - self.started,
                "logs": self.logs[log_since:], "log_cursor": len(self.logs),
                "history": self.history[hist_since:], "hist_cursor": len(self.history),
                "pre": self.pre, "summary": self.summary, "error": self.error,
                "grid_ready": self.grid is not None, "fields_version": self.fields_version,
                "out_dir": str(self.out_dir), "island_impact_available": supports_islands(self),
                "engineering_export_formats": engineering_export_formats(self),
            }


JOBS: dict[str, Job] = {}
CURRENT: dict[str, str | None] = {"id": None}
RUN_LOCK = threading.RLock()
cht_workflow = Workflow(lambda: ROOT, RUN_LOCK, lambda: CURRENT["id"] is not None or colab_jobs.busy())
app.include_router(cht_workflow.router())
mechanical_jobs = mechanics.Manager(lambda: ROOT)


def protect_case(case: str, folder: Path) -> None:
    active = JOBS.get(CURRENT["id"])
    if mechanical_jobs.busy(case):
        raise HTTPException(409, "Finish the mechanical job before moving this case.")
    if cht_workflow.busy(folder):
        raise HTTPException(409, "Stop the active CHT workflow before moving this case.")
    if colab_jobs.busy(case):
        raise HTTPException(409, "Finish or cancel the Colab job before moving this case.")
    if active and active.cfg.path and active.cfg.path.resolve() == (folder / "config.json").resolve():
        raise HTTPException(409, "Stop the active run before moving this case.")


def evict_removed(data):
    removed = []
    for key, job in list(JOBS.items()):
        if data["kind"] == "run":
            match = job.out_dir == (ROOT / data["target"]).parent and job.mode == data["mode"]
        else:
            match = job.cfg.path and job.cfg.path.parent.name in data["cases"]
        if match:
            JOBS.pop(key)
            removed.append(key)
    return removed


trash = Trash(lambda: ROOT, RUN_LOCK, protect_case, lambda: colab_jobs.workers, evict_removed)
app.include_router(trash.router())


def remove_case(case: str) -> dict:
    return trash.process("case", case)


def assign_project(case: str, project_id: str) -> dict:
    with RUN_LOCK, CASE_LOCK:
        store = ProjectStore(ROOT)
        folder = store.folder(case)
        protect_case(case, folder)
        result = store.assign(case, project_id)
        for job in JOBS.values():
            if job.cfg.path == folder / "config.json":
                job.project_id = project_id
        return result


def rename_project(project_id: str, name: str) -> dict:
    with RUN_LOCK, CASE_LOCK:
        store = ProjectStore(ROOT)
        for folder, owner in store.catalog():
            if owner == project_id:
                protect_case(folder.name, folder)
        return store.rename(project_id, name)


app.include_router(create_case_router(lambda: ROOT, remove_case))
app.include_router(create_project_router(lambda: ROOT, rename_project, assign_project))


class JobLogHandler(logging.Handler):
    def __init__(self, job: Job):
        super().__init__(logging.INFO)
        self.job = job
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        with self.job.lock:
            self.job.logs.append(self.format(record))


def _optimise_job(job: Job) -> dict:
    from optimizer.run import make_backend

    is_cad = job.cfg.raw.get("cad") is not None
    job.status, job.stage = "running", "Meshing STEP solids" if is_cad else "Building mesh"
    backend = make_backend(job.cfg, job.backend_name, job.out_dir)
    if job.cancel.is_set():
        raise Cancelled()
    design_unit = "voxels" if hasattr(backend, "n_vox") else "cells"
    log.info("Case '%s' | backend %s | %d cells, %d design %s", job.cfg["name"], job.backend_name,
             backend.n_cells, backend.n_design, design_unit)
    if is_cad:
        job.set_cad_grid(backend.mesh, backend.faces, backend.owners, backend.interfaces)
    else:
        job.set_grid(backend.centre, backend.zone)
    job.stage = "Stage 0 · pre-checks"
    job.pre = prechecks(backend, job.cfg, job.mode)

    def on_iter(rec, ev):
        with job.lock:
            job.history.append(asdict(rec))
            if rec.phase == "endpoint":
                job.stage = "Stage 1 · pure-diamond placement"
            elif rec.phase == "cont":
                job.stage = "Stage 1 · continuous"
            else:
                job.stage = f"Stage 1 · projection β={rec.beta_proj:g}"
        job.set_fields(ev.fields)
        if job.cancel.is_set():
            raise Cancelled()

    runner = run_problem1 if job.mode == "problem1" else run_problem2
    res = runner(backend, job.cfg, job.pre, max_iter=job.max_iter, callback=on_iter)
    job.stage = "Stage 2 · verification"

    def comparison_progress(fraction: float) -> None:
        if job.cancel.is_set():
            raise Cancelled()
        job.stage = f"Uniform reference · {100 * fraction:.4g} vol%"

    return finalize(backend, job.cfg, res, job.out_dir, comparison_progress=comparison_progress)


def _run_job(job: Job, recipe=None) -> None:

    handler = JobLogHandler(job)
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    fh = None
    status, stage = "error", "Interrupted"
    try:
        job.out_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(job.out_dir / f"run_{job.mode}.log", mode="w")
        fh.setFormatter(handler.formatter)
        log.addHandler(fh)
        if job.project_id is not None and job.cfg["exterior"]["model"] == "csv":
            boundary = job.cfg["exterior"]
            source = job.cfg.base_dir / boundary["csv"]
            frozen = job.out_dir / "input-wall.csv"
            try:
                shutil.copyfile(source, frozen)
            except OSError as exc:
                raise ConfigError(f"Could not freeze the wet-wall CSV from {source}: {exc}") from exc
            boundary["csv"] = frozen.relative_to(job.cfg.base_dir).as_posix()
        atomic_json(job.out_dir / "config.json", job.cfg.raw)
        job.submission = provenance.freeze(job.mode, case=job.cfg.path.parent if job.cfg.path else None,
                                           settings=job.cfg.raw, inputs={"backend": job.backend_name,
                                           "max_iter": job.max_iter, "parent": provenance.digest(recipe[1]) if recipe else None})
        atomic_json(job.out_dir / "submission.json", job.submission)
        if recipe is None:
            summary = _optimise_job(job)
        else:
            from optimizer.recipe_study import analyze
            source, parent = recipe
            job.status, job.stage = "running", "Analysing manufacturing recipes"

            def check():
                if job.cancel.is_set():
                    raise Cancelled()

            def report(message):
                check()
                job.stage = message

            summary = analyze(source, job.out_dir, job.cfg, job.mode, parent, report, check)
            job.pre = summary["stage0"]
            job.history = _read_history(job.out_dir / f"history_{job.mode}.csv")
            if job.cfg.raw.get("cad"):
                job.set_cad_grid(CadMesh.open(job.out_dir / RUN_MESH))
            else:
                data = np.loadtxt(summary["files"]["vd_csv"], delimiter=",", skiprows=1, ndmin=2)
                lat = lattice(job.cfg)
                ids = cell_grid_index(lat["nodes"], data[:, :3])
                job.set_grid(data[:, :3], lat["zone3"].ravel()[ids])
        if job.cancel.is_set():
            raise Cancelled()
        summary["backend"] = job.backend_name
        if job.project_id is not None:
            summary["project_id"] = job.project_id
        summary["wall_time_s"] = time.time() - job.started
        job.set_saved_fields(np.loadtxt(summary["files"]["vd_csv"], delimiter=",", skiprows=1, ndmin=2))
        summary_path = job.out_dir / f"summary_{job.mode}.json"
        atomic_json(summary_path, summary)
        if job.cfg.path:
            attach_comparison(summary, summary_path, job.cfg.path.parent, job.cfg.raw)
        job.summary = summary
        status, stage = "done", "Finished"
    except Cancelled:
        log.warning("Run cancelled by user")
        status, stage = "cancelled", "Cancelled"
    except (MaterialPrecheckError, InfeasibleProblem, ConfigError) as e:
        log.error("%s", e)
        status, stage, job.error = "error", "Pre-check failed", str(e)
    except Exception as e:  # noqa: BLE001 - surface everything to the UI
        log.error("%s", traceback.format_exc())
        status, stage, job.error = "error", "Error", f"{type(e).__name__}: {e}"
    finally:
        log.removeHandler(handler)
        if fh is not None:
            log.removeHandler(fh)
            fh.close()
        try:
            if (ROOT / MARKER).exists() and job.out_dir.is_dir():
                record_tools(job.out_dir, "Thego · " + job.backend_name, job.started, status=status)
            provenance.publish(job.out_dir, getattr(job, "submission", None), status, solver=job.backend_name)
        except (OSError, ValueError):
            log.exception("Could not publish the run manifest")
            job.error = "Calculation record incomplete."
        with RUN_LOCK, job.lock:
            if CURRENT["id"] == job.id:
                CURRENT["id"] = None
            job.status, job.stage, job.finished = status, stage, time.time()


# ===================================================================== models
class ConfigBody(BaseModel):
    config: dict[str, Any]
    case: str | None = None
    mode: str = "problem2"


class RunBody(ConfigBody):
    mode: str = "problem1"
    backend: str = "python"
    max_iter: int | None = None


class OpenBody(BaseModel):
    path: str


class RenameRun(OpenBody, RenameCase):
    pass


def _make_cfg(body: ConfigBody) -> Config:
    try:
        raw = {key: value for key, value in body.config.items() if key != "project_id"}
        cfg = load_config() if not raw and body.case is None else load_config(None, raw)
    except ConfigError as e:
        raise HTTPException(422, str(e)) from e
    if body.case:
        cfg.path = case_config_path(ROOT, body.case)
        if (cfg.path.parent / METADATA).is_file() and cfg.raw.get("cad") is None:
            raise HTTPException(422, "The STEP case requires its entity assignments.")
    return cfg


# ================================================================= endpoints
@app.get("/")
def index() -> HTMLResponse:
    page = (STATIC / "index.html").read_text().replace("{{version}}", __version__)
    return HTMLResponse(page.replace("{{material_review}}", "2").replace("{{mechanical_curves}}", "1"))


@app.post("/api/preview")
def preview(body: ConfigBody) -> dict:
    if body.mode not in ("problem1", "problem2"):
        raise HTTPException(422, "mode must be problem1 or problem2")
    cfg = _make_cfg(body)
    try:
        if cfg.raw.get("cad") is not None:
            preview = preview_setup(cfg, body.mode)
            preview["warnings"].extend(thermal_registry_notes(cfg))
            return preview
        lat = lattice(cfg)
    except ConfigError as e:
        raise HTTPException(422, str(e)) from e
    zone3 = lat["zone3"]
    try:
        mat = cfg.material
        mf = manufacturing_preview(cfg, lat["nodes"], zone3, body.mode)
    except (ConfigError, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    ok, msg = True, ""
    try:
        mat.check()
    except MaterialPrecheckError as e:
        ok, msg = False, str(e)
    rve_issues = (mf.get("rve") or {}).get("issues") or []
    L = cfg.L
    g = cfg["geometry"]
    chip_area = float(g["chip"]["size"][0]) * float(g["chip"]["size"][1]) * (L * 100) ** 2  # cm^2
    vmax = cfg.v_max
    cap = cfg.composite_v_max
    fractions = np.unique(np.r_[0., np.linspace(cfg.v_min, cap, 36)]) if cap > 0 else np.array([0.])
    if cfg.allow_pure_diamond:
        fractions = np.append(fractions, 1.)
    return {
        "cells": int((zone3 > 0).sum()),
        "design_cells": int((zone3 == ZONE_HS).sum()),
        "shape": list(zone3.shape),
        "blocks": lat["blocks"],
        "material": {"ok": ok, "message": msg, "model": mat.model, "kd_eff": mat.kd_eff,
                     "d_crit_um": None if mat.d_crit is None else mat.d_crit * 1e6,
                     "d_um": float(cfg["materials"]["d_um"]), "kappa_vmax": float(mat.kappa(vmax)),
                     "ratio": mat.ratio(vmax), "k_tim_eff": cfg.k_tim_eff, "porosity_vmax": float(mat.porosity(vmax)),
                     "rho_cp_vmax": float(mat.rho_cp(vmax)), "rho_cp_cu": float(mat.rho_cp(0.0)),
                     "curve": [[float(v), float(mat.kappa(v))] for v in fractions]},
        "heat_flux_W_cm2": float(cfg["power"]["Q_chip"]) / chip_area,
        "manufacturing": mf,
        "analysis": {"type": cfg.analysis["type"],
                     "steps": cfg.time_step_count() if cfg.transient else 0},
        "warnings": [w for w in [python_size_warning(cfg, int((zone3 > 0).sum()))
                                 if cfg["backend"] == "python" else None] if w]
                    + [f"RVE check: {i}" if not i.startswith("RVE") else i for i in rve_issues],
    }


def check_run(body: RunBody) -> Config:
    if body.mode not in ("problem1", "problem2"):
        raise HTTPException(422, "mode must be problem1 or problem2")
    if body.backend not in ("python", "openfoam"):
        raise HTTPException(422, "backend must be python or openfoam")
    cfg = _make_cfg(body)
    is_cad = cfg.raw.get("cad") is not None
    try:
        if is_cad:
            if body.backend != "python":
                raise ConfigError("STEP cases use the Python tetrahedral backend.")
            require_ready(setup_for_case(cfg), cfg)
        else:
            build_layout(cfg)
        settings = cfg.opt["problem2"]
        budget = settings["V_budget"]
        if body.mode == "problem2" and isinstance(budget, dict) and "design_percent" in budget:
            settings["V_budget"] = percentage_budget(float(budget["design_percent"]), design_parts_mm3(cfg))
    except ConfigError as e:
        raise HTTPException(422, str(e)) from e
    return cfg


def colab_problem_config(body: ColabRun) -> dict:
    raw = body.config if body.config is not None else read_case_config(case_config_path(ROOT, body.case))
    backend = raw.get("backend", "python")
    if backend != "python":
        raise HTTPException(422, "Current Problem on Colab uses the Python optimization backend.")
    return check_run(RunBody(case=body.case, mode=body.mode, config=raw, backend=backend)).raw


@app.post("/api/run")
def run(body: RunBody) -> dict:
    with RUN_LOCK, CASE_LOCK:
        if CURRENT["id"] is not None or cht_workflow.busy() or colab_jobs.busy():
            raise HTTPException(409, "a run is already in progress")
        if body.case:
            ProjectStore(ROOT).writable_case(body.case)
        cfg = check_run(body)
        base = cfg.base_dir if cfg.path else ROOT / "results"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        output_name = cfg["output"]["dir"]
        if not isinstance(output_name, str) or "\x00" in output_name:
            raise HTTPException(422, "Choose a results directory inside the case.")
        output = Path(output_name)
        if output.is_absolute() or ".." in output.parts or any(
                (base / parent).is_symlink() for parent in (output, *output.parents) if parent != Path(".")):
            raise HTTPException(422, "Choose a results directory inside the case.")
        out_dir = base / output / "gui" / f"{stamp}_{body.mode}"
        if out_dir.is_symlink() or out_dir.parent.is_symlink():
            raise HTTPException(409, "The results directory cannot be a symbolic link.")
        job = Job(cfg, body.mode, body.backend, body.max_iter, out_dir)
        if body.case:
            job.project_id = ProjectStore(ROOT).owner(body.case)
        JOBS[job.id] = job
        CURRENT["id"] = job.id
        try:
            threading.Thread(target=_run_job, args=(job,), daemon=True).start()
        except RuntimeError as exc:
            JOBS.pop(job.id)
            CURRENT["id"] = None
            raise HTTPException(503, "Unable to start the optimisation worker") from exc
    return {"job": job.id}


def _job(jid: str) -> Job:
    job = JOBS.get(jid)
    if job is None:
        raise HTTPException(404, "unknown job")
    return job


@app.get("/api/jobs/{jid}/state")
def job_state(jid: str, log_since: int = 0, hist_since: int = 0) -> JSONResponse:
    return JSONResponse(_job(jid).state(log_since, hist_since))


@app.get("/api/jobs/{jid}/energy")
def job_energy(jid: str) -> dict:
    return design_energy(ROOT, _job(jid))


@app.get("/api/jobs/{jid}/grid")
def job_grid(jid: str) -> dict:
    g = _job(jid).grid
    if g is None:
        raise HTTPException(425, "grid not ready")
    return g


@app.get("/api/jobs/{jid}/fields")
def job_fields(jid: str, version: int = -1) -> dict:
    job = _job(jid)
    with job.lock:
        if version == job.fields_version:
            return {"version": version, "unchanged": True}
        return {"version": job.fields_version, "fields": job.fields}


@app.get("/api/jobs/{jid}/recipes")
def recipe_family(jid: str) -> dict:
    case, source = source_path(_job(jid))
    return family(case, source)


@app.post("/api/jobs/{jid}/recipes", status_code=202)
def add_recipe(jid: str, body: RecipeRequest, request: Request) -> dict:
    require_workbench_origin(request)
    parent = _job(jid)
    with RUN_LOCK, CASE_LOCK:
        case, path = source_path(parent)
        ProjectStore(ROOT).writable_case(case.name)
        group = family(case, path)
        if any(row["levels"] == body.levels for row in group["schemes"]):
            raise HTTPException(409, "These recipe levels already have a saved result.")
        try:
            cfg, original, files = source_inputs(path, case, body.levels)
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.location == "local":
            if CURRENT["id"] or cht_workflow.busy() or colab_jobs.busy():
                raise HTTPException(409, "Wait for the active run to finish.")
            target = case / "results" / f"recipe-{uuid.uuid4().hex}-{parent.mode}"
            job = Job(cfg, parent.mode, original["backend"], None, target)
            job.project_id = parent.project_id
            JOBS[job.id] = job
            CURRENT["id"] = job.id
            try:
                threading.Thread(target=_run_job, args=(job, (path.parent, original)), daemon=True).start()
            except RuntimeError:
                JOBS.pop(job.id)
                CURRENT["id"] = None
                raise
            return {"job": job.id, "config": cfg.raw}
        if original["backend"] != "python":
            raise HTTPException(422, "Colab recipe analysis requires a Python optimisation source.")
        selection = ColabRun(case=case.name, scope="problem", mode=parent.mode)
        return {"cloud": colab_jobs.start(ROOT, selection, recipe=(cfg, original, files))}


app.include_router(island_router(_job))
app.include_router(engineering_router(_job, lambda: ROOT))
app.include_router(mechanics.router(mechanical_jobs, _job))


@app.get("/api/jobs/{jid}/manufacturing")
def job_manufacturing(jid: str) -> FileResponse:
    with RUN_LOCK, CASE_LOCK:
        job = _job(jid)
        if job.status != "done":
            raise HTTPException(409, "Wait for the completed run before downloading the manufacturing distribution.")
        folder = job.out_dir.resolve()
        file = folder / ARTIFACTS["manufacturing_csv"].format(job.mode)
        if (not has_manufacturing_csv(job.summary or {})
                or not folder.is_relative_to(ROOT.resolve()) or file.is_symlink() or not file.is_file()):
            raise HTTPException(404, "This run has no manufacturing voxel CSV.")
    return FileResponse(file, media_type="text/csv", filename=file.name)


@app.post("/api/jobs/{jid}/cancel")
def job_cancel(jid: str) -> dict:
    _job(jid).cancel.set()
    return {"ok": True}


# -------------------------------------------------------------- past runs
def _read_history(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with open(p) as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for row in rows:
        d: dict[str, Any] = {}
        for k, v in row.items():
            if k == "phase":
                d[k] = v
            else:
                try:
                    d[k] = int(v) if k == "iter" else float(v)
                except ValueError:
                    d[k] = v
        out.append(d)
    return out


@app.get("/api/runs")
def runs() -> list[dict]:
    with RUN_LOCK:
        return list_runs(ROOT)


@app.get("/api/runs/provenance")
def provenance_detail(path: str) -> dict:
    with RUN_LOCK, CASE_LOCK:
        rows = mechanics.history(ROOT) if "/mechanics/" in path else list_runs(ROOT)
        row = next((item for item in rows if item.get("path") == path), None)
        if not row:
            raise HTTPException(404, "Run not found.")
        folder = ROOT / path if row.get("kind") == "mechanics" else (ROOT / path).parent
        case = (ROOT / "cases" / row["case"]).resolve()
        if not folder.resolve().is_relative_to(case):
            raise HTTPException(404, "Run not found.")
        return provenance.read(folder)


@app.get("/api/runs/checkpoint")
def checkpoint(path: str) -> dict:
    with RUN_LOCK:
        return read_checkpoint(ROOT, path)


@app.get("/api/runs/energy")
def run_energy(path: str, iteration: int, mtime: float | None = None) -> dict:
    return checkpoint_energy(ROOT, path, iteration, mtime)


@app.patch("/api/runs")
def set_run_name(body: RenameRun, request: Request) -> dict:
    require_workbench_origin(request)
    with RUN_LOCK:
        path = find_run(ROOT, body.path)
        ProjectStore(ROOT).writable_case(Path(body.path).parts[1])
        rename_run(path, body.name)
    return {"path": body.path, "name": body.name}


@app.delete("/api/runs")
def delete_run(body: OpenBody, request: Request) -> dict:
    require_workbench_origin(request)
    return trash.process("run", body.path)


@app.post("/api/runs/open")
def open_run(body: OpenBody) -> dict:
    with RUN_LOCK:
        path = find_run(ROOT, body.path)
        case_path = case_config_path(ROOT, path.relative_to(ROOT.resolve()).parts[1])
        job = _load_saved_run(path, case_path)
        job.project_id = ProjectStore(ROOT).owner(case_path.parent.name)
        JOBS[job.id] = job
    return {"job": job.id, "case": case_path.parent.name, "project_id": job.project_id, "config": job.cfg.raw}


def _open_problem1_view(case: Path, project_id: str | None, diagnosis: dict, variant: str) -> dict:
    folder, config, mesh, fields, view = open_fem_view(case, diagnosis, variant)
    job = Job(config, "problem1", "python", None, folder)
    job.project_id = project_id
    job.status, job.stage = "done", "Loaded Problem 1 diagnostic"
    job.finished = job.started
    job.summary = {"mode": "problem1", "problem1_diagnostic": diagnosis, "diagnostic_view": view}
    try:
        job.set_cad_grid(mesh)
        job.set_fields(fields)
    except (ConfigError, OSError, TypeError, ValueError, KeyError, IndexError) as exc:
        raise HTTPException(422, "Unable to open the diagnostic's STEP temperature field.") from exc
    JOBS[job.id] = job
    return {"job": job.id, "case": case.name, "project_id": project_id, "config": job.cfg.raw}


app.include_router(create_problem1_diagnostic_router(lambda: ROOT, _open_problem1_view, RUN_LOCK))


@app.post("/api/runs/import", status_code=201)
def import_runs(file: UploadFile, request: Request, project_id: str | None = Form(None)) -> dict:
    require_workbench_origin(request)
    return import_run_archive(ROOT, file, _validate_imported_run, project_id)


@app.get("/api/runs/export")
def export_run(path: str) -> FileResponse:
    with RUN_LOCK, CASE_LOCK:
        summary = find_run(ROOT, path)
        active = JOBS.get(CURRENT["id"])
        if active and active.out_dir == summary.parent:
            raise HTTPException(409, "Wait for the active run to finish before exporting its results.")
        case_path = case_config_path(ROOT, summary.relative_to(ROOT.resolve()).parts[1])
        zip_file, name = build_run_zip(summary, case_path)
    return FileResponse(zip_file, media_type="application/zip", filename=name,
                        background=BackgroundTask(zip_file.unlink, missing_ok=True))


def _validate_imported_run(path: Path, case_path: Path) -> None:
    if _load_saved_run(path, case_path).grid is None:
        raise HTTPException(422, "The result archive is missing its saved cell fields.")


colab_jobs = ColabJobs(lambda: ROOT, RUN_LOCK, cht_workflow, lambda: CURRENT["id"] is not None,
                      colab_problem_config, _validate_imported_run)
from .checkpoint_actions import router as checkpoint_router
app.include_router(colab_jobs.router())
app.include_router(checkpoint_router(lambda: ROOT, cht_workflow, colab_jobs))


def storage_busy():
    return (CURRENT["id"] is not None or cht_workflow.busy() or mechanical_jobs.busy()
            or colab_jobs.busy() or any(t.is_alive() for t in colab_jobs.workers.values()))


migration = storage_control.Control(storage_busy)
app.add_middleware(migration.gate.middleware)
app.add_middleware(LocalAccess)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(HOSTS), www_redirect=False)
app.include_router(storage.router(lambda: ROOT, RUN_LOCK, protect_case, migration))


def _load_saved_run(p: Path, case_path: Path) -> Job:
    try:
        return _read_saved_run(p, case_path)
    except (ConfigError, OSError, TypeError, ValueError, KeyError, IndexError, OverflowError) as exc:
        raise HTTPException(422, "Unable to read the saved run's configuration, history or fields.") from exc


def _read_saved_run(p: Path, case_path: Path) -> Job:
    s = read_case_config(p)
    mode = SUMMARIES[p.name]
    if s.get("mode") != mode:
        raise HTTPException(422, "The saved run mode does not match its filename.")
    run_dir = p.parent
    cfg_path = run_dir / "config.json"
    artifacts = (cfg_path, run_dir / RUN_MESH, *(run_dir / pattern.format(mode) for pattern in ARTIFACTS.values()))
    if any(artifact.is_symlink() for artifact in artifacts):
        raise HTTPException(404, "Run artifacts cannot be symbolic links.")
    if not cfg_path.exists():  # CLI run: fall back to the case config
        cfg_path = case_path
    raw_config = read_case_config(cfg_path)
    cfg = load_config(None, raw_config, for_history=True)
    cfg.path = case_path
    saved_settings = cfg_path != case_path and s.get("config_source") != "case_fallback"
    attach_comparison(s, p, case_path.parent, raw_config if saved_settings else None)
    job = Job(cfg, mode, s.get("backend", "python"), None, run_dir)
    job.saved_settings = saved_settings
    job.pre, job.summary = s.get("stage0"), s
    job.history = _read_history(run_dir / f"history_{mode}.csv")
    job.status, job.stage = "done", "Loaded from disk"
    job.started = p.stat().st_mtime - float(s.get("wall_time_s") or 0)
    job.finished = p.stat().st_mtime
    vd_csv = run_dir / f"vd_final_{mode}.csv"
    if vd_csv.exists():
        d = np.loadtxt(vd_csv, delimiter=",", skiprows=1, ndmin=2)
        if not d.size or d.shape[1] < 7 or not np.isfinite(d[:, :7]).all():
            raise HTTPException(422, "The saved run has invalid cell fields.")
        if cfg.raw.get("cad") is not None:
            mesh_path = run_dir / RUN_MESH
            if not mesh_path.is_file():
                raise HTTPException(422, "The saved STEP run is missing its tetrahedral mesh.")
            mesh = CadMesh.open(mesh_path)
            if len(mesh.tetrahedra) != len(d):
                raise HTTPException(422, "The saved STEP field count does not match its mesh.")
            job.set_cad_grid(mesh)
            zone = np.asarray(job.grid["zone"])
        else:
            centres = d[:, :3]
            lat = lattice(cfg)
            flat = cell_grid_index(lat["nodes"], centres)
            zone = lat["zone3"].ravel()[flat]
            job.set_grid(centres, zone)
        saved_domain = saved_settings and "composite_v_max" in cfg.opt
        if saved_domain and not np.all(cfg.allowed_fractions(d[zone == ZONE_HS, 4])):
            raise HTTPException(422, "The saved design contains a fraction outside its composite and insert settings.")
        job.set_saved_fields(d)
        final = s.get("verified_final") or {}
        if "local_fraction" not in final:
            eligible = zone == ZONE_HS
            volumes = d[eligible, 3]
            fractions = d[eligible, 4]
            # CSV includes non-design solids. For legacy CLI runs the case's
            # current design mask is usable only if the saved totals agree.
            stage = s.get("stage0") or {}
            volume = stage.get("V_hs_mm3", (s.get("bom") or {}).get("heat_sink_volume_mm3"))
            diamond = final.get("V_dia_mm3")
            totals_match = (volume is not None and diamond is not None
                            and np.isclose(volumes.sum() * 1e9, volume, rtol=2e-8, atol=1e-9)
                            and np.isclose(np.dot(fractions, volumes) * 1e9, diamond, rtol=2e-8, atol=1e-9))
            if volumes.size and np.all(volumes > 0) and (saved_settings or totals_match):
                bounds = ({"allowed_min": cfg.v_min, "allowed_max": cfg.v_max, "min_mode": cfg.v_min_mode}
                          if saved_settings else {})
                if saved_domain:
                    bounds.update(composite_v_max=cfg.composite_v_max, allow_pure_diamond=cfg.allow_pure_diamond)
                final["local_fraction"] = local_fraction_stats(fractions, volumes, **bounds)
    lp = run_dir / f"run_{mode}.log"
    if lp.exists():
        job.logs = lp.read_text().splitlines()
    return job

