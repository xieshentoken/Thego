"""Project audited solid temperatures onto the bonded structural tetrahedra."""
import re

import numpy as np

from .foam_data import field_values, mesh_list
from .shared_mesh import labels, require, tetrahedra, triangle_faces
from .transfer import child_addresses


def scalar(path, count, dimensions):
    text = path.read_text()
    location = re.search(r'\blocation\s+"([^"]+)"\s*;', text)
    if location:
        require(location[1] == f"{path.parent.parent.name}/{path.parent.name}",
                f"{path.name}: field belongs to another region or time.")
    dims = re.search(r"\bdimensions\s*\[([^\]]+)\]\s*;", text)
    require(dims and dims[1].split() == dimensions.split(), f"{path.name}: invalid field dimensions.")
    require(re.search(r"\bobject\s+" + re.escape(path.name) + r"\s*;", text)
            and re.search(r"\bclass\s+volScalarField\s*;", text), "Expected a solid volume scalar field.")
    return field_values(text, "internalField", count)


def hex_geometry(mesh, count):
    """Integrate face pyramids about an interior point, independent of cell order."""
    points = mesh_list(mesh / "points")
    faces = mesh_list(mesh / "faces", np.int64)
    owner, neighbour = labels(mesh, "owner"), labels(mesh, "neighbour")
    require(faces.shape == (len(owner), 5) and (faces[:, 0] == 4).all()
            and (faces[:, 1:] >= 0).all() and (faces[:, 1:] < len(points)).all(),
            "Expected valid quadrilateral faces.")
    ids = np.r_[owner, neighbour]
    require(((ids >= 0) & (ids < count)).all() and (np.bincount(ids, minlength=count) == 6).all(),
            "Invalid strict cell topology.")
    vertices = faces[:, 1:]
    mid = points[vertices].mean(axis=1)
    origin = np.column_stack([np.bincount(ids, np.r_[a, a[:len(neighbour)]]) for a in mid.T]) / 6
    volume, moment = np.zeros(count), np.zeros((count, 3))
    for addresses in (owner, neighbour):
        for start in range(0, len(addresses), 65536):
            block = slice(start, min(len(addresses), start + 65536))
            cells = addresses[block]
            base = origin[cells]
            centre = mid[block] - base
            corners = points[vertices[block]] - base[:, None, :]
            following = np.roll(corners, -1, axis=1)
            weights = np.abs(np.einsum("ijk,ik->ij", np.cross(corners, following), centre)) / 6
            offset = np.einsum("ij,ijk->ik", weights, corners + following + centre[:, None, :]) / 4
            np.add.at(volume, cells, weights.sum(axis=1))
            np.add.at(moment, cells, offset)
    require((volume > 0).all(), "Invalid strict cell volumes.")
    return origin + moment / volume[:, None], volume


def addressing(grid, tag, mesh, count, native):
    points = grid.points_mm * 1e-3
    if native is not None:
        require(native.dtype.kind in 'iu' and native.shape == (count,) and
                np.array_equal(np.sort(native), np.flatnonzero(grid.entity == tag)),
                "Shared mesh addressing is not a bijection.")
        cells = tetrahedra(triangle_faces(mesh), labels(mesh, "owner"), labels(mesh, "neighbour"))
        xyz = mesh_list(mesh / "points")[cells]
        expected = points[grid.tetrahedra[native]]
        # Compare all four vertices without relying on local winding.
        distances = np.linalg.norm(xyz[:, :, None] - expected[:, None, :], axis=3)
        require((distances.min(axis=2) < 1e-10).all() and (distances.min(axis=1) < 1e-10).all(),
                "Shared mesh cell coordinates changed.")
        volume = np.abs(np.linalg.det(xyz[:, 1:] - xyz[:, :1])) / 6
        return native, np.full((count, 4), .25), volume

    centres, volume = hex_geometry(mesh, count)
    # Smoothing displaces internal vertices, sometimes beyond a thin parent.
    # Recover the unique child identity, then use its reference centroid on
    # the mother mesh. Actual CFD volumes remain the integration weights.
    parent, corner = child_addresses(grid, tag, centres)
    weights = np.full((count, 4), 23 / 144)
    weights[np.arange(count), corner] += 13 / 36
    return parent, weights, volume


