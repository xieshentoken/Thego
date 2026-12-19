"""Unrounded OpenFOAM fields, with separate native, wall and transfer locations."""

from __future__ import annotations

import re
from hashlib import sha256

import numpy as np

from optimizer.cht.analyzer_mesh import header, native_mesh, read_field, split_faces
from optimizer.cht.analyzer_vtu import geometry, read_vtu
from optimizer.cht.foam_data import mesh_list
from optimizer.cht.shared_mesh import require

from . import heat_flux, transitions
from .foam_source import Source, npz
from .foam_source import package_files as package_files
from .foam_wall import (
    oriented_hash,
    patch_mesh,
    port_pressures,
    pressure_reference,
    wall,
)
from .types import Field

FIELDS = {
    **transitions.LABELS,
    "vd": ("Diamond volume fraction", "%"),
    heat_flux.FIELD: ("Temperature + heat flux", "K"),
    "T": ("Temperature", "K"),
    "U": ("Velocity", "m/s"),
    "speed": ("Speed", "m/s"),
    "Ux": ("Velocity X", "m/s"),
    "Uy": ("Velocity Y", "m/s"),
    "Uz": ("Velocity Z", "m/s"),
    "p": ("Static pressure · p", "Pa"),
    "p_rgh": ("Reduced pressure · p_rgh", "Pa"),
    "h": ("Frozen effective h", "W/(m²·K)"),
    "Tref": ("Wall reference Tref", "K"),
    "q_conv": ("Convective flux", "W/m²"),
    "q_rad": ("Radiative flux", "W/m²"),
    "q_total": ("Total heat flux", "W/m²"),
}
VELOCITY = ("U", "speed", "Ux", "Uy", "Uz")
ERRORS = (
    OSError,
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
    IndexError,
    OverflowError,
    ZeroDivisionError,
)


def _region(kind, key, label, fields, **metadata):
    options = [dict(id=k, label=FIELDS[k][0], unit=FIELDS[k][1], vector=k in ("U", heat_flux.FIELD)) for k in fields]
    return dict(id=key, label=label, kind=kind, fields=options, **metadata)


def _archive_fields(s, name):
    entry = s.visual.get(name)
    if not entry:
        return []
    require(s.manifest["units"].get("geometry") == "mm", "Unknown archive geometry units.")
    with s.vtu(name).open("rb") as f:
        prefix = f.read(32768).split(b"</CellData>", 1)[0].split(b"<CellData", 1)[-1]
    fields = []
    for key in entry["fields"]:
        if key not in ("T", "speed", "p"):
            continue
        require(s.manifest["units"].get(key) == FIELDS[key][1], f"Unknown archive unit for {key}.")
        if key == "speed" and b'Name="U"' in prefix:
            fields.extend(VELOCITY)
        elif f'Name="{key}"'.encode() in prefix:
            fields.append(key)
    return fields


def _native_fields(s, name):
    fields = []
    count = s.counts[name]
    require(isinstance(count, int) and 0 < count <= 4_000_000, "Invalid native cell count.")
    for key in ("T", "U", "p", "p_rgh") if s.is_fluid(name) else ("T",):
        try:
            path = s.raw(name, key, optional=True, check=False)
            if path is None:
                continue
            with path.open("rb") as f:
                header(f.read(3072).decode(), key, f"{s.step}/{name}")
            fields.extend(VELOCITY if key == "U" else [key])
        except ERRORS as exc:
            s.warnings.append(f"{name}/{key} unavailable · {exc}")
    if not fields:
        return fields
    for key in ("points", "faces", "owner", "neighbour"):
        s.mesh_file(name, key, check=False)
    return fields


