"""Saved-run mutations and native ZIP round trips through the workbench API."""
import io
import json
from pathlib import Path
from threading import Event
from zipfile import ZIP_DEFLATED, ZipFile

from gui import server

from .test_case_management import run_coarse_case
from .test_gui_server import _wait, client  # noqa: F401
from .test_step_cases import import_case, write_step


def archive(files):
    blob = io.BytesIO()
    with ZipFile(blob, "w", ZIP_DEFLATED) as zipped:
        for name, source in files.items():
            if isinstance(source, Path):
                zipped.write(source, str(name))
            else:
                zipped.writestr(str(name), source)
    return blob.getvalue()


def upload(client, files, **kwargs):
    return client.post("/api/runs/import", files={"file": ("saved-results.zip", archive(files))}, **kwargs)


def remove(client, path, **kwargs):
    return client.request("DELETE", "/api/runs", json={"path": path}, **kwargs)


def test_legacy_fraction_stats_use_eligible_cells_and_saved_limits(client, tmp_path):
    run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    path = tmp_path / run["path"]
    summary = json.loads(path.read_text())
    expected = summary["verified_final"].pop("local_fraction")
    path.write_text(json.dumps(summary))
    original = path.read_bytes()
    case_config = tmp_path / "cases/coarse/config.json"
    case = json.loads(case_config.read_text())
    case["optimization"].update(v_max=.72, problem2={"levels": [0, .36, .72]})
    case_config.write_text(json.dumps(case))
    reopened = server._load_saved_run(path, case_config)
    stats = reopened.summary["verified_final"]["local_fraction"]
    assert stats["allowed_max"] == expected["allowed_max"] and stats["within_bounds"]
    assert abs(stats["mean"] - expected["mean"]) < 1e-8
    assert abs(stats["maximum"] - expected["maximum"]) < 1e-8

    (path.parent / "config.json").unlink()
    unknown = server._load_saved_run(path, case_config).summary["verified_final"]["local_fraction"]
    assert unknown["allowed_max"] is None and unknown["within_bounds"] is None
    assert unknown["mean"] == stats["mean"] and path.read_bytes() == original
    export = client.get("/api/runs/export", params={"path": run["path"]})
    restored = client.post("/api/runs/import", files={"file": ("legacy.zip", export.content)})
    assert restored.status_code == 201, restored.text
    imported = restored.json()
    replay = server._load_saved_run(tmp_path / imported["runs"][0], tmp_path / "cases" / imported["case"] / "config.json")
    assert replay.summary["verified_final"]["local_fraction"] == unknown


def test_runs_only_open_finalized_shared_verifications(client, tmp_path):
    study = tmp_path / "cases/coarse/cht-workflow/a01234567890"
    stage = "verify-problem1"
    checkpoint = study / stage / "audit.json"
    checkpoint.parent.mkdir(parents=True)
    (study / "binding.json").write_text(json.dumps({"mesh_kind": "shared-tet"}))
    result = {"iteration": 262, "peak_K": 305.005, "accepted": True}
    checkpoint.write_text(json.dumps(result))
    path = checkpoint.relative_to(tmp_path).as_posix()

    def assert_unpublished():
        assert client.get("/api/runs").json() == []
        assert client.get("/api/runs/checkpoint", params={"path": path}).status_code == 409
        assert client.get("/api/cht/coarse/manifest", params={"checkpoint": path}).status_code == 409

    assert_unpublished()  # A legacy process stopped after its preliminary thermal audit.
    result.update(conductivity_writeback={"body1": {"cells": 15}}, constraint_satisfied=False)
    checkpoint.write_text(json.dumps(result))
    phases = study / "stages.json"
    for status in ("error", "cancelled"):
        phases.write_text(json.dumps({stage: {"status": status, "error": "interrupted"}}))
        assert_unpublished()
    phases.write_text(json.dumps({stage: {"status": "done", "result": {**result, "iteration": 180}}}))
    assert_unpublished()
    phases.write_text(json.dumps({stage: {"status": "done", "result": result}}))
    [row] = client.get("/api/runs").json()
    assert row["accepted"] and row["constraint_satisfied"] is False
    assert client.get("/api/runs/checkpoint", params={"path": path}).json() == row
    assert json.loads(checkpoint.read_text()) == result
    archived = study / f"{stage}-archive-{'a' * 32}"
    checkpoint.parent.rename(archived)
    phases.write_text(json.dumps({stage: {"status": "error"}}))
    [prior] = client.get("/api/runs").json()
    assert prior["accepted"] and prior["name"].endswith("Previous attempt")
    assert client.get("/api/runs/checkpoint", params={"path": prior["path"]}).json() == prior


