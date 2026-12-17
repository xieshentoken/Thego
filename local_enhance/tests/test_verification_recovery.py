"""Tests for the isolated Colab recovery page."""
from fastapi.testclient import TestClient
import pytest
from gui import verification_recovery as recovery


def test_save_checks_remote_identity_and_convergence(tmp_path, monkeypatch):
    identity = {"mode": "problem1", "study": "a"*12}
    job = dict(config={}, state="running", identity=identity, boot="known",
               request={"input": {"sha256": "input"}}, parents={"baseline": {"iteration": 222}})
    monkeypatch.setattr(recovery, "verified_job", lambda *_: (job, "verify-problem1"))
    checks = []
    remote = {"identity": identity, "input": "different", "state": "running",
              "stage": "verify-problem1", "iteration": 370}

    class Transport:
        def download(self, name, path):
            recovery.atomic_json(path, dict(identity=identity, boot="known") if name == "owner.json" else remote)

        def upload(self, path, name):
            checks.append(name)

    monkeypatch.setattr(recovery, "ColabTransport", lambda *_: Transport())
    with pytest.raises(ValueError, match="matching live"):
        recovery.save_checkpoint(tmp_path, tmp_path, {})
    remote["input"] = "input"
    def refuse(*args):
        raise ValueError("Unsteady")
    monkeypatch.setattr(recovery, "diagnostic_window", refuse)
    with pytest.raises(ValueError, match="Unsteady"):
        recovery.save_checkpoint(tmp_path, tmp_path, {})
    assert not checks
    monkeypatch.setattr(recovery, "diagnostic_window", lambda *_: 380)
    recovery.save_checkpoint(tmp_path, tmp_path, {})
    with pytest.raises(ValueError, match="already requested"):
        recovery.save_checkpoint(tmp_path, tmp_path, {})
    assert checks == ["work/case/cht-workflow/aaaaaaaaaaaa/verify-problem1/thego-steady-stop"]


def test_local_page_rejects_cross_site_request(tmp_path):
    name = "b"*32
    (tmp_path / ".colab-state" / name).mkdir(parents=True)
    client = TestClient(recovery.create_app(tmp_path.resolve(), name, 18768), base_url="http://127.0.0.1:18768")
    assert "Save checkpoint and stop" in client.get("/").text
    assert client.post("/save", headers={"origin": "http://other", "x-thego-job": name}).status_code == 403
    assert client.post("/audit", headers={"origin": "http://127.0.0.1:18768"}).status_code == 403


def test_recovery_transfer_is_bound_to_original_input_and_stage():
    from gui.verification_return import validate_return, audit_script
    from types import SimpleNamespace
    job = dict(identity={"job": "b"*32}, request={"input": {"sha256": "original"}}, boot="known")
    stage = "verify-problem1"
    status = dict(identity=job["identity"], stage=stage, input="original", state="done", ready={stage: {"parts": []}})
    assert validate_return(status, job, stage) == status["ready"][stage]
    for change in ({"input": "replaced"}, {"stage": "verify-problem2"}, {"identity": {}},
                   {"ready": {"baseline": {}}}, {"state": "running"}):
        with pytest.raises(ValueError):
            validate_return({**status, **change}, job, stage)
    script = audit_script(SimpleNamespace(remote="content/test", python=None), job, "a"*64, "b"*64)
    compile(script, "<checkpoint-review>", "exec")


def test_reaudit_never_starts_on_a_live_solution(tmp_path):
    from optimizer.colab_reaudit import audit
    identity = {"scope": "shared-verify", "mode": "problem1"}
    recovery.atomic_json(tmp_path / "status.json", {"state": "running"})
    with pytest.raises(ValueError, match="stopped verification"):
        audit(tmp_path, {"identity": identity}, lambda *_: None)
