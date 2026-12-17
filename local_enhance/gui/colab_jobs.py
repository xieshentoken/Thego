"""Persist, follow and import Thego's Colab jobs independently of the browser."""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path, PurePosixPath
from threading import Thread
import time
from typing import Literal
import uuid
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat, field_validator

from optimizer.cht.workflow import STAGES
from optimizer.colab_packet import file_hash, join, part_name, split, validate_parts

from .cases import CASE_LOCK, atomic_json, case_config_path, read_case_config, require_workbench_origin
from .cht_workflow import Conditions, DiamondOptimization
from .colab_restart import accept_restart, load_parent
from .colab_results import check_origin, import_stage, prepare_fields, prepare_inputs
from .colab_transport import ColabTransport, ConnectionLost, RemoteMissing
from .projects import ProjectStore
from .retention import finish_stage, retire_upload
from . import provenance
from .storage_catalog import record_tools
from .storage_root import MARKER

TERMINAL = {"done", "partial", "error", "cancelled", "untracked"}
STATE_DIR = ".colab-state"


class ColabSettings(BaseModel):
    session: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    python: str | None = None
    foam_bashrc: str = "/usr/lib/openfoam/openfoam2512/etc/bashrc"
    limit_h: FiniteFloat = Field(default=4, gt=0, le=336)

    @field_validator("python", "foam_bashrc")
    @classmethod
    def remote_absolute_path(cls, value: str | None):
        if value is not None and (not PurePosixPath(value).is_absolute() or "\x00" in value or "\n" in value):
            raise ValueError("Use an absolute Linux path in the Colab session.")
        return value


class ColabRun(BaseModel):
    case: str
    scope: Literal["problem", "cht", "frozen", "shared-baseline", "shared-verify"]
    mode: Literal["problem1", "problem2"]
    study: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")
    resume_job: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    resume_hours: FiniteFloat | None = Field(default=None, ge=0.25, le=336)
    config: dict | None = None
    conditions: Conditions | None = None
    optimization: DiamondOptimization | None = None


