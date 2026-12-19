"""Local API and background jobs for the bound CHT study."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import logging
import re
from pathlib import Path
import shutil
import subprocess
import time
import tarfile
import tempfile
from threading import Event, Lock, Thread
from typing import Annotated, Literal
import uuid
from zipfile import BadZipFile

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from optimizer.cht import drift_review
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from optimizer.cht.binding import MAX_ARCHIVE, bind, digest, materials, stored_solid_volumes_mm3
from optimizer.cht.convergence import RESIDUAL_TOLERANCE, WINDOW
from optimizer.cht.solver import Cancelled
from optimizer.cht.liquid_input import LiquidInput, stage_config
from optimizer.cht.operating_input import parse_document, thermal_conditions
from optimizer.cht.optimization import has_junction_target
from optimizer.cht.shared_workflow import archive_fields, native_mesh_ready, prepare_shared, baseline as shared_baseline, verify as shared_verify
from optimizer.cht.step_materials import import_parts, snapshot as material_snapshot
from optimizer.cht.transfer import wall_geometry
from optimizer.cht.workflow import STAGES, calculate, freeze_study_budget, validate_conditions
from optimizer.config import NEW_DESIGN_BUDGET_PERCENT, DEFAULTS, ConfigError, default_diamond_levels, load_config
from optimizer.diamond_budget import study_part_volumes_mm3

from . import cfd_setup, cfd_series
from . import cht_derivation as branches
from .cases import CASE_LOCK, atomic_json, read_case_config, require_workbench_origin
from .cad_cases import case_folder
from .problem1_diagnostics import diagnosis_for_study
from .projects import ProjectStore
from .storage_root import MARKER
from . import provenance
from .storage_catalog import preserve_upload, record_tools
from .retention import finish_stage

log = logging.getLogger(__name__)
WORKSPACE = "cht-workflow"
MAX_MATERIALS = 1024**2


def store_upload(upload: UploadFile, path: Path, limit: int) -> None:
    with path.open("xb") as output:
        copied = 0
        while chunk := upload.file.read(1024**2):
            copied += len(chunk)
            if copied > limit:
                raise HTTPException(413, f"{path.name} exceeds its input size limit.")
            output.write(chunk)


class XYGradient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["hard", "soft"]
    jump_pp: FiniteFloat = Field(strict=True, gt=0, le=100)
    weight_K: FiniteFloat = Field(default=1.0, strict=True, gt=0, le=10000)


class DiamondLevels(BaseModel):
    model_config = ConfigDict(extra="forbid")

    levels: list[Annotated[FiniteFloat, Field(strict=True)]] = Field(min_length=1)
    xy_gradient: XYGradient | None = None


class DiamondOptimization(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v_min: FiniteFloat = Field(strict=True)
    v_max: FiniteFloat | None = Field(default=None, strict=True)
    composite_v_max: FiniteFloat | None = Field(default=None, strict=True)
    allow_pure_diamond: bool | None = Field(default=None, strict=True)
    v_min_mode: Literal["filled", "all"]
    problem2: DiamondLevels | None = None
    quantize_levels: list[Annotated[FiniteFloat, Field(strict=True)]] | None = None

    @model_validator(mode="after")
    def validate_domain(self):
        if (self.composite_v_max is None) != (self.allow_pure_diamond is None):
            raise ValueError("Specify both the composite maximum and whether pure diamond inserts are allowed.")
        if self.composite_v_max is None and self.v_max is None:
            raise ValueError("Specify a local diamond volume fraction limit.")
        return self


class StudySelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(pattern=r"^[a-f0-9]{12}$")
    current: str | None = Field(pattern=r"^[a-f0-9]{12}$")


class DeriveStudy(StudySelection):
    budget_percent: FiniteFloat = Field(strict=True, gt=0, le=100)
    optimization: DiamondOptimization


class Conditions(BaseModel):
    study_id: str | None = None
    ambient_K: FiniteFloat = Field(gt=0)
    inlet_velocity_m_s: FiniteFloat | None = Field(default=None, gt=0)
    gravity: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    radiation: bool
    design: list[str] = Field(max_length=64)
    monitors: list[str] = Field(min_length=1, max_length=64)
    iterations: int = Field(ge=WINDOW, le=20000)
    runtime_limit_h: FiniteFloat = Field(default=48, ge=0.25, le=336)
    temperature_limit_K: FiniteFloat | None = Field(default=None, gt=0)
    copper_rise_reduction_percent: FiniteFloat | None = Field(default=None, ge=0, le=100, strict=True)
    budget_mm3: FiniteFloat | None = Field(default=None, gt=0)
    budget_percent: FiniteFloat | None = Field(default=None, gt=0, le=100, strict=True)
    replay_tolerance_K: FiniteFloat = Field(gt=0)
    peak_tolerance_K: FiniteFloat = Field(gt=0)
    source_h_relaxation: FiniteFloat = Field(default=1.0, strict=True, gt=0, le=1)
    relaxed_sources: list[str] | None = Field(default=None, min_length=1, max_length=64)
    residual_tolerance: FiniteFloat = Field(default=RESIDUAL_TOLERANCE, gt=0, le=1)
    energy_tolerance: FiniteFloat = Field(gt=0, le=0.10)
    optimization: DiamondOptimization | None = None

    @model_validator(mode="after")
    def validate_inputs(self):
        if len(set(self.design)) != len(self.design) or len(set(self.monitors)) != len(self.monitors):
            raise ValueError("Duplicate region names are not allowed.")
        if self.budget_mm3 is not None and self.budget_percent is not None:
            raise ValueError("Supply a single diamond budget.")
        if self.temperature_limit_K is not None and self.copper_rise_reduction_percent is not None:
            raise ValueError("Choose one Problem 1 temperature limit.")
        return self

    def snapshot_inputs(self) -> dict:
        exclude = {"optimization", "study_id"}
        if self.source_h_relaxation == 1.0:
            exclude.add("source_h_relaxation")
        if self.relaxed_sources is None or self.source_h_relaxation == 1.0:
            exclude.add("relaxed_sources")
        if self.inlet_velocity_m_s is None:
            exclude.add("inlet_velocity_m_s")
        if self.budget_percent is None:
            exclude.add("budget_percent")
        if self.copper_rise_reduction_percent is None:
            exclude.add("copper_rise_reduction_percent")
        return self.model_dump(mode="json", exclude=exclude)


def baseline_config(raw: dict, local: DiamondOptimization | None) -> dict:
    if local is not None:
        raw = deepcopy(raw)
        optimization = raw.setdefault("optimization", {})
        if local.composite_v_max is not None and "composite_v_max" not in optimization:
            # A legacy material was calibrated relative to its original loading limit.
            materials = raw.setdefault("materials", {})
            if materials.get("porosity_reference_fraction") is None:
                old_max = optimization.get("v_max", DEFAULTS["optimization"]["v_max"])
                materials["porosity_reference_fraction"] = old_max or 0.8
        optimization.update(v_min=local.v_min, v_min_mode=local.v_min_mode)
        if local.v_max is not None:
            optimization["v_max"] = local.v_max
        if local.composite_v_max is not None:
            optimization.update(composite_v_max=local.composite_v_max, allow_pure_diamond=local.allow_pure_diamond)
        elif "composite_v_max" in optimization:
            # Older clients only send the overall limit. Keep the saved matrix
            # cap when enabling inserts and accept their original fixed-pure recipe.
            if local.v_min == local.v_max == 1.0:
                optimization.pop("composite_v_max")
                optimization.pop("allow_pure_diamond", None)
            elif local.v_max == 1.0:
                optimization["allow_pure_diamond"] = True
            else:
                optimization.update(composite_v_max=local.v_max, allow_pure_diamond=False)
        p2 = optimization.setdefault("problem2", {})
        p2.pop("levels", None)
        if local.problem2 is not None:
            p2["levels"] = local.problem2.levels
            if "xy_gradient" in local.problem2.model_fields_set:
                if local.problem2.xy_gradient is None:
                    p2.pop("xy_gradient", None)
                else:
                    p2["xy_gradient"] = local.problem2.xy_gradient.model_dump()
        if "quantize_levels" in local.model_fields_set:
            raw.setdefault("output", {})["quantize_levels"] = local.quantize_levels
    return load_config(None, raw).raw


def diamond_controls(optimization: dict) -> dict:
    defaults = DEFAULTS["optimization"]
    v_min = optimization.get("v_min", defaults["v_min"])
    v_max = optimization.get("v_max", defaults["v_max"])
    mode = optimization.get("v_min_mode", defaults["v_min_mode"])
    levels = optimization.get("problem2", {}).get("levels")
    composite = optimization.get("composite_v_max")
    separate = ({"composite_v_max": composite, "allow_pure_diamond": optimization.get("allow_pure_diamond", False)}
                if composite is not None else {})
    if separate:
        v_max = 1.0 if separate["allow_pure_diamond"] else composite
    if levels is None:
        try:
            levels = default_diamond_levels(float(v_min), float(composite if separate else v_max), mode,
                                            allow_pure_diamond=separate.get("allow_pure_diamond", False))
        except (TypeError, ValueError, OverflowError):
            levels = []
    control = optimization.get("problem2", {}).get("xy_gradient")
    if control:
        separate["xy_gradient"] = control
    return {"v_min": v_min, "v_max": v_max, "v_min_mode": mode, "levels": levels, **separate}


def operating_upload(upload: UploadFile, folder: Path):
    name = Path(upload.filename or "operating").name
    data = upload.file.read(MAX_MATERIALS + 1)
    if len(data) > MAX_MATERIALS:
        raise HTTPException(413, "Operating files are limited to 1 MiB.")
    return parse_operating(name, data, folder)


def parse_operating(name, data, folder, *, standalone=False):
    checksum = hashlib.sha256(data)
    try:
        metadata = read_case_config(folder / "step.json")
        spec = parse_document(name, data, metadata, standalone=standalone)
        if not standalone and spec.mesh.family != "tet":
            raise ValueError("Structured blocks are only supported in standalone CFD.")
        if not standalone and any(s.thermal_models for s in spec.solids.values()):
            raise ValueError("Set solid temperature models on the STEP parts in standalone CFD.")
        if isinstance(spec,LiquidInput) and spec.coolant_models:
            raise ValueError("Configure temperature models on the STEP coolant, not in the operating file.")
        config = read_case_config(folder / "config.json")
        for body in metadata["solids"]:
            tag = str(body["id"])
            part = config.get("cad", {}).get("parts", {}).get(tag, {})
            values = part.get("material")
            if part.get("role") != "fluid" or not values:
                continue
            if isinstance(spec, LiquidInput) and spec.circuits:
                if any(b["mode"] == "vary" for b in part.get("bindings", {}).values()):
                    raise ValueError("Multiple circuits require constant liquid properties.")
                if body["name"] in {loop.fluid_body for loop in spec.circuits}:
                    continue
            if not isinstance(spec, LiquidInput) or body["name"] != spec.fluid_body:
                raise ValueError("The saved liquid coolant must match the operating file's liquid body.")
            link = config.get("plugins", {}).get("thermal_registry", {}).get("profiles", {}).get(tag, {})
            label = link.get("name", "STEP coolant")[:96]
            from optimizer.cht.coolant import compile_coolant, property_at
            from optimizer.cad_setup import CadPart
            bound = CadPart.model_validate(part)
            laws = {b.key:b.law.model_dump(mode="json") for b in bound.bindings.values() if b.mode=="vary"}
            models = compile_coolant(laws,spec.inlet_K)
            values = values.copy()
            notes = [*spec.notes, "Saved STEP coolant replaces file properties · " + label]
            for key,model in models.items():
                alias = "viscosity_Pa_s" if key=="mu" else key
                values[alias] = float(property_at({"coolant_models":models},key,spec.inlet_K))
                notes.append(f"{key}(T) · OpenFOAM polynomial {model['range_K']} K · max sampled error "
                             f"{model['error']:.4%} · inlet {values[alias]:.7g} · confirm conversion before preparing.")
            spec = LiquidInput.model_validate({**spec.model_dump(), "fluid_label": label, "coolant_models":models,
                "density_kg_m3": values["rho"], "k_W_mK": values["k"], "cp_J_kgK": values["cp"],
                "viscosity_Pa_s": values["viscosity_Pa_s"],
                "notes": notes})
            checksum.update(spec.model_dump_json().encode())
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return name, data, spec, checksum.hexdigest()


def shared_defaults(study: Path, standalone=False):
    spec = read_case_config(study / "operating.json")
    return {**thermal_conditions(spec),
            "iterations": 350 if spec["mode"] == "liquid" else 550 if spec["mode"] == "forced-air" else 1600, "runtime_limit_h": 3, "temperature_limit_K": None, "budget_mm3": None,
            "budget_percent": None if standalone else NEW_DESIGN_BUDGET_PERCENT,
            "replay_tolerance_K": 5, "peak_tolerance_K": 0.10, "residual_tolerance": 0.02,
            "energy_tolerance": 0.025}


@dataclass
class RunningStage:
    case: Path
    study: Path
    stage: str
    cancel: Event = field(default_factory=Event)
    message: str = "Queued"


class Workflow:
    def __init__(self, root, lock: Lock, regular_busy):
        self.root = root
        self.lock = lock
        self.regular_busy = regular_busy
        self.active: RunningStage | None = None

    def busy(self, case: Path | None = None) -> bool:
        active = self.active
        return active is not None and (case is None or case == active.case)

    def current(self, case: Path) -> Path | None:
        pointer = case / WORKSPACE / "current.json"
        if not pointer.is_file():
            return None
        id = read_case_config(pointer).get("id")
        if not isinstance(id, str) or len(id) != 12 or any(c not in "0123456789abcdef" for c in id):
            raise HTTPException(422, "Invalid CHT study pointer.")
        return pointer.parent / id

    def _work(self, job: RunningStage, bound: dict, conditions: dict, raw: dict, results: dict):
        started = time.time()
        path = job.study / "stages.json"
        submitted = None
        try:
            progress = lambda value: setattr(job, "message", value)
            submitted = provenance.freeze(
                job.stage, case=job.case, study=job.study, settings=[conditions, raw, bound],
                inputs={"parents_sha256": provenance.digest(results),
                        "conditions_sha256": provenance.digest(conditions),
                        "materials_sha256": provenance.digest(bound.get("materials")),
                        "config_sha256": provenance.digest(raw)})
            atomic_json(job.study / (job.stage + "-submission.json"), submitted)
            shared = bound.get("mesh_kind") in ("shared-tet", "standalone-block")
            if shared and job.stage == "baseline":
                result = shared_baseline(job.case, job.study, bound, conditions, job.cancel, progress)
            elif shared and job.stage.startswith("verify-"):
                result = shared_verify(job.case, job.study, job.stage, bound, conditions, results, job.cancel, progress)
            else:
                result = calculate(job.case, job.study, job.stage, bound, conditions, raw, results, job.cancel, progress)
            if shared and (job.stage == "baseline" or job.stage.startswith("verify-")):
                try:
                    archive_fields(job.case, job.study, job.stage, result, job.cancel, progress)
                except (OSError, ValueError, TimeoutError) as exc:
                    log.exception("Field export failed for %s", job.study.name)
                    result["fields_error"] = str(exc)
            finished = {"status": "done" if result["accepted"] else "unverified", "result": result}
            if result.get("interruption_status"):
                finished.update(status=result["interruption_status"], error=result["interruption_reason"])
        except Cancelled as exc:
            finished = {"status": "cancelled", "error": str(exc)}
        except Exception as exc:
            log.exception("CHT stage %s failed for %s", job.stage, job.study.name)
            finished = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
        with self.lock:
            try:
                phases = read_case_config(path) if path.is_file() else {}
                phases[job.stage] = finished
                atomic_json(path, phases)
                if (self.root() / MARKER).exists():
                    saved = finished.get("result", {}).get("summary")
                    out = (job.case / saved).parent if saved else job.study / job.stage
                    if out.is_dir() and out.resolve().is_relative_to(job.case.resolve()):
                        from optimizer.cht.solver import IMAGE
                        if submitted and "result" in finished:
                            try:
                                provenance.publish(out, submitted, finished["status"],
                                                   solver="Thego FEM" if saved else IMAGE)
                            except (OSError, ValueError) as exc:
                                log.exception("Could not publish CHT calculation record")
                                finished["record_error"] = str(exc)
                                atomic_json(path, phases)
                                return
                        record_tools(out, "Thego FEM" if saved else "OpenFOAM", started,
                                     status=finished["status"])
                    if finished["status"] == "done":
                        finish_stage(self.root(), job.case.name, job.study.name, job.stage)
            finally:
                self.active = None

    def _prepare_shared(self, job: RunningStage):
        state = {"id": job.study.name, "status": "done"}
        try:
            setup = job.study / "setup.json"
            if setup.is_file() and (parent := read_case_config(setup).get("reuse")):
                job.message = "Copying an accepted mesh"
                cfd_setup.copy_mesh(job.study, parent, job.cancel)
            prepare_shared(job.case, job.study, job.cancel, lambda value: setattr(job, "message", value))
            if setup.is_file():
                cfd_setup.finish_review(job.study)
            if job.cancel.is_set():
                raise Cancelled("Mesh preparation cancelled.")
        except Cancelled as exc:
            state.update(status="cancelled", error=str(exc))
        except Exception as exc:
            log.exception("Shared CHT mesh failed for %s", job.study.name)
            state.update(status="error", error=f"{type(exc).__name__}: {exc}")
        with self.lock:
            try:
                if state["status"] == "done":
                    atomic_json(job.study.parent / "current.json", {"id": job.study.name})
                atomic_json(job.study.parent / "shared-preparation.json", state)
            finally:
                self.active = None

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api/cht-workflow")

        def change_study(case, body, request):
            require_workbench_origin(request)
            folder = case_folder(self.root(), case)
            ProjectStore(self.root()).writable_case(case)
            current = self.current(folder)
            if self.busy() or self.regular_busy():
                raise HTTPException(409, "Wait for the active job before switching studies.")
            if body.current != (current.name if current else None):
                raise HTTPException(409, "The active study changed. Refresh before continuing.")
            return folder

        @router.post("/{case}/derive", status_code=201)
        def derive(case: str, body: DeriveStudy, request: Request):
            with self.lock, CASE_LOCK:
                folder = change_study(case, body, request)
                try:
                    return branches.derive(folder, body.source, body.budget_percent,
                                           lambda raw: baseline_config(raw, body.optimization))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, BadZipFile, subprocess.CalledProcessError) as exc:
                    raise HTTPException(422, f"Cannot reuse this baseline. {exc}") from exc

        @router.post("/{case}/select")
        def select(case: str, body: StudySelection, request: Request):
            with self.lock, CASE_LOCK:
                folder = change_study(case, body, request)
                try:
                    if not any(row["id"] == body.source for row in branches.catalogue(folder)):
                        raise ValueError("Study not available for this case.")
                    study = branches.workspace(folder, body.source)
                    branches.verify_branch(study)
                    if branches.read(study/"binding.json")["source_sha256"] != digest(folder/"source.step"):
                        raise ValueError("The STEP source changed.")
                    atomic_json(study.parent/"current.json", {"id":study.name})
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    raise HTTPException(422, str(exc)) from exc
                return {"id":study.name}

        @router.get("/{case}")
        def status(case: str):
            with self.lock, CASE_LOCK:
                folder = case_folder(self.root(), case)
                study = self.current(folder)
                prep = folder / WORKSPACE / "shared-preparation.json"
                preparing = read_case_config(prep) if prep.is_file() else {}
                task = self.active if self.busy(folder) else None
                if task is not None and task.stage == "bind-shared":
                    preparing.update(status="running", message=task.message)
                elif preparing.get("status") == "running":
                    preparing.update(status="error", error="Mesh preparation was interrupted. Review the operating file to retry.")
                if study is None:
                    return {"bound": False, "setup_available": True, "busy": task is not None, "preparation": preparing, "studies":branches.catalogue(folder)}
                state = read_case_config(study / "binding.json")
                grid = study / "mother.npz"
                path = study / "stages.json"
                stages = read_case_config(path) if path.is_file() else {}
                baseline = stages.get("baseline", {}).get("result", {})
                reviewable = state.get("mesh_kind") == "shared-tet" and drift_review.eligible(baseline)
                manual = reviewable and (study / "drift-review.json").is_file()
                shared = state.get("mesh_kind") in ("shared-tet", "standalone-block")
                config = study / "shared-config.json" if shared else folder / "config.json"
                snapshot = study / "config-snapshot.json"
                active_baseline = task is not None and task.study == study and task.stage == "baseline"
                if (active_baseline or manual or stages.get("baseline", {}).get("status") == "done") and snapshot.is_file():
                    config = snapshot
                raw = read_case_config(config)
                optimization = raw.get("optimization", {})
                parts = raw.get("cad", {}).get("parts", {})
                roles = {name: parts.get(str(tag), {}).get("role") for name, tag in state["tags"].items()}
                metadata = read_case_config(folder / "step.json")
                volumes = study_part_volumes_mm3(metadata, state)
                limits = tuple((name, limit) for name in state["solids"]
                               if (limit := parts.get(str(state["tags"][name]), {}).get("design_z_max_mm")) is not None)
                try:
                    eligible = state.get("solid_volumes_mm3", {}) if not limits else {}
                    if grid.is_file() and (limits or "solid_volumes_mm3" not in state):
                        grid_key = grid, state["mother_sha256"], tuple(state["tags"].items()), tuple(state["solids"])
                        if "solid_volumes_mm3" not in state:
                            state["solid_volumes_mm3"] = stored_solid_volumes_mm3(*grid_key)
                        eligible = stored_solid_volumes_mm3(*grid_key, limits) if limits else state["solid_volumes_mm3"]
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise HTTPException(422, "The bound design volumes could not be read.") from exc
                task = self.active if self.busy(folder) else None
                if task and task.study == study:
                    if task.stage in STAGES:
                        stages[task.stage] = {"status": "running", "message": task.message}
                lineage = None
                if (study/"derived.json").is_file():
                    metadata = branches.read(study.resolve()/"derived.json")
                    lineage = {k:metadata[k] for k in ("baseline","iteration","can_verify")}
                return {"bound": True, "setup_available": True, "id": study.name, "binding": state, "stages": stages,
                        "reviewable": reviewable, "manual_drift": manual,
                        "mesh_accepted": (study/"mesh-accepted.json").is_file(),
                        "studies": branches.catalogue(folder),
                        "derived": lineage,
                        "problem1_diagnostic": diagnosis_for_study(self.root(), folder, study.name),
                        **diamond_controls(optimization), "quantize_levels": raw.get("output", {}).get("quantize_levels"),
                        "busy": task is not None, "convergence_window": 50 if shared else WINDOW,
                        "default_residual_tolerance": RESIDUAL_TOLERANCE,
                        "design_parts_volumes_mm3": volumes, "eligible_volumes_mm3": eligible,
                        "design_regions": [name for name in state["solids"] if roles[name] == "heatsink"],
                        "monitor_regions": [name for name in state["solids"] if roles[name] == "chip"
                                            or (state.get("study_type") == "standalone" and
                                                parts[str(state["tags"][name])].get("power_W"))],
                        "total_power_W": sum(part.get("power_W") or 0 for part in parts.values()),
                        "conditions": read_case_config(study / "conditions.json") if (study / "conditions.json").exists() else None,
                        "defaults": shared_defaults(study, state.get("study_type") == "standalone") if shared else None, "preparation": preparing,
                        "operating_source": read_case_config(study / "operating-source.json") if shared else None}

        @router.post("/{case}/operating/preview")
        def preview_operating(case: str, file: UploadFile, request: Request):
            require_workbench_origin(request)
            folder = case_folder(self.root(), case)
            name, data, spec, checksum = operating_upload(file, folder)
            return {"filename": name, "sha256": hashlib.sha256(data).hexdigest(), "confirmation": checksum, "operating": spec.model_dump(mode="json")}

        @router.post("/{case}/operating/prepare", status_code=202)
        def prepare_operating(case: str, file: UploadFile, request: Request, expected: str = Form()):
            require_workbench_origin(request)
            with self.lock, CASE_LOCK:
                folder = case_folder(self.root(), case)
                name, data, spec, checksum = operating_upload(file, folder)
                return begin_mesh(case, folder, (name, data, spec, checksum), expected)

        def begin_mesh(case, folder, ready, expected, setup=None):
            name, data, spec, checksum = ready
            ProjectStore(self.root()).writable_case(case)
            if checksum != expected:
                raise HTTPException(409, "The file or saved coolant changed after preview. Review it again.")
            original = read_case_config(folder / "step.json")
            if original["sha256"] != digest(folder / "source.step"):
                raise HTTPException(409, "The STEP source changed. Import it again.")
            source_config = read_case_config(folder / "config.json")
            bounds = diamond_controls(source_config.get("optimization", {}))
            bounds["problem2"] = {"levels": bounds.pop("levels")}
            try:
                raw, regions = stage_config(spec, original, source_config["name"], bounds, source_config=source_config)
                load_config(None, raw)
            except (ValueError, TypeError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
            study = folder / WORKSPACE / uuid.uuid4().hex[:12]
            if self.busy() or self.regular_busy():
                raise HTTPException(409, "Wait for the current solve or mesh preparation.")
            receipt = study.parent / "shared-preparation.json"
            previous = read_case_config(receipt) if receipt.is_file() else {}
            prior_id = previous.get("id", "")
            source = {"filename": name, "sha256": hashlib.sha256(data).hexdigest(), "step_sha256": original["sha256"]}
            if checksum != source["sha256"]:
                source["confirmation"] = checksum
            if not setup and previous.get("status") in ("error", "running") and re.fullmatch(r"[0-9a-f]{12}", prior_id):
                candidate = study.parent / prior_id
                if (not candidate.is_symlink() and native_mesh_ready(candidate / "mesh") and
                        read_case_config(candidate / "operating-source.json") == source and
                        read_case_config(candidate / "operating.json") == spec.model_dump(mode="json")):
                    study = candidate
            if not study.is_dir():
                study.mkdir(parents=True)
                (study / "operating-input").write_bytes(data)
                atomic_json(study / "operating-source.json", source)
                atomic_json(study / "operating.json", spec.model_dump(mode="json"))
                atomic_json(study / "regions.json", regions)
            if setup:
                atomic_json(study / "setup.json", setup)
            atomic_json(study / "shared-config.json", raw)
            atomic_json(receipt, {"id": study.name, "status": "running"})
            job = RunningStage(folder, study, "bind-shared", message="Preparing shared mesh")
            self.active = job
            try:
                Thread(target=self._prepare_shared, args=(job,), daemon=True).start()
            except RuntimeError as exc:
                self.active = None
                atomic_json(study.parent / "shared-preparation.json", {"id": study.name, "status": "error"})
                raise HTTPException(503, "Unable to start the shared mesh worker.") from exc
            return {"id": study.name}

        cfd_setup.install(router, self, parse_operating, begin_mesh)
        cfd_series.install(router, self)

        @router.post("/{case}/materials/import")
        def preview_materials(case: str, request: Request, table: UploadFile | None = None):
            require_workbench_origin(request)
            folder = case_folder(self.root(), case)
            study = self.current(folder)
            if study is None:
                raise HTTPException(409, "Bind the mesh files before importing region materials.")
            state = read_case_config(study / "binding.json")
            raw = read_case_config(folder / "config.json")
            settings = study / "conditions.json"
            conditions = read_case_config(settings) if settings.is_file() else {}
            try:
                if table is None:
                    catalogue = state.get("materials")
                    if not catalogue:
                        raise HTTPException(404, "This binding has no legacy materials table.")
                else:
                    with tempfile.TemporaryDirectory(prefix="thego-materials-") as tmp:
                        path = Path(tmp) / "materials.csv"
                        store_upload(table, path, MAX_MATERIALS)
                        catalogue = materials(path)
                parts = import_parts(raw, state, catalogue, conditions)
                if table is not None and (self.root() / MARKER).is_file():
                    with CASE_LOCK:
                        ProjectStore(self.root()).writable_case(case)
                        preserve_upload(folder, table.filename, table.file)
                return {"parts": parts}
            except (OSError, ValueError, KeyError) as exc:
                raise HTTPException(422, f"Could not import STEP materials. {exc}") from exc

        @router.post("/{case}/bind", status_code=201)
        def bind_inputs(case: str, mesh: UploadFile, mother: UploadFile, request: Request,
                        materials: UploadFile | None = None):
            require_workbench_origin(request)
            slots = ((mesh, "strict.tar.gz", MAX_ARCHIVE), (mother, "mother.msh.gz", MAX_ARCHIVE))
            with self.lock, CASE_LOCK:
                folder = case_folder(self.root(), case)
                ProjectStore(self.root()).writable_case(case)
                study = folder / WORKSPACE / uuid.uuid4().hex[:12]
                if self.busy() or self.regular_busy():
                    raise HTTPException(409, "Wait for the current solve or binding to finish.")
                self.active = RunningStage(folder, study, "bind")
            published = False
            try:
                study.mkdir(parents=True)
                for upload, name, limit in slots:
                    store_upload(upload, study / name, limit)
                table = study / "materials.csv" if materials is not None else None
                if table is not None:
                    store_upload(materials, table, MAX_MATERIALS)
                atomic_json(study / "input-names.json", {name: Path(upload.filename or name).name
                                                          for upload, name, _ in slots})
                state = bind(folder, study, *(study / name for _, name, _ in slots), table)
                wall_geometry(study, state)
                with self.lock:
                    atomic_json(study.parent / "current.json", {"id": study.name})
                published = True
            except (OSError, ValueError, KeyError, tarfile.TarError) as exc:
                raise HTTPException(422, f"Could not bind this mesh bundle. {exc}") from exc
            finally:
                with self.lock:
                    try:
                        if not published and study.is_dir():
                            shutil.rmtree(study)
                    finally:
                        self.active = None
            return {"id": study.name, "binding": state}

        @router.post("/{case}/accept-drift")
        def accept_drift(case: str, expected: str, request: Request):
            require_workbench_origin(request)
            with self.lock, CASE_LOCK:
                ProjectStore(self.root()).writable_case(case)
                study = self.current(case_folder(self.root(), case))
                if not study or study.name != expected or self.busy() or self.regular_busy():
                    raise HTTPException(409, "Refresh and wait for an idle study.")
                path = study / "drift-review.json"
                phase = read_case_config(study / "stages.json").get("baseline", {})
                if (path.exists() or phase.get("status") != "unverified"
                        or read_case_config(study / "binding.json").get("mesh_kind") != "shared-tet"):
                    raise HTTPException(409, "This baseline cannot be reviewed.")
                try:
                    atomic_json(path, drift_review.decision(study, phase["result"]))
                except (KeyError, OSError, ValueError) as exc:
                    raise HTTPException(422, str(exc)) from exc
                return {"manual_drift": True}

        @router.post("/{case}/start/{stage}", status_code=202)
        def start(case: str, stage: str, request: Request, conditions: Conditions | None = None,
                  expected: str | None = None):
            require_workbench_origin(request)
            if stage not in STAGES:
                raise HTTPException(404, "Unknown CHT stage.")
            with self.lock, CASE_LOCK:
                folder = case_folder(self.root(), case)
                ProjectStore(self.root()).writable_case(case)
                if self.busy() or self.regular_busy():
                    raise HTTPException(409, "A solve or mesh binding is already in progress.")
                study = self.current(folder)
                if study is None:
                    raise HTTPException(409, "Bind the mesh files first.")
                if expected is not None and study.name != expected:
                    raise HTTPException(409, "The active study changed. Refresh before starting.")
                if (study / "derived.json").exists():
                    try:
                        branches.verify_branch(study.resolve())
                        if stage.startswith("verify-") and not read_case_config(study/"derived.json")["can_verify"]:
                            raise ValueError("Original CFD checkpoint fields unavailable for verification.")
                    except (ValueError, KeyError, OSError, TypeError) as exc:
                        raise HTTPException(422, str(exc)) from exc
                state = read_case_config(study / "binding.json")
                if state.get("study_type") == "standalone" and stage != "baseline":
                    raise HTTPException(409, "Standalone CFD cannot feed optimisation or verification.")
                original = read_case_config(folder / "step.json")
                if original.get("sha256") != state["source_sha256"] or digest(folder / "source.step") != state["source_sha256"]:
                    raise HTTPException(409, "The STEP source changed. Bind a matching mesh bundle.")
                path = study / "stages.json"
                phases = read_case_config(path) if path.is_file() else {}
                completed = {name: info["result"] for name, info in phases.items() if info["status"] == "done"}
                if (study / "drift-review.json").is_file():
                    copper = phases["baseline"]["result"]
                    try:
                        drift_review.reviewed(study, copper)
                    except (KeyError, ValueError, OSError) as exc:
                        raise HTTPException(409, str(exc)) from exc
                    completed["baseline"] = copper
                if stage in completed:
                    raise HTTPException(409, "This stage already completed. Bind another study to rerun it.")
                config_file = study / "config-snapshot.json"
                conditions_file = study / "conditions.json"
                materials_file = study / "materials-snapshot.json"
                if stage == "baseline":
                    if (study / "continuation.json").is_file():
                        raise HTTPException(409, "Open Continue from checkpoint to create a new attempt with frozen inputs.")
                    if conditions is None:
                        raise HTTPException(422, "Enter the steady CHT conditions.")
                    try:
                        if conditions.study_id and conditions.study_id != study.name:
                            raise HTTPException(409, "The current study changed. Refresh the workbench.")
                        if state.get("requires_review") or (study/"setup.json").is_file():
                            if conditions.study_id != study.name:
                                raise HTTPException(409, "Confirm the current mesh first.")
                            cfd_setup.require_approval(folder, study)
                        inputs = conditions.snapshot_inputs()
                        if (state.get("study_type") != "standalone" and state.get("mesh_kind") in ("shared-tet", "standalone-block") and inputs.get("budget_percent") is None
                                and inputs.get("budget_mm3") is None):
                            inputs["budget_percent"] = NEW_DESIGN_BUDGET_PERCENT
                        settings = freeze_study_budget(inputs, original, state)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from exc
                    shared = state.get("mesh_kind") in ("shared-tet", "standalone-block")
                    if not shared and (not has_junction_target(settings) or settings["budget_mm3"] is None):
                        raise HTTPException(422, "Enter both optimisation limits for the strict mesh study.")
                    raw = read_case_config(study / "shared-config.json" if shared else folder / "config.json")
                    operating = read_case_config(study / "operating.json") if shared else None
                    if operating is not None:
                        thermal = thermal_conditions(operating)
                        if (settings["radiation"] != thermal["radiation"] or settings["gravity"] != thermal["gravity"] or
                                abs(settings["ambient_K"] - thermal["ambient_K"]) > 1e-9):
                            raise HTTPException(422, "Thermal inputs must match the confirmed operating file.")
                    try:
                        raw = baseline_config(raw, conditions.optimization)
                        state["materials"] = material_snapshot(raw, original, state, settings, operating=operating)
                        validate_conditions(folder, study, state, settings, raw)
                    except (ValueError, OSError, KeyError, TypeError) as exc:
                        raise HTTPException(422, str(exc)) from exc
                    atomic_json(config_file, raw)
                    atomic_json(conditions_file, settings)
                    atomic_json(materials_file, state["materials"])
                else:
                    required = stage.removeprefix("verify-") if stage.startswith("verify-") else "baseline"
                    if required not in completed:
                        raise HTTPException(409, f"Complete {required} first.")
                    if conditions is not None and conditions.optimization is not None:
                        raise HTTPException(409, "This study uses the optimization limits frozen at baseline.")
                    settings = read_case_config(conditions_file)
                    raw = read_case_config(config_file)
                    if stage in ("problem1", "problem2"):
                        try:
                            load_config(None, raw)
                        except ConfigError as exc:
                            raise HTTPException(422, str(exc)) from exc
                    if materials_file.is_file():
                        state["materials"] = read_case_config(materials_file)
                job = RunningStage(folder, study, stage)
                self.active = job
                try:
                    Thread(target=self._work, args=(job, state, settings, raw, completed), daemon=True).start()
                except RuntimeError as exc:
                    self.active = None
                    raise HTTPException(503, "Unable to start the CHT worker.") from exc
            return {"id": study.name, "stage": stage}

        @router.post("/{case}/cancel")
        def stop(case: str, request: Request, expected: str | None = None):
            require_workbench_origin(request)
            with self.lock, CASE_LOCK:
                folder = case_folder(self.root(), case)
                if not self.busy(folder) or self.active.stage == "bind":
                    raise HTTPException(409, "No CHT solve is active for this case.")
                if expected and (self.active.study.name != expected or self.active.stage != "baseline"):
                    raise HTTPException(409, "The active solve changed.")
                self.active.cancel.set()
            return {"ok": True}

        @router.get("/{case}/log/{stage}")
        def log_tail(case: str, stage: str):
            if stage not in STAGES:
                raise HTTPException(404, "Unknown CHT stage.")
            study = self.current(case_folder(self.root(), case))
            path = study / stage / "solver.log" if study else None
            if not path or not path.is_file():
                return {"text": ""}
            with path.open("rb") as fh:
                fh.seek(max(0, path.stat().st_size - 12000))
                return {"text": fh.read().decode("utf-8", errors="replace")}

        return router
