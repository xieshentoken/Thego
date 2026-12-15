"""Picker metadata only. Never use display names or rounded values as result identity."""
from __future__ import annotations

import json
import math
import re
from hashlib import sha256

from ..cases import atomic_json, case_display_name


def number(value):
    return value if type(value) in (float, int) and math.isfinite(value) else None


def context(case, read):
    result = {"case_name": case.name}
    for filename in ("config.json", "step.json"):
        try:
            data = read(case / filename)
        except (ValueError, OSError):
            continue
        if filename == "config.json":
            result["case_name"] = case_display_name(data, case.name)
        elif isinstance(data.get("filename"), str):
            result["step_name"] = re.split(r"[/\\]", data["filename"])[-1]
    return result


def thermal(item, audit):
    volume, total = item.get("V_dia_mm3"), item.get("V_design_parts_mm3")
    fraction = 100 * volume / total if volume is not None and total and 0 <= volume <= total else None
    return dict(peak_K=item["T_max"], pressure_Pa=number(audit.get("pressure_drop_Pa")),
                energy_error=item.get("max_energy_error"), diamond_percent=fraction,
                diamond_mm3=volume, constraint=item.get("constraint_satisfied"))


def mechanical(report, recheck):
    result = report["verification"] if recheck else report
    m = result.get("metrics" if recheck else "prediction") or {}
    stats = {key: number(m.get(key)) for key in (
        "warpage_um", "max_vm_MPa", "vm_MPa", "principal_MPa", "max_um", "diamond_mm3")}
    stats["diamond_percent"] = number(m.get("fraction_percent"))
    paths = report.get("inputs", {})
    stats["input_count"] = len(paths)
    key = ("recheck/" if recheck else "") + "solve.inp"
    stats["deck"] = report.get("files", {}).get(key)
    stats["field_digest"] = report.get("files", {}).get(key.replace("solve.inp", "fields.npz"))
    # Candidate grouping only. Different field bytes and dependencies remain visible.
    if m and isinstance(stats["deck"], str) and re.fullmatch("[a-f0-9]{64}", stats["deck"]):
        content = [report["request"], m, stats["deck"], result.get("engine", {}).get("version")]
        stats["similarity"] = sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return stats


def identify(row, parent=None):
    thermal_result = row["solver"] == "OpenFOAM"
    source = row if thermal_result else parent
    stage = source["stage"].split("-archive-")[0] if source else None
    design = {"baseline": "Baseline", "verify-problem1": "Problem 1",
              "verify-problem2": "Problem 2", "legacy": "Snapshot"}.get(stage)
    if thermal_result:
        kind = {"baseline": "Thermal baseline", "legacy": "Thermal snapshot"}.get(stage, "Thermal verification")
        if row["status"] == "Reference only":
            kind = "Maximum-loading reference"
    elif row["stage"] == "recheck":
        kind = "Stress recheck"
    elif row.get("prediction"):
        kind = "Stress prediction"
    else:
        kind = "Thermal stress"
    if source and "-archive-" in source["stage"]:
        kind += " · Previous attempt"
    if not design:
        design = "Independent recheck" if row["stage"] == "recheck" else "Other analyses"
    row.update(design=design, result_kind=kind)
    if parent:
        if parent.get("matrix"):
            row["matrix"] = parent["matrix"]
        row.update(study=parent["study"], parent_stage=parent["stage"], parent_status=parent["status"])
    if not thermal_result and not parent:
        row["summary"].pop("similarity", None)


def alias_path(root, key):
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("Only saved project results can have aliases.")
    path = root / "workspace" / "analyzer-aliases" / (key + ".json")
    if path.resolve() != path or path.is_symlink():
        raise ValueError("Unsafe result alias location.")
    return path


def save_alias(root, key, alias):
    path = alias_path(root, key)
    alias = alias.strip()
    if len(alias) > 60 or not alias.isprintable():
        raise ValueError("Use up to 60 printable characters.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json(path, {"alias": alias})
    return alias
