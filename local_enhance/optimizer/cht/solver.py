"""Run the pinned v2512 solver and audit independent CFD checkpoints."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from shlex import quote
import shutil
import signal
import subprocess
from threading import Event
import time
import uuid

import numpy as np

from .duct import MASS_TOLERANCE
from .foam_data import field_values
from .convergence import (
    HEAT_INTERVAL, RESIDUAL_TOLERANCE, STOP_FILE, WINDOW, ResidualHistory, duct_window, heat_window, peak_window,
)
from .transfer import transfer_wall

IMAGE = "opencfd/openfoam-default@sha256:6e6b5b5d1762a4ccf7aaff7dd965586260811d28698596483ac244e1f69ded96"
RECOVERED_STOPS = {
    "cancelled_checkpoint": ("cancelled", "Cancelled"),
    "timeout_checkpoint": ("error", "Time limit reached"),
    "failed_checkpoint": ("error", "Solver failed"),
}


class Cancelled(RuntimeError):
    """The operator requested cancellation."""


@dataclass
class SolveOutcome:
    iteration: int
    stop_reason: str
    residuals: dict[str, float] | None
    interruption_reason: str | None = None


def solve(case: Path, state: dict, settings: dict, cancel: Event, progress, *, ranks: int = 1,
          executable: Path | None = None, foam_bashrc: Path | None = None) -> SolveOutcome:
    if type(ranks) is not int or ranks < 1:
        raise ValueError("OpenFOAM requires a positive integer rank count.")
    docker = shutil.which("docker") if foam_bashrc is None else None
    if docker is None and foam_bashrc is None:
        raise ValueError("Docker and the local OpenFOAM v2512 image are required.")
    container = "thego-cht-" + uuid.uuid4().hex[:14]
    application = "chtMultiRegionSimpleFoam"
    if executable is not None:
        path = executable.resolve().relative_to(case.resolve())
        if not executable.is_file():
            raise ValueError("The prepared OpenFOAM executable is missing.")
        application = quote(str(executable.resolve()) if foam_bashrc else f"/case/{path.as_posix()}")
    solver = f"exec {application}"
    if ranks > 1:
        # The prepared dictionaries must keep both owner cells of each implicit
        # face pair on the same rank. Reconstruct the fields for the usual audit.
        solver = (
            "decomposePar -allRegions -time 0 && "
            f"mpirun --allow-run-as-root --use-hwthread-cpus --mca btl_vader_single_copy_mechanism none -np {ranks} "
            f"{application} -parallel && exec reconstructPar -allRegions -latestTime"
        )
    if foam_bashrc is None:
        command = [docker, "run", "--rm", "--pull", "never", "--network", "none", "--name", container,
                   "--mount", f"type=bind,source={case.resolve()},target=/case", "--workdir", "/case",
                   "--entrypoint", "/bin/bash", IMAGE, "-c",
                   f"source /usr/lib/openfoam/openfoam2512/etc/bashrc && {solver}"]
        options = {}
    else:
        command = ["/bin/bash", "-c", f'foam=$1; shift; source "$foam" && test "$WM_PROJECT_VERSION" = v2512 && {solver}',
                   "thego", str(foam_bashrc)]
        options = {"cwd": case, "start_new_session": True}
    started = time.monotonic()
    log = case / "solver.log"
    history = ResidualHistory()
    limit = settings["iterations"]
    timeout_s = settings.get("runtime_limit_h", 48) * 3600
    tolerance = settings.get("residual_tolerance", RESIDUAL_TOLERANCE)
    power = sum(material["power_W"] for material in state["materials"].values())
    stop_requested = False
    checked = 0
    reported = started
    with log.open("wb") as output, subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, **options) as job:
        try:
            with log.open("rb") as console:
                while job.poll() is None:
                    if cancel.wait(0.5):
                        raise Cancelled("OpenFOAM run cancelled.")
                    if time.monotonic() - started > timeout_s:
                        raise TimeoutError("OpenFOAM exceeded its runtime limit.")
                    history.consume(console.read())
                    if foam_bashrc is not None and time.monotonic() - reported > 3:
                        progress(f"OpenFOAM iteration {history.iteration} / {limit}")
                        reported = time.monotonic()
                    checkpoint = history.iteration // HEAT_INTERVAL * HEAT_INTERVAL
                    if stop_requested or not checked < checkpoint < limit:
                        continue
                    residuals = history.maximum(checkpoint)
                    if residuals is None or max(residuals.values()) > tolerance:
                        checked = checkpoint
                        continue
                    temperatures = peak_window(case, settings["monitors"], checkpoint)
                    ports = (duct_window(case, state["air"], settings["radiation"], checkpoint, settings["ambient_K"])
                             if state.get("flow_ports") else None)
                    if ports is not None and (not ports or any(not r["port_direction_ok"] or r["port_mass_error"] > MASS_TOLERANCE for r in ports.values())):
                        continue
                    heat_error = heat_window(case, state["air"], settings["radiation"], checkpoint, power, ports=ports)
                    if temperatures is None or heat_error is None:
                        continue
                    checked = checkpoint
                    _, drift = temperatures
                    if max(drift.values()) <= settings["peak_tolerance_K"] and heat_error <= settings["energy_tolerance"]:
                        if executable and settings["radiation"]:
                            from .continuation import direction_fields
                            from .radiation_audit import intensity_window
                            rays = direction_fields(case, state["air"])
                            if not intensity_window(case, state["air"], checkpoint, rays)["passed"]:
                                continue
                        (case / STOP_FILE).touch()
                        stop_requested = True
                        progress(f"Convergence criteria met at iteration {checkpoint}; writing the final checkpoint")
                history.consume(console.read())
        finally:
            if job.poll() is None and docker is not None:
                subprocess.run([docker, "stop", "--time", "5", container], capture_output=True, timeout=20, check=False)
                if job.poll() is None:
                    job.terminate()
            elif job.poll() is None:
                try:
                    os.killpg(job.pid, signal.SIGTERM)
                    job.wait(timeout=8)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    os.killpg(job.pid, signal.SIGKILL)
    if job.returncode:
        tail = "\n".join(log.read_text(errors="replace").splitlines()[-8:])
        raise ValueError(f"OpenFOAM ended with status {job.returncode}. {tail}")
    end = history.iteration
    if not 0 < end <= limit or (end < limit and not stop_requested):
        raise ValueError(f"OpenFOAM stopped at unexpected iteration {end} (limit {limit}).")
    return SolveOutcome(end, "threshold_stop" if end < limit else "iteration_limit", history.maximum(end))


def audit(study: Path, case: Path, state: dict, settings: dict, outcome: SolveOutcome, *,
          write_transfer=True, allow_short_segment=False) -> dict:
    end = outcome.iteration
    transfer_options = {} if write_transfer else {"write_files": False}
    transfer = transfer_wall(study, case, end, state, settings, **transfer_options)
    power = sum(material["power_W"] for material in state["materials"].values())
    interrupted = RECOVERED_STOPS.get(outcome.stop_reason)
    temperatures = None if interrupted else peak_window(case, settings["monitors"], end)
    ports = (duct_window(case, state["air"], settings["radiation"], end, settings["ambient_K"])
             if state.get("flow_ports") else None)
    heat_error = None if interrupted else heat_window(case, state["air"], settings["radiation"], end, power, ports=ports)
    partial = allow_short_segment and (end < WINDOW or bool(interrupted))
    if partial:
        peaks = {name: float(np.max(field_values((case/str(end)/name/"T").read_text(),
                                                  "internalField", state["hex_counts"][name])))
                 for name in settings["monitors"]}
        spans = {}
    elif temperatures is None or heat_error is None:
        raise ValueError(f"Insufficient temperature or heat-balance history at OpenFOAM iteration {end}.")
    else:
        peaks, spans = temperatures
    tolerance = settings.get("residual_tolerance", RESIDUAL_TOLERANCE)
    errors = {key: abs(transfer[key] - power) / power for key in ("solid_out_W", "farfield_out_W")}
    checks = {
        "steady_peaks": not partial and max(spans.values()) <= settings["peak_tolerance_K"],
        "energy_balance": not partial and max(heat_error, *errors.values()) <= settings["energy_tolerance"],
        "residuals": outcome.residuals is not None and max(outcome.residuals.values()) <= tolerance,
    }
    if ports is not None:
        speed = settings["inlet_velocity_m_s"]
        checks["duct_flow"] = (transfer["port_direction_ok"] and transfer["port_mass_error"] <= MASS_TOLERANCE
                               and abs(transfer["mean_inlet_velocity_m_s"] - speed) <= speed * MASS_TOLERANCE
                               and all(row["port_direction_ok"] and row["port_mass_error"] <= MASS_TOLERANCE for row in ports.values()))
    result = {**transfer, "input_power_W": power, "energy_error": errors, "iteration": end,
              "peak_K": max(peaks.values()), "peak_region": max(peaks, key=peaks.get),
              "chip_peaks_K": peaks, "peak_drift_K": spans, "checks": checks, "accepted": all(checks.values()),
              "iteration_limit": settings["iterations"], "stop_reason": outcome.stop_reason,
              "residual_tolerance": tolerance, "maximum_residuals": outcome.residuals,
              "window_energy_error": heat_error,
              "mesh_sha256": state["mesh_sha256"]}
    if interrupted:
        status, reason = interrupted
        result.update(interruption_status=status, window_status=f"{reason}. Recovered completed save at step {end}.")
    elif partial:
        result["window_status"] = f"{end} of {WINDOW} completed steps; saved for continuation"
    return result


def geometry_fields(case: Path, iterations: int, name: str, count: int) -> tuple[np.ndarray, np.ndarray]:
    folder = case / str(iterations) / name
    centres = field_values((folder / "C").read_text(), "internalField", count, 3)
    volume = field_values((folder / "V").read_text(), "internalField", count)
    if (volume <= 0).any():
        raise ValueError(f"{name} has nonpositive strict-grid cell volumes.")
    return centres, volume
