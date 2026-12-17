"""Dictionary generation for the shared-grid steady single-phase liquid case."""
from pathlib import Path
import re

import numpy as np

from .coolant import thermo_text
from .foam_data import mesh_list, patches
from .setup import field, scalar_list, solid, store

RANKS = 4
PRESSURE = 101325
SAMPLE_INTERVAL = 10
WINDOW = 50
WRITE_INTERVAL = 50
ORTHO = """
ddtSchemes { default steadyState; }
gradSchemes { default leastSquares; }
divSchemes { default none; }
laplacianSchemes { default Gauss linear limited 0.25; }
interpolationSchemes { default linear; }
snGradSchemes { default limited 0.25; }
"""
MATRIX_H = ("solver GAMG; agglomerator algebraicPair; name chtEnergyAgglomeration; "
            "smoother DILUGaussSeidel; tolerance 1e-10; relTol 0.015; maxIter 150; nCellsInCoarsestLevel 100;")


def region_properties(root, names, fluid="coolant"):
    fluids = [name for name in names if name == fluid or (fluid == "coolant" and re.fullmatch("coolant[2-8]", name))]
    solids = " ".join(name for name in names if name not in fluids)
    store(root, "constant/regionProperties", f"regions ( fluid ({' '.join(fluids)}) solid ({solids}) );")


def decompose(root, name=None, *, ranks=RANKS):
    base = "system" if name is None else f"system/{name}"
    method = "scotch" if name is None else 'manual; manualCoeffs { dataFile "polyMesh/cellDecomposition"; }'
    store(root, f"{base}/decomposeParDict", f"numberOfSubdomains {ranks}; method {method};")


def control(root, start, end, monitors=(), wet=(), *, fluid="coolant", has_ports=True, radiation=False, near_wall=False, circuits=()):
    objects = []
    for name in (list(monitors) + ([fluid] if fluid=="coolant" and monitors else [])):
        objects.append(f"""
        peak_{name} {{ type fieldMinMax; libs (fieldFunctionObjects); region {name}; fields (T);
          location false; log false; executeControl timeStep; executeInterval {SAMPLE_INTERVAL};
          writeControl timeStep; writeInterval {SAMPLE_INTERVAL}; }}""")
    for port in (("inlet", "outlet") if has_ports else ()):
        for suffix, operation, fields in (("mass", "sum", "phi"), ("bulk", "weightedAverage", "T"),
                                          ("pressure", "areaAverage", "p")):
            weight = "weightField phi;" if operation == "weightedAverage" else ""
            objects.append(f"""
        {port}_{suffix} {{ type surfaceFieldValue; libs (fieldFunctionObjects); region {fluid};
          regionType patch; name {port}; operation {operation}; {weight} fields ({fields});
          log false; writeFields false; writeControl timeStep; writeInterval {SAMPLE_INTERVAL}; }}""")
    if near_wall:
        objects.append(f"""
        wallYPlus {{ type yPlus; libs (fieldFunctionObjects); region {fluid};
            executeControl writeTime; writeControl writeTime; log false; }}""")
    far = () if has_ports else ("farfield",)
    objects.append(f"""
        wallHeatFlux {{ type wallHeatFlux; libs (fieldFunctionObjects); region {fluid}; qr none;
          patches ({" ".join((*wet, *far))}); log false; executeControl timeStep; executeInterval 1;
          writeControl writeTime; }}
        stopWhenReady {{ type abort; libs (utilityFunctionObjects); file "<case>/thego-steady-stop"; action writeNow; }}
    """)
    for group, selected in (("wet", wet), ("far", far)):
        if not selected:
            continue
        for key, name in (("Heat", "wallHeatFlux"), ("Radiation", "qr")):
            if key == "Radiation" and not radiation:
                continue
            objects.append(f"""
        {group}{key} {{ type surfaceFieldValue; libs (fieldFunctionObjects); region {fluid};
          regionType patch; names ({" ".join(selected)}); operation areaIntegrate; fields ({name});
          log false; writeFields false; writeControl timeStep; writeInterval {SAMPLE_INTERVAL}; }}
        """)
    for i, wall_patches in enumerate(circuits, 2):
        for port in ("inlet", "outlet"):
            for suffix, operation, field in (("mass","sum","phi"),("bulk","weightedAverage","T"),("pressure","areaAverage","p")):
                weight = "weightField phi;" if suffix == "bulk" else ""
                objects.append(f"""
                c{i}_{port}_{suffix} {{ type surfaceFieldValue; libs (fieldFunctionObjects); region coolant{i};
                    regionType patch; name {port}; operation {operation}; {weight} fields ({field});
                    log false; writeFields false; writeControl timeStep; writeInterval {SAMPLE_INTERVAL}; }}""")
        objects.append(f"""
        c{i}_flux {{ type wallHeatFlux; libs (fieldFunctionObjects); region coolant{i}; qr none;
            patches ({" ".join(wall_patches)}); log false; executeControl timeStep; executeInterval 1;
            writeControl writeTime; }}
        c{i}_wetHeat {{ type surfaceFieldValue; libs (fieldFunctionObjects); region coolant{i};
          regionType patch; names ({" ".join(wall_patches)}); operation areaIntegrate; fields (wallHeatFlux);
          log false; writeFields false; writeControl timeStep; writeInterval {SAMPLE_INTERVAL}; }}""")
    store(root, "system/controlDict", f"""
application chtMultiRegionSimpleFoam; startFrom startTime; startTime {start}; stopAt endTime; endTime {end};
deltaT 1; writeControl timeStep; writeInterval {WRITE_INTERVAL if end else 1}; purgeWrite 2;
writeFormat ascii; writePrecision 17; writeCompression off; timeFormat general; timePrecision 10;
runTimeModifiable false;
functions {{ {"".join(objects) if monitors else ""} }}
""")


