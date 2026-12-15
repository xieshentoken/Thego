"""Operating-file contracts for shared liquid and air CHT studies."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from .liquid_input import Enclosure, InputModel, LiquidInput, MeshSettings, Port, Solid, parse_document as liquid_document

AIR_CASES = {
    "forced-air": "Forced air",
    "natural-convection": "Natural convection",
    "radiation": "Natural convection and radiation",
}


class AirInput(InputModel):
    mode: Literal["forced-air", "natural-convection", "radiation"]
    fluid_label: str = Field(default="Air", min_length=1, max_length=96)
    ambient_K: FiniteFloat = Field(gt=0)
    gravity: tuple[FiniteFloat, FiniteFloat, FiniteFloat] = (0, 0, -9.81)
    fluid_body: str | None = None
    enclosure: Enclosure | None = None
    inlet: Port | None = None
    outlet: Port | None = None
    inlet_velocity_m_s: FiniteFloat | None = Field(default=None, gt=0)
    solids: dict[str, Solid]
    mesh: MeshSettings = Field(default_factory=MeshSettings)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self):
        if bool(self.fluid_body) == bool(self.enclosure):
            raise ValueError("Specify one STEP air body or one generated air enclosure.")
        if self.mode == "forced-air":
            if not self.inlet or not self.outlet or self.inlet_velocity_m_s is None:
                raise ValueError("Forced air needs inlet and outlet faces and an inlet velocity.")
            if self.inlet.center_mm == self.outlet.center_mm:
                raise ValueError("The air inlet and outlet must identify different faces.")
            if any(self.gravity):
                raise ValueError("Use a zero gravity vector for the current forced-air model.")
        else:
            if self.inlet or self.outlet or self.inlet_velocity_m_s is not None:
                raise ValueError("The natural convection enclosure uses closed exterior walls.")
            if not any(self.gravity):
                raise ValueError("Set a nonzero gravity vector for the buoyant air model.")
        return self


def uses_ports(spec):
    return spec["mode"] in ("liquid", "forced-air")


def fluid_region(spec):
    return "coolant" if spec["mode"] == "liquid" else "air"


def thermal_conditions(spec):
    liquid = spec["mode"] == "liquid"
    return {"ambient_K": spec["inlet_K"] if liquid else spec["ambient_K"],
            "gravity": [0, 0, 0] if liquid else spec["gravity"],
            "radiation": spec["mode"] == "radiation"}


def parse_document(filename, data, metadata, *, standalone=False):
    if Path(filename).suffix.lower() == ".md":
        return liquid_document(filename, data, metadata)
    if Path(filename).suffix.lower() != ".json":
        raise ValueError("Choose a JSON operating file or the supported SiC Markdown format.")
    content = json.loads(data.decode("utf-8-sig"))
    if not isinstance(content, dict):
        raise ValueError("The operating file needs a JSON object.")
    if content.get("mode", "liquid") == "liquid":
        return liquid_document(filename, data, metadata, standalone=standalone)
    spec = AirInput.model_validate(content)
    body_names = [body["name"] for body in metadata["solids"]]
    if len(body_names) != len(set(body_names)):
        raise ValueError("STEP body names must be unique for material binding.")
    expected = set(spec.solids) | ({spec.fluid_body} if spec.fluid_body else set())
    if expected != set(body_names) or spec.fluid_body in spec.solids:
        raise ValueError("Operating-file body names must match all STEP volumes.")
    if standalone and not any(s.power_W > 0 for s in spec.solids.values()):
        raise ValueError("Assign positive power to a solid.")
    if not standalone and not any(s.role == "chip" and s.power_W > 0 for s in spec.solids.values()):
        raise ValueError("Assign positive power to a monitored chip.")
    design = [s for s in spec.solids.values() if s.role == "heatsink"]
    if (not standalone and not design) or any(s.power_W for s in design):
        raise ValueError("Select at least one passive copper design body.")
    if spec.mode == "radiation" and any(s.emissivity is None for s in spec.solids.values()):
        raise ValueError("Define the emissivity of each solid for the radiation case.")
    if spec.mesh.min_mm > min(spec.mesh.max_mm, spec.mesh.fluid_mm, spec.mesh.thin_mm):
        raise ValueError("The minimum mesh size must fit the local mesh sizes.")
    if (spec.mesh.gap_lo_mm is None) != (spec.mesh.gap_hi_mm is None) or (
            spec.mesh.gap_lo_mm and any(a >= b for a, b in zip(spec.mesh.gap_lo_mm, spec.mesh.gap_hi_mm))):
        raise ValueError("Specify both ordered corners of the mesh refinement box.")
    if spec.enclosure:
        for solid in metadata["solids"]:
            bounds = solid["bounds_mm"]
            if any(bounds[j] <= spec.enclosure.lo_mm[j] or bounds[j + 3] >= spec.enclosure.hi_mm[j]
                   for j in range(3)):
                raise ValueError(f"{solid['name']} must lie inside the air enclosure.")
    return spec
