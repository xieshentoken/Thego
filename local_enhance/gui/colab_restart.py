"""Verified Colab restart archives stay separate from published CHT results."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from optimizer.cht.shared_restart import validate_fields
from optimizer.colab_packet import file_hash, json_bytes, pack, unpack
from .cases import read_case_config


def receipt(job, iteration):
    return {**job["identity"], "input": job["request"]["input"]["sha256"],
            "stage": "restart", "iteration": iteration}


def unpack_fields(bundle, scratch, study, job, iteration):
    identity = job["identity"]
    start = identity.get("resume_from", 0)
    limit = job["records"]["conditions.json"]["iterations"]
    if (identity.get("scope") != "shared-baseline" or study.name != identity["study"]
            or type(iteration) is not int or not start < iteration <= start + limit
            or file_hash(study/"operating.json") != job["operating_sha256"]
            or file_hash(study/"binding.json") != job["binding"]
            or (study/"baseline").exists()):
        raise ValueError("The returned restart does not match this unfinished study.")
    unpack(bundle, scratch, receipt(job, iteration))
    fields = validate_fields(scratch, study/"mesh", read_case_config(study/"binding.json"),
                             read_case_config(study/"operating.json"), iteration)
    if set(fields.values()) != {p for p in scratch.rglob("*") if p.is_file()}:
        raise ValueError("Unexpected files in the Colab restart.")
    return fields


def accept_restart(directory, job, study, bundle):
    iteration = job["iteration"]
    with TemporaryDirectory(dir=directory) as temp:
        unpack_fields(bundle, Path(temp), study, job, iteration)
    return {"iteration": iteration, "sha256": file_hash(bundle),
            "runtime_limit_h": job["records"]["conditions.json"]["runtime_limit_h"]}


def load_parent(store, job_id, project, case, study):
    folder = store/job_id
    if folder.is_symlink() or not (folder/"job.json").is_file():
        raise ValueError("The selected restart is unavailable.")
    parent = read_case_config(folder/"job.json")
    identity = parent["identity"]
    if (identity["job"] != job_id or identity.get("scope") != "shared-baseline"
            or parent.get("project_id") != project or identity["case"] != case.name
            or identity["study"] != study.name or parent["state"] != "partial"
            or not parent.get("restart") or not parent.get("shared_conditions")):
        raise ValueError("Select a verified restart from the current project, case and study.")
    return parent


def pack_shared(directory, job, study, files, parent):
    prefix = f"case/cht-workflow/{study.name}/"
    with TemporaryDirectory(dir=directory) as temp:
        if parent:
            info = parent["restart"]
            bundle = directory.parent/parent["identity"]["job"]/"restart.zip"
            if bundle.is_symlink() or not bundle.is_file() or file_hash(bundle) != info["sha256"]:
                raise ValueError("The saved restart is missing or changed.")
            fields = unpack_fields(bundle, Path(temp), study, parent, info["iteration"])
            files.update({prefix+"restart/"+name: source for name, source in fields.items()})
        manifest = pack(directory/"input.zip", job["identity"], files)
    # The next segment can use a different wall clock budget. All numerical
    # inputs, including the actual partition and wet addressing, must match.
    entries = {k:v for k,v in manifest["files"].items()
               if not k.startswith(prefix+"restart/") and k != prefix+"conditions.json"}
    conditions = dict(job["records"]["conditions.json"])
    conditions.pop("runtime_limit_h")
    fingerprint = sha256(json_bytes({"files": entries, "conditions": conditions})).hexdigest()
    if parent and parent["shared_fingerprint"] != fingerprint:
        (directory/"input.zip").unlink()
        raise ValueError("Mesh, solver inputs or materials changed since the saved iteration.")
    job["shared_fingerprint"] = fingerprint
    return manifest
