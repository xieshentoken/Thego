"""Export the saved STEP conduction model for stock OpenCFD OpenFOAM v2512."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .cad_setup import DIRECTIONAL_K
from .config import ConfigError
from .exterior import exterior_bc
from .geometry import PATCH_EXTERIOR
from .openfoam_io import (
    DIMLESS, DIM_TEMPERATURE, FOAM_HEADER, foam_file, write_vol_scalar_field,
)

# Convert the physical coefficients to the laplacianFoam scalar equation. The
# same constant divides both k and q, so it cancels from the steady equation.
CAPACITY_SCALE = 1e6  # J/(m^3 K)


def _mesh_faces(inner):
    """Keep CAD cell numbering; order internal faces in OpenFOAM upper-triangular order."""
    owner, neighbour = np.sort(inner.contacts, axis=1).T
    order = np.lexsort((neighbour, owner))
    owner, neighbour = owner[order], neighbour[order]
    a, b = inner.cells[owner], inner.cells[neighbour]
    shared = (a[:, :, None] == b[:, None, :]).any(axis=2)
    oriented = a[shared].reshape(-1, 3)
    xyz = inner.points[oriented]
    opposite = inner.points[a[~shared]]
    reversed_faces = np.einsum(
        "ij,ij->i", np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), opposite - xyz[:, 0],
    ) > 0
    oriented[reversed_faces] = oriented[reversed_faces][:, ::-1]
    return oriented, owner, neighbour


def _ambient_boundary(inner):
    """Reconstruct face data using the same selection and interpolation as CadBackend."""
    if inner.coolant:
        wet = {tuple(face) for face in np.sort(inner.mesh.wet_faces, axis=1)}
        selected = np.array([tuple(face) in wet for face in np.sort(inner.faces, axis=1)])
    else:
        selected = inner.heatsink[inner.owners]
    faces = inner.faces[selected]
    xyz = inner.points[faces]
    cross = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
    double_area = np.linalg.norm(cross, axis=1)
    normal = cross / double_area[:, None]
    centre = xyz.mean(axis=1)
    h, tref, _ = exterior_bc(inner.cfg, None, centre, normal, np.full(len(centre), PATCH_EXTERIOR))
    if not (
        np.allclose(inner.accumulate(faces, double_area * h / 6), inner.h, rtol=1e-12, atol=1e-14)
        and np.allclose(inner.accumulate(faces, double_area * h * tref / 6), inner.ht, rtol=1e-12, atol=1e-14)
    ):
        raise ConfigError("OpenFOAM boundary data differ from the saved conduction model.")
    distance = np.einsum("ij,ij->i", normal, centre - inner.centre[inner.owners[selected]])
    if (distance <= 0).any() or not np.all(np.isfinite(tref) & (tref > 0)):
        raise ConfigError("OpenFOAM needs positive wall distances and reference temperatures.")
    return selected, h, tref, double_area / 2, distance


def _list_file(path, cls, rows, count=None):
    with path.open("w", encoding="ascii") as output:
        output.write(FOAM_HEADER.format(cls=cls, obj=path.name))
        output.write(f"{len(rows) if count is None else count}\n(\n")
        output.writelines(row + "\n" for row in rows)
        output.write(")\n")


def _cell_zones(path, inner):
    zones = {f"solid{tag}": np.flatnonzero(inner.mesh.entity == tag) for tag in np.unique(inner.mesh.entity)}
    zones["chipCells"] = inner.chip
    zones["designCells"] = inner.hs
    rows = [
        f"{name}\n{{\n    type cellZone;\n    cellLabels List<label> {len(ids)}\n    (\n"
        + "\n".join(map(str, ids)) + "\n    );\n}"
        for name, ids in zones.items()
    ]
    _list_file(path, "regIOobject", rows)


def _write_mesh(target, inner, selected, cooling_patch):
    internal, owner, neighbour = _mesh_faces(inner)
    mesh = target / "constant" / "polyMesh"
    mesh.mkdir(parents=True, exist_ok=True)
    boundary_order = np.r_[np.flatnonzero(selected), np.flatnonzero(~selected)]
    faces = np.concatenate([internal, inner.faces[boundary_order]])
    all_owners = np.r_[owner, inner.owners[boundary_order]]
    points = (f"({x:.17g} {y:.17g} {z:.17g})" for x, y, z in inner.points)
    _list_file(mesh / "points", "vectorField", points, len(inner.points))
    _list_file(mesh / "faces", "faceList", (f"3({a} {b} {c})" for a, b, c in faces), len(faces))
    _list_file(mesh / "owner", "labelList", map(str, all_owners), len(all_owners))
    _list_file(mesh / "neighbour", "labelList", map(str, neighbour), len(neighbour))
    patches = {cooling_patch: int(selected.sum())}
    if (~selected).any():
        patches["insulated"] = int((~selected).sum())
    first = len(internal)
    entries = []
    for name, count in patches.items():
        entries.append(f"{name}\n{{\n    type wall;\n    nFaces {count};\n    startFace {first};\n}}")
        first += count
    _list_file(mesh / "boundary", "polyBoundaryMesh", entries)
    _cell_zones(mesh / "cellZones", inner)
    return patches


def _write_fields(target, design, inner, patches, cooling_patch, selected, h, tref, distance):
    kappa = np.asarray(design.fields["kappa"], dtype=float)
    if kappa.shape != (inner.n_cells,) or not np.all(np.isfinite(kappa) & (kappa > 0)):
        raise ConfigError("OpenFOAM requires one positive finite conductivity per solid cell.")
    basic = {name: {"type": "zeroGradient"} for name in patches}
    tf = {**basic, cooling_patch: {
        "type": "mixed",
        "refValue": tref,
        "refGradient": 0,
        "valueFraction": h / (h + kappa[inner.owners[selected]] / distance),
        "value": tref,
    }}
    fields = {
        "T": (DIM_TEMPERATURE, float(inner.cfg.T_amb), tf),
        "DT": ("[0 2 -1 0 0 0 0]", kappa / CAPACITY_SCALE, basic),
        "kappa": ("[1 1 -3 -1 0 0 0]", kappa, basic),
        "qVol": ("[1 -1 -3 0 0 0 0]", inner.q, basic),
        "rho": ("[1 -3 0 0 0 0 0]", design.fields["rho"], basic),
        "Cp": ("[0 2 -2 -1 0 0 0]", design.fields["cp"], basic),
        "ctePpm": (DIMLESS, design.fields["cte_ppm"], basic),
        "diamondVolumeFraction": (DIMLESS, design.cell_v, basic),
        "cadSolidId": (DIMLESS, inner.mesh.entity, basic),
        "femCellT": (DIM_TEMPERATURE, design.fields["T"], basic),
        "hExt": ("[1 0 -3 -1 0 0 0]", 0, {**basic, cooling_patch: {"type": "fixedValue", "value": h}}),
        "TrefExt": (DIM_TEMPERATURE, float(inner.cfg.T_amb), {
            **basic, cooling_patch: {"type": "fixedValue", "value": tref},
        }),
    }
    for name, (dims, values, conditions) in fields.items():
        values = np.asarray(values)
        if values.shape not in ((), (inner.n_cells,)) or not np.isfinite(values).all():
            raise ConfigError(f"OpenFOAM field {name} has invalid cell data.")
        write_vol_scalar_field(target / "0" / name, name, dims, values, conditions)


def _write_dicts(target, cooling_patch):
    dictionaries = {
        "constant/fvOptions": """heatSource
{
    type scalarSemiImplicitSource;
    selectionMode all;
    volumeMode specific;
    sources
    {
        T
        {
            explicit
            {
                type exprField;
                expression \"qVol / @CAPACITY_SCALE@\";
            }
            implicit 0;
        }
    }
}
""",
        "system/fvSchemes": """ddtSchemes { default steadyState; }
