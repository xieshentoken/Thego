"""Baseline reuse must not mutate or silently change an existing study."""
import json

import numpy as np
import pytest

from gui import cht_derivation
from gui.cases import atomic_json
from gui.recipe_results import related_design
from optimizer.cht.binding import digest
from optimizer.config import load_config
from .test_cht_workflow import add_bound_case
from .test_gui_server import client  # noqa: F401


def read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def baseline(client, tmp_path):
    case, study, settings = add_bound_case(tmp_path)
    bound = read(study/"binding.json")
    for name in ("strict.tar.gz", "mother.msh.gz", "wall-geometry.npz"):
        (study/name).write_bytes(name.encode())
    np.savez(study/"mother.npz", points_mm=np.eye(3))
    bound.update(mesh_sha256=digest(study/"strict.tar.gz"), mother_sha256=digest(study/"mother.msh.gz"))
    atomic_json(study/"binding.json", bound)
    atomic_json(study/"materials-snapshot.json", bound["materials"])
    atomic_json(study/"conditions.json", settings)
    atomic_json(study/"config-snapshot.json", load_config(case/"config.json").raw)
    wall = study/"baseline"
    wall.mkdir()
    atomic_json(wall/"input-snapshot.json", dict(conditions=settings, materials=bound["materials"],
                                                mesh_sha256=bound["mesh_sha256"]))
    audit = dict(accepted=True, iteration=212, peak_K=350, checks={"energy":True}, mesh_sha256=bound["mesh_sha256"])
    atomic_json(wall/"audit.json", audit)
    atomic_json(study/"stages.json", {"baseline":{"status":"done","result":audit}, "problem1":{"status":"done"}})
    np.savez(wall/"frozen-wall.npz", wall_faces=[[0,1,2]], areas=[1.], h=[20.], tref=[300.])
    (wall/"wet-wall.csv").write_text("x,y,z,h,Tref\n0,0,0,20,300\n")
    body = dict(current=study.name, source=study.name, budget_percent=12.5,
                optimization=dict(v_min=0., v_max=.8, composite_v_max=.8, allow_pure_diamond=False,
                                  v_min_mode="filled", problem2={"levels":[0,.4,.8]}, quantize_levels=[0,.4,.8]))
    return study, "/api/cht-workflow/"+case.name, body


def test_reuse_budget_and_switch(client, baseline):
    study, url, body = baseline
    before = {p:digest(p) for p in study.rglob("*") if p.is_file()}
    for cap in (.5, .8):
        body["optimization"].update(v_max=cap, composite_v_max=cap, problem2={"levels":[0,cap]}, quantize_levels=[0,cap])
        r = client.post(url+"/derive", json=body)
        assert r.status_code == 201, r.text
        branch = study.parent/r.json()["id"]
        assert branch != study and not r.json()["can_verify"]
        assert list(read(branch/"stages.json")) == ["baseline"]
        assert digest(branch/"baseline/audit.json") == digest(study/"baseline/audit.json")
        initial = read(branch/"baseline/input-snapshot.json")
        verified = dict(initial, conditions=read(branch/"conditions.json"))
        assert cht_derivation.same_thermal_inputs(branch, initial, verified)
        assert not cht_derivation.same_thermal_inputs(branch, initial, dict(verified, materials={}))
        assert not cht_derivation.same_thermal_inputs(study, initial, verified)
        assert client.post(url+"/start/problem2?expected="+study.name).status_code == 409
        assert client.post(url+"/start/baseline").status_code == 409
        assert read(branch/"conditions.json")["budget_mm3"] == 5
        opt = read(branch/"config-snapshot.json")["optimization"]
        assert opt["composite_v_max"] == cap and opt["problem2"]["V_budget"] == {"design_percent":12.5}
        assert client.post(url+"/derive", json=body).status_code == 409
        assert client.post(url+"/select", json={"source":study.name,"current":branch.name}).status_code == 200
        (branch/"baseline/wet-wall.csv").write_text("changed")
        assert client.post(url+"/select", json={"source":branch.name,"current":study.name}).status_code == 422
    assert before == {p:digest(p) for p in study.rglob("*") if p.is_file()}


@pytest.mark.parametrize("invalid", ["test", "wall", "mesh", "budget", "publish", "settings"])
def test_reuse_fails_closed(client, baseline, invalid, monkeypatch):
    study, url, body = baseline
    if invalid == "test":
        stages = read(study/"stages.json")
        audit = stages["baseline"]["result"]
        audit["accepted_for_test"] = True
        atomic_json(study/"stages.json", stages)
        atomic_json(study/"baseline/audit.json", audit)
    elif invalid == "wall":
        (study/"baseline/wet-wall.csv").write_text("x,y,z,h,Tref\n0,0,0,21,300\n")
    elif invalid == "mesh":
        (study/"strict.tar.gz").write_bytes(b"other")
    elif invalid == "budget":
        body["budget_percent"] = 0
    elif invalid == "settings":
        atomic_json(study/"conditions.json", {**read(study/"conditions.json"),"ambient_K":310})
    else:
        def fail(path, data):
            if path.name == "current.json":
                raise OSError("test current pointer failure")
            atomic_json(path, data)
        monkeypatch.setattr(cht_derivation, "atomic_json", fail)
    response = client.post(url+"/derive", json=body)
    assert response.status_code == 422, response.text
    if invalid == "publish":
        assert "pointer failure" in response.text
    assert read(study.parent/"current.json")["id"] == study.name
    assert set(study.parent.iterdir()) == {study, study.parent/"current.json"}


@pytest.mark.parametrize("mode,key", [("problem1","K_j"), ("problem2","V_budget_mm3")])
def test_same_baseline_and_constraint_only(mode, key):
    context = dict(id="abcd", audit="checksum")
    transfer = dict(study_id="abcd", CFD_peak_K=350, CFD_iteration=212)
    original = dict(mode=mode, baseline_transfer=transfer, verified_final={key:10})
    child = dict(original, baseline_transfer=dict(transfer, study_id="new", baseline_study_id="abcd"))
    assert related_design(child, original, context)
    assert not related_design(dict(child, verified_final={key:11}), original, context)
    child["baseline_transfer"]["baseline_audit_sha256"] = "different"
    assert not related_design(child, original, context)