class ColabJobs:
    def __init__(self, root, lock, workflow, local_busy, problem_config, validate_run):
        self.root, self.lock, self.workflow = root, lock, workflow
        self.local_busy, self.problem_config, self.validate_run = local_busy, problem_config, validate_run
        self.transport = ColabTransport
        self.poll_seconds = 2
        self.workers = {}

    @staticmethod
    def storage(root: Path) -> Path:
        return root / STATE_DIR

    def jobs(self, root: Path):
        paths = self.storage(root).glob("*/job.json")
        return sorted((read_case_config(path) for path in paths), key=lambda job: -job["created"])

    def busy(self, case: str | None = None) -> bool:
        return any(job["state"] not in TERMINAL and (case is None or job["identity"]["case"] == case)
                   for job in self.jobs(self.root()))

    def _thread(self, root: Path, directory: Path):
        if (worker := self.workers.get(directory)) and worker.is_alive():
            return
        worker = Thread(target=self.follow, args=(root, directory), daemon=True, name=f"colab-{directory.name}")
        self.workers[directory] = worker
        worker.start()

    def restore(self):
        root = self.root()
        with self.lock:
            for job in self.jobs(root):
                if job["state"] not in TERMINAL | {"interrupted"}:
                    self._thread(root, self.storage(root) / job["identity"]["job"])

    @staticmethod
    def public(job: dict) -> dict:
        fields = ("identity", "state", "stage", "stages", "message", "iteration", "results", "updated", "created",
                  "transfer", "warnings", "project_id", "performance")
        result = {key: job.get(key) for key in fields}
        # Also normalize historical records without rewriting their on-disk evidence.
        result["stages"] = {key: dict(row) for key, row in (job.get("stages") or {}).items()}
        if job["state"] in TERMINAL:
            for row in result["stages"].values():
                if row.get("status") == "running":
                    row["status"] = {"cancelled":"cancelled", "untracked":"untracked",
                                     "done":"done"}.get(job["state"], "error")
        if job.get("restart") and job["state"] == "partial":
            result["restart"] = {k: job["restart"][k] for k in ("iteration", "runtime_limit_h")}
        return result

    @staticmethod
    def save(directory: Path, job: dict, **updates):
        job.update(updates, updated=time.time())
        if job["state"] in TERMINAL:
            job["stages"] = ColabJobs.public(job)["stages"]
        atomic_json(directory / "job.json", job)

    def start(self, root: Path, body: ColabRun, *, recipe=None) -> dict:
        store = self.storage(root)
        settings_file = store / "settings.json"
        if not settings_file.is_file():
            raise HTTPException(409, "Configure a Colab session in Settings first.")
        settings = ColabSettings.model_validate(read_case_config(settings_file)).model_dump()
        with self.lock, CASE_LOCK:
            if self.busy():
                raise HTTPException(409, "Follow or reconnect to the existing Colab job first.")
            if self.local_busy() or self.workflow.busy():
                raise HTTPException(409, "Wait for the current local solve or mesh binding.")
            ProjectStore(root).writable_case(body.case)
            case = case_config_path(root, body.case).parent
            frozen = body.scope == "frozen"
            verify = body.scope == "shared-verify"
            if verify and (not body.study or any(x is not None for x in
                    (body.conditions, body.config, body.optimization, body.resume_job, recipe))):
                raise HTTPException(422, "Verification requires the unchanged, accepted study and design.")
            study = self.workflow.current(case) if body.scope != "problem" else None
            if frozen and (not body.study or not body.optimization or not body.optimization.problem2 or not body.optimization.quantize_levels):
                raise HTTPException(422, "Select an accepted baseline and both default recipe sets.")
            if body.scope != "problem" and not study:
                raise HTTPException(409, "Bind the strict and mother meshes in Configure STEP first.")
            if body.study and (not study or study.name != body.study):
                raise HTTPException(409, "The bound study changed. Reopen Configure STEP and check the conditions.")
            raw = recipe[0].raw if recipe else self.problem_config(body) if not study else None
            identity = {"job": uuid.uuid4().hex, "case": case.name, "study": study.name if study else None,
                        "mode": body.mode if not study or verify else None}
            parent = None
            if body.resume_job:
                if (body.scope != "shared-baseline" or not body.study or body.conditions is not None
                        or body.config is not None or body.optimization is not None):
                    raise HTTPException(422, "A restart uses the original frozen shared baseline only.")
                try:
                    parent = load_parent(store, body.resume_job, ProjectStore(root).owner(body.case), case, study)
                    saved = dict(parent["shared_conditions"])
                    if body.resume_hours is not None:
                        saved["runtime_limit_h"] = body.resume_hours
                    if saved["runtime_limit_h"] > settings["limit_h"]:
                        raise ValueError("Choose a runtime within the Colab time limit.")
                    body = body.model_copy(update={"conditions": Conditions.model_validate(saved)})
                    identity.update(resume_job=body.resume_job, resume_from=parent["restart"]["iteration"])
                except (ValueError, KeyError, OSError, TypeError) as exc:
                    raise HTTPException(422, str(exc)) from exc
            elif body.resume_hours is not None:
                raise HTTPException(422, "Select a saved restart first.")
            if body.scope == "shared-baseline" and (not body.study or body.conditions is None):
                raise HTTPException(422, "Select the current shared study and review its operating conditions.")
            if frozen or verify or body.scope == "shared-baseline":
                identity["scope"] = body.scope
            directory = store / identity["job"]
            directory.mkdir(mode=0o700, parents=True)
            job = {"identity": identity, "project_id": ProjectStore(root).owner(body.case),
                   "created": time.time(), "config": settings, "state": "queued",
                   "stages": {}, "results": {}, "warnings": {}, "message": "Preparing the Colab job"}
            try:
                if body.scope == "shared-baseline":
                    job["shared_conditions"] = body.conditions.model_dump(mode="json")
                prepare_inputs(case, directory, job, raw, study,
                               body.conditions.snapshot_inputs() if body.conditions else None,
                               optimization=body.optimization if frozen else body.conditions.optimization if body.conditions else None,
                               **({"parent": parent} if parent else {}),
                               **({"recipe": recipe} if recipe else {}))
                job["request"] = {"identity": identity, "input": split(directory / "input.zip", directory, "input"),
                                  "program": file_hash(directory / "worker.zip"), "foam_bashrc": settings["foam_bashrc"],
                                  "limit_h": settings["limit_h"]}
                job["submission"] = provenance.freeze(body.scope, case=case, settings=body.model_dump(mode="json"),
                    location="Colab", inputs={"identity": identity, "packet": job.pop("packet_files", {}),
                    "worker_sha256": job["request"]["program"], "input_sha256": job["request"]["input"]["sha256"]})
                atomic_json(directory / "submission.json", job["submission"])
                (directory / "input.zip").unlink()
                atomic_json(directory / "request.json", job["request"])
                self.save(directory, job)
            except (OSError, ValueError, KeyError, BadZipFile, TypeError) as exc:
                self.save(directory, job, state="error", message=f"Could not prepare the Colab inputs: {exc}")
                raise HTTPException(422, job["message"]) from exc
            self._thread(root, directory)
            return self.public(job)

    def follow(self, root: Path, directory: Path):
        job = read_case_config(directory / "job.json")
        client = None
        launcher = None
        try:
            client = self.transport(job["config"], directory.name)
            request = job["request"]
            if not job.get("launched"):
                if (directory / "cancel.json").exists():
                    self.save(directory, job, state="cancelled", message="Cancelled before cloud execution")
                    return
                self.save(directory, job, state="preparing", message="Checking the Colab environment")
                environment = client.probe(job["identity"])
                job["versions"] = environment.get("versions")
                modules = environment["modules"]
                frozen = job["identity"].get("scope") == "frozen"
                needs_meshing = job.get("geometry") and not job.get("recipe_source") and not frozen
                if not modules["numpy"] or not modules["scipy"] or (needs_meshing and not modules["gmsh"]):
                    raise ValueError("Install NumPy, SciPy and the STEP mesh dependencies in the configured Colab Python.")
                if job["identity"]["study"] and not frozen and not environment["openfoam2512"]:
                    raise ValueError("The configured Colab environment does not have native OpenFOAM v2512.")
                if job.get("boot") and job["boot"] != environment["boot"]:
                    raise ValueError("The configured Colab runtime changed during upload. Start a fresh job.")
                parts = validate_parts(request["input"])
                self.save(directory, job, boot=environment["boot"], state="uploading", message="Uploading frozen inputs")
                for index in range(job.get("uploaded", 0), len(parts)):
                    if (directory / "cancel.json").exists():
                        self.save(directory, job, state="cancelled", message="Upload cancelled before cloud execution")
                        return
                    name = part_name("input", index)
                    client.upload(directory / name, name)
                    self.save(directory, job, uploaded=index + 1, transfer=[index + 1, len(parts)])
                for name in ("worker.zip", "request.json"):
                    client.upload(directory / name, name)
                self.save(directory, job, launched=True, state="starting", transfer=None, message="Starting on Colab")
                launcher = client.launch(directory / "launcher.log", job["boot"], file_hash(directory / "request.json"))
            else:
                # The local process can stop between saving its ledger and
                # spawning the CLI. The remote claim guards the same submission.
                claim = directory / "remote-claim.json"
                try:
                    client.download("launch.claim", claim)
                except RemoteMissing:
                    if client.probe(job["identity"])["boot"] != job["boot"]:
                        raise ConnectionLost("The original Colab runtime expired. Its unreturned results are unavailable.")
                    launcher = client.launch(directory / "launcher.log", job["boot"], file_hash(directory / "request.json"))
                else:
                    if read_case_config(claim) != {"identity": job["identity"], "boot": job["boot"]}:
                        raise ValueError("The Colab runtime no longer owns this job.")
            self.receive(root, directory, job, client, launcher)
        except ConnectionLost as exc:
            self.save(directory, job, state="interrupted", message=str(exc))
        except (ValueError, OSError, HTTPException, RuntimeError, KeyError, TypeError, BadZipFile) as exc:
            self.save(directory, job, state="error", message=exc.detail if isinstance(exc, HTTPException) else str(exc))

    def receive(self, root: Path, directory: Path, job: dict, client, launcher):
        failures = 0
        allowed = STAGES if job["identity"]["study"] else (job["identity"]["mode"],)
        if job["identity"].get("scope") == "frozen":
            allowed = ("problem1", "problem2")
        if job["identity"].get("scope") == "shared-baseline":
            allowed = ("baseline", "restart")
        if job["identity"].get("scope") == "shared-verify":
            allowed = ("verify-" + job["identity"]["mode"],)
        cancel_sent = False
        while True:
            try:
                if not cancel_sent and (directory / "cancel.json").is_file():
                    client.upload(directory / "cancel.json", "cancel.json")
                    cancel_sent = True
                status_path = directory / "remote-status.json"
                client.download("status.json", status_path)
                status = read_case_config(status_path)
                if status.get("identity") != job["identity"] or status.get("input") != job["request"]["input"]["sha256"]:
                    raise ValueError("Colab returned a different job or input fingerprint.")
                if (status["state"] == "running" and launcher and launcher.poll() is not None
                        and time.time() - status.get("updated", 0) > 45):
                    raise ConnectionLost("The Colab execution disconnected. Reconnect to check the original job.")
                self.save(directory, job, state="cancelling" if cancel_sent else "running", stage=status.get("stage"),
                          stages=status.get("stages", {}), iteration=status.get("iteration"), message=status["message"],
                          heat_samples=status.get("heat_samples",[])[-120:], performance=status.get("performance"))
                ready = status.get("ready", {})
                if "restart" in ready and (set(ready) != {"restart"} or status["state"] != "partial"
                                           or job.get("results")):
                    raise ValueError("Unexpected restart alongside results or a running solve.")
                if set(ready) - set(allowed):
                    raise ValueError("Unexpected stages in Colab's result manifest.")
                for stage in allowed:
                    if stage == "restart" and job.get("restart"):
                        continue
                    if stage not in ready or stage in job["results"] or stage in job["warnings"]:
                        continue
                    try:
                        self.retrieve(root, directory, job, client, stage, ready[stage])
                    except (ValueError, OSError, HTTPException, BadZipFile, KeyError, TypeError) as exc:
                        job["warnings"][stage] = exc.detail if isinstance(exc, HTTPException) else str(exc)
                        self.save(directory, job)
                if status["state"] in TERMINAL:
                    end = "partial" if status["state"] == "done" and job["warnings"] else status["state"]
                    message = status["message"] if not job["warnings"] else "Results returned with import or field preparation issues"
                    if "restart" in ready:
                        if job.get("restart"):
                            message = "Checkpoint verified. Resume with the original mesh and conditions."
                        else:
                            end = "error"
                            message = "Checkpoint rejected: " + str(job["warnings"].get("restart", "invalid fields"))
                            job["stages"]["baseline"] = {"status":"error"}
                    self.save(directory, job, state=end, message=message, transfer=None)
                    if (root / MARKER).is_file():
                        try:
                            with self.lock, CASE_LOCK:
                                for stage, result in job["results"].items():
                                    target = (root / result["path"]).parent.resolve()
                                    if not target.is_relative_to(root):
                                        raise ValueError("Unexpected result path.")
                                    cfd = result["kind"] == "checkpoint"
                                    record_tools(target, "OpenFOAM" if cfd else "Thego FEM", job["created"],
                                                 location="Colab", status=end, worker=job["request"]["program"],
                                                 version="v2512" if cfd else None)
                                    if cfd and end == "done":
                                        finish_stage(root, job["identity"]["case"], target.parent.name, stage)
                                retire_upload(root, directory, job)
                        except (KeyError, ValueError, TypeError, OSError):
                            logging.getLogger(__name__).exception("Colab retention deferred")
                    return
                failures = 0
            except RemoteMissing:
                failures += 1
                if failures >= 12:
                    raise ConnectionLost("The cloud worker has not published a status. Reconnect to the same job.")
                self.save(directory, job, state="starting", message="Waiting for the cloud worker")
            except ConnectionLost as exc:
                failures += 1
                if failures >= 8:
                    raise
                self.save(directory, job, state="reconnecting", message=f"{exc} Reconnecting to the same job.")
            time.sleep(self.poll_seconds * min(4, 1 + failures))

    def retrieve(self, root: Path, directory: Path, job: dict, client, stage: str, transfer: dict):
        self.save(directory, job, state="downloading", message=f"Downloading {stage}")
        parts = validate_parts(transfer)
        for index, part in enumerate(parts):
            name = part_name(stage, index)
            path = directory / name
            if not path.is_file() or path.stat().st_size != part["bytes"] or file_hash(path) != part["sha256"]:
                client.download(name, path)
            self.save(directory, job, transfer=[index + 1, len(parts)])
        bundle = directory / f"{stage}.zip"
        self.save(directory, job, state="validating", transfer=None, message=f"Validating {stage}")
        join(directory, stage, transfer, bundle)
        with self.lock:
            if stage == "restart":
                _, study = check_origin(root, job)
                job["restart"] = accept_restart(directory, job, study, bundle)
                self.save(directory, job)
                for index in range(len(parts)):
                    (directory / part_name(stage, index)).unlink(missing_ok=True)
                return
            result = import_stage(root, directory, job, stage, bundle, self.validate_run)
        if result["kind"] == "checkpoint":
            self.save(directory, job, state="postprocessing", message=f"Preparing {stage} 3D fields")
            try:
                result = {**result, **prepare_fields(root, result["path"])}
            except (ValueError, OSError, HTTPException, subprocess.SubprocessError) as exc:
                result["has_fields"] = False
                job["warnings"][stage] = exc.detail if isinstance(exc, HTTPException) else str(exc)
        target = (root / result["path"]).parent.resolve()
        if not target.is_relative_to(root.resolve()):
            raise ValueError("Unexpected result location.")
        provenance.publish(target, job.get("submission"), "returned", runtime=job.get("versions"),
                           solver="OpenFOAM v2512" if result["kind"] == "checkpoint" else "Thego FEM",
                           stage=stage, metrics={"returned_packet_sha256": transfer["sha256"]})
        job["results"][stage] = result
        self.save(directory, job)
        bundle.unlink()
        for index in range(len(parts)):
            (directory / part_name(stage, index)).unlink()

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/api/colab")

        @router.get("/settings")
        def get_settings():
            path = self.storage(self.root()) / "settings.json"
            return read_case_config(path) if path.is_file() else {"session": "", "python": None,
                "foam_bashrc": "/usr/lib/openfoam/openfoam2512/etc/bashrc", "limit_h": 4}

        @router.put("/settings")
        def save_settings(config: ColabSettings, request: Request):
            require_workbench_origin(request)
            store = self.storage(self.root())
            store.mkdir(mode=0o700, exist_ok=True)
            atomic_json(store / "settings.json", config.model_dump())
            return config

        @router.post("/test")
        def test_settings(config: ColabSettings, request: Request):
            require_workbench_origin(request)
            if self.busy():
                raise HTTPException(409, "Wait until the cloud job finishes before testing the session.")
            try:
                response = self.transport(config.model_dump()).probe()
            except ConnectionLost as exc:
                raise HTTPException(503, str(exc)) from exc
            return {key: response[key] for key in ("machine", "ram_bytes", "modules", "openfoam2512")}

        @router.get("/jobs")
        def jobs():
            history = self.jobs(self.root())
            # A paused study remains resumable after unrelated jobs roll off the list.
            visible = []
            seen = set()
            for job in history:
                key = (job["identity"]["case"], job["identity"].get("study"))
                if len(visible) < 20 or (job.get("restart") and key not in seen):
                    visible.append(self.public(job))
                if job.get("restart"):
                    seen.add(key)
            return visible

        @router.post("/jobs", status_code=202)
        def start(body: ColabRun, request: Request):
            require_workbench_origin(request)
            return self.start(self.root(), body)

        @router.post("/jobs/{job_id}/{action}", status_code=202)
        def job_action(job_id: uuid.UUID, action: Literal["cancel", "reconnect", "abandon"], request: Request):
            require_workbench_origin(request)
            root = self.root()
            directory = self.storage(root) / job_id.hex
            with self.lock:
                job = read_case_config(directory / "job.json")
                if job["state"] in TERMINAL:
                    raise HTTPException(409, "This cloud job has already ended.")
                if action == "abandon":
                    worker = self.workers.get(directory)
                    if job["state"] != "interrupted" or (worker and worker.is_alive()):
                        raise HTTPException(409, "Only an interrupted job can stop tracking.")
                    self.save(directory, job, state="untracked",
                              message="Local tracking stopped. The Colab job may still be running.")
                    return self.public(job)
                if action == "cancel":
                    atomic_json(directory / "cancel.json", {"cancel": True})
                self._thread(root, directory)
                return self.public(job)

        return router