def set_solid(root, name, spec, tin, cp, *, fluid="coolant", forced=True, radiation=False,
              source_h_relaxation=1.0):
    if not 0 < source_h_relaxation <= 1:
        raise ValueError("Heat-source relaxation must be in (0, 1].")
    factor = float(source_h_relaxation) if spec["power_W"] > 0 else 1.0
    base = f"constant/{name}"
    boundary = patches(root / base / "polyMesh/boundary")
    solid(root, name, boundary, spec, {"ambient_K": tin, "radiation": radiation}, fluid, None)
    thermo = root / base / "thermophysicalProperties"
    thermo.write_text(re.sub(r"\bCp\s+[^;]+;", f"Cp {cp};", thermo.read_text()))
    text = (root / f"0/{name}/T").read_text()
    if forced:
        (root / f"0/{name}/T").write_text(text.replace("useImplicit false;", "useImplicit true;"))
    schemes = ORTHO if fluid == "coolant" else ORTHO.replace(
        "Gauss linear limited 0.25", "Gauss harmonic limited 0.25")
    store(root, f"system/{name}/fvSchemes", schemes)
    store(root, f"system/{name}/fvSolution", """
solvers { "(h|hFinal)" { solver PCG; preconditioner DIC; tolerance 1e-12; relTol 0.01; } }
SIMPLE { nNonOrthogonalCorrectors 0; }
""" + (f"relaxationFactors {{ equations {{ h {factor}; }} }}" if fluid == "coolant" else ""))


