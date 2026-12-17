"""Exercise real volume files and the HTTP boundary without restarting the test host."""
import os
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gui import storage, storage_control, storage_plan, storage_root, storage_worker as worker
from gui.projects import ProjectStore
from .test_storage import setup_volume


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.delenv("THEGO_DATA_ROOT", raising=False)
    app, source, target = tmp_path/"app", tmp_path/"old", tmp_path/"new"
    setup_volume(source)
    (source/"workspace"/"notes").write_text("preserved")
    app.mkdir()
    storage_root.activate(app, source)
    (app/".command-state/server.pid").write_text(f"{os.getpid()} 17771")
    launcher = tmp_path/"launch.command"
    launcher.write_text("test")
    launcher.chmod(0o700)
    return app, source, target


def test_preflight_boundaries(install, monkeypatch):
    app, source, target = install
    for path in (source, source/"nested", app/"nested", Path("relative"), target/"missing"):
        with pytest.raises(ValueError):
            storage_plan.plan(source, str(path), app)
    assert not target.exists()
    monkeypatch.setattr(storage_plan.shutil, "disk_usage", lambda p: SimpleNamespace(free=1))
    with pytest.raises(ValueError, match="Insufficient"):
        storage_plan.plan(source, str(target), app)
    assert not list(target.parent.glob(".thego-write-*"))


def test_http_controls(install, monkeypatch):
    app, source, target = install
    controller = storage_control.Control(lambda: False, app)
    api = FastAPI()
    api.add_middleware(controller.gate.middleware)
    api.include_router(storage.router(lambda:source, Lock(), None, controller))
    url = "http://127.0.0.1:17771"
    client = TestClient(api, base_url=url, client=("127.0.0.1", 5050), headers={"Origin":url})
    prefix = "/api/storage/migration/"
    data = {"path":str(target)}
    def check():
        return client.post(prefix+"check", json=data)
    assert client.post(prefix+"check", json=data, headers={"Origin":"https://invalid.test"}).status_code == 403
    monkeypatch.setattr(storage_control, "choose_parent", lambda: "")
    assert client.post(prefix+"choose").json() == {"path":""}
    controller.busy = lambda: True
    assert check().status_code == 409
    controller.busy = lambda: False
    with ProjectStore(source).cli_case("example"):
        assert check().status_code == 409
    token = check().json()["token"]
    assert client.post(prefix+"start", json={**data,"token":"wrong"}).status_code == 422
    assert client.post(prefix+"start", json={**data,"token":token}).status_code == 422
    token = check().json()["token"]
    (source/"workspace"/"notes").write_text("changed size")
    assert client.post(prefix+"start", json={**data,"token":token}).status_code == 422
    token = check().json()["token"]
    controller.busy = lambda: True
    assert client.post(prefix+"start", json={**data,"token":token}).status_code == 409
    assert client.get(prefix+"status").json() == {}
    assert not target.exists()
    assert not controller.gate.closed


def request_job(install):
    app, source, target = install
    job = dict(storage_plan.plan(source, str(target), app), id="test", port=0,
               original={"path":str(source),"id":storage_plan.managed(source,app)})
    worker.update(app, job, stage="stopping")
    return job


@pytest.mark.parametrize("interrupted", [False, True])
def test_commit_or_interrupted_recovery(install, interrupted):
    app, source, target = install
    job = request_job(install)
    worker.offline(app, job)
    assert job["bytes"] == 3*job["size"]
    assert (target/"workspace/notes").read_text() == "preserved"
    assert storage_root.data_root(app) == target
    worker.command("recover" if interrupted else "finish", "test", app)
    assert worker.read(app)["stage"] == ("failed" if interrupted else "done")
    assert storage_root.data_root(app) == (source if interrupted else target)
    assert (source/"workspace/notes").read_text() == "preserved"


def test_corrupt_copy_and_mount_change(install, monkeypatch):
    app, source, target = install
    job = request_job(install)
    job["parent"][1] += 1
    with pytest.raises(ValueError, match="changed"):
        worker.offline(app, job)
    assert not target.exists()
    request_job(install)
    original = storage_root.file_hash
    def corrupt(path):
        if path == target/"workspace/notes":
            path.write_text("corrupted")
        return original(path)
    monkeypatch.setattr(storage_root, "file_hash", corrupt)
    worker.command("run", "test", app)
    assert worker.read(app)["stage"] == "returning"
    assert "did not match" in worker.read(app)["error"]
    assert not (target/storage_root.MARKER).exists()
    worker.command("finish", "test", app)
    assert worker.read(app)["stage"] == "failed"
    assert storage_root.data_root(app) == source
    assert (source/"workspace/notes").read_text() == "preserved"


def test_gate_during_startup_and_progress_page(install, monkeypatch):
    from urllib.request import urlopen
    app, source, target = install
    job = request_job(install)
    worker.update(app, job, stage="starting")
    gate = storage_control.RequestGate(app)
    api = FastAPI()
    api.add_middleware(gate.middleware)
    api.get("/api/cases")(lambda: [])
    api.post("/write")(lambda: {})
    client = TestClient(api)
    assert client.get("/api/cases").status_code == 200
    assert client.post("/write").status_code == 503
    worker.command("recover", None, app)
    assert client.post("/write").status_code == 200
    monkeypatch.setattr(worker, "read", lambda: job)
    with worker.progress_page(0) as port:
        base = f"http://127.0.0.1:{port}"
        assert b"Data migration" in urlopen(base, timeout=2).read()
        assert b"starting" in urlopen(base+worker.STATUS, timeout=2).read()


def test_retired_openfoam_link_preserved_but_other_dangling_links_block(install):
    app, source, target = install
    folder = Path("workspace/test/processor2/230")
    (source/folder).mkdir(parents=True)
    link = source/folder/"uniform"
    link.symlink_to("../../230/uniform")
    assert storage_plan.plan(source, str(target), app)["missing_uniform"] == 1
    storage_root.migrate(source, target)
    assert os.readlink(target/folder/"uniform") == os.readlink(link)
    link.unlink()
    link.symlink_to("../../missing")
    with pytest.raises(ValueError, match="Broken link"):
        list(storage_root.inventory(source, measure=True))
    link.unlink()
    link.symlink_to(os.path.relpath(app, link.parent))
    with pytest.raises(ValueError, match="External link"):
        list(storage_root.inventory(source, measure=True))
