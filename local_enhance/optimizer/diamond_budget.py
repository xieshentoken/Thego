"""Budget conversion using the net volumes of the selected design solids."""
from __future__ import annotations

import math

import numpy as np

from .cad_mesh import METADATA, read_metadata
from .config import Config, ConfigError
from .geometry import ZONE_HS, build_layout


def step_volumes_mm3(metadata: dict) -> dict[int, float]:
    return {solid["id"]: solid["volume_mm3"] for solid in metadata["solids"]
            if type(solid.get("volume_mm3")) in (int, float)
            and math.isfinite(solid["volume_mm3"]) and solid["volume_mm3"] > 0}


def selected_volume_mm3(volumes: dict, selection) -> float | None:
    values = [volumes.get(name) for name in selection]
    if not values or any(value is None for value in values):
        return None
    return math.fsum(values)


def study_part_volumes_mm3(metadata: dict, binding: dict) -> dict[str, float]:
    volumes = step_volumes_mm3(metadata)
    return {name: volumes[tag] for name, tag in binding["tags"].items()
            if name in binding["solids"] and tag in volumes}


def design_parts_mm3(cfg: Config, *, lattice_mm3: float | None = None) -> float | None:
    parts = (cfg.raw.get("cad") or {}).get("parts")
    if parts is not None:
        if cfg.path is None or not (cfg.base_dir / METADATA).is_file():
            return None
        volumes = step_volumes_mm3(read_metadata(cfg.base_dir))
        tags = (int(tag) for tag, part in parts.items() if part.get("role") == "heatsink")
        return selected_volume_mm3(volumes, tags)
    if lattice_mm3 is not None:
        return lattice_mm3
    layout = build_layout(cfg)
    dx, dy, dz = (np.diff(axis) for axis in layout.breaks)
    volumes = dx[:, None, None] * dy[None, :, None] * dz[None, None, :]
    return float(volumes[layout.seg_zone == ZONE_HS].sum() * 1e9)


def percentage_budget(percent: float, reference_mm3: float | None) -> dict:
    if not 0 < percent <= 100:
        raise ConfigError("Diamond budget (%) must be greater than 0 and at most 100.")
    if reference_mm3 is None or not math.isfinite(reference_mm3) or reference_mm3 <= 0:
        raise ConfigError("The selected Design parts must have a known positive solid volume.")
    budget_mm3 = percent / 100 * reference_mm3
    if budget_mm3 * 1e-9 == 0:
        raise ConfigError("Diamond budget is too small to represent in the solver's volume units.")
    return {"design_percent": percent, "design_parts_mm3": reference_mm3, "budget_mm3": budget_mm3}


def resolve_percentage(spec: dict, reference_mm3: float | None) -> float:
    budget = percentage_budget(float(spec["design_percent"]), reference_mm3)
    if "design_parts_mm3" in spec or "budget_mm3" in spec:
        if any(type(spec.get(key)) not in (int, float) or not math.isclose(spec[key], budget[key], rel_tol=1e-10)
               for key in ("design_parts_mm3", "budget_mm3")):
            raise ConfigError("The frozen diamond budget does not match the selected Design parts.")
        return float(spec["budget_mm3"])
    return budget["budget_mm3"]
