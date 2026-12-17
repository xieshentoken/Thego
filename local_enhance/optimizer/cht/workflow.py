"""Physical stages of a bound steady CHT study."""
from __future__ import annotations

import json
from pathlib import Path
import re
import uuid

from .optimization import junction_limit, run_optimization, strict_design, workflow_config
from .setup import prepare
from .solver import Cancelled, SolveOutcome, audit, solve
from ..diamond_budget import percentage_budget, selected_volume_mm3, study_part_volumes_mm3

STAGES = ("baseline", "problem1", "problem2", "verify-problem1", "verify-problem2")


def freeze_study_budget(settings: dict, metadata: dict, binding: dict) -> dict:
    percent = settings.get("budget_percent")
    if percent is None:
        return settings
    volumes = study_part_volumes_mm3(metadata, binding)
    budget = percentage_budget(percent, selected_volume_mm3(volumes, settings["design"]))
    return {**settings, "design_parts_mm3": budget["design_parts_mm3"], "budget_mm3": budget["budget_mm3"]}


def validate_conditions(case: Path, study: Path, state: dict, settings: dict, raw: dict) -> None:
    if "source_h_relaxation" in settings and (
            state.get("mesh_kind") != "shared-tet" or state.get("cooling_mode") != "liquid"
            or state.get("study_type") == "standalone" or not 0 < settings["source_h_relaxation"] <= 1):
        raise ValueError("Heat-source relaxation requires a shared liquid study and a value in (0, 1].")
    if state.get("mesh_kind") != "shared-tet" and bool(state.get("flow_ports")) != (settings.get("inlet_velocity_m_s") is not None):
        raise ValueError("Specify a positive inlet speed only for a strict mesh with inlet and outlet patches.")
    solids = set(state["solids"])
    if "relaxed_sources" in settings:
        selected = settings["relaxed_sources"]
        if ("source_h_relaxation" not in settings or not selected or len(set(selected)) != len(selected)
                or not set(selected) <= solids or any(state["materials"][n]["power_W"] <= 0 for n in selected)):
            raise ValueError("Choose distinct heat-generating solids for relaxation.")
    design, monitors = set(settings["design"]), set(settings["monitors"])
    standalone = state.get("study_type") == "standalone"
    if standalone and (design or any(settings.get(k) is not None for k in
                                  ("budget_mm3", "budget_percent", "temperature_limit_K", "copper_rise_reduction_percent"))):
        raise ValueError("Standalone CFD does not use design regions or optimisation limits.")
    if (not standalone and not design) or not monitors or not (design | monitors) <= solids or design & monitors:
        raise ValueError("Choose distinct solid design regions and junction-temperature monitors.")
    for name in design:
        matrix = state["materials"][name]
        copper = re.search(r"copper|铜|銅|(?:^|[^a-z])cu(?:$|[^a-z])", matrix["name"], re.I)
        if not copper or len(set(matrix["k"])) != 1 or matrix["power_W"] > 0:
            raise ValueError(f"{name}: design regions require passive isotropic copper matrix data.")
    if sum(m["power_W"] for m in state["materials"].values()) <= 0 or state["materials"][state["air"]]["power_W"]:
        raise ValueError("The study requires positive heat input in its solids.")
    if standalone:
        return
    cfg = workflow_config(raw, case, study, state, settings)
    if cfg.raw["cad"] is None:
        raise ValueError("Select a bound STEP case.")


