"""Bounded 3-D rendering payloads computed from the actual Gmsh cell inventory."""
from itertools import combinations

import numpy as np

from .shared_mesh import read_inventory

EDGES = list(combinations(range(4), 2))
SIDES = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
LIMIT = 30000
# Gmsh node ordering. Split a quadrilateral only after identifying exterior faces.
FACETS = {
    4: [SIDES],
    6: [np.array([[0,2,1],[3,4,5]]),
        np.array([[0,1,4,3],[1,2,5,4],[2,0,3,5]])],
    8: [np.array([[0,3,2,1],[4,5,6,7],[0,1,5,4],[1,2,6,5],[2,3,7,6],[3,0,4,7]])],
}


def quality(points, cells):
    if cells.shape[1] == 4:
        return mean_ratio(points[cells])
    from .block_grid import SUBDIVISION
    return np.minimum.reduce([mean_ratio(points[cells[:, side]]) for side in SUBDIVISION[cells.shape[1]]])


def surface(points, cells, selected=None):
    triangles, owners, masks = [], [], []
    sampled = False
    for facets in FACETS[cells.shape[1]]:
        width = facets.shape[1]
        if selected is None:
            sides = cells[:, facets].reshape(-1, width)
            keys = np.sort(sides, axis=1)
            order = np.lexsort(keys.T)
            equal = np.all(keys[order[1:]] == keys[order[:-1]], axis=1)
            ids = order[~(np.r_[equal, False] | np.r_[False, equal])]
            stride = max(1, int(np.ceil(len(ids)*(width-2)*len(FACETS[cells.shape[1]])/LIMIT)))
            sampled |= stride > 1
            ids = ids[::stride]
            polygons, parents = sides[ids], ids//len(facets)
        else:
            polygons = cells[selected][:, facets].reshape(-1, width)
            parents = np.repeat(selected, len(facets))
        for j in range(1, width-1):
            triangles.append(points[polygons[:, [0, j, j+1]]])
            owners.append(parents)
            masks.append(np.full(len(parents), 2 | int(j==1) | (4 if j==width-2 else 0)))
    return np.concatenate(triangles), np.concatenate(owners), np.concatenate(masks), sampled


def mean_ratio(x):
    # 12 (3V)^(2/3) / sum(l_e^2), 1 for a regular tetrahedron.
    triple = np.abs(np.einsum("ij,ij->i", x[:, 1]-x[:, 0],
                              np.cross(x[:, 2]-x[:, 0], x[:, 3]-x[:, 0])))
    total = sum(((x[:, a]-x[:, b])**2).sum(axis=1) for a, b in EDGES)
    return np.clip(12*np.cbrt(triple/2)**2/total, 0, 1)


