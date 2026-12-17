"""Study review and recoverable removal in a temporary project with a fake OS boundary."""

import json

import pytest

from gui import system_trash
from gui.cases import atomic_json
from gui.projects import ProjectStore

from . import test_gui_server
from .test_system_trash import returned

client = test_gui_server.client
BASE = "/api/analyzer/"
TRASH = "/api/trash/"
ID = "0011223344dd"


def create(root, name=ID, accepted=False):
    case = root / "cases/coarse"
    study = case / "cht-workflow" / name
    baseline = study / "baseline"
    baseline.mkdir(parents=True)
    audit = {
        "iteration": 800,
        "iteration_limit": 800,
        "peak_K": 398.4,
        "accepted": accepted,
        "checks": {"steady_peaks": accepted, "mass_balance": True},
        "peak_drift_K": {"body16": 0.1477},
        "window": [760, 800],
        "stop_reason": "iteration_limit",
    }
    atomic_json(baseline / "audit.json", audit)
    atomic_json(baseline / "input-snapshot.json", {"conditions": {"peak_tolerance_K": 0.1}})
    atomic_json(
        study / "stages.json", {"baseline": {"status": "done" if accepted else "unverified", "result": audit}}
    )
    return study


def record(client, name=ID):
    return next(r for r in client.get(BASE + "sources").json() if r.get("study") == name)


def review(client, status=200):
    selection = {"kind": "study", "target": record(client)["studyKey"]}
    response = client.post(TRASH + "preview", json=selection)
    assert response.status_code == status, response.text
    return {**selection, "token": response.json().get("token")}, response.json()


def test_diagnostics_visibility_and_changed_study(client, tmp_path):
    study = create(tmp_path)
    row = record(client)
    endpoint = BASE + "study/" + row["studyKey"]
    data = client.get(endpoint + "/diagnostics").json()["reports"][0]
    assert data["stop"] == "iteration_limit" and data["limit"] == 800 and data["tolerance"] == 0.1
    assert data["drifts"][0]["value"] == 0.1477 and not data["checks"]["steady_peaks"]
    original = (study / "baseline/audit.json").read_bytes()
    url = endpoint + "/visibility"
    assert (
        client.put(url, json={"hidden": True}, headers={"Origin": "https://example.org"}).status_code == 403
    )
    for hidden in (True, False, True):
        assert client.put(url, json={"hidden": hidden}).status_code == 200
        assert record(client)["studyHidden"] is hidden
        assert (study / "baseline/audit.json").read_bytes() == original
    audit = json.loads(original)
    atomic_json(study / "baseline/audit.json", {**audit, "accepted": True})
    assert not record(client)["studyHidden"]
    assert client.put(url, json={"hidden": False}).status_code == 409
    review(client, 409)


def test_recover_only_reviewed_study(client, tmp_path):
    store = ProjectStore(tmp_path)
    store.assign("coarse", store.create("Sample cooling plate")["id"])
    study = create(tmp_path)
    kept = create(tmp_path, "0011223344ee", True)
    before = (kept / "baseline/audit.json").read_bytes()
    current = study.parent / "current.json"
    prep = study.parent / "shared-preparation.json"
    atomic_json(current, {"id": ID})
    atomic_json(prep, {"id": ID, "status": "done"})
    body, plan = review(client)
    assert len(plan["items"]) == 3 and study.exists()
    assert client.post(TRASH + "move", json={**body, "token": "fake"}).status_code == 409
    response = client.post(TRASH + "move", json=body)
    assert response.status_code == 200, response.text
    assert not study.exists() and not current.exists() and not prep.exists()
    assert (kept / "baseline/audit.json").read_bytes() == before
    assert store.owner("coarse") and record(client, kept.name)["studyProtected"]
    _, restore = returned(client, tmp_path, response.json())
    atomic_json(current, {"id": kept.name})
    assert client.post(TRASH + "restore", json=restore).status_code == 409
    assert json.loads(current.read_text())["id"] == kept.name
    current.unlink()
    assert client.post(TRASH + "restore", json=restore).status_code == 200
    assert record(client)["study"] == ID and current.exists() and prep.exists()
    assert client.post(TRASH + "move", json=body).status_code == 409


@pytest.mark.parametrize(
    "path",
    [
        "mechanics/m/analysis.json",
        "results/opt/summary_problem1.json",
        "cht-workflow/111111111111/derived.json",
        "cht-checkpoint-drafts/s.json",
    ],
)
def test_linked_study_refused(client, tmp_path, path):
    study = create(tmp_path)
    body, _ = review(client)
    file = study.parents[1] / path
    file.parent.mkdir(parents=True)
    atomic_json(file, {"baseline": ID})
    assert client.post(TRASH + "move", json=body).status_code == 409
    assert study.exists()


def test_stale_link_busy_and_rollback(client, tmp_path, monkeypatch):
    from gui import server

    study = create(tmp_path)
    body, _ = review(client)
    (study / "new").write_bytes(b"new")
    assert client.post(TRASH + "move", json=body).status_code == 409
    (study / "unsafe").symlink_to(tmp_path)
    review(client, 409)
    (study / "unsafe").unlink()
    with monkeypatch.context() as m:
        m.setattr(server.cht_workflow, "busy", lambda folder: True)
        review(client, 409)

    def fail(_):
        system_trash.reject("Mock failure")

    monkeypatch.setattr(system_trash, "native_move", fail)
    body, _ = review(client)
    assert client.post(TRASH + "move", json=body).status_code == 409
    assert (study / "new").read_bytes() == b"new"
    assert not (tmp_path / "workspace/trash-pending.json").exists()


def test_expired_review_and_protected_current(client, tmp_path, monkeypatch):
    from gui import trash

    study = create(tmp_path)
    other = create(tmp_path, "0011223344ee", True)
    current = study.parent / "current.json"
    atomic_json(current, {"id": other.name})
    body, plan = review(client)
    assert len(plan["items"]) == 1
    now = trash.time.monotonic()
    with monkeypatch.context() as m:
        m.setattr(trash.time, "monotonic", lambda: now + 301)
        assert client.post(TRASH + "move", json=body).status_code == 409
    assert study.exists()
    fresh, _ = review(client)
    assert client.post(TRASH + "move", json=fresh).status_code == 200
    assert json.loads(current.read_text())["id"] == other.name
    assert other.exists()


def test_unlisted_audit_and_nonterminal_stage(client, tmp_path):
    study = create(tmp_path)
    extra = study / "baseline-archive" / "audit.json"
    extra.parent.mkdir()
    atomic_json(extra, {"accepted": True})
    review(client, 409)
    extra.unlink()
    stages = study / "stages.json"
    data = json.loads(stages.read_text())
    data["baseline"]["status"] = "running"
    atomic_json(stages, data)
    review(client, 409)
