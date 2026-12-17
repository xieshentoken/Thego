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


def native_foam(case, script, log, cancel, timeout, poll=None, *, bashrc):
    """Run only the generated v2512 baseline command inside the Colab worker."""
    import os
    import signal

    if not Path(bashrc).is_absolute() or not Path(bashrc).is_file():
        raise ValueError("Missing OpenFOAM environment file.")
    # The fixed partition may have more ranks than the runtime's physical cores.
    command = ["/bin/bash", "-c", 'foam=$1; shift; source "$foam" && test "$WM_PROJECT_VERSION" = v2512 || exit 1\n'
               'export OMPI_MCA_rmaps_base_oversubscribe=1\n' + script, "thego", bashrc]
    if cancel.is_set():
        raise Cancelled("Baseline cancelled before launch.")
    start = time.monotonic()
    with (case/log).open("wb") as output, subprocess.Popen(
            command, cwd=case, stdout=output, stderr=subprocess.STDOUT, start_new_session=True) as job:
        try:
            while job.poll() is None:
                if cancel.wait(0.5):
                    raise Cancelled("Baseline cancelled.")
                if time.monotonic() - start > timeout:
                    raise TimeoutError("OpenFOAM runtime limit exceeded.")
                if poll:
                    poll()
        finally:
            if job.poll() is None:
                try:
                    os.killpg(job.pid, signal.SIGTERM)
                    job.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(job.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    if job.returncode:
        with (case/log).open("rb") as stream:
            stream.seek(max(0, (case/log).stat().st_size-1350))
            raise ValueError(f"v2512 exited {job.returncode}: "+stream.read().decode(errors="replace"))
