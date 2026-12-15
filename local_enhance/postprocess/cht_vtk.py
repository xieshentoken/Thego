"""Prepare and slice an existing OpenFOAM CHT snapshot with ParaView's Python."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import tempfile

import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy


FIELDS = ("T", "speed")
AIR_FIELDS = (*FIELDS, "p")
CHECKPOINT_LABELS = {"baseline": "OpenFOAM baseline", "verify-problem1": "Problem 1 · OpenFOAM verification",
                     "verify-problem2": "Problem 2 · OpenFOAM verification"}
AXES = {"xy": (0, 1, 2), "xz": (0, 2, 1), "yz": (1, 2, 0)}
STREAM_TERMINAL_SPEED = 1e-5


def json_gzip(path, value):
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=4) as out:
        json.dump(value, out, separators=(",", ":"), allow_nan=False)


def bounds_mm(data):
    box = np.asarray(data.GetBounds()).reshape((3, 2)) * 1e3
    return {"lo": box[:, 0].round(6).tolist(), "hi": box[:, 1].round(6).tolist()}


def triangles(poly):
    filt = vtk.vtkTriangleFilter()
    filt.PassVertsOff()
    filt.PassLinesOff()
    filt.SetInputData(poly)
    filt.Update()
    return filt.GetOutput()


def point_fields(mesh):
    convert = vtk.vtkCellDataToPointData()
    convert.SetInputData(mesh)
    convert.Update()
    return convert.GetOutput()


def values(data, field):
    array = data.GetArray("U" if field == "speed" else field)
    if array is None:
        raise ValueError(f"Missing field {field}")
    nums = vtk_to_numpy(array)
    return np.linalg.norm(nums, axis=1) if field == "speed" else nums


def surface_product(grid, fields):
    # The archive and sections preserve cell values. Surfaces use within-region point averages.
    geometry = vtk.vtkDataSetSurfaceFilter()
    geometry.SetInputData(grid)
    geometry.Update()
    surface = triangles(geometry.GetOutput())
    averaged = point_fields(surface)
    count = averaged.GetNumberOfPolys()
    if count > 45000:
        decimate = vtk.vtkQuadricDecimation()
        decimate.SetInputData(averaged)
        decimate.SetTargetReduction(1 - 45000 / count)
        decimate.MapPointDataOn()
        decimate.Update()
        averaged = decimate.GetOutput()
    connectivity = vtk_to_numpy(averaged.GetPolys().GetConnectivityArray()).reshape((-1, 3))
    return {
        "points": (vtk_to_numpy(averaged.GetPoints().GetData()).astype(float) * 1e3).round(5).tolist(),
        "triangles": connectivity.tolist(),
        "fields": {field: values(averaged.GetPointData(), field).astype(float).round(5).tolist() for field in fields},
    }


def walk_blocks(root, parents=()):
    for i in range(root.GetNumberOfBlocks()):
        block = root.GetBlock(i)
        if block is None:
            continue
        name = root.GetMetaData(i).Get(root.NAME())
        keys = (*parents, name)
        if block.IsA("vtkMultiBlockDataSet"):
            yield from walk_blocks(block, keys)
        elif block.GetNumberOfCells():
            yield keys, block


def load_openfoam(path, step, role_names, *, natural_convection=False):
    from paraview import servermanager
    from paraview.simple import OpenFOAMReader

    reader = OpenFOAMReader(FileName=str(path))
    reader.CaseType = "Decomposed Case" if (path.parent / "processor0").is_dir() else "Reconstructed Case"
    reader.UpdatePipelineInformation()
    if step not in reader.TimestepValues:
        raise ValueError(f"Saved OpenFOAM step {step:g} was not found")
    available = set(reader.MeshRegions.Available)
    selected = {f"/{name}/internalMesh" for name in role_names}
    ports = set() if natural_convection else {f"/{name}/patch/{side}" for name in role_names for side in ("inlet", "outlet")}
    if not selected <= available:
        raise ValueError(f"Missing volume regions: {sorted(selected - available)}")
    reader.MeshRegions = sorted(selected | (ports & available))
    fields = ["T", "U", "p"] if "p" in reader.CellArrays.Available else ["T", "U"]
    if not set(fields) <= set(reader.CellArrays.Available):
        raise ValueError(f"Missing OpenFOAM fields: {sorted(set(fields) - set(reader.CellArrays.Available))}")
    reader.CellArrays = fields
    reader.Createcelltopointfiltereddata = 0
    reader.UpdatePipeline(step)
    return servermanager.Fetch(reader)


def port_vectors(patch):
    surface = triangles(patch)
    pts = vtk_to_numpy(surface.GetPoints().GetData()).astype(float)
    cells = vtk_to_numpy(surface.GetPolys().GetConnectivityArray()).reshape((-1, 3))
    vertices = pts[cells]
    weights = np.linalg.norm(np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0]), axis=1)
    centres = vertices.mean(axis=1)
    flow = vtk_to_numpy(surface.GetCellData().GetArray("U")).astype(float)
    direction = np.average(flow, axis=0, weights=weights)
    direction /= np.linalg.norm(direction)
    return centres, weights, direction


def streamline_points(grid, inlet=None, solid_bounds=None):
    if np.max(values(grid.GetCellData(), "speed")) <= STREAM_TERMINAL_SPEED:
        return {"lines": [], "audit": {"seeds": 0, "curves": 0, "checkedSegments": 0, "trimmedExits": 0,
                                       "reason": "below_integrator_speed", "minimumSpeed": STREAM_TERMINAL_SPEED}}
    locator = vtk.vtkStaticCellLocator()
    locator.SetDataSet(grid)
    locator.BuildLocator()
    seeds = vtk.vtkPoints()
    if inlet is None:
        # An open air enclosure has no prescribed inlet. Seed near and around the solids.
        lo, hi = solid_bounds
        span = hi - lo
        pad = np.maximum(span * 0.12, 0.003)
        axes = [np.linspace(a, b, n) for a, b, n in zip(lo - pad, hi + pad, (8, 5, 5))]
        for seed in np.array(np.meshgrid(*axes, indexing="ij")).reshape(3, -1).T:
            if locator.FindCell(seed) >= 0:
                seeds.InsertNextPoint(seed)
    else:
        centres, areas, direction = port_vectors(inlet)
        # Sample the inlet by face area and move the seed onto the fluid side of the patch.
        indices = np.searchsorted(areas.cumsum(), (np.arange(96) + 0.5) * areas.sum() / 96)
        for index in np.unique(indices):
            for offset in (5e-5, 1e-4, 2e-4):
                seed = centres[index] + offset * direction
                if locator.FindCell(seed) >= 0:
                    seeds.InsertNextPoint(seed)
                    break
    if not seeds.GetNumberOfPoints():
        raise ValueError("No streamline seeds were inside the fluid volume")
    source = vtk.vtkPolyData()
    source.SetPoints(seeds)
    tracer = vtk.vtkStreamTracer()
    tracer.SetInputData(point_fields(grid))
    tracer.SetSourceData(source)
    tracer.SetInputArrayToProcess(0, 0, 0, vtk.vtkDataObject.FIELD_ASSOCIATION_POINTS, "U")
    tracer.SetInterpolatorTypeToCellLocator()
    tracer.SetIntegratorTypeToRungeKutta45()
    tracer.SetIntegrationDirectionToForward()
    tracer.SetIntegrationStepUnit(vtk.vtkStreamTracer.CELL_LENGTH_UNIT)
    tracer.SetInitialIntegrationStep(0.35)
    tracer.SetMaximumIntegrationStep(0.6)
    tracer.SetMaximumPropagation(0.65 if inlet is not None else np.linalg.norm(np.ptp(np.asarray(grid.GetBounds()).reshape(3, 2), axis=1)))
    tracer.SetMaximumNumberOfSteps(6500)
    tracer.SetTerminalSpeed(STREAM_TERMINAL_SPEED)
    tracer.SetComputeVorticity(False)
    tracer.Update()
    lines = tracer.GetOutput()
    if not lines.GetNumberOfLines():
        raise ValueError("No streamlines were found in the saved velocity field")
    pts = vtk_to_numpy(lines.GetPoints().GetData()).astype(float)
    speed = values(lines.GetPointData(), "speed")
    indices = vtk_to_numpy(lines.GetLines().GetConnectivityArray())
    offsets = vtk_to_numpy(lines.GetLines().GetOffsetsArray())
    result = []
    rejected = 0
    tested = 0
    for a, b in zip(offsets[:-1], offsets[1:]):
        ids = indices[a:b]
        # Trim any numerical exit segment before serializing (walls and outlets).
        keep = 1
        for p, q in zip(pts[ids[:-1]], pts[ids[1:]]):
            tested += 1
            if locator.FindCell(q) < 0 or locator.FindCell((p + q) / 2) < 0:
                rejected += 1
                break
            keep += 1
        ids = ids[:keep]
        if len(ids) >= 3:
            result.append(np.c_[pts[ids] * 1e3, speed[ids]].round(5).tolist())
    if not result:
        raise ValueError("The saved velocity produced no streamlines inside the fluid mesh")
    return {
        "lines": result,
        "audit": {"seeds": seeds.GetNumberOfPoints(), "curves": len(result), "checkedSegments": tested,
                  "trimmedExits": rejected, "method": "VTK StreamTracer · RK45 · fluid-cell locator",
                  "seeding": "Near the solids" if inlet is None else "Inlet face area"},
    }


def export(args):
    roles = json.loads(args.regions.read_text())
    natural = getattr(args, "natural", getattr(args, "checkpoint", None) is not None)
    if args.fluid not in roles:
        raise ValueError("The fluid region must exist in the region map")
    data = load_openfoam(args.foam, args.step, roles, natural_convection=natural)
    args.output.mkdir()
    datasets = {}
    ports = {}
    for path, block in walk_blocks(data):
        region = path[0].removeprefix("Block 0_")
        if region not in roles:
            continue
        if path[-1] in ("inlet", "outlet") and region == args.fluid:
            ports[path[-1]] = block
        elif path[-1] == "internalMesh":
            datasets[region] = block
    if datasets.keys() != roles.keys() or (not natural and ports.keys() != {"inlet", "outlet"}):
        raise ValueError(f"Incomplete region mesh or patches. Missing regions: {sorted(roles.keys() - datasets.keys())}")

    details = []
    union_lo = np.full(3, np.inf)
    union_hi = -union_lo.copy()
    all_ranges = {}
    solid_bounds = []
    for region, mapping in sorted(roles.items(), key=lambda item: item[1]["physical"]):
        entity = mapping["physical"]
        grid = datasets[region]
        fluid_region = region == args.fluid or mapping.get("role") == "fluid"
        fields = (AIR_FIELDS if grid.GetCellData().GetArray("p") else FIELDS) if fluid_region else ("T",)
        ranges = {}
        for field in fields:
            arr = values(grid.GetCellData(), field)
            if not np.isfinite(arr).all() or arr.size != grid.GetNumberOfCells():
                raise ValueError(f"Invalid {region} {field} field")
            ranges[field] = [float(arr.min()), float(arr.max())]
            low, high = all_ranges.get(field, (np.inf, -np.inf))
            all_ranges[field] = [min(low, ranges[field][0]), max(high, ranges[field][1])]
        if not fluid_region:
            solid_bounds.append(np.asarray(grid.GetBounds()).reshape(3, 2))
        box = bounds_mm(grid)
        union_lo = np.minimum(union_lo, box["lo"])
        union_hi = np.maximum(union_hi, box["hi"])
        writer = vtk.vtkXMLUnstructuredGridWriter()
        writer.SetFileName(str(args.output / f"{entity}.vtu"))
        writer.SetInputData(grid)
        writer.SetDataModeToAppended()
        writer.SetCompressorTypeToZLib()
        if writer.Write() != 1:
            raise OSError(f"Could not archive region {region}")
        json_gzip(args.output / f"{entity}.surface.json.gz", surface_product(grid, fields))
        details.append({"entity": entity, "region": region, "name": mapping["name"],
                        **({"role": mapping["role"]} if "role" in mapping else {}),
                        "kind": "fluid" if fluid_region else "solid", "fields": list(fields),
                        "cells": grid.GetNumberOfCells(), "ranges": ranges, "bounds": box})
        print(f"Archived {region} · {grid.GetNumberOfCells():,} cells", flush=True)

    focus_lo = np.min(solid_bounds, axis=0)[:, 0]
    focus_hi = np.max(solid_bounds, axis=0)[:, 1]
    flow = streamline_points(datasets[args.fluid], ports.get("inlet"), (focus_lo, focus_hi))
    json_gzip(args.output / "flow.json.gz", flow)
    markers = []
    for port in ports:
        centres, weights, direction = port_vectors(ports[port])
        centre = np.average(centres, axis=0, weights=weights) * 1e3
        markers.append({"kind": port, "point": centre.round(5).tolist(), "direction": direction.tolist()})
    manifest = {
        "schema": 1, "label": args.label, "step": args.step, "cadSha256": args.cad_sha256,
        "fluidLabel": args.fluid_label, "solver": "OpenFOAM CHT", "units": {"geometry": "mm", "T": "K", "speed": "m/s"},
        "bounds": {"lo": union_lo.tolist(), "hi": union_hi.tolist()}, "regions": details,
        "ranges": all_ranges, "ports": markers, "flow": flow["audit"],
    }
    if getattr(args, "checkpoint", None):
        manifest["checkpoint"] = args.checkpoint
    if getattr(args, "cooling_mode", None):
        manifest["coolingMode"] = args.cooling_mode
    if "p" in all_ranges:
        manifest["units"]["p"] = "Pa"
    if natural:
        manifest["focusBounds"] = {"lo": (focus_lo * 1000).tolist(), "hi": (focus_hi * 1000).tolist()}
        manifest["units"]["p"] = "Pa"
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    print(flow["audit"], flush=True)


def export_checkpoint(audit_path):
    stage = audit_path.resolve().parent
    study = stage.parent
    case = study.parent.parent
    audit = json.loads(audit_path.read_text())
    binding = json.loads((study / "binding.json").read_text())
    metadata = json.loads((case / "step.json").read_text())
    tags = binding["tags"]
    air = binding["air"]
    step = audit["iteration"]
    if type(step) is not int or step < 1 or not (stage / str(step) / air / "p").is_file():
        raise ValueError("The reconstructed checkpoint with static pressure is unavailable")
    label = ("Standalone CFD · OpenFOAM" if binding.get("study_type") == "standalone"
             else CHECKPOINT_LABELS[stage.name])
    shared = binding.get("mesh_kind") in ("shared-tet", "standalone-block")
    cooling_mode = binding.get("cooling_mode", "liquid") if shared else None
    natural = not shared or not binding.get("has_ports", True)
    if stage.name == "verify-problem1" and audit.get("reference_only"):
        label = "Problem 1 · OpenFOAM maximum-loading reference"
    target = stage / "visualization-v1"
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix=".visualization-", dir=stage) as work:
        workspace = Path(work)
        # Present only the reconstructed step to VTK. The saved OpenFOAM case stays read-only.
        for name in ("constant", "system", str(step)):
            (workspace / name).symlink_to(stage / name, target_is_directory=True)
        marker = workspace / "checkpoint.foam"
        marker.touch()
        regions = workspace / "regions.json"
        names = binding.get("names", {})
        solids = json.loads((study / "operating.json").read_text())["solids"] if (study / "operating.json").is_file() else {}
        entries = {}
        for name, tag in tags.items():
            body_name = names.get(name, {}).get("name", name)
            entries[name] = {"physical": tag, "name": body_name}
            if name in binding.get("extra_fluids", []):
                entries[name]["role"] = "fluid"
            if body_name in solids:
                entries[name]["role"] = solids[body_name]["role"]
        regions.write_text(json.dumps(entries))
        output = workspace / "products"
        export(argparse.Namespace(foam=marker, regions=regions, output=output, fluid=air, step=step,
                                  label=label, fluid_label=binding.get("fluid_label", "Air"), cad_sha256=metadata["sha256"], natural=natural, cooling_mode=cooling_mode,
                                  checkpoint={"study": study.name, "stage": stage.name, "iteration": step}))
        output.rename(target)


def slice_fields(args):
    ha, va, fa = AXES[args.plane]
    normal = [int(axis == fa) for axis in range(3)]
    origin = [args.coordinate * 1e-3 if axis == fa else 0 for axis in range(3)]
    plane = vtk.vtkPlane()
    plane.SetOrigin(*origin)
    plane.SetNormal(*normal)
    pieces = []
    for entity in args.entities:
        reader = vtk.vtkXMLUnstructuredGridReader()
        reader.SetFileName(str(args.archive / f"{entity}.vtu"))
        reader.Update()
        cutter = vtk.vtkCutter()
        cutter.SetInputData(reader.GetOutput())
        cutter.SetCutFunction(plane)
        cutter.Update()
        cut = triangles(cutter.GetOutput())
        if not cut.GetNumberOfPolys():
            continue
        pts = vtk_to_numpy(cut.GetPoints().GetData()).astype(float)
        triangles_ix = vtk_to_numpy(cut.GetPolys().GetConnectivityArray()).reshape((-1, 3))
        scalars = values(cut.GetCellData(), args.field)
        pieces.append({
            "entity": entity, "points": (pts[:, (ha, va)] * 1e3).round(5).tolist(),
            "triangles": triangles_ix.tolist(), "values": scalars.astype(float).round(5).tolist(),
        })
    json_gzip(args.output, {"coordinate": args.coordinate, "parts": pieces})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    materialize = sub.add_parser("export")
    materialize.add_argument("foam", type=Path)
    materialize.add_argument("regions", type=Path)
    materialize.add_argument("output", type=Path)
    materialize.add_argument("--step", type=float, required=True)
    materialize.add_argument("--label", required=True)
    materialize.add_argument("--cad-sha256", required=True)
    materialize.add_argument("--fluid", required=True)
    materialize.add_argument("--fluid-label", choices=("Liquid", "Air"), required=True)
    checkpoint = sub.add_parser("checkpoint", help="Export a reconstructed CHT workflow audit's exact time")
    checkpoint.add_argument("audit", type=Path)
    cut = sub.add_parser("slice")
    cut.add_argument("archive", type=Path)
    cut.add_argument("output", type=Path)
    cut.add_argument("plane", choices=AXES)
    cut.add_argument("coordinate", type=float)
    cut.add_argument("field", choices=AIR_FIELDS)
    cut.add_argument("entities", type=int, nargs="+")
    args = parser.parse_args()
    if args.command == "export":
        export(args)
    elif args.command == "checkpoint":
        export_checkpoint(args.audit)
    else:
        slice_fields(args)


if __name__ == "__main__":
    main()
