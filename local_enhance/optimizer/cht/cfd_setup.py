"""Build a shared CHT operating document exclusively from saved STEP parts and GUI inputs."""
import hashlib
import json
from typing import Literal

from pydantic import Field, FiniteFloat

from .liquid_input import InputModel, MeshSettings, Port
from .operating_input import Enclosure
from .solid_properties import compile_solid


class Domain(InputModel):
    fluid_body: str | None = None
    enclosure: Enclosure | None = None
    channel: bool = False


class Loop(InputModel):
    inlet: Port
    outlet: Port
    temperature_C: FiniteFloat = Field(gt=-273.15)
    flow_L_min: FiniteFloat = Field(gt=0)
    outlet_gauge_Pa: FiniteFloat = Field(default=0, gt=-100000)


class Draft(Domain):
    circuits: dict[str, Loop] = Field(default_factory=dict, max_length=7)
    study_type: Literal["standalone", "optimization"]
    mode: Literal["natural-convection", "radiation", "liquid", "forced-air"]
    temperature_C: FiniteFloat = Field(gt=-273.15)
    gravity: tuple[FiniteFloat, FiniteFloat, FiniteFloat] = (0, 0, -9.81)
    inlet: Port | None = None
    outlet: Port | None = None
    flow_L_min: FiniteFloat | None = Field(default=None, gt=0)
    inlet_velocity_m_s: FiniteFloat | None = Field(default=None, gt=0)
    outlet_gauge_Pa: FiniteFloat = Field(default=0, gt=-100000)
    regime: Literal["laminar", "SST", "kEpsilon"] = "SST"
    turbulence_intensity: FiniteFloat = Field(default=.05, gt=0, lt=1)
    mesh: MeshSettings
    powers: dict[str, FiniteFloat] = Field(default_factory=dict)
    emissivities: dict[str, FiniteFloat] = Field(default_factory=dict)
    channel_properties: dict[str, FiniteFloat] | None = None


