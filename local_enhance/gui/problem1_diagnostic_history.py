"""Reopen legacy Problem 1 precheck evidence without changing the saved study."""
from __future__ import annotations

import math
import re
from pathlib import Path

from fastapi import HTTPException

from .cases import case_config_path, read_case_config

STUDY_ID = re.compile(r"[0-9a-f]{12}")
NUMBER = r"(?:\d+(?:\.\d+)?|\.\d+)"
UNIFORM_FAILURE = re.compile(
    rf"(?:InfeasibleProblem: )?Problem 1 is INFEASIBLE: even the best uniform design "
    rf"\(v_d = (?P<fraction>{NUMBER})\) reaches "
    rf"T_max = (?P<peak>{NUMBER}) K > K_j = (?P<limit>{NUMBER}) K\."
)


def _record(folder: Path, relative: str) -> dict | None:
    path = folder / relative
    for part in (path, *path.parents):
        if part == folder:
            break
        if part.is_symlink():
            return None
    if not path.is_file():
        return None
    return read_case_config(path)


def _number(value):
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _matches(value, expected, tolerance):
    number = _number(value)
    return number is not None and math.isclose(number, expected, rel_tol=0, abs_tol=tolerance)


def _object(value):
    return value if isinstance(value, dict) else {}


def _precheck(reason, frozen_limit):
    if not isinstance(reason, str):
        return None
    match = UNIFORM_FAILURE.fullmatch(reason.split("\n", 1)[0].strip())
    if match is None:
        return None
    peak, limit, fraction = (float(match[key]) for key in ("peak", "limit", "fraction"))
    if not (math.isfinite(peak) and 0 < limit < peak and 0 <= fraction <= 1):
        return None
    if not _matches(frozen_limit, limit, 0.00051):
        return None
    return peak, fraction


def _stage_result(stages, stage):
    entry = _object(stages.get(stage))
    if entry.get("status") not in ("done", "unverified"):
        return {}
    return _object(entry.get("result"))


def _audit(folder, study_path, stages, binding, stage):
    result = _stage_result(stages, stage)
    audit = _record(folder, f"{study_path}/{stage}/audit.json") or {}
    step = audit.get("iteration")
    peak = _number(audit.get("peak_K"))
    mesh = binding.get("mesh_sha256")
    if (
        type(step) is not int or step < 1 or peak is None or peak <= 0
        or not mesh or audit.get("mesh_sha256") != mesh or result.get("mesh_sha256") != mesh
        or result.get("iteration") != step or not _matches(result.get("peak_K"), peak, 0.000001)
    ):
        return None
    return audit


def _view(root, case, study_path, stage, audit, key, label, *, fraction=None):
    # The viewer validates the CAD fingerprint and exact checkpoint identity again when opening.
    # Import here so this read-only adapter can also be used by the Runs catalog.
    from .cht_results import snapshot

    path = f"cases/{case}/{study_path}/{stage}/audit.json"
    available = False
    try:
        archive, manifest = snapshot(root, case, path)
        regions = manifest.get("regions")
        if isinstance(regions, list):
            for region in regions:
                if not isinstance(region, dict) or type(region.get("entity")) is not int:
                    continue
                fields = region.get("fields")
                surface = archive / f"{region['entity']}.surface.json.gz"
                if isinstance(fields, list) and "T" in fields and surface.is_file() and not surface.is_symlink():
                    available = True
                    break
    except (HTTPException, OSError, RuntimeError):
        pass
    source = audit.get("source")
    view = {
        "key": key, "label": label, "kind": "checkpoint", "path": path, "available": available,
        "source": source if isinstance(source, str) and source else "OpenFOAM",
        "peak_K": audit["peak_K"], "iteration": audit["iteration"],
        "test_only": audit.get("accepted") is not True and audit.get("accepted_for_test") is True,
    }
    if fraction is not None:
        view["fraction"] = fraction
    return view


def _matches_baseline(audit, baseline):
    if "baseline_iteration" in audit and audit["baseline_iteration"] != baseline["iteration"]:
        return False
    # Older local references lack a baseline step in the audit. Their saved cooling delta
    # ties them to the archived baseline peak. The Colab receipt also confirms the step.
    return _matches(audit.get("cooling_from_baseline_K"), baseline["peak_K"] - audit["peak_K"], 0.000001)


