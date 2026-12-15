"""Generate one OpenCASCADE conformal tetrahedral grid from the imported STEP."""
import json
import math
from pathlib import Path
import sys

import gmsh

from optimizer.cad_worker import conforming_volumes, volume_ids
from .liquid_input import LiquidInput
from .operating_input import AirInput, fluid_region
from .shared_mesh import extract_gmsh, require


def local_size(sizing, tags, size):
    boundary = gmsh.model.getBoundary([(3, t) for t in tags], combined=False, oriented=False)
    curves = sorted({t for d, t in gmsh.model.getBoundary(boundary, combined=False, oriented=False) if d == 1})
    base = sizing.add("MathEval")
    sizing.setString(base, "F", str(size))
    restricted = sizing.add("Restrict")
    sizing.setNumber(restricted, "InField", base)
    for name, values in (("VolumesList", tags), ("SurfacesList", sorted({t for d, t in boundary})),
                         ("CurvesList", curves)):
        sizing.setNumbers(restricted, name, values)
    return restricted, curves


def add_air(box, tags):
    lo, hi = box.lo_mm, box.hi_mm
    room = gmsh.model.occ.addBox(*lo, *(b-a for a, b in zip(lo, hi)))
    result, _ = gmsh.model.occ.cut([(3, room)], [(3, tag) for tag in tags], removeTool=False)
    air = [tag for dim, tag in result if dim == 3]
    require(len(air) == 1, "The generated fluid domain must have one connected volume.")
    gmsh.model.occ.synchronize()
    return air[0]


def exterior_groups(spec, fluid_tags, air, suffix=""):
    candidates = gmsh.model.getBoundary([(3, t) for t in fluid_tags], combined=True, oriented=False)
    exterior = [face for _, face in candidates
                if set(gmsh.model.getAdjacencies(2, face)[0]).issubset(fluid_tags)]
    selected = set()
    if spec.inlet:
        if getattr(spec, "channel_box", None) and len(exterior) != 2:
            raise ValueError("Extracted channel needs exactly two open ends.")
        for label, port in (("inlet", spec.inlet), ("outlet", spec.outlet)):
            matches = []
            for face in exterior:
                center = gmsh.model.occ.getCenterOfMass(2, face)
                area = gmsh.model.occ.getMass(2, face)
                if math.dist(center, port.center_mm) <= 0.03 and (port.area_mm2 is None or
                        math.isclose(area, port.area_mm2, rel_tol=0.005, abs_tol=0.02)):
                    matches.append(face)
            require(len(matches) == 1 and matches[0] not in selected,
                    f"{label}: the operating-file coordinates must identify one exterior flow face.")
            selected.add(matches[0])
            gmsh.model.addPhysicalGroup(2, matches, name=label+suffix)
    walls = sorted(set(exterior) - selected)
    if air and walls:
        gmsh.model.addPhysicalGroup(2, walls, name="farfield")
    if air and not selected:
        require(walls, "The natural-convection enclosure needs an exterior thermal boundary.")


def generate(source, study):
    data = json.loads((study / "operating.json").read_text())
    liquid = data["mode"] == "liquid"
    spec = (LiquidInput if liquid else AirInput).model_validate(data)
    fluid = fluid_region(data)
    regions = json.loads((study / "regions.json").read_text())
    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        gmsh.option.setNumber("General.Verbosity", 3)
        gmsh.option.setNumber("General.NumThreads", 2)
        gmsh.model.add("thego-cht")
        tags = volume_ids(gmsh, source)
        names = {tag: gmsh.model.getEntityName(3, tag).split("/")[-1] or f"Solid {tag}" for tag in tags}
        box = spec.channel_box if liquid else spec.enclosure
        if box:
            tags.append(add_air(box, tags))
            names[tags[-1]] = regions[fluid]["name"]
        by_name = dict(zip(names.values(), conforming_volumes(gmsh, tags), strict=True))
        mesh = spec.mesh
        sizing = gmsh.model.mesh.field
        refinements = []
        for region, body in regions.items():
            tag = body["physical"]
            require(body["name"] in by_name, "STEP body identity changed between inspection and meshing.")
            volumes = by_name[body["name"]]
            gmsh.model.addPhysicalGroup(3, volumes, tag, region)
            role = "fluid" if region == fluid or region.startswith("coolant") else spec.solids[body["name"]].role
            thin = role in ("chip", "tim1") or "DBC" in body["name"]
            if role == "fluid" or thin:
                field, curves = local_size(sizing, volumes, mesh.fluid_mm if role == "fluid" else mesh.thin_mm)
                refinements.append(field)
                if thin:
                    for curve in curves:
                        box = gmsh.model.getBoundingBox(1, curve)
                        spans = sorted(box[i + 3] - box[i] for i in range(3))
                        if spans[1] < 1e-4 and 0.07 < spans[2] < 0.7:
                            gmsh.model.mesh.setTransfiniteCurve(curve, 3)
        exterior_groups(spec, by_name[regions[fluid]["name"]], not liquid)
        if liquid:
            for i, loop in enumerate(spec.circuits, 2):
                exterior_groups(loop, by_name[loop.fluid_body], False, str(i))
        if mesh.gap_lo_mm:
            gap = sizing.add("Box")
            for i, axis in enumerate("XYZ"):
                sizing.setNumber(gap, axis + "Min", mesh.gap_lo_mm[i])
                sizing.setNumber(gap, axis + "Max", mesh.gap_hi_mm[i])
            for field, value in (("VIn", mesh.gap_mm), ("VOut", mesh.max_mm), ("Thickness", 0.75)):
                sizing.setNumber(gap, field, value)
            refinements.append(gap)
        background = sizing.add("Min")
        sizing.setNumbers(background, "FieldsList", refinements)
        sizing.setAsBackgroundMesh(background)
        for option, value in (
            ("MeshSizeExtendFromBoundary", 0), ("MeshSizeFromPoints", 0), ("MeshSizeFromCurvature", 0),
            ("MinimumCirclePoints", 16), ("MeshSizeMax", mesh.max_mm), ("MeshSizeMin", mesh.min_mm),
            ("Algorithm3D", 1), ("Optimize", 1), ("MshFileVersion", 2.2), ("Binary", 0), ("ElementOrder", 1),
        ):
            gmsh.option.setNumber("Mesh." + option, value)
        if mesh.family != "tet":
            from .block_grid import structure
            structure(gmsh.model, mesh)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(study / "mesh-mm.msh"))
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    if sys.argv[1] == "--inventory":
        extract_gmsh(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        generate(Path(sys.argv[1]), Path(sys.argv[2]))