def signature(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def parts(metadata, config):
    profiles = config.get("plugins", {}).get("thermal_registry", {}).get("profiles", {})
    rows = []
    for solid in metadata["solids"]:
        key = str(solid["id"])
        part = config["cad"]["parts"].get(key, {})
        rows.append({**solid, "role": part.get("role"), "material": part.get("material", {}),
                     "power_W": part.get("power_W"), "source": profiles.get(key, {}).get("name") or "STEP parts"})
    return rows


def document(draft, metadata, config):
    rows = parts(metadata, config)
    fluid_names = [r["name"] for r in rows if r["role"] == "fluid"]
    if draft.circuits and (draft.mode != "liquid" or draft.channel or draft.study_type != "standalone"
                           or draft.regime != "laminar" or draft.fluid_body in draft.circuits):
        raise ValueError("Use separate liquid volumes in standalone laminar mode.")
    if set(fluid_names) != ({draft.fluid_body} if draft.fluid_body else set()) | set(draft.circuits):
        raise ValueError("Select the saved STEP fluid. Change the Fluid role in STEP parts first.")
    if bool(draft.fluid_body) == bool(draft.enclosure):
        raise ValueError("Select one fluid body or one generated domain.")
    if draft.channel and (not draft.enclosure or draft.mode != "liquid"):
        raise ValueError("Channel extraction requires a liquid and a clipping box.")
    if draft.mode == "liquid" and not (draft.channel or draft.fluid_body):
        raise ValueError("Liquid cooling requires a fluid body or extracted channel.")
    if draft.mesh.family != "tet" and (draft.study_type != "standalone" or draft.mesh.gap_lo_mm):
        raise ValueError("Structured blocks need standalone CFD without a refinement box.")
    if draft.mesh.gap_lo_mm and draft.mesh.gap_hi_mm:
        mesh = draft.mesh
        bounds = [r["bounds_mm"] for r in rows]
        if mesh.gap_mm < mesh.min_mm or mesh.gap_mm >= mesh.max_mm:
            raise ValueError("Local size must be at least the minimum and below the global size.")
        for i, (lo, hi) in enumerate(zip(mesh.gap_lo_mm, mesh.gap_hi_mm)):
            a = draft.enclosure.lo_mm[i] if draft.enclosure else min(b[i] for b in bounds)
            b = draft.enclosure.hi_mm[i] if draft.enclosure else max(b[i+3] for b in bounds)
            if hi <= a or lo >= b or hi <= lo:
                raise ValueError("Refinement box must intersect the model and have positive dimensions.")
    if max(draft.mesh.fluid_mm, draft.mesh.thin_mm) > draft.mesh.max_mm:
        raise ValueError("Fluid and thin-layer sizes cannot exceed the global size.")
    solids, coolant, notes, circuits = {}, draft.channel_properties or {}, [], []
    if set(draft.powers) - {r["name"] for r in rows if r["role"] in ("fixed", "chip")}:
        raise ValueError("Power can only be assigned to a chip or fixed solid.")
    if set(draft.emissivities) - {r["name"] for r in rows if r["role"] != "fluid"}:
        raise ValueError("Unknown surface in emissivity settings.")
    for row in rows:
        name, mat, role = row["name"], row["material"], row["role"]
        if not role:
            raise ValueError(f"{name}: assign a STEP role and material.")
        if role == "fluid":
            if name in draft.circuits:
                loop = draft.circuits[name]
                if set(mat) != {"k", "rho", "cp", "viscosity_Pa_s"}:
                    raise ValueError(f"{name}: assign complete coolant properties.")
                circuits.append(dict(fluid_body=name, fluid_label=row["source"], inlet_K=loop.temperature_C+273.15,
                                     inlet=loop.inlet.model_dump(), outlet=loop.outlet.model_dump(),
                                     flow_L_min=loop.flow_L_min, outlet_gauge_Pa=loop.outlet_gauge_Pa,
                                     density_kg_m3=mat["rho"], cp_J_kgK=mat["cp"],
                                     viscosity_Pa_s=mat["viscosity_Pa_s"], k_W_mK=mat["k"]))
            else:
                coolant = mat
            continue
        part = config["cad"]["parts"][str(row["id"])]
        models = compile_solid(name, part, draft.temperature_C+273.15, draft.study_type == "standalone")
        if any(k in mat for k in ("kx", "ky", "kz")) or mat.get("R_contact"):
            raise ValueError(f"{name}: directional conductivity and contact resistance need a separate model.")
        suffix = "_Cu" if role == "heatsink" else ""
        try:
            saved = {k: mat[k+suffix] for k in ("k", "rho", "cp")}
        except KeyError as exc:
            raise ValueError(f"{name}: missing saved property {exc.args[0]}.") from exc
        power = draft.powers.get(name, row["power_W"])
        if power is None and role == "chip":
            raise ValueError(f"{name}: specify chip power.")
        if power and (power < 0 or role not in ("chip", "fixed")):
            raise ValueError(f"{name}: invalid heat source.")
        epsilon = draft.emissivities.get(name, mat.get("emissivity"))
        if draft.mode == "radiation" and epsilon is None:
            raise ValueError(f"{name}: enter emissivity.")
        if role == "heatsink":
            saved["filler_rho"] = mat.get("rho_d", 3520)
            if part.get("composite_model") == "sample":
                saved.update(sample_k=mat.get("k_sample"), sample_fraction=mat.get("v_sample"))
        if models:
            saved["thermal_models"] = models
            for key, model in models.items():
                notes.append(f"{name} · {key}(T) · {model['range_K']} K · max sampled error {model['error']:.4%}")
        solids[name] = dict(saved, role=role, power_W=power or 0, emissivity=epsilon)
    if not sum(p["power_W"] for p in solids.values()):
        raise ValueError("Assign positive power to at least one solid.")
    data = dict(mode=draft.mode, notes=notes, solids=solids, fluid_body=draft.fluid_body, mesh=draft.mesh.model_dump())
    if draft.mode in ("liquid", "forced-air"):
        if not draft.inlet or not draft.outlet or draft.inlet.center_mm == draft.outlet.center_mm:
            raise ValueError("Choose distinct inlet and outlet faces.")
        data.update(inlet=draft.inlet.model_dump(), outlet=draft.outlet.model_dump())
    if draft.mode == "liquid":
        if set(coolant) != {"k", "rho", "cp", "viscosity_Pa_s"}:
            raise ValueError("Assign a complete coolant with k, rho, cp and viscosity.")
        if draft.channel:
            data.update(fluid_body="Generated channel", channel_box=draft.enclosure.model_dump())
        data.update(circuits=circuits, fluid_label="Liquid", density_kg_m3=coolant["rho"], cp_J_kgK=coolant["cp"],
                    k_W_mK=coolant["k"], viscosity_Pa_s=coolant["viscosity_Pa_s"],
                    inlet_K=draft.temperature_C+273.15, flow_L_min=draft.flow_L_min,
                    outlet_gauge_Pa=draft.outlet_gauge_Pa, regime=draft.regime,
                    turbulence_intensity=draft.turbulence_intensity)
    else:
        data.update(ambient_K=draft.temperature_C+273.15, gravity=draft.gravity,
                    enclosure=draft.enclosure.model_dump() if draft.enclosure else None,
                    inlet_velocity_m_s=draft.inlet_velocity_m_s)
    return data
