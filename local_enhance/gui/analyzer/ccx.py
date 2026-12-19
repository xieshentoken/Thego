"""CalculiX adapter. Original node and element IDs are one-based."""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256

import numpy as np

from optimizer.cht.shared_mesh import require
from optimizer.mechanics import analyzer, results

from . import heat_flux, ccx_source, transitions
from .disk_cache import fingerprint
from .ccx_source import read, thermal_source, transfer_paths
from .section import unit_normal
from .types import Field

COMPONENTS = ("xx", "yy", "zz", "xy", "yz", "xz")
UX = ("Ux", "Uy", "Uz")
BONDED = ("normal", "shear", "traction")
SLICE_STRESS = ("slice_normal", "slice_shear", "slice_traction")
STRESS = ("vm", "principal", "minimum", *("S" + a for a in COMPONENTS))
STRAIN = ("strain", *("E" + a for a in COMPONENTS), "gamma_xy", "gamma_yz", "gamma_xz")
LABELS = {
    **transitions.LABELS,
    heat_flux.FIELD: ("Temperature + heat flux", "K"),
    "vm": ("von Mises", "MPa"),
    "principal": ("Max principal stress", "MPa"),
    "minimum": ("Min principal stress", "MPa"),
    "strain": ("Equivalent strain", "με"),
    "T": ("Temperature", "K"),
    "rise": ("Rise above stress-free reference", "K"),
    "vd": ("Diamond volume fraction", "%"),
    "warp": ("Warpage · fitted plane", "µm"),
    "U": ("Displacement", "µm"),
    "normal": ("Normal stress", "MPa"),
    "shear": ("Shear magnitude", "MPa"),
    "traction": ("Traction 3D", "MPa"),
    "slice_normal": ("Slice normal stress", "MPa"),
    "slice_shear": ("Slice shear stress", "MPa"),
    "slice_traction": ("Slice traction", "MPa"),
    **{k: (f"Stress {k[1:].upper()}", "MPa") for k in STRESS[3:]},
    **{k: (f"Tensor strain {k[1:].upper()}", "με") for k in STRAIN[1:7]},
    **{k: (f"Engineering shear strain {k[-2:].upper()}", "με") for k in STRAIN[7:]},
    **{k: (f"Displacement {k[1].upper()}", "µm") for k in UX},
}


def _info(key):
    label, unit = LABELS[key]
    return {"id": key, "label": label, "unit": unit, "vector": key in (*BONDED, *SLICE_STRESS, "U", heat_flux.FIELD)}


def _patch_geometry(src, p):
    xyz = src.mesh.points_mm[p.nodes]
    center = (xyz.max(axis=0) + xyz.min(axis=0)) / 2
    return tuple(center.round(9)), tuple(p.normal.mean(0).round(8)), tuple(np.ptp(xyz, axis=0).round(9))


def _regions(src, record=None):
    base = []
    a = src.fields
    if "S" in a:
        base.extend(STRESS)
    if "T" in a:
        base.append("T")
        files = transfer_paths(record, src.report) if record and "vd" in a else []
        if files and all(path.resolve() == path and path.is_file() for path in files):
            base.append(heat_flux.FIELD)
        if src.settings.get("reference_K") is not None:
            base.append("rise")
    if "U" in a:
        base.extend(("U", *UX))
    if "E" in a:
        base.extend(STRAIN)
    if "vd" in a:
        base.append("vd")
    fields = [_info(k) for k in base]
    transition = transitions.mechanics_spec(record, src)
    for tag, label in src.names.items():
        extra = [_info(k) for k in transitions.mechanical_keys(transition, tag, src.settings)]
        body = dict(id="body:" + label, kind="body", label=label, fields=fields+extra)
        if "S" in a:
            body["sliceFields"] = [_info(k) for k in SLICE_STRESS]
        yield body, tag, None
    groups = defaultdict(list)
    for p in src.patches:
        groups[(p.tag, p.other)].append(p)
    ordered = sorted(groups, key=lambda t: (t[1] is None, src.names[t[0]], src.names.get(t[1], "")))
    for tag, other in ordered:
        parts = groups[(tag, other)]
        sides = [src.names[tag]]
        if other is not None:
            sides.append(src.names[other])
        kind = "interface" if other is not None else "surface"
        code = sha256(json.dumps(sides, ensure_ascii=False).encode()).hexdigest()[:24]
        for i, p in enumerate(sorted(parts, key=lambda q: _patch_geometry(src, q))):
            options = fields.copy()
            label = " / ".join(sides)
            if len(parts) > 1:
                label += f" · {i + 1}"
            item = dict(
                id=f"{kind}:{code}:{i}",
                label=label,
                kind=kind,
                fields=options,
                area_mm2=float(p.area.sum()),
                nodes=len(p.nodes),
                faces=len(p.faces),
            )
            if p.planar:
                if "U" in a:
                    options.append(_info("warp"))
                n = p.normal[0]
                item["normal"] = n.tolist()
                if other is None:
                    axis = abs(n).argmax()
                    if abs(n[axis]) > 1 - 1e-10:
                        sign = "+" if n[axis] > 0 else "−"
                        level = src.mesh.points_mm[p.nodes[0], axis]
                        item["label"] += f" · {sign}{'XYZ'[axis]} {level:.4g} mm"
            if other is not None:
                item["sides"] = sides
                mask = src.unavailable[p.nodes]
                if not p.planar or "S" not in a:
                    item.update(coverage=0.0, reason="A unique normal and C3D4 stress are required.")
                elif mask.any():
                    item.update(
                        coverage=float(p.weights()[~mask].sum() / p.area.sum()),
                        reason="Restraint, load or junction. Full bonded traction unavailable.",
                    )
                else:
                    item["coverage"] = 1.0
                    options[:0] = [_info(k) for k in BONDED]
            yield item, tag, p


