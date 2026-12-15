"""Read completed fvDOM sweeps and signed wall integrals for a restart segment."""

from collections import deque
import json
import math
import re

from .convergence import WINDOW, _series


def heat_samples(stage, air, radiation):
    count = 3 if radiation else 2
    base = stage / "postProcessing" / air
    wet = _series(base / "thegoHeatSolid", "surfaceFieldValue.dat", count)
    outer = _series(base / "thegoHeatFar", "surfaceFieldValue.dat", count)
    samples = []
    for step in sorted(wet.keys() & outer.keys()):
        wall_rad = -wet[step][1] if radiation else 0.0
        far_rad = outer[step][1] if radiation else 0.0
        samples.append(
            dict(
                step=step,
                wall_conv=wet[step][0],
                wall_rad=wall_rad,
                far_conv=-outer[step][0],
                far_rad=far_rad,
            )
        )
    return samples


def intensity_window(stage, air, end, names):
    """Check the v2512 linear solves and the freshness of every required ray."""
    freq_text = (stage / "constant" / air / "radiationProperties").read_text()
    freq = int(re.search(r"\bsolverFreq\s+(\d+)", freq_text)[1])
    steps = deque(maxlen=WINDOW + freq)
    step, rays, maxima, singular = None, set(), {}, set()
    ray_line = re.compile(
        rb"Solving for (ILambda_\d+_\d+), Initial residual = [^,]*, Final residual = ([^,]*),"
    )
    with (stage / "solver.log").open("rb") as log:
        for line in log:
            if line.startswith(b"Time = "):
                value = line[7:].strip()
                if value.isdigit():
                    step = int(value)
                    rays = set()
                    maxima = {}
                    singular = set()
            elif b"Solving for ILambda_" in line and step is not None:
                m = ray_line.search(line)
                if m:
                    ray = m[1].decode()
                    rays.add(ray)
                    val = float(m[2])
                    maxima[ray] = (
                        max(maxima.get(ray, 0), val)
                        if math.isfinite(val) and val >= 0
                        else math.inf
                    )
                elif b"solution singularity" in line:
                    ray = re.search(rb"Solving for (ILambda_\d+_\d+)", line)
                    if ray:
                        singular.add(ray[1].decode())
            elif line.startswith(b"ExecutionTime =") and step is not None:
                if (rays or singular) and step <= end:
                    steps.append(
                        (step, rays, max(maxima.values(), default=0), singular)
                    )
                step = None
    required = set(names)
    recent = [row for row in steps if end - WINDOW < row[0] <= end]
    if not recent:
        return {
            "passed": False,
            "reason": "No completed radiation update in the new window",
        }
    ticks = [x[0] for x in recent]
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    worst = max(row[2] for row in recent)
    singular_steps = [row[0] for row in recent if row[3]]
    passed = (
        all(row[1] == required for row in recent)
        and not singular_steps
        and ticks[0] <= end - WINDOW + freq
        and end - ticks[-1] < freq
        and max(gaps, default=0) <= freq
        and math.isfinite(worst)
        and worst <= 1.01e-8
    )
    return {
        "passed": passed,
        "last_update": ticks[-1],
        "frequency": freq,
        "ray_count": len(required),
        "maximum_final_residual": worst if math.isfinite(worst) else None,
        "updates_in_window": len(recent),
        "singular_update_steps": singular_steps,
    }


def recheck(study, work, binding, snapshot, reported):
    """Independently audit the returned raw fields and the new segment's log."""
    from .convergence import ResidualHistory
    from .solver import RECOVERED_STOPS, SolveOutcome, audit
    from .continuation import RAY_EQUATION, RAY_PROFILE, manifest

    step = reported["iteration"]
    history = ResidualHistory()
    with (work / "solver.log").open("rb") as log:
        while block := log.read(1024**2):
            history.consume(block)
    interrupted = RECOVERED_STOPS.get(reported["stop_reason"])
    if interrupted:
        from .recovery import completed_steps

        if (
            reported.get("interruption_status") != interrupted[0]
            or reported.get("accepted") is not False
            or step not in completed_steps(work / "solver.log")
        ):
            raise ValueError(
                "Returned recovery does not identify a completed, unverified save"
            )
    elif step != history.iteration or reported.get("interruption_status"):
        raise ValueError("Solver log and terminal checkpoint iterations differ")
    outcome = SolveOutcome(
        step, reported["stop_reason"], None if interrupted else history.maximum(step)
    )
    state = {**binding, "materials": snapshot["materials"]}
    computed = audit(
        study,
        work,
        state,
        snapshot["conditions"],
        outcome,
        write_transfer=False,
        allow_short_segment=True,
    )
    files = manifest(work, binding, snapshot, step)
    if snapshot["conditions"]["radiation"]:
        lineage = json.loads((study / "continuation.json").read_text())
        profile = lineage.get("radiation_transport_profile")
        if profile:
            equation = (work / "system" / state["air"] / "fvSolution").read_text()
            if profile != RAY_PROFILE or equation.count(RAY_EQUATION) != 1:
                raise ValueError(
                    "Returned fvDOM transport solver differs from the requested profile"
                )
        rays = [k.split("/")[-1] for k in files if "/ILambda_" in k]
        radiation = intensity_window(work, state["air"], step, rays)
        computed["radiation_audit"] = radiation
        computed["checks"]["residuals"] &= radiation["passed"]
        computed["accepted"] = all(computed["checks"].values())
    for key in (
        "solid_out_W",
        "farfield_out_W",
        "radiation_W",
        "outer_radiation_W",
        "peak_K",
        "window_energy_error",
    ):
        if (
            key == "window_energy_error"
            and computed[key] is None
            and reported[key] is None
        ):
            continue
        if (
            not isinstance(reported[key], (float, int))
            or computed[key] is None
            or not math.isclose(
                computed[key], reported[key], rel_tol=1e-8, abs_tol=1e-8
            )
        ):
            raise ValueError(f"Independent field audit disagrees at {key}")
    if (
        computed["checks"] != reported["checks"]
        or computed["accepted"] != reported["accepted"]
    ):
        raise ValueError(
            "Independent convergence window disagrees with the remote verdict"
        )
    return {
        "checks": computed["checks"],
        "accepted": computed["accepted"],
        "window_energy_error": computed["window_energy_error"],
        "radiation": computed.get("radiation_audit"),
        "native_fields": len(files),
    }
