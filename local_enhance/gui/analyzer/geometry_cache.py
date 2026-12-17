"""Derived geometry only. Never persist material fields, constraints or displacements here."""
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from optimizer.cad_mesh import tetrahedron_faces

from optimizer.mechanics import analyzer
from .disk_cache import fingerprint


def build(mesh, names, disk, step):
    key = fingerprint("mesh", step, names, mesh.points_mm, mesh.tetrahedra, mesh.entity)
    entry = disk.get(key)
    if entry:
        groups, (volume, unavailable, *arrays) = entry
        patches = []
        for tag, other, start, stop, first, end in groups:
            patches.append(analyzer.Patch(tag, other, *(a[start:stop] for a in arrays[:5]), arrays[5][first:end]))
        return key, volume, patches, unavailable
    if len(mesh.tetrahedra) >= 200000:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(analyzer.volumes, mesh)
            faces = tetrahedron_faces(mesh, packed=True)
            volume = task.result()
        patches = list(analyzer.patches(mesh, names, volume, faces=faces))
        del faces
    else:
        volume = analyzer.volumes(mesh)
        patches = list(analyzer.patches(mesh, names, volume))
    unavailable = analyzer.unavailable_nodes(mesh, patches, np.zeros(len(mesh.points_mm), bool))
    groups = []
    i = j = 0
    for p in patches:
        groups.append([p.tag, p.other, i, i+len(p.faces), j, j+len(p.nodes)])
        i += len(p.faces)
        j += len(p.nodes)
    fields = ("faces", "owners", "neighbors", "area", "normal", "nodes")
    columns = [np.concatenate([getattr(p, name) for p in patches]) for name in fields]
    disk.put(key, groups, [volume, unavailable, *columns])
    return key, volume, patches, unavailable


def body(disk, mesh_key, tag, build):
    if not isinstance(mesh_key, str):
        return build()
    key = fingerprint("body", mesh_key, tag)
    entry = disk.get(key)
    if entry:
        topology, arrays = entry
        return (*arrays[:7], topology, *arrays[7:])
    data = build()
    if len(data[1]) >= 40000:
        disk.put(key, data[7], (*data[:7], *data[8:]))
    return data
