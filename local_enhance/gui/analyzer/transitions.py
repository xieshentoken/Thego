"""Material transitions in STEP coordinates. Never infer diamond content from k."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from optimizer.cad_mesh import CadMesh, tetrahedron_faces
from optimizer.cht.binding import digest
from optimizer.cht.shared_mesh import require

LABELS = {
    "xy_jump": ("Max neighbour jump · XY", "pp"),
    "xy_slope": ("Diamond gradient · XY", "pp/mm"),
    "xy_boundary": ("Material transition · XY", "flag"),
    "xy_excess": ("Gradient violation · excess", "pp"),
    "cte_jump": ("CTE mismatch", "ppm/K"),
    "E_jump": ("Modulus mismatch", "GPa"),
}
NOTE = (
    "XY shared-face changes within design layers. Slope uses projected voxel centre distance. "
    "Transition = 1 at a change, 0 elsewhere. Fixed copper is excluded from XY tests."
)


def design_path(case, study, stage):
    if re.fullmatch(r"[a-f0-9]{12}", str(study)) and stage in ("verify-problem1", "verify-problem2"):
        mode = stage[7:]
        return Path(case) / "results" / f"cht-{study}-{mode}" / f"vd_final_{mode}.csv"
    return None


def recorded_hash(source, design):
    """Older unsealed results still undergo geometry, k and volume checks."""
    manifest = source.read(design.parent / "run_manifest.json", optional=True)
    if not manifest:
        return None
    outputs = manifest.get("outputs")
    expected = outputs.get(design.name) if isinstance(outputs, dict) else None
    require(
        isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
        "The design is missing from the saved output hashes.",
    )
    return expected


def read_design(path, count, cells, centres, expected=None):
    require(
        path.resolve() == path and path.is_file() and path.stat().st_size <= 1 << 30,
        "Missing or unsafe material distribution.",
    )
    if expected:
        require(digest(path) == expected, "Saved material distribution changed.")
    with path.open() as f:
        fields = f.readline(1024).strip().split(",")
        cols = [fields.index(k) for k in ("x", "y", "z", "vd", "kappa", "voxel_id")]
        rows = np.loadtxt(f, delimiter=",", usecols=cols, max_rows=count + 1, ndmin=2)
    require(rows.shape == (count, 6), "Material rows do not cover the mesh.")
    data = rows[cells]
    vd, k, vox = data[:, 3:].T
    require(
        np.isfinite(data).all()
        and np.allclose(data[:, :3] * 1000, centres, rtol=1e-8, atol=1e-8)
        and ((vd >= 0) & (vd <= 1) & (k > 0)).all()
        and ((vox >= -1) & (vox < count) & (vox == np.floor(vox))).all()
        and np.all(vd[vox < 0] == 0),
        "Material cells or voxel addresses do not match this result.",
    )
    return vd.copy(), k.copy(), vox.astype(np.int64)


def layers(config, centres):
    mf = config.get("manufacturing", {})
    pitch = np.broadcast_to(mf.get("design_voxel_size_mm"), (3,))[2]
    require(pitch is not None and np.isfinite(pitch) and pitch > 0, "Missing design voxel pitch.")
    origin = mf.get("voxel_origin_mm")
    z0 = centres[:, 2].min() - 1e-6 if origin is None else origin[2]
    return np.floor((centres[:, 2] - z0) / pitch)


def mapped(points, cells, centres, volume, vd, voxel, layer, limit=None, material=None):
    """Return real per-cell interface values. No gap bridging or centroid k-NN."""
    n = len(cells)
    design = voxel >= 0
    require(
        len(voxel) == n and len(vd) == n and design.any() and (volume > 0).all(), "No usable design volume."
    )
    result = {key: np.zeros(n) for key in ("xy_jump", "xy_slope", "xy_boundary")}
    if limit is not None:
        result["xy_excess"] = np.zeros(n)
    if material:
        result.update(cte_jump=np.zeros(n), E_jump=np.zeros(n))
    # Plates with fixed copper still need an elastic mismatch check at the rib roots.
    if not np.ptp(vd):
        return result
    nodes = np.arange(n) if material else np.flatnonzero(design)
    mesh = CadMesh(points, cells[nodes], np.ones(len(nodes), dtype=int))
    pairs = nodes[tetrahedron_faces(mesh, packed=True)[2]]
    a, b = pairs[vd[pairs[:, 0]] != vd[pairs[:, 1]]].T

    def put(key, left, right, delta):
        for indices in (left, right):
            np.maximum.at(result[key], indices, delta)

    if material:
        rows = material["rows"]
        for key, column in (("cte_jump", "cte_ppm"), ("E_jump", "E_GPa")):
            x, y = np.array([(row["fraction"], row[column]) for row in rows]).T
            require(
                np.all(np.diff(x) > 0) and x[0] <= vd.min() and vd.max() <= x[-1],
                "Mechanical lookup does not cover this recipe.",
            )
            delta = abs(np.interp(vd[a], x, y) - np.interp(vd[b], x, y))
            put(key, a, b, delta)
    use = design[a] & design[b] & (layer[a] == layer[b])
    a, b = a[use], b[use]
    increments = abs(vd[a] - vd[b]) * 100
    put("xy_boundary", a, b, 1.0)
    put("xy_jump", a, b, increments)
    if limit is not None:
        put("xy_excess", a, b, np.maximum(0, np.round(increments - limit, 10)))
    _, group = np.unique(voxel, return_inverse=True)
    group = group.ravel()
    total = np.bincount(group, volume)
    xy = np.column_stack([np.bincount(group, volume * x) / total for x in centres[:, :2].T])
    distance = np.linalg.norm(xy[group[a]] - xy[group[b]], axis=1)
    require(np.all(distance > 1e-10), "Different recipes share a voxel or an XY centre.")
    put("xy_slope", a, b, increments / distance)
    return result


def mechanics_paths(src):
    if not src or src.get("stage") == "recheck" or src.get("imported") or not src.get("case_dir"):
        return []
    study = src.get("study")
    if not re.fullmatch(r"[a-f0-9]{12}", str(study)):
        return []
    case = Path(src["case_dir"])
    return [
        case / "cht-workflow" / study / "config-snapshot.json",
        *(design_path(case, study, "verify-problem" + p) for p in ("1", "2")),
    ]


def mechanics_spec(src, ds):
    import json

    paths = mechanics_paths(src)
    if not paths or "vd" not in ds.fields or ds.report.get("source", {}).get("mesh_kind") != "shared-tet":
        return None
    case = Path(src["case_dir"])
    inputs = ds.report.get("inputs", {})
    config = paths[0]
    expected = inputs.get(config.relative_to(case).as_posix())
    if not expected or config.resolve() != config or not config.is_file() or config.stat().st_size > 16 << 20:
        return None
    if digest(config) != expected:
        return None
    cfg = json.loads(config.read_bytes())
    design = next(
        (
            p
            for p in paths[1:]
            if p.relative_to(case).as_posix() in inputs and p.resolve() == p and p.is_file()
        ),
        None,
    )
    if design is None and ds.report["request"].get("source") != "baseline":
        return None
    return cfg, design


def control(config):
    return config.get("optimization", {}).get("problem2", {}).get("xy_gradient") or {}


def mechanical_fields(src, ds, tag, body):
    cfg, path = mechanics_spec(src, ds)
    _, ids, _, cells, _, points, volume, _, xyz, _ = body
    vd = ds.fields["vd"][ids]
    if path:
        key = path.relative_to(src["case_dir"]).as_posix()
        recorded, _, voxel = read_design(path, len(ds.mesh.entity), ids, xyz, ds.report["inputs"][key])
        require(
            np.allclose(recorded, vd, rtol=1e-9, atol=1e-12), "The mechanical and thermal recipes differ."
        )
    else:
        limit = cfg["cad"]["parts"][str(tag)].get("design_z_max_mm")
        inside = np.ones(len(vd), bool) if limit is None else points[cells, 2].max(axis=1) <= limit + 1e-9
        require(
            inside.any() and np.ptp(vd[inside]) < 1e-10 and not vd[~inside].any(),
            "Uniform recipe does not match the design depth.",
        )
        voxel = np.where(inside, 0, -1)
    rows = ds.settings["materials"][str(tag)]
    layer = layers(cfg, xyz) if path else np.zeros(len(vd))
    return mapped(
        points,
        cells,
        xyz,
        volume,
        vd,
        voxel,
        layer,
        control(cfg).get("jump_pp") if path else None,
        rows if elastic(rows) else None,
    )


def elastic(card):
    rows = card.get("rows", [])
    return (
        len(rows) > 1
        and all(all(r.get(k) is not None for k in ("fraction", "E_GPa", "cte_ppm")) for r in rows)
        and len({r["K"] for r in rows}) == 1
    )


def mechanical_keys(spec, tag, settings):
    if not spec:
        return []
    cfg, path = spec
    part = cfg.get("cad", {}).get("parts", {}).get(str(tag), {})
    if part.get("role") != "heatsink" or not cfg.get("manufacturing", {}).get("design_voxel_size_mm"):
        return []
    keys = ["xy_jump", "xy_slope", "xy_boundary"]
    if path and control(cfg):
        keys.append("xy_excess")
    if elastic(settings["materials"][str(tag)]):
        keys.extend(("cte_jump", "E_jump"))
    return keys


def foam_keys(s, name):
    if s.legacy or s.binding.get("mesh_kind") != "shared-tet" or name not in s.counts:
        return []
    info = s.snapshot
    ref = info.get("uniform")
    if (
        isinstance(ref, dict)
        and "uniform_v" in ref
        and s.audit.get("uniform_volume_fraction") == ref["uniform_v"]
    ):
        # A uniform field is only defined on the one plate identified by its material record.
        spec = info.get("materials", {}).get(name, {})
        return ["vd", "xy_jump", "xy_slope", "xy_boundary"] if spec.get("uniform_base") == ref else []
    if name not in info.get("writeback", {}).get("conductivity_writeback", {}):
        return []
    path = design_path(s.case, s.study.name, s.work.name)
    if not path or not path.is_file() or path.resolve() != path:
        return []
    if info.get("source_design") != str(
        path.parent.relative_to(s.case) / ("summary_" + s.work.name[7:] + ".json")
    ):
        return []
    cfg = s.read(s.study / "config-snapshot.json", optional=True)
    if cfg.get("manufacturing", {}).get("design_voxel_size_mm") is None:
        return []
    return ["vd", "xy_jump", "xy_slope", "xy_boundary"] + (["xy_excess"] if control(cfg) else [])


def native_fields(s, name, m, kappa):
    from .foam_source import npz

    path = s.path(s.study / "mother.npz")
    require(digest(path) == s.binding["mother_sha256"], "Shared solid mapping changed.")
    grid = npz(path, ["entity", "native_" + name])
    ids = grid["native_" + name]
    count = len(grid["entity"])
    require(
        ids.shape == (len(m.xyz),)
        and ids.dtype.kind in "iu"
        and (ids >= 0).all()
        and (ids < count).all()
        and len(np.unique(ids)) == len(ids)
        and (grid["entity"][ids] == s.binding["tags"][name]).all(),
        "Unknown solid cell mapping.",
    )
    ref = s.snapshot.get("uniform")
    if ref:
        plate = m.points[m.cells, 2].max(axis=1) <= ref["Z_mm"] + 1e-9
        require(
            plate.sum() == ref["plate_cells"] and np.isclose(m.weights[plate].sum(), ref["plate_mm3"]),
            "Uniform plate geometry changed.",
        )
        vd = np.where(plate, ref["uniform_v"], 0.0)
        k = np.where(plate, ref["uniform_k"], ref["matrix"])
        maps = {key: np.zeros(len(vd)) for key in ("xy_jump", "xy_slope", "xy_boundary")}
    else:
        cfg = s.read(s.study / "config-snapshot.json")
        csv = design_path(s.case, s.study.name, s.work.name)
        vd, k, voxel = read_design(csv, count, ids, m.xyz, recorded_hash(s, csv))
        maps = mapped(
            m.points, m.cells, m.xyz, m.weights, vd, voxel, layers(cfg, m.xyz), control(cfg).get("jump_pp")
        )
    require(
        np.allclose(kappa, k, rtol=1e-9, atol=1e-10), "Conductivity writeback differs from the stored design."
    )
    if ref or len(s.snapshot["writeback"]["conductivity_writeback"]) == 1:
        require(
            np.isclose(m.weights @ vd, s.audit["strict_diamond_mm3"], rtol=1e-8, atol=1e-6),
            "Diamond volume does not match the OpenFOAM audit.",
        )
    return dict(vd=vd * 100, **maps)
