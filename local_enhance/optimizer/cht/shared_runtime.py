"""Cancellable native processing with the pinned OpenFOAM image."""
from pathlib import Path
import shutil
import subprocess
import time
import uuid

from .solver import IMAGE, Cancelled


def process(command, log: Path, cancel, timeout, poll=None, cwd=None, stop=None):
    if cancel.is_set():
        raise Cancelled("The shared CHT job was cancelled.")
    start = time.monotonic()
    with log.open("wb") as output, subprocess.Popen(command, cwd=cwd, stdout=output,
                                                   stderr=subprocess.STDOUT) as job:
        try:
            while job.poll() is None:
                if cancel.wait(0.5):
                    raise Cancelled("The shared CHT job was cancelled.")
                if time.monotonic() - start > timeout:
                    raise TimeoutError(f"{log.name} exceeded its time limit.")
                if poll is not None:
                    poll()
        finally:
            if job.poll() is None:
                if stop is not None:
                    stop()
                if job.poll() is None:
                    job.terminate()
    if job.returncode:
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 3800))
            detail = stream.read().decode(errors="replace").strip()
        raise ValueError(f"{log.name} exited {job.returncode}. {detail}")


def foam(case, script, log, cancel, timeout, poll=None, mount="/case"):
    docker = shutil.which("docker")
    if docker is None:
        raise ValueError("Docker and the pinned OpenFOAM v2512 image are required.")
    name = "thego-shared-" + uuid.uuid4().hex[:12]
    command = [docker, "run", "--rm", "--pull", "never", "--network", "none", "--name", name,
               "--mount", f"type=bind,source={case.resolve()},target={mount}", "--workdir", mount,
               "--entrypoint", "/bin/bash", IMAGE, "-c",
               "source /usr/lib/openfoam/openfoam2512/etc/bashrc && " + script]

    def stop():
        subprocess.run([docker, "stop", "--time", "5", name], capture_output=True, timeout=20, check=False)

    process(command, case / log, cancel, timeout, poll, stop=stop)
