"""The Colab file contract, original-study return, and local-facing job API."""
import json
import shutil
from threading import Thread
import time
from zipfile import ZipFile

import pytest

from gui import server
from gui.cases import atomic_json
from gui.cht_workflow import DiamondOptimization
from gui.colab_results import freeze_config, import_stage, study_inputs
from gui.colab_transport import RemoteMissing
from gui.run_history import list_runs
from optimizer.cht.binding import MESH_FILES
from optimizer.colab_packet import file_hash, join, json_bytes, pack, split, unpack
from optimizer.colab_worker import Worker

from .test_cht_workflow import add_bound_case
from .test_gui_server import client  # noqa: F401
from .test_step_cases import import_case, write_step


def test_transfer_checks_chunk_content_and_rejects_foreign_identity(tmp_path):
    archive = tmp_path / "input.zip"
    identity = {"case": "fixture", "job": "original"}
    pack(archive, identity, {"case/source.step": b"fixture geometry"})
    info = split(archive, tmp_path, "input")
    returned = tmp_path / "download.zip"
    join(tmp_path, "input", info, returned)
    assert returned.read_bytes() == archive.read_bytes()
    with pytest.raises(ValueError, match="different study"):
        unpack(returned, tmp_path / "another", {**identity, "job": "another"})
    first = tmp_path / "input.part-0000"
    first.write_bytes(b"!" + first.read_bytes()[1:])
    with pytest.raises(ValueError, match="checksum"):
        join(tmp_path, "input", info, returned)
    with ZipFile(archive, "w") as illegal:
        illegal.writestr("../outside", b"unsafe")
        illegal.writestr("packet.json", json_bytes({"version": 1, "identity": identity, "files": {"../outside": {}}}))
    with pytest.raises(ValueError, match="Unsafe path"):
        unpack(archive, tmp_path / "staging", identity)
    assert not (tmp_path / "outside").exists()


def test_frozen_step_config_preserves_legacy_fields_without_workbench_metadata():
    legacy = {"role": "heatsink", "power_W": None, "material": {"k_Cu": 391}}
    raw = {"cad": {"mesh_size_mm": 1, "parts": {"1": {**legacy, "profile_id": "local"}}},
           "plugins": {"thermal_registry": {"url": "private"}}}
    expected = {"cad": {"mesh_size_mm": 1, "parts": {"1": legacy}}}
    assert json_bytes(freeze_config(raw)) == json_bytes(expected)
    assert "profile_id" in raw["cad"]["parts"]["1"]


@pytest.mark.parametrize("relative", [False, True])
def test_strict_colab_packet_uses_the_frozen_percentage_and_absolute_budget(client, tmp_path, relative):
    case, study, conditions = add_bound_case(tmp_path)
    archive = study / "strict.tar.gz"
    archive.write_bytes(b"strict grid fixture")
    binding_path = study / "binding.json"
    binding = json.loads(binding_path.read_text())
    binding["mesh_sha256"] = file_hash(archive)
    atomic_json(binding_path, binding)
    settings = {**conditions, "budget_percent": 10, "budget_mm3": None}
    if relative:
        settings.update(temperature_limit_K=None, copper_rise_reduction_percent=5)
    optimization = DiamondOptimization(v_min=0.2, v_max=0.5, v_min_mode="all")
    frozen, files = study_inputs(case, study, settings, optimization=optimization)
    bounds = frozen["records"]["config-snapshot.json"]["optimization"]
    assert (bounds["v_min"], bounds["v_max"], bounds["v_min_mode"]) == (0.2, 0.5, "all")
    assert bounds["problem2"]["levels"] == [0.2, 0.35, 0.5]
    snapshot = frozen["records"]["conditions.json"]
    assert snapshot.get("copper_rise_reduction_percent") == (5 if relative else None)
    assert snapshot["temperature_limit_K"] == settings["temperature_limit_K"]
    assert snapshot["budget_percent"] == 10
    assert snapshot["design_parts_mm3"] == 40 and snapshot["budget_mm3"] == 4
    assert json.loads(files[f"case/cht-workflow/{study.name}/conditions.json"]) == snapshot
    assert settings["budget_mm3"] is None


