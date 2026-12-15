import json
import math

import pytest

from optimizer.energy import ledger, reconciles, total
from .test_gui_server import client  # noqa: F401


def test_signed_power_missing_fields_and_separate_boundaries():
    row = ledger("model", 0, 0, {"air": -2, "radiation": 2}, boundary_W=0,
                 boundaries={"outlet": 0}, sources={"missing": math.nan, "invalid": True})
    assert row["terms_W"] == {"air": -2, "radiation": 2}
    assert reconciles(row["terms_W"], 0)
    assert total(row["sources_W"]) is None
    assert total({}) is None
    assert not reconciles({"air": 3}, 5)
    json.dumps(row, allow_nan=False)



@pytest.mark.parametrize("fem", [False, True])
@pytest.mark.parametrize("radiation", [False, True])
def test_steady_face_balance(fem, radiation):
    import numpy as np

    from optimizer.fv_backend import FVBackend
    from .cad_fixtures import cad_backend
    from .conftest import coarse_cfg

    spec = {"exterior": {"radiation": radiation}}
    b = cad_backend(spec)[0] if fem else FVBackend(coarse_cfg(**spec))
    ev = b.evaluate(np.full(b.n_design, 0.2), need_grad=False, apply_filter=False)
    # The report must belong to the selected solution, even after a different solve.
    b.evaluate(np.full(b.n_design, 0.4), need_grad=False, apply_filter=False)
    row = b.energy_ledger(ev)
    assert row["input_W"] == pytest.approx(6 if fem else 10)
    assert sum(row["terms_W"].values()) == pytest.approx(row["input_W"], abs=1e-7)
    assert sum(part["net"] for part in row["regions_W"].values()) == pytest.approx(row["solid_W"])
    assert ("radiation" in row["terms_W"]) is radiation
    if radiation:
        assert 0 < row["terms_W"]["radiation"] < row["input_W"]


@pytest.mark.parametrize("fem", [False, True])
def test_pulse_energy_integration_and_saved_trace(fem):
    import numpy as np

    from gui.energy import _design_result
    from optimizer.fv_backend import FVBackend
    from .cad_fixtures import cad_backend
    from .conftest import coarse_cfg

    spec = {"analysis": {"type": "transient", "time_steps": [.02, .05, .10, .20], "t_end": .2, "dt": .05},
            "exterior": {"radiation": True},
            "power": {"waveform": {"type": "pulse", "t_on": 0., "t_off": .08, "peak_scale": 2, "base_scale": 0}}}
    b = cad_backend(spec)[0] if fem else FVBackend(coarse_cfg(**spec))
    ev = b.evaluate(np.full(b.n_design, .2), need_grad=False, apply_filter=False)
    report = b.energy_ledger(ev)
    row = _design_result({"thermal_energy": report}, {})
    assert not row["derived"] and row["trace"]["input_W"][-1] == 0
    assert row["energy_J"]["input"] == pytest.approx((6 if fem else 10) * 2 * .08)
    assert row["energy_J"]["storage"] == pytest.approx(ev.transient["energy_stored"])
    assert row["energy_J"]["solid"] == pytest.approx(ev.transient["energy_out"])
    trace = row["trace"]
    assert np.allclose(np.subtract(trace["input_W"], trace["solid_W"]), trace["storage_W"], atol=1e-7)
    assert np.allclose(np.sum(list(trace["terms_W"].values()), axis=0), trace["solid_W"])
    report["trace"]["t_s"][1] = report["trace"]["t_s"][0]
    assert _design_result({"thermal_energy": report}, {})["trace"] is None


def _study(folder):
    from pathlib import Path
    study = Path("cases/coarse/cht-workflow/0123456789ab")
    snap = {"mesh_sha256": "mesh", "materials": {"die": {"power_W": 3}, "driver": {"power_W": 3}},
            "conditions": {"radiation": True, "gravity": [0, 0, -9.81], "energy_tolerance": .025}}
    records = {}
    for i, stage in enumerate(("baseline", "verify-problem1", "verify-problem2")):
        path = folder / study / stage
        path.mkdir(parents=True)
        audit = {"iteration": i+10, "peak_K": 353-i, "mesh_sha256": "mesh", "input_power_W": 6,
                 "convection_W": 5-i, "radiation_W": 1+i, "solid_out_W": 6, "outer_convection_W": 5-i,
                 "outer_radiation_W": 1+i, "farfield_out_W": 6, "checks": {"energy_balance": True},
                 "accepted": True, "cooling_from_baseline_K": i}
        records[stage] = {"status": "done", "result": {"iteration": i+10}}
        (path / "audit.json").write_text(json.dumps(audit))
        (path / "input-snapshot.json").write_text(json.dumps(snap))
    (folder / study / "stages.json").write_text(json.dumps(records))
    return study


