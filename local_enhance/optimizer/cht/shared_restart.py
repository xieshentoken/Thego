"""Restart data for one liquid shared-grid baseline, independent of final audits."""
from pathlib import Path
import re
import time

from .foam_data import field_values, patches
from .convergence import STOP_FILE


class SavedIteration(Exception):
    def __init__(self, iteration):
        self.iteration = iteration
        super().__init__(f"Saved iteration {iteration} before the runtime limit")


class SaveWindow:
    """Keep the configured solver and job limits hard, reserving time to write and pack."""
    def __init__(self, seconds, job_deadline):
        now = time.monotonic()
        remaining = job_deadline - now
        # Leave time for validation and compression after OpenFOAM exits.
        self.seconds = min(seconds, remaining - min(600, remaining * .15))
        if self.seconds < 10:
            raise TimeoutError("Insufficient Colab runtime for a baseline and checkpoint.")
        self.deadline = now + self.seconds
        self.reserve = min(900, self.seconds * .20)
        self.requested = False

    def request(self, target, progress):
        if not self.requested and time.monotonic() >= self.deadline - self.reserve:
            (target / STOP_FILE).touch()
            self.requested = True
            progress("Saving the latest iteration before timeout")
        return self.requested


def required_fields(state, spec):
    fluid = state["air"]
    names = {"T", "p", "U", "p_rgh", "phi", "rho"}
    if spec["regime"] != "laminar":
        names.update(("k", "nut", "alphat", "epsilon" if spec["regime"] == "kEpsilon" else "omega"))
    return {fluid: names, **{part: {"T", "p"} for part in state["solids"]}}


def validate_fields(folder: Path, mesh: Path, state, spec, iteration: int):
    """Allow only complete global fields, never a processor tree or an executable case."""
    expected = required_fields(state, spec)
    if set(expected) != set(state["tags"]):
        raise ValueError("Inconsistent restart region list.")
    files = {}
    for region, fields in expected.items():
        poly = mesh / "constant" / region / "polyMesh"
        boundaries = patches(poly / "boundary")
        if not boundaries:
            raise ValueError(f"Missing mesh boundary for {region}.")
        for name in sorted(fields):
            path = folder / region / name
            if not path.is_file() or path.resolve() != folder.resolve() / region / name:
                raise ValueError(f"Missing restart field {region}/{name}.")
            content = path.read_text(encoding="ascii")
            kind = {"U":"volVectorField", "phi":"surfaceScalarField"}.get(name, "volScalarField")
            head, sep, boundary = content.partition("boundaryField")
            if (not sep or not re.search(rf'\blocation\s+"{iteration}/{region}"\s*;', head[:2048])
                    or not re.search(r"\bformat\s+ascii\s*;", head[:2048])
                    or not re.search(rf"\bclass\s+{kind}\s*;", head[:2048])
                    or not re.search(rf"\bobject\s+{name}\s*;", head[:2048])
                    or "#" in content or "$" in content or "\0" in content
                    or re.search(r"\b(?:coded\w*|code\w*|libs|functionObjectLibs)\b", boundary)
                    or boundary.count("{") != boundary.count("}")
                    or not re.search(r"}\s*;?\s*(?://[^\n]*)?\s*\Z", boundary)):
                raise ValueError(f"Invalid restart dictionary {region}/{name}.")
            if any(not re.search(rf"(?m)^\s*{re.escape(key)}\s*\{{", boundary) for key in boundaries):
                raise ValueError(f"Incomplete restart boundary {region}/{name}.")
            count = state["cell_counts"][region]
            if name == "phi":
                count = min(int(data["startFace"]) for data in boundaries.values())
            values = field_values(head, "internalField", count, 3 if name == "U" else 1)
            if name in ("T", "rho") and values.min() <= 0:
                raise ValueError(f"Nonpositive restart data {region}/{name}.")
            files[f"{region}/{name}"] = path
    return files


def salvage(target, state, spec, start, last, runner, cancel, progress):
    """After an overlong step, try the last periodic write shared by every rank."""
    ranks = state["ranks"]
    roots = [target] if ranks == 1 else [target / f"processor{i}" for i in range(ranks)]
    candidates = set.intersection(*({int(p.name) for p in root.glob("[0-9]*")
                                    if p.name.isdigit() and start < int(p.name) <= last} for root in roots))
    for stamp in sorted(candidates, reverse=True):
        if cancel.is_set():
            return
        progress(f"Checking periodic write at iteration {stamp}")
        try:
            folder = target / str(stamp)
            if ranks > 1 and not folder.exists():
                remaining = cancel.deadline - time.monotonic()
                if remaining < 20:
                    return
                runner(target, f"reconstructPar -allRegions -time {stamp}", "recovery.log",
                       cancel, remaining * .65)
            validate_fields(folder, target, state, spec, stamp)
        except (ValueError, OSError) as exc:
            progress(f"Skipping incomplete write {stamp}: {exc}")
            continue
        raise SavedIteration(stamp)
