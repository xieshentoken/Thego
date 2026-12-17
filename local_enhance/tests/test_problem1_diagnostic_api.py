"""Study and Runs entries open archived diagnostic fields without a solver."""
import json
from threading import Event

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gui import server
from gui.cases import atomic_json
from optimizer.cht import optimization
from optimizer.cht.binding import digest
from optimizer.mma_driver import InfeasibleProblem

from .test_cht_problem1_diagnostic import study_data  # noqa: F401
from .test_cht_workflow import add_bound_case
from .test_gui_server import client  # noqa: F401


def saved_diagnostic(tmp_path, *, status="precheck_unmet", candidate=False):
    case, study, settings = add_bound_case(tmp_path)
    mesh = study / "mother.npz"
    np.savez(mesh, points_mm=np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1]]),
             tetrahedra=np.array([[0, 1, 2, 3], [1, 2, 3, 4]]), entity=np.array([1, 2]))
    binding = json.loads((study / "binding.json").read_text())
    binding["mother_sha256"] = digest(mesh)
    atomic_json(study / "binding.json", binding)
    atomic_json(study / "conditions.json", settings)
    archive = study / "problem1-diagnostic"
    workspace = archive / ("1" * 32)
    workspace.mkdir(parents=True)
    config = json.loads((case / "config.json").read_text())
    atomic_json(workspace / "config.json", config)
    views = []
    cases = [("copper", 430.0, 0.0), ("uniform", 416.5, 0.6)]
    if candidate:
        cases.append(("candidate", 407.0, 0.25))
    for key, peak, fraction in cases:
        np.savez(workspace / f"{key}.npz", T=np.array([peak - 1, peak - 2]), vd=np.array([0., fraction]))
        views.append(dict(key=key, label=key, source="Thego FEM", peak_K=peak, kind="fem", fraction=fraction))
    peak = 409.0 if candidate else 416.5
    manifest = {"version": 1, "case": case.name, "study": study.name, "status": status,
                "reason": "The best uniform reference exceeds the temperature limit." if not candidate else "Iteration cap reached.",
                "temperature_limit_K": 400.0, "peak_K": peak, "over_limit_K": peak - 400.,
                "baseline_iteration": 42, "generation": workspace.name, "mother_sha256": digest(mesh),
                "views": views}
    atomic_json(archive / "manifest.json", manifest)
    atomic_json(study / "stages.json", {"problem1": {"status": "error", "error": manifest["reason"]}})
    return case, study, workspace, manifest


def test_precheck_diagnosis_opens_both_reference_fields_and_does_not_unlock_verification(client, tmp_path):
    case, study, _, manifest = saved_diagnostic(tmp_path)
    workflow = f"/api/cht-workflow/{case.name}"
    url = f"/api/cht-diagnostics/{case.name}/{study.name}"
    response = client.get(url)
    assert response.status_code == 200
    assert response.json() == manifest
    assert client.get(workflow).json()["problem1_diagnostic"] == manifest
    [entry] = client.get("/api/runs").json()
    assert (entry["kind"], entry["study"], entry["ok"]) == ("problem1-diagnostic", study.name, False)
    assert entry["T_max"] == 416.5
    for key, peak, fractions in [("copper", 430., [0., 0.]), ("uniform", 416.5, [0., 0.6])]:
        opened = client.post(url + "/open", json={"variant": key})
        assert opened.status_code == 200, opened.text
        jid = opened.json()["job"]
        assert client.get(f"/api/jobs/{jid}/grid").json()["kind"] == "tetra"
        state = client.get(f"/api/jobs/{jid}/state").json()
        assert state["summary"]["diagnostic_view"]["peak_K"] == peak
        assert not state["engineering_export_formats"] and not state["island_impact_available"]
        fields = client.get(f"/api/jobs/{jid}/fields").json()["fields"]
        assert fields == {"T": [peak - 1, peak - 2], "vd_phys": fractions}
    assert client.post(workflow + "/start/verify-problem1").status_code == 409
    assert not (case / "results").exists()


def test_final_unmet_candidate_has_its_own_field_and_rejects_a_changed_mesh(client, tmp_path):
    case, study, _, _ = saved_diagnostic(tmp_path, status="final_unmet", candidate=True)
    url = f"/api/cht-diagnostics/{case.name}/{study.name}/open"
    denied = client.post(url, json={"variant": "candidate"}, headers={"origin": "https://elsewhere.test"})
    assert denied.status_code == 403
    result = client.post(url, json={"variant": "candidate"})
    assert result.status_code == 200, result.text
    job = result.json()["job"]
    assert client.get(f"/api/jobs/{job}/fields").json()["fields"] == {"T": [406., 405.], "vd_phys": [0., 0.25]}
    (study / "mother.npz").write_bytes(b"replacement")
    assert client.post(url, json={"variant": "candidate"}).status_code == 409


def test_api_opens_the_fields_written_by_a_real_fem_precheck(study_data, tmp_path, monkeypatch):
    case, study, binding, settings, raw, baseline, copper, uniform = study_data
    settings["temperature_limit_K"] = uniform.T_max - 10.
    with pytest.raises(InfeasibleProblem):
        optimization.run_optimization(
            case, study, binding, settings, raw, "problem1", baseline, Event(), lambda _: None,
        )
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.setattr(server, "JOBS", {})
    api = TestClient(server.app, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"})
    url = f"/api/cht-diagnostics/{case.name}/{study.name}"
    value = api.get(url)
    assert value.status_code == 200, value.text
    assert value.json()["over_limit_K"] == pytest.approx(10.)
    for key, reference in (("copper", copper), ("uniform", uniform)):
        opened = api.post(url + "/open", json={"variant": key})
        assert opened.status_code == 200, opened.text
        fields = api.get(f"/api/jobs/{opened.json()['job']}/fields").json()["fields"]
        np.testing.assert_allclose(fields["T"], reference.fields["T"], rtol=0, atol=.00051)
        np.testing.assert_allclose(fields["vd_phys"], reference.fields["vd_phys"], rtol=0, atol=1e-10)
