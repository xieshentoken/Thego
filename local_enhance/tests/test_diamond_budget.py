import json

import numpy as np
import pytest

from optimizer.cad_mesh import CadMesh
from optimizer.cht.binding import solid_volumes_mm3
from optimizer.cht.workflow import freeze_study_budget
from optimizer.config import ConfigError, load_config
from optimizer.diamond_budget import design_parts_mm3, percentage_budget, resolve_percentage


def test_clipped_mesh_capacity_and_reference_use_different_volumes(tmp_path):
    metadata = {"solids": [{"id": 1, "volume_mm3": 2}, {"id": 2, "volume_mm3": 4},
                            {"id": 3, "volume_mm3": 100}]}
    (tmp_path / "step.json").write_text(json.dumps(metadata))
    cfg = load_config(None, {"cad": {"parts": {"1": {"role": "heatsink", "design_z_max_mm": 1},
                                              "2": {"role": "heatsink"}, "3": {"role": "fluid"}}}})
    cfg.path = tmp_path / "config.json"
    whole = design_parts_mm3(cfg)
    assert whole == 6
    mesh = CadMesh(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 2]]),
                   np.array([[0, 1, 2, 3], [1, 2, 3, 4], [0, 1, 2, 4]]), np.array([1, 1, 2]))
    tags = {"Plate": 1, "Lid": 2, "Water": 3}
    volumes = solid_volumes_mm3(mesh, tags, ["Plate", "Lid"], (("Plate", 1),))
    assert volumes == pytest.approx({"Plate": 1/6, "Lid": 1/3})
    settings = {"budget_percent": 10, "design": ["Plate", "Lid"], "budget_mm3": None}
    snapshot = freeze_study_budget(settings, metadata, {"tags": tags, "solids": ["Plate", "Lid"]})
    assert snapshot["design_parts_mm3"] == whole
    assert snapshot["budget_mm3"] == pytest.approx(0.6)
    assert settings["budget_mm3"] is None


def test_budget_snapshot_round_trip_and_legacy_override():
    spec = percentage_budget(10, 200)
    cfg = load_config(None, {"optimization": {"problem2": {"V_budget": spec}}})
    assert cfg.opt["problem2"]["V_budget"] == spec
    assert resolve_percentage(spec, 200) == 20
    with pytest.raises(ConfigError, match="frozen diamond budget"):
        resolve_percentage(spec, 300)
    legacy = load_config(None, {"optimization": {"problem2": {"V_budget": {"fraction_of_max": .25}}}})
    assert legacy.opt["problem2"]["V_budget"] == {"fraction_of_max": .25}


@pytest.mark.parametrize("percent", [0, -1, 100.1, float("nan")])
def test_invalid_percentage_is_rejected(percent):
    with pytest.raises(ConfigError, match="Diamond budget"):
        load_config(None, {"optimization": {"problem2": {"V_budget": {"design_percent": percent}}}})


def test_new_process_limits_do_not_scale_the_design_budget():
    cfg = load_config()
    spec = cfg.opt["problem2"]["V_budget"]
    assert spec == {"design_percent": 20.0}
    for cap in (0.5, 0.8):
        updated = load_config(None, {"optimization": {"composite_v_max": cap, "allow_pure_diamond": False,
                              "problem2": {"V_budget": spec, "levels": [0, cap]}}})
        assert resolve_percentage(updated.opt["problem2"]["V_budget"], 500) == 100
        assert updated.composite_v_max == cap
