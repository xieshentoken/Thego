"""Submission identity and per-result measurements. Never capture credentials or CLI arguments."""
from __future__ import annotations

import hashlib
from importlib import metadata
import json
import platform
import time
from math import isfinite

from fastapi import HTTPException

from optimizer import __version__
from .storage_root import APP, file_hash
from .projects import _write

NAME = "run_manifest.json"
OUTPUTS = ("fields.npz", "solve.inp", "solve.dat", "solve.frd", "audit.json", "analysis.json", "cad_mesh.npz", "input-wall.csv", "config.json",
           "input-snapshot.json", "request.json", "transfer-v1/manifest.json",
           "summary_problem*.json", "vd_final_problem*.csv", "history_problem*.csv",
           "continuous_problem*.npz", "result_problem*.vtk", "transient_trace_problem*.csv")
STUDY = ("conditions.json", "config-snapshot.json", "materials-snapshot.json", "binding.json",
         "operating.json", "mother.npz", "strict.tar.gz", "mother.msh.gz", "derived.json",
         "continuation.json", "warm/*/*", "warm/*/*/*", "wet-addressing.npz", "baseline/audit.json", "flow-inputs/*", "mesh/constant/*/polyMesh/*")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                     ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def hashes(folder, patterns):
    base = folder.resolve()
    return {p.relative_to(folder).as_posix(): file_hash(p)
            for pattern in patterns for p in sorted(folder.glob(pattern))
            if p.is_file() and p.resolve() == base / p.relative_to(folder)}


def build():
    code = hashes(APP, ("gui/**/*.py", "optimizer/**/*.py", "plugin/**/*.py",
                        "gui/static/*.js", "gui/static/*.html", "gui/static/*.css",
                        "solver/**/*.C", "solver/**/*.H", "solver/**/Make/*", "requirements*.lock"))
    return digest(code)


def environment():
    versions = {"Python": platform.python_version()}
    for lib in ("numpy", "scipy", "gmsh", "fastapi", "starlette", "uvicorn", "pydantic", "python-multipart"):
        try:
            versions[lib] = metadata.version(lib)
        except metadata.PackageNotFoundError:
            versions[lib] = "Unknown"
    return versions


def freeze(stage, *, case=None, study=None, settings=None, inputs=None, location="Local"):
    files = hashes(case, ("source.step", "step.json")) if case else {}
    if study:
        files.update({f"study/{k}": v for k, v in hashes(study, STUDY).items()})
    return dict(schema=1, version=__version__, build_sha256=build(), submitted=time.time(),
                stage=stage, location=location, submitter=environment(), study=study.name if study else None,
                settings_sha256=digest(settings), files=files, inputs=dict(inputs or {}))


def measurements(folder):
    # Read only solver summaries. A returned packet does not imply that the audit passed.
    data = {}
    for name in ("audit.json", "summary_problem1.json", "summary_problem2.json", "analysis.json"):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            continue
        value = json.loads(path.read_bytes())
        fields = value.get("verified_final", value)
        for key in ("accepted", "iteration", "peak_K", "T_max", "V_dia_mm3", "constraint_satisfied",
                    "verdict", "max_energy_error", "input_power_W", "source_iteration", "parent_study"):
            x = fields.get(key)
            if isinstance(x, (str, bool)) or isinstance(x, (float, int)) and isfinite(x):
                data[key] = x
        for key in ("energy_error", "checks"):
            if isinstance(fields.get(key), dict):
                data[key] = fields[key]
    return data


def publish(folder, submission, status, *, runtime=None, solver=None, stage=None, metrics=None):
    if not submission:  # A pre-upgrade remote job may return after a restart.
        return
    result = dict(submission=submission, submission_sha256=digest(submission), status=status,
                  finished=time.time(), stage=stage or submission["stage"], solver=solver or "Unknown",
                  runtime=runtime or (submission["submitter"] if submission["location"] == "Local" else "Unknown"),
                  outputs=hashes(folder, OUTPUTS), metrics={**measurements(folder), **(metrics or {})})
    _write(folder / NAME, result)


def read(folder):
    answer = {}
    for name in (NAME, "tools.json"):
        source = folder / name
        if not source.exists():
            continue
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 4 * 1024**2:
            raise HTTPException(422, "Invalid calculation record.")
        try:
            value = json.loads(source.read_bytes(), parse_constant=lambda x: None)
            if not isinstance(value, dict):
                raise ValueError
            digest(value)
            if name == NAME and (not isinstance(value.get("submission"), dict)
                                 or value.get("submission_sha256") != digest(value["submission"])):
                raise ValueError
        except (ValueError, RecursionError):
            raise HTTPException(422, "Damaged calculation record.") from None
        answer[name] = value
    return answer
