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

from anyio import from_thread
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ..cases import require_workbench_origin
from . import distribution
from . import bundles, catalog, export, preview
from . import field_preview, skin, studies, wire
from .presentation import save_alias
from .section import EmptySection
from .service import Overview, Selection, Service, stamp


class CacheLimit(BaseModel):
    limit: int = Field(strict=True, ge=0, le=16384)


class Visibility(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hidden: bool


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
    statistics = BoundedSemaphore(2)
    previews = BoundedSemaphore(2)

    @api.get("/analyzer")
    def page():
        return FileResponse(static / "analyzer.html", headers={"Cache-Control": "no-store"})

    @api.get("/api/analyzer/sources")
    def sources(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with service.lock, errors():
            return list(preview.listing(studies.annotate(root(), service.records().values())))

    @api.get("/api/analyzer/study/{key}/diagnostics")
    def diagnostics(key: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with service.lock, errors():
            return studies.diagnostics(root(), key)

    @api.put("/api/analyzer/study/{key}/visibility")
    def visibility(key: str, body: Visibility, request: Request):
        require_workbench_origin(request)
        with service.lock, errors():
            return studies.visibility(root(), key, body.hidden)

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

    @api.get("/api/analyzer/source/{key}/field-preview")
    def loading_preview(key: str, region: str = "", field: str = "T"):
        with previews, errors():
            with service.lock:
                src = service.lookup(key)
                hot = service.has_field(key, region, field)
            data = None if hot else field_preview.load(src, region, field)
            headers = {"Cache-Control": "no-store"}
            if data is None:
                return Response(status_code=204, headers=headers)
            return Response(json.dumps(data, allow_nan=False, separators=(",", ":")),
                            media_type="application/json", headers=headers)

    @api.get("/api/analyzer/source/{key}")
    def source(key: str, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with service.lock, errors():
            record = service.describe(service.lookup(key))
        # Large structural records repeat the field catalogue on each patch.
        # Avoid a recursive framework conversion of already JSON-native values.
        if len(record.get("regions", ())) < 100:
            return record
        try:
            data = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        except TypeError:
            return record
        headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
        if "gzip" in request.headers.get("accept-encoding", ""):
            data = gzip.compress(data, compresslevel=1)
            headers["Content-Encoding"] = "gzip"
        return Response(data, media_type="application/json", headers=headers)

    @api.get("/api/storage/analyzer/cache")
    def disk_usage():
        with errors():
            return service.disk.settings()

    @api.put("/api/storage/analyzer/cache")
    def disk_limit(request: Request, body: CacheLimit):
        require_workbench_origin(request)
        with errors():
            return service.disk.settings(limit=body.limit)

    @api.delete("/api/storage/analyzer/cache")
    def disk_clear(request: Request):
        require_workbench_origin(request)
        with errors():
            return service.disk.settings(clear=True)

    def binary(chunks, media):
        headers = {"Cache-Control": "no-store", "Vary": "Accept, X-Thego-Geometry, X-Thego-Skin",
                   "Content-Length": str(sum(map(len, chunks)))}
        return StreamingResponse(wire.stream(chunks), media_type=media, headers=headers)

    @api.post("/api/analyzer/axes")
    def axes(request: Request, body: skin.Query):
        require_workbench_origin(request)
        with errors():
            return binary(skin.layer(service, body), skin.LAYER)

    @api.post("/api/analyzer/probe")
    def probe(request: Request, body: skin.Probe):
        require_workbench_origin(request)
        with errors():
            return skin.probe(service, body)

    @api.post("/api/analyzer/distribution")
    def distribution_summary(request: Request, body: distribution.Query, response: Response):
        require_workbench_origin(request)
        response.headers["Cache-Control"] = "no-store"

        def checkpoint():
            if from_thread.run(request.is_disconnected):
                raise HTTPException(400, "Statistics cancelled.")

        with errors(), statistics:
            return distribution.compute(service, body, checkpoint)

    @api.post("/api/analyzer/view")
    def view(request: Request, selection: Selection):
        require_workbench_origin(request)
        with errors():
            compact = request.headers.get("x-thego-skin") == "1" and skin.eligible(selection)
            with service.lock:
                info, plots, _ = service.view(selection, defer=True) if compact else service.view(selection)
            if compact:
                chunks = skin.prepare(service, selection, info, plots, request.headers.get("x-thego-geometry"))
                if chunks is not None:
                    return binary(chunks, skin.MEDIA)
                if selection.overlay != "native":
                    from .overlays import principal
                    plots = {k: principal(f, selection.overlay, k == "delta") for k, f in plots.items()}
            media = wire.PAIR_MEDIA if selection.b else wire.MEDIA
            if (
                media in request.headers.get("accept", "")
                and not selection.plane
                and all(p.location == "cell" and len(p.triangles) > 0 for p in plots.values())
                and max(len(p.values) for p in plots.values()) >= 40000
            ):
                known = request.headers.get("x-thego-geometry")
                headers = {"Cache-Control": "no-store", "Vary": "Accept, X-Thego-Geometry"}
                if selection.b or selection.overlay in ("axis1", "axis3", "ellipsoid"):
                    chunks = wire.packet(info, plots, known)
                    headers["Content-Length"] = str(sum(map(len, chunks)))
                    return StreamingResponse(wire.stream(chunks), media_type=media, headers=headers)
                return Response(
                    wire.encode(info, plots, known,
                                service.display_stats(selection, info["revision"]["a"], plots["a"])),
                    media_type=media, headers=headers,
                )
            data = json.dumps(
                export.display(info, plots), ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            headers = {"Cache-Control": "no-store", "Vary": "Accept, Accept-Encoding"}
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
            batch = await run_in_threadpool(service.temperature_batch, selection, revision)
            if batch is None:
                batch = await run_in_threadpool(service.structural_batch, selection, revision)
            if batch is not None:
                regions = batch
            for region in (() if batch is not None else dict.fromkeys(selection.regions)):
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
