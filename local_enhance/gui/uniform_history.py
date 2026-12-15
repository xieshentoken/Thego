"""Load comparable thermal results using only the saved run records."""
from __future__ import annotations

import hashlib
import logging
import math
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from optimizer.uniform_comparison import same_fraction

from .cases import read_case_config

SIDECAR = "uniform_comparison_{}.json"
_log = logging.getLogger(__name__)
_positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
_volume = Annotated[float, Field(ge=0, allow_inf_nan=False)]
_fraction = Annotated[float, Field(ge=0, le=1)]
_mode = Literal["problem1", "problem2"]


class _Sample(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    fraction: _fraction
    T_max_K: _positive

    @field_validator("fraction", mode="before")
    @classmethod
    def allow_endpoint_roundoff(cls, v):
        if _number(v) is not None:
            if v > 1 and math.isclose(v, 1, rel_tol=2e-14):
                return 1.
            if v < 0 and same_fraction(v, 0):
                return 0.
        return v


class _Design(_Sample):
    mode: _mode
    V_dia_mm3: _volume
    uniform_T_max_K: _positive | None
    constraint_satisfied: bool | None


class _Comparison(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    version: Literal[1]
    source: Annotated[str, Field(min_length=1)]
    status: Literal["complete", "partial"]
    eligible_volume_mm3: _positive
    uniform: list[_Sample]
    designs: Annotated[list[_Design], Field(min_length=1, max_length=2)]
    physics_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    reason: str | None = None


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _same_peak(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=1e-6)


def _eligible(summary):
    for section, key in (("stage0", "V_hs_mm3"), ("bom", "heat_sink_volume_mm3")):
        data = summary.get(section)
        if isinstance(data, dict) and _number(data.get(key)) is not None:
            return data[key]
    return None


def validate_comparison(value: dict, summary: dict) -> dict:
    parsed = _Comparison.model_validate(value)
    points = sorted(parsed.uniform, key=lambda p: p.fraction)
    if any(same_fraction(a.fraction, b.fraction) for a, b in zip(points, points[1:])):
        raise ValueError("Uniform loading samples contain repeated fractions.")
    own = [design for design in parsed.designs if design.mode == summary["mode"]]
    if len(own) != 1 or len({d.mode for d in parsed.designs}) != len(parsed.designs):
        raise ValueError("The saved comparison must identify this run's verified design.")
    final = summary["verified_final"]
    eligible = _eligible(summary)
    if (eligible is not None and not math.isclose(parsed.eligible_volume_mm3, eligible, rel_tol=1e-9)
            or not _same_peak(own[0].T_max_K, final["T_max"])
            or not math.isclose(own[0].V_dia_mm3, final["V_dia_mm3"], rel_tol=1e-9, abs_tol=1e-9)
            or own[0].constraint_satisfied is not final.get("constraint_satisfied")):
        raise ValueError("The comparison disagrees with the saved verified design.")
    for design in parsed.designs:
        if not math.isclose(design.fraction, design.V_dia_mm3 / parsed.eligible_volume_mm3, rel_tol=2e-14):
            raise ValueError("The comparison's loading disagrees with its diamond volume.")
        if design.uniform_T_max_K is not None and not any(
            same_fraction(design.fraction, p.fraction) and _same_peak(design.uniform_T_max_K, p.T_max_K)
            for p in points
        ):
            raise ValueError("No uniform solve matches the saved same-loading comparison.")
    parsed.uniform = points
    return parsed.model_dump(exclude_unset=True)


def sidecar_comparison(sidecar: dict, summary_bytes: bytes, summary: dict) -> dict:
    if sidecar.get("summary_sha256") != hashlib.sha256(summary_bytes).hexdigest():
        raise ValueError("Uniform comparison was created for a different run snapshot.")
    return validate_comparison(sidecar.get("comparison"), summary)


def _saved(path, summary):
    if "uniform_comparison" in summary:
        return validate_comparison(summary["uniform_comparison"], summary)
    sidecar = path.with_name(SIDECAR.format(summary["mode"]))
    if sidecar.is_symlink():
        raise ValueError("The uniform comparison is a symbolic link.")
    if sidecar.exists():
        return sidecar_comparison(read_case_config(sidecar), path.read_bytes(), summary)
    return None


def _legacy(summary, snapshot):
    stage, final = summary.get("stage0") or {}, summary.get("verified_final") or {}
    if not isinstance(stage, dict) or not isinstance(final, dict):
        return None
    eligible, peak, volume = map(_number, (_eligible(summary), final.get("T_max"), final.get("V_dia_mm3")))
    if eligible is None or eligible <= 0 or peak is None or peak <= 0 or volume is None or volume < 0:
        return None
    fraction = volume / eligible
    if fraction > 1 and not math.isclose(fraction, 1, rel_tol=2e-14):
        return None
    fraction = min(1., fraction)
    samples = {}

    def sample(v, t):
        if _number(v) is not None and 0 <= v <= 1 and _number(t) is not None and t > 0:
            samples[v] = t

    sample(0, stage.get("T_max_Cu"))
    # The best fraction and transient sweep come from the original solve.
    sample(stage.get("v_best"), stage.get("T_max_best"))
    sweep = stage.get("uniform_sweep")
    for row in sweep if isinstance(sweep, list) else []:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            sample(row[0], row[1])
    if snapshot:
        sample(snapshot.get("optimization", {}).get("v_max"), stage.get("T_max_vmax"))
    match = next((t for v, t in samples.items() if same_fraction(v, fraction)), None)
    if summary.get("backend") == "openfoam":
        source = "OpenFOAM solid conduction"
    elif summary.get("baseline_transfer"):
        source = "Thego solid solve · frozen OpenFOAM wall"
    else:
        source = "Thego solid solve"
    return {"version": 1, "status": "partial", "source": source, "eligible_volume_mm3": eligible,
            "uniform": [{"fraction": v, "T_max_K": t} for v, t in sorted(samples.items())],
            "designs": [{"mode": summary["mode"], "fraction": fraction, "T_max_K": peak,
                         "V_dia_mm3": volume, "uniform_T_max_K": match,
                         "constraint_satisfied": final.get("constraint_satisfied")}],
            "reason": "Only the original run’s recorded uniform samples are available."}


def _study_key(summary):
    transfer = summary.get("baseline_transfer")
    execution = summary.get("execution")
    cloud_study = execution.get("study") if isinstance(execution, dict) else None
    if transfer is None:
        return ("standalone", cloud_study)
    if isinstance(transfer, dict):
        study = transfer.get("study_id")
        step = _number(transfer.get("CFD_iteration", transfer.get("baseline_iteration")))
        if isinstance(study, str) and study and step is not None and (not cloud_study or cloud_study == study):
            return ("baseline", study, step, transfer.get("acceptance"))
    return None


def _merge(result, peer, mode):
    # Coincident samples must agree in both runs, including near an endpoint.
    sorted_points = []
    for point in sorted(result["uniform"] + peer["uniform"], key=lambda p: p["fraction"]):
        if sorted_points and same_fraction(point["fraction"], sorted_points[-1]["fraction"]):
            if not _same_peak(point["T_max_K"], sorted_points[-1]["T_max_K"]):
                return result
        else:
            sorted_points.append(point)
    design = next(d for d in peer["designs"] if d["mode"] == mode)
    designs = []
    for final in sorted([*result["designs"], design], key=lambda d: d["mode"]):
        measured = next((p["T_max_K"] for p in sorted_points if same_fraction(p["fraction"], final["fraction"])), None)
        designs.append({**final, "uniform_T_max_K": measured})
    merged = {**result, "uniform": sorted_points, "designs": designs}
    if peer["status"] == "partial":
        merged["status"] = "partial"
        merged.setdefault("reason", peer.get("reason", "Some uniform samples are unavailable."))
    return merged


def _with_peer(result, case, summary):
    physics_id = result.get("physics_id")
    study = _study_key(summary)
    if not physics_id or len(result["designs"]) != 1 or study is None:
        return result
    mode = "problem2" if summary["mode"] == "problem1" else "problem1"
    candidates = []
    for path in (case / "results").rglob(f"summary_{mode}.json"):
        if any(p.is_symlink() for p in (path, *path.parents) if p != case and p.is_relative_to(case)):
            continue
        try:
            other = read_case_config(path)
            if other.get("mode") != mode or _study_key(other) != study or _is_reference(other):
                continue
            peer = _saved(path, other)
            if (peer and peer.get("physics_id") == physics_id and peer["source"] == result["source"]
                    and math.isclose(peer["eligible_volume_mm3"], result["eligible_volume_mm3"], rel_tol=1e-12)):
                candidates.append(peer)
        except (HTTPException, OSError, KeyError, TypeError, ValueError) as exc:
            _log.warning("Could not use comparison from %s: %s", path, exc)
        if len(candidates) > 1:
            return result
    return _merge(result, candidates[0], mode) if candidates else result


def _is_reference(summary):
    final = summary.get("verified_final") or {}
    return summary.get("reference_only") is True or (isinstance(final, dict) and final.get("reference_only") is True)


def attach_comparison(summary: dict, path: Path, case: Path, snapshot: dict | None = None) -> None:
    """Add comparison data to an in-memory summary. Reading a run never solves or rewrites it."""
    if _is_reference(summary):
        summary.pop("uniform_comparison", None)
        return
    try:
        result = _saved(path, summary)
        if result and path.is_relative_to(case / "results"):
            result = _with_peer(result, case, summary)
        if result is None:
            result = _legacy(summary, snapshot)
    except (HTTPException, OSError, KeyError, TypeError, ValueError) as exc:
        _log.warning("Invalid uniform comparison in %s: %s", path, exc)
        result = _legacy(summary, snapshot)
        if result:
            result["reason"] = "The saved comparison failed validation. Showing available Stage 0 samples."
    if result is None:
        summary.pop("uniform_comparison", None)
    else:
        summary["uniform_comparison"] = result
