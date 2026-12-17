"""Physical wall and boundary fields. All maps use outward solid heat as positive."""

from __future__ import annotations

import hashlib
import re

import numpy as np
from scipy.spatial import cKDTree

from optimizer.cht.analyzer_mesh import area_average, face_geometry, header
from optimizer.cht.analyzer_vtu import geometry
from optimizer.cht.binding import digest
from optimizer.cht.foam_data import mesh_list, patch_values
from optimizer.cht.shared_mesh import require

from .foam_source import npz, safe_name
from .types import Field


def _associate(expected, actual):
    """Only allow provably bijective patch-centre matching in mm."""
    require(expected.shape == actual.shape and np.isfinite(actual).all(), "Wall sample count mismatch.")
    tree = cKDTree(actual)
    d, ids = tree.query(expected, k=2)
    require(
        (d[:, 0] < 1e-6).all() and (d[:, 1] > 1e-6).all() and len(np.unique(ids[:, 0])) == len(expected),
        "Ambiguous or mismatched wet-wall correspondence.",
    )
    return ids[:, 0]


def wall_geometry(src):
    path = src.path(src.study / "mother.npz")
    if src.binding.get("mesh_kind") == "shared-tet":
        require(digest(path) == src.binding["mother_sha256"], "Different wet-wall mother grid.")
    mesh = npz(path, ["points_mm", "tetrahedra", "entity"])
    points, cells, tags = mesh["points_mm"], mesh["tetrahedra"], mesh["entity"]
    require(
        points.ndim == 2
        and points.shape[1] == 3
        and np.isfinite(points).all()
        and cells.dtype.kind in "iu"
        and cells.ndim == 2
        and cells.shape[1] == 4
        and tags.shape == (len(cells),)
        and tags.dtype.kind in "iu"
        and (cells >= 0).all()
        and (cells < len(points)).all(),
        "Bad mother mesh.",
    )
    frozen = npz(src.path(src.work / "frozen-wall.npz"), ["areas", "wall_faces", "h", "tref"])
    faces = frozen["wall_faces"]
    require(
        faces.dtype.kind in "iu"
        and faces.ndim == 2
        and faces.shape[1] == 3
        and (faces >= 0).all()
        and (faces < len(points)).all(),
        "Bad wet-wall face topology.",
    )
    xyz, area, _ = face_geometry(points, faces)
    require(np.allclose(area * 1e-6, frozen["areas"], rtol=2e-5, atol=1e-13), "Inconsistent wet-wall areas.")
    # Shared meshes may inherit fluid-side vertex order. Reconstruct the
    # outward solid normal from an unambiguous exterior triangle and its owner.
    body = geometry(points, cells)
    base = len(points)

    def codes(indices):
        return np.sort(indices, axis=1).astype(np.int64) @ [base * base, base, 1]

    outer = codes(body.surface)
    query = codes(faces)
    order = outer.argsort()
    require(len(np.unique(query)) == len(query), "Repeated wet-wall triangle.")
    indices = np.searchsorted(outer[order], query)
    require(
        (indices < len(outer)).all() and np.array_equal(outer[order[indices]], query),
        "Wet-wall triangles are not exterior faces of the mother grid.",
    )
    owners = body.samples[order[indices]]
    _, _, normals = face_geometry(points, faces)
    inward = np.einsum("ij,ij->i", normals, body.xyz[owners] - xyz) > 0
    normals[inward] *= -1
    return points, faces, xyz, area, frozen, normals, tags[owners]


