"""Stage 0 feasibility pre-check triggers."""
import math

import pytest

from optimizer.config import ConfigError, load_config
from optimizer.fv_backend import FVBackend
from optimizer.materials import MaterialPrecheckError
from optimizer.mma_driver import InfeasibleProblem, prechecks, run_problem1, run_problem2

from .conftest import coarse_cfg


def test_critical_diameter_abort():
    cfg = coarse_cfg(materials={"d_um": 5.0})  # d_crit ~ 10.3 um
    with pytest.raises(MaterialPrecheckError, match="Critical-diameter"):
        prechecks(FVBackend(cfg), cfg, "problem1")


def test_bounds_ordering(cfg):
    pre = prechecks(FVBackend(cfg), cfg, "problem1")
    assert pre["T_KS_vmax"] < pre["T_KS_Cu"]
    assert pre["T_max_vmax"] < pre["K_j"] < pre["T_max_Cu"]  # K_j limits the true peak
    assert pre["T_max_vmax"] <= pre["T_KS_vmax"]  # sum-form KS is an upper bound


def test_problem1_infeasible_when_Kj_below_vmax_bound():
    cfg = coarse_cfg(optimization={"problem1": {"K_j": {"between_bounds": -0.5}}})
    with pytest.raises(InfeasibleProblem, match="INFEASIBLE"):
        prechecks(FVBackend(cfg), cfg, "problem1")


def test_problem1_infeasible_absolute_Kj():
    cfg = coarse_cfg(optimization={"problem1": {"K_j": 300.0}})
    with pytest.raises(InfeasibleProblem, match="TIM1 or exterior convection"):
        prechecks(FVBackend(cfg), cfg, "problem1")


def test_problem1_trivial_when_pure_cu_suffices():
    cfg = coarse_cfg(optimization={"problem1": {"K_j": {"between_bounds": 1.5}}})
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem1")
    assert "no diamond" in pre["trivial"]
    res = run_problem1(b, cfg, pre)
    assert res.trivial and res.x.max() == 0.0


def test_problem2_trivial_budget():
    cfg = coarse_cfg(optimization={"problem2": {"V_budget": {"fraction_of_max": 1.0}}})
    b = FVBackend(cfg)
    pre = prechecks(b, cfg, "problem2")
    assert "trivial optimum" in pre["trivial"]
    res = run_problem2(b, cfg, pre)
    assert res.x.min() == pytest.approx(cfg.v_max)


def test_problem2_zero_budget_rejected():
    cfg = coarse_cfg(optimization={"problem2": {"V_budget": {"fraction_of_max": 0.0}}})
    with pytest.raises(ConfigError):
        prechecks(FVBackend(cfg), cfg, "problem2")


@pytest.mark.parametrize("bad", [
    {"optimization": {"v_max": 1.2}},
    {"optimization": {"problem2": {"levels": [0.0, 0.5]}}},  # must end at v_max
    {"optimization": {"problem2": {"levels": [0.0, 0.4, 0.3, 0.6]}}},
    {"geometry": {"chip": {"size": [30.0, 8.0]}}},  # chip wider than the base
    {"geometry": {"fins": {"count": 12, "thickness": 2.0}}},  # fins overlap
    {"power": {"hotspots": [{"center": [0, 0], "size": [1, 1], "fraction": 1.5}]}},
])
def test_config_validation(bad):
    with pytest.raises(ConfigError):
        FVBackend(coarse_cfg(**bad))


@pytest.mark.parametrize(("local", "levels"), [
    ({}, [0.0, 0.3, 0.6]),
    ({"v_max": 0.8}, [0.0, 0.4, 0.8]),
    ({"v_max": 0.9}, [0.0, 0.45, 0.9]),
    ({"v_max": 1.0}, [0.0, 0.5, 1.0]),
    ({"v_min": 1.0, "v_max": 1.0}, [0.0, 1.0]),
    ({"v_min": 1.0, "v_max": 1.0, "v_min_mode": "all"}, [1.0]),
    ({"v_min": 0.2, "v_max": 0.8}, [0.0, 0.2, 0.5, 0.8]),
    ({"v_min": 0.2, "v_max": 0.8, "v_min_mode": "all"}, [0.2, 0.5, 0.8]),
    ({"v_min": 0.2, "v_max": 0.2}, [0.0, 0.2]),
    ({"v_min": 0.2, "v_max": 0.2, "v_min_mode": "all"}, [0.2]),
    ({"v_max": 0.0}, [0.0]),
])
def test_diamond_bounds_generate_valid_levels(local, levels):
    cfg = load_config(None, {"optimization": local})
    assert cfg.v_min == local.get("v_min", 0.0)
    assert cfg.v_max == local.get("v_max", 0.6)
    assert cfg.v_min_mode == local.get("v_min_mode", "filled")
    assert cfg.levels == levels


