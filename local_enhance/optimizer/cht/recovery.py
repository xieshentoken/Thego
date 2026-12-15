"""Recover a completed native write after a continuation solver has stopped."""

import re
import subprocess

from .continuation import manifest
from .solver import IMAGE
from .transfer import transfer_wall


def completed_steps(log):
    steps = set()
    active = None
    if log.is_file():
        with log.open("rb") as stream:
            for line in stream:
                if line.startswith(b"Time = "):
                    match = re.fullmatch(rb"Time = (\d+)\s*", line)
                    active = int(match[1]) if match else None
                elif active is not None and line.startswith(b"ExecutionTime ="):
                    steps.add(active)
                    active = None
    return steps


def saved_times(directory):
    if not directory.is_dir():
        return set()
    return {
        int(p.name)
        for p in directory.iterdir()
        if p.name.isascii() and p.name.isdigit() and not p.is_symlink() and p.is_dir()
    }


def reconstruct(work, step, foam):
    command = (
        'foam=$1; target_time=$2; shift 2; source "$foam" && test "$WM_PROJECT_VERSION" = v2512 '
        '&& exec reconstructPar -allRegions -time "$target_time"'
    )
    if foam:
        args = ["/bin/bash", "-c", command, "thego", str(foam), str(step)]
    else:
        args = [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--mount",
            f"type=bind,source={work.resolve()},target=/case",
            "--workdir",
            "/case",
            "--entrypoint",
            "/bin/bash",
            IMAGE,
            "-c",
            command,
            "thego",
            "/usr/lib/openfoam/openfoam2512/etc/bashrc",
            str(step),
        ]
    with (work / f"recovery-reconstruct-{step}.log").open("wb") as output:
        subprocess.run(
            args,
            cwd=work,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=600,
        )


def latest_recoverable(work, state, settings, ranks, foam, progress):
    complete = completed_steps(work / "solver.log")
    serial = saved_times(work)
    parallel = set()
    if ranks > 1:
        parallel = set.intersection(
            *(saved_times(work / f"processor{i}") for i in range(ranks))
        )

    def check(step):
        manifest(work, state, {"conditions": settings}, step)
        transfer_wall(work.parent, work, step, state, settings, write_files=False)

    for step in sorted(complete & (serial | parallel), reverse=True):
        if step in serial:
            try:
                check(step)
                return step
            except (OSError, ValueError) as exc:
                progress(f"Reconstructed save {step} is incomplete: {exc}")
        if step not in parallel:
            continue
        try:
            progress(f"Reconstructing the completed save at step {step}")
            reconstruct(work, step, foam)
            check(step)
            return step
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            progress(f"Could not recover step {step}: {exc}")
    return None
