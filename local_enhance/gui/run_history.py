"""Saved-run catalog and recoverable removal of result artifacts."""
from __future__ import annotations

import math
import re
import tempfile
from pathlib import Path

from fastapi import HTTPException

from optimizer.diamond_budget import selected_volume_mm3, study_part_volumes_mm3
from optimizer.manufacturing_export import MANUFACTURING_CSV

from optimizer.cht.continuation import supports_continuation
from .cases import atomic_json, case_config_path, read_case_config
from .problem1_diagnostics import diagnostic_runs
from .projects import CASE_LOCK, ProjectStore
from .uniform_history import SIDECAR

MODES = ("problem1", "problem2")
SUMMARIES = {f"summary_{mode}.json": mode for mode in MODES}
NAMES = "run-names.json"
ARTIFACTS = {"summary": "summary_{}.json", "history": "history_{}.csv", "vtk": "result_{}.vtk",
             "continuous": "continuous_{}.npz",
             "vd_csv": "vd_final_{}.csv", "manufacturing_csv": MANUFACTURING_CSV,
             "transient_trace": "transient_trace_{}.csv", "log": "run_{}.log"}
CHECKPOINTS = {"baseline": "OpenFOAM baseline", "verify-problem1": "Problem 1 · OpenFOAM verification",
               "verify-problem2": "Problem 2 · OpenFOAM verification"}
CHECKPOINT_ARCHIVE = re.compile(r"(baseline|verify-problem[12])-archive-[0-9a-f]{32}")


def has_manufacturing_csv(summary: dict) -> bool:
    files = summary.get("files")
    return isinstance(files, dict) and bool(files.get("manufacturing_csv"))


def find_run(root: Path, value: str) -> Path:
    relative = Path(value)
    parts = relative.parts
    if (relative.is_absolute() or ".." in parts or "\x00" in value or "\\" in value
            or len(parts) < 4 or parts[0] != "cases" or parts[2] != "results"
            or relative.name not in SUMMARIES):
        raise HTTPException(404, "Run not found.")
    case_path = case_config_path(root, parts[1])
    path = case_path.parent.joinpath(*parts[2:])
    if any(parent.is_symlink() for parent in (path, *path.parents) if parent != case_path.parent and parent.is_relative_to(case_path.parent)) or not path.is_file():
        raise HTTPException(404, "Run not found.")
    return path


def run_names(folder: Path) -> dict:
    path = folder / NAMES
    if path.is_symlink():
        raise HTTPException(409, "Run names cannot be stored in a symbolic link.")
    return read_case_config(path) if path.exists() else {}


def check_shared_verification(path: Path, stage: str, audit: dict) -> None:
    study = path.parent.parent
    binding = study / "binding.json"
    if binding.is_symlink():
        raise HTTPException(422, "Invalid mesh binding for the OpenFOAM verification.")
    if not binding.is_file() or read_case_config(binding).get("mesh_kind") != "shared-tet":
        return
    # Earlier writers published the thermal audit before checking the mapped conductivity.
    if (not audit.get("conductivity_writeback") or "constraint_satisfied" not in audit
            or (audit.get("accepted") is True and type(audit["constraint_satisfied"]) is not bool)):
        raise HTTPException(409, "The OpenFOAM verification did not finish its design checks.")
    stages = study / "stages.json"
    # Use the stage record only for its current attempt. Older standalone audits
    # and archived attempts carry their own completed writeback and verdict.
    if path.parent.name != stage:
        return
    if stages.is_symlink():
        raise HTTPException(422, "Invalid stage record for the OpenFOAM verification.")
    if not stages.is_file():
        return
    entry = read_case_config(stages).get(stage, {})
    expected = "done" if audit.get("accepted") else "unverified"
    if (not isinstance(entry, dict) or entry.get("status") != expected
            or not isinstance(entry.get("result"), dict) or entry["result"].get("iteration") != audit.get("iteration")):
        raise HTTPException(409, "This OpenFOAM verification has no matching completed stage.")


def checkpoint_design_volume(path: Path, case: Path, archived: bool) -> float | None:
    try:
        study = path.parent.parent
        step = case / "step.json"
        mesh = study / "binding.json"
        snapshot = path.parent / "input-snapshot.json"
        conditions = study / "conditions.json"
        if any(item.is_symlink() for item in (step, mesh, snapshot, conditions)):
            return None
        metadata = read_case_config(step)
        binding = read_case_config(mesh)
        if metadata["sha256"] != binding["source_sha256"]:
            return None
        settings = read_case_config(snapshot).get("conditions") if snapshot.is_file() else None
        if settings is None and not archived:
            settings = read_case_config(conditions)
        if settings:
            return selected_volume_mm3(study_part_volumes_mm3(metadata, binding), settings["design"])
    except (HTTPException, OSError, KeyError, TypeError, ValueError):
        return None
    return None


def available_from_audit(work, iteration):
    if (work / "transfer-v1/compact.json").exists():
        return False
    binding = work.parent / "binding.json"
    snapshot = work / "input-snapshot.json"
    saved = work / str(iteration)
    if (binding.is_symlink() or not binding.is_file() or snapshot.is_symlink()
            or not snapshot.is_file() or saved.is_symlink() or not saved.is_dir()):
        return False
    try:
        return supports_continuation(read_case_config(binding))
    except (OSError, HTTPException):
        return False


