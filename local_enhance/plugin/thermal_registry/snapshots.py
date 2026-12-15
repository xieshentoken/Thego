"""Offline material provenance attached to existing STEP configurations."""
from __future__ import annotations

from optimizer.config import Config

from .mapping import LABELS, material_keys

PLUGIN_ID = "thermal_registry"


def preview_notes(cfg: Config) -> list[str]:
    items = cfg.raw.get("plugins")
    plugin = items.get(PLUGIN_ID) if isinstance(items, dict) else None
    links = plugin.get("parts") if isinstance(plugin, dict) else None
    profiles = plugin.get("profiles") if isinstance(plugin, dict) else None
    if not isinstance(links, dict) and not isinstance(profiles, dict):
        return []
    result = profile_notes(cfg, profiles if isinstance(profiles, dict) else {})
    for part, entry in (links if isinstance(links, dict) else {}).items():
        solid = cfg.raw["cad"]["parts"].get(part)
        if not solid or not isinstance(entry, dict):
            continue
        ref = entry.get("card", "Thereg")
        if solid["role"] != entry.get("role"):
            result.append(f"Solid {part}: the role changed after importing {ref}.")
            continue
        fields = entry.get("fields")
        values = entry.get("values")
        defaults = entry.get("defaults")
        if not all(isinstance(item, dict) for item in (fields, values, defaults)):
            continue
        if cfg.T_ref != entry.get("T_ref_K") and any(
                isinstance(f, dict) and f.get("table") == "temperatureC" for f in fields.values()):
            result.append(f"Solid {part}: reference temperature changed after sampling {ref}. Review the material again.")
        edited = [LABELS.get(key, key) for key, value in values.items()
                  if solid["material"].get(key) != value]
        if edited:
            result.append(f"Solid {part}: {', '.join(edited)} edited after import from {ref}.")
        if cfg.transient:
            if entry.get("analysis") != "transient" and {"rho", "cp"} - solid["material"].keys():
                result.append(f"Solid {part}: review the density and heat capacity for transient use of {ref}.")
            used_defaults = [LABELS[key] for key in ("rho", "cp")
                             if key in defaults and solid["material"].get(key) == defaults[key]]
            if used_defaults:
                result.append(f"Solid {part}: using case defaults for {', '.join(used_defaults)} with {ref}.")
    return result


def profile_notes(cfg: Config, profiles: dict) -> list[str]:
    warnings = []
    for part, snapshot in profiles.items():
        solid = cfg.raw["cad"]["parts"].get(part)
        if not isinstance(solid, dict) or not isinstance(snapshot, dict):
            continue
        profile = snapshot.get("profile")  # Compatibility with cases saved before the local card library.
        values = snapshot.get("values")
        if not isinstance(values, dict):
            continue
        label = snapshot.get("name", "local thermal profile")
        if solid.get("role") != snapshot.get("role"):
            warnings.append(f"Solid {part}: the role changed after applying {label}.")
            continue
        variable = snapshot.get("varies_with_temperature", False)
        if isinstance(profile, dict):
            label = profile.get("name", label)
            supplier = profile.get("supplier")
            supplied = supplier.get("properties") if isinstance(supplier, dict) else None
            local = profile.get("properties")
            curves = {**(supplied if isinstance(supplied, dict) else {}), **(local if isinstance(local, dict) else {})}
            variable = any(isinstance(curve, dict) and curve.get("kind") != "constant"
                           for key, curve in curves.items() if key in values)
        if variable:
            reference = snapshot.get("T_ref_K")
            if reference != cfg.T_ref:
                warnings.append(f"Solid {part}: reference temperature changed after applying {label}. Review the profile again.")
            elif solid.get("curves"):
                warnings.append(f"Solid {part}: {label} uses temperature curves in STEP FEM.")
            else:
                warnings.append(f"Solid {part}: {label} uses values sampled at {cfg.T_ref:g} K in Thego.")
        material = solid.get("material") or {}
        edited = [LABELS.get(key, key) for key, value in values.items() if material.get(key) != value]
        if edited:
            warnings.append(f"Solid {part}: {', '.join(edited)} changed after applying {label}.")
        keys = material_keys(solid.get("role"))
        if cfg.transient and {keys["rho"], keys["cp"]} - material.keys():
            warnings.append(f"Solid {part}: review the density and specific heat for transient use of {label}.")
    return warnings
