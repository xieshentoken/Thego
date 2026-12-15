"""Derive an independent optimisation workspace from one accepted local CFD record."""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
import re
import shutil
import uuid

import numpy as np

from optimizer.cht.binding import digest
from optimizer.cht.shared_workflow import clone
from optimizer.cht.workflow import freeze_study_budget, validate_conditions
from optimizer.diamond_budget import selected_volume_mm3, study_part_volumes_mm3

from .cases import atomic_json

ID = r"[0-9a-f]{12}"
WALL = ("baseline/frozen-wall.npz", "baseline/wet-wall.csv")
CORE = ("baseline/audit.json", "binding.json", "mother.npz", "materials-snapshot.json", "baseline/input-snapshot.json", *WALL)
log = logging.getLogger(__name__)


def checked(path: Path):
    if path.resolve(strict=True) != path:
        raise ValueError(f"Linked study input is not supported: {path.name}")
    return path


def read(path):
    data = json.loads(checked(path).read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"Invalid study metadata: {path.name}")
    return data


def workspace(case, key):
    if not re.fullmatch(ID, key):
        raise ValueError("Invalid study ID.")
    return checked(case.resolve(strict=True) / "cht-workflow" / key)


def accepted(study):
    stage = read(study / "stages.json").get("baseline", {})
    audit = read(study / "baseline/audit.json")
    if (stage.get("status") != "done" or stage.get("result") != audit
            or audit.get("accepted") is not True or audit.get("accepted_for_test") or audit.get("reference_only")
            or not audit.get("checks") or not all(value is True for value in audit["checks"].values())
            or type(audit.get("iteration")) is not int or audit["iteration"] <= 0
            or not math.isfinite(audit["peak_K"])):
        raise ValueError("Select a fully accepted OpenFOAM baseline with a matching audit.")
    return audit


def sample_limit(raw, bound, settings):
    limits = []
    for name in settings["design"]:
        part = raw.get("cad", {}).get("parts", {}).get(str(bound["tags"][name]), {})
        if part.get("composite_model") == "sample":
            sample = part["material"].get("v_sample")
            if type(sample) in (int, float) and 0 < sample < 1:
                limits.append(sample)
    return min(limits, default=None)


def catalogue(case):
    folder = case.resolve() / "cht-workflow"
    if not folder.is_dir() or folder.is_symlink():
        return []
    rows = []
    for study in sorted(folder.iterdir(), key=lambda p: p.name):
        if not re.fullmatch(ID, study.name) or study.is_symlink() or not (study/"stages.json").is_file():
            continue
        try:
            lineage = read(study/"derived.json") if (study/"derived.json").exists() else None
            if not lineage:
                if not (study/"baseline/audit.json").is_file():
                    continue
                audit = accepted(study)
            else:
                audit = read(study/"stages.json")["baseline"]["result"]
            bound = read(study/"binding.json")
            if bound.get("study_type") == "standalone":
                continue
            settings = read(study/"conditions.json")
            raw = read(study/"config-snapshot.json")
            opt = raw["optimization"]
            volume = selected_volume_mm3(study_part_volumes_mm3(read(folder.parent/"step.json"),bound),
                                         settings["design"])
            share = settings.get("budget_percent")
            if share is None and volume and settings.get("budget_mm3"):
                share = settings["budget_mm3"] * 100 / volume
            rows.append(dict(id=study.name, baseline=lineage["baseline"] if lineage else study.name,
                             iteration=audit["iteration"], peak_K=audit["peak_K"], budget_percent=share,
                             cap=opt.get("composite_v_max",opt.get("v_max")), sample=sample_limit(raw,bound,settings),
                             reference_mm3=volume, mesh=bound.get("mesh_kind","strict"),
                             ready=all((study/file).is_file() for file in CORE)))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            log.debug("Study %s unavailable for reuse: %s", study.name, exc)
    return rows