def test_checkpoint_authority_and_compatible_designs(client, tmp_path):
    study = _study(tmp_path)
    base = study / "baseline"
    params = {"path": str(base / "audit.json"), "iteration": 10}
    def read(**changes):
        return client.get("/api/runs/energy", params={**params, **changes})
    assert read(iteration=11).status_code == read(mtime=0).status_code == 409
    assert read(path="../audit.json").status_code == 404
    data = read().json()
    assert data["terms_W"] == {"natural-convection": 5, "radiation": 1}
    assert data["sources_W"] == {"die": 3, "driver": 3}
    assert len(data["comparison"]) == 3
    path = tmp_path / study / "verify-problem1/input-snapshot.json"
    s = json.loads(path.read_text())
    s["conditions"]["ambient_K"] = 333
    path.write_text(json.dumps(s))
    assert [r["stage"] for r in read().json()["comparison"]] == ["baseline","verify-problem2"]
    path = tmp_path / base / "audit.json"
    value = json.loads(path.read_text())
    value.update(accepted=False, accepted_for_test=True)
    path.write_text(json.dumps(value))
    assert read().json()["comparison"] == []
    assert read().json()["status"] == "test"


def test_liquid_does_not_double_count_and_missing_snapshot_is_not_inferred(client, tmp_path):
    base = tmp_path / _study(tmp_path) / "baseline"
    snap = base / "input-snapshot.json"
    s = json.loads(snap.read_text())
    s.update(operating={"mode":"liquid","inlet_K":300.}, conditions={"radiation":False})
    snap.write_text(json.dumps(s))
    audit = base / "audit.json"
    a = json.loads(audit.read_text())
    a.update(mass_flow_kg_s={"inlet": -.2, "outlet": .2}, outlet_K=301., convection_W=6., radiation_W=0.,
             boundary_heat_W=5.99, farfield_out_W=5.99, wet_wall={"wet": {"convection_W": 6., "radiation_W": 0.}})
    audit.write_text(json.dumps(a))
    params = {"path": str(audit.relative_to(tmp_path)), "iteration": 10}
    data = client.get("/api/runs/energy", params=params).json()
    assert data["terms_W"] == {"liquid": 6}
    assert data["boundaries_W"] == {"liquid-enthalpy": 5.99}
    assert data["regions_W"]["wet"]["net"] == 6
    snap.rename(base / "saved.json")
    snap.symlink_to("saved.json")
    data = client.get("/api/runs/energy", params=params).json()
    assert not data["sources_W"] and "liquid" not in data["terms_W"]


def test_old_totals_are_not_relabelled_as_individual_modes():
    from gui.energy import _design_result
    summary = {"baseline_transfer": {"study_id":"old"}, "verified_final": {"heat_removed_W":10.}}
    legacy = _design_result(summary, {})
    assert legacy["terms_W"] == {"effective": 10}
    assert legacy["input_W"] is None
    old = _design_result({"transient":{"t_s":[.1,.4],"energy_in_J":4,"energy_out_J":1,"energy_stored_J":3}}, {})
    assert old["solid_W"] == 2.5 and old["storage_W"] == 7.5 and "trace" not in old


def test_worker_and_historical_view_agree_without_rewriting(client, tmp_path):
    from .test_case_management import run_coarse_case
    job = run_coarse_case(client)
    row = client.get(f"/api/jobs/{job}/energy").json()
    assert row["solid_W"] == pytest.approx(10)
    [run] = client.get("/api/runs").json()
    path = tmp_path / run["path"]
    raw = path.read_bytes()
    loaded = client.post("/api/runs/open",json={"path":run["path"]}).json()["job"]
    assert client.get(f"/api/jobs/{loaded}/energy").json() == row
    assert path.read_bytes() == raw



def test_saved_step_power_overrides_and_legacy_split():
    from gui.energy import _design_result
    cfg = {"power": {"Q_chip": 900}, "cad": {"parts": {"2": {"role": "chip", "power_W": 3},
           "7": {"role": "fixed", "power_W": 1}}}}
    record = {"verified_final": {"convection_W": 3, "radiation_W": 1, "heat_removed_W": 4}}
    result = _design_result(record, cfg)
    assert result["input_W"] == 4 and result["sources_W"] == {"Part 2": 3, "Part 7": 1}
    assert result["terms_W"] == {"convection": 3, "radiation": 1}
    assert _design_result({}, cfg)["solid_W"] is None
    assert _design_result({}, {})["input_W"] is None


def test_design_link_rejects_a_replaced_stage(client, tmp_path):
    from types import SimpleNamespace
    from gui.energy import design_energy
    study = _study(tmp_path)
    case = tmp_path / "cases/coarse"
    stage_file = tmp_path / study / "stages.json"
    stages = json.loads(stage_file.read_text())
    spec = {"T_max": 340, "V_dia_mm3": 3}
    stages["problem2"] = {"status": "done", "result": {**spec, "accepted": True,
                         "summary": "results/test/summary_problem2.json"}}
    stage_file.write_text(json.dumps(stages))
    job = SimpleNamespace(cfg=SimpleNamespace(path=case / "config.json", raw={"power": {"Q_chip": 6}}),
                          mode="problem2", status="done", out_dir=case / "results/test", saved_settings=True,
                          summary={"verified_final": spec, "baseline_transfer": {"study_id": study.name,
                                   "CFD_iteration": 10, "CFD_peak_K": 353}})
    assert design_energy(tmp_path, job)["verification"]["iteration"] == 12
    spec["T_max"] += 1
    assert "verification" not in design_energy(tmp_path, job)

