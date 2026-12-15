"""Case-scoped inputs and mesh review. Geometry always runs outside GUI threads."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import BoundedSemaphore

from fastapi import HTTPException, Request

from optimizer.cht.binding import digest
from optimizer.cht.cfd_setup import Domain, Draft, document, parts, signature
from optimizer.cht.liquid_input import InputModel
from optimizer.cht.mesh_review import identity, review
from .cad_cases import case_folder
from .cases import CASE_LOCK, atomic_json, read_case_config, require_workbench_origin
from .projects import ProjectStore

_inspections = BoundedSemaphore(1)


class Prepare(InputModel):
    draft: Draft
    expected: str
    reuse: str | None = None


class Approval(InputModel):
    study: str
    fingerprint: str


def model(folder):
    metadata = read_case_config(folder / "step.json")
    if metadata["sha256"] != digest(folder / "source.step"):
        raise HTTPException(409, "The STEP source changed. Reimport it.")
    return metadata, read_case_config(folder / "config.json")


def setup_input(folder, draft, parse):
    meta, cfg = model(folder)
    try:
        content = document(draft, meta, cfg)
        raw = json.dumps(content, allow_nan=False).encode()
        name = "CFD Setup.json"
        spec = parse(name, raw, folder, standalone=draft.study_type == "standalone")[2]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    setup = dict(draft=draft.model_dump(mode="json"), parts_sha=signature(cfg["cad"]),
                 step_sha=meta["sha256"], effective=signature(spec.model_dump(mode="json")))
    return (name, raw, spec, signature(setup)), setup


def mesh_key(spec):
    return signature({"circuits": [{k:c[k] for k in ("fluid_body","inlet","outlet")} for c in spec.get("circuits",[])],
                      **{k: spec.get(k) for k in ("mesh", "fluid_body", "enclosure", "channel_box", "inlet", "outlet")},
                      "liquid": spec["mode"] == "liquid", "roles": {n: s["role"] for n, s in spec["solids"].items()}})


def verified(study, expected=None):
    path = study / "mesh-review.json"
    if not path.is_file():
        raise HTTPException(409, "Check the generated mesh before continuing.")
    result = read_case_config(path)
    try:
        stamp = identity(study)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, f"Missing or invalid mesh input: {exc}") from exc
    if stamp != result["fingerprint"] or (expected and expected != stamp):
        raise HTTPException(409, "The selected mesh or operating inputs changed.")
    if result["verdict"] not in ("PASS", "WARNING"):
        raise HTTPException(409, "Resolve mesh failures before continuing.")
    return stamp


def require_approval(folder, study):
    setup = read_case_config(study/"setup.json")
    if signature(read_case_config(folder/"config.json")["cad"]) != setup["parts_sha"]:
        raise HTTPException(409, "Saved STEP inputs changed. Review CFD Setup again.")
    if not (study/"mesh-accepted.json").is_file():
        raise HTTPException(409, "Review and accept this mesh first.")
    verified(study, read_case_config(study/"mesh-accepted.json")["fingerprint"])


def check_reuse(parent, setup, spec):
    if not parent or not (parent/"setup.json").is_file():
        raise HTTPException(409, "Choose a current CFD Setup study.")
    if (read_case_config(parent/"setup.json")["step_sha"] != setup["step_sha"]
            or mesh_key(read_case_config(parent/"operating.json")) != mesh_key(spec.model_dump(mode="json"))):
        raise HTTPException(409, "Geometry, roles, ports or sizing changed. Generate a new mesh.")
    require_accepted = parent/"mesh-accepted.json"
    if not require_accepted.is_file():
        raise HTTPException(409, "Only an accepted mesh may be reused.")
    verified(parent, read_case_config(require_accepted)["fingerprint"])
    setup["reuse"] = parent.name


def copy_mesh(study, parent_id, cancel):
    parent = study.parent / parent_id / "mesh"
    for entry in ("constant", "system", "mesh-mm.msh", "log.checkMesh", "log.partition"):
        if cancel.is_set():
            from optimizer.cht.solver import Cancelled
            raise Cancelled("Mesh copy cancelled.")
        source, target = parent/entry, study/"mesh"/entry
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)


def finish_review(study):
    binding = read_case_config(study/"binding.json")
    binding.update(study_type=read_case_config(study/"setup.json")["draft"]["study_type"], requires_review=True)
    atomic_json(study/"binding.json", binding)
    info = review(study, binding, read_case_config(study/"mesh-audit.json"))
    atomic_json(study/"mesh-review.json", info)


def install(router, workflow, parse, prepare):
    def current(folder, key):
        study = workflow.current(folder)
        if not study or study.name != key or not (study/"setup.json").is_file():
            raise HTTPException(409, "Reload the current CFD Setup study.")
        return study

    @router.get("/{case}/setup")
    def saved(case: str):
        folder = case_folder(workflow.root(), case)
        meta, cfg = model(folder)
        study = workflow.current(folder)
        setup = read_case_config(study/"setup.json") if study and (study/"setup.json").is_file() else {}
        return dict(parts=parts(meta, cfg), size=cfg["cad"]["mesh_size_mm"], previous=setup.get("draft"),
                    changed=setup.get("parts_sha", signature(cfg["cad"])) != signature(cfg["cad"]))

    @router.post("/{case}/setup/geometry")
    def geometry(case: str, domain: Domain, request: Request):
        require_workbench_origin(request)
        folder = case_folder(workflow.root(), case)
        meta, _ = model(folder)
        if not _inspections.acquire(blocking=False):
            raise HTTPException(409, "Another geometry check is running.")
        try:
            payload = dict(metadata=meta, box=domain.enclosure.model_dump() if domain.enclosure else None,
                           channel=domain.channel)
            result = subprocess.run([sys.executable, "-m", "optimizer.cht.cfd_geometry", str(folder/"source.step")],
                                    input=json.dumps(payload), capture_output=True, text=True, timeout=150,
                                    cwd=Path(__file__).resolve().parents[1])
            if result.returncode:
                raise HTTPException(422, result.stderr[-1400:] or "Geometry inspection failed.")
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(408, "Geometry inspection timed out.") from exc
        finally:
            _inspections.release()

    @router.post("/{case}/setup/preview")
    def preview(case: str, draft: Draft, request: Request):
        require_workbench_origin(request)
        folder = case_folder(workflow.root(), case)
        (_, _, spec, checksum), _ = setup_input(folder, draft, parse)
        return {"confirmation": checksum, "operating": spec.model_dump(mode="json")}

    @router.post("/{case}/setup/prepare", status_code=202)
    def generate(case: str, body: Prepare, request: Request):
        require_workbench_origin(request)
        with workflow.lock, CASE_LOCK:
            folder = case_folder(workflow.root(), case)
            ProjectStore(workflow.root()).writable_case(case)
            ready, setup = setup_input(folder, body.draft, parse)
            if body.expected != ready[3]:
                raise HTTPException(409, "Saved parts or inputs changed. Review the operating conditions again.")
            if body.reuse:
                check_reuse(current(folder, body.reuse), setup, ready[2])
            return prepare(case, folder, ready, body.expected, setup)

    @router.get("/{case}/setup/{key}/check")
    def check(case: str, key: str):
        folder = case_folder(workflow.root(), case)
        study = current(folder, key)
        binding = read_case_config(study/"binding.json")
        try:
            info = review(study, binding, read_case_config(study/"mesh-audit.json"))
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, f"Mesh review inputs are incomplete: {exc}") from exc
        if info != read_case_config(study/"mesh-review.json"):
            raise HTTPException(409, "Mesh inputs changed after generation. Generate a new mesh.")
        return info

    @router.post("/{case}/setup/accept")
    def accept(case: str, body: Approval, request: Request):
        require_workbench_origin(request)
        with workflow.lock, CASE_LOCK:
            folder = case_folder(workflow.root(), case)
            ProjectStore(workflow.root()).writable_case(case)
            if workflow.busy(folder):
                raise HTTPException(409, "Wait for the active stage.")
            study = current(folder, body.study)
            if check(case, body.study)["verdict"] == "FAIL" or not body.fingerprint:
                raise HTTPException(409, "Mesh not approved.")
            stamp = verified(study, body.fingerprint)
            atomic_json(study/"mesh-accepted.json", {"fingerprint": stamp})
            return {"accepted": True, "study": study.name}

    @router.get("/{case}/setup/{key}/mesh")
    def surface(case: str, key: str, region: str | None = None, axis: str | None = None,
                fraction: float = .5, worst: bool = False, flagged: bool = False):
        from optimizer.cht.mesh_view import flagged_faces, mesh_view
        study = current(case_folder(workflow.root(), case), key)
        if axis not in (None, "x", "y", "z") or not 0 < fraction < 1:
            raise HTTPException(422, "Choose X, Y or Z and a slice inside the mesh.")
        if not _inspections.acquire(blocking=False):
            raise HTTPException(409, "Another preview is being prepared.")
        try:
            if flagged:
                return flagged_faces(study, region)
            return mesh_view(study/"gmsh-inventory.npz", region, axis, fraction, worst)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            _inspections.release()
