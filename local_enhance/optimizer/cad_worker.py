"""Gmsh entry point. Each STEP operation owns a separate native process."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

# The worker is launched as a file so it can also run from an arbitrary CLI cwd.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from optimizer.cad_mesh import MAX_TETRAHEDRA, METADATA, SURFACE


def elements(gmsh, tags, element_type: int, width: int) -> np.ndarray:
    return np.concatenate([gmsh.model.mesh.getElementsByType(element_type, tag)[1].reshape(-1, width)
                           for tag in tags], axis=0)


def indexed_nodes(gmsh, connectivity: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    tags, points, _ = gmsh.model.mesh.getNodes()
    order = np.argsort(tags)
    used, inverse = np.unique(connectivity, return_inverse=True)
    indices = order[np.searchsorted(tags[order], used)]
    return points.reshape(-1, 3)[indices], inverse.reshape(connectivity.shape).astype(np.int32), used


def volume_ids(gmsh, source: Path) -> list[int]:
    if not source.is_file():
        raise ValueError("The original STEP file is missing.")
    gmsh.model.occ.importShapes(str(source), highestDimOnly=True, format="step")
    gmsh.model.occ.synchronize()
    tags = [tag for _, tag in gmsh.model.getEntities(3)]
    if not tags:
        raise ValueError("The STEP file must contain at least one closed solid.")
    if any(gmsh.model.occ.getMass(3, tag) <= 0 for tag in tags):
        raise ValueError("The STEP file contains a solid with zero or inverted volume.")
    return tags


def inspect(gmsh, tags: list[int], output: Path) -> None:
    solids = [{"id": tag, "name": gmsh.model.getEntityName(3, tag).split("/")[-1] or f"Solid {tag}",
               "bounds_mm": gmsh.model.getBoundingBox(3, tag),
               "volume_mm3": gmsh.model.occ.getMass(3, tag)} for tag in tags]
    bounds = np.array([solid["bounds_mm"] for solid in solids])
    span = bounds[:, 3:].max(axis=0) - bounds[:, :3].min(axis=0)
    size = max(float(span.max()) / 16, 0.001)
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.model.mesh.generate(2)
    triangles = [elements(gmsh, sorted({tag for _, tag in gmsh.model.getBoundary(
        [(3, solid)], oriented=False, combined=False)}), 2, 3) for solid in tags]
    points, faces, _ = indexed_nodes(gmsh, np.concatenate(triangles))
    if not len(faces):
        raise ValueError("The STEP solids could not be tessellated for preview.")
    np.savez_compressed(output / SURFACE, points=np.round(points, 7), faces=faces,
                        entity=np.repeat(tags, [len(face) for face in triangles]))
    (output / METADATA).write_text(json.dumps({"solids": solids, "suggested_size_mm": size}), encoding="utf-8")


def conforming_volumes(gmsh, tags: list[int]) -> list[list[int]]:
    if len(tags) == 1:
        return [tags]
    original = [gmsh.model.occ.getMass(3, tag) for tag in tags]
    _, fragments = gmsh.model.occ.fragment([(3, tags[0])], [(3, tag) for tag in tags[1:]])
    regions = [[tag for dim, tag in result if dim == 3] for result in fragments]
    flat = [tag for region in regions for tag in region]
    if len(flat) != len(set(flat)):
        raise ValueError("STEP solids overlap in volume. Resolve the overlaps in CAD before solving.")
    for source, expected, region in zip(tags, original, regions, strict=True):
        volume = sum(gmsh.model.occ.getMass(3, tag) for tag in region)
        if not np.isclose(volume, expected, rtol=1e-6, atol=1e-12):
            raise ValueError(f"Meshing would change the volume of solid {source}.")
    gmsh.model.occ.synchronize()
    return regions


def refine_thin(gmsh, regions: dict, thin: list[int], size_mm: float, min_size: float | None) -> list[int]:
    """D3: local size on thin chip/TIM solids (thinnest bounding-box extent < size/3).

    Sets the mesh size of every boundary point of such a solid to max(extent/2, min_size),
    so the layer gets about two elements through its thickness.  Returns the refined tags.
    """
    refined = []
    for tag in thin:
        for volume in regions.get(tag, []):
            x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(3, volume)
            extent = min(x1 - x0, y1 - y0, z1 - z0)
            if extent <= 0 or extent >= size_mm / 3:
                continue
            local = max(extent / 2, min_size or 0.0)
            points = gmsh.model.getBoundary([(3, volume)], combined=False, oriented=False, recursive=True)
            gmsh.model.mesh.setSize([p for p in points if p[0] == 0], local)
            refined.append(tag)
    return refined


def mesh(gmsh, tags: list[int], output: Path, size_mm: float, fluid: list[int],
         min_size: float | None = None, thin: list[int] | None = None) -> None:
    regions = conforming_volumes(gmsh, tags)
    solids = {tag: region for tag, region in zip(tags, regions, strict=True) if tag not in fluid}
    coolant = [(3, tag) for source, region in zip(tags, regions, strict=True) if source in fluid for tag in region]
    wet_surfaces = set()
    if coolant:
        solid_domains = [(3, tag) for region in solids.values() for tag in region]
        solid_sides = set(gmsh.model.getBoundary(solid_domains, combined=True, oriented=False))
        coolant_sides = set(gmsh.model.getBoundary(coolant, combined=True, oriented=False))
        wet_surfaces = {tag for _, tag in solid_sides & coolant_sides}
        if not wet_surfaces:
            raise ValueError("Coolant volumes share no faces with the solids.")
        gmsh.model.setVisibility(coolant, 0, recursive=False)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    # Resolve circular edges even with a coarse bulk size. Curvature sizing across all
    # surfaces can drive the mesh size toward zero at CAD junctions.
    gmsh.option.setNumber("Mesh.MinimumCirclePoints", 14)
    gmsh.option.setNumber("Mesh.MeshSizeMax", size_mm)
    if min_size:
        gmsh.option.setNumber("Mesh.MeshSizeMin", min(min_size, size_mm))
    refined = refine_thin(gmsh, solids, thin or [], size_mm, min_size)
    gmsh.model.mesh.generate(3)
    tetrahedra = [elements(gmsh, region, 4, 4) for region in solids.values()]
    if refined and sum(map(len, tetrahedra)) > MAX_TETRAHEDRA:
        # the local refinement would exceed the cap: fall back to the uniform mesh
        gmsh.model.mesh.clear()
        gmsh.model.mesh.setSize(gmsh.model.getEntities(0), size_mm)
        refined = []
        gmsh.model.mesh.generate(3)
        tetrahedra = [elements(gmsh, region, 4, 4) for region in solids.values()]
    for tag, cells in zip(solids, tetrahedra, strict=True):
        if not len(cells):
            raise ValueError(f"Solid {tag} has no tetrahedra.")
    count = sum(map(len, tetrahedra))
    if count > MAX_TETRAHEDRA:
        raise ValueError(f"STEP mesh has {count:,} tetrahedra. Increase the mesh size (limit {MAX_TETRAHEDRA:,}).")
    points, cells, node_ids = indexed_nodes(gmsh, np.concatenate(tetrahedra))
    wet = elements(gmsh, sorted(wet_surfaces), 2, 3) if wet_surfaces else np.empty((0, 3), dtype=np.int32)
    if coolant and (not wet.size or not np.isin(wet, node_ids).all()):
        raise ValueError("The tetrahedral mesh did not preserve the coolant-wall triangles.")
    np.savez_compressed(output, points_mm=points, tetrahedra=cells,
                        entity=np.repeat(list(solids), [len(part) for part in tetrahedra]),
                        wet_faces=np.searchsorted(node_ids, wet).astype(np.int32),
                        refined=np.asarray(refined, dtype=np.int64))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["inspect", "mesh"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("size_mm", type=float, nargs="?")
    parser.add_argument("--fluid", nargs="+", type=int, default=[])
    parser.add_argument("--min-size", type=float, default=None)
    parser.add_argument("--thin", nargs="+", type=int, default=[])
    args = parser.parse_args()

    try:
        import gmsh
    except (ImportError, OSError) as exc:
        raise ValueError(f"The Gmsh runtime could not load. Install the project requirements. {exc}") from exc
    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 2)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
        gmsh.model.add("thego")
        tags = volume_ids(gmsh, args.source)
        if args.operation == "inspect":
            inspect(gmsh, tags, args.output)
        else:
            mesh(gmsh, tags, args.output, args.size_mm, args.fluid, args.min_size, args.thin)
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"STEP processing failed: {exc}")