def _verify_wet_patches(src, names, lengths, expected, weights, normals):
    """Check the order and side of the native heat flux before applying a saved map."""
    groups = src.groups(src.air)
    points = mesh_list(src.mesh_file(src.air, "points")) * 1000
    rows = mesh_list(src.mesh_file(src.air, "faces"), np.int64)
    chunks = []
    for key, count in zip(names, lengths, strict=True):
        meta = groups[key]
        start = int(meta["startFace"])
        require(start >= 0 and count == int(meta["nFaces"]), f"Wrong wet patch length for {key}.")
        chunks.append(rows[start : start + count])
    selected = np.concatenate(chunks)
    faces = selected[:, 1:]
    require(
        len(faces) == len(expected)
        and faces.shape[1] in (3, 4)
        and (selected[:, 0] == faces.shape[1]).all()
        and (faces >= 0).all()
        and (faces < len(points)).all(),
        "Invalid native wet-patch geometry.",
    )
    xyz, area, fluid_normals = face_geometry(points, faces)
    require(
        np.allclose(xyz, expected, rtol=0, atol=2e-6)
        and np.allclose(area * 1e-6, weights, rtol=2e-5, atol=1e-13)
        and np.allclose(fluid_normals, -normals, rtol=0, atol=2e-5),
        "OpenFOAM wet-patch location, face order, area or normal changed.",
    )


def _powers(src, xyz, areas, faces, frozen, solid_tags, points, normals):
    """Sum patch heat flux times native face areas, then verify the saved CSV independently."""
    if src.binding.get("mesh_kind") == "shared-tet":
        groups = src.binding["wet"]
        address = src.path(src.study / "wet-addressing.npz")
        if src.air is None or not groups:
            raise ValueError("Missing wet patch identity.")
        lengths, names, maps, weights, labels = [], [], [], [], []
        db = {tuple(sorted(row)): idx for idx, row in enumerate(faces.tolist())}
        for entry in groups:
            name = safe_name(entry["patch"])
            mapping = npz(address, [name + "_faces", name + "_area"])
            ids = [db[tuple(sorted(tri))] for tri in mapping[name + "_faces"].tolist()]
            names.append(name)
            lengths.append(len(ids))
            maps.extend(ids)
            weights.append(mapping[name + "_area"])
            labels.extend([src.binding["tags"][entry["solid"]]] * len(ids))
        index, weight = np.array(maps), np.concatenate(weights)
        require(np.array_equal(np.sort(index), np.arange(len(xyz))), "Invalid shared wall association.")
        tags = np.empty(len(xyz), int)
        tags[index] = labels
        centers = xyz[index]
    else:
        geom = npz(
            src.path(src.study / "wall-geometry.npz"),
            ["patches", "lengths", "inverse", "areas", "entities", "wall_faces", "centres"],
        )
        require(np.array_equal(geom["wall_faces"], faces), "Wet-wall geometry differs from frozen faces.")
        names, lengths = geom["patches"].tolist(), geom["lengths"].tolist()
        index, weight, tags = geom["inverse"], geom["areas"], geom["entities"]
        require(
            index.dtype.kind in "iu"
            and (index >= 0).all()
            and (index < len(xyz)).all()
            and len(index) == 3 * len(xyz)
            and (np.bincount(index, minlength=len(xyz)) == 3).all(),
            "Expected three distinct strict faces per wet triangle.",
        )
        vertices = points[faces]
        children = (5 / 24) * vertices.sum(axis=1)[:, None, :] + (3 / 8) * vertices
        centers = geom["centres"] * 1000
        mapped = _associate(centers, children.reshape(-1, 3)) // 3
        require(np.array_equal(index, mapped), "Wet-wall subface location differs from its parent.")
        require(
            all(isinstance(n, int) and n > 0 for n in lengths) and sum(lengths) == len(index),
            "Wrong wet-wall patch lengths.",
        )
        expected = np.repeat(
            [src.binding["tags"][src.groups(src.air)[safe_name(n)]["sampleRegion"]] for n in names], lengths
        )
        require(np.array_equal(tags[index], expected), "Wet-wall patch owner mismatch.")
    require(np.array_equal(solid_tags, tags), "Wet-wall faces do not belong to the declared solids.")
    require(
        len(index) == sum(lengths)
        and min(lengths) > 0
        and (weight > 0).all()
        and np.allclose(np.bincount(index, weight), areas * 1e-6, rtol=2e-5, atol=1e-13),
        "Inconsistent wet-wall transfer weights.",
    )
    result = {}
    verified = False
    for field, name, sign in [("wallHeatFlux", "q_conv", 1), ("qr", "q_rad", -1)]:
        if field == "qr" and src.conditions.get("radiation") is False:
            result[name] = np.zeros(len(xyz))
            continue
        p = src.raw(src.air, field, optional=True)
        if p is not None:
            if not verified:
                _verify_wet_patches(src, names, lengths, centers, weight, normals[index])
                verified = True
            text = p.read_text()
            header(text, field, f"{src.step}/{src.air}")
            flux = np.concatenate(
                [patch_values(text, patch, count) for patch, count in zip(names, lengths, strict=True)]
            )
            result[name] = np.bincount(index, weight * flux * sign)
    path = src.path(src.work / "wet-wall.csv", optional=True)
    if path:
        with path.open() as f:
            columns = f.readline().strip().split(",")
            require(
                columns
                in [
                    ["x", "y", "z", "h", "Tref"],
                    ["x", "y", "z", "h", "Tref", "entity", "area_m2", "q_conv_W", "q_rad_W"],
                ],
                "Unsupported wet-wall units or columns.",
            )
            rows = np.loadtxt(f, delimiter=",", ndmin=2)
        require(rows.shape == (len(xyz), len(columns)) and np.isfinite(rows).all(), "Invalid wet-wall data.")
        rows = rows[_associate(xyz, rows[:, :3] * 1000)]
        require(
            np.allclose(rows[:, 3], frozen["h"], rtol=1e-8)
            and np.allclose(rows[:, 4], frozen["tref"], rtol=1e-8),
            "Different frozen wall data.",
        )
        if len(columns) == 9:
            require(
                np.array_equal(rows[:, 5], tags)
                and (rows[:, 6] > 0).all()
                and np.allclose(rows[:, 6], areas * 1e-6, rtol=2e-5, atol=1e-13),
                "Different wall entities or areas.",
            )
            for name, col in (("q_conv", 7), ("q_rad", 8)):
                if name in result:
                    require(
                        np.allclose(result[name], rows[:, col], rtol=1e-7, atol=1e-10),
                        f"{name}: patch heat and wet-wall power differ.",
                    )
                result[name] = rows[:, col]
    for name, key in [("q_conv", "convection_W"), ("q_rad", "radiation_W")]:
        if name in result and key in src.audit:
            require(
                np.isclose(result[name].sum(), src.audit[key], rtol=1e-7, atol=1e-6),
                f"{key} differs from the thermal audit.",
            )
    if "q_conv" in result and "q_rad" in result:
        result["q_total"] = result["q_conv"] + result["q_rad"]
    return result, tags


