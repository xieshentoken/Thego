"""Shared liquid verification uses the same saved fields and design as local verification."""
import math
import re

import numpy as np

from optimizer.cht.foam_data import field_values
from optimizer.cht.binding import MESH_FILES
from optimizer.cht.drift_review import reviewed
from optimizer.cht.convergence import ResidualHistory
from optimizer.cht.shared_workflow import convergence, native_volumes, snapshot_conductivity
from optimizer.colab_packet import file_hash, json_bytes
from .cases import read_case_config as read
from .colab_snapshot import SNAPSHOTS, freeze_config


def parents(case, study, mode):
    state = read(study / "binding.json")
    if (mode not in ("problem1", "problem2") or state.get("mesh_kind") != "shared-tet"
            or state.get("cooling_mode") != "liquid" or state.get("study_type") == "standalone"
            or read(study / "operating.json").get("circuits")):
        raise ValueError("Choose a shared STEP study with a single liquid circuit.")
    phases = read(study / "stages.json")
    manual = reviewed(study, phases.get("baseline", {}).get("result", {}))
    results = {}
    for key in ("baseline", mode):
        phase = phases.get(key, {})
        if key == "baseline" and manual and phase.get("status") == "unverified":
            results[key] = phase["result"]
            continue
        if phase.get("status") != "done" or phase.get("result", {}).get("accepted") is not True:
            raise ValueError(f"Complete and accept {key} first.")
        results[key] = phase["result"]
    base, design = results["baseline"], results[mode]
    if (base != read(study / "baseline/audit.json") or base["mesh_sha256"] != state["mesh_sha256"]
            or type(base["iteration"]) is not int or base["iteration"] <= 0
            or (not manual and not all(base["checks"].values()))):
        raise ValueError("Saved baseline audit changed.")
    if manual:
        if design.get("replay", {}).get("review") != manual:
            raise ValueError("The design references a different baseline decision.")
        results["manual_review"] = manual
    summary = case / "results" / f"cht-{study.name}-{mode}" / f"summary_{mode}.json"
    if (design["summary"] != summary.relative_to(case).as_posix()
            or summary.resolve() != case.resolve() / summary.relative_to(case)):
        raise ValueError("Choose the local Thego result of this study.")
    final = read(summary)["verified_final"]
    if any(design.get(k) != v for k, v in final.items()) or final["T_max"] != design["peak_K"]:
        raise ValueError("Saved design differs from its summary.")
    return state, results, summary.parent


def verification_inputs(case, study, mode):
    state, results, folder = parents(case, study, mode)
    if (study / ("verify-" + mode)).exists():
        raise ValueError("This design already has a verification.")
    if (file_hash(case / "source.step") != state["source_sha256"]
            or file_hash(study / "mother.npz") != state["mother_sha256"]):
        raise ValueError("STEP or solid mesh changed.")
    records = {name: read(study / name) for name in SNAPSHOTS}
    records["config-snapshot.json"] = freeze_config(records["config-snapshot.json"])
    baseline = study / "baseline"
    spec = read(study / "operating.json")
    if read(baseline / "input-snapshot.json") != dict(
            mesh_sha256=state["mesh_sha256"], operating=spec, conditions=records["conditions.json"],
            materials=records["materials-snapshot.json"]):
        raise ValueError("Baseline inputs no longer match this study.")
    paths = [study / key for key in ("binding.json", "operating.json", "mother.npz", "wet-addressing.npz")]
    paths += [folder / "cad_mesh.npz", folder / f"vd_final_{mode}.csv"]
    for name in ("constant", "system", str(results["baseline"]["iteration"])):
        directory = baseline / name
        if not directory.is_dir():
            raise ValueError("Missing reconstructed baseline fields.")
        paths.extend(p for p in directory.rglob("*") if p.is_file())
    files = {}
    for path in paths:
        if not path.is_file() or path.resolve() != case.resolve() / path.relative_to(case):
            raise ValueError("Missing or linked verification input.")
        files["case/" + path.relative_to(case).as_posix()] = path
    prefix = f"case/cht-workflow/{study.name}/"
    # Retention can remove duplicate topology after the original CFD return.
    # Rehydrate only those members from the same study, without changing its baseline.
    for region in state["tags"]:
        if not re.fullmatch(r"coolant|body[0-9]+", region):
            raise ValueError("Unexpected region in shared liquid verification.")
        required = MESH_FILES | ({"cellDecomposition"} if state["ranks"] > 1 else set())
        for name in required:
            rel = f"constant/{region}/polyMesh/{name}"
            canonical = study / "mesh" / rel
            if not canonical.is_file() or canonical.resolve() != study.resolve() / "mesh" / rel:
                raise ValueError("Original mesh topology is missing or linked.")
            destination = prefix + "baseline/" + rel
            if destination in files and file_hash(files[destination]) != file_hash(canonical):
                raise ValueError("Returned baseline and original topology differ.")
            files[destination] = canonical
    files.update({prefix + k: json_bytes(v) for k, v in {**records, "accepted.json": results}.items()})
    return dict(records=records, binding=file_hash(study / "binding.json"), accepted=list(results),
                inputs_digest={p.relative_to(case).as_posix(): file_hash(p) for p in files.values()
                               if not isinstance(p, bytes)},
                parents=results), files


