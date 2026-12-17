"""Local CalculiX execution with finite limits and no shell or process-wide environment edits."""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from ..cht.shared_mesh import require
from ..cht.solver import Cancelled


def runtime():
    path = (
        os.getenv("THEGO_CCX")
        or os.getenv("CCX")
        or shutil.which("ccx")
    )
    require(path and Path(path).is_absolute() and os.access(path, os.X_OK), "Install ccx or set THEGO_CCX.")
    env = os.environ.copy()
    lib = Path(path).parent.parent / "lib"
    if lib.is_dir():
        env["DYLD_FALLBACK_LIBRARY_PATH"] = str(lib) + ":" + env.get("DYLD_FALLBACK_LIBRARY_PATH", "")
    check = subprocess.run([path, "-v"], capture_output=True, text=True, timeout=10, env=env, check=False)
    version = re.search(r"Version\s+([\d.]+)", check.stdout + check.stderr)
    require(version, "Could not identify CalculiX.")
    return path, env, version[1]


def convergence(log):
    rows = re.findall(r"iteration=\s*(\d+), error=\s*(\S+), limit=\s*(\S+)", log)
    require(len(rows) > 1 and int(rows[-1][0]) > 0, "No final iterative residual.")
    iteration, error, limit = rows[-1]
    require(0 <= float(error) <= float(limit) < float("inf"), "Unconverged linear system.")
    return dict(iteration=int(iteration), error=float(error), limit=float(limit))


def solve(folder, cores, cancel, progress, timeout=900):
    path, env, version = runtime()
    threads = str(min(cores, os.cpu_count() or 1))
    env.update(OMP_NUM_THREADS=threads, CCX_NPROC_STIFFNESS=threads, OPENBLAS_NUM_THREADS="1")
    require(not (folder / "solve.frd").exists(), "Use a fresh analysis directory.")
    if cancel.is_set():
        raise Cancelled("Cancelled before launch.")
    progress(f"CalculiX {version} · {threads} threads")
    start = time.monotonic()
    with (
        (folder / "solve.log").open("wb") as output,
        subprocess.Popen(
            [path, "-i", "solve"], cwd=folder, env=env, stdout=output, stderr=subprocess.STDOUT
        ) as job,
    ):
        try:
            while job.poll() is None:
                if cancel.wait(0.25):
                    raise Cancelled("Local CalculiX cancelled.")
                if time.monotonic() - start > timeout:
                    raise TimeoutError("CalculiX time limit exceeded.")
        finally:
            if job.poll() is None:
                job.terminate()
                try:
                    job.wait(4)
                except subprocess.TimeoutExpired:
                    job.kill()
    log = (folder / "solve.log").read_text(errors="replace")
    require(
        job.returncode == 0 and "Job finished" in log and "*ERROR" not in log,
        f"CalculiX failed ({job.returncode}). " + log[-550:],
    )
    return {"version": version, "threads": int(threads), "seconds": time.monotonic() - start}
