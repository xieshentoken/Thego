import numpy as np
import pytest

from gui.analyzer.transitions import design_path, mapped, read_design
from gui.cht_workflow import DiamondOptimization, baseline_config, diamond_controls


def test_face_jump_and_boundary_separation():
    points = np.array([[0, 0, 0], [0, 0, 1], [0, 1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, -1]], float)
    cells = np.array([[0, 1, 2, 3], [0, 2, 1, 4], [0, 3, 2, 5]])
    card = {
        "rows": [{"fraction": 0, "E_GPa": 100, "cte_ppm": 15}, {"fraction": 0.8, "E_GPa": 500, "cte_ppm": 2}]
    }
    result = mapped(
        points,
        cells,
        points[cells].mean(1),
        np.ones(3),
        np.array([0.8, 0.4, 0.0]),
        np.array([0, 1, -1]),
        np.array([0, 0, 0]),
        20,
        card,
    )
    np.testing.assert_allclose(result["xy_jump"], [40, 40, 0])
    np.testing.assert_allclose(result["xy_excess"], [20, 20, 0])
    np.testing.assert_allclose(result["xy_slope"], [80, 80, 0])
    np.testing.assert_allclose(result["xy_boundary"], [1, 1, 0])
    np.testing.assert_allclose(result["cte_jump"], [13, 6.5, 13])
    np.testing.assert_allclose(result["E_jump"], [400, 200, 400])
    for layer in ([0, 1, 0], [0, 0, 0]):
        v = mapped(
            points,
            cells,
            points[cells].mean(1),
            np.ones(3),
            np.array([0.8, 0.4, 0.0]),
            np.array([0, 1, -1]),
            np.array(layer),
        )
        assert "xy_excess" not in v
        assert v["xy_jump"].max() == (0 if layer[1] else 40)


def test_read_only_exact_material_rows(tmp_path):
    assert design_path(tmp_path, "../", "verify-problem2") is None
    assert design_path(tmp_path, "123456789abc", "../") is None
    csv = tmp_path / "vd.csv"
    csv.write_text("x,y,z,vd,kappa,voxel_id\n0,0,0,.4,640,0\n")
    idx, xyz = np.array([0]), np.zeros((1, 3))
    assert read_design(csv, 1, idx, xyz)[0][0] == 0.4
    with pytest.raises(ValueError):
        read_design(csv, 1, idx, xyz + 1)
    with pytest.raises(ValueError):
        read_design(csv, 1, idx, xyz, "0" * 64)


def test_study_gradient_frozen_and_explicitly_disabled():
    gradient = {"mode": "hard", "jump_pp": 40, "weight_K": 1}
    local = {
        "v_min": 0,
        "v_max": 0.8,
        "v_min_mode": "filled",
        "problem2": {"levels": [0, 0.4, 0.8], "xy_gradient": gradient},
    }
    cfg = baseline_config({}, DiamondOptimization(**local))
    assert diamond_controls(cfg["optimization"])["xy_gradient"] == gradient
    local["problem2"]["xy_gradient"] = None
    revised = baseline_config(cfg, DiamondOptimization(**local))
    assert "xy_gradient" not in revised["optimization"]["problem2"]
    assert cfg["optimization"]["problem2"]["xy_gradient"] == gradient


def test_saved_design_must_match_its_manifest(tmp_path):
    from types import SimpleNamespace

    from gui.analyzer.transitions import recorded_hash

    saved = {}

    def load(path, optional):
        assert path == tmp_path / "run_manifest.json" and optional
        return saved

    source = SimpleNamespace(read=load)
    file = tmp_path / "vd_final_problem2.csv"
    assert recorded_hash(source, file) is None
    saved["outputs"] = {"other.csv": "0" * 64}
    with pytest.raises(ValueError):
        recorded_hash(source, file)
    saved["outputs"][file.name] = "1" * 64
    assert recorded_hash(source, file) == "1" * 64