def _wall_fields(s):
    if not s.path(s.work / "frozen-wall.npz", optional=True):
        return []
    fields = ["h", "Tref"]
    path = s.path(s.work / "wet-wall.csv", optional=True)
    power = False
    if path:
        with path.open() as f:
            power = f.readline(512).strip().endswith("entity,area_m2,q_conv_W,q_rad_W")
    if power or s.raw(s.air, "wallHeatFlux", optional=True):
        fields.append("q_conv")
    if power or s.raw(s.air, "qr", optional=True) or s.conditions.get("radiation") is False:
        fields.append("q_rad")
    if {"q_conv", "q_rad"}.issubset(fields):
        fields.append("q_total")
    if "q_total" not in fields:
        s.warnings.append("Incomplete wall heat records. Missing powers are unknown.")
    return fields


def _regions(s):
    volumes, projections, patches = [], [], []
    for name in sorted(s.tags, key=lambda k: (not s.is_fluid(k), k)):
        kind = "fluid" if s.is_fluid(name) else "solid"
        native = name in s.counts
        entry = s.visual.get(name, {})
        title = name if native else entry.get("name", name)
        try:
            fields = _native_fields(s, name) if native else _archive_fields(s, name)
            if not fields:
                s.warnings.append(f"{name} · no saved cell fields at this step.")
                continue
            volume_fields = fields.copy()
            if native and kind == "solid":
                volume_fields.extend(transitions.foam_keys(s, name))
            if native and "T" in fields and heat_flux.available(s, name):
                volume_fields.append(heat_flux.FIELD)
            volumes.append(
                _region(
                    kind,
                    f"{kind}:{name}",
                    title,
                    volume_fields,
                    cells=s.counts.get(name, entry.get("cells")),
                    source="Native cells" if native else "VTU cells",
                    material=s.snapshot.get("materials", {}).get(name, {}).get("name"),
                )
            )
            if native:
                for patch in s.groups(name):
                    patches.append(_region("patch", f"patch:{name}:{patch}", f"{name} · {patch}", fields))
        except ERRORS as exc:
            s.warnings.append(f"{name} · {exc}")
    if s.record:
        try:
            s.projected()
            for name in s.record["regions"]:
                options = ["T"]
                if heat_flux.has_material(s, name):
                    options.append(heat_flux.FIELD)
                projections.append(_region("projection", f"body:{name}", f"{name} · mapped nodes", options))
        except ERRORS as exc:
            s.warnings.append(f"Mapped T unavailable · {exc}")
    if s.air:
        try:
            fields = _wall_fields(s)
            if fields:
                volumes.append(_region("wall", "wall:all", "Wet wall · all solids", fields))
                if s.binding.get("mesh_kind") == "shared-tet":
                    owners = {p["solid"] for p in s.binding["wet"]}
                else:
                    owners = {p.get("sampleRegion") for p in s.groups(s.air).values()}
                for name in sorted(owners.intersection(s.tags)):
                    volumes.append(_region("wall", "wall:" + name, f"Wet wall · {name}", fields))
        except ERRORS as exc:
            s.warnings.append(f"Wet wall unavailable · {exc}")
    return volumes + projections + patches


def _describe(s):
    regions = _regions(s)
    metrics = {"iteration": s.step}
    for key, val in s.audit.items():
        if key in ("source", "mesh_sha256"):
            continue
        if isinstance(val, (str, int, float)):
            metrics[key] = val
        elif isinstance(val, dict):
            for k, v in val.items():
                if isinstance(v, (int, float, str)):
                    metrics[f"{key}.{k}"] = v
    conditions = {
        k: s.conditions[k]
        for k in (
            "ambient_K",
            "gravity",
            "inlet_velocity_m_s",
            "radiation",
            "flow_rate_L_min",
            "fluid",
            "energy_tolerance",
            "residual_tolerance",
            "peak_tolerance_K",
            "monitors",
        )
        if k in s.conditions
    }
    if s.snapshot:
        conditions["materials"] = s.snapshot.get("materials", {})
    if s.snapshot.get("operating"):
        conditions["operating"] = s.snapshot["operating"]
    if s.record:
        report = s.record["report"]
        for k in ("coverage", "method", "nodes", "elements", "max_interface_spread_K"):
            if k in report:
                metrics[f"thermal_mapping_{k}"] = report[k]
    elif not s.legacy:
        s.warnings.append("No original transfer hash for this checkpoint. Verify its audit before use.")
    if s.legacy:
        s.warnings.append(
            "Legacy VTU CellData · archive precision only. No original digest or convergence audit."
        )
    if not any(f["id"] == "p" for r in regions if r["kind"] == "fluid" for f in r["fields"]):
        s.warnings.append("Static pressure unavailable · no verified p in Pa.")
    elif s.air:
        try:
            reference = pressure_reference(s)
            metrics["pressure_reference"] = reference or "Unknown"
            conditions["pressure_reference"] = reference
            metrics.update(port_pressures(s))
        except ERRORS as exc:
            s.warnings.append(f"Port pressure unavailable · {exc}")
    if s.conditions.get("radiation") is False:
        metrics["radiation"] = "Off"
    elif "radiation_W" not in metrics:
        metrics["radiation"] = "Not saved"
    if not regions:
        s.warnings.append("Only the saved audit is available. No local fields at this step.")
    return dict(regions=regions, metrics=metrics, conditions=conditions, warnings=s.warnings)


