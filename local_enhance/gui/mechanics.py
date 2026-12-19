"""Project-scoped structural children. Never write to a parent result or its CHT study."""

import hashlib
import json
import logging
import re
import time
import uuid
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import Field, model_validator

from optimizer.cad_mesh import CadMesh
from optimizer.cad_setup import cad_setup
from optimizer.config import load_config
from optimizer.mechanics.from_step import compile_material, mechanical_properties
from .cad_cases import case_folder
from optimizer.cht.binding import digest
from optimizer.cht.shared_mesh import require
from optimizer.cht.solver import Cancelled
from optimizer.mechanics import deck, model, solver, study, laminate
from optimizer.mechanics.design import Search

from . import thermal_sources as thermal
from . import mechanics_checkpoint, mechanical_import
from .mechanics_materials import material_context, matched_revisions
from optimizer.mechanics.review import examine, engineering_check, select_fields
from . import provenance
from .cases import atomic_json, require_workbench_origin
from .colab_transport import ConnectionLost
from .mechanics_cloud import execute
from .projects import CASE_LOCK, ProjectStore
from .run_history import SUMMARIES, find_run


class Parent(model.Input):
    path: str
    iteration: int | None = None
    source: thermal.ThermalSource = "final"


class FieldSelection(model.Input):
    material: model.Material
    varying: list[str] = Field(max_length=12)
    at_K: model.Positive
    reference_K: model.Positive


class MaterialReview(Parent):
    reference_K: model.Positive
    mesh: str
    materials: dict[int, dict] = Field(max_length=2000)
    frozen_cte: Literal["rebase", "keep"] = "rebase"
    exact: bool = False


class Submission(Parent):
    review_stamp: str | None = Field(None, pattern="^[a-f0-9]{64}$", exclude_if=lambda v: v is None)
    settings: model.Settings
    search: Search = Field(default_factory=Search)
    execution: Literal["local", "colab"] = "local"
    session: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,64}$")
    cores: int = Field(default=2, ge=1, le=32)

    @model_validator(mode="after")
    def supported(self):
        if self.settings.linear_solver != "default":
            require(self.execution == "local" and self.search.kind == "saved",
                    "Use a saved thermal field and local CPU for Iterative Cholesky.")
        pinned = self.settings.parent
        require(pinned is None or (pinned.path, pinned.iteration, pinned.source) ==
                (self.path, self.iteration, self.source), "Saved inputs belong to a different thermal parent.")
        if any(m.orthotropic or m.norton for m in self.settings.materials.values()):
            require(self.search.kind=="saved" and self.execution=="local",
                    "Advanced constitutive models are enabled for local saved-design analysis only.")
        if self.execution == "colab":
            require(self.session and self.search.kind == "saved", "Select a saved design and a Colab session.")
        require(
            self.search.kind == "saved" or self.source == "final",
            "New designs start from a saved final design.",
        )
        require(
            not self.search.verify or self.search.kind == "problem3", "Select Problem 3 for joint verification."
        )
        return self


def resolve_parent(root, body):
    if body.iteration is not None:
        return thermal.Inputs.for_checkpoint(root, body.path, body.iteration, body.source)
    summary = find_run(root, body.path)
    return thermal.Inputs(
        ProjectStore(root).folder(Path(body.path).parts[1]), summary.parent, SUMMARIES[summary.name]
    )


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def record_files(folder):
    return {
        name: digest(folder / name)
        for name in (
            "fields.npz",
            "solve.inp",
            "solve.dat",
            "solve.frd",
            "solve.sta",
            "solve.log",
            "iterative/solve.inp",
            "iterative/solve.log",
            "iterative/solve.dat",
            "iterative/solve.frd",
            "iterative/solve.sta",
            "recheck/solve.dat",
            "recheck/solve.frd",
            "recheck/solve.sta",
            "recheck/fields.npz",
            "recheck/solve.inp",
            "cfd/thermal-audit.json",
            *(p.name for p in folder.glob("vd_final_*.csv")),
        )
        if (folder / name).is_file()
    }


