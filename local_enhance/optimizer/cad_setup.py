"""Validate entity roles and material values for a STEP case."""
from __future__ import annotations

import math
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from .config import Config, ConfigError
from .material_laws import Binding, validate_bindings
from .thermal_curves import Curve, Property
from .geometry import ZONE_CHIP, ZONE_HS, ZONE_TIM
from .materials import CompositeMaterial, FixedMaterial, build_composite_model, tim_effective_conductivity

Role = Literal["chip", "tim1", "heatsink", "fixed", "fluid"]
ROLE_ZONE = {"chip": ZONE_CHIP, "tim1": ZONE_TIM, "heatsink": ZONE_HS, "fixed": 4}
DIRECTIONAL_K = ("kx", "ky", "kz")
POWER_ROLES = ("chip", "fixed")
DIAMOND_COEFFICIENTS = {"cte_d_ppm", "kd_T_exponent"}


class CadPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role | None = None
    material: dict[str, FiniteFloat] = Field(default_factory=dict)
    curves: dict[Property, Curve] = Field(default_factory=dict, exclude_if=lambda data: not data)
    bindings: dict[str, Binding] = Field(default_factory=dict, exclude_if=lambda data: not data)
    power_W: FiniteFloat | None = Field(default=None, ge=0)
    composite_model: Literal["particles", "dem", "sample", "lfa_table"] = "particles"
    lfa_table: list[tuple[FiniteFloat, FiniteFloat]] | None = None
    design_z_max_mm: FiniteFloat | None = None


class CadSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mesh_size_mm: FiniteFloat = Field(gt=0)
    min_mesh_size_mm: FiniteFloat | None = Field(default=None, gt=0)
    parts: dict[int, CadPart]


def _first(value) -> float:
    """Scalar view of a number or a polynomial coefficient list (its constant term)."""
    return float(value[0]) if isinstance(value, (list, tuple)) else float(value)


def material_defaults(cfg: Config) -> dict[str, dict[str, float]]:
    m = cfg["materials"]
    return {
        "chip": {"k": float(m["k_chip"]), "rho": float(m.get("rho_chip", 2330.0)),
                 "cp": float(m.get("cp_chip", 700.0))},
        "tim1": {"k": float(m["tim1"]["k"]), "R_contact": 0.0, "thickness_mm": 0.0,
                 "rho": float(m["tim1"].get("rho", 2500.0)), "cp": float(m["tim1"].get("cp", 1000.0))},
        "heatsink": {key: float(m[key]) for key in ("k_Cu", "k_d", "d_um", "R_dc", "rho_Cu", "rho_d")}
        | {"cp_Cu": _first(m.get("cp_Cu", 385.0)), "cp_d": _first(m.get("cp_d", 510.0)),
           "porosity_max": float(m.get("porosity_max", 0.0))},
        "fixed": {"k": float(m["k_Cu"]), "rho": float(m["rho_Cu"]), "cp": _first(m.get("cp_Cu", 385.0))},
        "fluid": {},
    }


