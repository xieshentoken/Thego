"""Write mesh-conformal, named STEP solid bodies for a verified CAD design."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .cad_mesh import read_metadata
from .cad_setup import cad_setup
from .config import ConfigError
from .engineering_step_clip import clip_material_mesh
from .engineering_step_native import append_native_records, native_regions

STEP_FILE = "material_regions.step"
REGION_FILE = "step_regions.csv"
VOXEL_FILE = "step_region_voxels.csv"
# Bound file size and CAD import cost. The finite-element volumes are not simplified.
MAX_BOUNDARY_TRIANGLES = 400_000

_TETRA_FACES = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]]
_NEXT_CORNER = np.array([1, 2, 0])
_LAST_CORNER = np.array([2, 0, 1])


@dataclass(frozen=True)
class SolidBoundary:
    triangles: np.ndarray
    paired_edges: np.ndarray
    vertex_map: np.ndarray
    outer_faces: np.ndarray
    cavity_faces: list[np.ndarray]


def _components(count: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    graph = coo_matrix((np.ones(len(a), dtype=bool), (a, b)), shape=(count, count))
    return connected_components(graph.tocsr(), directed=False, return_labels=True)[1]


def _partition(points: np.ndarray, tets: np.ndarray, part: np.ndarray,
               fraction: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Group equal physical fractions connected by a face within a source part."""
    tetra_xyz = points[tets]
    signed = np.linalg.det(tetra_xyz[:, 1:] - tetra_xyz[:, :1])
    faces = tets[:, _TETRA_FACES]
    faces[signed < 0] = faces[signed < 0, :, ::-1]
    faces = faces.reshape(-1, 3)
    _, first, inverse, counts = np.unique(np.sort(faces, axis=1), axis=0, return_index=True,
                                           return_inverse=True, return_counts=True)
    if (counts > 2).any():
        raise ConfigError("STEP export requires a conformal tetrahedral mesh.")
    last = np.zeros(len(first), dtype=np.intp)
    np.maximum.at(last, inverse, np.arange(len(faces)))
    a, b = first // 4, last // 4
    same_material = (counts == 2) & (part[a] == part[b]) & (fraction[a] == fraction[b])
    region = _components(len(tets), a[same_material], b[same_material])
    selected = np.concatenate((first[~same_material], last[(counts == 2) & ~same_material]))
    if len(selected) > MAX_BOUNDARY_TRIANGLES:
        raise ConfigError(f"STEP export has {len(selected):,} boundary triangles. "
                          f"The limit is {MAX_BOUNDARY_TRIANGLES:,}.")
    return region, faces[selected], region[selected // 4]


def _sort_pairs(triangles: np.ndarray, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pair oriented half-edges, keeping separate material fans at a shared location."""
    corners = triangles.ravel()
    onward = (3 * np.arange(len(triangles))[:, None] + _NEXT_CORNER).ravel()
    edges = np.column_stack((corners, corners[onward]))
    sorted_edges = np.sort(edges, axis=1)
    order = np.lexsort((sorted_edges[:, 1], sorted_edges[:, 0]))
    first = np.r_[0, 1 + np.flatnonzero(np.any(np.diff(sorted_edges[order], axis=0), axis=1))]
    count = np.diff(np.r_[first, len(edges)])
    if np.any(count % 2):
        raise ConfigError("STEP export found an open material boundary.")
    pairs = [order[(first[count == 2, None] + np.arange(2))]]
    for start, size in zip(first[count > 2], count[count > 2], strict=True):
        incident = order[start:start + size]
        low, high = sorted_edges[incident[0]]
        forward = edges[incident, 0] == low
        axis = points[high] - points[low]
        axis /= np.linalg.norm(axis)
        reference = points[triangles[incident[0] // 3, _LAST_CORNER[incident[0] % 3]]] - points[low]
        normal = np.cross(axis, reference)
        normal /= np.linalg.norm(normal)
        radial = np.cross(normal, axis)
        other = points[triangles[incident // 3, _LAST_CORNER[incident % 3]]] - points[low]
        turn = np.argsort(np.arctan2(other @ normal, other @ radial))
        incoming = np.flatnonzero(~forward[turn])
        outgoing = (incoming + 1) % size
        if len(incoming) * 2 != size or not forward[turn[outgoing]].all():
            raise ConfigError("STEP export found inconsistent material fans around a mesh edge.")
        pairs.append(incident[np.column_stack((turn[incoming], turn[outgoing]))])
    joined = np.concatenate(pairs)
    a, b = joined.T
    if not (np.array_equal(corners[a], corners[onward[b]]) and
            np.array_equal(corners[b], corners[onward[a]])):
        raise ConfigError("STEP export found inconsistently oriented faces.")
    return joined, onward


def _solid_boundary(points: np.ndarray, triangles: np.ndarray, expected_mm3: float) -> SolidBoundary:
    paired, onward = _sort_pairs(triangles, points)
    a, b = paired.T
    vertex = _components(triangles.size, np.r_[a, b], np.r_[onward[b], onward[a]])
    shells = _components(len(triangles), a // 3, b // 3)
    xyz = points[triangles] - points[triangles[0, 0]]
    signed = np.einsum("ij,ij->i", xyz[:, 0], np.cross(xyz[:, 1], xyz[:, 2])) / 6.0
    shell_volumes = np.bincount(shells, signed)
    outer = np.flatnonzero(shell_volumes > 0)
    if (len(outer) != 1 or np.any(shell_volumes == 0)
            or not np.isclose(shell_volumes.sum(), expected_mm3, rtol=1e-8, atol=1e-9)):
        raise ConfigError("STEP export could not make a closed solid with the verified mesh volume.")
    return SolidBoundary(triangles, paired, vertex, np.flatnonzero(shells == outer[0]),
                         [np.flatnonzero(shells == cavity) for cavity in np.flatnonzero(shell_volumes < 0)])


def _refs(ids) -> str:
    return "(" + ",".join(f"#{entry}" for entry in ids) + ")"


def _xyz(xyz) -> str:
    def number(value: float) -> str:
        # STEP reals require a decimal point, including integer-valued coordinates.
        return str(float(value)).replace("e", "E")

    return "(" + ",".join(map(number, xyz)) + ")"


class _StepWriter:
    """AP214 boundary representation with independent named products in global mm coordinates."""

    def __init__(self, stream):
        self.stream = stream
        self.record = 0
        date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        self.stream.write(
            "ISO-10303-21;\nHEADER;\n"
            "FILE_DESCRIPTION(('Thego mesh-conformal material bodies'),'2;1');\n"
            f"FILE_NAME('{STEP_FILE}','{date}',('Thego'),('Thego'),'Thego','Thego','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
            "ENDSEC;\nDATA;\n"
        )
        self.add("APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#2)")
        application = self.add("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
        self.product_context = self.add(f"PRODUCT_CONTEXT('',#{application},'mechanical')")
        self.definition_context = self.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{application},'design')")
        length = self.add("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
        rad = self.add("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
        sr = self.add("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
        uncertainty = self.add(
            f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#{length},'distance_accuracy_value','')"
        )
        self.context = self.add(
            "(GEOMETRIC_REPRESENTATION_CONTEXT(3) "
            f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{uncertainty})) "
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{length},#{rad},#{sr})) "
            "REPRESENTATION_CONTEXT('Context #1','3D millimetres'))"
        )
        self.axis = self.add(f"AXIS2_PLACEMENT_3D('',#{self.point((0., 0., 0.))},$,$)")

    def add(self, record: str) -> int:
        self.record += 1
        self.stream.write(f"#{self.record}={record};\n")
        return self.record

    def point(self, xyz) -> int:
        return self.add(f"CARTESIAN_POINT('',{_xyz(xyz)})")

    def direction(self, xyz) -> int:
        return self.add(f"DIRECTION('',{_xyz(xyz)})")

    def solid(self, name: str, points: np.ndarray, boundary: SolidBoundary) -> None:
        triangles = boundary.triangles
        unique_points, lookup = np.unique(triangles, return_inverse=True)
        point_refs = np.array([self.point(p) for p in points[unique_points]])
        corners = point_refs[lookup.ravel()]
        _, first = np.unique(boundary.vertex_map, return_index=True)
        vertex_refs = np.array([self.add(f"VERTEX_POINT('',#{p})") for p in corners[first]])
        vertices = vertex_refs[boundary.vertex_map]
        oriented_refs = np.empty(triangles.size, dtype=np.int64)
        for a, b in boundary.paired_edges:
            # A two-point polyline is the exact straight edge and avoids duplicating its coordinates.
            polyline = self.add(f"POLYLINE('',(#{corners[a]},#{corners[b]}))")
            edge = self.add(f"EDGE_CURVE('',#{vertices[a]},#{vertices[b]},#{polyline},.T.)")
            oriented_refs[a] = self.add(f"ORIENTED_EDGE('',*,*,#{edge},.T.)")
            oriented_refs[b] = self.add(f"ORIENTED_EDGE('',*,*,#{edge},.F.)")
        xyz = points[triangles]
        normal = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
        normal /= np.linalg.norm(normal, axis=1)[:, None]

        def write_shell(faces: np.ndarray, outward: bool) -> int:
            refs = []
            sense = ".T." if outward else ".F."
            for face in faces:
                loop = self.add(f"EDGE_LOOP('',{_refs(oriented_refs[3 * face:3 * face + 3])})")
                bound = self.add(f"FACE_OUTER_BOUND('',#{loop},{sense})")
                axis = self.add(f"AXIS2_PLACEMENT_3D('',#{corners[3 * face]},"
                                f"#{self.direction(normal[face])},$)")
                plane = self.add(f"PLANE('',#{axis})")
                refs.append(self.add(f"ADVANCED_FACE('',(#{bound}),#{plane},{sense})"))
            return self.add(f"CLOSED_SHELL('',{_refs(refs)})")

        outer = write_shell(boundary.outer_faces, outward=True)
        cavities = [self.add(f"ORIENTED_CLOSED_SHELL('',*,#{write_shell(cavity, outward=False)},.F.)")
                    for cavity in boundary.cavity_faces]
        if cavities:
            item = self.add(f"BREP_WITH_VOIDS('{name}',#{outer},{_refs(cavities)})")
        else:
            item = self.add(f"MANIFOLD_SOLID_BREP('{name}',#{outer})")
        product = self.add(f"PRODUCT('{name}','{name}','',(#{self.product_context}))")
        formation = self.add(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        definition = self.add(f"PRODUCT_DEFINITION('design','',#{formation},#{self.definition_context})")
        shape = self.add(f"PRODUCT_DEFINITION_SHAPE('','',#{definition})")
        rep = self.add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',(#{self.axis},#{item}),#{self.context})")
        self.add(f"SHAPE_DEFINITION_REPRESENTATION(#{shape},#{rep})")

    def finish(self) -> None:
        self.stream.write("ENDSEC;\nEND-ISO-10303-21;\n")


def _write_regions(target: Path, design, native: Path, native_bodies: list[dict],
                   limits: dict[int, float], setup, originals: dict, fraction: np.ndarray) -> dict:
    cad = design.backend.inner
    source_cells = np.flatnonzero(cad.heatsink)
    try:
        points, tets, parent, volume_mm3 = clip_material_mesh(
            cad.mesh.points_mm, cad.cells[source_cells], cad.mesh.entity[source_cells], limits)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    parent = source_cells[parent]
    parts = cad.mesh.entity[parent]
    region, boundary_faces, boundary_region = _partition(points, tets, parts, fraction[parent])
    region_ids, first, cell_totals = np.unique(region, return_index=True, return_counts=True)
    by_boundary = np.argsort(boundary_region, kind="stable")
    boundary_offsets = np.r_[0, np.cumsum(np.bincount(boundary_region, minlength=len(first)))]
    by_cell = np.argsort(region, kind="stable")
    cell_offsets = np.r_[0, np.cumsum(cell_totals)]
    voxel = np.full(cad.n_cells, -1, dtype=int)
    voxel[cad.hs] = design.backend.cell_voxel
    material_volume, diamond, copper = cad.cell_material_amounts(design.cfg, fraction[cad.hs])
    # Clipped cells are matrix only. Design cells retain their original volume and material.
    diamond_g = np.zeros(cad.n_cells)
    diamond_g[cad.hs] = diamond * 1e3
    solid_diamond_mm3 = np.zeros(cad.n_cells)
    solid_diamond_mm3[cad.hs] = material_volume * fraction[cad.hs] * 1e9
    copper_g_mm3 = np.zeros(cad.n_cells)
    copper_g_mm3[cad.hs] = copper * 1e3 / (cad.V_design * 1e9)
    for source, excluded in cad.excluded_heatsink_cells.items():
        copper_g_mm3[excluded] = cad.composites[str(source)].rho_Cu * 1e-6
    weights = volume_mm3 / (cad.V[parent] * 1e9)
    region_diamond_mm3 = np.bincount(region, volume_mm3 * fraction[parent], minlength=len(first))
    region_solid_diamond_mm3 = np.bincount(region, solid_diamond_mm3[parent] * weights, minlength=len(first))
    region_diamond_g = np.bincount(region, diamond_g[parent] * weights, minlength=len(first))
    region_copper_g = np.bincount(region, copper_g_mm3[parent] * volume_mm3, minlength=len(first))
    if not np.isclose(region_diamond_mm3.sum(), design.metrics["volume_mm3"], rtol=1e-8, atol=1e-9):
        raise ConfigError("STEP export diamond volume does not match the verified result.")
    if not np.isclose(region_diamond_g.sum(), design.metrics["mass_g"], rtol=1e-8, atol=1e-9):
        raise ConfigError("STEP export diamond mass does not match the verified result.")

    properties = {"kappa": "mean_kappa_W_mK", "rho": "mean_rho_kg_m3", "cp": "mean_cp_J_kgK",
                  "cte_ppm": "mean_cte_ppm_K"}
    def mean_properties(cells, volumes):
        return {column: float(np.average(design.fields[key][cells], weights=volumes))
                for key, column in properties.items()}

    rows, connectivity = [], []
    with (target / STEP_FILE).open("w", encoding="ascii", newline="\n") as output:
        writer = _StepWriter(output)
        for component, cell in zip(region_ids, first, strict=True):
            source = int(parts[cell])
            value = float(fraction[parent[cell]])
            material = "Matrix" if value == 0 else "DiamondComposite"
            if value == 1.0:
                material = "PureDiamond"
            name = f"P{source:03d}_R{component + 1:04d}_{material}"
            faces = boundary_faces[by_boundary[boundary_offsets[component]:boundary_offsets[component + 1]]]
            cells = by_cell[cell_offsets[component]:cell_offsets[component + 1]]
            source_members = np.unique(parent[cells])
            volume = float(volume_mm3[cells].sum())
            body = _solid_boundary(points, faces, volume)
            writer.solid(name, points, body)
            rows.append({
                "solid_id": name, "source_part_id": source, "source_part_name": originals[source]["name"],
                "role": "heatsink", "representation": "material_mesh", "diamond_volume_fraction": value,
                "volume_mm3": volume, "diamond_budget_volume_mm3": float(region_diamond_mm3[component]),
                "diamond_solid_volume_mm3": float(region_solid_diamond_mm3[component]),
                "diamond_mass_g": float(region_diamond_g[component]),
                "matrix_mass_g": float(region_copper_g[component]),
                "source_tetrahedra": len(source_members),
                "excluded_heatsink_source_tetrahedra": int(np.count_nonzero(voxel[source_members] < 0)),
                "triangular_faces": len(faces), "internal_shells": len(body.cavity_faces),
                **mean_properties(parent[cells], volume_mm3[cells]),
            })
            local_voxels = voxel[parent[cells]]
            for idx in np.unique(local_voxels[local_voxels >= 0]):
                member = cells[local_voxels == idx]
                connectivity.append({"solid_id": name, "voxel_id": int(idx),
                                     "tetrahedra": len(np.unique(parent[member])),
                                     "volume_mm3": float(volume_mm3[member].sum())})
        if native_bodies:
            append_native_records(output, native, writer.record, native_bodies)
        writer.finish()

    mesh_count = len(rows)
    design_geometry = np.bincount(parts, volume_mm3)
    native_by_part = {}
    native_volume_by_part = {}
    for body in native_bodies:
        source = body["source_part_id"]
        is_matrix = body["matrix"]
        native_volume = body["volume_mm3"]
        native_volume_by_part[source] = native_volume_by_part.get(source, 0.0) + native_volume
        if source not in native_by_part:
            cells = (cad.excluded_heatsink_cells[source] if is_matrix
                     else np.flatnonzero(cad.mesh.entity == source))
            native_by_part[source] = mean_properties(cells, cad.V[cells])
        rows.append({
            "solid_id": body["solid_id"], "source_part_id": source, "source_part_name": originals[source]["name"],
            "role": setup.parts[source].role, "representation": "native_cad", "diamond_volume_fraction": 0,
            "volume_mm3": native_volume, "diamond_budget_volume_mm3": 0, "diamond_solid_volume_mm3": 0,
            "diamond_mass_g": 0,
            "matrix_mass_g": native_volume * cad.composites[str(source)].rho_Cu * 1e-6 if is_matrix else "",
            "source_tetrahedra": "", "excluded_heatsink_source_tetrahedra": "",
            "triangular_faces": "", "internal_shells": "",
            **native_by_part[source],
        })

    with (target / REGION_FILE).open("w", encoding="utf-8", newline="") as stream:
        table = csv.DictWriter(stream, list(rows[0]))
        table.writeheader()
        table.writerows(rows)
    with (target / VOXEL_FILE).open("w", encoding="utf-8", newline="") as stream:
        table = csv.DictWriter(stream, ["solid_id", "voxel_id", "tetrahedra", "volume_mm3"])
        table.writeheader()
        table.writerows(connectivity)

    part_geometry = []
    for source, original in originals.items():
        native_volume = native_volume_by_part.get(source, 0.0)
        material_volume = float(design_geometry[source]) if source < len(design_geometry) else 0.0
        modeled = native_volume + material_volume
        cad_volume = float(original["volume_mm3"])
        reference = setup.parts[source].role == "fluid"
        part_geometry.append({
            "source_part_id": source, "source_part_name": original["name"],
            "source_cad_volume_mm3": cad_volume, "step_volume_mm3": None if reference else modeled,
            "verified_mesh_volume_mm3": None if reference else float(cad.V[cad.mesh.entity == source].sum() * 1e9),
            "native_step_volume_mm3": native_volume, "material_mesh_volume_mm3": material_volume,
            "volume_difference_mm3": None if reference else modeled - cad_volume,
            "relative_volume_difference": None if reference else (modeled - cad_volume) / cad_volume,
            "native_matrix_above_z_mm": limits.get(source),
            "included": not reference,
        })
    return {
        "file": STEP_FILE, "region_table": REGION_FILE, "region_voxel_table": VOXEL_FILE,
        "format": "ISO 10303-214 AP214 advanced B-rep solids", "units": "mm",
        "geometry": "native CAD for fixed parts and matrix above a design-Z plane; closed conformal "
                    "tetrahedral boundaries for the material domain, with curved faces in that domain faceted",
        "fluid_policy": "source coolant is a reference domain and is excluded from the construction solids",
        "fraction_policy": "exact evaluated fractions, with no rounding or extra quantization",
        "grouping": "face-connected tetrahedra of one source part and one physical diamond fraction",
        "region_property_basis": "volume-weighted values from the verified FEM field for each region",
        "solid_count": len(rows), "material_solid_count": mesh_count, "native_solid_count": len(native_bodies),
        "boundary_triangles": len(boundary_faces),
        "internal_shell_count": sum(r["internal_shells"] for r in rows[:mesh_count]),
        "diamond_volume_mm3": float(region_diamond_mm3.sum()),
        "diamond_solid_volume_mm3": float(region_solid_diamond_mm3.sum()),
        "diamond_mass_g": float(region_diamond_g.sum()), "parts": part_geometry,
    }


def write_step(target: Path, design) -> dict:
    """Export material bodies and traceability tables from the same solved element field."""
    cad = design.backend.inner
    fraction = np.asarray(design.cell_v)
    if fraction.shape != cad.mesh.entity.shape or not np.all(np.isfinite(fraction)):
        raise ConfigError("STEP export could not identify a physical fraction for every mesh cell.")
    expected_v = np.zeros_like(cad.V)
    expected_v[cad.hs] = design.backend.cell_design(design.v)
    if not np.array_equal(fraction, expected_v) or np.any((fraction < 0) | (fraction > 1)):
        raise ConfigError("STEP export fractions do not match the verified design cells.")
    fraction = np.where(fraction == 0, 0.0, fraction)
    metadata = read_metadata(design.case)
    setup = cad_setup(design.cfg, metadata)
    originals = {int(p["id"]): p for p in metadata["solids"]}
    native_policy, limits = {}, {}
    for tag, part in setup.parts.items():
        if part.role != "heatsink":
            native_policy[tag] = part.role != "fluid"
        else:
            limit = part.design_z_max_mm
            if limit is not None and originals[tag]["bounds_mm"][5] - limit > 1e-6:
                limits[tag] = float(limit)
                native_policy[tag] = float(limit)
            else:
                native_policy[tag] = False

    with TemporaryDirectory(prefix="thego-native-step-") as scratch:
        intermediate = Path(scratch) / "native.step"
        bodies = native_regions(design.case, intermediate, native_policy) if any(policy is not False for policy in native_policy.values()) else []
        return _write_regions(target, design, intermediate, bodies, limits, setup, originals, fraction)
