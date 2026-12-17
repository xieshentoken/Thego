"""Undeformed C3D4 boundary groups and bonded nodal traction recovery.

The solver stores material stresses, not point contact forces.  Integrate only
the elements of each body, preserving their interface jump.  Every quantity
is in the input deck system (mm, MPa, N).
"""

from __future__ import annotations

from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ..cad_mesh import CadMesh, entity_interfaces, tetrahedron_faces
from ..cht.shared_mesh import require


@dataclass(frozen=True)
class Patch:
    tag: int
    other: int | None
    faces: np.ndarray
    owners: np.ndarray
    neighbors: np.ndarray
    area: np.ndarray
    normal: np.ndarray
    nodes: np.ndarray

    @property
    def planar(self):
        return bool(np.all(self.normal @ self.normal[0] > 1 - 1e-10))

    def weights(self):
        local = np.searchsorted(self.nodes, self.faces)
        return np.bincount(local.ravel(), np.repeat(self.area / 3, 3))


def volumes(mesh: CadMesh):
    def determinants(cells):
        tet = mesh.points_mm[cells]
        return np.linalg.det(tet[:, 1:] - tet[:, :1])

    if len(mesh.tetrahedra) >= 200000:
        with ThreadPoolExecutor(max_workers=4) as pool:
            det = np.concatenate(list(pool.map(determinants, np.array_split(mesh.tetrahedra, 32))))
    else:
        det = determinants(mesh.tetrahedra)
    require(np.isfinite(det).all() and (det != 0).all(), "Invalid or degenerate C3D4 element.")
    return abs(det) / 6