def entry(case, project, path):
    data = json.loads(path.read_text())
    cfg = data["request"]
    m = data["prediction"]
    return {
        "id": data["id"],
        "case": case.name,
        "project_id": project,
        "kind": "mechanics",
        "study": data["study"],
        "mode": cfg["search"]["kind"],
        "name": data["label"],
        "path": f"cases/{case.name}/mechanics/{data['id']}",
        "mtime": path.stat().st_mtime,
        "execution": cfg["execution"],
        "parent": cfg["path"],
        "metrics": m,
        "verdict": data["verdict"],
        "comparison": data["comparison"],
        "demo": cfg["settings"]["basis"] == "demo",
    }


def history(root):
    rows = []
    for case, project in ProjectStore(root).catalog():
        base = case / "mechanics"
        if base.is_symlink():
            continue
        for path in base.glob("*/analysis.json"):
            if (
                path.is_symlink()
                or path.parent.is_symlink()
                or not re.fullmatch("[0-9a-f]{32}", path.parent.name)
            ):
                continue
            try:
                row = entry(case, project, path)
                require(row["id"] == path.parent.name, "Invalid child result identity.")
            except (ValueError, KeyError, TypeError, OSError):
                logging.getLogger(__name__).warning("Unreadable structural archive %s", path.parent.name)
                continue
            rows.append(row)
    return sorted(rows, key=lambda r: -r["mtime"])


def fields(folder, report, recheck):
    key = ("recheck/" if recheck else "") + "fields.npz"
    path = folder / key
    require(
        key in report["files"] and path.resolve() == path and digest(path) == report["files"][key],
        "Returned field data are missing or changed.",
    )
    with np.load(path, allow_pickle=False) as f:
        cells = f["cells"]
        ids = f["triangles"]
        tags = f["tags"]
        # Project element values onto nodes independently per material entity.
        values = {key: [] for key in ("vm", "principal", "minimum", "strain", "vd")}
        ordered = np.argsort(tags)
        for tag in np.unique(tags):
            sel = f["entity"] == tag
            vertices = cells[sel].ravel()
            faces = ids[ordered[tags[ordered] == tag]]
            count = np.bincount(vertices, minlength=len(f["points"]))
            for k, target in values.items():
                avg = np.bincount(vertices, np.repeat(f[k][sel], 4), minlength=len(count)) / np.maximum(
                    1, count
                )
                target.extend(avg[faces].mean(axis=1).tolist())
        low = f["minimum"]
        xyz, disp, entity = f["points"], f["U"], f["entity"]
        stats = report["verification"]["metrics"] if recheck else report["prediction"]
        markers = {
            k: [
                {
                    "point": xyz[cells[i]].mean(axis=0).tolist(),
                    "delta": disp[cells[i]].mean(axis=0).tolist(),
                    "tag": int(entity[i]),
                }
            ]
            for k, i in [
                ("vm", stats["vm_element"] - 1),
                ("principal", stats["principal_element"] - 1),
                ("minimum", low.argmin()),
            ]
        }
        markers["warp"] = [
            {
                "point": xyz[i - 1].tolist(),
                "delta": disp[i - 1].tolist(),
                "tag": int(report["request"]["settings"]["lid_face"].split(":")[0]),
            }
            for i in stats["warp_nodes"]
        ]
        return {
            "markers": markers,
            "points": f["points"].tolist(),
            "triangles": ids[ordered].tolist(),
            "tags": tags[ordered].tolist(),
            "U": f["U"].tolist(),
            "T": f["T"].tolist(),
            "lid": f["lid"].tolist(),
            "warp": f["warp"].tolist(),
            "fixed": f["fixed"].tolist(),
            "fields": values,
        }


