"""Standalone structured blocks. No fictitious FEM mother or optimisation mapping."""
import math
import re

import numpy as np
from scipy.spatial import cKDTree

from .binding import digest
from .foam_data import mesh_list, patches
from .shared_mesh import labels, read_inventory, require, rows_order, volume

SUBDIVISION = {
    6: [[0,1,2,3], [1,2,3,4], [2,3,4,5]],
    8: [[0,1,2,6], [0,2,3,6], [0,3,7,6], [0,7,4,6], [0,4,5,6], [0,5,1,6]],
}


def structure(model, sizing):
    axis = "xyz".index(sizing.layer_axis)
    widths, total = {}, 0
    for _, tag in model.getEntities(3):
        counts = {}
        faces = model.getBoundary([(3, tag)], oriented=False)
        require(len(faces) == 6, "Structured meshes require six planar faces per block.")
        bounds = model.getBoundingBox(3, tag)
        spans = np.subtract(bounds[3:], bounds[:3])
        require(math.isclose(np.prod(spans), model.occ.getMass(3, tag), rel_tol=2e-4),
                "Structured meshes require axis-aligned rectangular volumes.")
        for _, face in faces:
            box = model.getBoundingBox(2, face)
            normal = int(np.argmin(np.subtract(box[3:], box[:3])))
            model.mesh.setTransfiniteSurface(face)
            if sizing.family == "hex" or normal != axis:
                model.mesh.setRecombine(2, face)
            for _, curve in model.getBoundary([(2, face)], oriented=False):
                bb = model.getBoundingBox(1, curve)
                length = model.occ.getMass(1, curve)
                dim = int(np.argmax(np.subtract(bb[3:], bb[:3])))
                widths[curve] = (dim, length, max(widths.get(curve, (0,0,0))[2],
                     int(math.ceil(length/min(sizing.max_mm,sizing.fluid_mm,sizing.thin_mm))),
                     sizing.layers if dim==axis else 2))
                counts[dim] = widths[curve][2]
        total += math.prod(counts.values()) * (2 if sizing.family == "prism" else 1)
        require(len(counts) == 3 and total < 100000, "Use rectangular blocks with fewer than 100,000 cells in total.")
        model.mesh.setTransfiniteVolume(tag)
    for curve, (dim, length, count) in widths.items():
        require(count <= 300, "More than 300 divisions along a block edge. Increase the mesh size.")
        if dim == axis:
            model.mesh.setTransfiniteCurve(curve, count+1, "Bump", sizing.grading)
        else:
            model.mesh.setTransfiniteCurve(curve, count+1)


def polygon_indices(path):
    raw = path.read_bytes()
    matches = re.findall(rb"(?m)^\s*([34])\(([^()\n]+)\)\s*$", raw)
    result = []
    for count, data in matches:
        values = list(map(int, data.split()))
        require(len(values)==int(count), "Invalid block face.")
        result.append(values)
    return result


def match_cells(mesh, points, cells):
    native = mesh_list(mesh/"points")
    distances, mapping = cKDTree(points).query(native)
    require(len(native)==len(points)==len(np.unique(mapping)) and distances.max()<1e-10,
            "Native block points differ from Gmsh.")
    faces = polygon_indices(mesh/"faces")
    owners, neighbours = labels(mesh, "owner"), labels(mesh, "neighbour")
    require(len(faces)==len(owners) and len(neighbours)<=len(owners), "Incomplete block faces.")
    vertices = [set() for _ in cells]
    for i, face in enumerate(faces):
        vertices[owners[i]].update(mapping[face])
        if i<len(neighbours):
            vertices[neighbours[i]].update(mapping[face])
    require(all(len(v)==cells.shape[1] for v in vertices), "Block cell topology changed.")
    native_key, original = np.array([sorted(v) for v in vertices]), np.sort(cells, axis=1)
    a,b = rows_order(native_key),rows_order(original)
    require(np.array_equal(native_key[a], original[b]), "Native cell vertices do not match Gmsh.")
    order = np.empty_like(a)
    order[a] = b
    return order


