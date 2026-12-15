"""Translate saved STEP part values to a steady OpenFOAM region snapshot."""
from __future__ import annotations

from copy import deepcopy
import re

from optimizer.cad_setup import POWER_ROLES, cad_setup, directional_conductivity, material_defaults, resolved_materials
from optimizer.config import load_config
from optimizer.material_laws import MECHANICAL
from .operating_input import fluid_region


def snapshot(raw: dict, metadata: dict, binding: dict, settings: dict, *, operating: dict | None = None) -> dict:
    config = load_config(None, raw)
    setup = cad_setup(config, metadata)
    if any(part.role == "fluid" and any(b.mode=="vary" for b in part.bindings.values()) for part in setup.parts.values()):
        if binding.get("mesh_kind") not in ("shared-tet", "standalone-block") or not operating or not operating.get("coolant_models"):
            raise ValueError("Reconfirm liquid temperature models in shared-mesh operating preview.")
    if any(part.role=="heatsink" and any(b.key not in MECHANICAL and (b.mode=="vary" or b.law.grid) for b in part.bindings.values())
           for part in setup.parts.values()):
        raise ValueError("Steady CFD cannot use STEP composite functions. Select explicit scalar values.")
    if any(part.curves for part in setup.parts.values()):
        raise ValueError("Steady CFD requires scalar properties. Reapply the card at reference temperature.")
    resolved = resolved_materials(setup, config)
    fluid = binding["air"]
    fluid_tags = set() if binding.get("virtual_fluid") else {binding["tags"][fluid]}
    fluid_tags.update(binding["tags"][key] for key in binding.get("extra_fluids", []))
    if {tag for tag, part in setup.parts.items() if part.role == "fluid"} != fluid_tags:
        raise ValueError(f"Set {fluid} as the fluid in STEP parts and save setup.")
    if binding.get("mesh_kind") in ("shared-tet", "standalone-block") and (operating is None or fluid_region(operating) != fluid):
        raise ValueError("The bound fluid region must match the confirmed shared-mesh operating file.")
    if any(setup.parts[tag].material for tag in fluid_tags) and (not operating or operating["mode"] != "liquid"):
        raise ValueError("Liquid coolant cards cannot be applied to an air study.")
    if operating is not None and operating["mode"] == "liquid":
        material = {"name": operating["fluid_label"], "k": [operating["k_W_mK"]] * 3,
                    "rho": operating["density_kg_m3"], "cp": operating["cp_J_kgK"],
                    "viscosity_Pa_s": operating["viscosity_Pa_s"]}
    else:
        # Air properties here describe the region. OpenFOAM supplies its air thermophysical model.
        material = {"name": "Air", "k": [0.026] * 3, "rho": 1.2, "cp": 1006.0}
    result = {fluid: {**material, "epsilon": 0.0, "power_W": 0.0}}
    for key, loop in zip(binding.get("extra_fluids", []), (operating or {}).get("circuits", []), strict=True):
        result[key] = dict(name=loop["fluid_label"], k=[loop["k_W_mK"]]*3, rho=loop["density_kg_m3"],
                           cp=loop["cp_J_kgK"], viscosity_Pa_s=loop["viscosity_Pa_s"], power_W=0., epsilon=0.)
    errors = []
    for name in binding["solids"]:
        tag = binding["tags"][name]
        part = setup.parts[tag]
        if part.role is None:
            errors.append(f"{name}: assign a solid role")
            continue
        matrix = part.role == "heatsink"
        if name in settings["design"] and not matrix:
            errors.append(f"{name}: design regions require the Design heatsink role")
            continue
        values = resolved[tag]
        conductivity = "k_Cu" if matrix else "k"
        if conductivity not in part.material:
            errors.append(f"{name}: confirm its baseline conductivity")
        if settings["radiation"] and "emissivity" not in part.material:
            errors.append(f"{name}: enter its emissivity")
        if part.role == "chip" and part.power_W is None:
            errors.append(f"{name}: enter its power in watts")
        result[name] = {
            "name": "Copper matrix" if matrix else name,
            "k": [values["k_Cu"]] * 3 if matrix else list(directional_conductivity(values)),
            "rho": values["rho_Cu" if matrix else "rho"],
            "cp": values["cp_Cu" if matrix else "cp"],
            "epsilon": values.get("emissivity", 0.0),
            "power_W": part.power_W or 0.0,
        }
    if errors:
        detail = "; ".join(errors[:5])
        if len(errors) > 5:
            detail += f"; {len(errors) - 5} more values to review"
        raise ValueError(f"Complete and save STEP parts. {detail}.")
    return result


def import_parts(raw: dict, binding: dict, catalogue: dict, conditions: dict) -> dict:
    if set(catalogue) != set(binding["tags"]):
        raise ValueError("The materials CSV must cover every bound region.")
    config = load_config(None, raw)
    defaults = material_defaults(config)
    existing = config.raw["cad"]["parts"]
    design = conditions.get("design", [])
    monitors = conditions.get("monitors", [])
    parts = {}
    for name, tag in binding["tags"].items():
        key = str(tag)
        if name == binding["air"]:
            parts[key] = {"role": "fluid", "material": {}}
            continue
        spec = catalogue[name]
        role = existing[key].get("role")
        if role not in defaults or role == "fluid":
            if name in design or (not design and re.fullmatch(r"(RX|TX)_Lid", name, re.I)):
                role = "heatsink"
            elif name in monitors or (not monitors and spec["power_W"] and name != "Aux_Control"):
                role = "chip"
            elif name.endswith("_TIM1"):
                role = "tim1"
            else:
                role = "fixed"
        compatible = existing[key].get("role") == role
        part = deepcopy(existing[key]) if compatible else {"role": role, "material": {}}
        data = part.setdefault("material", {})
        kx, ky, kz = spec["k"]
        if role == "heatsink":
            if not kx == ky == kz or spec["power_W"]:
                raise ValueError(f"{name}: a design heatsink requires passive isotropic copper.")
            if not compatible:
                data.update(defaults["heatsink"])
            data.update(k_Cu=kz, rho_Cu=spec["rho"], cp_Cu=spec["cp"])
        else:
            for axis in ("kx", "ky", "kz"):
                data.pop(axis, None)
            data.update(k=kz, rho=spec["rho"], cp=spec["cp"])
            if not kx == ky == kz:
                data.update(kx=kx, ky=ky, kz=kz)
            if role == "tim1":
                data["R_contact"] = 0.0
        if role in POWER_ROLES:
            part["power_W"] = spec["power_W"] if role == "chip" or spec["power_W"] else None
        elif spec["power_W"]:
            raise ValueError(f"{name}: assign a chip or fixed solid role for this heat source.")
        data["emissivity"] = spec["epsilon"]
        parts[key] = part
    return parts