@pytest.mark.parametrize(("overrides", "field"), [
    ({"optimization": {"v_max": 1.01}}, "optimization.v_max"),
    ({"optimization": {"v_max": 1.0}, "materials": {"k_d": 0}}, "materials.k_d"),
    ({"optimization": {"v_max": float("nan")}}, "optimization.v_max"),
    ({"optimization": {"v_min": 0.7}}, "optimization.v_min"),
    ({"optimization": {"v_min": -0.01}}, "optimization.v_min"),
    ({"optimization": {"v_min": True}}, "optimization.v_min"),
    ({"optimization": {"v_min_mode": "unsupported"}}, "optimization.v_min_mode"),
    ({"optimization": {"v_min": 0.2, "problem2": {"levels": [0, 0.1, 0.6]}}}, "problem2.levels"),
    ({"optimization": {"v_min": 0.2, "v_min_mode": "all", "problem2": {"levels": [0, 0.6]}}}, "problem2.levels"),
    ({"optimization": {"v_min": 0.2}, "output": {"quantize_levels": [0, 0.1, 0.6]}}, "output.quantize_levels"),
    ({"output": {"quantize_levels": [0.0, float("inf")]}}, "output.quantize_levels"),
])
def test_diamond_bounds_reject_invalid_input(overrides, field):
    with pytest.raises(ConfigError, match=field):
        load_config(None, overrides)


def test_preserves_explicit_local_levels_and_legacy_roundoff(tmp_path):
    raw = {"optimization": {"v_min": 0.2, "v_max": 0.8, "problem2": {"levels": [0, 0.3, 0.8]}},
           "output": {"quantize_levels": [0.5]}}
    assert load_config(None, raw).levels == [0.0, 0.3, 0.8]
    assert load_config(None, raw)["output"]["quantize_levels"] == [0.5]
    assert load_config(None, {"optimization": {"v_min": 0.25, "v_max": 0.25,
                                                "problem2": {"levels": [0.25]}}}).levels == [0.25]

    snapshot = tmp_path / "config.json"
    snapshot.write_text('{"optimization": {"v_max": 0.9, "problem2": {"levels": [0, 0.2, 0.900000000000001]}}}')
    cfg = load_config(snapshot, for_history=True)
    assert cfg.v_max == 0.9 and cfg.levels == [0, 0.2, 0.900000000000001]
    with pytest.raises(ConfigError, match="problem2.levels"):
        load_config(snapshot)


def test_new_config_defaults_do_not_change_sparse_cases(tmp_path):
    new = load_config()
    assert (new.v_min, new.v_max, new.v_min_mode) == (0.0, 0.8, "filled")
    assert (new.composite_v_max, new.allow_pure_diamond) == (0.8, False)
    assert new.levels == [0.0, 0.4, 0.8]
    assert new.porosity_reference_fraction == 0.8
    old = tmp_path / "config.json"
    old.write_text("{}")
    assert load_config(old).v_max == load_config(None, {}).v_max == 0.6


@pytest.mark.parametrize(("cap", "pure", "minimum", "scope", "levels"), [
    (0.0, False, 0.0, "filled", [0.0]),
    (0.0, True, 0.0, "all", [0.0, 1.0]),
    (0.0, True, 0.0, "filled", [0.0, 1.0]),
    (0.8, True, 0.0, "filled", [0.0, 0.4, 0.8, 1.0]),
    (0.8, True, 0.2, "all", [0.2, 0.5, 0.8, 1.0]),
    (0.8, True, 0.8, "all", [0.8, 1.0]),
    (0.9, False, 0.9, "all", [0.9]),
])
def test_explicit_composite_range_and_pure_recipe(cap, pure, minimum, scope, levels):
    cfg = load_config(None, {"optimization": {"composite_v_max": cap, "allow_pure_diamond": pure,
                                             "v_min": minimum, "v_min_mode": scope, "v_max": 0.45}})
    assert (cfg.composite_v_max, cfg.allow_pure_diamond) == (cap, pure)
    assert cfg.v_max == cfg.opt["v_max"] == (1.0 if pure else cap)
    assert cfg.levels == levels
    assert cfg.allowed_fractions(levels).all()
    assert not cfg.allowed_fractions(math.nextafter(cap, 1.0))
    assert bool(cfg.allowed_fractions(0.0)) == (scope == "filled" or minimum == 0.0)
    assert bool(cfg.allowed_fractions(1.0)) == pure


