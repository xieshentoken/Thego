"""Cloud-side verification of a reconstructed shared solution. No solver is launched."""
from pathlib import Path
import sys

from .cht.convergence import ResidualHistory
from .cht.shared_setup import SAMPLE_INTERVAL, WINDOW, WRITE_INTERVAL
from .cht.shared_workflow import convergence, finish_verification, read, put
from .colab_packet import file_hash
from .colab_worker import Worker


def audit(root, request, progress):
    ident = request["identity"]
    stage = "verify-" + ident["mode"]
    status = read(root / "status.json")
    if (ident.get("scope") != "shared-verify" or status["state"] != "error"
            or status["identity"] != ident or status["input"] != request["input"]["sha256"]
            or status.get("ready") or status["stage"] != stage
            or "complete terminal evaluation window" not in status["message"]):
        raise ValueError("No matching stopped verification with a missing monitor window.")
    study = root / "work/case/cht-workflow" / ident["study"]
    target = study / stage
    settings = read(study / "conditions.json")
    state = read(study / "binding.json")
    state["materials"] = read(study / "materials-snapshot.json")
    spec = read(study / "operating.json")
    parents = read(study / "accepted.json")
    mode = ident["mode"]
    base, previous = parents["baseline"], parents[mode]
    snapshot = read(target / "input-snapshot.json")
    start = base["iteration"]
    stop = (start + settings["iterations"]) // WRITE_INTERVAL * WRITE_INTERVAL
    if (not base["accepted"] or not previous["accepted"] or snapshot["baseline_iteration"] != start
            or snapshot["mesh_sha256"] != state["mesh_sha256"] or snapshot["source_design"] != previous["summary"]
            or file_hash(target / "bin/chtMultiRegionLiquidFoam") != snapshot["solver_sha256"]):
        raise ValueError("The verification inputs or executable changed.")
    history = ResidualHistory()
    with (target / "solver.log").open("rb") as log:
        while block := log.read(1024 * 1024):
            history.consume(block)
    stamp = history.iteration
    if (not start + 2 * WINDOW <= stamp <= stop or not (target / str(stamp) / state["air"] / "U").is_file()
            or stamp != status["iteration"]):
        raise ValueError("Incomplete reconstructed fields or mismatched terminal iteration.")
    pressure_ok = True
    for lag in range(WINDOW, -1, -SAMPLE_INTERVAL):
        report = convergence(target, settings["monitors"], spec, state, base["input_power_W"],
                             settings, history, stamp - lag, start=start)
        if report is None:
            raise ValueError("An absolute-time monitor window is incomplete.")
        pressure_ok = pressure_ok and report["checks"]["steady_pressure"]
    report["checks"]["steady_pressure"] = pressure_ok
    result = finish_verification(study, target, stamp, stop, "saved_checkpoint", report, state, settings,
                                 spec, progress, snapshot["writeback"], mode, previous, base)
    result["checkpoint_reaudit"] = {"source_job": ident["job"], "sampling": "absolute_time",
                                    "original_stop": "writeNow", "pressure_windows_passed": pressure_ok}
    put(target / "audit.json", result)
    return target, result


def main(folder):
    source = folder.parent
    request = read(source / "request.json")
    worker = Worker(folder, request)
    worker.stage = "verify-" + worker.identity["mode"]
    worker.status["stages"][worker.stage] = {"status": "running"}
    try:
        worker.progress("Checking reconstructed fields against the solver history")
        target, result = audit(source, request, worker.progress)
        worker.publish(worker.stage, target, result)
        worker.update(state="done" if result["accepted"] else "partial", message="Checkpoint re-audit complete")
    except Exception as exc:
        worker.fail("error", f"{type(exc).__name__} · {exc}")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