def wall(src, field, solid=None):
    points, faces, xyz, area, frozen, normals, tags = wall_geometry(src)
    shared = src.binding.get("mesh_kind") == "shared-tet"
    radiating = src.conditions.get("radiation")
    method = "shared conduction" if shared else "strict limited convection"
    method += {True: " + linearized radiation", False: " (radiation off)"}.get(
        radiating, " (radiation unknown)"
    )
    basis = method
    extra = dict(zip(("nx", "ny", "nz"), normals.T, strict=True))
    extra["entity"] = tags
    if field in ("h", "Tref"):
        values = frozen["h" if field == "h" else "tref"]
        require((values > 0).all(), "Invalid effective h or reference temperature.")
        unit = "W/(m²·K)" if field == "h" else "K"
        law = "(k + cp αt)/d" if shared else "area mean of max(qconv/max(Twall − Tamb, 1 K), 0.5)"
        note = (
            "Frozen wall · "
            + method
            + " · "
            + law
            + (" + 4εσTwall³" if radiating else "")
            + ". Tref is the linearization reference."
        )
    else:
        powers, tags = _powers(src, xyz, area, faces, frozen, tags, points, normals)
        require(field in powers, "Required heat components are unavailable.")
        extra.update({k + "_W": v for k, v in powers.items()})
        values = powers[field] / (area * 1e-6)
        unit = "W/m²"
        note = "Positive out of solid · per-face power in W · area in mm²."
        basis = "heat leaving the solid"
    selected = np.arange(len(tags)) if not solid else np.flatnonzero(tags == src.tags[solid])
    require(len(selected) > 0, "Solid does not have a wet-wall region.")
    faces, xyz, normals = faces[selected], xyz[selected], normals[selected]
    ids, indices = np.unique(faces.ravel(), return_inverse=True)
    # A different wet-patch owner cannot silently compare against this wall.
    topology = hashlib.sha256()
    for tag in sorted(set(tags[selected].tolist())):
        region = next(k for k, v in src.tags.items() if v == tag)
        subset = tags[selected] == tag
        topology.update(oriented_hash(xyz[subset], normals[subset], dict(type=region)).encode())
    return Field(
        xyz,
        values[selected],
        unit,
        "face",
        weights=area[selected],
        points=points[ids],
        ids=selected,
        triangles=indices.reshape(-1, 3),
        samples=np.repeat(np.arange(len(faces))[:, None], 3, axis=1),
        extras={k: v[selected] for k, v in extra.items()},
        basis=basis,
        note=note,
        topology=topology.hexdigest(),
    )


