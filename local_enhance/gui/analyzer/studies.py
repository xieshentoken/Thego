"""Study identities and display preferences. Never write to the simulation tree."""

import logging
import math
import re
from collections import defaultdict

from fastapi import HTTPException

from ..cases import atomic_json
from ..projects import CASE_LOCK
from . import catalog


def groups(rows):
    buckets = defaultdict(list)
    for row in rows:
        # Standalone previews can carry a binding without a result or project.
        if (
            not row.get("imported")
            and row.get("solver") in (catalog.CFD, catalog.CCX)
            and row.get("case")
            and "project_id" in row
            and isinstance(row.get("study"), str)
            and re.fullmatch("[a-f0-9]{12}", row["study"])
        ):
            buckets[row["project_id"], row["case"], row["study"]].append(row)
    for identity, members in buckets.items():
        if any(r["solver"] == catalog.CFD for r in members):
            # A new stage or changed audit must not inherit a hidden or reviewed state.
            key = catalog.fingerprint([identity, sorted(r["id"] for r in members)])
            yield key, members


def resolve(root, key):
    for token, members in groups(catalog.sources(root).values()):
        if token == key:
            return members
    raise HTTPException(409, "Study changed or unavailable. Refresh the result list.")


def preference(root, token):
    if not re.fullmatch("[a-f0-9]{64}", token):
        raise ValueError("Invalid study identity.")
    path = root / "workspace" / "analyzer-studies" / (token + ".json")
    if path.resolve() != path or path.is_symlink():
        raise ValueError("Unsafe study preference location.")
    return path


def annotate(root, rows):
    for key, members in groups(rows):
        try:
            file = preference(root, key)
            hidden = file.exists() and catalog.read(file).get("hidden") is True
        except (OSError, ValueError, RuntimeError) as exc:
            logging.getLogger(__name__).warning("Ignoring unavailable study preference %s: %s", key[:8], exc)
            hidden = False
        protected = any(r["solver"] != catalog.CFD or r["status"] != "Unverified" for r in members)
        for row in members:
            row.update(studyKey=key, studyHidden=hidden, studyProtected=protected, studyCount=len(members))
    return rows


def visibility(root, key, hidden):
    with CASE_LOCK:
        resolve(root, key)
        file = preference(root, key)
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_json(file, {"hidden": hidden})
    return {"hidden": hidden}


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def conditions(folder):
    snapshot = folder / "input-snapshot.json"
    if not snapshot.is_file():
        return {}
    saved = catalog.read(snapshot)
    if "conditions" in saved:
        return saved["conditions"]
    # Shared-grid verification records inherit only from the matching baseline.
    if "baseline_iteration" in saved and saved.get("mesh_sha256"):
        base = folder.parent / "baseline"
        if (base / "audit.json").is_file() and (base / "input-snapshot.json").is_file():
            prior = catalog.read(base / "input-snapshot.json")
            if (
                catalog.read(base / "audit.json").get("iteration") == saved["baseline_iteration"]
                and prior.get("mesh_sha256") == saved["mesh_sha256"]
            ):
                return prior.get("conditions", {})
    return {}


def maximum(values):
    return (
        max((v for v in values.values() if number(v) is not None), default=None)
        if isinstance(values, dict)
        else None
    )


def diagnostics(root, key):
    reports = []
    for r in resolve(root, key):
        if r["solver"] != catalog.CFD:
            continue
        folder = r["folder"]
        audit = catalog.read(folder / "audit.json")
        config = conditions(folder)
        threshold = number(config.get("peak_tolerance_K"))
        manifest = folder / "visualization-v1" / "manifest.json"
        names = {}
        if manifest.is_file():
            meta = catalog.read(manifest)
            if meta.get("step") == r["step"]:
                names = {x["region"]: x.get("name") for x in meta.get("regions", [])}
        drifts = []
        for part, drift in (audit.get("peak_drift_K") or {}).items():
            if number(drift) is not None:
                drifts.append({"part": part, "label": names.get(part) or part, "value": drift})
        checks = {k: v if isinstance(v, bool) else None for k, v in (audit.get("checks") or {}).items()}
        reports.append(
            {
                "stage": r["stage"],
                "design": r["design"],
                "status": r["status"],
                "step": r["step"],
                "limit": number(audit.get("iteration_limit")),
                "stop": audit.get("stop_reason"),
                "checks": checks,
                "window": audit.get("window"),
                "peak": number(audit.get("peak_K")),
                "tolerance": threshold,
                "residual": maximum(audit.get("maximum_residuals")),
                "residualLimit": number(config.get("residual_tolerance")),
                "energy": maximum(audit.get("energy_error")),
                "energyLimit": number(config.get("energy_tolerance")),
                "drifts": sorted(drifts, key=lambda x: -x["value"]),
            }
        )
    return {"reports": sorted(reports, key=lambda x: x["stage"])}
