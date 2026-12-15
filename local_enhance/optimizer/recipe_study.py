"""Replay a saved continuous design under another manufacturing recipe set."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
from uuid import uuid4
from zipfile import ZipFile

import numpy as np

from .cad_mesh import RUN_MESH, CadMesh, read_metadata
from .colab_packet import file_hash
from .config import load_config

SOURCE_FILE = "continuous_{}.npz"


def design_centres(backend):
    return backend.voxel_centre if hasattr(backend, "voxel_centre") else backend.centre[backend.hs]


def save_source(backend, cfg, result, folder, summary):
    ev, raw = result.continuous, result.continuous_raw
    if ev is None and result.mode == "problem1" and any(r.phase == "cont" for r in result.history):
        raw, ev = result.x, result.ev
    if ev is None and result.trivial:
        # A fixed manufacturing recipe alone does not establish a continuous optimum.
        low = cfg.v_min if cfg.v_min_mode == "all" else 0.0
        if (result.mode == "problem1" and result.pre["v_trivial"] == low) or (
                result.mode == "problem2" and not cfg.transient and not cfg.allow_pure_diamond
                and result.pre["v_trivial"] == cfg.composite_v_max):
            raw, ev = result.x, result.ev
    if ev is None:
        return
    arrays = {"source_id": uuid4().hex, "physical": ev.vd_phys, "raw": raw,
              "centres_m": design_centres(backend), "volumes": backend.V_design}
    inner = getattr(backend, "inner", backend)
    if hasattr(inner, "recipe_binding"):
        arrays["binding"] = json.dumps(inner.recipe_binding)
        arrays.update(zip(("wall_faces", "areas", "h", "tref"), inner.wall, strict=True))
    mesh = folder / RUN_MESH
    if mesh.is_file():
        arrays["mesh_sha256"] = file_hash(mesh)
    if cfg["exterior"]["model"] == "csv":
        arrays["wall_sha256"] = file_hash(cfg.base_dir / cfg["exterior"]["csv"])
    path = folder / SOURCE_FILE.format(result.mode)
    np.savez_compressed(path, **arrays)
    summary["continuous_design"] = {"sha256": file_hash(path), "T_max": ev.T_max,
                                    "T_KS": ev.T_ks, "V_dia_mm3": ev.V_dia * 1e9}
    summary["files"]["continuous"] = str(path)


def recipe_config(original, mode, levels):
    if not levels or any(type(v) not in (float, int) or not np.isfinite(v) for v in levels):
        raise ValueError("Enter a finite list of recipe fractions.")
    if sorted(set(levels)) != levels:
        raise ValueError("List each recipe once in ascending order.")
    raw = deepcopy(original)
    if mode == "problem1":
        raw["output"]["quantize_levels"] = levels
    elif mode == "problem2":
        raw["optimization"]["problem2"]["levels"] = levels
    else:
        raise ValueError("Unknown optimisation mode.")
    return load_config(None, raw)


def replay_backend(cfg, source, folder, target, backend_name):
    from .cad_fem import CadBackend
    from .cad_setup import cad_setup
    from .cht.optimization import TransferredBackend
    from .run import make_backend, _wrap_voxels

    if not cfg.raw.get("cad"):
        return make_backend(cfg, backend_name, target)
    mesh_file = folder / RUN_MESH
    if file_hash(mesh_file) != str(source["mesh_sha256"]):
        raise ValueError("The STEP mesh differs from the continuous run.")
    shutil.copyfile(mesh_file, target / RUN_MESH)
    grid = CadMesh.open(mesh_file)
    setup = cad_setup(cfg, read_metadata(cfg.base_dir))
    if "binding" in source:
        wall = [source[key] for key in ("wall_faces", "areas", "h", "tref")]
        inner = TransferredBackend(cfg, setup, grid, json.loads(str(source["binding"])), wall)
    else:
        inner = CadBackend(cfg, setup, grid)
    return _wrap_voxels(cfg, inner)


def analyze(source_dir: Path, target: Path, cfg, mode, original, progress, check):
    from .mma_driver import OptResult, finalize, prechecks, run_problem2

    record = original["continuous_design"]
    path = source_dir / SOURCE_FILE.format(mode)
    if path.is_symlink() or file_hash(path) != record["sha256"]:
        raise ValueError("The continuous design does not match the saved run.")
    with ZipFile(path) as archive:
        if sum(item.file_size for item in archive.infolist()) > 256 * 1024**2:
            raise ValueError("Continuous design exceeds the array size limit.")
    with np.load(path, allow_pickle=False) as source:
        if "wall_sha256" in source and file_hash(cfg.base_dir / cfg["exterior"]["csv"]) != str(source["wall_sha256"]):
            raise ValueError("The wet-wall CSV differs from the continuous run.")
        backend = replay_backend(cfg, source, source_dir, target, original.get("backend", "python"))
        raw, physical, volume = (source[k] for k in ("raw", "physical", "volumes"))
        centres = design_centres(backend)
        if source["centres_m"].shape != centres.shape or not np.allclose(source["centres_m"], centres, rtol=1e-12, atol=1e-15):
            raise ValueError("The design units differ from the original continuous run.")
    if any(a.shape != (backend.n_design,) or not np.isfinite(a).all() for a in (raw, physical, volume)):
        raise ValueError("Continuous field and design mesh are incompatible.")
    if (not np.allclose(volume, backend.V_design, rtol=1e-11, atol=0)
            or np.any((physical < 0) | (physical > 1)) or np.any((raw < 0) | (raw > 1))):
        raise ValueError("Continuous field or design volumes differ from the saved run.")
    check()
    if mode == "problem1":
        pre = deepcopy(original["stage0"])
        pre.pop("trivial", None)
        pre.pop("v_trivial", None)
        backend.configure_ks_beta(pre["ks_beta_effective"])
    else:
        pre = prechecks(backend, cfg, mode)
    for key in ("K_j", "V_budget_mm3"):
        if key in original["stage0"] and not np.isclose(pre[key], original["stage0"][key], rtol=1e-10, atol=1e-10):
            raise ValueError("The original optimisation constraint changed.")
    progress("Checking the saved continuous field")
    ev = backend.evaluate(physical, apply_filter=False)
    if not np.isclose(ev.T_max, record["T_max"], rtol=0, atol=0.01) or not np.isclose(
            ev.V_dia * 1e9, record["V_dia_mm3"], rtol=1e-9, atol=1e-9):
        raise ValueError("The saved continuous temperature or diamond volume could not be reproduced.")

    def iteration(rec, _evaluation):
        check()
        progress(f"Refining recipes, iteration {rec.iter}")

    if mode == "problem2":
        result = run_problem2(backend, cfg, pre, callback=iteration, from_continuous=raw)
    else:
        result = OptResult(mode, raw, ev, [], pre, continuous=ev, continuous_raw=raw)
    check()
    summary = finalize(backend, cfg, result, target, comparison_progress=lambda _: check(), save_continuous=False)
    check()
    shutil.copyfile(path, target / path.name)
    summary.update(continuous_design=record, recipe_variant=True, backend=original.get("backend", "python"))
    summary["files"]["continuous"] = str(target / path.name)
    if "baseline_transfer" in original:
        summary["baseline_transfer"] = original["baseline_transfer"]
        summary["verified_final"]["heat_removed_W"] = backend.check_energy()
    return summary