def same_thermal_inputs(study, initial, verification):
    """A strict verification records the new budget, which does not affect the copper wall."""
    if initial == verification:
        return True
    if not (study/"derived.json").is_file():
        return False
    try:
        study = study.resolve(strict=True)
        lineage = read(study/"derived.json")
        settings = read(study/"conditions.json")
        if any(digest(checked(study/name)) != lineage["inputs"][name]
               for name in ("baseline/input-snapshot.json", "conditions.json")):
            return False
        def physical(values):
            return {k:v for k,v in values.items() if k not in ("budget_mm3","budget_percent","design_parts_mm3")}
        return (verification == {**initial, "conditions":settings}
                and physical(settings) == physical(initial["conditions"]))
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return False


def verify_source(study):
    if (study/"derived.json").exists():
        raise ValueError("Choose the original copper baseline.")
    case = study.parents[1]
    meta = read(case/"step.json")
    audit = accepted(study)
    binding, settings, raw, materials, snapshot = (read(study/key) for key in
        ("binding.json", "conditions.json", "config-snapshot.json", "materials-snapshot.json",
         "baseline/input-snapshot.json"))
    if binding.get("study_type") == "standalone":
        raise ValueError("Standalone CFD is not an optimisation baseline.")
    shared = binding.get("mesh_kind") == "shared-tet"
    if not (binding["source_sha256"] == meta.get("sha256") == digest(checked(case/"source.step"))
            and binding["mesh_sha256"] == audit["mesh_sha256"] == snapshot["mesh_sha256"]
            and snapshot["conditions"] == settings and snapshot["materials"] == materials):
        raise ValueError("The STEP, mesh, thermal conditions or materials differ from the accepted baseline.")
    if shared and snapshot["operating"] != read(study/"operating.json"):
        raise ValueError("The original operating file changed.")
    mother = "mother.npz" if shared else "mother.msh.gz"
    if digest(checked(study/mother)) != binding["mother_sha256"] or (
            not shared and digest(checked(study/"strict.tar.gz")) != binding["mesh_sha256"]):
        raise ValueError("The original mesh has changed.")
    archive = study/"baseline/transfer-v1/manifest.json"
    inputs = read(archive)["inputs"] if archive.exists() else {}
    hashes = {}
    for name in (*CORE, "config-snapshot.json", "conditions.json"):
        key = (study/name).relative_to(case).as_posix()
        hashes[name] = digest(checked(study/name))
        if key in inputs and inputs[key] != hashes[name]:
            raise ValueError(f"Archived baseline input changed: {name}")
    # Older installations have no archive manifest. Verify geometry and both wall representations.
    with np.load(study/"mother.npz", allow_pickle=False) as grid, np.load(study/WALL[0], allow_pickle=False) as wall:
        f, a, h, t = (wall[k] for k in ("wall_faces","areas","h","tref"))
        if (not len(f) or f.shape != (len(a),3) or f.dtype.kind not in "iu" or f.min() < 0
                or f.max() >= len(grid["points_mm"]) or any(v.shape != (len(f),) or not np.isfinite(v).all()
                for v in (a,h,t)) or a.min() <= 0):
            raise ValueError("Invalid frozen wall or mother mesh.")
        if not all((study/name).relative_to(case).as_posix() in inputs for name in WALL):
            values = np.loadtxt(study/WALL[1], delimiter=",", skiprows=1, usecols=(3,4), ndmin=2)
            if values.shape != (len(f),2) or not np.allclose(values, np.column_stack((h,t)), rtol=1e-9):
                raise ValueError("Wet-wall CSV and frozen transfer differ.")
    return meta, audit, binding, settings, raw, materials, hashes


def copy_input(study, dest, name):
    source = checked(study/name)
    if source.is_dir() and any(p.is_symlink() or not (p.is_file() or p.is_dir()) for p in source.rglob("*")):
        raise ValueError(f"Unsafe mesh or checkpoint input: {name}")
    target = dest/name
    target.parent.mkdir(parents=True, exist_ok=True)
    clone(source, target)