def test_repeat_both_problems_freezes_only_baseline_with_new_grades(client, tmp_path):
    case, study, conditions = add_bound_case(tmp_path)
    strict = study / "strict.tar.gz"
    strict.write_bytes(b"bound mesh")
    binding = json.loads((study / "binding.json").read_text())
    atomic_json(study / "binding.json", {**binding, "mesh_sha256": file_hash(strict)})
    previous, _ = study_inputs(case, study, conditions)
    for name, record in previous["records"].items():
        atomic_json(study / name, record)
    baseline = {"accepted": True, "iteration": 17, "peak_K": 345.0}
    (study / "baseline").mkdir()
    atomic_json(study / "baseline/audit.json", baseline)
    stages = {"baseline": {"status": "done", "result": baseline},
              "problem2": {"status": "done", "result": {"accepted": True}}}
    atomic_json(study / "stages.json", stages)
    levels = [0., .6, .65, .7, .75]
    grades = DiamondOptimization(v_min=0., v_max=.8, v_min_mode="filled", composite_v_max=.8,
                                 allow_pure_diamond=False, problem2={"levels": levels}, quantize_levels=levels)
    run, files = study_inputs(case, study, None, optimization=grades, frozen=True)
    assert run["accepted"] == ["baseline"]
    assert run["records"]["conditions.json"] == previous["records"]["conditions.json"]
    cfg = run["records"]["config-snapshot.json"]
    assert cfg["optimization"]["composite_v_max"] == .8
    assert cfg["output"]["quantize_levels"] == cfg["optimization"]["problem2"]["levels"] == levels
    assert not any(name.endswith("strict.tar.gz") for name in files)
    assert json.loads((study / "stages.json").read_text()) == stages


def test_checkpoint_return_uses_bound_study_and_preserves_previous_attempt(client, tmp_path):
    case, study, conditions = add_bound_case(tmp_path)
    config = json.loads((case / "config.json").read_text())
    binding = json.loads((study / "binding.json").read_text())
    binding["mesh_sha256"] = "strict-grid-hash"
    atomic_json(study / "binding.json", binding)
    pointer = study.parent / "current.json"
    atomic_json(pointer, {"id": "999999999999"})
    phases = {"conditions.json": conditions, "config-snapshot.json": config, "materials-snapshot.json": binding["materials"]}
    identity = {"job": "a" * 32, "case": case.name, "study": study.name, "mode": None}
    job = {"identity": identity, "binding": file_hash(study / "binding.json"), "accepted": [], "records": phases,
           "geometry": binding["source_sha256"], "request": {"input": {"sha256": "fingerprint"}}}
    receipt = {**identity, "stage": "baseline", "input": "fingerprint"}
    earlier = study / "baseline"
    earlier.mkdir()
    atomic_json(earlier / "audit.json", {"iteration": 99, "peak_K": 316, "accepted": False})
    verification = {"iteration": 100, "peak_K": 312, "mesh_sha256": binding["mesh_sha256"], "accepted": True,
                    "checks": {"energy_balance": True, "steady_peaks": True, "residuals": True}}
    inputs = {"mesh_sha256": binding["mesh_sha256"], "conditions": conditions, "materials": binding["materials"]}
    fields = {"audit.json": json_bytes(verification), "wet-wall.csv": b"x", "frozen-wall.npz": b"x",
              "input-snapshot.json": json_bytes(inputs)}
    for name in binding["tags"]:
        for mesh_file in MESH_FILES:
            relative = f"constant/{name}/polyMesh/{mesh_file}"
            vertex_file = study / "mesh" / relative
            vertex_file.parent.mkdir(parents=True, exist_ok=True)
            vertex_file.write_text(relative)
            fields[relative] = vertex_file.read_bytes()
        for field in ("T", "p", "U") if name == binding["air"] else ("T",):
            fields[f"100/{name}/{field}"] = b"reconstructed"
    archive = tmp_path / "checkpoint.zip"
    wrong = {**fields, "constant/Air/polyMesh/points": b"incorrect grid"}
    pack(archive, receipt, wrong)
    with pytest.raises(ValueError, match="strict mesh changed"):
        import_stage(tmp_path, tmp_path, job, "baseline", archive, None)
    assert json.loads((earlier / "audit.json").read_text())["iteration"] == 99
    pack(archive, receipt, fields)
    result = import_stage(tmp_path, tmp_path, job, "baseline", archive, None)
    assert import_stage(tmp_path, tmp_path, job, "baseline", archive, None) == result
    assert json.loads(pointer.read_text()) == {"id": "999999999999"}
    latest, archived = sorted(list_runs(tmp_path), key=lambda run: -run["iteration"])
    assert latest["path"] == result["path"] and latest["study"] == study.name
    assert latest["source"] == "OpenFOAM v2512 · Colab" and latest["accepted"]
    assert "Previous attempt" in archived["name"] and not archived["accepted"]


