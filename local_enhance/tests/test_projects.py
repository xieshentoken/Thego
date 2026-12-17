"""Project ownership, legacy paths and recovery at the moved-directory boundary."""
import json
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from gui import server
from gui.projects import MANIFEST, TRANSACTION, ProjectStore
from optimizer import run as optimizer_run

from .test_case_management import run_coarse_case
from .test_gui_server import _wait, client  # noqa: F401
from .test_step_cases import write_step


def create(client, name):
    result = client.post("/api/projects", json={"name": name})
    assert result.status_code == 201, result.text
    return result.json()


def assign(client, project, case="coarse"):
    return client.post(f"/api/projects/{project['id']}/cases", json={"case": case})


def test_project_storage_round_trip_preserves_case_identity(client, tmp_path):
    first = create(client, "  冷板 A  ")
    second = create(client, "Cooling B")
    assert first["name"] == "冷板 A"
    assert client.post("/api/projects", json={"name": "cooling b"}).status_code == 409
    assert client.patch(f"/api/projects/{first['id']}", json={"name": "Cooling B"}).status_code == 409
    for name in ("..", "cooling/subdir", "path:other", "line\nbreak", "NUL.txt"):
        assert client.post("/api/projects", json={"name": name}).status_code == 422
    unknown = tmp_path / "projects" / "Unmanaged"
    unknown.mkdir()
    assert client.post("/api/projects", json={"name": "Unmanaged"}).status_code == 409
    assert set(entry["id"] for entry in client.get("/api/projects").json()) == {first["id"], second["id"]}
    assert (tmp_path / "cases/coarse").is_dir()
    assert client.get("/api/cases/coarse").json()["project_id"] is None
    assert assign(client, first).json() == {"case": "coarse", "project_id": first["id"]}
    assert assign(client, first).status_code == 200
    assert assign(client, second).status_code == 409

    alias = tmp_path / "cases/coarse"
    physical = tmp_path / "projects/冷板 A/cases/coarse"
    assert alias.is_symlink() and alias.resolve() == physical.resolve()
    assert json.loads((physical.parent.parent / MANIFEST).read_text())["cases"] == ["coarse"]
    assert client.patch("/api/cases/coarse", json={"name": "Aliased case"}).status_code == 200
    assert json.loads((physical / "config.json").read_text())["name"] == "Aliased case"
    job = run_coarse_case(client)
    assert client.get(f"/api/jobs/{job}/state").json()["project_id"] == first["id"]
    [row] = client.get("/api/runs").json()
    summary = tmp_path / row["path"]
    original = summary.read_bytes()
    assert row["project_id"] == first["id"]
    assert row["path"].startswith("cases/coarse/results/")
    assert summary.resolve().is_relative_to(physical.resolve())
    snapshot = json.loads((summary.parent / "config.json").read_text())
    assert "project_id" not in snapshot

    rename = client.patch(f"/api/projects/{first['id']}", json={"name": "Cold Plate"})
    assert rename.json() == {**first, "name": "Cold Plate"}
    assert not physical.exists()
    assert alias.resolve() == (tmp_path / "projects/Cold Plate/cases/coarse").resolve()
    assert summary.read_bytes() == original

    with TestClient(server.app, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"}) as restarted:
        assert restarted.get("/api/runs").json() == [row]
        opened = restarted.post("/api/runs/open", json={"path": row["path"]})
        assert opened.status_code == 200, opened.text
        assert opened.json()["project_id"] == first["id"]
        result = restarted.get("/api/runs/export", params={"path": row["path"]})
        assert result.status_code == 200, result.text if result.status_code != 200 else ""
        imported = restarted.post("/api/runs/import", files={"file": ("copy.zip", result.content)},
                                  data={"project_id": second["id"]})
        assert imported.status_code == 201, imported.text
        copy = imported.json()["case"]
        assert (tmp_path / "projects/Cooling B/cases" / copy / "config.json").is_file()
        assert restarted.get(f"/api/cases/{copy}").json()["project_id"] == second["id"]
        assert restarted.request("DELETE", "/api/runs", json={"path": row["path"]}).status_code == 200
        assert restarted.get("/api/runs").json()[0]["project_id"] == second["id"]
        assert restarted.delete("/api/cases/coarse").status_code == 200

    assert not alias.is_symlink()
    [trashed] = (tmp_path / "MockTrash").glob("*/Case")
    assert (trashed / "config.json").is_file()
    assert ProjectStore(tmp_path).list()[0]["cases"] == []


def test_same_step_filename_has_independent_case_configs(client, tmp_path):
    first = create(client, "First")
    second = create(client, "Second")
    data = write_step(tmp_path / "model.step", [(0, 0, 0, 3, 3, 1)])
    cases = []
    for project, mesh_factor in ((first, 1), (second, 2)):
        response = client.post("/api/cad/import", files={"file": ("model.step", data)},
                               data={"project_id": project["id"]})
        assert response.status_code == 201, response.text
        case = response.json()["case"]
        cases.append(case)
        assert response.json()["project_id"] == project["id"]
        cfg = client.get(f"/api/cases/{case}").json()
        cfg["cad"]["mesh_size_mm"] *= mesh_factor
        assert client.put(f"/api/cad/{case}/setup", json=cfg).status_code == 200
        folder = tmp_path / "projects" / project["name"] / "cases" / case
        assert (folder / "source.step").read_bytes() == data
        assert json.loads((folder / "config.json").read_text())["cad"]["mesh_size_mm"] == cfg["cad"]["mesh_size_mm"]
    assert cases[0] != cases[1]
    first_size, second_size = (client.get(f"/api/cases/{case}").json()["cad"]["mesh_size_mm"] for case in cases)
    assert second_size == 2 * first_size
    assert client.post("/api/cad/import", files={"file": ("model.step", data)},
                       data={"project_id": "unknown"}).status_code == 404


def test_pending_moves_recover_after_directory_move(client, tmp_path, monkeypatch):
    project = create(client, "Original")
    store = ProjectStore(tmp_path)
    source = tmp_path / "cases/coarse"
    original = (source / "config.json").read_bytes()

    def interrupt(*args, **kwargs):
        raise OSError("injected between directory move and alias publication")

    with monkeypatch.context() as patch:
        patch.setattr(ProjectStore, "_alias", interrupt)
        assert assign(client, project).status_code == 409
    assert (tmp_path / "projects" / TRANSACTION).is_file()
    assert client.get("/api/cases").status_code == 409
    with TestClient(server.app, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"}) as restarted:
        assert restarted.get("/api/cases/coarse").json()["project_id"] == project["id"]
    assert (source / "config.json").read_bytes() == original
    assert not (tmp_path / "projects" / TRANSACTION).exists()

    replace = Path.replace

    def interrupt_link(path, target):
        if path.name.startswith(".link-"):
            raise OSError("injected between staging link creation and replacement")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_link)
        assert client.patch(f"/api/projects/{project['id']}", json={"name": "Renamed"}).status_code == 409
    assert (tmp_path / "projects" / TRANSACTION).is_file()
    assert len(list((tmp_path / "cases").glob(".link-*"))) == 1
    store.recover()
    assert list((tmp_path / "cases").glob(".link-*")) == []
    store.recover()
    assert (source / "config.json").read_bytes() == original
    assert store.project(project["id"]) == {**project, "name": "Renamed"}

    store.unassign("coarse", project["id"])
    store.unassign("coarse", project["id"])
    store.remove_empty(project["id"])
    assert not source.is_symlink() and store.owner("coarse") is None
    assert (source / "config.json").read_bytes() == original


def test_manifests_must_confirm_the_case_alias_and_real_target(client, tmp_path):
    project = create(client, "Trusted")
    assert assign(client, project).status_code == 200
    alias = tmp_path / "cases/coarse"
    original_target = alias.resolve()
    alias.unlink()
    alias.symlink_to(original_target)  # same target, unauthorized path text
    assert client.get("/api/cases").json() == []
    assert client.get("/api/cases/coarse").status_code == 404
    alias.unlink()
    alias.symlink_to("../projects/Trusted/cases/coarse")
    assert client.get("/api/cases/coarse").status_code == 200
    manifest = original_target.parent.parent / MANIFEST
    manifest.write_text(json.dumps({**project, "cases": []}))
    assert client.delete("/api/cases/coarse").status_code == 404
    assert original_target.is_dir()


def test_busy_case_cannot_move_and_cli_preserves_lexical_path(client, tmp_path, monkeypatch):
    project = create(client, "My Project")
    cfg = client.get("/api/cases/coarse").json()
    release = Event()
    worker = server._run_job

    def delayed(job):
        release.wait(10)
        worker(job)

    monkeypatch.setattr(server, "_run_job", delayed)
    job = client.post("/api/run", json={"case": "coarse", "config": cfg, "max_iter": 6}).json()["job"]
    try:
        assert assign(client, project).status_code == 409
    finally:
        release.set()
        assert _wait(client, job)["status"] == "done"
    assert assign(client, project).status_code == 200
    current = tmp_path / "cases/coarse/config.json"

    def inspect(args, loaded, parser):
        assert loaded.path == current
        assert current.is_file()
        assert client.patch(f"/api/projects/{project['id']}", json={"name": "Blocked"}).status_code == 409
        assert client.delete("/api/cases/coarse").status_code == 409
        return 0

    monkeypatch.setattr(optimizer_run, "_execute", inspect)
    assert optimizer_run.main(["--config", str(current)]) == 0
    assert optimizer_run.main(["--config", str(current.resolve())]) == 0
    assert client.patch(f"/api/projects/{project['id']}", json={"name": "Renamed"}).status_code == 200


def test_project_checkpoint_and_colab_return_use_original_case_path(client, tmp_path, monkeypatch):
    import time

    from .test_colab import FilesystemTransport

    project = create(client, "Cloud and OpenFOAM")
    assert assign(client, project).status_code == 200
    case = tmp_path / "cases/coarse"
    study, stage = "abcdef123456", "baseline"
    checkpoint = case / "cht-workflow" / study / stage / "audit.json"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(json.dumps({"iteration": 23, "peak_K": 300, "accepted": True}))
    boundary = checkpoint.parent / "visualization-v1"
    boundary.mkdir()
    (case / "step.json").write_text(json.dumps({"sha256": "source-sha"}))
    (boundary / "manifest.json").write_text(json.dumps({
        "schema": 1, "cadSha256": "source-sha", "step": 23,
        "checkpoint": {"study": study, "stage": stage, "iteration": 23},
    }))
    path = checkpoint.relative_to(tmp_path).as_posix()
    audit = client.get("/api/runs/checkpoint", params={"path": path})
    assert audit.json()["project_id"] == project["id"]
    assert client.get("/api/cht/coarse/manifest", params={"checkpoint": path}).json()["step"] == 23
    (case / "step.json").unlink()

    monkeypatch.setattr(server.colab_jobs, "poll_seconds", 0.02)
    monkeypatch.setattr(server.colab_jobs, "transport", lambda *args: FilesystemTransport(tmp_path / "runtime", *args))
    assert client.put("/api/colab/settings", json={"session": "fixture", "limit_h": 1}).status_code == 200
    response = client.post("/api/colab/jobs", json={"case": "coarse", "scope": "problem", "mode": "problem1"})
    assert response.status_code == 202, response.text
    assert response.json()["project_id"] == project["id"]
    for _ in range(160):
        [state] = client.get("/api/colab/jobs").json()
        if state["state"] in {"done", "error", "partial"}:
            break
        time.sleep(0.025)
    assert state["state"] == "done", state
    assert state["identity"]["case"] == "coarse" and "project_id" not in state["identity"]
    returned = state["results"]["problem1"]
    assert returned["project_id"] == project["id"]
    assert returned["path"].startswith("cases/coarse/results/colab-")
    assert (tmp_path / returned["path"]).resolve().is_relative_to(case.resolve())
    assert client.post("/api/runs/open", json={"path": returned["path"]}).status_code == 200


def test_local_run_keeps_its_boundary_snapshot_and_cli_writes_to_project(client, tmp_path):
    import io
    from zipfile import ZipFile

    project = create(client, "Snapshot")
    assert assign(client, project).status_code == 200
    alias = tmp_path / "cases" / "coarse"
    cfg = client.get("/api/cases/coarse").json()
    data = b"x,y,z,h,Tref\n0,0,0,100,293.15\n"
    (alias / "working.csv").write_bytes(data)
    cfg["exterior"].update(model="csv", csv="working.csv")
    cfg["optimization"]["problem1"]["K_j"] = 1000
    run = client.post("/api/run", json={"case": "coarse", "config": cfg, "max_iter": 6})
    assert run.status_code == 200, run.text
    assert _wait(client, run.json()["job"])["status"] == "done"
    [result] = client.get("/api/runs").json()
    (alias / "working.csv").write_bytes(b"later edits in the case")
    opened = client.post("/api/runs/open", json={"path": result["path"]}).json()
    frozen = opened["config"]["exterior"]["csv"]
    assert (alias / frozen).read_bytes() == data
    export = client.get("/api/runs/export", params={"path": result["path"]})
    assert export.status_code == 200
    with ZipFile(io.BytesIO(export.content)) as archive:
        assert archive.read(f"case/{frozen}") == data

    assert optimizer_run.main(["--config", str(alias / "config.json"), "--max-iter", "6"]) == 0
    assert (alias / "results/problem1/config.json").is_file()
    assert any(row["path"] == "cases/coarse/results/problem1/summary_problem1.json" and row["project_id"] == project["id"]
               for row in client.get("/api/runs").json())
    foam = alias / "openfoam-cli"
    assert optimizer_run.main(["--config", str(alias / "config.json"), "--write-openfoam-case", str(foam)]) == 0
    assert (foam / "system/blockMeshDict").is_file()
    assert foam.resolve().is_relative_to(tmp_path.resolve() / "projects/Snapshot/cases/coarse")