gradSchemes { default leastSquares; }
divSchemes { default none; }
laplacianSchemes { default Gauss harmonic uncorrected; }
interpolationSchemes { default linear; }
snGradSchemes { default uncorrected; }
""",
        "system/fvSolution": """solvers
{
    T
    {
        solver PCG;
        preconditioner DIC;
        tolerance 1e-11;
        relTol 0;
        maxIter 4000;
    }
}
SIMPLE
{
    nNonOrthogonalCorrectors 0;
    residualControl { T 1e-8; }
}
""",
        "system/controlDict": f"""application laplacianFoam;
startFrom startTime;
startTime 0;
stopAt endTime;
endTime 5;
deltaT 1;
writeControl timeStep;
writeInterval 1;
purgeWrite 1;
writeFormat ascii;
writePrecision 12;
writeCompression off;
runTimeModifiable false;
functions
{{
    readThermalData
    {{
        type readFields;
        libs (fieldFunctionObjects);
        fields (qVol);
    }}
    chipPeak
    {{
        type volFieldValue;
        libs (fieldFunctionObjects);
        regionType cellZone;
        name chipCells;
        operation max;
        fields (T);
        writeFields false;
        writeControl writeTime;
    }}
    appliedHeat
    {{
        type volFieldValue;
        libs (fieldFunctionObjects);
        regionType all;
        operation volIntegrate;
        fields (qVol);
        writeFields false;
        writeControl writeTime;
    }}
}}
""",
        "system/heatBalance": f"""functions
{{
    wallHeat
    {{
        type surfaceFieldValue;
        libs (fieldFunctionObjects);
        regionType patch;
        name {cooling_patch};
        operation areaNormalIntegrate;
        fields (flux);
        writeFields false;
    }}
}}
""",
    }
    for name, body in dictionaries.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = body.replace("@CAPACITY_SCALE@", f"{CAPACITY_SCALE:g}")
        path.write_text(foam_file("dictionary", path.name, body), encoding="ascii")


ALLRUN = r"""#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
export LC_ALL=C
for utility in laplacianFoam checkMesh postProcess; do
    command -v "$utility" >/dev/null || {
        echo 'Load the OpenCFD OpenFOAM v2512 environment before running this case.' >&2
        exit 1
    }
