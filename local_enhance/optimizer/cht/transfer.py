"""Conservative transfers across the three-face/four-cell subdivision."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from optimizer.cad_fem import SIGMA
from optimizer.cad_mesh import CadMesh, tetrahedron_faces
from . import duct
from .foam_data import boundary_quads, mesh_list, patches, patch_values


def wall_geometry(study: Path, state: dict) -> None:
    grid = CadMesh.open(study / "mother.npz")
    faces, owners, _ = tetrahedron_faces(grid)
    xyz = grid.points_mm[faces] * 1e-3
    full_areas = np.linalg.norm(np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), axis=1) / 2
    # Mean of the four corners of each corner quad in the mother triangle.
    children = (5 / 24) * xyz.sum(axis=1)[:, None, :] + (3 / 8) * xyz
    fluid = study / "mesh/constant" / state["air"] / "polyMesh"
    boundary = patches(fluid / "boundary")
    starts = [int(p["startFace"]) for p in boundary.values()]
    first = min(starts)
    squares = boundary_quads(fluid / "faces", first, sum(int(p["nFaces"]) for p in boundary.values()))
    points = mesh_list(fluid / "points")
    parent, areas, centres, names, lengths = [], [], [], [], []
    port_geometry = {}
    fluid_owners = mesh_list(fluid / "owner", np.int64).ravel() if state.get("flow_ports") else None
    for name, patch in boundary.items():
        start, length = int(patch["startFace"]) - first, int(patch["nFaces"])
        corners = points[squares[start:start + length]]
        centre = corners.mean(axis=1)
        area = np.linalg.norm(np.cross(corners[:, 2] - corners[:, 0], corners[:, 3] - corners[:, 1]), axis=1) / 2
        if name in state.get("flow_ports", ()):
            port_geometry[name + "_Sf"] = np.cross(corners[:, 2] - corners[:, 0], corners[:, 3] - corners[:, 1]) / 2
            port_geometry[name + "_owners"] = fluid_owners[start + first:start + first + length]
            continue
        if name == state["farfield"]:
            far_areas = area
            continue
        tag = state["tags"][patch["sampleRegion"]]
        available = np.flatnonzero(grid.entity[owners] == tag)
        db = children[available].reshape(-1, 3)
        distance, collated = cKDTree(db).query(centre)
        parents = available[collated // 3]
        if (not np.isfinite(distance).all() or distance.max() > 2e-9
                or len(np.unique(collated)) != len(collated)
                or not np.allclose(area, full_areas[parents] / 3, rtol=2e-5, atol=1e-13)):
            raise ValueError(f"{name}: strict boundary quads do not match mother faces.")
        parent.append(parents)
        areas.append(area)
        centres.append(centre)
        names.append(name)
        lengths.append(length)
    mother, inverse, count = np.unique(np.concatenate(parent), return_inverse=True, return_counts=True)
    if (count != 3).any():
        raise ValueError("Each wet mother face must have three distinct strict-mesh children.")
    np.savez_compressed(study / "wall-geometry.npz", inverse=inverse, areas=np.concatenate(areas),
                        far_areas=far_areas, **port_geometry, centres=np.concatenate(centres), patches=names, lengths=lengths,
                        wall_faces=faces[mother], mother_areas=full_areas[mother], entities=grid.entity[owners[mother]])


def transfer_wall(study: Path, run: Path, iteration: int, state: dict, settings: dict, *, write_files=True) -> dict:
    with np.load(study / "wall-geometry.npz", allow_pickle=False) as geom:
        g = dict(geom)
    folder = run / str(iteration) / state["air"]
    temperature = (folder / "T").read_text()
    convection = (folder / "wallHeatFlux").read_text()
    radiation = (folder / "qr").read_text() if settings["radiation"] else None
    qconv, qrad, tw = [], [], []
    for patch, count in zip(g["patches"], g["lengths"], strict=True):
        qconv.append(patch_values(convection, patch, count))
        qrad.append(-patch_values(radiation, patch, count) if radiation else np.zeros(count))
        tw.append(patch_values(temperature, patch, count))
    qc, qr, tw = np.concatenate(qconv), np.concatenate(qrad), np.concatenate(tw)
    area, far, group = g["areas"], g["far_areas"], g["inverse"]
    amb = settings["ambient_K"]
    eps_by_id = {state["tags"][key]: value["epsilon"] for key, value in state["materials"].items()}
    eps = np.array([eps_by_id[entity] for entity in g["entities"]])[group] if radiation else 0.0
    slope = np.maximum(qc / np.maximum(tw - amb, 1), 0.5) + 4 * eps * SIGMA * tw**3
    h_area = np.bincount(group, area * slope)
    tref = np.bincount(group, area * (slope * tw - qc - qr)) / h_area
    h = h_area / g["mother_areas"]
    conv_W, rad_W = float(area @ qc), float(area @ qr)
    outer_conv = float(-far @ patch_values(convection, state["farfield"], len(far)))
    outer_rad = float(far @ patch_values(radiation, state["farfield"], len(far))) if radiation else 0.0
    report = {"convection_W": conv_W, "radiation_W": rad_W, "outer_convection_W": outer_conv,
              "outer_radiation_W": outer_rad, "solid_out_W": conv_W + rad_W, "farfield_out_W": outer_conv + outer_rad,
              "mother_faces": len(h), "strict_faces": len(area)}
    if state.get("flow_ports"):
        ports = duct.checkpoint(folder, g, state, settings, temperature, radiation)
        report.update(ports)
        report["duct_wall_out_W"] = outer_conv + outer_rad
        report["farfield_out_W"] += ports["port_heat_W"]
    if not write_files:
        return report
    xyz = np.column_stack([np.bincount(group, area * axis) / g["mother_areas"] for axis in g["centres"].T])
    with (run / "wet-wall.csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("x", "y", "z", "h", "Tref", "entity", "area_m2", "q_conv_W", "q_rad_W"))
        writer.writerows(np.column_stack([xyz, h, tref, g["entities"], g["mother_areas"],
                                          np.bincount(group, area * qc), np.bincount(group, area * qr)]))
    np.savez_compressed(run / "frozen-wall.npz", wall_faces=g["wall_faces"], areas=g["mother_areas"], h=h, tref=tref)
    return report


def cell_parents(grid: CadMesh, entity: int, centres: np.ndarray) -> np.ndarray:
    return child_addresses(grid, entity, centres)[0]


def child_addresses(grid: CadMesh, entity: int, centres: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Recover parent IDs from the exact centroid formula for an unsubmoothed child."""
    subset = np.flatnonzero(grid.entity == entity)
    xyz = grid.points_mm[grid.tetrahedra[subset]] * 1e-3
    children = (23 / 144) * xyz.sum(axis=1)[:, None, :] + (13 / 36) * xyz
    if len(centres) != 4 * len(subset):
        raise ValueError("Unexpected number of strict-grid design cells.")
    distance, child = cKDTree(children.reshape(-1, 3)).query(centres)
    # Only internal nodes were smoothed. Require a unique child match and reject
    # displacements large relative to the parent tetrahedron.
    scale = np.max(np.linalg.norm(xyz - xyz.mean(axis=1, keepdims=True), axis=-1), axis=1)
    if (len(np.unique(child)) != len(centres) or np.any(distance > 0.1 * scale[child // 4])):
        raise ValueError("Strict design cells do not map one-to-one to their mother subdivisions.")
    return subset[child // 4], child % 4
