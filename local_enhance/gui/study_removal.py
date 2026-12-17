"""Resolve a whole unverified OpenFOAM study and its dependencies before each move."""

import json
import re
from hashlib import sha256

from .analyzer import catalog
from .system_trash import checked, reject

POINTERS = ("current.json", "shared-preparation.json")


def directories(path):
    for child in path.iterdir():
        if child.is_symlink():
            reject("Linked study or dependency files cannot be reviewed safely.")
        yield child
        if child.is_dir():
            yield from directories(child)


def check_dependencies(case, study, audit_hashes):
    # Include records absent from the Analyzer (drafts, failed runs and archived stages).
    for name in ("results", "mechanics", "cht-workflow", "cht-checkpoint-drafts"):
        top = checked(case, name)
        if not top.exists():
            continue
        for child in top.iterdir():
            if child == study or (child.parent == study.parent and child.name in POINTERS):
                continue
            if child.is_symlink():
                reject("Linked dependency. Inspect the case before removing a study.")
            if study.name in child.name:
                reject(f"Study referenced by {name}/{child.name}.")
            files = directories(child) if child.is_dir() else (child,)
            for file in files:
                if file.suffix != ".json" or not file.is_file():
                    continue
                if file.stat().st_size > 32 << 20:
                    reject("Oversized dependency metadata. Inspect the case first.")
                # Compare decoded values too, including record keys containing paths.
                data = json.loads(file.read_bytes())
                serialized = json.dumps(data)
                if study.name in serialized or any(d in serialized for d in audit_hashes):
                    reject(f"Study referenced by {file.relative_to(case)}.")


def targets(store, members):
    row = members[0]
    study_id = row["study"]
    case = store.folder(row["case"]).resolve(strict=True)
    study = checked(case, "cht-workflow/" + study_id)
    if case != row["case_dir"] or not case.is_relative_to(store.root):
        reject("The original case location has changed.")
    if any(r["solver"] != catalog.CFD or r["status"] != "Unverified" for r in members):
        reject("Protected study. Accepted, reference, test or linked stress results must be kept.")
    stages = catalog.read(study / "stages.json")
    expected = {r["folder"] / "audit.json" for r in members}
    found = set()
    for path in directories(study):
        if path.name == "audit.json":
            found.add(path)
        if path.suffix.lower() in (".step", ".stp", ".frd") or path.name in ("analysis.json", "derived.json"):
            reject("Protected CAD, derived or structural files are present.")
    if found != expected or set(stages) != {r["stage"] for r in members}:
        reject("Unlisted or incomplete stages. Review the workflow before deletion.")
    for r in members:
        folder = r["folder"]
        if folder.parent != study or r["stage"] not in catalog.CHECKPOINTS:
            reject("Archived or unknown checkpoint. Keep the study.")
        audit = catalog.read(folder / "audit.json")
        stage = stages[r["stage"]]
        checks = audit.get("checks")
        if not (
            audit.get("accepted") is False
            and not audit.get("accepted_for_test")
            and not audit.get("reference_only")
            and stage.get("status") == "unverified"
            and stage.get("result") == audit
            and isinstance(checks, dict)
            and all(type(v) is bool for v in checks.values())
            and False in checks.values()
            and sha256((folder / "audit.json").read_bytes()).hexdigest() == r["audit_sha256"]
        ):
            reject("Only completed, explicitly unverified checkpoints can be removed.")
    check_dependencies(case, study, {r["audit_sha256"] for r in members})
    selected = [(study, "Study " + study_id)]
    for name in POINTERS:
        pointer = checked(study.parent, name)
        if pointer.exists():
            record = catalog.read(pointer)
            if not re.fullmatch("[a-f0-9]{12}", record.get("id", "")):
                reject("Invalid workflow pointer. Inspect the case before deletion.")
            if record["id"] == study_id:
                if name == "shared-preparation.json" and record.get("status") not in ("done", "error"):
                    reject("Mesh preparation is incomplete.")
                selected.append((pointer, name))
    return selected


def review(store, members):
    try:
        return targets(store, members)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError) as exc:
        reject("Cannot verify all study dependencies. Review the case metadata first: " + str(exc)[:120])