def check_parents(case, study, job, stage):
    mode = job["identity"]["mode"]
    if stage != "verify-" + mode or not study:
        raise ValueError("Unexpected shared verification stage.")
    if parents(case, study, mode)[1] != job["parents"]:
        raise ValueError("The saved baseline or design changed during verification.")
    for name in SNAPSHOTS:
        record = read(study / name)
        if (freeze_config(record) if name == "config-snapshot.json" else record) != job["records"][name]:
            raise ValueError("Study settings changed during verification.")
    for key, checksum in job["inputs_digest"].items():
        source = case / key
        if not source.resolve().is_relative_to(case.resolve()) or file_hash(source) != checksum:
            raise ValueError("Verification inputs changed during transfer.")


def validate_writeback(work, study, stage, binding, settings, audit):
    mode = stage.removeprefix("verify-")
    _, accepted, folder = parents(study.parent.parent, study, mode)
    base, design = accepted["baseline"], accepted[mode]
    start, end = base["iteration"], audit["iteration"]
    if type(end) is not int or not start < end <= start + settings["iterations"]:
        raise ValueError("Invalid verification iteration.")
    snapshot = read(work / "input-snapshot.json")
    if not re.fullmatch("[0-9a-f]{64}", str(snapshot.get("solver_sha256", ""))):
        raise ValueError("Missing verification solver fingerprint.")
    for name in binding["solids"]:
        key = f"system/{name}/fvSolution"
        if file_hash(work / key) != file_hash(study / "baseline" / key):
            raise ValueError("Solid relaxation or solver settings changed.")

    def compare(name, conductivity):
        text = (work / str(end) / name / "betavSolid").read_text()
        field = field_values(text, "internalField", binding["cell_counts"][name])
        if not np.allclose(field, conductivity, rtol=1e-10, atol=0):
            raise ValueError("Returned conductivity differs from the local design.")

    mapped = snapshot_conductivity(study, folder, mode, binding, settings, compare,
                                   lambda name: native_volumes(study / "mesh", name))
    if (snapshot.get("baseline_iteration") != start or snapshot.get("mesh_sha256") != binding["mesh_sha256"]
            or snapshot.get("source_design") != design["summary"] or snapshot.get("writeback") !=
            {k: audit[k] for k in mapped} or mapped["conductivity_writeback"] != audit["conductivity_writeback"]
            or any(not math.isclose(mapped[k], audit[k], rel_tol=1e-8, abs_tol=1e-8)
                   for k in ("strict_diamond_mm3", "mother_diamond_mm3"))
            or not math.isclose(mapped["strict_diamond_mm3"], design["V_dia_mm3"], rel_tol=1e-8, abs_tol=1e-8)
            or not math.isclose(audit["cooling_from_baseline_K"], base["peak_K"]-audit["peak_K"], abs_tol=1e-7)):
        raise ValueError("Verification failed the design or baseline comparison.")
    if mode == "problem1":
        limit, key = design["K_j"], "temperature_limit_K"
        passed = audit["peak_K"] <= limit
    else:
        limit, key = design["V_budget_mm3"], "budget_mm3"
        passed = audit["strict_diamond_mm3"] <= limit * (1 + 1e-6)
    if audit.get(key) != limit or audit.get("constraint_satisfied") is not (passed if audit["accepted"] else None):
        raise ValueError("Verification used an inconsistent design constraint.")
    history = ResidualHistory()
    with (work / "solver.log").open("rb") as stream:
        while block := stream.read(1024 * 1024):
            history.consume(block)
    report = convergence(work, settings["monitors"], read(study / "operating.json"), binding,
                         base["input_power_W"], settings, history, end, start=start)
    if (history.iteration != end or not report
            or any(report[k] != audit[k] for k in ("peak_drift_K", "maximum_residuals", "window"))
            or (audit["accepted"] and not all(report["checks"].values()))):
        raise ValueError("Verification does not match its solver log and monitored fields.")
    return start
