"""Generate an isolated OpenFOAM v2512 steady CHT case on a bound grid."""
from __future__ import annotations

from pathlib import Path
import re
import shutil

import numpy as np

from .convergence import HEAT_INTERVAL, STOP_FILE
from . import duct
from .foam_data import mesh_list, patches

CP_AIR = 1006
PRESSURE = 101325
MATRIX_H = (
    "solver GAMG; agglomerator algebraicPair; tolerance 1e-9; relTol 0.005; "
    "smoother GaussSeidel; maxIter 300; cacheAgglomeration true;"
)


def scalar_list(data):
    values = "\n".join(f"{value:.12g}" for value in data)
    return f"nonuniform List<scalar> {len(data)}\n(\n{values}\n)"


def store(root: Path, relative: str, contents: str, kind: str = "dictionary"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"FoamFile {{ version 2.0; format ascii; class {kind}; object {path.name}; }}\n{contents.strip()}\n")


COMMON_SCHEMES = """
ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; }
divSchemes { default none; }
laplacianSchemes { default Gauss linear uncorrected; }
interpolationSchemes { default linear; }
snGradSchemes { default uncorrected; }
fluxRequired { default no; }
"""
def field(root, region, name, dimension, initial, bcs, kind="volScalarField"):
    content = "\n".join(f"    {label} {{ {body} }}" for label, body in bcs.items())
    internal = initial if isinstance(initial, np.ndarray) else f"uniform {initial}"
    if isinstance(internal, np.ndarray):
        internal = scalar_list(internal)
    store(root, f"0/{region}/{name}",
          f"dimensions {dimension};\ninternalField {internal};\nboundaryField\n{{\n{content}\n}}", kind)


def coupled(kappa: str, neighbour: str, fluid: str, air: bool, radiating: bool):
    own_qr = "qr" if air and radiating else "none"
    other_qr = "qr" if neighbour == fluid and radiating else "none"
    implicit = "false" if air or neighbour == fluid else "true"
    return (
        f"type compressible::turbulentTemperatureRadCoupledMixed; useImplicit {implicit}; Tnbr T; "
        f"qr {own_qr}; qrNbr {other_qr}; kappaMethod {kappa}; "
        + {"directionalSolidThermo": "alphaAni Anialpha; ",
           "lookup": "kappa betavSolid; alpha designAlpha; "}.get(kappa, "")
        + "value $internalField;")


def solid(root: Path, name, boundary, material, settings, fluid, k_field):
    k, density, power = material['k'], material['rho'], material['power_W']
    if k_field is not None:
        k = [1.0] * 3
    anisotropic = min(k) < max(k)
    transport = "constAnIso" if anisotropic else "constIso"
    kappa = "(" + " ".join(map(str, k)) + ")" if anisotropic else str(k[0])
    coord = ("coordinateSystem { type cartesian; origin (0 0 0); "
             "rotation { type axes; e1 (1 0 0); e3 (0 0 1); } }") if anisotropic else ""
    store(root, f"constant/{name}/thermophysicalProperties", f"""
thermoType
{{
    type heSolidThermo; mixture pureMixture; transport {transport};
    thermo hConst; equationOfState rhoConst; specie specie; energy sensibleEnthalpy;
}}
{coord}
mixture
{{
    specie {{ molWeight 50; }}
    transport {{ kappa {kappa}; }}
    thermodynamics {{ Hf 0; Cp {CP_AIR}; }}
    equationOfState {{ rho {density}; }}
}}
""")
    store(root, f"system/{name}/fvSchemes", COMMON_SCHEMES)
    store(root, f"system/{name}/fvSolution",
          f"solvers {{ h {{ {MATRIX_H} }} }}\nSIMPLE {{ nNonOrthogonalCorrectors 0; }}\n"
          "relaxationFactors { equations { h 0.94; } }")
    method = "directionalSolidThermo" if anisotropic else "solidThermo"
    if k_field is not None:
        method = "lookup"
        owners = mesh_list(root / "constant" / name / "polyMesh/owner", np.int64).ravel()
        def patch_weights(values):
            result = {}
            for patch, info in boundary.items():
                first, count = int(info["startFace"]), int(info["nFaces"])
                result[patch] = "type fixedValue; value " + scalar_list(values[owners[first:first+count]]) + ";"
            return result

        # With a unit reference conductivity, betavSolid supplies the numerical
        # conductivity to the steady heat equation and to the coupled patch.
        field(root, name, "betavSolid", "[0 0 0 0 0 0 0]", k_field, patch_weights(k_field))
        alpha = k_field / CP_AIR
        field(root, name, "designAlpha", "[1 -1 -1 0 0 0 0]", alpha, patch_weights(alpha))
    field(root, name, "T", "[0 0 0 1 0 0 0]", settings["ambient_K"], {
        patch: coupled(method, entry["sampleRegion"], fluid, False, settings["radiation"])
        if "sampleRegion" in entry else "type zeroGradient;" for patch, entry in boundary.items()
    })
    field(root, name, "p", "[1 -1 -2 0 0 0 0]", PRESSURE,
          {patch: "type calculated; value $internalField;" for patch in boundary})
    if power:
        store(root, f"constant/{name}/fvOptions",
              f"chipHeat {{ type scalarSemiImplicitSource; selectionMode all; volumeMode absolute; "
              f"sources {{ h {{ explicit {power}; implicit 0; }} }} }}")