done
rm -f thermal-check.tsv
checkMesh > log.checkMesh 2>&1 || { cat log.checkMesh >&2; exit 1; }
grep -q '^Mesh OK\.$' log.checkMesh || { tail -n 30 log.checkMesh >&2; exit 1; }
laplacianFoam > log.laplacianFoam 2>&1 || { tail -n 50 log.laplacianFoam >&2; exit 1; }
iteration=$(awk '/^SIMPLE solution converged in [0-9]+ iterations$/ { print $5 }' log.laplacianFoam)
if [ -z "$iteration" ] || [ ! -s "$iteration/T" ] || [ ! -s "$iteration/flux" ]; then
    echo 'Steady convergence or its written fields could not be verified. See log.laplacianFoam.' >&2
    exit 1
fi
postProcess -dict system/heatBalance -fields '(flux)' -time "$iteration" > log.heatBalance 2>&1 ||
    { tail -n 40 log.heatBalance >&2; exit 1; }

peak=$(awk '/max\(chipCells\) of T =/ { value=$NF } END { print value }' log.laplacianFoam)
input=$(awk '/volIntegrate\(region0\) of qVol =/ { value=$NF } END { print value }' log.laplacianFoam)
flux=$(awk '/areaNormalIntegrate\([[:alnum:]]+\) of flux =/ { value=$NF } END { print value }' log.heatBalance)
report=$(awk -v iteration="$iteration" -v peak="$peak" -v input="$input" -v flux="$flux" '
    function abs(x) { return x < 0 ? -x : x }
    function numeric(x) { return x ~ /^[-+]?[0-9]+([.][0-9]*)?([eE][-+]?[0-9]+)?$/ }
    BEGIN {
        if (!numeric(peak) || peak <= 0 || !numeric(input) || !numeric(flux)) exit 1
        output = -@CAPACITY_SCALE@ * flux
        error = abs(input - output)
        limit = 1e-6 + 1e-5 * abs(input)
        printf "iteration\tchip_cell_peak_K\theat_input_W\twall_heat_out_W\theat_balance_error_W\n"
        printf "%s\t%.12g\t%.12g\t%.12g\t%.12g\n", iteration, peak, input, output, error
        if (error > limit) exit 1
    }
') || {
    [ -z "$report" ] || printf '%s\n' "$report" >&2
    echo 'Could not verify the solid heat balance. See log.heatBalance and log.laplacianFoam.' >&2
    exit 1
}
printf '%s\n' "$report" > thermal-check.tsv
cat thermal-check.tsv
"""


README = """# OpenFOAM solid thermal case