def sections(points, cells, axis, level):
    values = points[cells, axis]
    cut = np.flatnonzero((values.min(1) < level) & (values.max(1) >= level))
    faces, owners, masks = [], [], []
    edges = sorted({tuple(sorted((a,b))) for group in FACETS[cells.shape[1]] for face in group
                    for a,b in zip(face, np.roll(face, -1), strict=True)})
    step = max(1, int(np.ceil(len(cut)/(LIMIT//2))))
    for ix in cut[::step]:
        cell = points[cells[ix]]
        polygon = []
        for a, b in edges:
            p, q = cell[a], cell[b]
            if (p[axis] < level) != (q[axis] < level):
                polygon.append(p + (level-p[axis])/(q[axis]-p[axis])*(q-p))
        poly = np.unique(np.round(polygon, 11), axis=0)
        if len(poly) < 3:
            continue
        plane = np.delete(poly-poly.mean(0), axis, axis=1)
        ordered = poly[np.argsort(np.arctan2(plane[:, 1], plane[:, 0]))]
        for j in range(1, len(poly)-1):
            faces.append(ordered[[0, j, j+1]])
            owners.append(ix)
            masks.append(2 | int(j==1) | (4 if j==len(poly)-2 else 0))
    return np.asarray(faces), np.array(owners, dtype=int), np.asarray(masks), step > 1


def mesh_view(path, region=None, axis=None, fraction=.5, worst=False):
    points, cells, entity, tags, names = read_inventory(path)
    if region:
        if region not in names:
            raise ValueError("Unknown mesh region.")
        mask = entity == names[region]
        cells, entity, tags = cells[mask], entity[mask], tags[mask]
    original_count = len(cells)
    width = cells.shape[1]
    xyz = points[np.unique(cells)]
    lo, hi = xyz.min(0), xyz.max(0)
    location = None
    sampled = False
    if worst:
        scores = np.concatenate([quality(points, cells[i:i+50000]) for i in range(0, len(cells), 50000)])
        idx = scores.argmin()
        location = dict(element=int(tags[idx]), quality=float(scores[idx]), center=points[cells[idx]].mean(0).tolist())
        faces, owners, masks, sampled = surface(points, cells, scores.argsort()[:100])
    elif axis is not None:
        dim = "xyz".index(axis)
        level = lo[dim] + (hi[dim]-lo[dim])*fraction
        faces, owners, masks, sampled = sections(points, cells, dim, level)
    else:
        faces, owners, masks, sampled = surface(points, cells)
    if not len(owners):
        raise ValueError("No triangles on this plane. Select another offset or region.")
    return dict(faces=faces.round(9).tolist(), quality=quality(points, cells[owners]).round(5).tolist(),
                wire=masks.tolist(),
                entity=entity[owners].tolist(), bounds=dict(lo=lo.tolist(), hi=hi.tolist()),
                sampled=sampled, worst=location, cells=original_count, subdivision=width!=4)


def flagged_faces(study, region):
    """Render checkMesh's own region-local face IDs, distinct from shape quality."""
    import json
    import re

    from .foam_data import mesh_list

    binding = json.loads((study/"binding.json").read_text())
    if region not in binding["tags"]:
        raise ValueError("Choose a checked region first.")
    mesh = study/"mesh"/"constant"/region/"polyMesh"
    source = mesh/"sets"/"nonOrthoFaces"
    if not source.is_file():
        raise ValueError("No non-orthogonal face set for this region.")
    match = re.search(rb"(?m)^\s*(\d+)\s*\(([\d\s]*)\)", source.read_bytes())
    if not match or not int(match[1]):
        raise ValueError("Empty non-orthogonal face set.")
    ids = sorted(set(map(int, match[2].split())))
    if len(ids) != int(match[1]):
        raise ValueError("Incomplete non-orthogonal face set.")
    sample = set(ids[:LIMIT//2])
    points = mesh_list(mesh/"points") * 1000.
    facets, masks, first = [], [], None
    with (mesh/"faces").open("rb") as stream:
        index = -1
        for line in stream:
            face = re.fullmatch(rb"\s*([34])\(([^()]+)\)\s*", line)
            if not face:
                continue
            index += 1
            if index not in sample:
                continue
            nodes = list(map(int, face[2].split()))
            if len(nodes) != int(face[1]) or min(nodes)<0 or max(nodes)>=len(points):
                raise ValueError("Invalid checkMesh face.")
            polygon = points[nodes]
            if first is None:
                first = dict(face=index, center=polygon.mean(0).tolist(), count=len(ids))
            facets.append(polygon[:3])
            if len(nodes)==4:
                facets.append(polygon[[0,2,3]])
                masks.extend([3,6])
            else:
                masks.append(7)
            sample.remove(index)
            if not sample:
                break
    if sample:
        raise ValueError("Missing face in native mesh.")
    shown = np.array(facets)
    return dict(faces=shown.tolist(), wire=masks, flagged=first, entity=[binding["tags"][region]]*len(masks),
                quality=[0]*len(masks), sampled=len(ids)>LIMIT//2, cells=binding["cell_counts"][region],
                bounds=dict(lo=shown.min(axis=(0,1)).tolist(), hi=shown.max(axis=(0,1)).tolist()))