def test_runs_open_exact_openfoam_study_without_switching_current_study(client, tmp_path):
    run_coarse_case(client)
    [design] = client.get("/api/runs").json()
    folder = tmp_path / "cases/coarse/cht-workflow"
    study = "0011223344aa"
    audit = {"iteration": 27, "peak_K": 513.49, "peak_region": "RX1_TIA", "accepted": False,
             "accepted_for_test": True, "reference_only": True, "source": "OpenFOAM v2512",
             "strict_diamond_mm3": 111.3, "constraint_satisfied": False,
             "energy_error": {"farfield_out_W": 0.002}, "window_energy_error": 0.004,
             "maximum_residuals": {"h_initial": 0.001},
             "checks": {"energy_balance": True, "residuals": True, "steady_peaks": None}}
    checkpoint = folder / study / "verify-problem1/audit.json"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(json.dumps(audit))
    current = folder / "current.json"
    current.write_text(json.dumps({"id": "b01234567890"}))

    path = checkpoint.relative_to(tmp_path).as_posix()
    rows = {run["path"]: run for run in client.get("/api/runs").json()}
    assert rows[design["path"]] == design
    row = rows[path]
    assert row["kind"] == "checkpoint" and row["study"] == study
    assert row["reference_only"] and row["accepted_for_test"] and not row["accepted"]
    assert "maximum-loading reference" in row["name"]
    result = client.get("/api/runs/checkpoint", params={"path": path})
    assert result.status_code == 200, result.text
    result = result.json()
    assert result["iteration"] == 27 and result["T_max"] == 513.49
    assert result["max_energy_error"] == 0.004 and result["max_residual"] == 0.001
    assert result["checks"]["steady_peaks"] is None and result["constraint_satisfied"] is False
    assert json.loads(current.read_text())["id"] == "b01234567890"
    assert client.post("/api/runs/open", json={"path": design["path"]}).status_code == 200
    assert client.post("/api/runs/open", json={"path": path}).status_code == 404
    assert client.get("/api/runs/export", params={"path": path}).status_code == 404
    assert client.patch("/api/runs", json={"path": path, "name": "Changed"}).status_code == 404
    assert remove(client, path).status_code == 404
    assert json.loads(checkpoint.read_text()) == audit


def test_runs_ignore_noncanonical_linked_and_incomplete_audits(client, tmp_path):
    study = tmp_path / "cases/coarse/cht-workflow/0011223344aa"
    diagnostic = study / "baseline-attempt-1/audit.json"
    diagnostic.parent.mkdir(parents=True)
    diagnostic.write_text(json.dumps({"iteration": 1, "peak_K": 300}))
    linked = study / "baseline"
    linked.symlink_to(diagnostic.parent, target_is_directory=True)
    incomplete = study / "verify-problem2/audit.json"
    incomplete.parent.mkdir()
    incomplete.write_text(json.dumps({"iteration": 2}))
    for file in (diagnostic, linked / "audit.json", incomplete):
        response = client.get("/api/runs/checkpoint", params={"path": file.relative_to(tmp_path).as_posix()})
        assert response.status_code == (422 if file == incomplete else 404)
    assert client.get("/api/runs").json() == []


