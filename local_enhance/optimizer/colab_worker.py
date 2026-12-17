"""Execute a frozen Thego job in a prepared Colab Linux environment."""
from __future__ import annotations

from contextlib import contextmanager
from functools import partial
import json
import logging
import os
from pathlib import Path
import sys
import time

from .linux_runtime import JobMeter
from .cad_mesh import RUN_MESH
from .cht.binding import unpack_mesh
from .cht.shared_restart import SavedIteration, validate_fields
from .cht.solver import Cancelled, solve
from .cht.workflow import STAGES, calculate
from .colab_packet import join, pack, split, unpack, write_status
from .config import load_config
from .manufacturing_export import MANUFACTURING_CSV
from .mma_driver import InfeasibleProblem, finalize, prechecks, run_problem1, run_problem2
from .run import make_backend

log = logging.getLogger("optimizer")
OPTIMISATIONS = {"problem1": run_problem1, "problem2": run_problem2}


class JobLimit:
    def __init__(self, directory: Path, hours: float):
        self.cancel = directory / "cancel.json"
        self.deadline = time.monotonic() + hours * 3600

    def is_set(self) -> bool:
        if time.monotonic() >= self.deadline:
            raise TimeoutError("The Colab job reached its configured time limit.")
        return self.cancel.is_file()

    def wait(self, seconds: float) -> bool:
        time.sleep(seconds)
        return self.is_set()

    def check(self) -> None:
        if self.is_set():
            raise Cancelled("The Colab job was cancelled.")


@contextmanager
def stage_log(path: Path):
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
        handler.close()


def run_problem(case: Path, mode: str, limit: JobLimit, progress) -> Path:
    cfg = load_config(case / "config.json")
    target = case / "results" / mode
    target.mkdir(parents=True)
    write_status(target / "config.json", cfg.raw)
    started = time.monotonic()

    def iteration(record, _evaluation):
        limit.check()
        progress(f"Thego {mode}, iteration {record.iter}", record.iter)

    def comparison_progress(fraction):
        limit.check()
        progress(f"Evaluating uniform diamond at {fraction * 100:.5g} vol%")

    with stage_log(target / f"run_{mode}.log"):
        parent = case / "recipe-parent.json"
        if parent.is_file():
            from .recipe_study import analyze
            summary = analyze(case, target, cfg, mode, json.loads(parent.read_text()), progress, limit.check)
            summary["wall_time_s"] = time.monotonic() - started
            write_status(target / f"summary_{mode}.json", summary)
            return target
        progress("Building the STEP mesh" if cfg.raw.get("cad") else "Building the model grid")
        backend = make_backend(cfg, cfg["backend"], target)
        limit.check()
        progress("Checking feasibility")
        result = OPTIMISATIONS[mode](backend, cfg, prechecks(backend, cfg, mode), callback=iteration)
        limit.check()
        progress("Verifying and writing the design")
        summary = finalize(backend, cfg, result, target, comparison_progress=comparison_progress)
        limit.check()
        summary.update(backend=cfg["backend"], wall_time_s=time.monotonic() - started)
        write_status(target / f"summary_{mode}.json", summary)
    return target


def result_files(directory: Path, stage: str, outcome: dict) -> dict[str, Path]:
    if stage in OPTIMISATIONS:
        names = ("config.json", RUN_MESH, f"continuous_{stage}.npz", f"summary_{stage}.json", f"history_{stage}.csv", f"vd_final_{stage}.csv",
                 f"result_{stage}.vtk", f"run_{stage}.log", f"transient_trace_{stage}.csv",
                 MANUFACTURING_CSV.format(stage))
        return {name: directory / name for name in names if (directory / name).is_file()}
    files = {name: directory / name for name in ("audit.json", "input-snapshot.json", "wet-wall.csv",
                                                "frozen-wall.npz", "solver.log") if (directory / name).is_file()}
    # Publish the reconstructed checkpoint, the dictionaries and the audit's time series.
    for name in ("constant", "system", str(outcome["iteration"]), "postProcessing"):
        for path in (directory / name).rglob("*"):
            if path.is_file():
                files[path.relative_to(directory).as_posix()] = path
    return files