def describe(src, *, dataset=None):
    ds = dataset if dataset is not None else read(src)
    info = ds.report
    metrics = {k: v for k, v in ds.metrics.items() if isinstance(v, (str, int, float))}
    metrics.update(nodes=len(ds.mesh.points_mm), elements=len(ds.mesh.entity))
    mapping = info["verification"].get("mapping", {}) if src["stage"] == "recheck" else info.get("source", {})
    if mapping.get("coverage") is not None:
        metrics["thermal_mapping_coverage"] = mapping["coverage"]
    if ds.settings.get("reference_K") is not None:
        metrics["stress_free_K"] = ds.settings["reference_K"]
    conditions = {k: ds.settings.get(k) for k in ("basis", "reference_K", "supports", "contact", "steps")}
    conditions["materials"] = {ds.names[int(k)]: v for k, v in ds.settings["materials"].items()}
    warnings = list(ds.warnings)
    regions = [r for r, _, _ in _regions(ds, src)]
    if any("reason" in item for item in regions):
        warnings.append("Some interfaces cannot isolate bonded forces. See interface coverage.")
    return dict(regions=regions, metrics=metrics, warnings=warnings, conditions=conditions)


def _take(array, ids):
    # Body IDs are commonly contiguous. Patch IDs may repeat or be unordered.
    if len(ids) and ids[-1] - ids[0] == len(ids) - 1 and (np.diff(ids) == 1).all():
        return array[ids[0] : ids[-1] + 1]
    return array[ids]


def _von_mises(tensor):
    """Scalar part of results.invariants without computing unused eigenvalues."""
    xx, yy, zz, xy, yz, zx = tensor.T
    return np.sqrt(((xx - yy) ** 2 + (xx - zz) ** 2 + (yy - zz) ** 2) / 2 + 3 * (xy**2 + yz**2 + zx**2))


def verified_scalars(src, ds, disk, field):
    """Use a saved scalar only after byte comparison against the reference tensor evaluation."""
    prefix = "recheck/" if src["stage"] == "recheck" else ""
    name = prefix + "fields.npz"
    digest = ds.report["files"][name]
    keys = ("principal", "minimum") if field in STRESS[1:3] else (field,)
    key = fingerprint("invariants", np.__version__, digest, keys)
    entry = disk.get(key)
    if entry is not None and not entry[0]:
        return {}
    saved = ccx_source.optional_scalars(src, name, digest, keys)
    if entry is not None:
        return {k: saved[k] for k in entry[0] if k in saved}
    verified = {}
    if field == "strain" and "E" in ds.fields and "strain" in saved:
        expected = _von_mises(ds.fields["E"]) * (2e6 / 3)
        actual = saved["strain"] * 1e6
        if actual.shape == expected.shape and actual.tobytes() == expected.tobytes():
            verified["strain"] = saved["strain"]
    elif saved and "S" in ds.fields:
        stress = ds.fields["S"]
        target = (_von_mises(stress),) if field == "vm" else results.invariants(stress)[1:]
        for k, expected in zip(keys, target):
            if k in saved and saved[k].shape == expected.shape and saved[k].tobytes() == expected.tobytes():
                verified[k] = saved[k]
    disk.put(key, list(verified))
    return verified


