"""Steady laminar air, buoyancy and fvDOM cases on the shared grid."""
import re

from .foam_data import patches
from .setup import CP_AIR, MATRIX_H, PRESSURE, coupled, field, fluid, store


def conductivity(temperature):
    gas_constant = 8314.462618 / 28.965
    viscosity = 1.458e-6 * temperature**0.5 / (1 + 110.4 / temperature)
    return viscosity * (1.32 * (CP_AIR - gas_constant) + 1.77 * gas_constant)


def set_air(root, spec, state, settings):
    region = state["air"]
    path = root / "constant" / region / "polyMesh/boundary"
    boundary = patches(path)
    far = "farfield"
    forced = state["has_ports"]
    marks = [name for name, item in boundary.items() if "sampleRegion" in item]
    if far in boundary:
        raw, changed = re.subn(r"(\bfarfield\s*\{[^{}]*?\btype\s+)patch(\s*;)",
                               r"\g<1>wall\2", path.read_text())
        if changed:
            path.write_text(raw)
    # Reuse the steady air and radiation dictionaries from the existing CHT solver.
    active = {name: item for name, item in boundary.items() if name in marks or name == far}
    fluid(root, active, {**state, "farfield": far}, settings)
    schemes = root / "system" / region / "fvSchemes"
    text = schemes.read_text().replace("Gauss linear uncorrected", "Gauss linear limited 0.25")
    schemes.write_text(text.replace("default uncorrected", "default limited 0.25"))
    if forced:
        air_temperature = settings["ambient_K"]
        temperature = {name: coupled("fluidThermo", boundary[name]["sampleRegion"], region, True, False)
                        for name in marks}
        if far in boundary:
            temperature[far] = "type zeroGradient;"
        temperature.update(
            inlet=f"type fixedValue; value uniform {air_temperature};",
            outlet=f"type inletOutlet; inletValue uniform {air_temperature}; value $internalField;",
        )
        field(root, region, "T", "[0 0 0 1 0 0 0]", air_temperature, temperature)
        rate = spec["inlet_velocity_m_s"] * state["port_area_m2"]["inlet"]
        field(root, region, "U", "[0 1 -1 0 0 0 0]", "(0 0 0)", {
            **dict.fromkeys(boundary, "type noSlip;"),
            "inlet": f"type flowRateInletVelocity; volumetricFlowRate {rate}; value uniform (0 0 0);",
            "outlet": "type inletOutlet; inletValue uniform (0 0 0); value $internalField;",
        }, "volVectorField")
        field(root, region, "p_rgh", "[1 -1 -2 0 0 0 0]", PRESSURE, {
            **dict.fromkeys(boundary, "type fixedFluxPressure; value $internalField;"),
            "outlet": f"type prghPressure; p uniform {PRESSURE}; value $internalField;",
        })
        field(root, region, "p", "[1 -1 -2 0 0 0 0]", PRESSURE,
              dict.fromkeys(boundary, "type calculated; value $internalField;"))
    # v2512 cannot assemble a coupled energy matrix with no implicit interfaces.
    # Air walls use explicit coupling. Only touching solids add implicit interfaces.
    implicit = any(
        item.get("sampleRegion") in state["solids"]
        for solid in state["solids"]
        for item in patches(root / "constant" / solid / "polyMesh/boundary").values()
    )
    flag = "true" if implicit else "false"
    store(root, "system/fvSolution",
          "coupledEnergyField " + flag + "; solvers { h { " + MATRIX_H.replace("0.005", "1e-7") + " } }")
    return marks
