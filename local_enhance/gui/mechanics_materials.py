"""Read-only material candidates for an explicitly selected thermal parent."""
import json
import logging
import re

from optimizer.cht.shared_mesh import require
from optimizer.mechanics.model import Settings
from .mechanics_checkpoint import native_parent, original_mesh


def previous_inputs(files, parent, mesh, solids):
    """Never follow current.json or select a sibling study by part name."""
    base = files.case / "mechanics"
    matches = []
    if base.is_symlink():
        raise ValueError("Unsafe mechanical history.")
    for path in base.glob("*/analysis.json"):
        uid = path.parent.name
        if not re.fullmatch("[0-9a-f]{32}", uid) or path.resolve() != path:
            continue
        try:
            record = json.loads(path.read_bytes())
            request = record["request"]
            if (record["case"] != files.case.name or record["id"] != uid
                    or any(request.get(k) != getattr(parent, k) for k in ("path", "iteration", "source"))
                    or request["search"]["kind"] != "saved"
                    or request["settings"]["mesh"] != mesh):
                continue
            if files.link and record["study"] != files.study.name:
                continue
            inputs = record["inputs"]
            if native_parent(files, parent, record, include_replays=True):
                from optimizer.cad_mesh import CadMesh
                from optimizer.mechanics.model import mesh_id
                require(mesh_id(CadMesh.open(original_mesh(files, record))) == mesh, "Different native parent mesh.")
            elif any(inputs.get(k) != v for k, v in files.hashes.items() if k.endswith(("audit.json", "step.json",
                    "cad_mesh.npz", "mother.npz", "binding.json", "config.json", "summary_problem1.json", "summary_problem2.json"))):
                continue
            saved = Settings.model_validate(request["settings"])
            require(set(saved.materials) == set(solids), "History solids changed.")
            source = record["source"]
            matches.append(dict(id=uid, settings=saved, low_K=source.get("nodal_min_K"),
                                high_K=source.get("nodal_max_K"), load=source.get("thermal_load_sha256"),
                                modified=path.stat().st_mtime_ns))
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            logging.getLogger(__name__).warning("Skipping incompatible stress inputs %s", uid)
    return sorted(matches, key=lambda item: -item["modified"])


def material_context(files, parent, reference, mesh, policy="rebase"):
    """The parent mesh determines the solid set. Never infer elasticity from k."""
    import numpy as np
    from optimizer.cad_mesh import CadMesh
    from optimizer.cad_setup import CadPart
    from optimizer.mechanics.model import mesh_id
    from optimizer.mechanics.from_step import compile_material

    grid = CadMesh.open(files.track(files.study / "mother.npz" if files.mode == "baseline"
                                    else files.run / "cad_mesh.npz"))
    require(mesh_id(grid) == mesh, "Mesh changed. Reopen the parent.")
    solids = list(map(int, np.unique(grid.entity)))
    meta = files.read(files.case / "step.json")
    names = {int(s["id"]): s["name"] for s in meta["solids"]}
    snapshots = []
    thermal = {}
    if files.mode != "baseline":
        snapshots.append(("Result", files.read(files.run / "config.json")))
    if files.link:
        binding = files.read(files.study / "binding.json")
        require(not binding.get("source_sha256") or binding["source_sha256"] == meta.get("sha256"),
                "Parent STEP geometry changed.")
        snap = files.study / "config-snapshot.json"
        if snap.is_file():
            snapshots.append(("CFD", files.read(snap)))
        baseline = files.read(files.study / "baseline/input-snapshot.json")
        thermal = {int(tag): baseline.get("materials", {}).get(region, {})
                   for region, tag in binding["tags"].items()}
    history = previous_inputs(files, parent, mesh, solids)
    snapshots.append(("STEP", files.read(files.case / "config.json")))
    parts = {}
    for tag in solids:
        choices, missing = {}, {}
        role = None
        for label, doc in snapshots:
            raw = doc.get("cad", {}).get("parts", {}).get(str(tag))
            if raw is None:
                continue
            try:
                part = CadPart.model_validate(raw)
                if part.role == "fluid" or (role and part.role and role != part.role):
                    raise ValueError("Role differs from thermal parent.")
                role = role or part.role
                if label != "STEP" and not thermal.get(tag):
                    thermal[tag] = part.material
                card = compile_material(part, reference, policy)
                choices[label] = card
            except ValueError as exc:
                missing[label] = str(exc)[:240]
        heat = thermal.get(tag, {})
        parts[tag] = dict(name=names[tag], role=role, choices=choices, skipped=missing,
                          thermal={k:heat[k] for k in ("k", "rho", "cp", "k_Cu", "rho_Cu", "cp_Cu", "kx", "ky", "kz") if k in heat})
    return dict(parts=parts, history=history, study=files.study.name if files.link else None)


def matched_revisions(directory, files, mesh, parts, cards):
    """Suggest only pinned mappings for this STEP, mesh and body names."""
    require(re.fullmatch("[a-f0-9]{64}", mesh), "Invalid mechanical mesh identity.")
    path = directory / "matches" / (mesh + ".json")
    if not path.is_file():
        return {}
    require(path.resolve() == path, "Unsafe mapping path.")
    doc = json.loads(path.read_bytes())
    if doc["step"] != files.read(files.case / "step.json").get("sha256"):
        return {}
    matches = {}
    for label, group in doc["revisions"].items():
        matches[label] = {}
        for key, uid in group.items():
            tag = int(key)
            if tag in parts and doc["names"].get(key) == parts[tag]["name"] and uid in cards:
                matches[label][tag] = uid
    return matches
