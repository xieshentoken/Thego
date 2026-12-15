"""Parse a liquid CHT operating document into explicit, reviewable SI inputs."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import model_validator, BaseModel, ConfigDict, Field, FiniteFloat

from ..config import new_case_optimization


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PropertyPolynomial(InputModel):
    coefficients: list[FiniteFloat] = Field(min_length=1,max_length=8)
    range_K: tuple[FiniteFloat,FiniteFloat]
    error: FiniteFloat = Field(ge=0,le=0.005)


class Solid(InputModel):
    thermal_models: dict[Literal["k", "rho", "cp"], PropertyPolynomial] = Field(
        default_factory=dict, exclude_if=lambda v: not v)
    role: Literal["chip", "fixed", "tim1", "heatsink"]
    k: FiniteFloat = Field(gt=0)
    rho: FiniteFloat = Field(gt=0)
    cp: FiniteFloat = Field(gt=0)
    power_W: FiniteFloat = Field(default=0, ge=0)
    emissivity: FiniteFloat | None = Field(default=None, ge=0, le=1)
    sample_k: FiniteFloat | None = Field(default=None, gt=0)
    sample_fraction: FiniteFloat = Field(default=0.5, gt=0, lt=1)
    filler_rho: FiniteFloat = Field(default=3520, gt=0)


class Port(InputModel):
    center_mm: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    area_mm2: FiniteFloat | None = Field(default=None, gt=0)


class MeshSettings(InputModel):
    family: Literal["tet", "hex", "prism"] = Field(default="tet", exclude_if=lambda v: v == "tet")
    layer_axis: Literal["x","y","z"] = Field(default="z", exclude_if=lambda v: v == "z")
    layers: int = Field(default=8, ge=2, le=100, exclude_if=lambda v: v == 8)
    grading: FiniteFloat = Field(default=.25, ge=.02, le=1, exclude_if=lambda v: v == .25)
    max_mm: FiniteFloat = Field(default=4.5, gt=0)
    min_mm: FiniteFloat = Field(default=0.3, gt=0)
    fluid_mm: FiniteFloat = Field(default=1.8, gt=0)
    thin_mm: FiniteFloat = Field(default=2.0, gt=0)
    gap_lo_mm: tuple[FiniteFloat, FiniteFloat, FiniteFloat] | None = None
    gap_hi_mm: tuple[FiniteFloat, FiniteFloat, FiniteFloat] | None = None
    gap_mm: FiniteFloat = Field(default=0.7, gt=0)


class Enclosure(InputModel):
    lo_mm: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    hi_mm: tuple[FiniteFloat, FiniteFloat, FiniteFloat]

    @model_validator(mode="after")
    def nonempty(self):
        if any(a >= b for a, b in zip(self.lo_mm, self.hi_mm)):
            raise ValueError("The air enclosure needs positive length in all three directions.")
        return self


class Circuit(InputModel):
    fluid_body: str
    fluid_label: str = Field(min_length=1, max_length=96)
    density_kg_m3: FiniteFloat = Field(gt=0)
    cp_J_kgK: FiniteFloat = Field(gt=0)
    k_W_mK: FiniteFloat = Field(gt=0)
    viscosity_Pa_s: FiniteFloat = Field(gt=0)
    coolant_models: dict[Literal["k","cp","rho","mu"],PropertyPolynomial] = Field(default_factory=dict,exclude_if=lambda v:not v)
    inlet_K: FiniteFloat = Field(gt=0)
    flow_L_min: FiniteFloat = Field(gt=0)
    outlet_gauge_Pa: FiniteFloat = Field(default=0, gt=-100000)
    inlet: Port
    outlet: Port
    @model_validator(mode="after")
    def separate_ports(self):
        if self.inlet.center_mm == self.outlet.center_mm:
            raise ValueError("Use distinct port faces in each liquid circuit.")
        return self


class LiquidInput(Circuit):
    circuits: list[Circuit] = Field(default_factory=list, max_length=7, exclude_if=lambda v: not v)
    channel_box: Enclosure | None = Field(default=None, exclude_if=lambda v: v is None)
    mode: Literal["liquid"] = "liquid"
    solids: dict[str, Solid]
    mesh: MeshSettings = Field(default_factory=MeshSettings)
    regime: Literal["laminar", "SST", "kEpsilon"] = "SST"
    turbulence_intensity: FiniteFloat = Field(default=0.05, gt=0, lt=1)
    notes: list[str] = Field(default_factory=list)


_NUMBER = r"([+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+))"


def sample_number(text, expression, name):
    match = re.search(expression, text, re.M)
    if not match:
        raise ValueError(f"The operating document needs {name} with its stated unit.")
    return float(match[1].replace(",", ""))


def sic_markdown(text, names):
    """Read the SiC benchmark tables. STEP-specific proxy materials are shown in the preview."""
    rows = {}
    for line in text.splitlines():
        cells = [value.strip().replace("**", "") for value in line.strip().strip("|").split("|")]
        if len(cells) >= 2:
            rows[cells[0]] = cells[1:]
    def field(key, unit):
        value = rows.get(key, [""])[0]
        return sample_number(value, _NUMBER + rf"\s*{unit}", key)
    design = "S01_Original_Pin_Fin_Plate"
    coolant = "F01_Coolant_Volume"
    solid = {}
    cu = rows.get("原板基准，Cu-ETP")
    composite = rows.get("优化候选，50 vol% Cr 涂层金刚石 / 铜，热挤压")
    filler = rows.get("金刚石填料参考，高导热单晶")
    if not all(row and len(row) >= 3 for row in (cu, composite, filler)):
        raise ValueError("The SiC operating document needs the copper and composite material rows.")
    power = sample_number(text, _NUMBER + r"\s*W/颗", "the per-die heat (W/颗)")
    dies = set()
    for name in names - {coolant}:
        if name == design:
            solid[name] = Solid(role="heatsink", rho=float(cu[0].replace(",", "")), cp=float(cu[1]),
                                k=float(cu[2]), sample_k=float(composite[2]),
                                filler_rho=float(filler[0].replace(",", "")))
        elif re.fullmatch(r"[UVW]_SiC_Die_(?:11|12|21|22)", name):
            dies.add(name)
            solid[name] = Solid(role="chip", k=370, rho=3210, cp=690, power_W=power)
        elif name == "S02_Al_Manifold_Cover":
            solid[name] = Solid(role="fixed", k=167, rho=2700, cp=896)
        elif name == "S03_TIM_0p10mm":
            solid[name] = Solid(role="tim1", k=2.9, rho=3500, cp=1000)
        elif name.endswith("_DBC_AlN"):
            solid[name] = Solid(role="fixed", k=170, rho=3340, cp=720)
        elif name == "S04_Cu_Module_Base" or re.fullmatch(r"[UVW]_DBC_(?:Bottom_Cu|Top_Cu_[12])", name):
            solid[name] = Solid(role="fixed", rho=float(cu[0].replace(",", "")), cp=float(cu[1]), k=float(cu[2]))
        else:
            raise ValueError(f"{name} needs an explicit material assignment in a JSON operating file.")
    if len(dies) != 12 or design not in solid or coolant not in names:
        raise ValueError("The SiC Markdown convention requires the documented 12 dies, pin-fin plate and coolant body.")
    pairs = re.search(r"入口与出口圆心分别为 CAD 毫米坐标\s*\(([^)]+)\)\s*和\s*\(([^)]+)\)", text)
    if pairs is None:
        raise ValueError("Provide both inlet and outlet center coordinates in CAD millimetres.")
    viscosity = rows.get("动力黏度 μ", [""])[0]
    mu = re.search(_NUMBER + r"\s*×\s*10\s*[⁻−-][³3]\s*Pa·s", viscosity)
    if mu is None:
        raise ValueError("The SiC table needs coolant dynamic viscosity in Pa·s.")
    if not re.search(r"出口\s*\|\s*不可压缩初版可设零表压", text):
        raise ValueError("Use a JSON operating file to specify a nonzero outlet reference pressure.")
    return LiquidInput(
        fluid_body=coolant, fluid_label="50 vol% ethylene glycol / water",
        density_kg_m3=field("密度 ρ", r"kg/m³"), cp_J_kgK=field("比热 Cp", r"J/\(kg·K\)"),
        k_W_mK=field("导热率 k", r"W/\(m·K\)"), viscosity_Pa_s=float(mu[1]) * 1e-3,
        inlet_K=field("入口温度", "K"), flow_L_min=field("入口体积流量", "L/min"),
        inlet=Port(center_mm=tuple(map(float, pairs[1].split(","))), area_mm2=78.53981634),
        outlet=Port(center_mm=tuple(map(float, pairs[2].split(","))), area_mm2=78.53981634),
        solids=solid, mesh=MeshSettings(gap_lo_mm=(3, 12.5, 9.7), gap_hi_mm=(181, 85.5, 10.9)),
        notes=["Document inputs: die powers, copper and composite reference, coolant properties and port centers.",
               "SiC benchmark proxies: 4H-SiC 370, aluminium 167, AlN 170 and TIM 2.9 W/(m·K).",
               "Ports use the documented 10 mm bore. Other exterior walls are adiabatic.",
               "Steady single-phase SST with 5% inlet turbulence intensity. Fine mesh verification is separate."],
    )


def parse_document(filename: str, data: bytes, metadata: dict, *, standalone=False) -> LiquidInput:
    extension = Path(filename).suffix.lower()
    if extension not in (".md", ".json"):
        raise ValueError("Choose a Markdown or JSON operating file.")
    names = [body["name"] for body in metadata["solids"]]
    if len(set(names)) != len(names):
        raise ValueError("STEP body names must be unique for operating-file material binding.")
    text = data.decode("utf-8-sig")
    spec = LiquidInput.model_validate_json(text) if extension == ".json" else sic_markdown(text, set(names))
    if spec.channel_box and spec.fluid_body != "Generated channel":
        raise ValueError("Specify a generated channel for liquid extraction.")
    expected = set(spec.solids) | (set() if spec.channel_box else {spec.fluid_body})
    if spec.circuits:
        if not standalone or spec.channel_box or spec.regime != "laminar":
            raise ValueError("Multiple STEP circuits require standalone laminar liquid flow.")
        for circuit in spec.circuits:
            if circuit.fluid_body in expected or circuit.coolant_models:
                raise ValueError("Each circuit needs a different STEP volume and constant coolant.")
            expected.add(circuit.fluid_body)
    if spec.fluid_body in spec.solids or expected != set(names):
        raise ValueError("Operating-file body names must match all STEP volumes.")
    if standalone and not any(part.power_W > 0 for part in spec.solids.values()):
        raise ValueError("Assign positive power to a solid.")
    if not standalone and not any(part.role == "chip" and part.power_W > 0 for part in spec.solids.values()):
        raise ValueError("Assign positive power to one or more monitored chips.")
    designs = [part for part in spec.solids.values() if part.role == "heatsink"]
    if (not standalone and not designs) or any(part.power_W for part in designs):
        raise ValueError("Select at least one passive copper design body.")
    if spec.mesh.min_mm > min(spec.mesh.max_mm, spec.mesh.fluid_mm, spec.mesh.thin_mm):
        raise ValueError("The minimum mesh size must be smaller than the requested local sizes.")
    if (spec.mesh.gap_lo_mm is None) != (spec.mesh.gap_hi_mm is None):
        raise ValueError("Specify both corners of a local refinement box.")
    if spec.mesh.gap_lo_mm and any(a >= b for a, b in zip(spec.mesh.gap_lo_mm, spec.mesh.gap_hi_mm)):
        raise ValueError("Local refinement box corners are reversed.")
    if spec.inlet.center_mm == spec.outlet.center_mm:
        raise ValueError("The inlet and outlet must be distinct faces.")
    return spec


def stage_config(spec, metadata, name, diamond_optimization: dict | None = None, *, source_config=None):
    parts = {}
    regions = {}
    source_config = source_config or {}
    saved_parts = source_config.get("cad", {}).get("parts", {})
    liquid = isinstance(spec, LiquidInput)
    region = "coolant" if liquid else "air"
    temperature = spec.inlet_K if liquid else spec.ambient_K
    extra = {item.fluid_body: f"coolant{i}" for i,item in enumerate(spec.circuits, 2)} if liquid else {}
    for body in metadata["solids"]:
        tag, label = body["id"], body["name"]
        if label in extra:
            regions[extra[label]] = {"name": label, "physical": tag}
            parts[str(tag)] = {"role": "fluid", "material": {}}
            continue
        if label == spec.fluid_body:
            regions[region] = {"name": label, "physical": tag}
            parts[str(tag)] = {"role": "fluid", "material": {}}
            continue
        regions[f"body{tag}"] = {"name": label, "physical": tag}
        material = spec.solids[label]
        values = {"k": material.k, "rho": material.rho, "cp": material.cp}
        if material.role == "heatsink":
            values = {"k_Cu": material.k, "rho_Cu": material.rho, "cp_Cu": material.cp, "rho_d": material.filler_rho}
            saved = saved_parts.get(str(tag), {})
            if saved.get("role") == "heatsink":
                # The operating file supplies the matrix properties and filler density.
                # Preserve the material card's intrinsic insert properties as well.
                original = saved.get("material", {})
                values.update({key: original[key] for key in ("k_d", "cp_d", "kd_T_exponent", "cte_d_ppm")
                               if key in original})
            if material.sample_k is not None:
                values.update(k_sample=material.sample_k, v_sample=material.sample_fraction)
        if material.emissivity is not None:
            values["emissivity"] = material.emissivity
        part = {"role": material.role, "material": values}
        if material.power_W:
            part["power_W"] = material.power_W
        if material.sample_k is not None and material.role == "heatsink":
            part["composite_model"] = "sample"
        parts[str(tag)] = part
    if liquid and spec.channel_box:
        regions[region] = {"name": "Generated channel", "physical": 1 + max(b["id"] for b in metadata["solids"]),
                           "virtual": True}
    if not liquid and spec.enclosure:
        regions[region] = {"name": "Generated air enclosure",
                           "physical": 1 + max(body["id"] for body in metadata["solids"]), "virtual": True}
    local = new_case_optimization() if diamond_optimization is None else diamond_optimization
    raw = {"name": name, "cad": {"mesh_size_mm": spec.mesh.max_mm, "parts": parts},
           "exterior": {"model": "csv", "csv": "reserved", "T_amb": temperature},
           "optimization": {**local, "filter_radius": 0.0, "problem1": {"max_iter": 18},
                            "problem2": {**local["problem2"], "continuous_iter": 10,
                                         "beta_schedule": [2.0, 8.0], "iter_per_beta": 7}},
           "manufacturing": {"design_voxel_size_mm": 6}}
    material_keys = ("k_d", "cp_d", "kd_T_exponent", "cte_d_ppm", "T_ref", "porosity_reference_fraction")
    material_settings = {k: source_config["materials"][k] for k in material_keys
                         if k in source_config.get("materials", {})}
    if material_settings:
        raw["materials"] = material_settings
    if "quantize_levels" in source_config.get("output", {}):
        raw["output"] = {"quantize_levels": source_config["output"]["quantize_levels"]}
    return raw, regions