def read_checkpoint(root: Path, value: str) -> dict:
    relative = Path(value)
    parts = relative.parts
    archived = CHECKPOINT_ARCHIVE.fullmatch(parts[4]) if len(parts) == 6 else None
    stage = archived[1] if archived else parts[4] if len(parts) == 6 else None
    if (len(parts) != 6 or parts[0] != "cases" or parts[2] != "cht-workflow"
            or not re.fullmatch(r"[0-9a-f]{12}", parts[3]) or stage not in CHECKPOINTS
            or parts[5] != "audit.json" or "\x00" in value or "\\" in value):
        raise HTTPException(404, "OpenFOAM checkpoint not found.")
    folder = case_config_path(root, parts[1]).parent
    path = folder.joinpath(*parts[2:])
    # Audit paths identify a specific study even after the case is rebound.
    if any(p.is_symlink() for p in (path, path.parent, path.parent.parent, folder / parts[2])) or not path.is_file():
        raise HTTPException(404, "OpenFOAM checkpoint not found.")
    audit = read_case_config(path)
    if stage.startswith("verify-"):
        check_shared_verification(path, stage, audit)

    def finite(value):
        return value if type(value) in (int, float) and math.isfinite(value) else None

    def maximum(value, *extra):
        values = value.values() if isinstance(value, dict) else ()
        return max((number for item in (*values, *extra) if (number := finite(item)) is not None), default=None)

    peak, iteration = finite(audit.get("peak_K")), audit.get("iteration")
    if peak is None or peak <= 0 or type(iteration) is not int or iteration < 1:
        raise HTTPException(422, "The OpenFOAM checkpoint is missing its peak or solver iteration.")
    checks = audit.get("checks")
    checks = checks if isinstance(checks, dict) else {}
    reference = audit.get("reference_only") is True
    name = "Problem 1 · OpenFOAM maximum-loading reference" if stage == "verify-problem1" and reference else CHECKPOINTS[stage]
    if archived:
        name += " · Previous attempt"
    fields = path.parent / "visualization-v1" / "manifest.json"
    diamond = finite(audit.get("strict_diamond_mm3"))
    reference_volume = finite(audit.get("V_design_parts_mm3"))
    if reference_volume is None and diamond is not None:
        reference_volume = checkpoint_design_volume(path, folder, bool(archived))
    budget = finite(audit.get("budget_mm3"))
    check_names = ["steady_peaks", "energy_balance", "residuals"]
    duct = {}
    if "duct_flow" in checks:
        check_names.append("duct_flow")
        duct = {key: finite(audit.get(key)) for key in (
            "mean_inlet_velocity_m_s", "port_mass_error", "port_enthalpy_W",
            "port_diffusion_W", "port_radiation_W", "duct_wall_out_W")}
    return {"kind": "checkpoint", "path": relative.as_posix(), "case": parts[1], "study": parts[3],
            "project_id": ProjectStore(root).owner(parts[1]),
            "stage": stage, "name": name, "mtime": path.stat().st_mtime, "T_max": peak, "iteration": iteration,
            "can_continue": stage == "baseline" and available_from_audit(path.parent, iteration),
            "has_fields": fields.is_file() and not fields.is_symlink() and not fields.parent.is_symlink(),
            "accepted": audit.get("accepted") is True, "accepted_for_test": audit.get("accepted_for_test") is True,
            "reference_only": reference,
            "source": audit.get("source") if isinstance(audit.get("source"), str) else "OpenFOAM",
            "convection_W": finite(audit.get("convection_W")), "radiation_W": finite(audit.get("radiation_W")),
            "outer_convection_W": finite(audit.get("outer_convection_W")), "outer_radiation_W": finite(audit.get("outer_radiation_W")),
            "study_group": audit.get("study_group"), "radiation_audit": audit.get("radiation_audit"),
            "window_status": audit.get("window_status"),
            "parent_study": audit.get("parent_study"), "source_iteration": audit.get("source_iteration"),
            "cumulative_iteration": audit.get("cumulative_iteration"), "method": audit.get("method"),
            "peak_region": audit.get("peak_region") if isinstance(audit.get("peak_region"), str) else None,
            "input_power_W": finite(audit.get("input_power_W")), "solid_out_W": finite(audit.get("solid_out_W")),
            "farfield_out_W": finite(audit.get("farfield_out_W")), "V_dia_mm3": diamond,
            **duct,
            **({"V_design_parts_mm3": reference_volume} if reference_volume is not None else {}),
            **({"V_budget_mm3": budget} if budget is not None else {}),
            "max_energy_error": maximum(audit.get("energy_error"), audit.get("window_energy_error")),
            "max_residual": maximum(audit.get("maximum_residuals")), "max_peak_drift_K": maximum(audit.get("peak_drift_K")),
            "uniform_volume_fraction": finite(audit.get("uniform_volume_fraction")),
            "constraint_satisfied": audit.get("constraint_satisfied") if type(audit.get("constraint_satisfied")) is bool else None,
            "checks": {key: checks[key] if type(checks.get(key)) is bool else None
                       for key in check_names}}