def test_run_rename_keeps_results_and_delete_moves_files(client, tmp_path):
    original_job = run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    path = tmp_path / run["path"]
    original = path.read_bytes()
    response = client.patch("/api/runs", json={"path": run["path"], "name": "  自然對流 · 10 W  "})
    assert response.status_code == 200, response.text
    assert client.get("/api/runs").json() == [{**run, "name": "自然對流 · 10 W"}]
    assert path.read_bytes() == original
    opened = client.post("/api/runs/open", json={"path": run["path"]}).json()["job"]
    assert (client.get(f"/api/jobs/{opened}/fields").json()["fields"]
            == client.get(f"/api/jobs/{original_job}/fields").json()["fields"])

    deleted = remove(client, run["path"])
    assert deleted.status_code == 200, deleted.text
    assert set(deleted.json()["jobs"]) == {original_job, opened}
    assert not path.exists()
    assert client.get("/api/runs").json() == []
    assert client.post("/api/runs/open", json={"path": run["path"]}).status_code == 404
    assert client.get(f"/api/jobs/{opened}/state").status_code == 404
    assert client.get("/api/cases/coarse").status_code == 200
    [trash] = (tmp_path / "MockTrash").iterdir()
    meta = json.loads((trash / "Restore.json").read_text())
    assert (meta["target"], meta["name"]) == (run["path"], "自然對流 · 10 W")
    assert not (tmp_path / ".run-trash").exists()
    assert (trash / "Run" / path.name).read_bytes() == original


def test_shared_run_directory_keeps_other_mode_and_active_run_is_protected(client, tmp_path, monkeypatch):
    run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    folder = (tmp_path / run["path"]).parent
    second = folder / "summary_problem2.json"
    second.write_text(json.dumps({"mode": "problem2", "verified_final": {}}))
    unrelated = folder / "study-notes.txt"
    unrelated.write_text("keep")
    release = Event()
    started = Event()

    def delayed(job):
        job.out_dir = folder
        started.set()
        release.wait(timeout=10)
        with server.RUN_LOCK:
            server.CURRENT["id"] = None
            job.status, job.stage = "cancelled", "Cancelled"

    monkeypatch.setattr(server, "_run_job", delayed)
    cfg = client.get("/api/cases/coarse").json()
    job = client.post("/api/run", json={"case": "coarse", "config": cfg}).json()["job"]
    try:
        assert started.wait(timeout=5)
        assert remove(client, run["path"]).status_code == 409
        assert (tmp_path / run["path"]).is_file()
    finally:
        release.set()
        _wait(client, job)
    assert remove(client, run["path"]).status_code == 200
    assert second.is_file() and (folder / "config.json").is_file() and unrelated.read_text() == "keep"
    [remaining] = client.get("/api/runs").json()
    assert remaining["mode"] == "problem2"


def test_imported_parametric_result_preserves_fields_and_creates_independent_case(client, tmp_path):
    original = run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    folder = (tmp_path / run["path"]).parent
    files = {f"External run/{file.name}": file for file in folder.iterdir() if file.is_file()}
    response = upload(client, files)
    assert response.status_code == 201, response.text
    imported = response.json()
    assert imported["case"] != "coarse"
    [path] = imported["runs"]
    opened = client.post("/api/runs/open", json={"path": path})
    assert opened.status_code == 200, opened.text
    job = opened.json()["job"]
    assert (client.get(f"/api/jobs/{job}/fields").json()["fields"]
            == client.get(f"/api/jobs/{original}/fields").json()["fields"])
    state = client.get(f"/api/jobs/{job}/state").json()
    assert state["status"] == "done" and state["history"]
    assert state["summary"]["files"]["vd_csv"] == "results/External run/vd_final_problem1.csv"
    assert {r["path"] for r in client.get("/api/runs").json()} == {run["path"], path}
    assert upload(client, files).json()["case"] != imported["case"]


