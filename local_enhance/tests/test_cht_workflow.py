"""Job boundaries and conservative child lookup for the OpenFOAM workbench."""
from threading import Event

import numpy as np
import pytest

from gui import cht_workflow, server
from gui.cases import atomic_json
from optimizer.cad_mesh import CadMesh
from optimizer.cht.binding import digest
from optimizer.cht.optimization import junction_limit
from optimizer.cht.solver import Cancelled
from optimizer.cht.transfer import cell_parents

from .test_gui_server import client  # noqa: F401


def test_relative_junction_target_uses_accepted_cfd_rise(tmp_path):
    (tmp_path / "cases").mkdir()
    _, _, settings = add_bound_case(tmp_path)
    model = cht_workflow.Conditions
    baseline = {"peak_K": 338.15, "accepted": True}
    assert "copper_rise_reduction_percent" not in model(**settings).snapshot_inputs()
    assert junction_limit(settings, baseline) == settings["temperature_limit_K"]
    relative = dict(settings, ambient_K=298.15, temperature_limit_K=None, copper_rise_reduction_percent=5)
    assert junction_limit(model(**relative).snapshot_inputs(), baseline) == pytest.approx(336.15)
    assert relative["temperature_limit_K"] is None
    with pytest.raises(ValueError, match="accepted copper baseline"):
        junction_limit(relative, {**baseline, "accepted": False})
    with pytest.raises(ValueError):
        model(**{**relative, "temperature_limit_K": 336.15})
    with pytest.raises(ValueError):
        model(**{**relative, "copper_rise_reduction_percent": 101})


def test_shared_thermal_audit_does_not_publish_before_writeback(tmp_path, monkeypatch):
    from optimizer.cht import shared_workflow

    target = tmp_path / "verify-problem1"
    region = target / "120/chip"
    region.mkdir(parents=True)
    (region / "T").write_text("internalField uniform 305;")
    wall = {"wet": {"native_W": 24, "convection_W": 24, "radiation_W": 0}}
    monkeypatch.setattr(shared_workflow, "wet_audit", lambda *args: (wall, {"boundary_heat_W": 24}))
    state = {"names": {"chip": {"name": "Chip"}}, "cell_counts": {"chip": 1},
             "mesh_sha256": "mesh", "materials": {"chip": {"power_W": 24}}}
    monitors = {"energy_error": {"wet_window": 0.0}, "checks": {"steady_peaks": True, "residuals": True}}
    settings = {"monitors": ["chip"], "energy_tolerance": 0.025}
    result = shared_workflow.audit_checkpoint(tmp_path, target, 120, 200, "threshold_stop", monitors,
                                              state, settings, {}, lambda _: None)
    assert result["accepted"] and result["peak_K"] == 305
    assert not (target / "audit.json").exists()


