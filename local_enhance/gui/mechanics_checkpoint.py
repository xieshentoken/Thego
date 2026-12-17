"""Replay native shared-tet mechanical transfers using their own archived CFD inputs."""
import hashlib
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np

from optimizer.cad_mesh import CadMesh, tetrahedron_faces
from optimizer.cht.binding import MESH_FILES
from optimizer.cht.shared_mesh import require
from optimizer.cht.temperature_transfer import from_checkpoint
from optimizer.config import load_config
from optimizer.mechanics.model import mesh_id

from . import thermal_sources as thermal


# Historical native transfers predate the FEM replay signature. Use only an
# explicit native record, never retry a failed FEM check through this path.
NATIVE = "OpenFOAM native cell addressing and full betavSolid check"
REPLAY = "verified_native_mechanical_replay"


def native_parent(files, body, record, *, include_replays=False):
    if not files.link or body.iteration is None or body.source not in ("baseline", "verification"):
        return False
    method = record.get("source", {}).get("load_check")
    if method != NATIVE and not (include_replays and method == REPLAY):
        return False
    request = record["request"]
    return (record["case"] == files.case.name and record["study"] == files.study.name
            and record["source"]["iteration"] == body.iteration and record["source"]["source"] == body.source
            and request["search"]["kind"] == "saved"
            and all(request.get(k) == getattr(body, k) for k in ("path", "iteration", "source")))


def checked(files, path, hashes, base):
    key = path.relative_to(base).as_posix()
    expected = hashes.get(key)
    require(expected, f"Missing native load evidence for {key}.")
    files.track(path)
    require(files.hashes[path.relative_to(files.case).as_posix()] == expected,
            f"Native load input changed: {key}.")
    return path


def original_mesh(files, record):
    """The native model binds the study mother mesh and snapshot, not a FEM run config."""
    inputs = record["inputs"]
    stage = "baseline" if files.mode == "baseline" else "verify-" + files.mode
    for p in (files.case / "step.json", files.study / "binding.json", files.study / "config-snapshot.json",
              files.study / "stages.json", files.study / stage / "audit.json"):
        checked(files, p, inputs, files.case)
    if files.mode != "baseline":
        checked(files, files.summary_path, inputs, files.case)
    return checked(files, files.study / "mother.npz", inputs, files.case)


def distribution(files, grid, binding, work, audit, snapshot, source, volumes, report):
    """Rebuild the plate/fins split and check every conductivity against native writeback."""
    case, study = files.case, files.study
    materials = files.read(study / "materials-snapshot.json")
    cfg = load_config(files.track(study / "config-snapshot.json"), for_history=True)
    parts = cfg.raw["cad"]["parts"]
    names = binding["solids"]
    def role(name):
        return parts[str(binding["tags"][name])]["role"]

    design = [name for name in names if role(name) == "heatsink"]
    require(len(design) == 1 and not cfg.transient, "Expected a single steady plate design.")
    base = grid.entity == binding["tags"][design[0]]
    chips = [binding["tags"][n] for n in names if role(n) == "chip"]
    k = np.zeros(len(base))
    for name in names:
        conductivity = materials[name]["k"]
        require(len(set(conductivity)) == 1, "Expected isotropic native conductivity.")
        k[grid.entity == binding["tags"][name]] = conductivity[0]
    require(np.all(k > 0), "Incomplete solid conductivities.")
    height = report["design_z_max_mm"]
    z = grid.points_mm[grid.tetrahedra[base], 2]
    plate = np.zeros(len(base), dtype=bool)
    plate[base] = z.max(axis=1) <= height
    require(plate.any() and np.all(z[~plate[base]].min(axis=1) >= height)
            and np.isclose(volumes[plate].sum()*1e9, report["plate_volume_mm3"], atol=1e-6, rtol=0),
            "Native plate partition changed.")
    if source == "baseline":
        model = files.read(study / "uniform-base.json")["model"]
        require(model == snapshot["uniform"] == audit["uniform"] and height == model["Z_mm"],
                "Uniform plate model changed.")
        fraction = np.zeros(len(base))
        fraction[plate] = model["uniform_v"]
        k[plate] = model["uniform_k"]
    else:
        require(snapshot["source_design"] == files.summary_path.relative_to(case).as_posix(),
                "Native source design changed.")
        rows = np.loadtxt(files.track(files.run / f"vd_final_{files.mode}.csv"), delimiter=",",
                          skiprows=1, usecols=(4, 6, 10), ndmin=2)
        table = np.loadtxt(files.track(files.run / f"manufacturing_{files.mode}.csv"), delimiter=",",
                           skiprows=1, ndmin=2)
        require(len(rows) == len(base) and table.shape[1] >= 7, "Incomplete native recipe.")
        ids = rows[plate, 2]
        require(np.all((ids >= 0) & (ids < len(table)) & (ids == np.floor(ids)))
                and np.array_equal(rows[plate, 0], table[ids.astype(int), 6]), "Changed native recipe.")
        fraction = rows[:, 0]
        k[base] = rows[base, 1]
    require(np.isfinite(k).all() and np.all(k > 0) and np.all(fraction[~plate] == 0)
            and np.all((fraction >= 0) & (fraction <= 1))
            and np.isclose(volumes @ fraction * 1e9, audit["strict_diamond_mm3"], rtol=0, atol=1e-6),
            "Incorrect native filler distribution.")
    return cfg, design, base, np.flatnonzero(np.isin(grid.entity, chips)), fraction, k


