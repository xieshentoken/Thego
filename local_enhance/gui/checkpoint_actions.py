"""Select native baseline checkpoints and freeze inputs for one continuation attempt."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Lock, Thread
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat

from optimizer.cht.continuation import (
    RAY_PROFILE,
    supports_continuation,
    digest,
    manifest,
    verify_restart_mesh,
)
from optimizer.cht.foam_data import patches
from .cases import CASE_LOCK, atomic_json, read_case_config, require_workbench_origin
from .cad_cases import case_folder
from .cht_workflow import RunningStage
from .colab_jobs import ColabRun


class CheckpointSource(BaseModel):
    study: str = Field(pattern=r"^[0-9a-f]{12}$")
    checkpoint: str = Field(
        pattern=r"^baseline(?:-(?:archive|attempt)-[0-9a-f]{8,32})?$"
    )
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_step: int | None = Field(default=None, ge=1)


class RadiationDraft(CheckpointSource):
    emissivity: dict[str, Annotated[FiniteFloat, Field(ge=0, le=1)]] = Field(
        default_factory=dict
    )
    property_source: str = Field(default="", max_length=1200)


class Launch(CheckpointSource):
    request_id: uuid.UUID
    action: Literal["continue", "radiation"]
    location: Literal["local", "colab"]
    ranks: int = Field(default=1, ge=1, le=64)
    steps: int = Field(ge=1, le=20000)
    save_every: int = Field(ge=1, le=20000)
    runtime_limit_h: FiniteFloat = Field(gt=0, le=336)
    emissivity: dict[str, Annotated[FiniteFloat, Field(ge=0, le=1)]] = {}
    property_source: str = Field(default="", max_length=1200)


def saved_ranks(work):
    path = work / "system/decomposeParDict"
    if not path.is_file():
        return 1
    match = re.search(r"\bnumberOfSubdomains\s+(\d+)\s*;", path.read_text())
    return int(match[1]) if match else 1


def checkpoint_record(work, requested=None):
    audit = work / "audit.json"
    if audit.is_file() and not audit.is_symlink():
        info = read_case_config(audit)
        if requested is None or requested == info["iteration"]:
            return info, digest(audit)
    snapshot = work / "input-snapshot.json"
    lineage_file = work.parent / "continuation.json"
    if not lineage_file.is_file() or not snapshot.is_file():
        raise ValueError("No native baseline record at that time")
    lineage = read_case_config(lineage_file)
    saved = sorted(
        (
            int(p.name)
            for p in work.iterdir()
            if p.name.isdecimal()
            and p.is_dir()
            and not p.is_symlink()
            and int(p.name) > 0
        ),
        reverse=True,
    )
    snap = read_case_config(snapshot)
    binding = read_case_config(work.parent / "binding.json")
    if requested is not None:
        saved = [requested] if requested in saved else []
    for step in saved:
        try:
            fields = manifest(work, binding, snap, step)
            break
        except (ValueError, OSError):
            if requested is not None:
                raise
    else:
        raise ValueError("No reconstructed save is available for this baseline")
    key = hashlib.sha256(
        f"{digest(snapshot)}:{digest(lineage_file)}:{step}:{json.dumps(fields, sort_keys=True)}".encode()
    ).hexdigest()
    offset = (
        lineage.get("source_total", lineage["source_step"])
        if lineage["method"] == "continue"
        else 0
    )
    return {
        "accepted": False,
        "iteration": step,
        "cumulative_iteration": offset + step,
        "input_power_W": sum(v["power_W"] for v in snap["materials"].values()),
    }, key


def draft_path(case, study, checkpoint, source_hash):
    identity = hashlib.sha256(
        f"{study}/{checkpoint}/{source_hash}".encode()
    ).hexdigest()
    return case / "cht-checkpoint-drafts" / (identity + ".json")


def checkpoints(case):
    rows = []
    for candidate in sorted(
        (case / "cht-workflow").glob("*/baseline*/input-snapshot.json")
    ):
        work, study = candidate.parent, candidate.parent.parent
        if (
            not re.fullmatch(r"[0-9a-f]{12}", study.name)
            or not re.fullmatch(
                r"baseline(?:-(?:attempt|archive)-[0-9a-f]{8,32})?", work.name
            )
            or work.is_symlink()
            or (work / "transfer-v1/compact.json").exists()
            or study.is_symlink()
            or candidate.is_symlink()
        ):
            continue
        try:
            info, source_hash = checkpoint_record(work)
        except ValueError:
            continue
        if (
            not (work / "input-snapshot.json").is_file()
            or not (work / str(info.get("iteration"))).is_dir()
        ):
            continue
        binding = read_case_config(study / "binding.json")
        if not supports_continuation(binding):
            continue
        snapshot = read_case_config(work / "input-snapshot.json")
        try:
            surfaces = air_contacts(study, binding)
        except (OSError, ValueError, KeyError):
            surfaces = []
        draft = draft_path(case, study.name, work.name, source_hash)
        rows.append(
            dict(
                study=study.name,
                checkpoint=work.name,
                source_hash=source_hash,
                iteration=info["iteration"],
                saved_ranks=saved_ranks(work),
                radiation=snapshot["conditions"]["radiation"],
                accepted=info["accepted"],
                solids=binding["solids"],
                exposed_solids=surfaces,
                draft=read_case_config(draft)
                if draft.is_file()
                and not draft.is_symlink()
                and not draft.parent.is_symlink()
                else None,
                ambient_K=snapshot["conditions"]["ambient_K"],
                farfield=binding["farfield"],
                window_error=info.get("window_energy_error"),
                power=info.get("input_power_W"),
                lineage=read_case_config(study / "continuation.json")
                if (study / "continuation.json").exists()
                else None,
            )
        )
    return rows


def air_contacts(study, binding):
    boundary = study / "mesh" / "constant" / binding["air"] / "polyMesh/boundary"
    entries = patches(boundary)
    if binding["farfield"] not in entries:
        raise ValueError("Missing radiation far-field boundary")
    contacts = set()
    for patch, item in entries.items():
        if patch != binding["farfield"] and int(item["nFaces"]) > 0:
            solid = item.get("sampleRegion")
            if solid not in binding["solids"]:
                raise ValueError(f"Unmapped radiation interface {patch}")
            contacts.add(solid)
    if not contacts:
        raise ValueError("The bound air mesh contains no solid radiation interfaces")
    return sorted(contacts)


def clone(source, destination):
    if sys.platform == "darwin":
        subprocess.run(["/bin/cp", "-cRp", str(source), str(destination)], check=True)
    elif source.is_dir():
        shutil.copytree(source, destination)
    else:
        shutil.copy2(source, destination)


def prepare(case, body):
    base = case / "cht-workflow"
    parent = base / body.study
    work = parent / body.checkpoint
    if (work / "transfer-v1/compact.json").exists():
        raise ValueError("This Reanalysis archive does not contain a restart workspace.")
    if (
        any(p.is_symlink() for p in (base, parent, work, work / "audit.json"))
        or not work.is_dir()
    ):
        raise ValueError("Unknown source checkpoint")
    audit, source_hash = checkpoint_record(work, body.source_step)
    if source_hash != body.source_hash:
        raise ValueError("The selected checkpoint changed. Review it again.")
    snapshot = read_case_config(work / "input-snapshot.json")
    binding = read_case_config(parent / "binding.json")
    if not supports_continuation(binding):
        raise ValueError("Baseline continuation requires a strict mesh without inlet or outlet ports.")
    if snapshot["mesh_sha256"] != binding["mesh_sha256"]:
        raise ValueError("The checkpoint requires its original strict mesh.")
    if (
        digest(case / "source.step") != binding["source_sha256"]
        or digest(parent / "strict.tar.gz") != binding["mesh_sha256"]
    ):
        raise ValueError("The source STEP or mesh changed.")
    fields = manifest(
        work,
        binding,
        snapshot,
        audit["iteration"],
        restore_radiation=body.action == "continue",
    )
    verify_restart_mesh(parent, work, binding)
    mats, settings = deepcopy(snapshot["materials"]), deepcopy(snapshot["conditions"])
    raw = read_case_config(parent / "config-snapshot.json")
    if mats != read_case_config(
        parent / "materials-snapshot.json"
    ) or settings != read_case_config(parent / "conditions.json"):
        raise ValueError("Frozen stage and study inputs differ")
    if body.action == "radiation":
        missing = set(air_contacts(parent, binding)) - body.emissivity.keys()
        if missing:
            raise ValueError(
                "Missing emissivity on air-contact surfaces: "
                + ", ".join(sorted(missing))
            )
        if (
            body.emissivity.keys() - set(binding["solids"])
            or not body.property_source.strip()
        ):
            raise ValueError(
                "Supply a property source and use the bound solid region names"
            )
        for name, eps in body.emissivity.items():
            mats[name]["epsilon"] = eps
            raw["cad"]["parts"][str(binding["tags"][name])]["material"][
                "emissivity"
            ] = eps
        settings["radiation"] = True
    elif body.emissivity:
        raise ValueError(
            "A same-physics continuation uses its frozen material properties"
        )
    settings.update(iterations=body.steps, runtime_limit_h=body.runtime_limit_h)
    if body.save_every > body.steps:
        raise ValueError("The save interval exceeds the segment length")
    origin = (
        read_case_config(parent / "continuation.json")
        if (parent / "continuation.json").is_file()
        else {}
    )
    group = (
        origin.get("study_group", parent.name)
        if body.action == "continue"
        else body.request_id.hex[:12]
    )
    fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    lineage = {
        "version": 1,
        "study_group": group,
        "request_hash": fingerprint,
        "request_id": str(body.request_id),
        "parent_study": parent.name,
        "source_total": audit.get("cumulative_iteration", audit["iteration"]),
        "checkpoint": work.name,
        "source_hash": body.source_hash,
        "source_step": audit["iteration"],
        "method": body.action,
        "source_radiation": snapshot["conditions"]["radiation"],
        "fields": fields,
        "property_source": body.property_source,
        "save_every": body.save_every,
        "source_job": read_case_config(work / "colab-return.json").get("job")
        if (work / "colab-return.json").exists()
        else None,
    }
    partition = {}
    if body.ranks > 1:
        if saved_ranks(work) != body.ranks:
            raise ValueError(
                "Select the original matched partition or the reconstructed serial mesh."
            )
        files = ["system/decomposeParDict"]
        for name in binding["tags"]:
            files += [f"system/{name}/decomposeParDict", f"constant/{name}/cellRank"]
        for name in files:
            path = work / name
            if not path.is_file() or path.is_symlink():
                raise ValueError(f"Missing matched partition file {name}")
            partition[name] = digest(path)
    radiation_dicts = {}
    if body.action == "continue" and settings["radiation"]:
        lineage["radiation_transport_profile"] = RAY_PROFILE
        for name in ("radiationProperties", "boundaryRadiationProperties"):
            radiation_dicts[name] = digest(work / "constant" / binding["air"] / name)
    lineage.update(
        ranks=body.ranks,
        partition=partition,
        radiation_dictionaries=radiation_dicts,
        mesh_sha256=binding["mesh_sha256"],
        step_sha256=binding["source_sha256"],
        source_snapshot_sha256=digest(work / "input-snapshot.json"),
    )
    target = base / body.request_id.hex[:12]
    if target.exists():
        raise ValueError("This request already has an execution directory")
    with tempfile.TemporaryDirectory(dir=base, prefix=".warm-") as scratch:
        staged = Path(scratch) / "study"
        staged.mkdir()
        for name in (
            "binding.json",
            "strict.tar.gz",
            "mother.npz",
            "wall-geometry.npz",
            "mesh",
        ):
            clone(parent / name, staged / name)
        for name, value in (
            ("config-snapshot.json", raw),
            ("conditions.json", settings),
            ("materials-snapshot.json", mats),
            ("continuation.json", lineage),
        ):
            atomic_json(staged / name, value)
        clone(
            Path(__file__).resolve().parents[1]
            / "optimizer/cht/native/conservative-v2512.tar.gz",
            staged / "conservative-v2512.tar.gz",
        )
        for field in fields:
            dst = staged / "warm" / field
            dst.parent.mkdir(exist_ok=True, parents=True)
            clone(work / str(audit["iteration"]) / field, dst)
        for name in partition:
            dst = staged / "partition" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            clone(work / name, dst)
        if body.action == "continue" and settings["radiation"]:
            src = work / "constant" / binding["air"]
            for name in ("radiationProperties", "boundaryRadiationProperties"):
                clone(src / name, staged / "warm" / name)
        staged.rename(target)
    return target, {**binding, "materials": mats}, settings, raw


def router(root, workflow, cloud):
    api = APIRouter(prefix="/api/cht-checkpoints")
    field_export = Lock()

    @api.get("/{case}")
    def catalog(case: str):
        return checkpoints(case_folder(root(), case))

    @api.post("/{case}/{study}/fields")
    def export_local_fields(case: str, study: str, request: Request):
        from .colab_results import prepare_fields

        require_workbench_origin(request)
        folder = case_folder(root(), case)
        if not re.fullmatch(r"[0-9a-f]{12}", study):
            raise HTTPException(404, "Unknown continuation")
        work = folder / "cht-workflow" / study
        if work.is_symlink() or not (work / "continuation.json").is_file():
            raise HTTPException(404, "Unknown continuation")
        path = f"cases/{case}/cht-workflow/{study}/baseline/audit.json"
        try:
            with field_export:
                return prepare_fields(root(), path)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.put("/{case}/radiation-draft")
    def save_draft(case: str, body: RadiationDraft, request: Request):
        require_workbench_origin(request)
        with CASE_LOCK:
            from .projects import ProjectStore
            ProjectStore(root()).writable_case(case)
            folder = case_folder(root(), case)
            found = next(
                (
                    r
                    for r in checkpoints(folder)
                    if r["study"] == body.study
                    and r["checkpoint"] == body.checkpoint
                    and r["source_hash"] == body.source_hash
                    and r["iteration"] == body.source_step
                ),
                None,
            )
            if found is None:
                raise HTTPException(
                    409,
                    "The source checkpoint changed. Reopen it before saving the draft.",
                )
            if body.emissivity.keys() - set(found["solids"]):
                raise HTTPException(
                    422, "Unknown region in the surface emissivity draft"
                )
            draft = draft_path(folder, body.study, body.checkpoint, body.source_hash)
            if draft.parent.is_symlink() or draft.is_symlink():
                raise HTTPException(
                    409, "The draft location is linked outside the case"
                )
            draft.parent.mkdir(exist_ok=True)
            atomic_json(draft, body.model_dump())
        return {"saved": True}

    @api.get("/{case}/{study}/progress")
    def progress(case: str, study: str):
        if not re.fullmatch(r"[0-9a-f]{12}", study):
            raise HTTPException(404, "Unknown study")
        folder = case_folder(root(), case) / "cht-workflow" / study
        if folder.is_symlink() or not (folder / "continuation.json").is_file():
            raise HTTPException(404, "Unknown continuation")
        from optimizer.cht.radiation_audit import heat_samples

        lineage = read_case_config(folder / "continuation.json")
        settings = read_case_config(folder / "conditions.json")
        air = read_case_config(folder / "binding.json")["air"]
        power = sum(
            m["power_W"]
            for m in read_case_config(folder / "materials-snapshot.json").values()
        )
        result = (
            read_case_config(folder / "stages.json").get("baseline", {})
            if (folder / "stages.json").is_file()
            else {}
        )
        samples = heat_samples(folder / "baseline", air, settings["radiation"])
        job = next(
            (
                j
                for j in cloud.jobs(root())
                if j["identity"]["case"] == case and j["identity"]["study"] == study
            ),
            None,
        )
        if job and not samples:
            samples = job.get("heat_samples", [])
        task = workflow.active
        state = result.get(
            "status", "running" if task and task.study == folder else "pending"
        )
        message = result.get("error") or (
            job.get("message")
            if job
            else task.message
            if task and task.study == folder
            else ""
        )
        if job and not result:
            state = job["state"]
        audit = result.get("result", {})
        terminal_heat = None
        if audit and all(
            key in audit
            for key in (
                "convection_W",
                "radiation_W",
                "outer_convection_W",
                "outer_radiation_W",
            )
        ):
            terminal_heat = {
                "step": audit["iteration"],
                "wall_conv": audit["convection_W"],
                "wall_rad": audit["radiation_W"],
                "far_conv": audit["outer_convection_W"],
                "far_rad": audit["outer_radiation_W"],
            }
        return {
            "state": state,
            "message": message,
            "samples": samples[-120:],
            "terminal_heat": terminal_heat,
            "power": power,
            "source_step": lineage["source_step"],
            "source_study": lineage["parent_study"],
            "source_hash": lineage["source_hash"],
            "method": lineage["method"],
            "offset": lineage.get("source_total", lineage["source_step"])
            if lineage["method"] == "continue"
            else 0,
            "limit": settings["iterations"],
            "tolerance": settings["energy_tolerance"],
            "window": 100,
            "checks": audit.get("checks"),
            "window_status": audit.get("window_status"),
            "final_iteration": audit.get("iteration"),
            "error": audit.get("window_energy_error"),
        }

    @api.post("/{case}", status_code=202)
    def launch(case: str, body: Launch, request: Request):
        require_workbench_origin(request)
        try:
            with workflow.lock, CASE_LOCK:
                folder = case_folder(root(), case)
                from .projects import ProjectStore
                ProjectStore(root()).writable_case(case)
                dest = folder / "cht-workflow" / body.request_id.hex[:12]
                if (dest / "continuation.json").is_file():
                    old = read_case_config(dest / "continuation.json")
                    if (
                        old.get("request_hash")
                        != hashlib.sha256(body.model_dump_json().encode()).hexdigest()
                    ):
                        raise ValueError("The submission identity changed")
                    return {"id": dest.name, "already_submitted": True}
                if workflow.busy() or workflow.regular_busy():
                    raise HTTPException(409, "Another solve is active.")
                if (
                    body.location == "colab"
                    and not (cloud.storage(root()) / "settings.json").exists()
                ):
                    raise HTTPException(
                        409, "Choose a session in Colab settings first."
                    )
                dest, state, settings, raw = prepare(folder, body)
                if body.location == "local":
                    job = RunningStage(folder, dest, "baseline")
                    workflow.active = job
                    Thread(
                        target=workflow._work,
                        args=(job, state, settings, raw, {}),
                        daemon=True,
                    ).start()
                atomic_json(dest.parent / "current.json", {"id": dest.name})
            if body.location == "colab":
                try:
                    cloud.start(
                        root(),
                        ColabRun(
                            case=case, scope="cht", mode="problem1", study=dest.name
                        ),
                    )
                except Exception as exc:
                    atomic_json(
                        dest / "stages.json",
                        {"baseline": {"status": "error", "error": str(exc)}},
                    )
                    raise
            return {
                "id": dest.name,
                "source_step": read_case_config(dest / "continuation.json")[
                    "source_step"
                ],
            }
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc

    return api
