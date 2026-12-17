"""Freeze one shared liquid baseline and independently check its returned peak."""
from pathlib import Path
import math
import re

import numpy as np

from optimizer.cht.binding import MESH_FILES
from optimizer.cht.foam_data import field_values
from optimizer.cht.mesh_review import report
from optimizer.cht.operating_input import thermal_conditions
from optimizer.cht.step_materials import snapshot
from optimizer.cht.workflow import freeze_study_budget, validate_conditions
from optimizer.colab_packet import file_hash, json_bytes
from .colab_snapshot import SNAPSHOTS, freeze_config
from .cases import read_case_config
from .cht_workflow import baseline_config


def baseline_inputs(case: Path, study: Path, conditions, optimization):
    state = read_case_config(study/"binding.json")
    if (state.get("mesh_kind") != "shared-tet" or state.get("study_type") == "standalone"
            or state.get("requires_review") or (study/"continuation.json").exists()
            or (study/"derived.json").exists() or (study/"setup.json").exists()):
        raise ValueError("Select an original shared STEP operating-file study.")
    if (study/"baseline").exists():
        raise ValueError("The study already has a baseline. Select a new study.")
    meta = read_case_config(case/"step.json")
    spec = read_case_config(study/"operating.json")
    if spec["mode"] != "liquid" or spec.get("circuits"):
        raise ValueError("Select one liquid circuit for this cloud baseline.")
    for path, sha in ((case/"source.step", state["source_sha256"]),
                      (study/"mesh/mesh-mm.msh", state["mesh_sha256"]),
                      (study/"mother.npz", state["mother_sha256"])):
        if file_hash(path) != sha:
            raise ValueError(f"Changed study input: {path.name}")
    if meta["sha256"] != state["source_sha256"]:
        raise ValueError("STEP identity changed.")
    quality = report((study/"mesh/log.checkMesh").read_text(), state["cell_counts"])
    if quality["errors"]:
        raise ValueError("checkMesh: " + " ".join(quality["errors"][:4]))
    thermal = thermal_conditions(spec)
    if (conditions["gravity"] != thermal["gravity"] or conditions["radiation"] != thermal["radiation"]
            or abs(conditions["ambient_K"]-thermal["ambient_K"]) > 1e-9):
        raise ValueError("The thermal conditions differ from the confirmed operating file.")
    raw = baseline_config(read_case_config(study/"shared-config.json"), optimization)
    settings = freeze_study_budget(conditions, meta, state)
    materials = snapshot(raw, meta, state, settings, operating=spec)
    validate_conditions(case, study, {**state, "materials":materials}, settings, raw)
    records = dict(zip(SNAPSHOTS, (freeze_config(raw), settings, materials)))
    prefix = f"case/cht-workflow/{study.name}/"
    names = ["binding.json", "operating.json", "mother.npz", "wet-addressing.npz",
             "mesh/constant/regionProperties", "mesh/system/decomposeParDict",
             "mesh/system/fvSchemes", "mesh/system/fvSolution"]
    for region in state["tags"]:
        if not re.fullmatch(r"coolant|body[0-9]+", region):
            raise ValueError("Unexpected shared liquid region.")
        names.extend(f"mesh/constant/{region}/polyMesh/{key}" for key in MESH_FILES)
        if state["ranks"] > 1:
            names.append(f"mesh/system/{region}/decomposeParDict")
            names.append(f"mesh/constant/{region}/polyMesh/cellDecomposition")
    files = {}
    for name in names:
        source = study/name
        if not source.is_file() or source.resolve() != study.resolve()/name:
            raise ValueError(f"Missing or redirected shared baseline input: {name}")
        files[prefix+name] = source
    files.update({prefix+name:json_bytes(value) for name,value in records.items()})
    return dict(records=records, accepted=[], binding=file_hash(study/"binding.json"),
                operating_sha256=file_hash(study/"operating.json")), files


def verify_audit(work, binding, expected, audit):
    settings = expected["conditions"]
    power = sum(m["power_W"] for m in expected["materials"].values())
    if not math.isclose(audit["input_power_W"], power, rel_tol=1e-10):
        raise ValueError("Unexpected shared baseline heat input.")
    peak = {}
    for region in settings["monitors"]:
        field = work/str(audit["iteration"])/region/"T"
        values = field_values(field.read_text(), "internalField", binding["cell_counts"][region])
        if not np.isfinite(values).all() or np.any(values <= 0):
            raise ValueError("Invalid returned temperature field.")
        peak[region] = float(values.max())
    if audit["region"] not in peak or not math.isclose(max(peak.values()),audit["peak_K"],abs_tol=1e-6):
        raise ValueError("The returned peak does not match the monitored cells.")
    if not math.isclose(peak[audit["region"]], audit["peak_K"], abs_tol=1e-6):
        raise ValueError("Returned hotspot does not match its temperature field.")
    if audit["accepted"]:
        errors = [abs(audit[k]-power)/power for k in ("solid_out_W", "farfield_out_W")]
        if any(not math.isfinite(x) or x > settings["energy_tolerance"] for x in errors):
            raise ValueError("Inconsistent terminal heat balance.")
