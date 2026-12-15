"""Saved continuous sources and their manufacturing-recipe alternatives."""
from pathlib import Path
import logging
import math
import re
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from optimizer.cad_mesh import RUN_MESH
from optimizer.colab_packet import file_hash
from optimizer.recipe_study import SOURCE_FILE, recipe_config

from .cases import read_case_config
from .cht_derivation import ID, sample_limit, workspace


class RecipeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    levels: list[Annotated[FiniteFloat, Field(strict=True, ge=0, le=1)]] = Field(min_length=1, max_length=256)
    location: Literal["local", "colab"]


def source_inputs(path: Path, case: Path, levels):
    summary = read_case_config(path)
    mode = summary["mode"]
    record = summary.get("continuous_design")
    if not record:
        raise ValueError("This run predates continuous-field storage. Start a new optimisation to create a source.")
    folder = path.parent
    files = [folder / SOURCE_FILE.format(mode), folder / "config.json"]
    if not all(p.is_file() and not p.is_symlink() for p in files) or file_hash(files[0]) != record["sha256"]:
        raise ValueError("The original continuous field or configuration is unavailable.")
    cfg = recipe_config(read_case_config(files[1]), mode, levels)
    cfg.path = case / "config.json"
    backend = summary.get("backend", cfg["backend"])
    if mode == "problem1":
        cfg.opt["problem1"]["K_j"] = summary["stage0"]["K_j"]
    if cfg.raw.get("cad"):
        mesh = folder / RUN_MESH
        if mesh.is_symlink() or not mesh.is_file():
            raise ValueError("The original design mesh is unavailable.")
        files.append(mesh)
    if cfg["exterior"]["model"] == "csv":
        wall = (case / cfg["exterior"]["csv"]).resolve()
        if not wall.is_relative_to(case.resolve()) or not wall.is_file():
            raise ValueError("The original case wet-wall input is unavailable.")
    keys = ("stage0", "continuous_design", "baseline_transfer")
    original = {k: summary[k] for k in keys if k in summary}
    original["backend"] = backend
    return cfg, original, {p.name: p for p in files if p.name != "config.json"}


def source_path(job):
    if job.status != "done" or not job.cfg.path:
        raise HTTPException(409, "Open a finished saved run.")
    case = job.cfg.base_dir.resolve()
    path = job.out_dir.resolve() / f"summary_{job.mode}.json"
    if not path.is_relative_to(case / "results") or path.is_symlink() or not path.is_file():
        raise HTTPException(409, "The saved result is unavailable.")
    return case, path


def baseline_context(case, summary):
    transfer = summary.get("baseline_transfer") or {}
    key = transfer.get("baseline_study_id") or transfer.get("study_id")
    if not isinstance(key, str) or not re.fullmatch(ID, key) or transfer.get("acceptance") == "workflow_test":
        return None
    try:
        study = workspace(case, key)
        audit = study/"baseline/audit.json"
        if audit.resolve() != audit or not audit.is_file():
            return None
        checksum = file_hash(audit)
        data = read_case_config(audit)
        if (data.get("accepted") is not True or data.get("accepted_for_test") or data.get("reference_only")
                or transfer.get("baseline_audit_sha256", checksum) != checksum
                or data["iteration"] != transfer["CFD_iteration"] or data["peak_K"] != transfer["CFD_peak_K"]):
            return None
        raw, bound, conditions = (read_case_config(study/f) for f in
                                  ("config-snapshot.json", "binding.json", "conditions.json"))
        return {"id":key, "audit":checksum, "sample":sample_limit(raw, bound, conditions),
                "budget_percent":conditions.get("budget_percent")}
    except (HTTPException, ValueError, KeyError, TypeError, OSError):
        return None


def related_design(item, summary, context):
    if not context or item.get("mode") != summary["mode"]:
        return False
    transfer = item.get("baseline_transfer") or {}
    key = transfer.get("baseline_study_id") or transfer.get("study_id")
    if (key != context["id"] or transfer.get("acceptance") == "workflow_test"
            or transfer.get("baseline_audit_sha256", context["audit"]) != context["audit"]
            or any(transfer.get(k) != summary["baseline_transfer"][k] for k in ("CFD_peak_K","CFD_iteration"))):
        return False
    constraint = "K_j" if summary["mode"] == "problem1" else "V_budget_mm3"
    return math.isclose(item["verified_final"][constraint], summary["verified_final"][constraint], rel_tol=1e-10)


def family(case, path):
    summary = read_case_config(path)
    record = summary.get("continuous_design")
    if not record:
        return {"continuous": None, "schemes": []}
    rows, related = [], []
    context = baseline_context(case, summary)
    for candidate in sorted((case / "results").rglob(path.name)):
        if any(p.is_symlink() for p in (candidate, *candidate.parents) if p.is_relative_to(case)):
            continue
        try:
            item = read_case_config(candidate)
            same = (item.get("continuous_design") or {}).get("sha256") == record["sha256"]
            if not same and not related_design(item, summary, context):
                continue
            final = item["verified_final"]
            domain = final.get("local_fraction") or {}
            (rows if same else related).append({"cap":domain.get("composite_v_max",domain.get("allowed_max")),
                         "study":(item.get("baseline_transfer") or {}).get("study_id"),"path": f"cases/{case.name}/{candidate.relative_to(case).as_posix()}",
                         "default": not item.get("recipe_variant"), "levels": final.get("quantized_to"),
                         "T_max": final["T_max"], "V_dia_mm3": final["V_dia_mm3"],
                         "passed": final["constraint_satisfied"]})
        except (OSError, HTTPException, AttributeError, TypeError, KeyError):
            if candidate == path:
                raise
            logging.getLogger(__name__).warning("Skipping unreadable recipe comparison entry %s", candidate)
    return {"continuous": record, "schemes": sorted(rows, key=lambda r: not r["default"]),
            "related": related, "baseline":context}