def cad_setup(cfg: Config, metadata: dict) -> CadSetup:
    try:
        setup = CadSetup.model_validate(cfg.raw.get("cad"))
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(map(str, first["loc"]))
        raise ConfigError(f"STEP setup {location}: {first['msg']}") from exc
    ids = {solid["id"] for solid in metadata["solids"]}
    if setup.parts.keys() != ids:
        raise ConfigError("STEP setup must reference exactly the solids in the imported file.")
    defaults = material_defaults(cfg)
    for solid, part in setup.parts.items():
        if part.design_z_max_mm is not None and part.role != "heatsink":
            raise ConfigError(f"Solid {solid}: a design Z limit requires the Design heatsink role.")
        try:
            validate_bindings(part, cfg.T_ref, metadata.get("sha256"))
        except ValueError as exc:
            raise ConfigError(f"Solid {solid}: {exc}") from exc
        if part.curves:
            if part.role not in ("chip", "fixed", "tim1") or part.material.keys() & set(DIRECTIONAL_K):
                raise ConfigError(f"Solid {solid}: STEP curves need an isotropic non-design solid.")
            if all(curve.kind == "constant" for curve in part.curves.values()):
                raise ConfigError(f"Solid {solid}: use scalar values for a constant card.")
            for key, curve in part.curves.items():
                if key not in part.material or not math.isclose(curve.at(cfg.T_ref), part.material[key]):
                    raise ConfigError(f"Solid {solid}: review the {key} curve or switch to manual values.")
        allowed = defaults.get(part.role, {})
        thermal = ("k_Cu", "k_d", "rho_Cu", "rho_d", "cp_Cu", "cp_d", "porosity_max")
        if part.role == "heatsink" and part.composite_model == "sample":
            allowed = {key: allowed[key] for key in thermal} | {"k_sample": 0, "v_sample": 0}
        elif part.role == "heatsink" and part.composite_model == "lfa_table":
            allowed = {key: allowed[key] for key in thermal}
            if not part.lfa_table and cfg.composite_v_max > 0.0:
                raise ConfigError(f"Solid {solid}: the lfa_table model needs measured [v_d, kappa] points.")
        elif part.composite_model not in ("particles", "dem") or (part.composite_model == "dem" and part.role != "heatsink"):
            raise ConfigError(f"Solid {solid}: composite calibration applies only to design heatsinks.")
        if part.lfa_table and part.composite_model != "lfa_table":
            raise ConfigError(f"Solid {solid}: lfa_table points need composite_model 'lfa_table'.")
        optional = {"emissivity"} if part.role in ROLE_ZONE else set()
        if part.role == "fluid" and part.material:
            optional = {"k", "rho", "cp", "viscosity_Pa_s"}
            if part.material.keys() != optional:
                raise ConfigError(f"Solid {solid}: coolant requires k, rho, cp and viscosity_Pa_s.")
        if part.role == "heatsink":
            optional.update(DIAMOND_COEFFICIENTS)
        if part.role in ("chip", "fixed", "tim1"):
            optional.update(DIRECTIONAL_K)
        if part.material.keys() - (allowed.keys() | optional):
            raise ConfigError(f"Solid {solid} has material fields that do not match its role.")
        if part.power_W is not None and part.role not in POWER_ROLES:
            raise ConfigError(f"Solid {solid}: assigned power requires a chip or fixed solid.")
        if part.role:
            values = {**defaults[part.role], **part.material}
            checked = ("R_contact", "thickness_mm", "R_dc", "porosity_max", "emissivity")
            for name, value in values.items():
                if name in DIAMOND_COEFFICIENTS:
                    continue  # Signed finite coefficients, checked by CadPart.
                if not math.isfinite(value) or value < 0 or (value == 0 and name not in checked):
                    raise ConfigError(f"Solid {solid}: {name} must be finite and {'nonnegative' if name in checked else 'positive'}.")
            if values.get("emissivity", 0) > 1:
                raise ConfigError(f"Solid {solid}: emissivity must be between 0 and 1.")
            if part.role == "tim1" and values["R_contact"] > 0 and values["thickness_mm"] == 0:
                raise ConfigError(f"Solid {solid}: enter the TIM thickness for a nonzero contact resistance.")
            if part.role == "heatsink" and (part.composite_model != "sample"
                                            or {"k_sample", "v_sample"} <= part.material.keys()):
                try:
                    composite(values, part.composite_model, cfg, part.lfa_table, part.bindings)
                except (ValueError, KeyError) as exc:
                    raise ConfigError(f"Solid {solid}: {exc}") from exc
    return setup


def design_z_mask(mesh, indices, limit: float) -> np.ndarray:
    return (mesh.points_mm[mesh.tetrahedra[indices], 2] <= limit).all(axis=1)


def cad_cell_zones(setup: CadSetup, mesh) -> np.ndarray:
    """Mark cells allowed to contain filler, using all four STEP vertex heights."""
    tags, inverse = np.unique(mesh.entity, return_inverse=True)
    zones = np.array([ROLE_ZONE[setup.parts[tag].role] for tag in tags], dtype=np.int8)[inverse]
    for tag in tags:
        limit = setup.parts[tag].design_z_max_mm
        if limit is None:
            continue
        indices = np.flatnonzero(mesh.entity == tag)
        below = design_z_mask(mesh, indices, limit)
        if not below.any():
            raise ConfigError(f"Solid {tag}: no tetrahedra fit below the design Z limit ({limit:g} mm).")
        zones[indices[~below]] = ROLE_ZONE["fixed"]
    return zones


def missing_roles(setup: CadSetup) -> list[str]:
    roles = {part.role for part in setup.parts.values()}
    missing = [role for role in ("chip", "heatsink") if role not in roles]
    if None in roles:
        missing.append("roles for unassigned solids")
    return missing