class FilesystemTransport:
    """Run the real optimizer with a local file exchange in place of Colab."""

    def __init__(self, directory, _settings, job=None):
        self.remote = directory / (job or "test")

    def probe(self, identity=None):
        self.remote.mkdir(parents=True, exist_ok=True)
        return {"boot": "test-runtime", "modules": {"numpy": True, "scipy": True, "gmsh": True},
                "machine": "test", "ram_bytes": 2**30, "openfoam2512": False}

    def upload(self, source, name):
        shutil.copyfile(source, self.remote / name)

    def download(self, name, destination):
        source = self.remote / name
        if not source.is_file():
            raise RemoteMissing("Waiting for remote file.")
        shutil.copyfile(source, destination)

    def launch(self, _log_path, boot, fingerprint):
        request = self.remote / "request.json"
        assert boot == "test-runtime" and file_hash(request) == fingerprint
        worker = Worker(self.remote, json.loads(request.read_text()))
        Thread(target=worker.run, daemon=True).start()


@pytest.mark.parametrize("calibration", ["particles", "sample", "lfa_table"])
def test_submit_and_reopen_current_step_problem(client, tmp_path, monkeypatch, calibration):
    imported, config = import_case(client, write_step(tmp_path / "stack.step", [
        (2, 2, 0, 3, 3, 0.5), (2, 2, 0.5, 3, 3, 0.2), (0, 0, 0.7, 8, 8, 2),
    ]))
    case = imported["case"]
    solids = sorted(imported["solids"], key=lambda solid: solid["bounds_mm"][2])
    for solid, role, material in zip(solids, ("chip", "tim1", "heatsink"),
                                     ({"k": 120}, {"k": 3, "R_contact": 1e-6, "thickness_mm": 0.2},
                                      {"k_Cu": 340, "k_d": 1800, "d_um": 100,
                                       "R_dc": 1e-8, "rho_Cu": 8960, "rho_d": 3600})):
        config["cad"]["parts"][str(solid["id"])].update(role=role, material=material)
    sink_id = str(solids[-1]["id"])
    sink = config["cad"]["parts"][sink_id]
    if calibration != "particles":
        sink.update(composite_model=calibration, design_z_max_mm=2.2,
                    material={"k_Cu": 391, "rho_Cu": 8910, "rho_d": 3520})
        if calibration == "sample":
            sink["material"].update(k_sample=487, v_sample=0.5)
        else:
            sink["lfa_table"] = [[0, 391], [0.5, 487], [0.7, 532]]
    config["cad"]["mesh_size_mm"] = 1.1
    config["power"]["Q_chip"] = 2
    config["optimization"]["problem2"]["max_iter"] = 12
    if calibration != "particles":
        config["optimization"]["problem2"]["V_budget"] = {"design_percent": 10}
    payload = {"case": case, "scope": "problem", "mode": "problem2", "config": config}
    assert client.post("/api/colab/jobs", json=payload).status_code == 409
    settings = {"session": "unit-session", "limit_h": 1}
    assert client.put("/api/colab/settings", json=settings, headers={"origin": "https://other.example"}).status_code == 403
    assert client.put("/api/colab/settings", json=settings).status_code == 200
    assert client.get("/api/colab/settings").json()["session"] == settings["session"]
    monkeypatch.setattr(server.colab_jobs, "poll_seconds", 0.02)
    monkeypatch.setattr(server.colab_jobs, "transport", lambda *args: FilesystemTransport(tmp_path / "runtime", *args))
    if calibration == "lfa_table":
        uncovered = client.post("/api/colab/jobs", json=payload)
        assert uncovered.status_code == 422
        assert "lfa_table must cover v_max = 0.8" in uncovered.json()["detail"]
        assert client.get("/api/colab/jobs").json() == []
        sink["lfa_table"].append([0.8, 550])
    response = client.post("/api/colab/jobs", json=payload)
    assert response.status_code == 202, response.text
    identity = response.json()["identity"]
    limit = time.monotonic() + 30
    while time.monotonic() < limit:
        [job] = client.get("/api/colab/jobs").json()
        if job["state"] in {"done", "partial", "error"}:
            break
        time.sleep(0.02)
    assert job["state"] == "done", job
    [run] = client.get("/api/runs").json()
    assert run["case"] == case and run["execution"] == "colab" and run["mode"] == "problem2"
    assert job["identity"] == identity and job["results"]["problem2"]["path"] == run["path"]
    returned_config = (tmp_path / run["path"]).with_name("config.json")
    saved_config = json.loads(returned_config.read_text())
    assert saved_config["cad"]["parts"][sink_id] == sink
    if calibration != "particles":
        snapshot = saved_config["optimization"]["problem2"]["V_budget"]
        assert snapshot == {"design_percent": 10, "design_parts_mm3": pytest.approx(128),
                            "budget_mm3": pytest.approx(12.8)}
        summary = json.loads((tmp_path / run["path"]).read_text())
        assert 0 < summary["stage0"]["V_hs_mm3"] < snapshot["design_parts_mm3"]
        final = summary["verified_final"]
        assert final["V_budget_mm3"] == snapshot["budget_mm3"]
        assert final["V_design_parts_mm3"] == snapshot["design_parts_mm3"]
    response = client.post("/api/runs/open", json={"path": run["path"]})
    assert response.status_code == 200, response.text
    saved = response.json()["job"]
    assert client.get(f"/api/jobs/{saved}/grid").json()["kind"] == "tetra"
    assert client.get(f"/api/jobs/{saved}/fields").json()["fields"]["T"]