def describe(src):
    try:
        return _describe(Source(src))
    except ERRORS as exc:
        raise ValueError(f"OpenFOAM record unavailable · {exc}") from exc


def _projected(s, name, flux):
    require(name in s.record.get("regions", []), "No thermal transfer for this solid.")
    keys = ["points_mm", "tetrahedra", "entity", "nodes_K"]
    data = npz(s.projected(), keys + (["kappa"] if flux else []))
    points, cells = data["points_mm"], data["tetrahedra"]
    tags, temps = data["entity"], data["nodes_K"]
    require(
        points.ndim == 2
        and points.shape[1] == 3
        and points.dtype.kind == "f"
        and cells.ndim == 2
        and cells.shape[1] == 4
        and cells.dtype.kind in "iu"
        and tags.shape == (len(cells),)
        and tags.dtype.kind in "iu"
        and temps.shape == (len(points),)
        and temps.dtype.kind == "f"
        and np.isfinite(temps).all()
        and np.isfinite(points).all()
        and (cells >= 0).all()
        and (cells < len(points)).all()
        and set(np.unique(tags)) == {s.tags[k] for k in s.record["regions"]},
        "Invalid solid thermal transfer geometry or values.",
    )
    report = s.record["report"]
    require(
        len(points) == report["nodes"]
        and len(cells) == report["elements"]
        and np.isclose(temps.min(), report["nodal_min_K"], rtol=1e-9)
        and np.isclose(temps.max(), report["nodal_max_K"], rtol=1e-9),
        "Nodal temperature differs from the mapping report.",
    )
    ids, inverse = np.unique(cells[tags == s.tags[name]].ravel(), return_inverse=True)
    m = geometry(points[ids], inverse.reshape(-1, 4))
    weight = np.bincount(m.cells.ravel(), np.repeat(m.weights / 4, 4), minlength=len(ids))
    options = {}
    if flux:
        require(data["kappa"].shape == tags.shape, "Wrong projected conductivity count.")
        options["vectors"] = heat_flux.nodal(
            m.points, m.cells, temps[ids], m.weights, data["kappa"][tags == s.tags[name]],
            s.snapshot["materials"][name])
        options["vector_unit"] = heat_flux.UNIT
    return Field(
        m.points,
        temps[ids],
        "K",
        "node",
        ids=ids + 1,
        cells=m.cells,
        triangles=m.surface,
        weights=weight,
        note="Mapped solid nodes · CalculiX thermal input · tributary volume in mm³."
             + (" " + heat_flux.NODAL_NOTE if flux else ""),
        **options,
    )