def replay(files, body, folder, record):
    work, audit = files.checkpoint(body.source)
    original = original_mesh(files, record)
    binding = files.read(files.study / "binding.json")
    snapshot = files.read(work / "input-snapshot.json")
    source = record["source"]
    require(binding["mesh_kind"] == "shared-tet" and binding["mesh_sha256"] == snapshot["mesh_sha256"]
            == audit["mesh_sha256"] == source["mesh_sha256"], "Native mesh changed.")
    required = [files.case / "source.step", work / "input-snapshot.json", files.study / "materials-snapshot.json"]
    for name in binding["solids"]:
        require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name), "Invalid native region.")
        required.append(work / str(body.iteration) / name / "T")
        for part in MESH_FILES - {"boundary"}:
            sub = Path("constant") / name / "polyMesh" / part
            required.extend((work / sub, files.study / "mesh" / sub))
    if body.source == "baseline":
        required.append(files.study / "uniform-base.json")
    else:
        required.extend(files.run / f"{name}_{files.mode}.csv" for name in ("vd_final", "manufacturing"))
    inputs = record["inputs"]
    require(all(p.relative_to(files.case).as_posix() in inputs for p in required),
            "Incomplete native checkpoint manifest.")
    for key in inputs:
        checked(files, files.case / key, inputs, files.case)
    require(inputs["source.step"] == binding["source_sha256"] == files.read(files.case / "step.json")["sha256"]
            and inputs[original.relative_to(files.case).as_posix()] == binding["mother_sha256"],
            "Changed native CAD or mother mesh.")
    grid = CadMesh.open(original)
    mesh = mesh_id(grid)
    require(mesh == record["request"]["settings"]["mesh"], "Archived mesh mismatch.")
    if files.mode != "baseline":
        require(mesh == mesh_id(CadMesh.open(files.track(files.run / "cad_mesh.npz"))), "Run mesh mismatch.")
    xyz = grid.points_mm[grid.tetrahedra]
    volumes = np.abs(np.linalg.det(xyz[:, 1:] - xyz[:, :1])) / 6e9
    cfg, design, base, chip, fraction, k = distribution(
        files, grid, binding, work, audit, snapshot, body.source, volumes, source)
    for name in design:
        checked(files, work / str(body.iteration) / name / "betavSolid", inputs, files.case)
    backend = SimpleNamespace(mesh=grid, cfg=cfg, V=volumes, centre=xyz.mean(axis=1)*1e-3,
                              cells=grid.tetrahedra, heatsink=base, chip=chip,
                              contacts=tetrahedron_faces(grid)[2])
    nodes, projection = from_checkpoint(backend, files.study, work, binding, audit, design, k)
    path = checked(files, folder / "fields.npz", record["files"], folder)
    with ZipFile(path) as archive:
        require(sum(x.file_size for x in archive.infolist()) <= 4 * 1024**3, "Oversized mechanical archive.")
    with np.load(path, allow_pickle=False) as values:
        require(np.array_equal(values["vd"], fraction) and np.array_equal(values["T"], nodes)
                and np.array_equal(values["entity"], grid.entity) and np.array_equal(values["points"], grid.points_mm),
                "Native transfer differs from the archived load.")
    backend.temperature = nodes
    load = hashlib.sha256(mesh.encode())
    for values in (nodes, fraction, k):
        load.update(np.ascontiguousarray(values, dtype="<f8"))
    report = {**source, **projection, "load_check": REPLAY, "original_analysis": folder.name,
              "local_thermal_load_sha256": load.hexdigest()}
    fields = dict(T=nodes[grid.tetrahedra].mean(axis=1), vd_phys=fraction, kappa=k)
    files.verify()
    return thermal.ThermalDesign(backend, fraction, fields, report)


def resolve(files, body):
    if files.link and body.iteration is not None and body.source in ("baseline", "verification"):
        matches = []
        for path in (files.case / "mechanics").glob("*/analysis.json"):
            if not re.fullmatch("[a-f0-9]{32}", path.parent.name) or path.resolve() != path:
                continue
            try:
                record = json.loads(path.read_bytes())
                match = native_parent(files, body, record)
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                logging.getLogger(__name__).warning("Unreadable mechanical transfer %s", path.parent.name)
                continue
            if match:
                require(record["id"] == path.parent.name, "Native history identity changed.")
                matches.append((path, record))
        require(len(matches) <= 1, "Ambiguous native transfer.")
        if matches:
            path, record = matches[0]
            require(files.read(path) == record, "Native history changed during review.")
            return replay(files, body, path.parent, record)
        if files.mode == "baseline":
            require(not files.read(files.study / "baseline/input-snapshot.json").get("uniform"),
                    "Uniform baseline requires a verified plate transfer.")
    return thermal.resolve(files, body.source)