def test_explicit_custom_recipes_can_omit_intermediate_composite_limit():
    cfg = load_config(None, {"optimization": {"composite_v_max": 0.8, "allow_pure_diamond": True,
                                             "problem2": {"levels": [0.0, 0.25, 0.45, 1.0]}},
                             "output": {"quantize_levels": [0.5, 1.0]}})
    assert cfg.levels == [0.0, 0.25, 0.45, 1.0]
    assert cfg["output"]["quantize_levels"] == [0.5, 1.0]
    assert not cfg.allowed_fractions([0.9, math.nextafter(1.0, 0.0)]).any()


@pytest.mark.parametrize("cap", [0.0, 0.8])
def test_pure_only_recipe_list_is_valid_with_the_explicit_switch(cap):
    cfg = load_config(None, {"optimization": {"composite_v_max": cap, "allow_pure_diamond": True,
                                             "problem2": {"levels": [1.0]}},
                             "output": {"quantize_levels": [1.0]}})
    assert cfg.levels == cfg["output"]["quantize_levels"] == [1.0]


@pytest.mark.parametrize(("settings", "field"), [
    ({"composite_v_max": 0.8}, "allow_pure_diamond"),
    ({"allow_pure_diamond": True}, "composite_v_max"),
    ({"composite_v_max": 1.0, "allow_pure_diamond": True}, "composite_v_max"),
    ({"composite_v_max": -0.1, "allow_pure_diamond": False}, "composite_v_max"),
    ({"composite_v_max": 0.5, "allow_pure_diamond": 1}, "allow_pure_diamond"),
    ({"composite_v_max": 0.5, "allow_pure_diamond": True, "v_min": 0.6}, "v_min"),
    ({"composite_v_max": 0.8, "allow_pure_diamond": True, "problem2": {"levels": [0, 0.9, 1]}}, "problem2.levels"),
    ({"composite_v_max": 0.8, "allow_pure_diamond": False, "problem2": {"levels": [0, 0.8, 1]}}, "problem2.levels"),
    ({"composite_v_max": 0.8, "allow_pure_diamond": False, "problem2": {"levels": [1]}}, "problem2.levels"),
    ({"composite_v_max": 0.8, "allow_pure_diamond": True, "problem2": {"levels": [0.4, 1]}}, "problem2.levels"),
])
def test_explicit_limits_reject_ambiguous_or_invalid_settings(settings, field):
    with pytest.raises(ConfigError, match=field):
        load_config(None, {"optimization": settings})


@pytest.mark.parametrize(("pure", "level"), [(True, 0.9), (True, math.nextafter(1.0, 0.0)), (False, 1.0)])
def test_output_recipes_cannot_enter_the_forbidden_interval(pure, level):
    with pytest.raises(ConfigError, match="output.quantize_levels"):
        load_config(None, {"optimization": {"composite_v_max": 0.8, "allow_pure_diamond": pure},
                           "output": {"quantize_levels": [level]}})


@pytest.mark.parametrize(("minimum", "maximum", "cap", "pure"), [
    (0.0, 0.72, 0.72, False), (0.0, 1.0, math.nextafter(1.0, 0.0), True), (1.0, 1.0, 0.0, True),
])
def test_legacy_bounds_retain_the_original_recipe_domain(minimum, maximum, cap, pure):
    cfg = load_config(None, {"optimization": {"v_min": minimum, "v_max": maximum, "v_min_mode": "all"}})
    assert (cfg.composite_v_max, cfg.allow_pure_diamond) == (cap, pure)
    assert "composite_v_max" not in cfg.opt and "allow_pure_diamond" not in cfg.opt
    assert "porosity_reference_fraction" not in cfg["materials"]
    assert cfg.material.porosity_reference_fraction == maximum
    assert load_config(None, cfg.raw).levels == cfg.levels