def test_design_child_mapping_is_independent_of_openfoam_order():
    points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1]])
    tetra = np.array([[0, 1, 2, 3], [1, 2, 3, 4]])
    grid = CadMesh(points, tetra, np.array([7, 7]))
    xyz = points[tetra] * 1e-3
    centres = (23 / 144 * xyz.sum(axis=1)[:, None] + 13 / 36 * xyz).reshape(-1, 3)
    order = [4, 0, 7, 3, 2, 6, 5, 1]
    assert cell_parents(grid, 7, centres[order]).tolist() == [i // 4 for i in order]
    centres[1] = centres[0]
    with pytest.raises(ValueError, match="one-to-one"):
        cell_parents(grid, 7, centres)


def add_bound_case(tmp_path):
    case = tmp_path / "cases/step_abcdef123456"
    case.mkdir()
    (case / "source.step").write_text("ISO-10303-21;")
    parts = {
        "1": {"role": "chip", "material": {"k": 120, "emissivity": 0.8}, "power_W": 3},
        "2": {"role": "heatsink", "material": {"k_Cu": 385, "emissivity": 0.4}},
        "3": {"role": "fluid", "material": {}},
    }
    atomic_json(case / "config.json", {"cad": {"parts": parts, "mesh_size_mm": 1}, "name": "fixture"})
    sha = digest(case / "source.step")
    atomic_json(case / "step.json", {"sha256": sha, "solids": [
        {"id": tag, "name": name, "volume_mm3": volume}
        for tag, (name, volume) in enumerate((("Chip", 2), ("Lid", 40), ("Air", 100)), 1)
    ]})
    study = case / "cht-workflow/001122334455"
    study.mkdir(parents=True)
    atomic_json(study.parent / "current.json", {"id": study.name})
    spec = {"name": "Cu", "k": [390] * 3, "rho": 8960, "cp": 385, "power_W": 0, "epsilon": 0}
    atomic_json(study / "binding.json", {"source_sha256": sha, "solids": ["Chip", "Lid"], "air": "Air",
                                        "tags": {"Chip": 1, "Lid": 2, "Air": 3},
                                        "materials": {"Chip": {**spec, "power_W": 1}, "Lid": spec, "Air": spec}})
    conditions = {"ambient_K": 303.15, "temperature_limit_K": 400, "budget_mm3": 1,
                  "iterations": 100, "radiation": True, "design": ["Lid"], "monitors": ["Chip"],
                  "gravity": [0, 0, -9.81], "replay_tolerance_K": 5, "energy_tolerance": .025, "peak_tolerance_K": .5}
    return case, study, conditions


@pytest.mark.parametrize("percent", [None, 12.5])
def test_workflow_gates_stages_and_stops_active_job(client, tmp_path, monkeypatch, percent):
    case, study, settings = add_bound_case(tmp_path)
    if percent is not None:
        settings.update(budget_mm3=None, budget_percent=percent)
    url = f"/api/cht-workflow/{case.name}"
    started = Event()
    stopped = Event()

    def worker(case, study, stage, state, settings, raw, completed, cancel, progress):
        assert state["materials"]["Chip"]["power_W"] == 3
        assert state["materials"]["Lid"]["k"] == [385] * 3
        started.set()
        assert cancel.wait(8)
        stopped.set()
        raise Cancelled("Cancelled in regression test.")

    monkeypatch.setattr(cht_workflow, "calculate", worker)
    assert client.get(url).json()["bound"]
    assert client.post(url + "/start/problem1").status_code == 409
    assert client.post(url + "/start/verify-problem2").status_code == 409
    assert client.post(url + "/start/baseline", json={**settings, "design": ["Chip"]}).status_code == 422
    local = {"v_min": 0.2, "v_max": 1.0, "v_min_mode": "all", "problem2": {"levels": [0.2, 1.0]}}
    invalid = client.post(url + "/start/baseline", json={**settings, "optimization": {**local, "v_max": 1.01}})
    assert invalid.status_code == 422 and "optimization.v_max" in invalid.json()["detail"]
    assert not (study / "config-snapshot.json").exists()
    if percent is not None:
        settings["optimization"] = local
    assert client.post(url + "/start/baseline", json=settings).status_code == 202
    try:
        assert started.wait(4)
        running = client.get(url).json()
        assert running["stages"]["baseline"]["status"] == "running"
        assert running["v_max"] == (0.6 if percent is None else 1.0)
        assert client.delete(f"/api/cases/{case.name}").status_code == 409
        assert client.post(url + "/start/baseline", json=settings).status_code == 409
    finally:
        assert client.post(url + "/cancel").status_code == 200
        assert stopped.wait(4)
    for _ in range(100):
        result = client.get(url).json()
        if not result["busy"]:
            break
    assert result["stages"]["baseline"]["status"] == "cancelled"
    assert case.is_dir() and study.is_dir()
    assert cht_workflow.read_case_config(study / "materials-snapshot.json")["Chip"]["power_W"] == 3
    snapshot = cht_workflow.read_case_config(study / "conditions.json")
    assert "optimization" not in snapshot
    bounds = cht_workflow.read_case_config(study / "config-snapshot.json")["optimization"]
    if percent is not None:
        assert snapshot["budget_percent"] == percent
        assert snapshot["design_parts_mm3"] == 40 and snapshot["budget_mm3"] == 5
        assert (bounds["v_min"], bounds["v_max"], bounds["v_min_mode"]) == (0.2, 1.0, "all")
        assert bounds["problem2"]["levels"] == [0.2, 1.0]
    else:
        assert snapshot["budget_mm3"] == 1 and "budget_percent" not in snapshot
        assert bounds["v_max"] == 0.6


def test_legacy_materials_import_only_previews_edits(client, tmp_path):
    case, _, _ = add_bound_case(tmp_path)
    config = case / "config.json"
    before = config.read_bytes()
    response = client.post(f"/api/cht-workflow/{case.name}/materials/import")
    assert response.status_code == 200, response.text
    parts = response.json()["parts"]
    assert parts["1"]["power_W"] == 1
    assert parts["2"]["material"]["k_Cu"] == 390
    assert parts["3"]["role"] == "fluid"
    assert config.read_bytes() == before


def test_optimisation_reads_frozen_materials_after_step_edit(client, tmp_path, monkeypatch):
    case, study, settings = add_bound_case(tmp_path)
    saved = cht_workflow.read_case_config(case / "config.json")
    atomic_json(study / "config-snapshot.json", saved)
    atomic_json(study / "conditions.json", settings)
    atomic_json(study / "materials-snapshot.json", {"Chip": {"power_W": 3}})
    atomic_json(study / "stages.json", {"baseline": {"status": "done", "result": {"accepted": True}}})
    saved["cad"]["parts"]["1"]["power_W"] = 5
    atomic_json(case / "config.json", saved)
    called = Event()

    def worker(case, study, stage, state, settings, raw, completed, cancel, progress):
        assert state["materials"]["Chip"]["power_W"] == 3
        assert raw["cad"]["parts"]["1"]["power_W"] == 3
        called.set()
        return {"accepted": True}

    monkeypatch.setattr(cht_workflow, "calculate", worker)
    url = f"/api/cht-workflow/{case.name}"
    assert client.post(url + "/start/problem1").status_code == 202
    assert called.wait(4)
    for _ in range(100):
        state = client.get(url).json()
        if not state["busy"]:
            break
    assert state["stages"]["problem1"]["status"] == "done"


def test_rejected_cfd_baseline_cannot_feed_optimisation(client, tmp_path):
    case, study, _ = add_bound_case(tmp_path)
    atomic_json(study / "stages.json", {"baseline": {"status": "unverified", "result": {"accepted": False}}})
    url = f"/api/cht-workflow/{case.name}"
    assert client.post(url + "/start/problem2").status_code == 409
    assert client.get(url).json()["stages"]["baseline"]["status"] == "unverified"
    assert client.post(url + "/cancel").status_code == 409
    assert server.cht_workflow.active is None


def test_older_study_exposes_mother_volumes_and_accepted_loading(client, tmp_path):
    case, study, _ = add_bound_case(tmp_path)
    binding = cht_workflow.read_case_config(study / "binding.json")
    points = np.array([[0, 0, 0], [2, 0, 0], [0, 3, 0], [0, 0, 4]])
    np.savez(study / "mother.npz", points_mm=np.vstack([points, points * 2 + 10]),
             tetrahedra=[[0, 1, 2, 3], [4, 6, 5, 7]], entity=[1, 2])
    atomic_json(study / "binding.json", {**binding, "mother_sha256": digest(study / "mother.npz")})
    atomic_json(case / "config.json", {"optimization": {"v_max": 0.4}})
    url = f"/api/cht-workflow/{case.name}"
    state = client.get(url).json()
    assert state["binding"]["solid_volumes_mm3"] == pytest.approx({"Chip": 4, "Lid": 32})
    assert state["v_max"] == 0.4

    atomic_json(study / "config-snapshot.json", {"optimization": {"v_min": 0.2, "v_max": 0.6, "v_min_mode": "all"}})
    atomic_json(study / "stages.json", {"baseline": {"status": "done"}})
    state = client.get(url).json()
    assert (state["v_min"], state["v_max"], state["v_min_mode"]) == (0.2, 0.6, "all")
    assert state["levels"] == [0.2, 0.4, 0.6]


def test_changed_step_bytes_invalidate_the_mesh_binding(client, tmp_path):
    case, _, settings = add_bound_case(tmp_path)
    (case / "source.step").write_text("ISO-10303-21; changed")
    response = client.post(f"/api/cht-workflow/{case.name}/start/baseline", json=settings)
    assert response.status_code == 409
    assert "STEP source changed" in response.json()["detail"]


def test_cht_baseline_freezes_separate_composite_and_insert_limits(client, tmp_path):
    case, study, _ = add_bound_case(tmp_path)
    local = cht_workflow.DiamondOptimization.model_validate({
        "v_min": 0., "v_min_mode": "filled", "composite_v_max": .62, "allow_pure_diamond": True,
        "quantize_levels": [0., .25, 1.]})
    raw = cht_workflow.baseline_config(cht_workflow.read_case_config(case / "config.json"), local)
    atomic_json(study / "config-snapshot.json", raw)
    atomic_json(study / "stages.json", {"baseline": {"status": "done"}})
    response = client.get(f"/api/cht-workflow/{case.name}")
    assert response.status_code == 200, response.text
    state = response.json()
    assert (state["v_max"], state["composite_v_max"], state["allow_pure_diamond"]) == (1., .62, True)
    assert state["levels"] == [0., .31, .62, 1.]
    assert state["quantize_levels"] == [0., .25, 1.]