class Worker:
    def __init__(self, root: Path, request: dict):
        self.meter = JobMeter()
        self.root, self.request = root, request
        self.identity = request["identity"]
        self.limit = JobLimit(root, request["limit_h"])
        self.status = {"identity": self.identity, "input": request["input"]["sha256"], "state": "running",
                       "stages": {}, "ready": {}}
        self.stage = None
        self.continuation_monitor = None

    def update(self, **values):
        self.status.update(values, updated=time.time(), performance=self.meter.sample())
        write_status(self.root / "status.json", self.status)

    def progress(self, message: str, iteration: int | None = None):
        if self.continuation_monitor and message.startswith("OpenFOAM iteration "):
            from .cht.radiation_audit import heat_samples
            study, air, radiation = self.continuation_monitor
            self.status["heat_samples"]=heat_samples(study/"baseline",air,radiation)[-120:]
            iteration = int(message.split()[2])
        if self.identity.get("scope") in ("shared-baseline", "shared-verify") and message.startswith("OpenFOAM iteration "):
            iteration = int(message.split()[2])
        self.update(stage=self.stage, message=message, iteration=iteration)

    def publish(self, stage: str, directory: Path, result: dict):
        if not result.get("interruption_status"):
            self.limit.check()
        self.progress("Preparing the result download")
        bundle = self.root / f"{stage}.zip"
        pack(bundle, {**self.identity, "stage": stage, "input": self.request["input"]["sha256"]},
             result_files(directory, stage, result))
        transfer = split(bundle, self.root, stage)
        bundle.unlink()
        self.status["ready"][stage] = transfer
        self.status["stages"][stage] = {"status": "done" if result["accepted"] else "unverified"}
        if result.get("interruption_status"):
            self.status["stages"][stage] = {"status": result["interruption_status"], "error": result["interruption_reason"]}
        self.update()

    def run_cht(self, case: Path):
        study = case / "cht-workflow" / self.identity["study"]
        state = json.loads((study / "binding.json").read_text())
        settings = json.loads((study / "conditions.json").read_text())
        raw = json.loads((study / "config-snapshot.json").read_text())
        state["materials"] = json.loads((study / "materials-snapshot.json").read_text())
        if self.identity.get("scope") == "shared-verify":
            from .cht.shared_runtime import native_foam
            from .cht.shared_workflow import verify
            mode = self.identity["mode"]
            accepted = json.loads((study / "accepted.json").read_text())
            from .cht.drift_review import eligible
            review = accepted.get("manual_review", {})
            manual = (eligible(accepted["baseline"]) and review.get("study") == study.name
                      and review.get("reason") == "user_accepted_peak_drift"
                      and review.get("peak_drift_K") == accepted["baseline"]["peak_drift_K"])
            if (mode not in OPTIMISATIONS or state.get("mesh_kind") != "shared-tet"
                    or state.get("cooling_mode") != "liquid"
                    or not (accepted["baseline"]["accepted"] or manual) or not accepted[mode]["accepted"]):
                raise ValueError("Missing accepted shared-grid results.")
            self.stage = "verify-" + mode
            self.status["stages"][self.stage] = {"status": "running"}
            self.progress("Mapping the accepted design onto the copper baseline mesh")
            runner = partial(native_foam, bashrc=self.request["foam_bashrc"])
            result = verify(case, study, self.stage, state, settings, accepted,
                            self.limit, self.progress, runner=runner)
            if manual:
                result["baseline_review"] = review
                write_status(study / self.stage / "audit.json", result)
            self.publish(self.stage, study / self.stage, result)
            return
        if self.identity.get("scope") == "shared-baseline":
            from .cht.shared_runtime import native_foam
            from .cht.shared_workflow import baseline
            if state.get("mesh_kind") != "shared-tet" or state.get("study_type") == "standalone":
                raise ValueError("Unexpected grid for shared baseline.")
            self.stage = "baseline"
            self.status["stages"]["baseline"] = {"status":"running"}
            self.progress("Starting OpenFOAM v2512 baseline")
            runner = partial(native_foam, bashrc=self.request["foam_bashrc"])
            start = self.identity.get("resume_from", 0)
            try:
                result = baseline(case, study, state, settings, self.limit, self.progress, runner=runner,
                                  **({"resume_from": start} if start else {}))
            except SavedIteration as stop:
                self.limit.check()
                self.progress("Checking the restart fields", stop.iteration)
                spec = json.loads((study / "operating.json").read_text())
                files = validate_fields(study/"baseline"/str(stop.iteration), study/"mesh", state, spec, stop.iteration)
                self.progress("Preparing restart checkpoint", stop.iteration)
                bundle = self.root / "restart.zip"
                pack(bundle, {**self.identity, "stage":"restart", "iteration":stop.iteration,
                              "input":self.request["input"]["sha256"]}, files)
                self.status["ready"]["restart"] = split(bundle, self.root, "restart")
                bundle.unlink()
                self.status["stages"]["baseline"] = {"status":"paused"}
                self.update(state="partial", message="Time limit reached. Restart checkpoint ready.",
                            iteration=stop.iteration)
                return
            self.publish("baseline", study/"baseline", result)
            return
        frozen = self.identity.get("scope") == "frozen"
        if not frozen:
            unpack_mesh(study / "strict.tar.gz", study / "mesh")
        completed = json.loads((study / "accepted.json").read_text())
        native = partial(solve, foam_bashrc=Path(self.request["foam_bashrc"]))
        stages = STAGES
        if frozen:
            stages = ("baseline", "problem1", "problem2")
        elif (study / "continuation.json").is_file():
            stages = ("baseline",)
            self.continuation_monitor = study, state["air"], settings["radiation"]
        for stage in stages:
            self.limit.check()
            self.stage = stage
            if stage in completed:
                self.status["stages"][stage] = {"status": "done", "reused": True}
                self.update()
                continue
            prerequisite = stage.removeprefix("verify-") if stage.startswith("verify-") else "baseline"
            if stage != "baseline" and prerequisite not in completed:
                self.status["stages"][stage] = {"status": "skipped", "error": f"{prerequisite} did not pass."}
                self.update()
                continue
            self.progress(f"Starting {stage}")
            self.status["stages"][stage] = {"status": "running"}
            try:
                result = calculate(case, study, stage, state, settings, raw, completed, self.limit,
                                   self.progress, solve_stage=native)
                directory = (case / result["summary"]).parent if stage in OPTIMISATIONS else study / stage
                self.publish(stage, directory, result)
                if result.get("interruption_status") == "cancelled":
                    raise Cancelled(result["window_status"])
                if result.get("stop_reason") == "timeout_checkpoint":
                    raise TimeoutError(result["window_status"])
                if result["accepted"]:
                    completed[stage] = result
            except (Cancelled, TimeoutError):
                raise
            except (InfeasibleProblem, ValueError, OSError, RuntimeError) as exc:
                self.status["stages"][stage] = {"status": "error", "error": str(exc)[-1600:]}
                self.update()

    def run(self):
        self.progress("Verifying the frozen inputs")
        try:
            bundle = self.root / "input.zip"
            join(self.root, "input", self.request["input"], bundle)
            work = self.root / "work"
            work.mkdir()
            unpack(bundle, work, self.identity)
            bundle.unlink()
            case = work / "case"
            self.limit.check()
            if self.identity["study"]:
                self.run_cht(case)
            else:
                self.stage = self.identity["mode"]
                self.publish(self.stage, run_problem(case, self.stage, self.limit, self.progress), {"accepted": True})
            if "restart" in self.status["ready"]:
                return
            warning = any(row["status"] != "done" for row in self.status["stages"].values())
            self.update(state="partial" if warning else "done", message="Cloud processing complete")
        except Cancelled as exc:
            self.fail("cancelled", str(exc))
        except Exception as exc:
            log.exception("Colab worker failed")
            self.fail("error", f"{type(exc).__name__}: {str(exc)[-1600:]}")

    def fail(self, state, message):
        for row in self.status["stages"].values():
            if row.get("status") == "running":
                row["status"] = state
        self.update(state=state, message=message)


def main() -> None:
    directory = Path(sys.argv[1]).resolve()
    worker = Worker(directory, json.loads((directory / "request.json").read_text()))
    # Limit BLAS independently of the single-threaded MPI ranks. MKL loads lazily.
    os.environ["MKL_NUM_THREADS"] = str(min(worker.meter.host["cpus"], 8))
    os.environ.setdefault("MKL_THREADING_LAYER", "GNU")
    worker.run()


if __name__ == "__main__":
    main()