class Manager:
    def __init__(self, root):
        self.root = root
        self.lock = Lock()
        self.active = {}
        self.stops = {}

    def busy(self, case=None):
        with self.lock:
            return any(
                (case is None or job["case"] == case) and job["status"] in ("running", "waiting") for job in self.active.values()
            )

    def folder(self, case, uid):
        require(re.fullmatch("[a-f0-9]{32}", uid), "Bad analysis ID.")
        data = ProjectStore(self.root()).folder(case).resolve() / "mechanics"
        require(not data.is_symlink() and not (data / uid).is_symlink(), "Invalid analysis directory.")
        return data / uid

    def launch(self, body, uid=None):
        engineering_check(body.settings)
        files = resolve_parent(self.root(), body)
        case = files.case.name
        project = ProjectStore(self.root()).owner(case)
        if body.search.kind != "saved":
            ProjectStore(self.root()).writable(project)
        resume = bool(uid)
        uid = uid or uuid.uuid4().hex
        target = self.folder(case, uid)
        pending = target.with_name(".pending-" + uid)
        require(not pending.is_symlink(), "Invalid working directory.")
        with self.lock:
            if uid in self.active and self.active[uid]["status"] in ("running", "done"):
                return self.active[uid].copy()
            if any(t["status"] == "running" for t in self.active.values()):
                raise HTTPException(409, "Another mechanical study is running.")
            if not resume:
                pending.mkdir(mode=0o700, parents=True)
            else:
                require(body.execution == "colab" and pending.is_dir(), "No recoverable Colab job.")
            row = {
                "id": uid,
                "status": "running",
                "case": case,
                "project_id": project,
                "started": time.time(),
                "log": [],
            }
            self.active[uid] = row
            stop = self.stops[uid] = Event()

        def progress(message):
            with self.lock:
                row["log"].append(str(message)[:600])
                row["log"] = row["log"][-80:]

        def remote(path):
            identity = {
                "id": uid,
                "project": project,
                "case": case,
                "parent": body.path,
                "cores": body.cores,
                "request": fingerprint(body.model_dump(mode="json")),
            }
            return execute(path, body.session, identity, stop, progress)

        def work():
            try:
                progress("Checking source, mesh and thermal load")
                config = body.model_dump(mode="json")
                receipt = pending / "submission.json"
                if not resume:
                    atomic_json(receipt, provenance.freeze(body.source, case=files.case,
                                settings=body.model_dump(mode="json", exclude={"session"}),
                                inputs={"source": body.path, "iteration": body.iteration, "hashes": dict(files.hashes)},
                                location="Colab" if body.execution == "colab" else "Local"))
                atomic_json(pending / "request.json", config)
                thermal_design = mechanics_checkpoint.resolve(files, body)
                initial = thermal_design.report
                progress("Assembling C3D4 materials and restraints")
                result = study.run(
                    pending,
                    files,
                    thermal_design,
                    body,
                    stop,
                    progress,
                    remote if body.execution == "colab" else None,
                )
                label = body.search.kind.replace("problem", "Problem ").capitalize()
                if body.search.kind == "saved":
                    label = body.source.capitalize()
                elif body.search.kind.startswith("problem"):
                    label += " · " + body.search.symmetry.upper()
                study_id = files.link["study_id"] if files.link else None
                comparison = fingerprint(
                    {
                        "settings": config["settings"],
                        "study": study_id,
                        "heat_load": initial["local_thermal_load_sha256"],
                        "mesh": body.settings.mesh,
                        "model": thermal_design.backend.cfg.raw["cad"],
                        "levels": thermal_design.backend.cfg.levels,
                        "field": "CFD" if body.source in ("baseline", "verification") else "FEM",
                    }
                )
                result.update(
                    id=uid,
                    project_id=project,
                    case=case,
                    study=study_id,
                    label=label,
                    request=config,
                    source=initial,
                    inputs=files.hashes,
                    comparison=comparison,
                    files=record_files(pending),
                )
                from .storage_catalog import record_tools
                record_tools(pending, "CalculiX", row["started"], version=result["engine"].get("version"),
                             location=body.execution, cores=body.cores)
                atomic_json(pending / "analysis.json", result)
                if receipt.is_file():
                    provenance.publish(pending, json.loads(receipt.read_text()), "done",
                                       solver="CalculiX " + str(result["engine"].get("version", "Unknown")),
                                       metrics={"thermal_inputs": files.hashes, "comparison": comparison})
                with CASE_LOCK:
                    require(
                        self.folder(case, uid) == target and ProjectStore(self.root()).owner(case) == project,
                        "The source project changed during analysis.",
                    )
                    with self.lock:
                        study.check(stop)
                        pending.rename(target)
                        row.update(status="done", verdict=result["verdict"])
                progress("Archived in the original project")
            except Exception as exc:  # noqa: BLE001 - worker must report terminal status
                status = (
                    "cancelled"
                    if isinstance(exc, Cancelled)
                    else "waiting"
                    if isinstance(exc, ConnectionLost)
                    else "failed"
                )
                detail = str(exc)[:1000] or type(exc).__name__
                try:
                    atomic_json(pending / "failure.json", {"status": status, "error": detail})
                finally:
                    with self.lock:
                        row.update(status=status, error=detail)

        Thread(target=work, name="mechanics-" + uid, daemon=True).start()
        return row.copy()