def cell_value(ds, key, ids, scalars=None):
    if scalars and key in scalars:
        values = _take(scalars[key], ids)
        return values * 1e6 if key == "strain" else values
    if key == "vd":
        return ds.fields[key][ids] * 100
    if key in STRESS:
        s = _take(ds.fields["S"], ids)
        if key == "vm":
            return _von_mises(s)
        if key in STRESS[1:3]:
            return results.invariants(s)[STRESS.index(key)]
        return s[:, COMPONENTS.index(key[1:])]
    e = ds.fields["E"][ids]
    if key == "strain":
        return _von_mises(e) * (2e6 / 3)
    # CalculiX DAT exy, eyz, exz are tensor shear strains.
    factor = 2e6 if key.startswith("gamma_") else 1e6
    return e[:, COMPONENTS.index(key[-2:])] * factor


def _body(ds, tag):
    """Local connectivity, outward-facing skin and original sample addresses."""
    cids = np.flatnonzero(ds.mesh.entity == tag)
    nodes = np.unique(ds.mesh.tetrahedra[cids])
    faces, owners = [], []
    for p in ds.patches:
        if p.tag == tag:
            faces.append(p.faces)
            owners.append(p.owners)
        elif p.other == tag:
            faces.append(p.faces[:, ::-1])
            owners.append(p.neighbors)
    require(faces, "Solid has no boundary triangles.")
    if len(cids) >= 40000:
        # Exact inverse of the sorted address lists. Avoid millions of binary searches.
        local = np.full(len(ds.mesh.points_mm), -1, dtype=np.intp)
        local[nodes] = np.arange(len(nodes))
        owner = np.full(len(ds.mesh.entity), -1, dtype=np.intp)
        owner[cids] = np.arange(len(cids))
        return (nodes, cids, local[np.vstack(faces)], local[ds.mesh.tetrahedra[cids]],
                np.repeat(owner[np.concatenate(owners), None], 3, axis=1))
    cells = np.searchsorted(nodes, ds.mesh.tetrahedra[cids])
    triangles = np.searchsorted(nodes, np.vstack(faces))
    samples = np.repeat(np.searchsorted(cids, np.concatenate(owners))[:, None], 3, axis=1)
    return nodes, cids, triangles, cells, samples


def _traction_data(key, n, normal, shear, traction, weights):
    """Intensities in MPa and integrated sample forces in MPa × mm² = N."""
    magnitude = np.linalg.norm(shear, axis=1)
    values = dict(normal=normal, shear=magnitude, traction=np.linalg.norm(traction, axis=1))[key]
    extras = {"normal": normal, "shear": magnitude}
    for j, axis in enumerate("xyz"):
        extras["n" + axis] = np.full(len(normal), n[j])
        extras["t" + axis] = traction[:, j]
        extras["shear_" + axis] = shear[:, j]
        extras["F" + axis + "_N"] = weights * traction[:, j]
    extras["normal_force_N"] = normal * weights
    extras["shear_force_N"] = magnitude * weights
    return values, traction if key == "traction" else shear, extras


def _traction(ds, p, key, side):
    n, normal, shear, traction, residual = analyzer.bonded(ds.mesh, ds.fields["S"], p, ds.unavailable, side)
    values, vectors, extras = _traction_data(key, n, normal, shear, traction, p.weights())
    extras["residual_N"] = residual
    on = ds.names[p.other if side else p.tag]
    note = (
        f"On {on} · bonded nodal recovery · max residual {residual.max():.3g} N. "
        "Edge peaks depend on mesh. Not contact pressure."
    )
    for tag in (p.tag, p.other):
        nodes = ds.mesh.tetrahedra[ds.mesh.entity == tag]
        along = ds.mesh.points_mm[np.unique(nodes)] @ n
        if np.all((along < along.min() + 1e-8) | (along > along.max() - 1e-8)):
            note += f" Single layer through {ds.names[tag]}."
    return values, dict(vectors=vectors, extras=extras, note=note)


