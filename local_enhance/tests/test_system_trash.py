"""Trash transaction safety with isolated fake OS destinations."""
import json

import pytest
from fastapi import HTTPException

from gui import system_trash
from gui.cases import atomic_json
from gui.projects import ProjectStore
from .test_gui_server import client  # noqa: F401


def seed(root):
    store = ProjectStore(root)
    p = store.create("Copper")
    store.assign("coarse", p["id"])
    store.create("Protected")
    for key, case in (("a", "coarse"), ("b", "old"), ("c", "untracked")):
        job = root / ".colab-state" / (key * 32)
        job.mkdir(parents=True)
        atomic_json(job / "job.json", dict(identity=dict(job=job.name, case=case),
                                           state="done" if key != "c" else "untracked", created=1))
    atomic_json(root / ".colab-state/settings.json", {"keep": True})
    return p["id"]


def review(client, kind="case", target="coarse"):
    selection = dict(kind=kind, target=target)
    response = client.post("/api/trash/preview", json=selection)
    assert response.status_code == 200, response.text
    return {**selection, "token": response.json()["token"]}


def returned(client, root, result):
    package = root / "MockTrash" / result["trash"]
    package = package.rename(root / package.name)
    [row] = client.get("/api/trash/unused").json()["returned"]
    return package, {"token": row["token"]}


@pytest.mark.parametrize("kind", ["project", "case"])
def test_move_restore_and_protect_other_files(client, tmp_path, kind):
    pid = seed(tmp_path)
    store = ProjectStore(tmp_path)
    before = store.list()
    archive = tmp_path / "archive" / pid
    archive.mkdir(parents=True)
    (archive / "snapshot.zip").write_bytes(b"qa")
    info = review(client, kind, pid if kind == "project" else "coarse")
    r = client.post("/api/trash/move", json=info)
    assert r.status_code == 200, r.text
    assert not (tmp_path / "cases/coarse").is_symlink()
    assert archive.exists() == (kind == "case")
    assert not (tmp_path / ".case-trash").exists()
    assert not (tmp_path / ".colab-state" / ("a" * 32)).exists()
    assert (tmp_path / ".colab-state/settings.json").is_file()
    assert (tmp_path / "projects/Protected/.project.json").is_file()
    assert (tmp_path / "projects/Copper").exists() == (kind == "case")
    [orphan] = client.get("/api/trash/unused").json()["unused"]
    assert "old" in orphan["label"]
    folder, body = returned(client, tmp_path, r.json())
    assert (folder / ("Colab - " + "a"*32) / "job.json").exists()
    collision = tmp_path / "cases/coarse"
    collision.mkdir()
    assert client.post("/api/trash/restore", json=body).status_code == 409
    collision.rmdir()
    assert client.post("/api/trash/restore", json=body).status_code == 200
    assert store.list() == before and store.owner("coarse") == pid
    assert (archive / "snapshot.zip").read_bytes() == b"qa"
    assert not folder.exists()


def test_stale_and_native_error_rollback(client, tmp_path, monkeypatch):
    pid = seed(tmp_path)
    selection = review(client)
    source = tmp_path / "cases/coarse/new.step"
    source.write_bytes(b"new")
    assert client.post("/api/trash/move", json=selection).status_code == 409

    def refuse(folder):
        assert (folder / "Case/new.step").is_file()
        raise HTTPException(409, "Denied by OS")
    monkeypatch.setattr(system_trash, "native_move", refuse)
    assert client.delete("/api/cases/coarse").status_code == 409
    assert ProjectStore(tmp_path).owner("coarse") == pid
    assert source.read_bytes() == b"new"
    assert (tmp_path / ".colab-state" / ("a" * 32)).exists()
    assert not list(tmp_path.glob("Thego - *"))
    assert not (tmp_path / "workspace/trash-pending.json").exists()


def test_tampered_manifest_rejected(client, tmp_path):
    seed(tmp_path)
    result = client.delete("/api/cases/coarse")
    folder, body = returned(client, tmp_path, result.json())
    file = folder / "Restore.json"
    data = json.loads(file.read_text())
    data["items"][0]["path"] = "cases/other"
    atomic_json(file, data)
    assert client.post("/api/trash/restore", json=body).status_code == 409
    assert (folder / "Case/config.json").is_file()
    assert not (tmp_path / "cases/other").exists()


def test_stale_orphan_and_live_job(client, tmp_path):
    seed(tmp_path)
    [item] = client.get("/api/trash/unused").json()["unused"]
    request = review(client, "unused", item["target"])
    (tmp_path / "cases/old").mkdir()
    assert client.post("/api/trash/move", json=request).status_code == 409
    file = tmp_path / ".colab-state" / ("a" * 32) / "job.json"
    atomic_json(file, {**json.loads(file.read_text()), "state":"running"})
    assert client.delete("/api/cases/coarse").status_code == 409
    assert file.exists()


def test_shared_run_name_preserved(client, tmp_path):
    seed(tmp_path)
    folder = tmp_path / "cases/coarse/results"
    folder.mkdir()
    name = folder / "run-names.json"
    names = {"problem1":"One", "problem2":"Two"}
    atomic_json(name, names)
    for mode in names:
        atomic_json(folder / f"summary_{mode}.json", {"mode":mode})
    result = client.post("/api/trash/move", json=review(client, "run", "cases/coarse/results/summary_problem1.json"))
    assert result.status_code == 200
    assert json.loads(name.read_text()) == {"problem2":"Two"}
    _, body = returned(client, tmp_path, result.json())
    assert client.post("/api/trash/restore", json=body).status_code == 200
    assert json.loads(name.read_text()) == names


def test_interrupted_move_rollback_on_startup(client, tmp_path, monkeypatch):
    pid = seed(tmp_path)

    def interrupt(folder):
        raise SystemExit()
    monkeypatch.setattr(system_trash, "native_move", interrupt)
    from gui import server
    with pytest.raises(SystemExit):
        server.remove_case("coarse")
    assert not (tmp_path / "cases/coarse").exists()
    store = ProjectStore(tmp_path)
    with store.trash_lock():
        system_trash.recover(store)
    assert store.owner("coarse") == pid
    assert (tmp_path / "cases/coarse/config.json").exists()


def test_legacy_files_restore_to_visible_folder(client, tmp_path):
    old = tmp_path / ".case-trash/old"
    old.mkdir(parents=True)
    (old / "test.txt").write_text("test")
    [item] = client.get("/api/trash/unused").json()["unused"]
    result = client.post("/api/trash/move", json=review(client, "unused", item["target"]))
    _, body = returned(client, tmp_path, result.json())
    assert client.post("/api/trash/restore", json=body).status_code == 200
    assert not old.exists()
    [restored] = tmp_path.glob("Recovered - */test.txt")
    assert restored.read_text() == "test"