def set_fluid(root, spec, port_area, fluid="coolant"):
    boundary = patches(root / f"constant/{fluid}/polyMesh/boundary")
    wet = [name for name, attrs in boundary.items() if "sampleRegion" in attrs]
    wall = [name for name in boundary if name not in ("inlet", "outlet")]
    rho, cp, k, mu, tin = (spec[key] for key in ("density_kg_m3", "cp_J_kgK", "k_W_mK", "viscosity_Pa_s", "inlet_K"))
    pa = PRESSURE + spec["outlet_gauge_Pa"]
    turbulent = spec["regime"] != "laminar"
    epsilon = spec["regime"] == "kEpsilon"
    store(root, f"constant/{fluid}/thermophysicalProperties", thermo_text(spec) if spec.get("coolant_models") else f"""
thermoType {{ type heRhoThermo; mixture pureMixture; transport const; thermo hConst;
             equationOfState rhoConst; specie specie; energy sensibleEnthalpy; }}
mixture {{ specie {{ molWeight 62; }} equationOfState {{ rho {rho}; }}
           thermodynamics {{ Cp {cp}; Hf 0; }} transport {{ mu {mu}; Pr {mu * cp / k}; }} }}
""")
    store(root, f"constant/{fluid}/turbulenceProperties", """simulationType RAS;
RAS { RASModel kOmegaSST; turbulence on; printCoeffs off; }""".replace("kOmegaSST", "kEpsilon" if epsilon else "kOmegaSST") if turbulent else "simulationType laminar;")
    store(root, f"constant/{fluid}/radiationProperties", "radiationModel none;")
    store(root, "constant/g", "dimensions [0 1 -2 0 0 0 0]; value (0 0 0);", "uniformDimensionedVectorField")
    ddt = ORTHO.replace("gradSchemes { default leastSquares; }",
                        "gradSchemes { default leastSquares; grad(U) cellLimited leastSquares 1; grad(h) cellLimited leastSquares 1; }")
    store(root, f"system/{fluid}/fvSchemes", ddt.replace("divSchemes { default none; }", """
divSchemes
{
    default none;
    div(phi,U) bounded Gauss upwind;
    div(phi,h) bounded Gauss upwind;
    div(phi,K) bounded Gauss linear;
    div(phi,Ekp) bounded Gauss linear;
    div(((rho*nuEff)*dev2(T(grad(U))))) Gauss linear;
    div(phi,k) bounded Gauss upwind;
    div(phi,omega) bounded Gauss upwind;
    div(phi,epsilon) bounded Gauss upwind;
}
wallDist { method meshWave; }
"""))
    store(root, f"system/{fluid}/fvSolution", f"""
solvers {{
  p_rgh {{ solver GAMG; smoother GaussSeidel; tolerance 1e-9; relTol 0.0001; }}
  h {{ {MATRIX_H} }}
  "(U|k|omega|epsilon)" {{ solver PBiCGStab; preconditioner DILU; tolerance 1e-10; relTol 0.01; }}
}}
SIMPLE {{ momentumPredictor yes; nNonOrthogonalCorrectors 1; pRefCell 0; pRefValue {pa};
         rhoMin {0.9 * rho}; rhoMax {1.1 * rho}; }}
relaxationFactors {{ fields {{ rho 1; p_rgh 0.2; }} equations {{ U 0.4; h 1.0; k 0.7; omega 0.7; epsilon 0.7; }} }}
""")
    flow = spec["flow_L_min"] / 60000
    zero = "type calculated; value uniform 0;"
    body_T = {name: "type zeroGradient;" for name in wall}
    body_T.update({name: "type compressible::turbulentTemperatureRadCoupledMixed; useImplicit true; "
                   "Tnbr T; kappaMethod fluidThermo; value $internalField;" for name in wet})
    body_T.update(inlet=f"type fixedValue; value uniform {tin};",
                  outlet=f"type inletOutlet; inletValue uniform {tin}; value uniform {tin};")
    field(root, fluid, "T", "[0 0 0 1 0 0 0]", tin, body_T)
    field(root, fluid, "U", "[0 1 -1 0 0 0 0]", "(0 0 0)", {
        **dict.fromkeys(wall, "type noSlip;"),
        "inlet": f"type flowRateInletVelocity; volumetricFlowRate {flow}; value uniform (0 0 0);",
        "outlet": "type inletOutlet; inletValue uniform (0 0 0); value uniform (0 0 0);",
    }, "volVectorField")
    prgh = "type fixedFluxPressure; value $internalField;"
    field(root, fluid, "p_rgh", "[1 -1 -2 0 0 0 0]", pa,
          {**dict.fromkeys(boundary, prgh), "outlet": f"type prghPressure; p uniform {pa}; value $internalField;"})
    field(root, fluid, "p", "[1 -1 -2 0 0 0 0]", pa,
          dict.fromkeys(boundary, "type calculated; value $internalField;"))
    if turbulent:
        velocity = flow / port_area
        tke = 1.5 * (spec["turbulence_intensity"] * velocity)**2
        length = 0.07 * np.sqrt(4 * port_area / np.pi)
        omega = np.sqrt(tke) / (0.09**0.25 * length)
        def outlet(value):
            return f"type inletOutlet; inletValue uniform {value}; value uniform {value};"
        field(root, fluid, "k", "[0 2 -2 0 0 0 0]", tke, {
            **dict.fromkeys(wall, "type kqRWallFunction; value $internalField;"),
            "inlet": f"type turbulentIntensityKineticEnergyInlet; intensity {spec['turbulence_intensity']}; value uniform {tke};",
            "outlet": outlet(tke),
        })
        if epsilon:
            eps = 0.09**0.75 * tke**1.5 / length
            field(root, fluid, "epsilon", "[0 2 -3 0 0 0 0]", eps, {
                **dict.fromkeys(wall, "type epsilonWallFunction; value $internalField;"),
                "inlet": f"type fixedValue; value uniform {eps};", "outlet": outlet(eps),
            })
        else:
            field(root, fluid, "omega", "[0 0 -1 0 0 0 0]", omega, {
                **dict.fromkeys(wall, "type omegaWallFunction; value $internalField;"),
                "inlet": f"type turbulentMixingLengthFrequencyInlet; mixingLength {length}; k k; value uniform {omega};",
                "outlet": outlet(omega),
            })
        field(root, fluid, "nut", "[0 2 -1 0 0 0 0]", 0, {
            **dict.fromkeys(wall, "type nutkWallFunction; value uniform 0;"), "inlet": zero, "outlet": zero,
        })
        field(root, fluid, "alphat", "[1 -1 -1 0 0 0 0]", 0, {
            **dict.fromkeys(wall, "type compressible::alphatJayatillekeWallFunction; Prt 0.85; value uniform 0;"),
            "inlet": zero, "outlet": zero,
        })
    return wet