def _patch(s, name, patch, key):
    points, faces, xyz, area, normals, meta = patch_mesh(s, name, patch)
    path = s.raw(name, key)
    start = int(meta["startFace"])
    note = "Native patch values"
    text = path.read_text()
    header(text, key, f"{s.step}/{name}")
    block = re.search(rf"(?m)^\s*{re.escape(patch)}\s*\{{([^{{}}]*)\}}", text)
    require(block, f"Missing OpenFOAM patch {patch}.")
    if re.search(r"\btype\s+zeroGradient\s*;", block[1]):
        owners = mesh_list(s.mesh_file(name, "owner"), np.int64).ravel()[start : start + len(area)]
        require(
            len(owners) == len(area) and (owners >= 0).all() and (owners < s.counts[name]).all(),
            "Invalid zeroGradient owner addresses.",
        )
        values = read_field(path, s.counts[name])[owners]
        note = "Derived from zeroGradient · owner cell"
    elif key == "U" and re.search(r"\btype\s+noSlip\s*;", block[1]):
        values = np.zeros((len(area), 3))
        note = "Derived from noSlip · fixed wall"
    else:
        values = read_field(path, len(area), patch)
    triangles, owner = split_faces(points, faces)
    options = dict(
        points=points,
        triangles=triangles,
        samples=np.repeat(owner[:, None], 3, axis=1),
        weights=area,
        ids=start + np.arange(len(area)),
        topology=oriented_hash(xyz, normals, meta),
        extras=dict(zip(("nx", "ny", "nz"), normals.T, strict=True)),
    )
    return xyz, values, "face", options, note + " · area in mm²"


def _native_check(s, name, key, raw):
    """Use the archive only as an independent, lower-precision identity check."""
    path = s.raw(name, key)
    if path.relative_to(s.case).as_posix() in s.inputs:
        return "transfer SHA-256 verified"
    entry = s.visual.get(name)
    if (
        entry
        and ("speed" if key == "U" else key) in entry.get("fields", [])
        and (vtu := s.vtu(name, optional=True)) is not None
    ):
        archived, bits = read_vtu(vtu, entry, key, values_only=True)
        # A speed-only archive can corroborate the magnitude but not direction.
        if key == "U" and archived.ndim == 1:
            ok = np.allclose(np.linalg.norm(raw, axis=1), archived, rtol=2e-7, atol=1e-12)
        else:
            ok = np.array_equal(raw.astype(np.float32 if bits == 32 else np.float64), archived)
        require(ok, f"{name}/{key} differs from the retained checkpoint VTU.")
        return f"checked against archived Float{bits} cells, no original hash"
    return "no original hash · checked units, length and addressing"


def read_native(path, count):
    """Avoid a multi-million-line regex capture for standard ASCII lists."""
    if count < 50000:
        return read_field(path, count)
    data = path.read_bytes()
    prefix = data[:4096]
    match = re.search(rb"\binternalField\s+nonuniform\s+List<(\w+)>\s+(\d+)\s*\(", prefix)
    width = 3 if path.name == "U" else 1
    if match and match[1] == (b"vector" if width == 3 else b"scalar"):
        end = data.find(b";", match.end())
        if end > 0 and data[end-3:end] == b"\n)\n":
            header(prefix[:match.start()].decode(), path.name, path.parent.parent.name + "/" + path.parent.name)
            require(int(match[2]) == count, "Incompatible field count.")
            body = data[match.end():end-2]
            if width == 3:
                body = body.translate(bytes.maketrans(b"()", b"  "))
            values = np.fromstring(body, sep=" ").reshape(count, width)
            require(np.isfinite(values).all(), "Non-finite values in internalField.")
            return values[:, 0] if width == 1 else values
    return read_field(path, count)


def temperature_extent(s, region):
    kind, name = region.split(":")
    require(name in s.counts and name in s.tags and "T" in _native_fields(s, name), "No native T.")
    require(kind == ("fluid" if s.is_fluid(name) else "solid"), "Wrong region kind.")
    values = read_native(s.raw(name, "T"), s.counts[name])
    _native_check(s, name, "T", values)
    s.groups(name)
    points = mesh_list(s.files(name)["points"]) * 1000
    require(points.shape[1] == 3 and np.isfinite(points).all(), "Invalid vertices.")
    return {
        "unit": "K",
        "stats": {"min": float(values.min()), "max": float(values.max()), "maxVector": 0.0},
        "box": {"lo": points.min(axis=0).tolist(), "hi": points.max(axis=0).tolist(), "maxMotion": 0.0},
    }


