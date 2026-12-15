"""Resolve the currently edited solid against the imported STEP case."""
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from gui.cad_cases import case_folder
from optimizer.cad_mesh import read_metadata
from optimizer.cad_setup import CadPart
from optimizer.config import load_config

SUPPORTED_ROLES = ("chip", "tim1", "fixed", "heatsink", "fluid")


class PartRequest(BaseModel):
    case: str = Field(max_length=30)
    part: int = Field(gt=0)
    config: dict


class Selection(BaseModel):
    case: str = Field(max_length=30)
    parts: list[int] = Field(min_length=1, max_length=10000)
    config: dict


def current_parts(root: Path, target: Selection):
    folder = case_folder(root, target.case)
    try:
        metadata = read_metadata(folder)
        cfg = load_config(None, target.config)
        parts = {tag: CadPart.model_validate(cfg.raw["cad"]["parts"][str(tag)]) for tag in target.parts}
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, "Review the STEP material and case settings before importing.") from exc
    if len(parts) != len(target.parts) or not parts.keys() <= {solid["id"] for solid in metadata["solids"]}:
        raise HTTPException(422, "Select a solid in the imported STEP.")
    if any(part.role not in SUPPORTED_ROLES for part in parts.values()):
        raise HTTPException(422, "Choose a solid with an assigned role to apply a material card.")
    return cfg, parts


def current_part(root: Path, target: PartRequest):
    cfg, parts = current_parts(root, Selection(case=target.case, parts=[target.part], config=target.config))
    return cfg, parts[target.part]
