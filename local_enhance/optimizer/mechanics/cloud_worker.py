"""Standalone Colab job. The client sends only this worker, a checked deck and transport code."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from zipfile import ZIP_DEFLATED, ZipFile

from optimizer.colab_packet import file_hash, split, write_status
from optimizer.linux_runtime import JobMeter, capacity

OUTPUT = ("solve.frd", "solve.dat", "solve.sta", "solve.log")


def linear_static(deck):
    keys = []
    with deck.open("rb") as stream:
        for line in stream:
            key = line.strip().upper()
            if key.startswith(b"*") and not key.startswith(b"**"):
                keys.append(key)
    return (
        sum(k.split(b",")[0] == b"*STEP" for k in keys) == 1
        and keys.count(b"*STATIC") == 1
        and not any(
            k.startswith((b"*PLASTIC", b"*CONTACT", b"*VISCO", b"*CREEP", b"*GAP", b"*INCLUDE", b"*TIE"))
            or b"NLGEOM" in k
            for k in keys
        )
    )


def select(deck, host, threads):
    if not 1 <= threads <= host["cpus"]:
        raise ValueError("Thread count exceeds effective CPU capacity")
    default = shutil.which("ccx")
    if not default:
        raise RuntimeError("Missing compatibility ccx")
    mode = os.getenv("THEGO_CCX_ENGINE", "auto")
    if mode not in {"auto", "default", "pardiso", "pastix"}:
        raise ValueError("Unknown CalculiX engine")
    if mode != "default" and linear_static(deck):
        methods = ("pardiso",) if mode == "auto" else (mode,)
        for name in methods:
            executable = shutil.which("ccx-" + name)
            if not executable:
                continue
            stamp = Path(executable + ".sha256")
            if not stamp.is_file() or stamp.read_text().strip() != file_hash(Path(executable)):
                continue
            probe = subprocess.run([executable, "-v"], capture_output=True, text=True, timeout=15)
            if re.search(r"Version\s+2\.21\b", probe.stdout + probe.stderr):
                return executable, name
    return default, "default"


def run():
    owner = json.loads(Path("owner.json").read_text())
    deck = Path("solve.inp")
    if file_hash(deck) != owner["identity"]["deck"]:
        raise ValueError("Unexpected input digest")
    threads = owner["identity"]["cores"]
    exe, selected = select(deck, capacity(), threads)
    env = dict(
        os.environ,
        OMP_NUM_THREADS=str(threads),
        MKL_NUM_THREADS=str(threads),
        CCX_NPROC_EQUATION_SOLVER=str(threads),
        CCX_NPROC_STIFFNESS=str(threads),
        OPENBLAS_NUM_THREADS="1",
    )
    if selected == "pardiso":
        env["MKL_THREADING_LAYER"] = "GNU"
    meter = JobMeter()
    with Path("solve.log").open("wb") as log:
        with subprocess.Popen([exe, "-i", "solve"], stdout=log, stderr=subprocess.STDOUT, env=env) as proc:
            while proc.poll() is None:
                if Path("cancel").exists() or time.monotonic() - meter.started > 1800:
                    proc.kill()
                    raise RuntimeError("Cancelled or timed out")
                time.sleep(0.5)
    perf = meter.sample()
    text = Path("solve.log").read_text(errors="replace")
    if proc.returncode or "Job finished" not in text:
        raise RuntimeError("Incomplete or mismatched CalculiX solve")
    actual = re.search(r"\b(spooles|pardiso|pastix) solver\b", text, re.I)
    if selected != "default" and not re.search(r"\b" + selected + r"\b", text, re.I):
        raise RuntimeError("Accelerated solver did not confirm its identity")
    version = re.search(r"CalculiX Version ([\d.]+)", text)
    perf.update(
        solver=actual[1].lower() if actual else selected,
        threads=threads,
        version=version[1] if version else None,
        binary_sha256=file_hash(Path(exe)),
    )
    publish(owner, perf)


def publish(owner, perf):
    with ZipFile("result.tmp", "w", ZIP_DEFLATED, compresslevel=3) as archive:
        for name in OUTPUT:
            archive.write(name)
    path = Path("result.zip")
    Path("result.tmp").replace(path)
    packet = split(path, Path("."), "result")
    write_status(
        Path("progress.json"),
        dict(
            state="done",
            owner=owner,
            sha=packet["sha256"],
            transfer=packet,
            performance=perf,
            files={f: file_hash(Path(f)) for f in OUTPUT},
        ),
    )


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        write_status(Path("progress.json"), dict(state="failed", error=type(error).__name__))
        raise