def audit_blocks(study, meta, regions, spec, fluid, ports):
    """Match native cells and reciprocal walls without using tetrahedral transfer."""
    mesh = study/"mesh"
    constant = mesh/"constant"
    points, cells, entity, _, tags = read_inventory(study/"gmsh-inventory.npz")
    family = spec["mesh"].get("family", "tet")
    width = {"hex":8,"prism":6,"tet":4}[family]
    extra = [f"coolant{i}" for i,_ in enumerate(spec.get("circuits", []),2)]
    fluids = [fluid, *extra]
    require(cells.shape[1]==width and tags=={k:v["physical"] for k,v in regions.items()},
            "Expected homogeneous hexahedral or prismatic blocks and matching regions.")
    require(len(cells)<100000, "Structured standalone meshes currently support fewer than 100,000 cells.")
    xyz = points*1e-3
    order = match_cells(constant/"polyMesh", xyz, cells)
    volumes = volume(xyz,cells) if width==4 else sum(volume(xyz,cells[:,side]) for side in SUBDIVISION[width])
    require(volumes.min()>0, "Degenerate structured cells.")
    wet, arrays, areas, addresses, report, patches_by_name = [], {}, {}, [], {}, {}
    for name, physical in tags.items():
        folder = constant/name/"polyMesh"
        addr = labels(folder,"cellRegionAddressing")
        addresses.append(addr)
        idx = order[addr]
        require(len(idx)>0 and (entity[idx]==physical).all(), f"{name}: block identity mismatch.")
        report[name] = dict(cells=len(addr), volume_m3=float(volumes[idx].sum()))
        centers = xyz[cells[idx]].mean(1)
        faces = polygon_indices(folder/"faces")
        vertices = mesh_list(folder/"points")
        owner = labels(folder,"owner")
        signed = labels(folder,"faceRegionAddressing")
        require(len(owner)==len(faces)==len(signed), f"{name}: face count mismatch.")
        for patch, data in patches(folder/"boundary").items():
            start, count = int(data["startFace"]), int(data["nFaces"])
            if not count:
                continue
            ids = slice(start,start+count)
            if name not in fluids and data.get("sampleRegion") not in fluids:
                continue
            weights, distance = [], []
            for face, center in zip(faces[ids],centers[owner[ids]],strict=True):
                p = vertices[face]
                normal = np.cross(p[1]-p[0],p[2]-p[0])*.5
                if len(p)==4:
                    normal += np.cross(p[2]-p[0],p[3]-p[0])*.5
                area = np.linalg.norm(normal)
                require(area>0 and (p.mean(0)-center)@normal>0, f"{patch}: invalid face orientation.")
                weights.append(float(area))
                distance.append(float((p.mean(0)-center)@normal/area))
            patches_by_name[name,patch] = data,signed[ids],np.array(weights),np.array(distance)
    require(np.array_equal(np.sort(np.concatenate(addresses)), np.arange(len(cells))), "Block regions overlap.")
    for (name,patch),(data,ids,weights,dist) in patches_by_name.items():
        if name not in fluids:
            continue
        arrays[patch+"_area"] = weights
        if "sampleRegion" not in data:
            if re.fullmatch(r"(inlet|outlet)[2-8]?",patch):
                areas[patch] = float(weights.sum())
            continue
        other, pair = data["sampleRegion"], data["samplePatch"]
        require(other not in fluids, "Liquid circuits cannot share a face.")
        back, opposite, other_area, _ = patches_by_name[other,pair]
        require(back["sampleRegion"]==name and back["samplePatch"]==patch and
                np.array_equal(np.sort(ids),np.sort(-opposite)) and
                np.allclose(weights[ids.argsort()],other_area[(-opposite).argsort()],rtol=1e-9,atol=1e-15),
                f"{patch}: unmatched wet faces.")
        wet.append(dict(patch=patch, solid=other, solid_patch=pair, fluid=name))
        arrays[patch+"_distance"] = dist
    expected = {port+n.removeprefix(fluid) for n in fluids for port in ("inlet","outlet")}
    require({s["fluid"] for s in wet}==set(fluids) and (set(areas)==expected if ports else "farfield_area" in arrays),
            "Missing structured port, wall or far field.")
    np.savez_compressed(study/"wet-addressing.npz", **arrays)
    solids = [n for n in tags if n not in fluids]
    counts = {k:r["cells"] for k,r in report.items()}
    binding = dict(mesh_kind="standalone-block", family=family, extra_fluids=extra, source_sha256=meta["sha256"],
                   mesh_sha256=digest(mesh/"mesh-mm.msh"), cooling_mode=spec["mode"], has_ports=ports,
                   ranks=1, virtual_fluid=bool(regions[fluid].get("virtual")), tags=tags, solids=solids, air=fluid,
                   cell_counts=counts, mother_counts=dict.fromkeys(solids,0), wet=wet, port_area_m2=areas,
                   solid_volumes_mm3={n:report[n]["volume_m3"]*1e9 for n in solids}, names=regions,
                   fluid_label=spec["fluid_label"])
    faces = [arrays[s["patch"]+"_area"] for s in wet]
    return binding,dict(nodes=len(points),cells=len(cells),regions=report,ranks=[len(cells)],port_area_m2=areas,
                        wet_faces=sum(map(len,faces)),wet_area_m2=float(sum(v.sum() for v in faces)))
