"""Resolve immutable result references through the project catalog, never through the active tab."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from fastapi import HTTPException

from . import presentation
from ..projects import ProjectStore
from ..run_history import CHECKPOINT_ARCHIVE, CHECKPOINTS, read_checkpoint

log = logging.getLogger(__name__)
LEGACY = "cht/visualization-v1/manifest.json"
CCX = "CalculiX"
CFD = "OpenFOAM"


def fingerprint(data):
    return sha256(
        json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def read(path: Path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 32 << 20:
        raise ValueError(f"Invalid result metadata: {path.name}")
    v = json.loads(path.read_bytes())
    if not isinstance(v, dict):
        raise ValueError(f"Invalid object in {path.name}")
    return v


def public(src):
    return {
        key: v
        for key, v in src.items()
        if key not in ("case_dir", "folder", "parent_path", "original", "parent_hashes")
    }


def _base(case, project, filename, stage, data):
    relative = filename.relative_to(case)
    path = str(Path("cases") / case.name / relative)
    key = fingerprint([project["id"], case.name, str(relative), stage, data])
    return dict(
        id=key,
        case=case.name,
        case_dir=case,
        project=project["name"],
        project_id=project["id"],
        folder=filename.parent,
        stage=stage,
        path=path,
        version="Unknown",
        demo=False,
        parent=None,
        date=datetime.fromtimestamp(filename.stat().st_mtime, timezone.utc).isoformat(),
    )


def rows_for_file(root, case, project, filename):
    data = read(filename)
    if filename.name == "analysis.json":
        if (
            filename.parent.name != data["id"]
            or data["case"] != case.name
            or data.get("project_id") not in (None, project["id"])
        ):
            raise ValueError("Inconsistent mechanical analysis identity")
        req = data["request"]
        for stage in ("result", "recheck"):
            recheck = stage == "recheck"
            if recheck and not data.get("verification"):
                continue
            row = _base(case, project, filename, stage, data)
            is_demo = req["settings"].get("basis") == "demo"
            label = data.get("label", "Analysis") + (
                " · Recheck" if recheck else " · Prediction" if data.get("verification") else " · Result"
            )
            source = data.get("source") or {}
            version_info = data["verification"] if recheck else data
            kind = req.get("source")
            audits = {
                k: v
                for k, v in data.get("inputs", {}).items()
                if re.fullmatch(r"cht-workflow/[0-9a-f]{12}/(?:baseline|verify-problem[12])/audit.json", k)
                and (kind == "baseline" and "/baseline/" in k or kind == "verification" and "/verify-" in k)
            }
            row.update(
                solver=CCX,
                summary=presentation.mechanical(data, recheck),
                prediction=bool(data.get("verification")) and not recheck,
                path=str(Path(row["path"]).parent),
                label=label + " · " + data["id"][:8],
                analysis=data["id"],
                step=data["verification"].get("iteration")
                if recheck
                else req.get("iteration") or source.get("iteration"),
                thermal_source="independent CFD" if recheck else kind,
                parent_hashes={} if recheck else audits,
                recheck_accepted=data["verification"].get("accepted") if recheck else None,
                study=data.get("study"),
                demo=is_demo,
                version=version_info.get("engine", {}).get("version") or "Unknown",
                status=("Demo · " if is_demo else "") + str(data.get("verdict", "Unknown")),
                parent_path=None if recheck else req.get("path"),
            )
            yield row
        return
    if filename.name == "manifest.json":
        row = _base(case, project, filename, "legacy", data)
        row.update(
            solver=CFD,
            folder=case / "cht",
            label=data.get("label", "OpenFOAM snapshot"),
            step=data["step"],
            study=None, summary={},
            status="Legacy · audit unknown",
        )
        yield row
        return
    stage = filename.parent.name
    study = filename.parent.parent
    if not re.fullmatch("[0-9a-f]{12}", study.name) or (
        stage not in CHECKPOINTS and not CHECKPOINT_ARCHIVE.fullmatch(stage)
    ):
        return
    row = _base(case, project, filename, stage, data)
    item = read_checkpoint(root, row["path"])
    status = (
        "Reference only"
        if item["reference_only"]
        else "Test only"
        if item["accepted_for_test"]
        else "Accepted"
        if item["accepted"]
        else "Unverified"
    )
    if item["stage"] == "baseline":
        try:
            snapshot = read(filename.parent / "input-snapshot.json")
            design = snapshot["conditions"]["design"]
            names = {snapshot["materials"][name]["name"] for name in design}
            if names == {"Copper matrix"}:
                row["matrix"] = "Pure copper"
        except (KeyError, OSError, ValueError, TypeError):
            pass  # Optional in historical snapshots. Never assume a baseline material.
    row.update(
        solver=CFD,
        study=study.name,
        summary=presentation.thermal(item, data),
        label=item["name"] + " · " + study.name[:6],
        step=item["iteration"],
        status=status,
        origin=item["source"],
        audit_sha256=sha256(filename.read_bytes()).hexdigest(),
        version=data.get("solver_version")
        or next(iter(re.findall(r"OpenFOAM (v[0-9.]+)", item["source"])), "Unknown"),
    )
    yield row


def sources(root):
    store = ProjectStore(root)
    projects = {p["id"]: p for p in store.list()}
    records = []
    for path, pid in store.catalog():
        project = projects.get(pid, dict(name="Local", id=pid))
        case = path.resolve(strict=True)
        if not case.is_relative_to(root.resolve()):
            continue
        context = presentation.context(case, read)
        files = list(case.glob("mechanics/*/analysis.json")) + list(case.glob("cht-workflow/*/*/audit.json"))
        if (case / LEGACY).is_file():
            files.append(case / LEGACY)
        for f in files:
            if f.parent.name == "baseline" and (f.parents[1]/"derived.json").is_file():
                continue
            if f.parent.name.startswith("."):
                continue
            try:
                for result in rows_for_file(root, case, project, f):
                    records.append({**result, **context})
            except (ValueError, KeyError, TypeError, OSError, HTTPException, AttributeError) as exc:
                log.warning("Unavailable result %s/%s: %s", case.name, f.relative_to(case), exc)
    for row in records:
        if row["solver"] != CCX or row["stage"] == "recheck":
            continue
        hashes = row["parent_hashes"]
        options = []
        for parent in records:
            if parent["solver"] != CFD or not parent["study"]:
                continue
            if any(row[k] != parent[k] for k in ("case", "project_id", "step")):
                continue
            if row["study"] and row["study"] != parent["study"]:
                continue
            original = re.sub("-archive-[0-9a-f]{32}/", "/", parent["path"])
            if hashes:
                relative = Path(*Path(original).parts[2:]).as_posix()
                if hashes.get(relative) != parent["audit_sha256"]:
                    continue
            elif row.get("parent_path") != parent["path"]:
                continue
            options.append(parent["id"])
        if len(options) == 1:
            row["parent"] = options[0]
    indexed = {r["id"]: r for r in sorted(records, key=lambda item: item["date"], reverse=True)}
    for row in indexed.values():
        presentation.identify(row, indexed.get(row["parent"]))
        try:
            path = presentation.alias_path(root, row["id"])
            if path.is_file():
                alias = read(path)["alias"]
                if isinstance(alias, str) and alias.isprintable() and len(alias) <= 60:
                    row["alias"] = alias
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Cannot load result alias %s: %s", row["id"][:8], exc)
    return indexed