def project(grid, chunks):
    """Lumped L2 projection. Assemble per solid first, then enforce a common interface T."""
    size = len(grid.points_mm)
    mass, load = np.zeros(size), np.zeros(size)
    low, high = np.full(size, np.inf), np.full(size, -np.inf)
    regions, seen = {}, set()
    for name, tag, parent, shape, volume, values in chunks:
        require(tag not in seen and len(values) and (values > 0).all() and np.isfinite(values).all(),
                f"{name}: repeated solid or invalid absolute temperature.")
        seen.add(tag)
        require(np.array_equal(np.unique(parent), np.flatnonzero(grid.entity == tag)),
                f"{name}: missing or foreign parent cells.")
        cells = grid.tetrahedra[parent]
        weights = volume[:, None] * shape
        local_mass = np.bincount(cells.ravel(), weights.ravel(), minlength=size)
        local_load = np.bincount(cells.ravel(), (weights * values[:, None]).ravel(), minlength=size)
        mask = local_mass > 0
        local = local_load[mask] / local_mass[mask]
        low[mask] = np.minimum(low[mask], local)
        high[mask] = np.maximum(high[mask], local)
        mass += local_mass
        load += local_load
        regions[name] = dict(cells=len(values), nodes=int(mask.sum()), min_K=float(values.min()),
                             max_K=float(values.max()))
    require(seen == set(grid.entity) and np.all(mass > 0) and np.isfinite(load).all(),
            "Incomplete solid or node coverage.")
    nodal = load / mass
    for name, _, parent, shape, volume, values in chunks:
        reconstructed = np.sum(nodal[grid.tetrahedra[parent]] * shape, axis=1)
        residual = reconstructed - values
        regions[name].update(max_abs_error_K=float(np.abs(residual).max()),
                             rms_error_K=float(np.sqrt(np.average(residual**2, weights=volume))))
    return nodal, dict(method="volume_lumped_P1", regions=regions, coverage=1.0,
                       max_interface_spread_K=float((high - low).max()),
                       volume_mean_shift_K=float((mass @ nodal - load.sum()) / mass.sum()))


def from_checkpoint(backend, study, work, binding, audit, design, conductivity, capture=None):
    grid = backend.mesh
    stamp = str(audit["iteration"])
    shared = binding.get("mesh_kind") == "shared-tet"
    chunks = []
    with np.load(study / "mother.npz", allow_pickle=False) as data:
        for name in binding["solids"]:
            tag = binding["tags"][name]
            count = binding["cell_counts" if shared else "hex_counts"][name]
            native = data["native_" + name] if shared else None
            parent, shape, volume = addressing(grid, tag, work / "constant" / name / "polyMesh", count, native)
            ids = grid.entity == tag
            require(np.isclose(volume.sum(), backend.V[ids].sum(), rtol=1e-6, atol=1e-20),
                    f"{name}: solid volume changed.")
            folder = work / stamp / name
            values = scalar(folder / "T", count, "0 0 0 1 0 0 0")
            if name in design and conductivity is not None:
                actual = scalar(folder / "betavSolid", count, "0 0 0 0 0 0 0")
                require(np.allclose(actual, conductivity[parent], rtol=1e-8, atol=1e-9),
                        f"{name}: OpenFOAM conductivity does not match this recipe.")
            if capture is not None:
                prefix = f"r{len(chunks)}_"
                for key, array in (("parent", parent), ("shape", shape), ("volume", volume), ("T_K", values)):
                    capture[prefix + key] = array
                if name in design and conductivity is not None:
                    capture[prefix + "writeback"] = actual
            chunks.append((name, tag, parent, shape, volume, values))
    nodal, report = project(grid, chunks)
    peaks = audit.get("chip_peaks_K") or {audit.get("region"): audit["peak_K"]}
    require(np.isclose(max(peaks.values()), audit["peak_K"], atol=1e-5, rtol=0),
            "Inconsistent peak audit.")
    for name, peak in peaks.items():
        require(np.isclose(report["regions"][name]["max_K"], peak, atol=1e-5, rtol=0),
                f"{name}: temperature differs from the checkpoint audit.")
    return nodal, report