def mapped_fields(root, stamp, name, conductivity, cp):
    folder = root / f"constant/{name}"
    boundary = patches(folder / "polyMesh/boundary")
    owners = mesh_list(folder / "polyMesh/owner", np.int64).ravel()
    thermo = folder / "thermophysicalProperties"
    text, changes = re.subn(r"\bkappa\s+[^;]+;", "kappa 1;", thermo.read_text())
    if changes != 1 or not np.isfinite(conductivity).all() or np.any(conductivity <= 0):
        raise ValueError(f"{name}: invalid conductivity writeback.")
    thermo.write_text(text)
    temperature = root / f"{stamp}/{name}/T"
    raw = temperature.read_text()
    raw, changes = re.subn(r"\bkappaMethod\s+solidThermo\s*;", "kappaMethod lookup;\n        kappa betavSolid;\n        alpha designAlpha;", raw)
    if changes != sum("sampleRegion" in patch for patch in boundary.values()):
        raise ValueError(f"{name}: coupled patch writeback did not cover all interfaces.")
    temperature.write_text(raw)
    for key, dims, data in (("betavSolid", "[0 0 0 0 0 0 0]", conductivity),
                            ("designAlpha", "[1 -1 -1 0 0 0 0]", conductivity / cp)):
        blocks = []
        for patch, attrs in boundary.items():
            begin, count = int(attrs["startFace"]), int(attrs["nFaces"])
            values = scalar_list(data[owners[begin:begin+count]])
            blocks.append(f"{patch} {{ type fixedValue; value {values}; }}")
        store(root, f"{stamp}/{name}/{key}",
              f"dimensions {dims};\ninternalField {scalar_list(data)};\nboundaryField {{ {' '.join(blocks)} }}",
              "volScalarField")