def router(manager, get_job):
    api = APIRouter(prefix="/api/mechanics")

    @api.get("")
    def records():
        return history(manager.root())

    def cards_path(extended=False, *, current=False):
        folder = manager.root() / "plugin" / "data" / "mechanics"
        if current:
            folder = folder / "v3"
        elif extended:
            folder = folder / "v2"
        if folder.resolve() != folder:
            raise HTTPException(409, "Unsafe mechanical library path.")
        return folder

    def read_cards():
        result = {}
        roots = (cards_path(), cards_path(True), cards_path(current=True))
        for path in sorted(p for folder in roots for p in folder.glob("*.json")):
            if path.is_symlink() or not re.fullmatch("[a-f0-9]{64}", path.stem):
                continue
            try:
                raw = json.loads(path.read_bytes())
                require(path.stem == fingerprint(raw), "Changed card.")
                result[path.stem] = model.Material.model_validate(raw)
            except (OSError, ValueError) as exc:
                raise HTTPException(409, f"Cannot read mechanical card {path.stem[:8]}.") from exc
        return result

    @api.get("/cards")
    def cards():
        with CASE_LOCK:
            return read_cards()

    mechanical_import.register(api, cards_path, read_cards, fingerprint, CASE_LOCK)

    @api.post("/laminate")
    def laminate_preview(body: laminate.Stack, request: Request):
        require_workbench_origin(request)
        try:
            with CASE_LOCK:
                return laminate.homogenize(body, cards())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/cards/{card_id}/properties")
    def card_properties(card_id: str, reference_K: float):
        with CASE_LOCK:
            material = cards().get(card_id)
            if material is None:
                raise HTTPException(404, "Unknown mechanical revision.")
            try:
                return mechanical_properties(material, card_id, reference_K)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc

    @api.post("/cards")
    def add_card(material: model.Material, request: Request):
        require_workbench_origin(request)
        raw = material.model_dump(mode="json")
        key = fingerprint(raw)
        with CASE_LOCK:
            if key in read_cards():
                return {"id":key}
            current = bool(material.orientation or material.orthotropic_T or material.evidence
                           or material.allowables or len(material.property_sources)>16)
            extended = bool(material.quality or material.property_sources or material.revision
                            or (material.orthotropic and material.orthotropic.cte2_ppm is not None))
            folder = cards_path(extended, current=current)
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / (key + ".json")
            if dest.is_symlink():
                raise HTTPException(409, "Unsafe mechanical card path.")
            if not dest.exists():
                atomic_json(dest, raw)
            elif fingerprint(json.loads(dest.read_bytes())) != key:
                raise HTTPException(409, "Mechanical card changed.")
        return {"id": key}

    @api.get("/jobs")
    def jobs():
        with manager.lock:
            active = [{**j, "log": list(j["log"])} for j in manager.active.values()]
        seen = {r["id"] for r in active}
        for case, proj in ProjectStore(manager.root()).catalog():
            base = case / "mechanics"
            if base.is_symlink():
                continue
            for file in base.glob(".pending-*/request.json"):
                if file.parent.is_symlink() or file.is_symlink() or file.parent.name[9:] in seen:
                    continue
                failure = file.parent / "failure.json"
                try:
                    if failure.is_symlink() or (
                        failure.exists() and json.loads(failure.read_text())["status"] != "waiting"
                    ):
                        continue
                    if json.loads(file.read_text())["execution"] != "colab":
                        continue
                except (OSError, ValueError, KeyError, TypeError):
                    logging.getLogger(__name__).warning("Unreadable pending job %s", file.parent.name)
                    continue
                uid = file.parent.name[9:]
                if re.fullmatch("[0-9a-f]{32}", uid) and uid not in seen and not file.parent.is_symlink():
                    active.append(
                        {
                            "id": uid,
                            "case": case.name,
                            "project_id": proj,
                            "status": "waiting",
                            "log": ["Reconnect the original Colab session."],
                        }
                    )
        return active

    @api.get("/parent/{jid}")
    def parent(jid: str):
        job = get_job(jid)
        f = thermal.Inputs.for_job(job)
        return {
            "path": "cases/" + f.case.name + "/" + f.summary_path.relative_to(f.case).as_posix(),
            "sources": thermal.choices(job),
        }

    @api.post("/setup")
    def setup(parent: Parent, request: Request):
        require_workbench_origin(request)
        try:
            f = resolve_parent(manager.root(), parent)
            grid = CadMesh.open(
                f.track(f.study / "mother.npz" if f.mode == "baseline" else f.run / "cad_mesh.npz")
            )
            if f.mode == "baseline":
                saved = f.read(f.study / "baseline/input-snapshot.json")
                snapshot = saved["conditions"]
                tags = f.read(f.study / "binding.json")["tags"]
                parts = {
                    str(tag): {
                        "role": "heatsink"
                        if name in snapshot["design"]
                        else "chip"
                        if name in snapshot["monitors"]
                        else "fixed"
                    }
                    for name, tag in tags.items()
                }
                if saved.get("uniform"):
                    parts = f.read(f.study / "config-snapshot.json")["cad"]["parts"]
            else:
                parts = f.read(f.run / "config.json")["cad"]["parts"]
            try:
                version = solver.runtime()[2]
            except (ValueError, OSError):
                version = None
            return dict(
                **model.preview(grid, f.read(f.case / "step.json"), parts), version=version, case=f.case.name
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/select-properties")
    def select_properties(body: FieldSelection, request: Request):
        require_workbench_origin(request)
        try:
            return select_fields(body.material, body.varying, body.at_K, body.reference_K)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/material-review")
    def material_review(body: MaterialReview, request: Request):
        require_workbench_origin(request)
        try:
            files = resolve_parent(manager.root(), body)
            view = material_context(files, body, body.reference_K, body.mesh, body.frozen_cte)
            view["matches"] = matched_revisions(cards_path(True), files, body.mesh, view["parts"], cards())
            design = mechanics_checkpoint.resolve(files, body) if body.exact else None
            view["extra"] = examine(view["parts"], body.materials, body.reference_K, design, body.mesh)
            files.verify()
            return view
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/engineering-review")
    def engineering_review(body: Submission, request: Request):
        require_workbench_origin(request)
        try:
            require(body.settings.basis == "engineering", "Select Engineering inputs.")
            engineering_check(body.settings)
            files = resolve_parent(manager.root(), body)
            design = mechanics_checkpoint.resolve(files, body)
            if body.settings.linear_solver == "iterative_cholesky":
                require(len(design.backend.mesh.points_mm) <= study.DIRECT_CHECK_NODES,
                        "Large iterative studies are for sensitivity checks only.")
            missing = deck.preflight(design, body.settings)
            files.verify()
            return {"stamp": fingerprint(body.model_dump(mode="json", exclude={"review_stamp"})),
                    "no_strength": missing}
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/jobs", status_code=202)
    def start(body: Submission, request: Request):
        require_workbench_origin(request)
        try:
            with CASE_LOCK:
                if body.settings.basis == "engineering":
                    engineering_check(body.settings)
                    require(body.review_stamp == fingerprint(body.model_dump(mode="json", exclude={"review_stamp"})),
                            "Review the current engineering inputs before submitting.")
                return manager.launch(body)
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/{case}/{uid}/cancel")
    def cancel(case: str, uid: str, request: Request):
        require_workbench_origin(request)
        with manager.lock:
            row = manager.active.get(uid)
            if not row or row["case"] != case or row["status"] != "running":
                raise HTTPException(409, "Not an active structural job.")
            manager.stops[uid].set()
        return {"requested": True}

    @api.post("/{case}/{uid}/resume")
    def resume(case: str, uid: str, request: Request):
        require_workbench_origin(request)
        try:
            target = manager.folder(case, uid)
            if (target / "analysis.json").is_file():
                return {"id": uid, "status": "done"}
            folder = target.with_name(".pending-" + uid)
            require(
                folder.resolve() == folder and (folder / "request.json").is_file(),
                "No pending cloud submission.",
            )
            failure = folder / "failure.json"
            require(
                not failure.exists() or json.loads(failure.read_text())["status"] == "waiting",
                "Cancelled or failed tasks cannot reconnect.",
            )
            body = Submission.model_validate_json((folder / "request.json").read_bytes())
            require(Path(body.path).parts[1] == case, "Wrong parent case.")
            with CASE_LOCK:
                return manager.launch(body, uid)
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    def library_file(case):
        base = ProjectStore(manager.root()).folder(case).resolve() / "mechanics"
        path = base / "library.json"
        if base.is_symlink() or path.is_symlink():
            raise HTTPException(409, "Invalid library location.")
        return path

    @api.get("/{case}/step-materials")
    def step_materials(case: str, reference_K: float, frozen_cte: Literal["rebase", "keep"] = "rebase"):
        """Compile one consistent saved STEP snapshot without changing a study."""
        if not np.isfinite(reference_K) or reference_K <= 0:
            raise HTTPException(422, "Choose a positive stress-free temperature in K.")
        try:
            with CASE_LOCK:
                folder = case_folder(manager.root(), case)
                cfg = load_config(folder / "config.json")
                meta = json.loads((folder / "step.json").read_text())
                parts = cad_setup(cfg, meta).parts
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(422, f"STEP materials: {exc}") from exc
        available, skipped = {}, {}
        for tag, part in parts.items():
            if part.role == "fluid":
                continue
            try:
                available[tag] = compile_material(part, reference_K, frozen_cte)
            except ValueError as exc:
                skipped[tag] = str(exc)[:250]
        return {"materials": available, "skipped": skipped}

    @api.get("/{case}/step-material/{tag}")
    def step_material(case: str, tag: int, reference_K: float, frozen_cte: Literal["rebase", "keep"] = "rebase"):
        try:
            with CASE_LOCK:
                folder=case_folder(manager.root(),case)
                cfg=load_config(folder/"config.json")
                meta=json.loads((folder/"step.json").read_text())
                part=cad_setup(cfg,meta).parts[tag]
                return compile_material(part, reference_K, frozen_cte)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise HTTPException(422,f"STEP solid {tag}: {exc}") from exc

    @api.get("/{case}/library")
    def library(case: str):
        with CASE_LOCK:
            path = library_file(case)
            if not path.is_file():
                raise HTTPException(404, "No mechanical setup saved for this STEP case.")
            try:
                return model.Settings.model_validate_json(path.read_bytes())
            except (OSError, ValueError) as exc:
                raise HTTPException(409, "Cannot open the saved mechanical settings.") from exc

    @api.post("/{case}/library")
    def save(case: str, settings: model.Settings, request: Request):
        require_workbench_origin(request)
        with CASE_LOCK:
            path = library_file(case)
            path.parent.mkdir(exist_ok=True)
            versions = path.parent / "setups"
            if versions.is_symlink():
                raise HTTPException(409, "Unsafe mechanical setup directory.")
            versions.mkdir(exist_ok=True, mode=0o700)
            raw = settings.model_dump(mode="json")
            try:
                if settings.parent:
                    parent = Parent.model_validate(settings.parent.model_dump())
                    require(resolve_parent(manager.root(), parent).case.name == case, "Wrong setup case.")
                for value in ([json.loads(path.read_bytes())] if path.exists() else []) + [raw]:
                    key = fingerprint(value)
                    version = versions / (key + ".json")
                    require(not version.is_symlink(), "Invalid setup revision.")
                    if version.exists():
                        require(json.loads(version.read_bytes()) == value, "Damaged setup revision.")
                    else:
                        atomic_json(version, value)
                atomic_json(path, raw)
            except (ValueError, KeyError, OSError) as exc:
                raise HTTPException(409, str(exc)) from exc
        return {"saved": True, "revision": key}

    @api.get("/{case}/{uid}")
    def result(case: str, uid: str, field: bool = False, recheck: bool = False):
        try:
            folder = manager.folder(case, uid)
            path = folder / "analysis.json"
            require(not path.is_symlink(), "Unexpected summary path.")
            data = json.loads(path.read_text())
            require(data["id"] == uid and data["case"] == case, "Wrong result identity.")
            return fields(folder, data, recheck) if field else data
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/{case}/{uid}/deck")
    def download(case: str, uid: str):
        folder = manager.folder(case, uid)
        data = result(case, uid)
        path = folder / "solve.inp"
        if path.is_symlink() or digest(path) != data["files"]["solve.inp"]:
            raise HTTPException(409, "Input changed.")
        return FileResponse(path, filename="thego-" + uid[:8] + ".inp")

    return api
