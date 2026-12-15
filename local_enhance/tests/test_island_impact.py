"""Physical neighbourhood, quantisation and reproducibility of island comparisons."""
from types import SimpleNamespace

import numpy as np
import pytest

from optimizer.config import ConfigError
from optimizer.island_impact import IslandStudy


class LineVoxels:
    def __init__(self, weights):
        self.n_vox = len(weights)
        self.V_design = np.array(weights) * 1e-9
        self.pitch = np.full(3, 1e-3)
        self.voxel_centre = np.zeros((self.n_vox, 3))
        self.voxel_centre[:, 0] = np.arange(self.n_vox) * 1e-3
        self.inner = SimpleNamespace(temperature=np.zeros(1))
        self.calls = 0

    def design_adjacency(self):
        edges = np.arange(self.n_vox - 1)
        return edges, edges + 1, np.ones(len(edges))

    def voxel_material_amounts(self, v):
        return self.V_design, self.V_design * v * 3500

    def evaluate(self, v, projection, *, need_grad, apply_filter):
        assert projection is None and not need_grad and not apply_filter
        self.calls += 1
        return SimpleNamespace(T_max=300-v[0], T_ks=301-v[0], V_dia=float(self.V_design @ v))


def study(levels, weights=(1, 1, 1, 1, 1)):
    cfg = SimpleNamespace(v_min=0., v_max=.5, v_min_mode="filled", levels=levels)
    b = LineVoxels(weights)
    v = np.array([.5, 0, 0, .5, .5])
    volume = float(b.V_design @ v * 1e9)
    summary = {"bom": {"diamond_mass_g": b.voxel_material_amounts(v)[1].sum() * 1e3},
               "verified_final": {"T_max": 299.5, "T_KS": 300.5, "V_dia_mm3": volume, "K_j": 300.,
                                  "quantized_to": levels, "V_budget_mm3": volume}}
    return IslandStudy(b, cfg, "problem2" if levels else "problem1", v, summary)


@pytest.mark.parametrize("levels", [[], [0, .25, .5]])
def test_components_mass_transfer_and_cache(levels):
    s = study(levels)
    assert [r["voxels"] for r in s.describe(.25)["regions"]] == [[3, 4], [0]]
    design, preview = s.design(.25, 0, "remove", None, "all", True)
    np.testing.assert_equal(design, [0, .5, 0, .5, .5])
    assert abs(preview["delta_mass_g"]) <= s.mass_tol
    assert preview["before_count"] == preview["after_count"] == 1
    result = s.evaluate(design)
    assert result["delta_T_max_mK"] == 500 and result["satisfied"]
    assert s.evaluate(design.copy()) == result and s.backend.calls == 2
    assert s.v.tolist() == [.5, 0, 0, .5, .5]


def test_fraction_levels_threshold_and_insufficient_mass():
    s = study([0, .25, .5], weights=(2, 1, 1, 1, 1))
    with pytest.raises(ConfigError, match="insufficient"):
        s.design(.25, 0, "remove", None, "all", True)
    with pytest.raises(ConfigError, match="levels"):
        s.design(.25, 0, "set", .4, "all", False)
    with pytest.raises(ConfigError, match="threshold"):
        s.design(.25, 0, "grow", 0, "all", False)
    with pytest.raises(ConfigError, match="present"):
        s.design(.25, 1, "remove", None, "all", False)
    grown, info = s.design(.25, 0, "grow", .25, "all", False)
    assert info["direct_voxels"] == [1] and not s.evaluate(grown)["satisfied"]
    impossible = study([0, .25, .5], weights=(1.25, 2, 1, 1, 1))
    with pytest.raises(ConfigError, match="discrete"):
        impossible.design(.25, 0, "remove", None, "all", True)


def test_local_floor_applies_to_manual_and_equal_mass_edits():
    s = study([], weights=(1, 4, 1, 1, 1))
    s.vmin = .25
    with pytest.raises(ConfigError, match="saved material range"):
        s.design(.25, 0, "set", .1, "all", False)
    with pytest.raises(ConfigError, match="equal-mass transfer would violate"):
        s.design(.25, 0, "remove", None, "all", True)


def test_island_edits_preserve_the_distinct_pure_diamond_recipe():
    s = study([0., .5])
    below = np.nextafter(1., 0.)
    s.vmax = 1.
    s.levels.append(1.)
    with pytest.raises(ConfigError, match="manufacturing levels"):
        s.design(.25, 0, "set", below, "all", False)
    assert s.design(.25, 0, "set", 1., "all", False)[0][0] == 1.
    s.vmax = below
    assert not s.allowed(1.)
    s.vmin = s.vmax = 1.
    assert not s.allowed(below)


def test_equal_mass_edit_chooses_a_whole_insert_and_a_legal_composite():
    from .conftest import coarse_cfg

    cfg = coarse_cfg(optimization={"v_min": 0.25, "composite_v_max": 0.55, "allow_pure_diamond": True})
    backend = LineVoxels((0.4, 1.0, 1.2))
    original_mass = backend.voxel_material_amounts

    def legal_mass(v):
        assert cfg.allowed_fractions(v).all()
        return original_mass(v)

    backend.voxel_material_amounts = legal_mass
    saved = {"verified_final": {"T_max": 300.0, "T_KS": 301.0, "V_dia_mm3": 1.0,
                                "K_j": 330.0, "quantized_to": None}, "bom": {"diamond_mass_g": 0.0035}}
    s = IslandStudy(backend, cfg, "problem1", [0.0, 1.0, 0.0], saved)
    design, preview = s.design(0.25, 1, "remove", None, "all", True)
    np.testing.assert_allclose(design, [1.0, 0.0, 0.5])
    assert abs(preview["delta_mass_g"]) <= s.mass_tol
    with pytest.raises(ConfigError, match="saved material range"):
        s.design(0.25, 1, "set", 0.75, "all", False)
    assert s.describe(0.25)["composite_v_max"] == 0.55