def slice_stress(cut: Field, key: str, plane) -> Field:
    """Resolve the C3D4 stress tensor on each intersecting element, without nodal averaging."""
    require(key in SLICE_STRESS and cut.location == "face", "Select a CalculiX stress section.")
    n = unit_normal(plane)
    # The cached field carries Sxx as its physical scalar and the other
    # components as per-element columns. All six follow the same A/B mapping.
    xx = cut.values
    yy, zz, xy, yz, xz = (cut.extras["S" + c] for c in COMPONENTS[1:])
    x, y, z = n
    traction = np.column_stack(
        (xx * x + xy * y + xz * z, xy * x + yy * y + yz * z, xz * x + yz * y + zz * z)
    )
    normal = traction @ n
    shear = traction - normal[:, None] * n
    # Suppress round-off arrows for purely normal loading on oblique cuts.
    tolerance = 16 * np.finfo(float).eps * np.linalg.norm(traction, axis=1)
    shear[np.linalg.norm(shear, axis=1) <= tolerance] = 0
    values, vectors, extras = _traction_data(
        key.removeprefix("slice_"), n, normal, shear, traction, cut.weights
    )
    note = (
        "C3D4 stress on the reference section · tension positive · element IDs. "
        "Shared faces use the +normal side within each body. Contact pressure is unavailable."
    )
    return replace(cut, values=values, vectors=vectors, extras=extras, note=note).validate()


def _connectivity(ds, nodes, tag):
    """Physical node stars, including attachment to other bodies.

    Equal triangle coordinates alone are insufficient. A split contact, for
    example, has the same skin but no longer shares the neighboring elements.
    Sort by point coordinates and body labels to allow a pure renumbering.
    """
    mesh = ds.mesh
    include = np.zeros(len(mesh.points_mm), bool)
    include[nodes] = True
    touched = include[mesh.tetrahedra].any(axis=1)
    labels = mesh.entity[touched]
    if len(nodes) >= 40000:
        incident = mesh.tetrahedra[touched]
        seen = np.zeros(len(include), bool)
        seen[incident] = True
        used = np.flatnonzero(seen)
        local = np.empty(len(include), dtype=np.intp)
        local[used] = np.arange(len(used))
        inverse = local[incident]
    else:
        used, inverse = np.unique(mesh.tetrahedra[touched], return_inverse=True)
    xyz = np.rint(mesh.points_mm[used] * 1e8).astype("<i8")
    order = np.lexsort(xyz.T)
    cells = np.sort(order.argsort()[inverse.reshape(-1, 4)], axis=1)
    digest = sha256()
    digest.update(json.dumps(ds.names[tag]).encode())
    digest.update(xyz[order].tobytes())
    digest.update(include[used[order]].tobytes())
    for key in sorted(np.unique(labels), key=ds.names.get):
        rows = cells[labels == key]
        digest.update(json.dumps([ds.names[key], len(rows)]).encode())
        if len(rows) >= 40000 and len(used) <= 1 << 31:
            # Two 64-bit keys preserve lexsort's last-column-first ordering.
            low = (rows[:, 1] << 32) | rows[:, 0]
            high = (rows[:, 3] << 32) | rows[:, 2]
            indices = np.lexsort((low, high))
        else:
            indices = np.lexsort(rows.T)
        digest.update(rows[indices].astype("<i8").tobytes())
    return digest.hexdigest()


def _body_geometry(ds, tag, certificates=None):
    nodes, cids, triangles, cells, samples = _body(ds, tag)
    points = ds.mesh.points_mm[nodes]
    if certificates is not None and len(cids) >= 200000:
        from .compare import verify_unique, Mismatch
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(_connectivity, ds, nodes, tag)
            xyz = points[cells].mean(axis=1)
            try:
                verify_unique(xyz, certificates)
                verify_unique(points, certificates)
            except Mismatch:
                # The comparison decides whether these two records can be subtracted.
                # Even with an ambiguous match each scalar field is still viewable.
                pass
            topology = task.result()
    else:
        topology = _connectivity(ds, nodes, tag)
        xyz = points[cells].mean(axis=1)
    return nodes, cids, triangles, cells, samples, points, _take(ds.volume, cids), topology, xyz, cids + 1