def _colab_precheck(folder, case, study, baseline, reference, limit):
    # Legacy operator continuation receipts use the selected baseline iteration in their filename.
    record = _record(
        folder, f"colab-evidence/warm-restart/operator-{baseline['iteration']}-continuation-status.json",
    ) or {}
    identity, stages = _object(record.get("identity")), _object(record.get("stages"))
    if identity.get("case") != case or identity.get("study") != study:
        return None
    job = identity.get("job")
    if not isinstance(job, str) or not re.fullmatch(r"[0-9a-f]{32}", job):
        return None
    cold, uniform = _object(stages.get("baseline")), _object(stages.get("verify-problem1"))
    if (cold.get("iteration") != baseline["iteration"] or not reference or not _matches_baseline(reference, baseline)
            or uniform.get("reference_only") is not True or uniform.get("iteration") != reference["iteration"]
            or not _matches(uniform.get("peak_K"), reference["peak_K"], 0.000001)):
        return None
    failure = _object(stages.get("problem1"))
    parsed = _precheck(failure.get("message"), limit)
    if (failure.get("status") != "infeasible" or not parsed
            or not _matches(failure.get("full_fill_K"), parsed[0], 0.00051)
            or not _matches(failure.get("limit_K"), limit, 0.000001)):
        return None
    return float(failure["full_fill_K"]), parsed[1]


def legacy_problem1_diagnostic(root: Path, case_id: str, study_id: str) -> dict | None:
    """Document older precheck failures with their original FEM and CFD sources."""
    if not STUDY_ID.fullmatch(study_id):
        return None
    try:
        folder = case_config_path(root, case_id).parent
        study_path = f"cht-workflow/{study_id}"
        stages = _record(folder, f"{study_path}/stages.json") or {}
        saved = stages.get("problem1")
        if saved is not None and _object(saved).get("status") != "error":
            return None
        conditions = _record(folder, f"{study_path}/conditions.json") or {}
        limit = _number(conditions.get("temperature_limit_K"))
        if limit is None or limit <= 0 or conditions.get("copper_rise_reduction_percent") is not None:
            return None
        binding = _record(folder, f"{study_path}/binding.json") or {}
        metadata = _record(folder, "step.json") or {}
        if not metadata.get("sha256") or binding.get("source_sha256") != metadata["sha256"]:
            return None
        baseline = _audit(folder, study_path, stages, binding, "baseline")
        if not baseline or not (baseline.get("accepted") is True or baseline.get("accepted_for_test") is True):
            return None
        snapshot = _record(folder, f"{study_path}/baseline/input-snapshot.json") or {}
        if snapshot.get("conditions") != conditions or snapshot.get("mesh_sha256") != binding.get("mesh_sha256"):
            return None
        reference = _audit(folder, study_path, stages, binding, "verify-problem1")
        if reference and (
            reference.get("reference_only") is not True or reference.get("constraint_satisfied") is not False
            or not _matches_baseline(reference, baseline)
        ):
            reference = None
        best = (_precheck(_object(saved).get("error"), limit) if saved is not None else
                _colab_precheck(folder, case_id, study_id, baseline, reference, limit))
        if not best or best[0] <= limit:
            return None
        peak, fraction = best
        views = [
            _view(root, case_id, study_path, "baseline", baseline, "copper", "Pure copper baseline",
                  fraction=0.0),
        ]
        if reference and _matches(reference.get("uniform_volume_fraction"), fraction, 0.00501):
            ref_snapshot = _record(folder, f"{study_path}/verify-problem1/input-snapshot.json") or {}
            if ref_snapshot.get("conditions") == conditions and ref_snapshot.get("mesh_sha256") == binding["mesh_sha256"]:
                views.append(
                    _view(root, case_id, study_path, "verify-problem1", reference, "uniform",
                          "Best uniform loading reference", fraction=reference["uniform_volume_fraction"]),
                )
        test_only = baseline.get("accepted") is not True
        return {
            "case": case_id, "study": study_id, "status": "precheck_unmet", "historical": True,
            "reason": "The best uniform loading exceeded the junction temperature limit during precheck.",
            "temperature_limit_K": limit, "peak_K": peak, "over_limit_K": peak - limit,
            "peak_source": "Thego FEM · frozen OpenFOAM wall",
            "baseline_iteration": baseline["iteration"], "uniform_fraction": fraction,
            "baseline_test_only": test_only, "workflow_test": test_only, "views": views,
            "field_note": "Stage 0 retained a FEM peak temperature. Available 3D fields are archived OpenFOAM checkpoints.",
        }
    except (HTTPException, OSError, RuntimeError, ValueError):
        # A legacy study without sufficient provenance remains available through its original records.
        return None