def _components(tri, tags, mates, normals):
    """Connect via entire edges, within the same entity pair and surface.

    Split creases. Smooth external surfaces remain selectable as one patch.
    Bent interfaces may still be viewed, but do not define one nodal normal.
    """
    edges = np.sort(tri[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
    bits = int(edges.max(initial=0)).bit_length()
    width = int(max(tags.max(initial=0), mates.max(initial=0))).bit_length()
    if len(edges) >= 200000 and 2 * (bits + width) <= 63:
        # Lexicographic (tag, mate, edge), preserving ties on non-manifold edges.
        codes = ((tags.astype(np.int64) << width) | mates).repeat(3)
        codes = (((codes << bits) | edges[:, 0]) << bits) | edges[:, 1]
        order = np.argsort(codes, kind="stable")
        del codes
    else:
        order = np.lexsort((edges[:, 1], edges[:, 0], mates.repeat(3), tags.repeat(3)))
    rows = order // 3
    i, j = rows[:-1], rows[1:]
    adjacent = (
        (edges[order[:-1]] == edges[order[1:]]).all(axis=1) & (tags[i] == tags[j]) & (mates[i] == mates[j])
    )
    i, j = i[adjacent], j[adjacent]
    smooth = np.einsum("ij,ij->i", normals[i], normals[j]) > np.cos(np.deg2rad(20))
    graph = coo_matrix(
        (np.ones(smooth.sum(), dtype=bool), (i[smooth], j[smooth])), shape=(len(tri), len(tri))
    )
    _, labels = connected_components(graph, directed=False)
    yield from np.split(np.argsort(labels, kind="stable"), np.cumsum(np.bincount(labels))[:-1])


def patches(mesh: CadMesh, names: dict, volume: np.ndarray, *, faces=None):
    """Use solved connectivity. A split contact has no common face IDs."""
    exterior, owner, pairs = faces if faces is not None else tetrahedron_faces(mesh, packed=True)
    shared = entity_interfaces(mesh, pairs)
    tri = np.vstack((exterior, shared[:, :3]))
    # A geometrically smaller layer is the default observation side.
    sizes = {tag: volume[mesh.entity == tag].sum() for tag in names}
    ranks = sorted(names, key=lambda tag: (float(f"{sizes[tag]:.12g}"), names[tag]))
    order = np.empty(len(mesh.entity), dtype=np.int64)
    for rank, tag in enumerate(ranks):
        order[mesh.entity == tag] = rank
    cells = shared[:, 3:].copy()
    invert = order[cells[:, 0]] > order[cells[:, 1]]
    cells[invert] = cells[invert, ::-1]
    owners = np.r_[owner, cells[:, 0]]
    peers = np.r_[np.full(len(owner), -1), cells[:, 1]]
    tags = mesh.entity[owners]
    mates = np.r_[np.zeros(len(owner), dtype=int), mesh.entity[cells[:, 1]]]
    p = mesh.points_mm[tri]
    cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    area = np.linalg.norm(cross, axis=1) / 2
    require(np.isfinite(area).all() and (area > 0).all(), "Invalid C3D4 face.")
    n = cross / (2 * area[:, None])
    inward = np.einsum("ij,ij->i", n, mesh.points_mm[mesh.tetrahedra[owners]].mean(1) - p[:, 0]) > 0
    n[inward] *= -1
    tri[inward] = tri[inward, ::-1]
    s = slice(len(owner), None)
    opposite = mesh.points_mm[mesh.tetrahedra[cells[:, 1]]].mean(1)
    require(
        (np.einsum("ij,ij->i", n[s], opposite - p[s, 0]) > 0).all(), "Overlapping solids at a shared face."
    )
    for ix in _components(tri, tags, mates, n):
        yield Patch(
            int(tags[ix[0]]),
            int(mates[ix[0]]) or None,
            tri[ix],
            owners[ix],
            peers[ix],
            area[ix],
            n[ix],
            np.unique(tri[ix]),
        )


def unavailable_nodes(mesh: CadMesh, boundaries, blocked):
    """A shared node must carry exactly two bodies and one interface patch."""
    count = np.zeros(len(mesh.points_mm), dtype=np.int32)
    for tag in np.unique(mesh.entity):
        count[np.unique(mesh.tetrahedra[mesh.entity == tag])] += 1
    incidence = np.zeros_like(count)
    for patch in boundaries:
        if patch.other is not None:
            incidence[patch.nodes] += 1
    return (count != 2) | (incidence != 1) | blocked


def _forces(mesh, stress, tag, nodes):
    """f_i = V σ grad N_i.  The oriented opposite face gives V grad N_i."""
    mask = mesh.entity == tag
    c = mesh.tetrahedra[mask]
    s = stress[mask]  # XX, YY, ZZ, XY, YZ, ZX, as stored by results.read
    tensor = s[:, [0, 3, 5, 3, 1, 4, 5, 4, 2]].reshape(-1, 3, 3)
    p = mesh.points_mm[c]
    total = np.zeros_like(mesh.points_mm, dtype=float)
    for j in range(4):
        a, b, d = (p[:, (j + offset) % 4] for offset in (1, 2, 3))
        normal = np.cross(b - a, d - a) / 6
        normal[np.einsum("ij,ij->i", normal, p[:, j] - a) < 0] *= -1
        np.add.at(total, c[:, j], np.einsum("nij,nj->ni", tensor, normal))
    return total[nodes]


def bonded(mesh: CadMesh, stress, patch: Patch, unavailable, side: int):
    """Nodal traction, shear, normal, and both-body equilibrium residual."""
    require(patch.other is not None and side in (0, 1), "Select a bonded interface and its side.")
    require(patch.planar, "No unique surface normal for recovery on this patch.")
    require(
        not unavailable[patch.nodes].any(),
        "Load, restraint or junction at this interface prevents full force recovery.",
    )
    weights = patch.weights()
    n = patch.normal[0] * (1 if side == 0 else -1)
    fa = _forces(mesh, stress, patch.tag, patch.nodes)
    fb = _forces(mesh, stress, patch.other, patch.nodes)
    residual = np.linalg.norm(fa + fb, axis=1)
    # Do not assign an unresolved external load to the bonded interface.
    scale = np.linalg.norm(fa, axis=1) + np.linalg.norm(fb, axis=1)
    require(
        np.all(residual <= 1e-5 + scale * 1e-5),
        f"Unbalanced interface forces. Largest residual {residual.max():.6g} N.",
    )
    force = fa if side == 0 else fb
    traction = force / weights[:, None]
    normal = traction @ n
    shear = traction - normal[:, None] * n
    return n, normal, shear, traction, residual
