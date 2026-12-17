"""Enforce the local browser boundary before routing or consuming request bodies."""
import os
import secrets
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

HOSTS = ("127.0.0.1", "localhost", "[::1]")
MIB = 1024**2


def body_limit(path):
    if path == "/api/storage/import":
        return 64 * 1024 * MIB
    if path == "/api/runs/import":
        return 257 * MIB
    if path == "/api/cad/import":
        return 65 * MIB
    if path.startswith("/api/cht-workflow/"):
        if path.endswith("/bind"):
            return 1026 * MIB
        if path.endswith(("/materials/import", "/operating/prepare", "/operating/preview")):
            return 2 * MIB
    return 16 * MIB


def trusted_write(headers, expected):
    if "origin" in headers:
        return headers.getlist("origin") == [expected]
    if "referer" in headers:
        try:
            url = urlsplit(headers["referer"])
        except ValueError:
            return False
        return len(headers.getlist("referer")) == 1 and f"{url.scheme}://{url.netloc}" == expected
    secret = os.getenv("THEGO_LOCAL_TOKEN", "")
    return (len(secret) >= 32 and secret.isascii() and
            secrets.compare_digest(headers.get("x-thego-token", "").encode(), secret.encode()))


class LocalAccess:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        scheme = scope["scheme"]
        default = 443 if scheme == "https" else 80
        port = (scope.get("server") or ("", None))[1] or default
        host = headers.get("host", "")
        allowed = {f"{name}:{port}" for name in HOSTS}
        if port == default:
            allowed.update(HOSTS)
        if len(headers.getlist("host")) != 1 or host not in allowed:
            return await JSONResponse({"detail": "Invalid local host."}, 400)(scope, receive, send)
        if scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return await self.app(scope, receive, send)
        if not trusted_write(headers, f"{scheme}://{host}"):
            return await JSONResponse({"detail": "Use the local workbench."}, 403)(scope, receive, send)

        limit = body_limit(scope["path"])
        size = headers.get("content-length", "0")
        if len(headers.getlist("content-length")) > 1 or not size.isascii() or not size.isdigit():
            return await JSONResponse({"detail": "Invalid content length."}, 400)(scope, receive, send)
        if len(size) > 20 or int(size) > limit:
            return await JSONResponse({"detail": "Request too large."}, 413)(scope, receive, send)
        consumed = 0

        async def bounded():
            nonlocal consumed
            message = await receive()
            consumed += len(message.get("body", b""))
            if consumed > limit:
                raise HTTPException(413, "Request too large.")
            return message

        return await self.app(scope, bounded, send)