def load(src, region, field, side=0, *, with_tensor=False, thermal=None, dataset=None, reuse=None, scalars=None, certificates=None, material_cache=None):
    ds = thermal.ds if thermal is not None else dataset
    if ds is None:
        ds = read(src)
    target = next((r for r in _regions(ds, src) if r[0]["id"] == region), None)
    require(target is not None, "Unknown CalculiX body or patch.")
    item, tag, patch = target
    if with_tensor:
        require(patch is None and field in STRESS, "A section tensor requires a CalculiX body.")
    require(side == 0 or (side == 1 and item["kind"] == "interface"), "Invalid observation side.")
    require(
        field in {f["id"] for f in item["fields"]}, item.get("reason") or "Field unavailable in selection."
    )
    unit = LABELS[field][1]
    if patch is None:
        def build():
            return _body_geometry(ds, tag, certificates)
        body = reuse(ds.mesh_key, tag, build) if reuse else build()
        nodes, cids, triangles, cells, samples, points, weights, topology, xyz, ids = body
    else:
        nodes = patch.nodes
        cids = patch.neighbors if side else patch.owners
        triangles = np.searchsorted(nodes, patch.faces[:, ::-1] if side else patch.faces)
        samples = np.repeat(np.arange(len(triangles))[:, None], 3, axis=1)
        weights = patch.area
        cells = None
        points = ds.mesh.points_mm[nodes]
        topology = _connectivity(ds, nodes, patch.other if side else tag)

    u = ds.fields["U"][nodes] if "U" in ds.fields else None
    geometry = dict(
        points=points,
        triangles=triangles,
        cells=cells,
        displacement=u,
        topology=topology,
    )
    if field in transitions.LABELS:
        def evaluate():
            return transitions.mechanical_fields(src, ds, tag, body)
        maps = material_cache(evaluate) if material_cache else evaluate()
        note = ("Largest change across shared faces, including fixed material in this body."
                if field in ("E_jump","cte_jump") else transitions.NOTE)
        return Field(xyz, maps[field], unit, "cell", ids=ids, weights=weights, samples=samples,
                     note=note, **geometry)
    if field in STRESS or field in STRAIN or field == "vd":
        values = cell_value(ds, field, cids, scalars)
        if patch is None:
            stress = _take(ds.fields["S"], cids) if with_tensor else None
            return Field(
                xyz,
                values,
                unit,
                "cell",
                ids=ids,
                weights=weights,
                samples=samples,
                extras=(
                    {"S" + c: stress[:, j] for j, c in enumerate(COMPONENTS)}
                    if with_tensor
                    else None
                ),
                note="C3D4 integration points. Extrema include internal elements.",
                **geometry,
            )
        xyz = points[triangles].mean(axis=1)
        return Field(
            xyz,
            values,
            unit,
            "face",
            ids=cids + 1,
            weights=weights,
            samples=samples,
            note="Element values on selected side. IDs refer to owner elements.",
            **geometry,
        )

    tributary = np.bincount(cells.ravel(), np.repeat(weights / 4, 4)) if patch is None else patch.weights()
    options = {}
    if field in BONDED:
        values, options = _traction(ds, patch, field, side)
    elif field == "warp":
        values = results.warp(points, u)
        options["note"] = f"Fitted plane · peak-to-valley {np.ptp(values):.6g} µm"
    elif field == heat_flux.FIELD:
        body = patch.other if side else tag
        thermal = thermal or thermal_source(src, ds)
        ids, elements, _, local, _ = _body(ds, body)
        q = heat_flux.nodal(ds.mesh.points_mm[ids], local, ds.fields["T"][ids],
                            ds.volume[elements], thermal.kappa[elements], thermal.materials[body])
        values = ds.fields["T"][nodes]
        options.update(vectors=q[np.searchsorted(ids, nodes)], vector_unit=heat_flux.UNIT,
                       note=heat_flux.NODAL_NOTE)
    elif field in ("T", "rise"):
        values = ds.fields["T"][nodes]
        if field == "rise":
            ref = float(ds.settings["reference_K"])
            values = values - ref
            options["basis"] = f"Stress-free {ref:g} K"
    elif field == "U":
        values = np.linalg.norm(u, axis=1) * 1000
        options["vectors"] = u * 1000
        options["vector_magnitude"] = True
    else:
        values = u[:, UX.index(field)] * 1000
    return Field(points, values, unit, "node", weights=tributary, ids=nodes + 1, **geometry, **options)