def _load(src, s, region, field, reuse=None):
    if region.startswith("wall:"):
        name = region.split(":", 1)[1]
        require(
            s.air and field in _wall_fields(s) and (name == "all" or name in s.tags),
            "Unavailable wall field.",
        )
        return wall(s, field, None if name == "all" else name)
    kind, name, *others = region.split(":")
    require(name in s.tags, "Unknown CFD region.")
    flux = field == heat_flux.FIELD
    if flux:
        require(kind in ("body", "solid", "fluid"), "Heat flux requires volume data.")
        field = "T"
    if kind == "body":
        require(not others and field == "T", "Only mapped nodal temperature is available.")
        return _projected(s, name, flux)
    native = name in s.counts
    require(
        (native and kind == "solid" and field in transitions.foam_keys(s, name))
        or field in (_native_fields(s, name) if native else _archive_fields(s, name)),
        " ".join(s.warnings) or "Field not saved for this region.",
    )
    key = "U" if field in VELOCITY else field
    if kind == "patch":
        require(native and len(others) == 1 and others[0] in s.groups(name), "Unknown OpenFOAM patch.")
        xyz, raw, location, options, note = _patch(s, name, others[0], key)
    else:
        require(not others and kind == ("fluid" if s.is_fluid(name) else "solid"), "Wrong region kind.")
        if native:
            def cached(part, loader):
                return reuse(part, loader) if reuse else loader()

            m = cached("mesh", lambda: native_mesh(s.files(name), s.groups(name), s.counts[name]))
            if key in transitions.LABELS or key == "vd":
                def distribution():
                    kappa = read_native(s.raw(name, "betavSolid"), s.counts[name])
                    return transitions.native_fields(s, name, m, kappa)
                raw = cached("material_fields", distribution)[key]
                note = "Design mapped to native OpenFOAM cells · checked against betavSolid. " + transitions.NOTE
            else:
                raw = cached(("raw", key), lambda: read_native(s.raw(name, key), s.counts[name]))
                origin = _native_check(s, name, key, raw)
                note = "Native OpenFOAM internalField · zero-based region cells · " + origin
        else:
            m, raw, bits = read_vtu(s.vtu(name), s.visual[name], key)
            note = f"VTU CellData · Float{bits} · archived cell order"
        xyz, location = m.xyz, "cell"
        options = dict(
            points=m.points,
            cells=m.cells,
            weights=m.weights,
            triangles=m.surface,
            samples=np.repeat(m.samples[:, None], 3, axis=1),
            topology=m.topology,
        )
        if flux:
            require(native, "Heat flux requires native mesh and boundary values.")
            options["vectors"], origin = heat_flux.native(s, name, m, raw)
            options["vector_unit"] = heat_flux.UNIT
            note += " · " + origin
        note += " · volume in mm³"
    values = raw
    if key == "U" and raw.ndim == 2:
        if field in ("U", "speed"):
            values = np.linalg.norm(raw, axis=1)
            if field == "U":
                options["vectors"] = raw
            note += " · speed = |U|"
        else:
            values = raw[:, ("Ux", "Uy", "Uz").index(field)]
    elif key == "U":
        require(field == "speed", "Only scalar speed was saved.")
    if field in ("p", "p_rgh"):
        ref = pressure_reference(s)
        basis = ref or "Unknown reference · " + str(src.get("id") or sha256(str(s.work).encode()).hexdigest())
        if field == "p_rgh":
            basis += " · gravity " + str(s.conditions.get("gravity"))
        options["basis"] = field + " · " + basis
        note += f" · {field} in Pa · " + (ref or "unknown pressure reference, subtraction disabled")
    return Field(xyz, values, FIELDS[field][1], location, note=note + ".", **options)


def load(src, region, field, side=0, *, reuse=None):
    try:
        require(side == 0, "Select the named patch for the other side.")
        return _load(src, Source(src), region, field, reuse).validate()
    except ERRORS as exc:
        raise ValueError(f"OpenFOAM {region}/{field} · {exc}") from exc
