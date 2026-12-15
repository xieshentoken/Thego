"""Serve a prepared CHT snapshot without running a solver."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

from optimizer.cad_mesh import METADATA

from .cases import case_config_path
from .run_history import read_checkpoint

ARCHIVE = Path("cht/visualization-v1")
POSTPROCESSOR = Path(__file__).resolve().parents[1] / "postprocess/cht_vtk.py"
GZIP_HEADERS = {"Content-Encoding": "gzip"}
SECTION_AXIS = {"xy": 2, "xz": 1, "yz": 0}
slice_lock = Lock()
log = logging.getLogger(__name__)


def snapshot(root: Path, case: str, checkpoint: str | None = None) -> tuple[Path, dict]:
    folder = case_config_path(root, case).parent
    audit = read_checkpoint(root, checkpoint) if checkpoint is not None else None
    if audit is not None and (audit["case"] != case or not audit["has_fields"]):
        raise HTTPException(404, "No fields for this OpenFOAM checkpoint.")
    archive = (root / audit["path"]).parent / ARCHIVE.name if audit else folder / ARCHIVE
    if not archive.resolve().is_relative_to(folder.resolve()):
        raise HTTPException(404, "No CHT snapshot for this case.")
    try:
        manifest = json.loads((archive / "manifest.json").read_text())
        metadata = json.loads((folder / METADATA).read_text())
    except FileNotFoundError as exc:
        raise HTTPException(404, "No CHT snapshot for this case.") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(422, "The CHT snapshot metadata is unreadable.") from exc
    if manifest.get("schema") != 1 or not manifest.get("cadSha256") or manifest["cadSha256"] != metadata.get("sha256"):
        raise HTTPException(409, "The CHT snapshot does not match this STEP file.")
    if audit and (manifest.get("step") != audit["iteration"] or manifest.get("checkpoint") !=
                  {key: audit[key] for key in ("study", "stage", "iteration")}):
        raise HTTPException(409, "The saved fields do not match this OpenFOAM checkpoint.")
    return archive, manifest


def pvpython() -> str:
    configured = os.environ.get("THEGO_PVPYTHON") or shutil.which("pvpython")
    candidates = [Path(configured)] if configured else sorted(
        Path("/Applications").glob("ParaView-*.app/Contents/bin/pvpython"), reverse=True
    )
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise HTTPException(503, "ParaView’s pvpython is required for CHT field sections.")


@lru_cache(maxsize=16)
def section_bytes(archive: Path, revision: int, plane: str, coordinate: float,
                  field: str, entities: tuple[int, ...]) -> bytes:
    # Only one native VTK section worker at a time. Large datasets use substantially more RAM than their archives.
    if not slice_lock.acquire(timeout=10):
        raise HTTPException(503, "Another CHT section is being prepared. Try again shortly.")
    try:
        with tempfile.TemporaryDirectory(prefix="thego-cht-section-") as scratch:
            output = Path(scratch) / "section.json.gz"
            command = [pvpython(), "--no-mpi", "--disable-registry", str(POSTPROCESSOR), "slice", str(archive),
                       str(output), plane, str(coordinate), field, *map(str, entities)]
            try:
                subprocess.run(command, check=True, capture_output=True, timeout=45, text=True)
                return output.read_bytes()
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("CHT section worker failed: %s", getattr(exc, "stderr", None) or exc)
                raise HTTPException(503, "Could not prepare the CHT section.") from exc
    finally:
        slice_lock.release()


def create_cht_router(root: Callable[[], Path]) -> APIRouter:
    router = APIRouter(prefix="/api/cht")

    @router.get("/{case}/manifest")
    def manifest(case: str, checkpoint: str | None = None, optional: bool = False) -> dict | None:
        base = root()
        if optional and checkpoint is None:
            folder = case_config_path(base, case).parent
            if not (folder / ARCHIVE / "manifest.json").exists():
                return None
        return snapshot(base, case, checkpoint)[1]

    @router.get("/{case}/surface/{entity}")
    def surface(case: str, entity: int, checkpoint: str | None = None):
        archive, info = snapshot(root(), case, checkpoint)
        if not any(r["entity"] == entity for r in info["regions"]):
            raise HTTPException(404, "Unknown CHT region.")
        return FileResponse(archive / f"{entity}.surface.json.gz", media_type="application/json", headers=GZIP_HEADERS)

    @router.get("/{case}/flow")
    def flow(case: str, checkpoint: str | None = None):
        archive, _ = snapshot(root(), case, checkpoint)
        return FileResponse(archive / "flow.json.gz", media_type="application/json", headers=GZIP_HEADERS)

    @router.get("/{case}/section")
    def section(case: str, plane: Literal["xy", "xz", "yz"], field: Literal["T", "speed", "p"],
                position: Annotated[int, Query(ge=0, le=1000)],
                entity: Annotated[list[int], Query(max_length=128)], checkpoint: str | None = None):
        archive, info = snapshot(root(), case, checkpoint)
        regions = {r["entity"]: r for r in info["regions"]}
        if any(i not in regions or field not in regions[i]["fields"] for i in entity):
            raise HTTPException(422, "This field is unavailable in one or more selected regions.")
        axis = SECTION_AXIS[plane]
        lo, hi = (info["bounds"][key][axis] for key in ("lo", "hi"))
        coordinate = round(lo + (hi - lo) * (position + 0.5) / 1001, 6)
        content = section_bytes(archive, (archive / "manifest.json").stat().st_mtime_ns, plane,
                                coordinate, field, tuple(sorted(set(entity))))
        return Response(content, media_type="application/json", headers=GZIP_HEADERS)

    return router