def calculate(case: Path, study: Path, stage: str, state: dict, settings: dict, raw: dict,
              completed: dict, cancel, progress, *, allow_test_baseline: bool = False,
              solve_stage=solve) -> dict:
    if stage in {"problem1", "problem2"}:
        summary, target = run_optimization(case, study, state, settings, raw, stage, completed["baseline"],
                                           cancel, progress, allow_test_baseline=allow_test_baseline)
        path = target / f"summary_{stage}.json"
        return {**summary["verified_final"], "source": "Thego",
                "peak_K": summary["verified_final"]["T_max"], "summary": str(path.relative_to(case)),
                "replay": summary["baseline_transfer"], "accepted": True}

    target = study / stage
    if target.exists():
        target.rename(study / f"{stage}-attempt-{uuid.uuid4().hex[:8]}")
    k_field, volumes = None, {}
    if stage.startswith("verify-"):
        mode = stage.removeprefix("verify-")
        previous = completed[mode]
        baseline_iteration = completed["baseline"].get("iteration", settings["iterations"])
        k_field, volumes = strict_design(study, (case / previous["summary"]).parent, mode, state, settings, baseline_iteration)
    progress("Preparing OpenFOAM v2512 on the strict grid")
    prepare(study, target, state, settings, k_field)
    (target / "input-snapshot.json").write_text(json.dumps({
        "mesh_sha256": state["mesh_sha256"], "conditions": settings, "materials": state["materials"],
    }, indent=2, allow_nan=False), encoding="utf-8")
    if cancel.is_set():
        raise Cancelled("OpenFOAM run cancelled.")
    progress("OpenFOAM v2512 running")
    lineage = None
    if stage == "baseline" and (study / "continuation.json").is_file():
        from .continuation import SOURCE_HASH, set_initial, executable, digest, execution_resources
        lineage = json.loads((study / "continuation.json").read_text())
        set_initial(target, study / "warm", lineage, state, settings)
        progress("Building conservative OpenFOAM v2512 solver")
        foam = getattr(solve_stage, "keywords", {}).get("foam_bashrc")
        ranks = lineage.get("ranks", 1)
        resources = execution_resources(target, ranks, study / "warm", foam)
        binary = executable(target, study / "conservative-v2512.tar.gz", foam)
        main = binary.parent/"source/chtMultiRegionSimpleFoam/chtMultiRegionSimpleFoam.C"
        receipt = {**lineage, "solver_sha256": digest(binary), "source_sha256": SOURCE_HASH,
                   "compiled_main_sha256": digest(main), "openfoam": "v2512", "resources": resources}
        (target / "system/continuation-receipt.json").write_text(json.dumps(receipt, indent=2))
        progress("Solving conservative temperature, flow and radiation fields")
        for name, expected in lineage.get("partition",{}).items():
            import shutil
            src=study/"partition"/name
            if digest(src)!=expected:
                raise ValueError(f"Partition changed at {name}")
            shutil.copyfile(src,target/name)
        try:
            outcome = solve_stage(target, state, settings, cancel, progress, executable=binary, ranks=ranks)
        except (Cancelled, TimeoutError, ValueError) as exc:
            from .recovery import latest_recoverable
            step = latest_recoverable(target, state, settings, ranks, foam, progress)
            if step is None:
                raise
            reason = "failed_checkpoint"
            if isinstance(exc, Cancelled):
                reason = "cancelled_checkpoint"
            elif isinstance(exc, TimeoutError):
                reason = "timeout_checkpoint"
            outcome = SolveOutcome(step, reason, None, interruption_reason=str(exc))
    else:
        outcome = solve_stage(target, state, settings, cancel, progress)
    progress("Checking convergence and heat balance")
    audit_options = {"allow_short_segment": True} if lineage else {}
    result = {**audit(study, target, state, settings, outcome, **audit_options), **volumes, "source": "OpenFOAM v2512"}
    if lineage:
        if result.get("interruption_status"):
            result["interruption_reason"] = outcome.interruption_reason
        if settings["radiation"]:
            from .continuation import manifest
            from .radiation_audit import intensity_window
            current_fields = manifest(target, state, {"conditions": settings}, outcome.iteration)
            rays = [name.split("/")[-1] for name in current_fields if "/ILambda_" in name]
            verification = intensity_window(target, state["air"], outcome.iteration, rays)
            result["radiation_audit"] = verification
            result["checks"]["residuals"] &= verification["passed"]
            result["accepted"] = all(result["checks"].values())
        result.update(study_group=lineage.get("study_group",study.name), parent_study=lineage["parent_study"], source_iteration=lineage["source_step"],
                      method=lineage["method"], radiation=settings["radiation"],
                      cumulative_iteration=(lineage.get("source_total",lineage["source_step"]) + outcome.iteration
                                            if lineage["method"] == "continue" else outcome.iteration))
    if stage.startswith("verify-"):
        result["cooling_from_baseline_K"] = completed["baseline"]["peak_K"] - result["peak_K"]
        if "V_design_parts_mm3" in previous:
            result["V_design_parts_mm3"] = previous["V_design_parts_mm3"]
        if stage == "verify-problem1":
            limit = junction_limit(settings, completed["baseline"])
            result["temperature_limit_K"] = limit
            result["constraint_satisfied"] = result["peak_K"] <= limit
        else:
            limit = settings["budget_mm3"]
            result["budget_mm3"] = limit
            result["constraint_satisfied"] = result["strict_diamond_mm3"] <= limit * (1 + 1e-6)
        if not result["accepted"]:
            result["constraint_satisfied"] = None
    (target / "audit.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result