def list_runs(root: Path) -> list[dict]:
    store = ProjectStore(root)
    result = []
    with CASE_LOCK:
        for case, project_id in store.catalog():
            results = case / "results"
            if not results.is_symlink():
                for path in results.rglob("summary_*.json"):
                    run = describe_run(store.root, path, case, project_id)
                    if run is not None:
                        result.append(run)
            workspace = case / "cht-workflow"
            if not workspace.is_symlink():
                for path in workspace.glob("*/*/audit.json"):
                    # An inherited audit is evidence for verification, not another CFD run.
                    if path.parent.name == "baseline" and (path.parents[1]/"derived.json").is_file():
                        continue
                    try:
                        result.append(read_checkpoint(store.root, path.relative_to(store.root).as_posix()))
                    except (HTTPException, OSError, RuntimeError):
                        continue
                result.extend(diagnostic_runs(store.root, case, project_id))
    return sorted(result, key=lambda entry: -entry["mtime"])


def describe_run(root: Path, path: Path, case: Path, project_id: str | None) -> dict | None:
    try:
        relative = path.relative_to(root).as_posix()
        path = find_run(root, relative)
        summary = read_case_config(path)
        mtime = path.stat().st_mtime
    except (HTTPException, OSError, RuntimeError):
        return None
    mode = SUMMARIES[path.name]
    if summary.get("mode") != mode:
        return None
    try:
        name = run_names(path.parent).get(mode)
    except (HTTPException, OSError):
        name = None
    final = summary.get("verified_final")
    final = final if isinstance(final, dict) else {}
    transfer = summary.get("baseline_transfer")
    transfer = transfer if isinstance(transfer, dict) else {}
    test = {"workflow_test": True} if transfer.get("acceptance") == "workflow_test" else {}
    execution = summary.get("execution")
    cloud = {"execution": "colab", "study": execution.get("study")} if (
        isinstance(execution, dict) and execution.get("location") == "colab") else {}
    study = transfer.get("study_id") or cloud.get("study")
    if isinstance(study, str) and re.fullmatch(r"[0-9a-f]{12}", study):
        cloud.update(study=study, stage=mode)
        origin = transfer.get("baseline_study_id")
        if isinstance(origin, str) and re.fullmatch(r"[0-9a-f]{12}", origin):
            cloud.update(baseline_study_id=origin, baseline_step=transfer.get("CFD_iteration"))
    return {"path": relative, "case": case.name, "project_id": project_id, "mode": mode,
            "run": path.parent.name, "name": name if isinstance(name, str) and name else path.parent.name,
            "mtime": mtime, "T_KS": final.get("T_KS"), "T_max": final.get("T_max"),
            "V_dia_mm3": final.get("V_dia_mm3"), "ok": final.get("constraint_satisfied"),
            "iterations": summary.get("iterations"), **test, **cloud}


def rename_run(path: Path, name: str) -> None:
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise HTTPException(422, "Use a single-line run name.")
    names = run_names(path.parent)
    names[SUMMARIES[path.name]] = name
    try:
        atomic_json(path.parent / NAMES, names)
    except OSError as exc:
        raise HTTPException(409, "Could not save the run name.") from exc


def trash_run(root: Path, path: Path) -> None:
    mode = SUMMARIES[path.name]
    folder = path.parent
    trash = root.resolve() / ".run-trash"
    if trash.is_symlink():
        raise HTTPException(409, "The run trash cannot be a symbolic link.")
    files = [folder / pattern.format(mode) for pattern in ARTIFACTS.values()]
    files.append(folder / SIDECAR.format(mode))
    foam_export = folder / f"result_{mode}_foam"
    if foam_export.is_dir() and not foam_export.is_symlink():
        files.append(foam_export)
    if any(file.is_symlink() for file in files):
        raise HTTPException(409, "This run has symbolic links in its result files.")

    try:
        trash.mkdir(mode=0o700, exist_ok=True)
        dest = Path(tempfile.mkdtemp(prefix=f"{mode}--", dir=trash))
        names = run_names(folder)
        atomic_json(dest / "restore.json", {"path": str(path.relative_to(root.resolve())),
                                            "name": names.get(mode, folder.name)})
        # Dedicated directories can move as a unit. Keep shared files and any
        # unrelated entries in place when multiple runs use the same directory.
        owned = {f.name for f in files} | {"config.json", "cad_mesh.npz", "input-wall.csv", "ofcase", NAMES}
        if folder.name != "results" and all(f.name in owned for f in folder.iterdir()):
            folder.rename(dest / "files")
            return

        moved = []
        try:
            for file in files:
                if file.is_file() or file == foam_export:
                    file.rename(dest / file.name)
                    moved.append(file)
            if mode in names:
                del names[mode]
                atomic_json(folder / NAMES, names)
        except OSError:
            for file in reversed(moved):
                (dest / file.name).rename(file)
            raise
    except OSError as exc:
        raise HTTPException(409, "Could not move the run files to the run trash.") from exc
