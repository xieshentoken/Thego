"""CAD inspection in a separate process. Use exactly the mesh worker's OCC topology."""
import json
import math
from pathlib import Path
import sys

import numpy as np


def inspect(source, metadata, box=None, channel=False):
    import gmsh
    from optimizer.cad_worker import conforming_volumes, volume_ids
    from .operating_input import Enclosure
    from .shared_mesh_worker import add_air

    bodies = metadata["solids"]
    names = [s["name"] for s in bodies]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate STEP body names. Rename the solids before meshing.")
    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    model = gmsh.model
    try:
        for key, value in (("General.Terminal", 0), ("Geometry.OCCImportLabels", 1),
                           ("General.NumThreads", 2), ("Mesh.MinimumCirclePoints", 20)):
            gmsh.option.setNumber(key, value)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        model.add("inspect")
        tags = volume_ids(gmsh, source)
        labels = [model.getEntityName(3, t).split("/")[-1] or f"Solid {t}" for t in tags]
        if set(names) != set(labels):
            raise ValueError("STEP identities changed. Reimport the original file.")
        if box:
            spec = Enclosure.model_validate(box)
            if not channel:
                for body in bodies:
                    bounds = body["bounds_mm"]
                    if any(lo >= a+1e-6 or hi <= b-1e-6 for lo, hi, a, b in zip(
                            spec.lo_mm, spec.hi_mm, bounds[:3], bounds[3:])):
                        raise ValueError(f"Air enclosure must contain {body['name']}.")
            tags.append(add_air(spec, tags))
            labels.append("Generated channel" if channel else "Generated air enclosure")
        groups = conforming_volumes(gmsh, tags)
        owners = {v: i for i, group in enumerate(groups) for v in group}
        coords = model.getBoundingBox(-1, -1)
        scale = math.dist(coords[:3], coords[3:])
        gmsh.option.setNumber("Mesh.MeshSizeMax", scale/16)
        gmsh.option.setNumber("Mesh.MeshSizeMin", scale/160)
        model.mesh.generate(2)
        ids, xyz, _ = model.mesh.getNodes()
        if len(ids) > 500000:
            raise ValueError("CAD surface too complex for interactive inspection. Simplify the model.")
        order = np.argsort(ids)
        triangles, surfaces = [], []
        for _, face in model.getEntities(2):
            adjacent = {owners[t] for t in model.getAdjacencies(2, face)[0]}
            if not adjacent:
                continue
            nodes = model.mesh.getElementsByType(2, face)[1]
            if not len(nodes):
                raise ValueError(f"Could not triangulate CAD face {face}.")
            indices = order[np.searchsorted(ids[order], nodes)].reshape(-1, 3)
            surfaces.append(dict(id=face, owners=[labels[i] for i in sorted(adjacent)],
                                 center_mm=model.occ.getCenterOfMass(2, face), area_mm2=model.occ.getMass(2, face),
                                 start=len(triangles), count=len(indices)))
            triangles.extend(indices.tolist())
        if channel:
            ends = [s for s in surfaces if s["owners"] == [labels[-1]]]
            if len(ends) != 2:
                raise ValueError("Channel extraction requires exactly two distinct open ends. Adjust the clipping box.")
        return dict(points=xyz.reshape(-1, 3).tolist(), triangles=triangles, surfaces=surfaces,
                    bounds=dict(lo=coords[:3], hi=coords[3:]))
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        output = inspect(Path(sys.argv[1]), **request)
        print(json.dumps(output, allow_nan=False))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
