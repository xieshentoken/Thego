"""Open-boundary heat and mass accounting for the strict-grid air duct."""
from pathlib import Path

import numpy as np

from .foam_data import field_values, patch_values

PORTS = ("inlet", "outlet")
MASS_TOLERANCE = 0.005


def monitors(air, interval, radiation):
    """Signed mass flux is outward. Grad(T) supplies the inlet diffusive flux."""
    objects = []
    for name, kind, source in (("ductGradT", "grad", "T"), ("ductGradFlux", "flux", "ductGradT")):
        objects.append(f"""{name} {{ type {kind}; libs (fieldFunctionObjects); region {air};
            field {source}; result {name}; executeControl timeStep; executeInterval 1; writeControl writeTime; }}""")
    for port in PORTS:
        measures = [("Mass", "sum", "phi", ""), ("Temperature", "weightedSum", "T", "weightField phi;")]
        if port == "inlet":
            measures.append(("Gradient", "sum", "ductGradFlux", ""))
        if radiation:
            measures.append(("Radiation", "areaIntegrate", "qr", ""))
        for suffix, operation, quantities, weight in measures:
            objects.append(f"""duct_{port}_{suffix} {{ type surfaceFieldValue; libs (fieldFunctionObjects);
                region {air}; regionType patch; name {port}; operation {operation}; {weight}
                fields ({quantities}); log false; writeFields false; executeControl none;
                writeControl timeStep; writeInterval {interval}; }}""")
    return "\n".join(objects)


def port_balance(inlet_mass, outlet_mass, phi_t_sum, inlet_gradient, radiation_W, ambient):
    from .air_setup import conductivity
    from .setup import CP_AIR
    # Sensible enthalpy with the imposed inlet as reference. The outlet T gradient is zero.
    advective = CP_AIR * (phi_t_sum - ambient * (inlet_mass + outlet_mass))
    diffusion = -conductivity(ambient) * inlet_gradient
    mass_error = abs(inlet_mass + outlet_mass) / max(abs(inlet_mass), 1e-30)
    return {"inlet_mass_kg_s": inlet_mass, "outlet_mass_kg_s": outlet_mass,
            "port_mass_error": mass_error, "port_direction_ok": bool(inlet_mass < 0 < outlet_mass),
            "port_enthalpy_W": advective, "port_diffusion_W": diffusion, "port_radiation_W": radiation_W,
            "port_heat_W": advective + diffusion + radiation_W}


def checkpoint(folder: Path, geometry, state, settings, temperature, radiation):
    air = state["air"]
    phi = (folder / "phi").read_text()
    gradient = (folder / "ductGradFlux").read_text()
    velocity = (folder / "U").read_text()
    t_inner = field_values(temperature, "internalField", state["hex_counts"][air])
    mass, transport, rad = {}, 0., 0.
    for port in PORTS:
        vectors = geometry[port + "_Sf"]
        n = len(vectors)
        mf = patch_values(phi, port, n)
        t = (patch_values(temperature, port, n) if port == "inlet"
             else t_inner[geometry["outlet_owners"]])
        mass[port] = float(mf.sum())
        transport += float(mf @ t)
        if radiation is not None:
            rad += float(np.linalg.norm(vectors, axis=1) @ patch_values(radiation, port, n))
    n = len(geometry["inlet_Sf"])
    vectors = geometry["inlet_Sf"]
    u = patch_values(velocity, "inlet", n, width=3)
    speed = -float((u*vectors).sum()) / float(np.linalg.norm(vectors, axis=1).sum())
    balance = port_balance(mass["inlet"], mass["outlet"], transport,
                           float(patch_values(gradient, "inlet", n).sum()), rad, settings["ambient_K"])
    return {**balance, "mean_inlet_velocity_m_s": speed}