def test_export_parametric_run_copies_only_selected_mode_and_local_boundary(client, tmp_path):
    run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    folder = (tmp_path / run["path"]).parent
    (folder / "manufacturing_problem1.csv").write_text("stale artifact from a previous solve\n")
    reopened = client.post("/api/runs/open", json={"path": run["path"]}).json()["job"]
    assert client.get(f"/api/jobs/{reopened}/manufacturing").status_code == 404
    unrelated = folder / "summary_problem2.json"
    unrelated.write_text(json.dumps({"mode": "problem2", "verified_final": {}}))
    case = tmp_path / "cases/coarse"
    boundary = case / "wet-wall.csv"
    boundary.write_text("x,y,z,h,Tref\n0,0,0,10,300\n")
    config = json.loads((folder / "config.json").read_text())
    config["exterior"].update(model="csv", csv=str(boundary))
    (folder / "config.json").write_text(json.dumps(config))
    assert client.patch("/api/runs", json={"path": run["path"], "name": "驗證 ZIP"}).status_code == 200

    export = client.get("/api/runs/export", params={"path": run["path"]})
    assert export.status_code == 200, export.text if export.status_code != 200 else ""
    assert export.headers["content-type"] == "application/zip"
    assert "attachment" in export.headers["content-disposition"]
    with ZipFile(io.BytesIO(export.content)) as zipped:
        names = zipped.namelist()
        assert not any("problem2" in name or "manufacturing_" in name for name in names)
        assert zipped.read("case/wet-wall.csv") == boundary.read_bytes()
        snapshot = next(name for name in names if name.endswith("/config.json") and "/results/" in name)
        assert json.loads(zipped.read(snapshot))["exterior"]["csv"] == "wet-wall.csv"
    imported = client.post("/api/runs/import", files={"file": ("export.zip", export.content)})
    assert imported.status_code == 201, imported.text
    copy = imported.json()
    [listed] = [entry for entry in client.get("/api/runs").json() if entry["case"] == copy["case"]]
    assert listed["name"] == "驗證 ZIP"
    assert (tmp_path / "cases" / copy["case"] / "imported-boundary/wet-wall.csv").read_bytes() == boundary.read_bytes()
    assert unrelated.is_file() and json.loads((folder / "config.json").read_text()) == config


def test_step_export_zip_reopens_original_geometry_grid_and_fields(client, tmp_path):
    data = write_step(tmp_path / "fixture.step", [(1, 1, 0, 2, 2, 0.5), (0, 0, 0.5, 5, 5, 2)])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    chip, sink = [str(s["id"]) for s in sorted(imported["solids"], key=lambda solid: solid["bounds_mm"][2])]
    cfg["cad"].update(mesh_size_mm=1.2, parts={
        chip: {"role": "chip", "material": {"k": 120}},
        sink: {"role": "heatsink", "material": {
            "k_Cu": 390, "k_d": 1800, "d_um": 100, "R_dc": 1e-8, "rho_Cu": 8960, "rho_d": 3510,
        }},
    })
    cfg["power"]["Q_chip"] = 1
    cfg["exterior"]["h_uniform"] = 100
    cfg["optimization"]["problem1"]["K_j"] = 600
    cfg["manufacturing"]["design_voxel_size_mm"] = 1.5
    response = client.post("/api/run", json={"case": case, "config": cfg, "max_iter": 6})
    assert response.status_code == 200, response.text
    original = response.json()["job"]
    state = _wait(client, original)
    assert state["status"] == "done", state["error"]
    [run] = client.get("/api/runs").json()
    folder = (tmp_path / run["path"]).parent
    exported = client.get("/api/runs/export", params={"path": run["path"]})
    assert exported.status_code == 200, exported.text if exported.status_code != 200 else ""
    with ZipFile(io.BytesIO(exported.content)) as zipped:
        assert zipped.read("case/source.step") == data
        assert {"case/config.json", "case/step.json", "case/step_surface.npz"} <= set(zipped.namelist())
        bundle = next(name for name in zipped.namelist() if name.endswith("/cad_mesh.npz"))
        assert zipped.read(bundle) == (folder / "cad_mesh.npz").read_bytes()
        assert zipped.read(bundle.replace("cad_mesh.npz", "result_problem1.vtk")) == (folder / "result_problem1.vtk").read_bytes()
        assert zipped.read(bundle.replace("cad_mesh.npz", "manufacturing_problem1.csv")) == (folder / "manufacturing_problem1.csv").read_bytes()
    response = client.post("/api/runs/import", files={"file": ("export.zip", exported.content)})
    assert response.status_code == 201, response.text
    copy = response.json()
    assert copy["case"] != case and copy["case"].startswith("step_")
    assert client.get(f"/api/cad/{copy['case']}/source").content == data
    assert client.get(f"/api/cad/{copy['case']}/surface").json()["faces"]
    reopened = client.post("/api/runs/open", json={"path": copy["runs"][0]})
    assert reopened.status_code == 200, reopened.text
    job = reopened.json()["job"]
    assert client.get(f"/api/jobs/{job}/grid").json() == client.get(f"/api/jobs/{original}/grid").json()
    assert (client.get(f"/api/jobs/{job}/fields").json()["fields"]
            == client.get(f"/api/jobs/{original}/fields").json()["fields"])
    assert client.get(f"/api/jobs/{job}/manufacturing").content == (folder / "manufacturing_problem1.csv").read_bytes()
    reloaded = client.get(f"/api/jobs/{job}/state").json()
    assert reloaded["history"] == state["history"]
    assert reloaded["summary"]["verified_final"] == state["summary"]["verified_final"]
    (folder / "cad_mesh.npz").rename(folder / "saved-volume-mesh.npz")
    missing = client.get("/api/runs/export", params={"path": run["path"]})
    assert missing.status_code == 422 and "cad_mesh.npz" in missing.json()["detail"]


