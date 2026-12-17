"""Isolated companion for an already running shared Colab verification."""
import argparse
from pathlib import Path
import re
from threading import Lock, Thread
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from optimizer.cht.convergence import STOP_FILE, ResidualHistory
from optimizer.cht.shared_workflow import convergence
from optimizer.cht.shared_setup import WINDOW, SAMPLE_INTERVAL
from .cases import read_case_config as read, atomic_json
from .colab_transport import ColabTransport
from .colab_results import check_origin
from .colab_verification import check_parents
from .colab_jobs import STATE_DIR


def verified_job(root, folder):
    job = read(folder / "job.json")
    identity = job["identity"]
    if (identity.get("scope") != "shared-verify" or identity["job"] != folder.name
            or not re.fullmatch("[a-f0-9]{12}", identity["study"])
            or identity["mode"] not in ("problem1", "problem2") or job.get("results")
            or job["request"]["identity"] != identity or not job.get("launched")):
        raise ValueError("Select a submitted, unreturned shared verification.")
    case, study = check_origin(root, job)
    stage = "verify-" + identity["mode"]
    check_parents(case, study, job, stage)
    return job, stage


def diagnostic_window(root, folder, job, stage, client, notice):
    _, study = check_origin(root, job)
    state = read(study / "binding.json")
    settings = job["records"]["conditions.json"]
    spec = read(study / "operating.json")
    start = job["parents"]["baseline"]["iteration"]
    source = f"work/case/cht-workflow/{study.name}/{stage}/"
    cache = folder / "save-check"
    cache.mkdir(exist_ok=True)
    client.download(source + "solver.log", cache / "solver.log")
    hist = ResidualHistory()
    hist.consume((cache / "solver.log").read_bytes())
    if hist.iteration < start + 2 * WINDOW:
        raise ValueError("Waiting for two pressure windows.")
    fluid = state["air"]
    fields = ["wetHeat"] + [f"{p}_{k}" for p in ("inlet", "outlet") for k in ("mass", "bulk", "pressure")]
    files = [(fluid, key, "surfaceFieldValue.dat") for key in fields]
    files += [(region, "peak_" + region, "fieldMinMax.dat") for region in settings["monitors"]]
    for index, (region, name, file) in enumerate(files, 1):
        if not re.fullmatch("coolant|body[0-9]+", region):
            raise ValueError("Unexpected monitor region.")
        notice["message"] = f"Checking monitor {index} / {len(files)} · {name}"
        rel = f"postProcessing/{region}/{name}/{start}/{file}"
        (cache / rel).parent.mkdir(parents=True, exist_ok=True)
        client.download(source + rel, cache / rel)
    power = job["parents"]["baseline"]["input_power_W"]
    for lag in range(WINDOW, -1, -SAMPLE_INTERVAL):
        report = convergence(cache, settings["monitors"], spec, state, power, settings,
                             hist, hist.iteration - lag, start=start)
        if not report or not report["checks"]["steady_pressure"]:
            raise ValueError("Missing monitor rows or unsteady pressure. Solver left running.")
    atomic_json(cache / "preflight.json", report)
    if not all(report["checks"].values()):
        failed = [key for key, ok in report["checks"].items() if not ok]
        raise ValueError(f"Step {hist.iteration} · {failed} · solver left running.")
    return hist.iteration


def save_checkpoint(root, folder, notice):
    job, stage = verified_job(root, folder)
    client = ColabTransport(job["config"], folder.name)
    for name in ("owner.json", "status.json"):
        client.download(name, folder / ("save-" + name))
    status = read(folder / "save-status.json")
    identity = job["identity"]
    if (read(folder / "save-owner.json") != {"identity": identity, "boot": job["boot"]}
            or status["identity"] != identity or status["input"] != job["request"]["input"]["sha256"]
            or status["state"] != "running" or status["stage"] != stage or job["state"] != "running"
            or (status.get("iteration") or 0) < job["parents"]["baseline"]["iteration"] + 100):
        raise ValueError("No matching live verification with two completed windows.")
    checked = diagnostic_window(root, folder, job, stage, client, notice)
    record = folder / "save-request.json"
    if record.exists():
        raise ValueError("A checkpoint was already requested.")
    atomic_json(record, {"identity": identity, "after": checked})
    client.upload(record, f"work/case/cht-workflow/{identity['study']}/{stage}/{STOP_FILE}")
    return "Checks passed through step " + str(checked) + ". Write requested. Waiting for reconstruction."


def create_app(root, job_id, port):
    folder = root / STATE_DIR / UUID(job_id).hex
    if not folder.is_dir() or folder.resolve() != folder:
        raise ValueError("Select an existing local Colab job.")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    lock = Lock()
    notice = {"message": ""}

    @app.get("/")
    def page():
        return FileResponse(Path(__file__).with_name("static") / "verification_recovery.html")

    @app.get("/state")
    def state():
        job = read(folder / "job.json")
        return dict(identity=job["identity"], session=job["config"]["session"], state=job["state"],
                    iteration=job.get("iteration"), message=job["message"], transfer=job.get("transfer"),
                    saved=(folder / "save-request.json").exists(), busy=lock.locked(), **{"notice": notice["message"]})

    @app.post("/{action}")
    def launch(action: str, request: Request):
        if (request.headers.get("origin") != f"http://127.0.0.1:{port}"
                or request.headers.get("x-thego-job") != folder.name or action not in ("save", "audit")):
            raise HTTPException(403, "Invalid operation or origin.")
        if not lock.acquire(False):
            raise HTTPException(409, "An operation is in progress.")

        def run():
            try:
                if action == "save":
                    notice["message"] = "Checking input hashes and the live solver…"
                    notice["message"] = save_checkpoint(root, folder, notice)
                else:
                    from .verification_return import recover
                    notice["message"] = "Checking the saved verification…"
                    notice["message"] = recover(root, folder, notice)
            except Exception as exc:
                notice["message"] = f"{type(exc).__name__} · {exc}"
            finally:
                lock.release()

        Thread(target=run, daemon=True).start()
        return {"started": True}

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("job")
    parser.add_argument("--port", default=18768, type=int)
    args = parser.parse_args()
    uvicorn.run(create_app(args.root.resolve(), args.job, args.port), host="127.0.0.1",
                port=args.port, access_log=False)
