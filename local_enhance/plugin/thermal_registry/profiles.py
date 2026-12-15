"""Local, solver-neutral supplements for supplier thermal data (SI and Kelvin)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, StringConstraints, model_validator

from optimizer.material_laws import Law, MECHANICAL, viscosity_inputs
from optimizer.thermal_curves import Curve, Model, Number, Property

EXTRAS = {
    "kx": "W/mK", "ky": "W/mK", "kz": "W/mK", "emissivity": "1",
    "R_contact": "m²K/W", "thickness_mm": "mm", "k_d": "W/mK", "d_um": "µm",
    "R_dc": "m²K/W", "rho_d": "kg/m³", "cp_d": "J/kgK", "porosity_max": "1",
    "k_sample": "W/mK", "v_sample": "1", "viscosity_Pa_s": "Pa·s",
}
FILLER = set(EXTRAS) - {"kx", "ky", "kz", "emissivity", "R_contact", "thickness_mm", "viscosity_Pa_s"}


class CardFields(Model):
    category: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = ""
    kind: Literal["solid", "fluid"] = "solid"
    extra: dict[str, Number] = Field(default_factory=dict)
    origin: Literal["Local", "CSV", "Thereg"] = "Local"
    properties: dict[Property, Curve] = Field(default_factory=dict)
    laws: dict[str, Law] = Field(default_factory=dict, exclude_if=lambda v: not v)
    plastic: list[tuple[Number | None, Number | None, Number, Number]] = Field(
        default_factory=list, max_length=1000, exclude_if=lambda v: not v)
    recipe: dict[str, str] = Field(default_factory=dict, max_length=8, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def compatible(self):
        fields = set(self.extra)
        if not (self.properties or self.laws or self.plastic or self.recipe):
            raise ValueError("Supply at least one property.")
        if self.laws.keys() & (self.properties.keys() | fields | ({"mu"} if "viscosity_Pa_s" in fields else set())):
            raise ValueError("Choose one definition for each property.")
        axes={law.axis for law in self.laws.values() if law.axis!="fraction"}
        if axes and (self.kind!="fluid" or len(axes)>1):
            raise ValueError("Choose a single mass or volume concentration basis for a coolant.")
        for key, law in self.laws.items():
            law.check(key)
            if law.derived_from and law.derived_from != viscosity_inputs(self.laws.get("rho"), self.laws.get("nu_kin")):
                raise ValueError("Density or kinematic viscosity changed. Recalculate mu or remove it.")
        if self.plastic:
            groups = {}
            for t, v, strain, stress in self.plastic:
                if t is not None and t <= 0 or v is not None and not 0 <= v <= 1 or stress <= 0:
                    raise ValueError("Invalid plastic temperature, fraction or stress.")
                prev = groups.get((t, v))
                if (prev is None and strain != 0) or prev and (strain <= prev[0] or stress < prev[1]):
                    raise ValueError("Use increasing plastic strain from zero and nondecreasing yield.")
                groups[t, v] = strain, stress
        if self.kind == "fluid" and self.laws:
            if self.laws.keys() & MECHANICAL or fields - {"viscosity_Pa_s"} or self.recipe or self.plastic:
                raise ValueError("Only fluid properties are allowed.")
        elif self.kind == "fluid":
            if fields != {"viscosity_Pa_s"} or len(self.properties) != 3:
                raise ValueError("A coolant requires k, density, specific heat and dynamic viscosity only.")
        elif "viscosity_Pa_s" in fields or self.laws.keys() & {"mu", "nu_kin"}:
            raise ValueError("Viscosity requires a fluid card.")
        if fields & FILLER and fields & {"kx", "ky", "kz", "R_contact", "thickness_mm"}:
            raise ValueError("Separate composite, directional and TIM properties.")
        if fields & {"k_sample", "v_sample"}:
            if not {"k_sample", "v_sample"} <= fields or fields & {"R_dc", "d_um"}:
                raise ValueError("Use a measured k and fraction together, without particle geometry.")
        for key, value in self.extra.items():
            if key not in EXTRAS or value < 0 or (value == 0 and key not in {"R_contact", "R_dc", "emissivity", "porosity_max"}):
                raise ValueError(f"Invalid material field or value for {key}.")
            if (key == "emissivity" and value > 1) or (key in {"porosity_max", "v_sample"} and value >= 1):
                raise ValueError(f"Invalid fraction for {key}.")
        return self


class SourceRevision(Model):
    registry: str = Field(max_length=500)
    ref: str = Field(max_length=150)
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class Draft(CardFields):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    card_ref: str | None = Field(default=None, max_length=150)
    source_revision: SourceRevision | None = None
    based_on: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class Supplier(Model):
    registry: str
    ref: str
    hash: str
    title: str


class Units(Model):
    temperature: Literal["K"] = "K"
    k: Literal["W/(m K)"] = "W/(m K)"
    rho: Literal["kg/m^3"] = "kg/m^3"
    cp: Literal["J/(kg K)"] = "J/(kg K)"


class Profile(CardFields):
    schema_version: Literal[2, 3] = 2
    units: Units = Field(default_factory=Units)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str
    description: str = ""
    evidence: str
    created_at: str
    based_on: str | None = None
    supplier: Supplier | None = None

    @model_validator(mode="before")
    @classmethod
    def upgrade(cls, data):
        if not isinstance(data, dict) or data.get("schema_version", 1) != 1:
            return data
        result = {**data, "schema_version": 2}
        # Move previously saved fallback curves into the local record while keeping their priority.
        if isinstance(result.get("supplier"), dict):
            source = dict(result["supplier"])
            supplier_properties = source.pop("properties", {})
            local = result.get("properties", {})
            if not isinstance(supplier_properties, dict) or not isinstance(local, dict):
                raise ValueError("Could not migrate the previous thermal property data.")
            result["properties"] = {**supplier_properties, **local}
            result["supplier"] = source
        return result

    @classmethod
    def create(cls, draft: Draft, supplier: Supplier | None):
        return cls(id=uuid4().hex, name=draft.name, description=draft.description,
                   schema_version=3 if draft.laws or draft.plastic or draft.recipe else 2,
                   laws=draft.laws, plastic=draft.plastic, recipe=draft.recipe,
                   evidence=draft.evidence, properties=draft.properties, category=draft.category,
                   kind=draft.kind, extra=draft.extra, origin=draft.origin,
                   created_at=datetime.now(timezone.utc).isoformat(), based_on=draft.based_on, supplier=supplier)

    def definitions(self) -> dict[str, Law]:
        definitions = {k: Law.model_validate(v.model_dump()) for k, v in self.properties.items()}
        definitions.update({("mu" if k == "viscosity_Pa_s" else k): Law(kind="constant", value=v)
                            for k, v in self.extra.items()})
        if self.plastic:
            definitions["plastic"]=Law(kind="hardening",hardening=self.plastic)
        return definitions | self.laws

    def values_at(self, temperature_K: float) -> dict[Property, float]:
        return {key: curve.at(temperature_K) for key, curve in self.properties.items()}

    @property
    def varies_with_temperature(self) -> bool:
        return any(curve.kind != "constant" for curve in self.definitions().values())
