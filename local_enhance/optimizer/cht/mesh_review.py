"""Parse checkMesh and bind the report to immutable inputs consumed by the solver."""
import math
from pathlib import Path
import re

from .binding import digest
from .cfd_setup import signature


def report(log, counts):
    blocks = re.split(r"(?m)^Mesh stats[ \t]+(\S+)[ \t]*$", log)
    rows, errors, warnings = {}, [], []
    for name, block in zip(blocks[1::2], blocks[2::2]):
        if name in rows or name not in counts:
            errors.append(f"Unexpected or duplicate region {name}.")
        values = {}
        for key, pattern in (
            ("cells", r"(?m)^\s*cells:\s*"),
            ("min_volume_m3", r"Min volume = "),
            ("aspect", r"Max aspect ratio = "),
            ("non_ortho", r"Mesh non-orthogonality Max:\s*"),
            ("average", r"Mesh non-orthogonality Max:.*?average:\s*"),
            ("skew", r"Max skewness = "),
            ("severe_faces", r"Number of severely non-orthogonal .*?faces:\s*"),
            ("components", r"Number of regions:\s*"),
        ):
            match = re.search(pattern + r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", block)
            if match and math.isfinite(value := float(match[1])):
                values[key] = value
        rows[name] = values
        if (not re.search(r"(?m)^Mesh OK\.\s*$", block) or "Failed " in block
                or values.get("cells") != counts.get(name) or values.get("min_volume_m3", 0) <= 0
                or values.get("non_ortho", 90) >= 90 or not {"skew", "average", "aspect"} <= values.keys()
                or re.search(r"\*\*\*.*(negative volume|zero volume|illegal faces|incorrectly oriented)", block, re.I)):
            errors.append(f"{name}: failed or incomplete mesh checks.")
        if values.get("components", 1) > 1:
            errors.append(f"{name}: disconnected region.")
        if values.get("severe_faces", 0) or values.get("non_ortho", 0) > 70:
            warnings.append(f"{name}: non-orthogonality exceeds 70°.")
    if not counts or set(rows) != set(counts) or not re.search(r"(?m)^End\s*$", log):
        errors.append("Missing regions or incomplete checkMesh log.")
    return dict(regions=rows, errors=errors, warnings=warnings,
                verdict="FAIL" if errors else "WARNING" if warnings else "PASS")


def identity(study: Path):
    files = ["mesh/mesh-mm.msh", "mesh/log.checkMesh", "wet-addressing.npz",
             "operating.json", "regions.json", "shared-config.json", "setup.json", "mesh-audit.json",
             "binding.json", "gmsh-inventory.npz"]
    if (study/"mother.npz").is_file():
        files.append("mother.npz")
    for key in ("mesh/constant", "mesh/system"):
        for path in sorted((study/key).rglob("*")):
            if path.is_symlink():
                raise ValueError("Unexpected link in native mesh.")
            if path.is_file():
                files.append(str(path.relative_to(study)))
    return signature({key: digest(study/key) for key in files})


def review(study, binding, audit):
    quality = report((study/"mesh/log.checkMesh").read_text(), binding["cell_counts"])
    return {**quality, "fingerprint": identity(study), "cells": audit["cells"], "wet_faces": audit["wet_faces"],
            "wet_area_mm2": audit["wet_area_m2"]*1e6, "port_area_m2": audit["port_area_m2"], "ranks": audit["ranks"]}
