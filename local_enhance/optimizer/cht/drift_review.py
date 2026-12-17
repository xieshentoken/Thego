"""A recorded user decision never changes the numerical convergence audit."""
import json
from .binding import digest


def eligible(audit):
    return (audit.get("accepted") is False and audit.get("stop_reason") == "iteration_limit"
            and audit.get("checks") == dict(steady_peaks=False, steady_pressure=True, mass_balance=True,
                                            residuals=True, energy_balance=True))


def decision(study, audit):
    if not eligible(audit) or json.loads((study / "baseline/audit.json").read_text()) != audit:
        raise ValueError("Only a saved baseline with peak drift as the sole failed check can be reviewed.")
    return dict(study=study.name, reason="user_accepted_peak_drift", iteration=audit["iteration"],
                peak_drift_K=audit["peak_drift_K"], sha256={key: digest(study / key) for key in (
                    "baseline/audit.json", "baseline/frozen-wall.npz", "baseline/input-snapshot.json",
                    "binding.json", "conditions.json", "config-snapshot.json", "materials-snapshot.json")})


def reviewed(study, audit):
    path = study / "drift-review.json"
    if not path.is_file():
        return None
    reviewed = json.loads(path.read_text())
    if reviewed != decision(study, audit):
        raise ValueError("Reviewed study data changed. The manual decision is no longer valid.")
    return reviewed
