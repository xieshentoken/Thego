import pytest
import json
from pydantic import ValidationError

from gui.cht_workflow import Conditions
from optimizer.cht import shared_setup
from optimizer.cht.drift_review import decision, reviewed


def test_drift_review_requires_unchanged_audit_and_inputs(tmp_path):
    audit = dict(iteration=800, stop_reason="iteration_limit", accepted=False, peak_drift_K={"body2": .14},
                 checks=dict(steady_peaks=False, steady_pressure=True, mass_balance=True,
                             residuals=True, energy_balance=True))
    (tmp_path/"baseline").mkdir()
    (tmp_path/"baseline/audit.json").write_text(json.dumps(audit))
    for f in ("baseline/frozen-wall.npz", "baseline/input-snapshot.json", "binding.json",
              "conditions.json", "config-snapshot.json", "materials-snapshot.json"):
        (tmp_path/f).write_text("test")
    assert reviewed(tmp_path, audit) is None
    with pytest.raises(ValueError):
        decision(tmp_path, {**audit, "checks": {**audit["checks"], "residuals": False}})
    record = decision(tmp_path, audit)
    (tmp_path/"drift-review.json").write_text(json.dumps(record))
    assert reviewed(tmp_path, audit) == record
    assert not json.loads((tmp_path/"baseline/audit.json").read_text())["accepted"]
    (tmp_path/"conditions.json").write_text("modified")
    with pytest.raises(ValueError, match="changed"):
        reviewed(tmp_path, audit)


def test_conditions_preserve_legacy_snapshot():
    cfg = dict(ambient_K=298.15, gravity=(0, 0, 0), radiation=False, design=["body2"],
               monitors=["body6"], iterations=800, replay_tolerance_K=5,
               peak_tolerance_K=.1, energy_tolerance=.025)
    assert "source_h_relaxation" not in Conditions(**cfg).snapshot_inputs()
    assert Conditions(**cfg, source_h_relaxation=.98).snapshot_inputs()["source_h_relaxation"] == .98
    limited = Conditions(**cfg, source_h_relaxation=.55, relaxed_sources=["body6"]).snapshot_inputs()
    assert limited["relaxed_sources"] == ["body6"] and limited["monitors"] == ["body6"]
    for value in (0, -1, 1.01, float("nan"), True):
        with pytest.raises(ValidationError):
            Conditions(**cfg, source_h_relaxation=value)


@pytest.mark.parametrize("power, factor, expected", [(0, .98, 1.0), (22.5, .98, .98), (400, 1., 1.)])
def test_relaxation_only_affects_sources(tmp_path, monkeypatch, power, factor, expected):
    monkeypatch.setattr(shared_setup, "patches", lambda _: {})
    spec = dict(power_W=power, k=[12.] * 3, rho=2350.)
    shared_setup.set_solid(tmp_path, "body16", spec, 298.15, 4181, source_h_relaxation=factor)
    assert f"h {expected};" in (tmp_path/"system/body16/fvSolution").read_text()
    if power:
        assert f"explicit {power};" in (tmp_path/"constant/body16/fvOptions").read_text()