def readiness_issues(setup: CadSetup, cfg: Config) -> list[str]:
    issues = []
    missing = missing_roles(setup)
    if missing:
        issues.append("Assign " + ", ".join(missing) + " before solving the STEP case.")
    if cfg["exterior"]["model"] not in ("uniform", "csv"):
        issues.append("STEP cases require a uniform exterior coefficient or a face-data CSV.")
    if fluid_ids(setup) and (cfg["exterior"]["model"] != "csv" or not cfg["exterior"].get("csv")):
        issues.append("Coolant volumes require a wet-wall CSV with x,y,z,h,Tref before solving.")
    undecided = []
    for tag, part in setup.parts.items():
        if required_material_fields(part, cfg) - part.material.keys():
            undecided.append(str(tag))
    if undecided:
        issues.append("Enter or confirm material values for solids " + ", ".join(undecided) + ".")
    powers = [part.power_W for part in setup.parts.values() if part.role == "chip"]
    if any(power is not None for power in powers):
        total = sum(part.power_W or 0 for part in setup.parts.values())
        if any(power is None for power in powers) or not 0 < total < math.inf:
            issues.append("Enter power for every chip, with a positive total, or use the shared chip power.")
        if cfg["power"].get("hotspots"):
            issues.append("Use either per-chip power or shared chip power with hotspots.")
    elif not (0 < float(cfg["power"]["Q_chip"]) < math.inf):
        issues.append("Enter a positive total chip power.")
    return issues


def require_ready(setup: CadSetup, cfg: Config) -> None:
    issues = readiness_issues(setup, cfg)
    if issues:
        raise ConfigError(" ".join(issues))


def fluid_ids(setup: CadSetup) -> list[int]:
    return [tag for tag, part in setup.parts.items() if part.role == "fluid"]


def resolved_materials(setup: CadSetup, cfg: Config) -> dict[int, dict[str, float]]:
    defaults = material_defaults(cfg)
    return {tag: {**defaults[part.role], **part.material}
            for tag, part in setup.parts.items() if part.role is not None}


def required_material_fields(part: CadPart, cfg: Config | None = None) -> set[str]:
    if part.role == "heatsink":
        common = {"k_Cu", "rho_Cu", "rho_d"}
        if part.composite_model == "sample":
            return common | {"k_sample", "v_sample"}
        if part.composite_model == "lfa_table":
            return common
        if cfg is not None and cfg.allow_pure_diamond and cfg.composite_v_max == 0.0:
            return common | {"k_d"}
        return common | {"k_d", "d_um", "R_dc"}
    return {"k"} if part.role in ("chip", "tim1", "fixed") else set()


GLOBAL_KEYS = ("k_d", "sample_model", "porosity_reference_fraction", "porosity_exponent", "cte_Cu_ppm",
               "cte_d_ppm", "K_Cu_GPa", "K_d_GPa", "T_ref", "kd_T_exponent", "kCu_T_coeff")


def composite(m: dict[str, float], model: str = "particles", cfg: Config | None = None,
              lfa_table=None, bindings=None) -> CompositeMaterial:
    """Heatsink composite of a STEP part: part values override the case-wide material settings.

    Polynomial c_p from the case settings is kept unless the part overrides c_p with a number.
    """
    g = dict(cfg["materials"]) if cfg is not None else {}
    merged = {k: g[k] for k in GLOBAL_KEYS if k in g}
    for key in ("cp_Cu", "cp_d"):
        if key in g:
            merged[key] = g[key]
    merged.update(m)
    for key in ("cp_Cu", "cp_d"):
        if key in g and isinstance(g[key], (list, tuple)) and key in m and float(m[key]) == float(g[key][0]):
            merged[key] = g[key]  # untouched default: keep the temperature-dependent polynomial
    bindings = bindings or {}
    if "k_Cu" in bindings:
        merged["kCu_T_coeff"]=0.
    if "k_d" in bindings:
        merged["kd_T_exponent"]=0.
    for key in ("cp_Cu","cp_d"):
        if key in bindings:
            merged[key]=m[key]
    merged["composite_model"] = {"particles": "hj"}.get(model, model)
    if lfa_table is not None:
        merged["lfa_table"] = [list(p) for p in lfa_table]
    v_max = cfg.v_max if cfg is not None else 0.7
    material = build_composite_model(merged, v_max, v_min=cfg.v_min if cfg is not None else 0.0,
                                 composite_v_max=cfg.opt.get("composite_v_max") if cfg is not None else None)

    if bindings:
        from .composite_laws import Components
        material.components=Components(bindings,material.composite_v_max)
    return material


def fixed_conductivity(m: dict[str, float]) -> float:
    resistance = m.get("R_contact", 0.0)
    if resistance:
        return tim_effective_conductivity(m["thickness_mm"] * 1e-3, m["k"], resistance)
    return m["k"]


def fixed_material(m: dict[str, float], cfg: Config) -> FixedMaterial:
    """Non-design STEP solid with its density and heat capacity (transient analysis)."""
    return FixedMaterial(fixed_conductivity(m), m.get("rho", 0.0), m.get("cp", 0.0), cfg.T_ref)


def directional_conductivity(m: dict[str, float]) -> tuple[float, float, float]:
    return tuple(fixed_conductivity({**m, "k": m.get(axis, m["k"])}) for axis in DIRECTIONAL_K)