def fluid(root, patches, state, settings):
    name = state["air"]
    far = state["farfield"]
    gravity = " ".join(map(str, settings["gravity"]))
    store(root, f"constant/{name}/thermophysicalProperties", f"""
thermoType
{{
    type heRhoThermo; mixture pureMixture; transport sutherland;
    thermo hConst; equationOfState perfectGas; specie specie; energy sensibleEnthalpy;
}}
mixture
{{
    specie {{ molWeight 28.965; }}
    thermodynamics {{ Cp {CP_AIR}; Hf 0; }}
    transport {{ As 1.458e-6; Ts 110.4; }}
}}
""")
    store(root, f"constant/{name}/turbulenceProperties", "simulationType laminar;")
    store(root, "constant/g", f"dimensions [0 1 -2 0 0 0 0];\nvalue ({gravity});",
          "uniformDimensionedVectorField")
    store(root, f"constant/{name}/radiationProperties", """
radiation on;
radiationModel fvDOM;
fvDOMCoeffs { nPhi 2; nTheta 2; tolerance 1e-5; maxIter 4; }
solverFreq 8;
absorptionEmissionModel none;
scatterModel none;
sootModel none;
""" if settings["radiation"] else "radiationModel none;")
    radiative_props = {}
    for patch, entry in patches.items():
        emissivity = 1.0 if "sampleRegion" not in entry else state["materials"][entry["sampleRegion"]]["epsilon"]
        radiative_props[patch] = f"type lookup; emissivity {emissivity}; absorptivity {emissivity}; transmissivity 0;"
    store(root, f"constant/{name}/boundaryRadiationProperties",
          "\n".join(f"{name} {{ {body} }}" for name, body in radiative_props.items()))
    store(root, f"system/{name}/fvSchemes", COMMON_SCHEMES.replace(
        "divSchemes { default none; }", """
divSchemes
{
    default none;
    div(phi,U) bounded Gauss upwind;
    div(phi,h) bounded Gauss upwind;
    div(phi,K) bounded Gauss upwind;
    div(Ji,Ii_h) Gauss upwind;
    div(((rho*nuEff)*dev2(T(grad(U))))) Gauss linear;
}
"""))
    store(root, f"system/{name}/fvSolution", f"""
solvers
{{
    p_rgh {{ solver PCG; preconditioner DIC; tolerance 1e-7; relTol 0.001; maxIter 280; }}
    h {{ {MATRIX_H} }}
    U {{ solver PBiCGStab; preconditioner DILU; tolerance 1e-8; relTol 0.1; maxIter 150; }}
    Ii {{ solver PBiCGStab; preconditioner DILU; tolerance 1e-7; relTol 0.02; maxIter 100; }}
}}
SIMPLE
{{
    momentumPredictor yes;
    nNonOrthogonalCorrectors 0;
    pRefCell 0;
    pRefValue {PRESSURE};
    rhoMin 0.2;
    rhoMax 2;
}}
relaxationFactors
{{
    fields {{ rho 0.5; p_rgh 0.2; }}
    equations {{ U 0.25; h 0.75; "ILambda.*" 0.8; }}
}}
""")
    ambient = settings["ambient_K"]
    ambient_temperature = f"type fixedValue; value uniform {ambient};"
    temperatures = {p: coupled("fluidThermo", item["sampleRegion"], name, True, settings["radiation"])
                    if "sampleRegion" in item else ambient_temperature for p, item in patches.items()}
    velocities = dict.fromkeys(patches, "type noSlip;")
    pressures = dict.fromkeys(patches, "type fixedFluxPressure; value $internalField;")
    intensities = dict.fromkeys(patches, "type greyDiffusiveRadiation; value $internalField;")
    if state.get("flow_ports"):
        rate = settings["inlet_velocity_m_s"] * state["inlet_area_m2"]
        velocities["inlet"] = f"type flowRateInletVelocity; volumetricFlowRate {rate:.15g}; value uniform (0 0 0);"
        velocities["outlet"] = "type pressureInletOutletVelocity; value uniform (0 0 0);"
        temperatures["outlet"] = "type zeroGradient;"
        pressures["outlet"] = f"type prghPressure; p uniform {PRESSURE}; value $internalField;"
        if settings["radiation"]:
            field(root, name, "ductRoomT", "[0 0 0 1 0 0 0]", ambient, dict.fromkeys(patches, ambient_temperature))
            for port in duct.PORTS:
                intensities[port] = "type greyDiffusiveRadiation; T ductRoomT; value $internalField;"
    field(root, name, "T", "[0 0 0 1 0 0 0]", ambient, temperatures)
    field(root, name, "U", "[0 1 -1 0 0 0 0]", "(0 0 0)", velocities, "volVectorField")
    field(root, name, "p_rgh", "[1 -1 -2 0 0 0 0]", PRESSURE, pressures)
    field(root, name, "p", "[1 -1 -2 0 0 0 0]", PRESSURE,
          {p: "type calculated; value $internalField;" for p in patches})
    field(root, name, "IDefault", "[1 0 -3 0 0 0 0]", 151.6, intensities)