def test_reconnect_tracks_the_original_claim_and_cancels_existing_worker(client, tmp_path, monkeypatch):
    identity = {"job": "a" * 32, "case": "coarse", "study": None, "mode": "problem2"}
    directory = tmp_path / ".colab-state" / identity["job"]
    directory.mkdir(parents=True)
    job = {"identity": identity, "config": {}, "created": 1, "state": "interrupted",
           "boot": "test-runtime", "launched": True, "stages": {}, "results": {}, "warnings": {},
           "request": {"input": {"sha256": "original"}}}
    atomic_json(directory / "job.json", job)
    operations = []

    class ExistingWorker:
        def __init__(self, *_):
            pass

        def download(self, name, path):
            operations.append(name)
            if name == "launch.claim":
                atomic_json(path, {"identity": identity, "boot": "test-runtime"})
            else:
                atomic_json(path, {"identity": identity, "input": "original", "state": "cancelled",
                                   "message": "Cancelled on Colab", "stages": {}, "ready": {}})

        def upload(self, source, name):
            operations.append(name)
            assert json.loads(source.read_text())["cancel"] is True

    monkeypatch.setattr(server.colab_jobs, "transport", ExistingWorker)
    assert client.post("/api/colab/jobs/" + identity["job"] + "/cancel").status_code == 202
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        [current] = client.get("/api/colab/jobs").json()
        if current["state"] == "cancelled":
            break
        time.sleep(0.02)
    assert current["state"] == "cancelled", current
    assert operations == ["launch.claim", "cancel.json", "status.json"]