Load the OpenCFD OpenFOAM v2512 environment and run `./Allrun` from this
directory. The runner checks the mesh, solves the steady temperature field with
`laplacianFoam` and integrates the solved heat flux. The case uses the standard
OpenFOAM utilities, their bundled function objects and POSIX shell utilities.

`thermal-check.tsv` reports the converged iteration, hottest chip cell in K,
integrated heat source and outward cooling-wall heat in W. The acceptance
tolerance for the heat balance is 0.000001 W plus 0.001% of the input power.
Temperature and flux fields reside in the numbered OpenFOAM output directory.

The solid mesh retains the original tetrahedra and conformal material interfaces.
The cooling wall has the archived facewise h and reference temperature, with
zero normal heat flux on the remaining outer surfaces. This is a steady solid
conduction calculation with a prescribed convection boundary. The cooling fluid
is represented by the archived convection boundary data.

`0/kappa` contains the conductivity in W/(m K) and `0/qVol` contains the
volumetric source in W/m³. For the steady scalar equation, the same constant
volumetric heat capacity scales the conductivity and source. The solver reads
the resulting diffusivity from `0/DT`. Material interfaces are internal faces
with harmonic interpolation and an uncorrected normal gradient. `0/femCellT`
records the saved FEM's tetrahedron-averaged temperatures for comparison. The
native OpenFOAM peak uses cell-centred values. The saved FEM peak used in
optimization uses chip node values.
"""


def write_openfoam(target: Path, design) -> dict:
    """Export one of the physical designs as an independently runnable steady FVM case."""
    inner = design.backend.inner
    if inner.cfg.transient or inner.radiation.any() or inner.kappa_T_dependent:
        raise ConfigError("OpenFOAM export supports steady temperature-independent conduction without radiation.")
    for part in inner.cfg["cad"]["parts"].values():
        if set(DIRECTIONAL_K) & part.get("material", {}).keys():
            raise ConfigError("OpenFOAM export requires isotropic solid conductivity.")
    selected, h, tref, area, distance = _ambient_boundary(inner)
    cooling_patch = "wetWall" if inner.coolant else "cooledWall"
    patches = _write_mesh(target, inner, selected, cooling_patch)
    _write_fields(target, design, inner, patches, cooling_patch, selected, h, tref, distance)
    _write_dicts(target, cooling_patch)
    run = target / "Allrun"
    run.write_text(ALLRUN.replace("@CAPACITY_SCALE@", f"{CAPACITY_SCALE:g}"), encoding="ascii")
    run.chmod(0o755)
    (target / "README.md").write_text(README, encoding="utf-8")
    return {
        "distribution": "OpenCFD OpenFOAM v2512",
        "application": "laplacianFoam",
        "physics": "steady_solid_conduction_with_prescribed_robin_wall",
        "laplacian_scheme": "Gauss harmonic uncorrected",
        "fluid_solved": False,
        "cell_count": inner.n_cells,
        "material_interface_face_count": len(inner.interfaces),
        "boundary_patches": patches,
        "cooling_area_m2": float(area.sum()),
        "heat_input_W": float(inner.q @ inner.V),
        "reference_fem_chip_nodal_peak_K": float(design.metrics["T_max_K"]),
        "reference_fem_chip_cell_peak_K": float(np.max(np.asarray(design.fields["T"])[inner.chip])),
    }
