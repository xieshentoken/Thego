"""Case names, historical results and recoverable deletion through the GUI API."""
import json
from threading import Event

from gui import server

from .test_gui_server import _wait, client  # noqa: F401
from .test_step_cases import import_case, write_step


def run_coarse_case(client):
    cfg = client.get("/api/cases/coarse").json()
    response = client.post("/api/run", json={"case": "coarse", "config": cfg, "max_iter": 6})
    assert response.status_code == 200, response.text
    job = response.json()["job"]
    state = _wait(client, job)
    assert state["status"] == "done", state["error"]
    return job


def test_rename_changes_only_the_case_name_and_old_results_reopen(client, tmp_path):
    job = run_coarse_case(client)
    config = tmp_path / "cases/coarse/config.json"
    before = json.loads(config.read_text())
    [run] = client.get("/api/runs").json()
    summary = tmp_path / run["path"]
    original = summary.read_bytes()

    renamed = client.patch("/api/cases/coarse", json={"name": "  冷板測試_A  "})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json() == {"case": "coarse", "name": "冷板測試_A"}
    assert json.loads(config.read_text()) == {**before, "name": "冷板測試_A"}
    assert client.get("/api/cases").json()[0]["name"] == "冷板測試_A"
    assert client.get("/api/cases/coarse").json()["name"] == "冷板測試_A"
    assert client.get("/api/runs").json() == [run]
    assert summary.read_bytes() == original

    reopened = client.post("/api/runs/open", json={"path": run["path"]})
    assert reopened.status_code == 200, reopened.text
    reopened_id = reopened.json()["job"]
    assert (client.get(f"/api/jobs/{reopened_id}/fields").json()["fields"]
            == client.get(f"/api/jobs/{job}/fields").json()["fields"])


def test_delete_moves_case_and_runs_to_trash_and_removes_live_references(client, tmp_path):
    job = run_coarse_case(client)
    cfg = client.get("/api/cases/coarse").json()
    [run] = client.get("/api/runs").json()
    source = tmp_path / run["path"]
    run_path = source.relative_to(tmp_path / "cases/coarse")
    original = source.read_bytes()
    external = tmp_path / "original.step"
    external.write_bytes(b"separate original")

    response = client.delete("/api/cases/coarse")
    assert response.status_code == 200, response.text
    assert client.get("/api/cases").json() == []
    assert client.get("/api/runs").json() == []
    assert client.get("/api/cases/coarse").status_code == 404
    assert client.get(f"/api/jobs/{job}/state").status_code == 404
    assert client.post("/api/runs/open", json={"path": run["path"]}).status_code == 404
    assert client.post("/api/run", json={"case": "coarse", "config": cfg}).status_code == 404
    assert external.read_bytes() == b"separate original"

    [removed] = (tmp_path / ".case-trash").glob("coarse--*")
    assert (removed / run_path).read_bytes() == original
    removed.rename(tmp_path / "cases/coarse")
    assert client.get("/api/cases/coarse").json() == cfg
    assert client.get("/api/runs").json() == [run]


def test_delete_refuses_a_case_with_an_active_job(client, tmp_path, monkeypatch):
    worker = server._run_job
    release = Event()

    def delayed(job):
        release.wait(timeout=10)
        worker(job)

    monkeypatch.setattr(server, "_run_job", delayed)
    cfg = client.get("/api/cases/coarse").json()
    job = client.post("/api/run", json={"case": "coarse", "config": cfg, "max_iter": 6}).json()["job"]
    try:
        response = client.delete("/api/cases/coarse")
        assert response.status_code == 409
        assert (tmp_path / "cases/coarse/config.json").is_file()
        assert not (tmp_path / ".case-trash").exists()
    finally:
        release.set()
        _wait(client, job)


def test_case_mutations_reject_foreign_origins_invalid_names_and_symlink_cases(client, tmp_path):
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "config.json").write_text("{}")
    (tmp_path / "cases/linked").symlink_to(outside, target_is_directory=True)
    assert client.patch("/api/cases/linked", json={"name": "New"}).status_code == 404
    assert client.delete("/api/cases/linked").status_code == 404
    assert (outside / "config.json").read_text() == "{}"
    assert client.patch("/api/cases/coarse", json={"name": "   "}).status_code == 422
    assert client.patch("/api/cases/coarse", json={"name": "One\nTwo"}).status_code == 422
    foreign = {"Origin": "https://example.org"}
    assert client.patch("/api/cases/coarse", headers=foreign, json={"name": "New"}).status_code == 403
    assert client.delete("/api/cases/coarse", headers=foreign).status_code == 403


def test_rename_survives_an_older_step_editor_save_and_delete_preserves_source(client, tmp_path):
    original = tmp_path / "original.step"
    data = write_step(original, [(0, 0, 0, 8, 8, 2)])
    imported, old_cfg = import_case(client, data)
    case = imported["case"]
    assert client.patch(f"/api/cases/{case}", json={"name": "New STEP name"}).status_code == 200
    old_cfg["cad"]["mesh_size_mm"] *= 2
    assert client.put(f"/api/cad/{case}/setup", json=old_cfg).status_code == 200
    updated = client.get(f"/api/cases/{case}").json()
    assert updated["name"] == "New STEP name"
    assert updated["cad"]["mesh_size_mm"] == old_cfg["cad"]["mesh_size_mm"]
    assert client.get(f"/api/cad/{case}/source").content == data
    assert client.delete(f"/api/cases/{case}").status_code == 200
    assert client.get(f"/api/cad/{case}/source").status_code == 404
    [removed] = (tmp_path / ".case-trash").glob(f"{case}--*")
    assert (removed / "source.step").read_bytes() == original.read_bytes() == data