def verify_branch(study):
    if not (study/"derived.json").exists():
        return
    lineage = read(study/"derived.json")
    if (not re.fullmatch(ID, lineage["baseline"]) or not set(CORE).issubset(lineage["inputs"])
            or lineage["inputs"]["baseline/audit.json"] != lineage["audit_sha256"]):
        raise ValueError("Invalid derived baseline provenance.")
    for name, expected in lineage["inputs"].items():
        if Path(name).is_absolute() or ".." in Path(name).parts or digest(checked(study/name)) != expected:
            raise ValueError(f"Derived study input changed: {name}")
    base = read(study/"stages.json")["baseline"]
    if base["status"] != "done" or base["result"] != read(study/"baseline/audit.json"):
        raise ValueError("Derived study baseline record changed.")


def derive(case, source_id, budget_percent, configure):
    source = workspace(case, source_id)
    case = source.parents[1]
    meta, audit, bound, old, raw, materials, hashes = verify_source(source)
    settings = freeze_study_budget({**old, "budget_percent":budget_percent}, meta, bound)
    # Preserve an already resolved automatic target when its original domain changes.
    if old.get("temperature_limit_K") is None and old.get("copper_rise_reduction_percent") is None:
        phase = read(source/"stages.json").get("problem1", {})
        target_K = (phase.get("result") or {}).get("K_j")
        if phase.get("status") == "done" and type(target_K) in (int,float) and math.isfinite(target_K):
            settings["temperature_limit_K"] = target_K
    if old.get("design_parts_mm3") is not None and not math.isclose(
            old["design_parts_mm3"], settings["design_parts_mm3"], rel_tol=1e-10):
        raise ValueError("Design part volume changed since baseline.")
    raw = configure(raw)
    raw["optimization"]["problem2"]["V_budget"] = {"design_percent":budget_percent}
    key = uuid.uuid4().hex[:12]
    target = source.parent/key
    temp = source.parent/(".derive-"+key)
    shared = bound.get("mesh_kind") == "shared-tet"
    validate_conditions(case, target, {**bound, "materials":materials}, settings, raw)
    files = list(CORE)
    if shared:
        files += ["operating.json","operating-source.json","wet-addressing.npz","regions.json"]
    else:
        files += ["strict.tar.gz","mother.msh.gz","wall-geometry.npz"]
    # Preserve terminal verification inputs independently; never link mutable solver directories.
    verify_files = ["mesh/constant"]
    if shared:
        verify_files += ["baseline/constant","baseline/system",f"baseline/{audit['iteration']}"]
    else:
        for region in settings["design"]:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*",region):
                raise ValueError("Invalid design region.")
            verify_files += [f"baseline/{audit['iteration']}/{region}/{field}" for field in ("C","V")]
    can_verify = all((source/name).exists() for name in verify_files)
    temp.mkdir(mode=0o700)
    published = False
    try:
        for name in files + (verify_files if can_verify else []):
            copy_input(source, temp, name)
        for name, value in (("config-snapshot.json", raw), ("conditions.json", settings),
                            ("stages.json", {"baseline":{"status":"done","result":audit}})):
            atomic_json(temp/name, value)
        frozen = {name:digest(temp/name) for name in [*files,"conditions.json","config-snapshot.json"]}
        if any(frozen[name] != hashes[name] for name in CORE):
            raise ValueError("Baseline changed while copying. Refresh the source.")
        atomic_json(temp/"derived.json", {"baseline":source.name, "iteration":audit["iteration"],
            "audit_sha256":hashes["baseline/audit.json"], "inputs":frozen, "can_verify":can_verify,
            "sample":sample_limit(raw, bound, settings)})
        temp.rename(target)
        published = True
        atomic_json(target.parent/"current.json", {"id":key})
    except BaseException:
        shutil.rmtree(target if published else temp)
        raise
    return {"id":key, "baseline":source.name, "can_verify":can_verify}