def test_unsafe_paths_incomplete_archives_and_foreign_origins_are_rejected(client, tmp_path):
    run_coarse_case(client)
    [run] = client.get("/api/runs").json()
    folder = (tmp_path / run["path"]).parent
    files = {file.name: file for file in folder.iterdir() if file.is_file()}
    for field, value in (("path", "../summary_problem1.json"), ("name", "line\nbreak")):
        body = {"path": run["path"], "name": "valid", field: value}
        assert client.patch("/api/runs", json=body).status_code == (404 if field == "path" else 422)
    assert remove(client, "cases/coarse/config.json").status_code == 404
    assert client.get("/api/runs/export", params={"path": "../summary_problem1.json"}).status_code == 404
    foreign = {"Origin": "https://other.example"}
    assert remove(client, run["path"], headers=foreign).status_code == 403
    assert client.patch("/api/runs", json={"path": run["path"], "name": "New"}, headers=foreign).status_code == 403
    assert upload(client, files, headers=foreign).status_code == 403
    assert upload(client, {**files, "../outside": b"x"}).status_code == 422
    assert upload(client, {k: v for k, v in files.items() if not k.startswith("vd_final_")}).status_code == 422
    assert upload(client, {**files, "vd_final_problem1.csv": "x,y,z\n1,2,3\n"}).status_code == 422
    assert client.get("/api/runs").json() == [run]
    assert [item["case"] for item in client.get("/api/cases").json()] == ["coarse"]
    assert not list(tmp_path.glob(".run-import-*"))


def test_provenance_survives_zip(client, tmp_path):
    run_coarse_case(client)
    [row] = client.get("/api/runs").json()
    def receipt(path):
        response = client.get("/api/runs/provenance", params={"path": path})
        assert response.status_code == 200, response.text
        return response.json()["run_manifest.json"]
    manifest = receipt(row["path"])
    assert manifest["outputs"][Path(row["path"]).name]
    assert manifest["submission"]["version"] and manifest["runtime"]["Python"]
    zipped = client.get("/api/runs/export", params={"path": row["path"]})
    restored = client.post("/api/runs/import", files={"file": ("run.zip", zipped.content)})
    assert restored.status_code == 201, restored.text
    assert receipt(restored.json()["runs"][0]) == manifest
    assert client.get("/api/runs/provenance", params={"path": "../config.json"}).status_code == 404


def test_manifest_integrity_and_version(client, tmp_path):
    from optimizer import __version__
    assert f"v{__version__}" in client.get("/").text
    assert f"v{__version__}" in (Path(__file__).parents[1] / "README.md").read_text().splitlines()[0]
    assert client.get("/openapi.json").json()["info"]["version"] == __version__
    run_coarse_case(client)
    [row] = client.get("/api/runs").json()
    src = (tmp_path / row["path"]).parent / "run_manifest.json"
    record = json.loads(src.read_bytes())
    record["submission"]["version"] = "changed"
    src.write_text(json.dumps(record))
    assert client.get("/api/runs/provenance", params={"path": row["path"]}).status_code == 422
    src.unlink()
    assert client.get("/api/runs/provenance", params={"path": row["path"]}).json() == {}
