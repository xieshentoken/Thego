"""Analyzer routes are intentionally separate from the job and project mutation APIs."""

from __future__ import annotations

import gzip
import json
import zlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from threading import BoundedSemaphore
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ..cases import require_workbench_origin
from . import bundles, catalog, export, preview
from .presentation import save_alias
from .section import EmptySection
from .service import Overview, Selection, Service, stamp


class Alias(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str = Field(max_length=60)


@contextmanager
def errors():
    try:
        yield
    except (
        BadZipFile,
        zlib.error,
        EOFError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        OSError,
        ValueError,
        RuntimeError,
        RecursionError,
    ) as exc:
        raise HTTPException(422, detail=str(exc)[:350] or "Invalid result.") from exc


def download(name, operation):
    tmp = TemporaryDirectory(prefix="thego-export-")
    try:
        target = Path(tmp.name) / name
        operation(target)
        return FileResponse(
            target,
            filename=name,
            media_type="application/zip",
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(tmp.cleanup),
        )
    except BaseException:
        tmp.cleanup()
        raise


def router(root, static):
    api = APIRouter()
    service = Service(root)
    uploads = BoundedSemaphore(2)
    previews = BoundedSemaphore(2)

    @api.get("/analyzer")
    def page():
        return FileResponse(static / "analyzer.html", headers={"Cache-Control": "no-store"})

    @api.get("/api/analyzer/sources")
    def sources(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with service.lock, errors():
            return list(preview.listing(service.records().values()))

    @api.get("/api/analyzer/source/{key}/surface/{digest}")
    def surface(key: str, digest: str, request: Request):
        with previews, errors():
            with service.lock:
                row = service.lookup(key)
            data = preview.surface_bytes(row, digest)
            headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
            if "gzip" in request.headers.get("accept-encoding", ""):
                data = gzip.compress(data, compresslevel=1)
                headers["Content-Encoding"] = "gzip"
            return Response(data, media_type="application/octet-stream", headers=headers)

    @api.put("/api/analyzer/source/{key}/alias")
    def rename(key: str, body: Alias, request: Request):
        require_workbench_origin(request)
        with service.lock, errors():
            src = service.lookup(key)
            if src.get("imported"):
                raise ValueError("Temporary imports are read-only.")
            return {"id": key, "alias": save_alias(service.root(), key, body.alias)}

    @api.get("/api/analyzer/source/{key}")
    def source(key: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with service.lock, errors():
            return service.describe(service.lookup(key))

    @api.post("/api/analyzer/view")
    def view(request: Request, selection: Selection):
        require_workbench_origin(request)
        with errors():
            with service.lock:
                info, plots, _ = service.view(selection)
            data = json.dumps(
                export.display(info, plots), ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
            if len(data) > 65536 and "gzip" in request.headers.get("accept-encoding", ""):
                data = gzip.compress(data, compresslevel=1)
                headers["Content-Encoding"] = "gzip"
            return Response(data, media_type="application/json", headers=headers)

    @api.post("/api/analyzer/overview")
    async def overview(request: Request, response: Response, selection: Overview):
        require_workbench_origin(request)
        response.headers["Cache-Control"] = "no-store"
        regions, issues = [], []
        with errors():
            revision = await run_in_threadpool(service.revisions, selection)
            for region in dict.fromkeys(selection.regions):
                if await request.is_disconnected():
                    raise HTTPException(400, "Overview cancelled.")
                q = selection.model_copy(update={"region": region})
                try:
                    row, reason, current = await run_in_threadpool(service.overview_region, q)
                except EmptySection:
                    # A valid empty intersection contributes no samples and no zeros.
                    continue
                except ValueError as exc:
                    issues.append(f"{region} · {str(exc)[:350]}")
                    continue
                if current != revision:
                    raise ValueError("Inputs changed during overview. Select the records again.")
                regions.append(row)
                if reason:
                    issues.append(f"{region} · {reason}")
            if revision != await run_in_threadpool(service.revisions, selection):
                raise ValueError("Inputs changed during overview. Select the records again.")
        return dict(revision=revision, regions=regions, issues=issues)

    @api.post("/api/analyzer/export")
    def csv(request: Request, selection: Selection):
        require_workbench_origin(request)
        with errors():
            with service.lock:
                result = service.view(selection)
            return download("thego-fields.zip", lambda target: export.write(target, selection, *result))

    @api.get("/api/analyzer/package/{key}")
    def package(key: str):
        with service.lock, errors():
            src = service.lookup(key)
            before = stamp(src)
            service.describe(src)

            def build(target):
                bundles.build(src, target)
                if before != stamp(src):
                    raise ValueError("Result changed during packaging.")

            return download("thego-" + src["solver"] + "-" + key[:8] + ".zip", build)

    @api.post("/api/analyzer/import")
    async def upload(request: Request):
        require_workbench_origin(request)
        if request.headers.get("content-type") != "application/zip":
            raise HTTPException(415, "Choose a Thego single-result ZIP package.")

        def parse(file):
            with service.lock, errors():
                return service.attachments.preview(file, service.describe)

        if not uploads.acquire(blocking=False):
            raise HTTPException(429, "Two uploads are in progress. Try again when one finishes.")
        try:
            with SpooledTemporaryFile(max_size=4 << 20) as fp:
                async for chunk in request.stream():
                    if fp.tell() + len(chunk) > bundles.LIMIT:
                        raise HTTPException(413, "Package exceeds the 1 GiB limit.")
                    await run_in_threadpool(fp.write, chunk)
                fp.seek(0)
                result = await run_in_threadpool(parse, fp)
                if await request.is_disconnected():
                    await run_in_threadpool(discard, result["token"])
                    raise HTTPException(400, "Upload was cancelled.")
                return result
        finally:
            uploads.release()

    def discard(token):
        with service.lock:
            service.attachments.remove(token)
            service.clear()

    @api.post("/api/analyzer/import/{token}")
    def confirm(request: Request, token: str):
        require_workbench_origin(request)
        with service.lock, errors():
            return service.attachments.confirm(token)

    @api.delete("/api/analyzer/import/{token}")
    def remove(request: Request, token: str):
        require_workbench_origin(request)
        with errors():
            discard(token)
            return {"removed": True}

    @api.delete("/api/analyzer/cache")
    def clear(request: Request):
        require_workbench_origin(request)
        with service.lock:
            service.clear()
            return {"cleared": True}

    return api
