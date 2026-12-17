"""Local-only migration controls. Drain application requests before stopping the server."""
from __future__ import annotations

import json
import os
import subprocess
from threading import Lock, Thread
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .projects import ProjectStore
from .storage_plan import choose_parent, managed, plan
from .storage_root import APP, PIN
from .storage_worker import STATUS, TERMINAL, public, read, update


class Move(BaseModel):
    path: str = Field(min_length=1, max_length=2048)
    token: str = Field(default="", max_length=64)


def require_local(request, *, write=True):
    url = request.url
    if (url.hostname not in ("127.0.0.1", "localhost") or not request.client
            or request.client.host not in ("127.0.0.1", "::1")
            or (write and request.headers.get("origin") != str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "Use the local Thego workbench.")


class RequestGate:
    def __init__(self, app):
        self.app = app
        self.starting = read(app).get('stage') in ('starting', 'returning')
        self.lock = Lock()
        self.count = 0
        self.closed = False

    def middleware(self, app):
        async def guarded(scope, receive, send):
            if scope["type"] != "http" or scope["path"] == STATUS:
                return await app(scope, receive, send)
            with self.lock:
                if self.starting and read(self.app).get("stage") in TERMINAL:
                    self.starting = False
                health = scope["method"] == "GET" and scope["path"] == "/api/cases"
                closed = self.closed or (self.starting and not health)
                if not closed:
                    self.count += 1
            if closed:
                response = JSONResponse({"detail": "Data migration in progress."}, status_code=503)
                return await response(scope, receive, send)
            try:
                await app(scope, receive, send)
            finally:
                with self.lock:
                    self.count -= 1
        return guarded

    def reserve(self):
        with self.lock:
            if self.closed or self.count != 1:
                raise HTTPException(409, "Other requests are active. Wait for them to finish and try again.")
            self.closed = True

    def release(self):
        with self.lock:
            self.closed = False


class Control:
    def __init__(self, busy, app=APP):
        self.app = app
        self.busy = busy
        self.gate = RequestGate(app)
        self.approved = None
        self.picker = Lock()

    def check(self, root, path, port):
        if self.busy():
            raise HTTPException(409, "Finish active optimisation, CHT, mechanical and Colab jobs first.")
        launcher = self.app.parent / "launch.command"
        pid = self.app / ".command-state/server.pid"
        if (not pid.is_file() or pid.read_text().split() != [str(os.getpid()), str(port)]
                or not os.access(launcher, os.X_OK) or launcher.is_symlink()):
            raise ValueError("Restart Thego using its managed launcher first.")
        managed(root, self.app)
        with ProjectStore(root).migration_lock():
            return plan(root, path, self.app)

    def start(self, root, path, port, token):
        self.gate.reserve()
        job = None
        try:
            ticket = self.approved
            self.approved = None
            if not ticket or token != ticket[0] or time.monotonic() > ticket[1]:
                raise ValueError("Run the migration checks again.")
            checked = self.check(root, path, port)
            if any(checked[k] != value for k, value in ticket[2].items() if k != "free"):
                raise ValueError("The checked location or data changed. Run the checks again.")
            uid = ticket[3]
            job = dict(checked, id=uid, port=port, original=json.loads((self.app / PIN).read_text()))
            update(self.app, job, stage="stopping")
            env = dict(os.environ, THEGO_MOVE_ID=uid, THEGO_MOVE_PID=str(os.getpid()),
                       THEGO_PORT=str(port), THEGO_NO_BROWSER="1")
            with (self.app / ".command-state/storage-copy.log").open("ab") as log:
                child = subprocess.Popen([str(self.app.parent / "launch.command"), "--restart"],
                    cwd=self.app, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT)
        except Exception:
            self.gate.release()
            if job:
                update(self.app, job, stage="failed", error="Could not start the launcher.")
            raise

        def watch():
            # Only runs to completion if the launcher failed to stop this process.
            child.wait()
            update(self.app, job, stage="failed", error="Launcher did not restart Thego. Check storage-copy.log.")
            self.gate.release()

        Thread(target=watch, daemon=True).start()
        return public(job)

    def routes(self, api, get_root, run_lock, operation):
        @api.get("/migration/status")
        def status(request: Request):
            require_local(request, write=False)
            return JSONResponse(public(read(self.app)), headers={"Cache-Control": "no-store"})

        @api.post("/migration/choose")
        def choose(request: Request):
            require_local(request)
            if not self.picker.acquire(False):
                raise HTTPException(409, "A folder picker is already open.")
            try:
                with operation(request):
                    return {"path": choose_parent()}
            finally:
                self.picker.release()

        @api.post("/migration/check")
        def preflight(payload: Move, request: Request):
            require_local(request)
            with operation(request), run_lock:
                checked = self.check(get_root(), payload.path, request.url.port)
                token = uuid.uuid4().hex
                self.approved = (token, time.monotonic()+600, checked, uuid.uuid4().hex)
                return dict(checked, token=token, id=self.approved[3])

        @api.post("/migration/start", status_code=202)
        def start(payload: Move, request: Request):
            require_local(request)
            with operation(request), run_lock:
                return self.start(get_root(), payload.path, request.url.port, payload.token)
