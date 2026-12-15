"""Identity map for Gmsh first-order tetrahedra and split OpenFOAM meshes."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from optimizer.cad_mesh import CadMesh
from optimizer.cht.foam_data import mesh_list, patches


def require(condition, message):
    if not condition:
        raise ValueError(message)


def labels(mesh, name):
    return mesh_list(mesh / name, np.int64).ravel()


def read_gmsh(path):
    import gmsh

    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(path))
        points, xyz, _ = gmsh.model.mesh.getNodes()
        order = np.argsort(points)
        regions, all_cells, all_tags, entities = {}, [], [], []
        for _, physical in gmsh.model.getPhysicalGroups(3):
            name = gmsh.model.getPhysicalName(3, physical)
            require(name and name not in regions, "Duplicate or empty Gmsh region name")
            regions[name] = physical
            for entity in gmsh.model.getEntitiesForPhysicalGroup(3, physical):
                kinds, ids, nodes = gmsh.model.mesh.getElements(3, entity)
                require(len(kinds)==1 and kinds[0] in (4,5,6), f"{name}: unsupported element family.")
                width = {4:4, 5:8, 6:6}[kinds[0]]
                indices = np.searchsorted(points[order], nodes[0])
                require(np.array_equal(points[order][indices], nodes[0]), "Unknown Gmsh node")
                all_cells.append(indices.reshape(-1, width))
                all_tags.append(ids[0])
                entities.append(np.full(len(ids[0]), physical, dtype=np.int32))
        cells, tags = np.concatenate(all_cells), np.concatenate(all_tags)
        require(len(np.unique(tags)) == len(tags), "An element belongs to multiple Gmsh regions")
        return xyz.reshape(-1, 3)[order], cells, np.concatenate(entities), tags, regions
    finally:
        gmsh.finalize()


def extract_gmsh(path, output):
    points, cells, entities, tags, regions = read_gmsh(path)
    np.savez_compressed(output, points=points, cells=cells, entities=entities, tags=tags,
                        names=list(regions), physical=list(regions.values()))


def read_inventory(path):
    with np.load(path, allow_pickle=False) as data:
        regions = dict(zip(data["names"].tolist(), data["physical"].tolist(), strict=True))
        return data["points"], data["cells"], data["entities"], data["tags"], regions


def tetrahedra(faces, owner, neighbour):
    count = int(max(owner.max(), neighbour.max(initial=-1))) + 1
    require(len(neighbour) <= len(owner) and len(faces) == len(owner), "Invalid face addressing")
    face_indices = np.arange(len(owner))
    cell_indices = np.concatenate((owner, neighbour))
    adjacent = np.concatenate((face_indices, face_indices[:len(neighbour)]))
    require((cell_indices >= 0).all() and (cell_indices < count).all() and
            (np.bincount(cell_indices, minlength=count) == 4).all(),
            "A native cell does not have four faces")
    lo, hi = np.full(count, len(faces)), np.full(count, -1)
    np.minimum.at(lo, cell_indices, adjacent)
    np.maximum.at(hi, cell_indices, adjacent)
    vertices = np.sort(np.column_stack((faces[lo], faces[hi])), axis=1)
    unique = np.column_stack((np.ones(count, dtype=bool), np.diff(vertices) != 0))
    require((unique.sum(axis=1) == 4).all(), "A native cell does not have four vertices")
    cells = vertices[unique].reshape(count, 4)
    for start in range(0, len(adjacent), 200_000):
        block = slice(start, start + 200_000)
        touching = faces[adjacent[block]]
        expected = cells[cell_indices[block]]
        require((touching[:, :, None] == expected[:, None, :]).any(axis=2).all(),
                "Native face contains a vertex outside its cell")
    return cells


def triangle_faces(mesh):
    faces = mesh_list(mesh / "faces", np.int64)
    require(faces.shape[1] == 4 and (faces[:, 0] == 3).all(), f"{mesh}: expected triangular faces")
    vertices = faces[:, 1:]
    require((np.diff(np.sort(vertices, axis=1), axis=1) > 0).all(), f"{mesh}: degenerate face")
    return vertices


def volume(points, cells):
    return np.abs(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]])) / 6


def area(points, triangles):
    v = points[triangles]
    return np.linalg.norm(np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]), axis=1) / 2


def rows_order(rows):
    return np.lexsort(rows.T[::-1])


@dataclass
class WetPatch:
    name: str
    solid: str
    solid_patch: str
    vertices: np.ndarray
    area: np.ndarray
    solid_order: np.ndarray


@dataclass
class MeshMap:
    grid: CadMesh
    element_tags: np.ndarray
    region_tags: dict
    native_to_solid: dict
    fluid_cells: int
    wet: list[WetPatch]
    report: dict

    def save(self, path):
        np.savez_compressed(
            path, points_mm=self.grid.points_mm, tetrahedra=self.grid.tetrahedra,
            entity=self.grid.entity, wet_faces=self.grid.wet_faces,
            gmsh_element_tags=self.element_tags, **{f"native_{name}": index
                                                     for name, index in self.native_to_solid.items()})


def audit_mesh(gmsh_path: Path, constant: Path, fluid: str, *, inventory: Path | None = None):
    points_mm, cells, entity, tags, regions = (
        read_gmsh(gmsh_path) if inventory is None else read_inventory(inventory)
    )
    require(cells.shape[1] == 4, "A shared grid requires first-order tetrahedra.")
    points_m = points_mm * 1e-3
    mesh = constant / "polyMesh"
    native_points = mesh_list(mesh / "points")
    distance, native_to_point = cKDTree(points_m).query(native_points)
    require(len(native_points) == len(points_m) == len(np.unique(native_to_point)) and
            distance.max() < 1e-11, "Gmsh to OpenFOAM point mapping is not bijective")
    global_faces = triangle_faces(mesh)
    global_owner, global_neighbour = labels(mesh, "owner"), labels(mesh, "neighbour")
    native_cells = tetrahedra(global_faces, global_owner, global_neighbour)
    gmsh_key = np.sort(cells, axis=1)
    native_key = np.sort(native_to_point[native_cells], axis=1)
    gmsh_order, native_order = rows_order(gmsh_key), rows_order(native_key)
    require(np.array_equal(gmsh_key[gmsh_order], native_key[native_order]) and
            not (gmsh_key[gmsh_order[1:]] == gmsh_key[gmsh_order[:-1]]).all(axis=1).any(),
            "Tetrahedron vertex sets are not in one-to-one correspondence")
    native_to_gmsh = np.empty(len(native_cells), dtype=np.int64)
    native_to_gmsh[native_order] = gmsh_order
    gmsh_volume = volume(points_m, cells)[native_to_gmsh]
    native_volume = volume(native_points, native_cells)
    require((gmsh_volume > 0).all() and np.allclose(native_volume, gmsh_volume, rtol=1e-8, atol=0),
            "Per-cell volumes changed in conversion")

    solid_selector = entity != regions[fluid] if fluid else np.ones(len(entity), dtype=bool)
    used = np.unique(cells[solid_selector])
    solid_cells = np.searchsorted(used, cells[solid_selector])
    to_solid = np.full(len(cells), -1, dtype=np.int64)
    to_solid[solid_selector] = np.arange(len(solid_cells))
    match_count = np.zeros(len(cells), dtype=np.int32)
    native_to_solid, boundary_addressing, counts = {}, {}, {}
    for name, physical in regions.items():
        region = constant / name / "polyMesh"
        addr = labels(region, "cellRegionAddressing")
        pt = labels(region, "pointRegionAddressing")
        faces = triangle_faces(region)
        signed = labels(region, "faceRegionAddressing")
        face_id = np.abs(signed) - 1
        owners, neighbours = labels(region, "owner"), labels(region, "neighbour")
        source_index = native_to_gmsh[addr]
        np.add.at(match_count, source_index, 1)
        require((entity[source_index] == physical).all(), f"{name}: native cells crossed physical regions")
        region_points = mesh_list(region / "points")
        require(np.allclose(region_points, native_points[pt], rtol=0, atol=1e-13),
                f"{name}: pointRegionAddressing disagrees with native coordinates")
        require(len(signed) == len(faces) == len(owners) and len(np.unique(face_id)) == len(face_id) and
                (face_id >= 0).all() and (face_id < len(global_faces)).all(), f"{name}: invalid face addressing")
        for start in range(0, len(faces), 200_000):
            block = slice(start, start + 200_000)
            original = global_faces[face_id[block]].copy()
            flipped = signed[block] < 0
            original[flipped] = original[flipped, ::-1]
            observed = pt[faces[block]]
            require(any_orientation(original, observed),
                    f"{name}: faceRegionAddressing disagrees with vertex order")
        expected_owner = global_owner[face_id].copy()
        flipped = signed < 0
        expected_owner[flipped] = global_neighbour[face_id[flipped]]
        require(np.array_equal(addr[owners], expected_owner) and
                np.array_equal(addr[neighbours], global_neighbour[face_id[:len(neighbours)]]) and
                (signed[:len(neighbours)] > 0).all(), f"{name}: region owner/neighbour mapping changed")
        for patch, spec in patches(region / "boundary").items():
            begin, size = int(spec["startFace"]), int(spec["nFaces"])
            if not size:
                continue
            block = slice(begin, begin + size)
            boundary_addressing[name, patch] = (spec, signed[block], area(region_points, faces[block]))
        counts[name] = {"cells": len(addr), "volume_m3": float(native_volume[addr].sum())}
        if name != fluid:
            native_to_solid[name] = to_solid[source_index]
    require((match_count == 1).all(), "OpenFOAM split does not partition all Gmsh cells")

    wet, wet_keys = [], []
    for (name, patch), (spec, signed, face_area) in boundary_addressing.items():
        if name != fluid or "sampleRegion" not in spec:
            continue
        other, other_patch = spec["sampleRegion"], spec["samplePatch"]
        reciprocal, opposite, opposite_area = boundary_addressing[other, other_patch]
        require(reciprocal.get("sampleRegion") == name and reciprocal.get("samplePatch") == patch,
                f"{patch}: missing reciprocal wet wall")
        fluid_order, solid_order = np.argsort(signed), np.argsort(-opposite)
        require(np.array_equal(signed[fluid_order], -opposite[solid_order]) and
                np.allclose(face_area[fluid_order], opposite_area[solid_order], rtol=1e-10, atol=1e-15),
                f"{patch}: signed face IDs or areas differ")
        global_triangles = native_to_point[global_faces[np.abs(signed) - 1]]
        solid_triangles = np.searchsorted(used, global_triangles)
        require((solid_triangles < len(used)).all() and np.array_equal(used[solid_triangles], global_triangles)
                and np.allclose(area(points_m, global_triangles), face_area, rtol=1e-8, atol=1e-15),
                f"{patch}: wet triangles do not match the FEM grid")
        wet_keys.append(np.sort(solid_triangles, axis=1))
        wet.append(WetPatch(patch, other, other_patch, solid_triangles, face_area,
                            solid_order[np.argsort(fluid_order)]))
    triangles = np.concatenate(wet_keys) if wet_keys else np.empty((0, 3), dtype=np.int64)
    require(len(np.unique(triangles, axis=0)) == len(triangles), "Wet triangle is assigned twice")
    require(not fluid or len(wet), "Fluid has no shared wall")
    grid = CadMesh(points_mm[used], solid_cells, entity[solid_selector], triangles)
    report = dict(nodes=len(points_mm), cells=len(cells), solid_cells=len(solid_cells),
                  max_point_error_m=float(distance.max()),
                  max_cell_volume_relative_error=float(np.max(np.abs(native_volume / gmsh_volume - 1))),
                  wet_faces=len(triangles), wet_area_m2=sum(float(p.area.sum()) for p in wet),
                  regions=counts)
    return MeshMap(grid, tags[solid_selector], regions, native_to_solid,
                   counts[fluid]["cells"] if fluid else 0, wet, report)


def any_orientation(reference, observed):
    return np.logical_or.reduce([
        (np.roll(reference, shift, axis=1) == observed).all(axis=1) for shift in range(3)
    ]).all()
