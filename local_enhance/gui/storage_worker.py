"""Offline, launcher-owned copy. Only a read-only status page listens during downtime."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sys
from threading import Thread
import time

from .projects import ProjectStore, _write
from .storage_plan import plan
from .storage_root import APP, MARKER, PIN, activate, data_root, migrate

JOURNAL = Path(".command-state/migration.json")
STATUS = "/api/storage/migration/status"
TERMINAL = {"done", "failed"}


def read(app=APP):
    state = app / JOURNAL
    return json.loads(state.read_text()) if state.exists() else {}


def public(job):
    return {k: job[k] for k in ("id", "stage", "bytes", "size", "files", "error",
                                "target", "tree_sha256", "verified_entries") if k in job}


def update(app, job, **fields):
    job.update(fields)
    _write(app / JOURNAL, job)


class StatusHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{self.server.server_port}",
                                           f"localhost:{self.server.server_port}"):
            return self.send_error(403)
        path = self.path.split("?")[0]
        if path == STATUS:
            body = json.dumps(public(read())).encode()
            content = "application/json"
        elif path == "/":
            body = (APP / "gui/static/storage_wait.html").read_bytes()
            content = "text/html; charset=utf-8"
        else:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Type", content)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def progress_page(port):
    with ThreadingHTTPServer(("127.0.0.1", port), StatusHandler) as server:
        thread = Thread(target=server.serve_forever, args=(.15,), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def rollback(app, job, error):
    # Never replace a pin selected independently after this request.
    pin = json.loads((app / PIN).read_text())
    if pin != job["original"]:
        if pin != job.get("candidate"):
            raise RuntimeError("Data location changed independently. Check the active volume.")
        _write(app / PIN, job["original"])
    if data_root(app) != Path(job["source"]):
        raise RuntimeError("The original data volume is unavailable.")
    update(app, job, stage="returning", error=error)


def offline(app, job):
    source = data_root(app)
    target = Path(job["target"])
    with ProjectStore(source).migration_lock():
        update(app, job, stage="checking")
        checked = plan(source, str(target), app)
        if any(checked[k] != job[k] for k in ("source", "volume", "target", "parent", "size", "files", "missing_uniform")):
            raise ValueError("Source or destination changed. Run the checks again.")
        last = 0
        total = 0

        def advance(stage, size):
            nonlocal last, total
            total += size
            now = time.monotonic()
            if stage != job["stage"] or now - last >= .4:
                update(app, job, stage=stage, bytes=total)
                last = now

        migrate(source, target, progress=advance)
        marker = json.loads((target / MARKER).read_text())
        if json.loads((app / PIN).read_text()) != job["original"]:
            raise RuntimeError("Source selection changed during migration.")
        # Persist both identities before committing so interruption is reversible.
        update(app, job, stage="starting", bytes=total, verified_entries=marker["verified_entries"],
               tree_sha256=marker["tree_sha256"], candidate={"path": str(target), "id": marker["id"]})
        activate(app, target)


def command(action, uid, app=APP):
    job = read(app)
    if not job or job["stage"] in TERMINAL:
        if action == "recover":
            return
        raise RuntimeError("No active migration.")
    if action != "recover" and job["id"] != uid:
        raise RuntimeError("Unexpected migration identity.")
    if action == "run" and job["stage"] == "stopping":
        try:
            with progress_page(job["port"]):
                offline(app, job)
        except Exception as exc:
            logging.exception("Storage migration stopped")
            rollback(app, job, str(exc)[:500] or type(exc).__name__)
    elif action == "finish" and job["stage"] in ("starting", "returning"):
        success = job["stage"] == "starting"
        if data_root(app) != Path(job["target" if success else "source"]):
            raise RuntimeError("Unexpected volume after startup.")
        update(app, job, stage="done" if success else "failed")
    elif action in ("rollback", "recover"):
        rollback(app, job, job.get("error") or ("New service failed its startup check." if action == "rollback"
                                               else "Migration interrupted before startup was confirmed."))
        if action == "recover":
            update(app, job, stage="failed")
    else:
        raise RuntimeError("Unexpected migration stage.")


if __name__ == "__main__":
    command(sys.argv[1], os.environ.get("THEGO_MOVE_ID"))
