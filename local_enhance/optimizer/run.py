"""CLI entry point.

    python -m optimizer.run --config cases/demo_heatsink_3d/config.json --mode problem1
    python -m optimizer.run --config cases/demo_heatsink_3d/config.json --mode problem2 --backend openfoam
    python -m optimizer.run --config cases/demo_heatsink_3d/config.json --write-openfoam-case cases/demo_heatsink_3d/openfoam
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from .config import ConfigError, load_config
from .materials import MaterialPrecheckError
from .mma_driver import InfeasibleProblem, finalize, prechecks, run_problem1, run_problem2

log = logging.getLogger("optimizer")


def _warn_size(cfg, n_unknowns: int) -> None:
    from .backend import python_size_warning

    msg = python_size_warning(cfg, n_unknowns)
    if msg:
        log.warning("Backend | %s", msg)


def make_backend(cfg, backend: str, out_dir: Path):
    if cfg.raw.get("cad") is not None:
        from .cad_fem import CadBackend
        from .cad_mesh import CadMesh, read_metadata
        from .cad_setup import cad_setup, fluid_ids, require_ready

        if backend != "python" or cfg.path is None:
            raise ConfigError("Select an imported STEP case and the Python backend.")
        setup = cad_setup(cfg, read_metadata(cfg.base_dir))
        require_ready(setup, cfg)
        min_size = setup.min_mesh_size_mm or cfg.manufacturing.get("min_mesh_size_mm")
        thin = ([tag for tag, part in setup.parts.items() if part.role in ("chip", "tim1")]
                if min_size is not None else None)
        cad = CadBackend(cfg, setup, CadMesh.build(cfg.base_dir, out_dir, setup.mesh_size_mm, fluid_ids(setup),
                                                   min_size, thin))
        _warn_size(cfg, getattr(cad, "n_nodes", cad.n_cells))
        return _wrap_voxels(cfg, cad)
    if backend == "python":
        from .fv_backend import FVBackend

        fv = FVBackend(cfg)
        _warn_size(cfg, fv.n_cells)
        return _wrap_voxels(cfg, fv)
    from .openfoam_backend import OpenFOAMBackend

    return _wrap_voxels(cfg, OpenFOAMBackend(cfg, out_dir / "ofcase"))


def _wrap_voxels(cfg, backend):
    """Manufacturing design voxels: one design variable per voxel instead of per mesh cell."""
    if cfg.manufacturing.get("design_voxel_size_mm") is None:
        return backend
    from .voxel_map import VoxelBackend

    vb = VoxelBackend(backend, cfg)
    log.info("Backend | design voxels %s mm: %d voxels for %d design cells",
             cfg.manufacturing["design_voxel_size_mm"], vb.n_vox, backend.n_design)
    return vb


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m optimizer.run",
                                 description="Diamond/Cu spatially varying conductivity optimisation workbench")
    ap.add_argument("--config", required=True, help="case config.json")
    ap.add_argument("--mode", choices=["problem1", "problem2"], default="problem1",
                    help="problem1: min diamond volume subject to peak T_max <= K_j; problem2: min T_KS s.t. V_dia <= V_budget")
    ap.add_argument("--backend", choices=["python", "openfoam"], default=None,
                    help="solver backend (default: config 'backend')")
    ap.add_argument("--max-iter", type=int, default=None, help="override the iteration limit")
    ap.add_argument("--out", default=None, help="output directory (default: <case>/results/<mode>)")
    ap.add_argument("--write-openfoam-case", metavar="DIR", default=None,
                    help="only write the OpenFOAM case dictionaries (blockMeshDict, ...) to DIR and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    lexical = Path(os.path.abspath(args.config))
    managed = lexical.name == "config.json" and lexical.parent.parent.name == "cases"
    lease = nullcontext(lexical)
    if managed:
        from fastapi import HTTPException
        from gui.projects import ProjectStore

        root = lexical.parents[2]
        if len(lexical.parents) > 4 and lexical.parents[3].name == "projects":
            root = lexical.parents[4]
        from gui.storage_root import APP, data_root
        if root == APP:
            root = data_root()
            lexical = root / lexical.relative_to(APP)
        lease = ProjectStore(root).cli_case(lexical.parent.name)
    try:
        with lease as config_path:
            if managed and lexical.resolve() != config_path.resolve():
                raise ConfigError("The project case path does not match its registered case ID.")
            cfg = load_config(config_path)
            if managed:
                cfg.path = config_path
            return _execute(args, cfg, ap)
    except (ConfigError, OSError, json.JSONDecodeError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if managed and isinstance(exc, HTTPException):
            print(f"config error: {exc.detail}", file=sys.stderr)
            return 2
        raise


def _execute(args, cfg, parser) -> int:
    if args.write_openfoam_case:
        if cfg.raw.get("cad") is not None:
            parser.error("STEP cases use the Python tetrahedral backend.")
        from .openfoam_backend import write_case_dicts

        write_case_dicts(cfg, Path(args.write_openfoam_case))
        print(f"wrote OpenFOAM case dictionaries to {args.write_openfoam_case}")
        return 0

    backend_name = args.backend or cfg["backend"]
    out_dir = Path(args.out) if args.out else cfg.base_dir / cfg["output"]["dir"] / args.mode
    out_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(out_dir / f"run_{args.mode}.log", mode="w")])
    t0 = time.time()
    try:
        backend = make_backend(cfg, backend_name, out_dir)
        design_unit = "voxels" if hasattr(backend, "n_vox") else "cells"
        log.info("Case '%s' | backend %s | %d cells, %d design %s | exterior model '%s' (frozen)",
                 cfg["name"], backend_name, backend.n_cells, backend.n_design, design_unit, cfg["exterior"]["model"])
        pre = prechecks(backend, cfg, args.mode)
        runner = run_problem1 if args.mode == "problem1" else run_problem2
        res = runner(backend, cfg, pre, max_iter=args.max_iter)
        summary = finalize(backend, cfg, res, out_dir)
    except (MaterialPrecheckError, InfeasibleProblem, ConfigError) as e:
        log.error("%s", e)
        return 3
    summary["wall_time_s"] = time.time() - t0
    summary["backend"] = backend_name
    # The default CLI layout gives each mode a dedicated run folder. Retain the
    # historical shared-folder behavior of an explicit output override.
    if args.out is None:
        from gui.cases import atomic_json

        atomic_json(out_dir / "config.json", cfg.raw)
    with open(out_dir / f"summary_{args.mode}.json", "w") as fh:
        json.dump(summary, fh, indent=2)
    log.info("Done in %.1f s. Results in %s", summary["wall_time_s"], out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
