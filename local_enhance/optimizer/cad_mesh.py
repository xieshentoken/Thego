"""File contract for the isolated STEP reader and mesher."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import ConfigError

SOURCE = "source.step"
METADATA = "step.json"
SURFACE = "step_surface.npz"
RUN_MESH = "cad_mesh.npz"
MAX_TETRAHEDRA = 300_000


def worker_args(operation: str, source: Path, output: Path, size_mm: float | None = None,
                fluid: list[int] | None = None, min_size_mm: float | None = None,
                thin: list[int] | None = None) -> list[str]:
    args = [sys.executable, str(Path(__file__).with_name("cad_worker.py")), operation,
            str(source), str(output)]
    if size_mm is not None:
        args.append(str(size_mm))
    if fluid:
        args.extend(["--fluid", *map(str, fluid)])
    if min_size_mm:
        args.extend(["--min-size", str(min_size_mm)])
    if thin:
        args.extend(["--thin", *map(str, thin)])
    return args


def run_worker(operation: str, source: Path, output: Path, size_mm: float | None = None,
               fluid: list[int] | None = None, min_size_mm: float | None = None,
               thin: list[int] | None = None) -> None:
    args = worker_args(operation, source, output, size_mm, fluid, min_size_mm, thin)
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise ConfigError("STEP processing exceeded 180 seconds. Try a larger mesh size for the volume mesh.") from exc
    if result.returncode:
        error = result.stderr.strip().splitlines()
        detail = error[-1] if error else f"worker exited with status {result.returncode}"
        raise ConfigError(f"{detail}")


def read_metadata(case_dir: Path) -> dict:
    try:
        return json.loads((case_dir / METADATA).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("The imported STEP case is unavailable.") from exc


@dataclass(frozen=True)
class CadMesh:
    points_mm: np.ndarray
    tetrahedra: np.ndarray
    entity: np.ndarray
    wet_faces: np.ndarray | None = None

    @classmethod
    def open(cls, path: Path) -> CadMesh:
        with np.load(path, allow_pickle=False) as mesh:
            return cls(mesh["points_mm"], mesh["tetrahedra"], mesh["entity"], mesh.get("wet_faces"))

    @classmethod
    def build(cls, case_dir: Path, out_dir: Path, size_mm: float, fluid: list[int] | None = None,
              min_size_mm: float | None = None, thin: list[int] | None = None) -> CadMesh:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / RUN_MESH
        run_worker("mesh", case_dir / SOURCE, path, size_mm, fluid, min_size_mm, thin)
        return cls.open(path)


def tetrahedron_faces(mesh: CadMesh, *, packed=False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return oriented surface triangles, their owner cells, and internal cell pairs."""
    local_faces = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]]
    faces = mesh.tetrahedra[:, local_faces].reshape(-1, 3)
    if packed and len(mesh.points_mm) <= 1 << 21:
        # Analyzer only, after connectivity validation. Same lexicographic
        # order and same first/last owner, without sorting structured tuples.
        a, b, c = np.sort(faces.astype(np.int64, copy=False), axis=1).T
        keys = (a << 42) | (b << 21) | c
        order = np.argsort(keys)
        ordered = keys[order]
        start = np.r_[0, np.flatnonzero(ordered[1:] != ordered[:-1]) + 1]
        counts = np.diff(np.r_[start, len(order)])
        left, right = order[start], order[start + counts - 1]
        first, last = np.minimum(left, right), np.maximum(left, right)
        del left, right
        del ordered, order, keys, start, a, b, c
    else:
        _, first, inverse, counts = np.unique(np.sort(faces, axis=1), axis=0,
                                              return_index=True, return_inverse=True, return_counts=True)
        last = np.zeros(len(first), dtype=np.intp)
        np.maximum.at(last, inverse, np.arange(len(faces)))
    if np.any(counts > 2):
        raise ConfigError("The STEP mesh contains a non-manifold tetrahedral face.")
    near = counts == 2
    boundary = first[counts == 1]
    exterior = faces[boundary].copy()
    owner = boundary // 4
    xyz = mesh.points_mm[exterior]
    opposite = mesh.points_mm[mesh.tetrahedra[owner, boundary % 4]]
    normal = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
    reversed_faces = np.einsum("ij,ij->i", normal, opposite - xyz[:, 0]) > 0
    exterior[reversed_faces] = exterior[reversed_faces][:, ::-1]
    return exterior, owner, np.column_stack((first[near] // 4, last[near] // 4))


def entity_interfaces(mesh: CadMesh, contacts: np.ndarray) -> np.ndarray:
    """Return shared triangles and two owners between different STEP entities."""
    pairs = contacts[mesh.entity[contacts[:, 0]] != mesh.entity[contacts[:, 1]]]
    a, b = mesh.tetrahedra[pairs[:, 0]], mesh.tetrahedra[pairs[:, 1]]
    shared = a[np.any(a[:, :, None] == b[:, None, :], axis=2)].reshape((-1, 3))
    return np.column_stack((shared, pairs))


def surface_payload(case_dir: Path) -> dict:
    with np.load(case_dir / SURFACE, allow_pickle=False) as surface:
        return {key: surface[key].tolist() for key in ("points", "faces", "entity")}