def prepare(study: Path, target: Path, state: dict, settings: dict, conductivities: dict | None = None) -> None:
    """Use the strict grid for a new, independently runnable CFD case."""
    shutil.copytree(study / "mesh/constant", target / "constant")
    air, far = state["air"], state["farfield"]
    boundary = target / "constant" / air / "polyMesh/boundary"
    # The isothermal enclosure uses wall boundary conditions. Preserve every
    # mesh point, face, owner and neighbour and change only this patch class.
    text = boundary.read_text()
    text = re.sub(rf"(\b{re.escape(far)}\s*\{{[^{{}}]*?\btype\s+)patch(\s*;)", r"\g<1>wall\2", text)
    boundary.write_text(text)
    for region in state["solids"]:
        mesh = target / "constant" / region / "polyMesh/boundary"
        material = state["materials"][region]
        solid(target, region, patches(mesh), material, settings, air, (conductivities or {}).get(region))
    fluid_patches = patches(boundary)
    port_objects = ""
    if state.get("flow_ports"):
        with np.load(study / "wall-geometry.npz", allow_pickle=False) as geometry:
            area = float(np.linalg.norm(geometry["inlet_Sf"], axis=1).sum())
        state = {**state, "inlet_area_m2": area}
        if settings["radiation"]:
            port_objects = f"""readDuctRoomT {{ type readFields; libs (fieldFunctionObjects); region {air};
                fields (ductRoomT); readOnStart true; executeControl none; writeControl none; }}"""
        port_objects += duct.monitors(air, HEAT_INTERVAL, settings["radiation"])
    fluid(target, fluid_patches, state, settings)
    store(target, "system/fvSchemes", COMMON_SCHEMES)
    # Equal Cp in the steady energy representation makes the implicit solid
    # interfaces share the same energy scale. Physical Cp remains in the inputs.
    store(target, "system/fvSolution", f"coupledEnergyField true;\nsolvers {{ h {{ {MATRIX_H} }} }}")
    monitors = "\n".join(f"""
        peak_{region}
        {{
            type fieldMinMax; libs (fieldFunctionObjects); region {region}; fields (T);
            location false; log false; executeControl timeStep; executeInterval 1;
            writeControl timeStep; writeInterval 1;
        }}""" for region in settings["monitors"])
    address = "\n".join(f"""
        {label}_{region}
        {{
            type {implementation}; libs (fieldFunctionObjects); region {region};
            executeControl writeTime; writeControl writeTime;
        }}""" for region in settings["design"] for label, implementation
        in (("cellCentres", "writeCellCentres"), ("cellVolumes", "writeCellVolumes")))
    material_fields = "\n".join(f"""
        designAlpha_{region}
        {{
            type readFields; libs (fieldFunctionObjects); region {region};
            fields (designAlpha); readOnStart true; executeControl none; writeControl none;
        }}""" for region in (conductivities or {}))
    iterations = settings["iterations"]
    solid_patches = " ".join(name for name, patch in fluid_patches.items() if "sampleRegion" in patch)
    heat_fields = "wallHeatFlux qr" if settings["radiation"] else "wallHeatFlux"
    heat_monitors = "\n".join(f"""
        {name}
        {{
            type surfaceFieldValue; libs (fieldFunctionObjects); region {air};
            regionType patch; names ({selection}); operation areaIntegrate;
            fields ({heat_fields}); log false; writeFields false;
            executeControl none; writeControl timeStep; writeInterval {HEAT_INTERVAL};
        }}""" for name, selection in (("thegoHeatSolid", solid_patches), ("thegoHeatFar", far)))
    store(target, "system/controlDict", f"""
application chtMultiRegionSimpleFoam;
startFrom startTime;
startTime 0;
stopAt endTime;
endTime {iterations};
deltaT 1;
writeControl timeStep;
writeInterval {iterations};
writeFormat ascii;
writePrecision 12;
writeCompression off;
runTimeModifiable false;
functions
{{
    {port_objects}
    {material_fields}
    {monitors}
    {address}
    wallHeatFlux
    {{
        type wallHeatFlux; libs (fieldFunctionObjects); region {air}; qr none;
        patches (".*"); log false; executeControl timeStep; executeInterval 1; writeControl writeTime;
    }}
    {heat_monitors}
    thegoSteadyStop
    {{
        type abort; libs (utilityFunctionObjects);
        file "<case>/{STOP_FILE}"; action writeNow;
    }}
}}
""")