def port_geometry(src, region):
    return mesh_list(src.mesh_file(region, "points")) * 1000, mesh_list(src.mesh_file(region, "faces"), np.int64)


def patch_mesh(src, region, patch, geometry=None):
    meta = src.groups(region)[patch]
    start = int(meta["startFace"])
    n = int(meta["nFaces"])
    points, ff = geometry or port_geometry(src, region)
    faces = ff[start : start + n, 1:]
    require(
        start >= 0
        and len(faces) == n
        and n > 0
        and faces.shape[1] in (3, 4)
        and (ff[start : start + n, 0] == faces.shape[1]).all()
        and (faces >= 0).all()
        and (faces < len(points)).all(),
        "Invalid patch mesh.",
    )
    ids, inverse = np.unique(faces.ravel(), return_inverse=True)
    points, faces = points[ids], inverse.reshape(faces.shape)
    xyz, area, normals = face_geometry(points, faces)
    return points, faces, xyz, area, normals, meta


def pressure_reference(src):
    path = src.raw(src.air, "p_rgh", optional=True) if src.air else None
    if path:
        text = path.read_text()
        header(text, "p_rgh", f"{src.step}/{src.air}")
        value = re.search(r"\boutlet\s*\{[^{}]*?\bp\s+uniform\s+([0-9.+eE-]+)\s*;", text)
        if value and np.isfinite(float(value[1])):
            return f"outlet {float(value[1]):.12g} Pa"
    return None


def port_pressures(src):
    groups = src.groups(src.air)
    inlet = [name for name in groups if name.lower().startswith("inlet")]
    outlet = [name for name in groups if name.lower().startswith("outlet")]
    if not inlet or not outlet:
        return {}
    values = {}
    geometry = port_geometry(src, src.air)
    text = src.raw(src.air, "p").read_text()
    header(text, "p", f"{src.step}/{src.air}")
    for key in inlet + outlet:
        _, _, _, area, _, _ = patch_mesh(src, src.air, key, geometry)
        p = patch_values(text, key, len(area), 1)
        values[key] = area_average(p, area)
    result = {f"port_{name}_Pa": v for name, v in values.items()}
    if len(inlet) == len(outlet) == 1:
        result["pressure_drop_Pa"] = values[inlet[0]] - values[outlet[0]]
        result["pressure_ports"] = inlet[0] + " − " + outlet[0] + " · area weighted"
    else:
        result["pressure_ports"] = "Multiple ports · select an inlet and outlet explicitly."
    return result


def oriented_hash(xyz, normals, meta):
    order = np.lexsort(xyz.T[::-1])
    sha = hashlib.sha256(np.round(normals[order] * 1e8).astype("<i8").tobytes())
    sha.update(str((meta["type"], meta.get("sampleRegion"), meta.get("samplePatch"))).encode())
    return sha.hexdigest()
