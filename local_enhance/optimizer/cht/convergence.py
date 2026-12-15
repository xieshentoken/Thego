"""Convergence evidence for the steady OpenFOAM CHT workflow."""
from __future__ import annotations

from collections import deque
import math
from pathlib import Path
import re

WINDOW = 100
HEAT_INTERVAL = 5
RESIDUAL_TOLERANCE = 3e-3
STOP_FILE = "thego-steady-stop"

_EQUATIONS = ("h", "p_rgh", "Ux", "Uy", "Uz")
_METRICS = ("h_initial", *_EQUATIONS)
_STEP = re.compile(rb"^Time = (\d+)\s*$")
_RESIDUAL = re.compile(rb"Solving for (h|p_rgh|Ux|Uy|Uz), Initial residual = ([^,]+), Final residual = ([^,]+),")


class ResidualHistory:
    """Keep completed SIMPLE iterations from the solver log, including all required equations."""

    def __init__(self):
        self.completed = deque(maxlen=WINDOW + HEAT_INTERVAL)
        self.step = None
        self.residuals = {}
        self.partial_line = b""

    def consume(self, chunk: bytes) -> None:
        *lines, self.partial_line = (self.partial_line + chunk).split(b"\n")
        for line in lines:
            step = _STEP.fullmatch(line)
            residual = _RESIDUAL.search(line)
            if step:
                self.step = int(step[1])
                self.residuals = {}
            elif residual and self.step is not None:
                equation = residual[1].decode("ascii")
                readings = {equation: float(residual[3])}
                if equation == "h":
                    readings["h_initial"] = float(residual[2])
                for field, value in readings.items():
                    value = value if math.isfinite(value) and value >= 0 else math.inf
                    self.residuals[field] = max(self.residuals.get(field, 0), value)
            elif line.startswith(b"ExecutionTime =") and self.step is not None:
                self.completed.append((self.step, self.residuals))
                self.step = None

    @property
    def iteration(self) -> int:
        return self.completed[-1][0] if self.completed else 0

    def maximum(self, end: int, window_size: int = WINDOW) -> dict[str, float] | None:
        window = [(step, values) for step, values in self.completed if end - window_size < step <= end]
        if len(window) != window_size or [step for step, _ in window] != list(range(end - window_size + 1, end + 1)):
            return None
        if any(set(values) != set(_METRICS) or not all(map(math.isfinite, values.values())) for _, values in window):
            return None
        return {key: max(values[key] for _, values in window) for key in _METRICS}


def _series(directory: Path, filename: str, columns: int) -> dict:
    records = {}
    for path in directory.glob(f"*/{filename}"):
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 16384))
            if stream.tell():
                stream.readline()
            for line in stream:
                # The solver may still be writing an incomplete row.
                fields = line.split()
                if not line.endswith(b"\n") or len(fields) != columns or fields[0].startswith(b"#"):
                    continue
                try:
                    step, *values = map(float, fields)
                except ValueError:
                    continue
                if step.is_integer() and all(map(math.isfinite, values)):
                    records[int(step)] = values
    return records


def peak_window(case: Path, monitors: list[str], end: int) -> tuple[dict, dict] | None:
    peaks, drift = {}, {}
    for name in monitors:
        root = case / "postProcessing" / name / f"peak_{name}"
        rows = _series(root, "fieldMinMax.dat", 3)
        steps = range(end - WINDOW + 1, end + 1)
        if any(step not in rows for step in steps):
            return None
        values = [rows[step][1] for step in steps]
        peaks[name], drift[name] = values[-1], max(values) - min(values)
    return peaks, drift


def duct_window(case, air, radiation, end, ambient):
    from .duct import PORTS, port_balance
    root = case / "postProcessing" / air
    records = {}
    for port in PORTS:
        names = ["Mass", "Temperature"] + (["Gradient"] if port == "inlet" else []) + (["Radiation"] if radiation else [])
        for name in names:
            records[port, name] = _series(root / f"duct_{port}_{name}", "surfaceFieldValue.dat", 2)
    end_sample = end // HEAT_INTERVAL * HEAT_INTERVAL
    samples = range(end_sample - WINDOW + HEAT_INTERVAL, end_sample + 1, HEAT_INTERVAL)
    if any(i not in series for series in records.values() for i in samples):
        return {}
    data = {}
    for i in samples:
        enthalpy = sum(records[port, "Temperature"][i][0] for port in PORTS)
        radiated = sum(records[port, "Radiation"][i][0] for port in PORTS) if radiation else 0.
        data[i] = port_balance(records["inlet", "Mass"][i][0], records["outlet", "Mass"][i][0],
                               enthalpy, records["inlet", "Gradient"][i][0], radiated, ambient)
    return data


def heat_window(case: Path, air: str, radiation: bool, end: int, power: float, *, ports=None) -> float | None:
    ncols = 3 if radiation else 2
    root = case / "postProcessing" / air
    solid = _series(root / "thegoHeatSolid", "surfaceFieldValue.dat", ncols)
    far = _series(root / "thegoHeatFar", "surfaceFieldValue.dat", ncols)
    checkpoints = range(end // HEAT_INTERVAL * HEAT_INTERVAL - WINDOW + HEAT_INTERVAL,
                        end + 1, HEAT_INTERVAL)
    if any(step not in solid or step not in far or (ports is not None and step not in ports) for step in checkpoints):
        return None
    return max(
        max(abs(solid[step][0] - sum(solid[step][1:]) - power),
            abs(-far[step][0] + sum(far[step][1:]) + (ports[step]["port_heat_W"] if ports else 0.) - power)) / power
        for step in checkpoints
    )
