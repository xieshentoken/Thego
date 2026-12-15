"""v0.03a material models: DEM, sample fits, LFA tables, porosity, heat capacity, CTE, kappa(T)."""
import numpy as np
import pytest

from optimizer.config import ConfigError
from optimizer.materials import (DEMModel, HasselmanJohnson, HeatCapacity, LFATableModel,
                                 build_composite_model)

from .conftest import coarse_cfg

KC, KD, D, RDC = 400.0, 1800.0, 100e-6, 1e-8
V = np.linspace(0.0, 0.6, 13)


def _fd(f, x, h=1e-6):
    return (f(x + h) - f(x - h)) / (2 * h)


@pytest.mark.parametrize("cls", [HasselmanJohnson, DEMModel])
def test_particle_models_limits_bounds_and_derivative(cls):
    m = cls(KC, KD, D, RDC, v_max=0.6)
    k = m.kappa(V)
    assert k[0] == pytest.approx(KC, rel=1e-12)
    assert np.all(np.diff(k) > 0) and np.all(k <= m.kd_eff)
    np.testing.assert_allclose(m.dkappa(V[1:-1]), _fd(m.kappa, V[1:-1]), rtol=1e-6)


def test_dem_solves_its_implicit_equation_and_exceeds_hj():
    dem, hj = DEMModel(KC, KD, D, RDC, v_max=0.6), HasselmanJohnson(KC, KD, D, RDC, v_max=0.6)
    k, kde = dem.kappa(V), dem.kd_eff
    resid = (kde - k) / (kde - KC) * np.cbrt(KC / k) - (1.0 - V)
    assert np.max(np.abs(resid)) < 1e-13
    # DEM percolates the filler more effectively than the dilute HJ/Maxwell bound
    assert np.all(dem.kappa(V[1:]) >= hj.kappa(V[1:]) - 1e-9)


@pytest.mark.parametrize("cls", [HasselmanJohnson, DEMModel])
def test_sample_fit_reproduces_the_measurement(cls):
    m = cls.from_sample(KC, 650.0, 0.5, v_max=0.6)
    assert float(m.kappa(0.5)) == pytest.approx(650.0, rel=1e-10)
    assert m.d_crit is None and m.kd_eff > 650.0


@pytest.mark.parametrize("cls", [HasselmanJohnson, DEMModel])
@pytest.mark.parametrize("fraction", [0.3, 0.5])
def test_porous_sample_fit_reproduces_the_measurement(cls, fraction):
    material = cls.from_sample(391.0, 487.0, fraction, v_max=0.5,
                               porosity_max=0.1, porosity_exponent=1.5)
    assert material.porosity(fraction) == pytest.approx(0.1 * (fraction / 0.5)**1.5)
    assert material.kappa(fraction) == pytest.approx(487.0, rel=1e-12)
    assert material.kappa(0.0) == pytest.approx(391.0)


@pytest.mark.parametrize("cls", [HasselmanJohnson, DEMModel])
def test_sample_fit_rejects_nonphysical_porosity_at_measurement(cls):
    with pytest.raises(ValueError, match="Porosity at the sample fraction"):
        cls.from_sample(391.0, 487.0, 0.5, v_max=0.25, porosity_max=0.5)


def test_sample_fit_rejects_impossible_measurements():
    with pytest.raises(ValueError):
        DEMModel.from_sample(KC, 400.0, 0.5)          # no contrast
    with pytest.raises(ValueError):
        HasselmanJohnson.from_sample(KC, 1.0e5, 0.1)  # beyond the HJ upper limit


def test_lfa_table_interpolates_monotone_and_needs_coverage():
    table = [[0.2, 470.0], [0.4, 560.0], [0.6, 700.0]]
    m = LFATableModel(KC, table, v_max=0.6)
    assert float(m.kappa(0.0)) == pytest.approx(KC)          # (0, k_Cu) prepended
    for v, k in table:
        assert float(m.kappa(v)) == pytest.approx(k, rel=1e-12)
    vv = np.linspace(0.01, 0.59, 40)
    assert np.all(np.diff(m.kappa(vv)) > 0)                   # PCHIP keeps monotone data monotone
    np.testing.assert_allclose(m.dkappa(vv), _fd(m.kappa, vv), rtol=1e-5)
    with pytest.raises(ValueError, match="cover v_max"):
        LFATableModel(KC, table[:2], v_max=0.6)
    with pytest.raises(ValueError, match="temperature independent"):
        LFATableModel(KC, table, v_max=0.6, kd_T_exponent=-1.0)


def test_porosity_lowers_conductivity_and_density_smoothly():
    dense = HasselmanJohnson(KC, KD, D, RDC, v_max=0.6)
    porous = HasselmanJohnson(KC, KD, D, RDC, v_max=0.6, porosity_max=0.05)
    assert porous.porosity(0.0) == 0.0 and porous.porosity(0.6) == pytest.approx(0.05)
    assert np.all(porous.kappa(V[1:]) < dense.kappa(V[1:]))
    assert np.all(porous.rho(V[1:]) < dense.rho(V[1:]))
    np.testing.assert_allclose(porous.dkappa(V[1:-1]), _fd(porous.kappa, V[1:-1]), rtol=1e-6)
    np.testing.assert_allclose(porous.drho_cp(V[1:-1]), _fd(porous.rho_cp, V[1:-1]), rtol=1e-6)


def test_heat_capacity_polynomial_enthalpy_is_consistent():
    c = HeatCapacity([385.0, 0.1, -1e-4], 298.15)
    T = np.linspace(250.0, 450.0, 9)
    np.testing.assert_allclose(_fd(c.h, T, 1e-3), c.cp(T), rtol=1e-9)
    assert c.h(298.15) == pytest.approx(0.0, abs=1e-12)


def test_composite_enthalpy_and_temperature_derivatives():
    m = DEMModel(KC, KD, D, RDC, v_max=0.6, porosity_max=0.03, cp_Cu=[385.0, 0.1], cp_d=[510.0, 1.2],
                 kd_T_exponent=-1.2, kCu_T_coeff=-1e-4)
    assert m.kappa_T_dependent and m.cp_T_dependent
    v, T = np.array([0.1, 0.3, 0.55]), np.array([310.0, 360.0, 410.0])
    np.testing.assert_allclose(m.dkappa_dT(v, T), _fd(lambda t: m.kappa(v, t), T, 1e-3), rtol=1e-7)
    np.testing.assert_allclose(m.dkappa(v, T), _fd(lambda x: m.kappa(x, T), v), rtol=1e-6)
    np.testing.assert_allclose(_fd(lambda t: m.enthalpy(v, t), T, 1e-3), m.rho_cp(v, T), rtol=1e-8)
    np.testing.assert_allclose(m.denthalpy_dv(v, T), _fd(lambda x: m.enthalpy(x, T), v), rtol=1e-6)


def test_cte_rule_of_mixtures_bounds():
    m = HasselmanJohnson(KC, KD, D, RDC, v_max=0.6)
    cte = m.cte(V)
    assert cte[0] == pytest.approx(16.5e-6) and np.all(np.diff(cte) < 0) and np.all(cte > 1.1e-6)


@pytest.mark.parametrize("mat", [
    {"composite_model": "dem"},
    {"composite_model": "sample", "sample_model": "dem", "k_sample": 600.0, "v_sample": 0.5},
    {"composite_model": "sample", "k_sample": 600.0, "v_sample": 0.5},
    {"composite_model": "lfa_table", "lfa_table": [[0.3, 520.0], [0.6, 690.0]]},
    {"composite_model": "hj", "porosity_max": 0.02, "cp_d": [510.0, 0.8]},
])
def test_parametric_config_builds_each_model(mat):
    cfg = coarse_cfg(materials=mat)
    m = cfg.material
    assert m.model == {"sample": mat.get("sample_model", "hj")}.get(mat["composite_model"], mat["composite_model"])
    assert float(m.kappa(cfg.v_max)) > cfg.material.k_cu
    if mat["composite_model"] == "sample":
        assert float(m.kappa(0.5)) == pytest.approx(600.0, rel=1e-10)


def test_config_rejects_bad_material_settings():
    with pytest.raises(ConfigError):
        coarse_cfg(materials={"composite_model": "sample"}).material
    with pytest.raises(ConfigError):
        coarse_cfg(materials={"composite_model": "lfa_table", "lfa_table": [[0.2, 450.0]]}).material


def test_config_checks_pure_copper_when_full_loading_remains_positive():
    with pytest.raises(ConfigError, match=r"conductivity.*positive at v=0"):
        coarse_cfg(materials={"kCu_T_coeff": -1/245}, optimization={
            "v_max": 1.0, "problem2": {"levels": [0, 0.5, 1.0]},
        })


@pytest.mark.parametrize("model", ["hj", "lfa_table"])
def test_copper_only_config_has_finite_properties(model):
    cfg = coarse_cfg(materials={"composite_model": model, "d_um": 1.0, "porosity_max": 0.1,
                                "lfa_table": [[0.0, 400.0]]},
                     optimization={"v_max": 0.0, "problem2": {"levels": [0.0]}})
    material = cfg.material
    material.check()
    assert material.kappa(0.0) == pytest.approx(material.k_cu)
    assert material.rho_cp(0.0) == pytest.approx(material.rho_Cu * material.cp_Cu.cp(material.T_ref))
    assert material.porosity(0.0) == material.dporosity(0.0) == 0.0
    assert np.isfinite(material.dkappa(0.0))


@pytest.mark.parametrize("settings", [
    {"composite_model": "hj"}, {"composite_model": "dem"},
    {"composite_model": "sample", "sample_model": "hj", "k_sample": 610.0, "v_sample": 0.5},
    {"composite_model": "sample", "sample_model": "dem", "k_sample": 610.0, "v_sample": 0.5},
    {"composite_model": "lfa_table", "lfa_table": [[0.5, 610.0], [0.9, 825.0]]},
])
def test_physical_recipe_is_independent_of_the_search_limits(settings):
    fractions = np.array([0.0, 0.3, 0.5])
    properties = {**settings, "k_d": 1650.0, "kd_T_exponent": 1.1, "porosity_max": 0.06,
                  "cp_d": [530.0, 0.5]}
    baseline = None
    for cap, pure in ((0.55, False), (0.55, True), (0.8, True), (0.9, False)):
        cfg = coarse_cfg(materials=properties, optimization={"composite_v_max": cap, "allow_pure_diamond": pure})
        mat = cfg.material
        assert mat.porosity_reference_fraction == cfg.porosity_reference_fraction == 0.8
        np.testing.assert_allclose(mat.porosity(fractions), 0.06 * (fractions / 0.8) ** 2)
        values = np.array([mat.porosity(fractions), mat.dporosity(fractions), mat.rho(fractions),
                           mat.kappa(fractions, 340.0), mat.dkappa(fractions, 340.0),
                           mat.cp(fractions, 340.0), mat.enthalpy(fractions, 340.0), mat.cte(fractions)])
        if baseline is None:
            baseline = values
        np.testing.assert_array_equal(values, baseline)


def test_legacy_reference_survives_migration_for_global_and_step_materials():
    from .cad_fixtures import cad_backend

    legacy = coarse_cfg(materials={"porosity_max": 0.06}, optimization={"v_max": 0.72})
    migrated = {"materials": {"porosity_max": 0.06, "porosity_reference_fraction": 0.72},
                "optimization": {"composite_v_max": 0.85, "allow_pure_diamond": True}}
    parts = {1: {"role": "chip"}, 2: {"role": "heatsink", "material": {"porosity_max": 0.06}}}
    backend, cfg = cad_backend(migrated, parts=parts)
    assert legacy.porosity_reference_fraction == cfg.porosity_reference_fraction == 0.72
    (step,) = backend.design_materials(cfg).values()
    for material in (cfg.material, step):
        assert material.porosity_reference_fraction == 0.72
        np.testing.assert_array_equal(material.kappa(V), legacy.material.kappa(V))
        np.testing.assert_array_equal(material.rho(V), legacy.material.rho(V))
        assert material.porosity(1.0) == 0.0


@pytest.mark.parametrize("reference", [0.0, -1.0, 1.01, True, float("nan"), None])
def test_porosity_reference_requires_a_positive_finite_fraction(reference):
    with pytest.raises(ConfigError, match="porosity_reference_fraction"):
        coarse_cfg(materials={"porosity_reference_fraction": reference},
                   optimization={"composite_v_max": 0.8, "allow_pure_diamond": True})


def test_porosity_at_the_maximum_composite_fraction_must_be_physical():
    with pytest.raises(ConfigError, match="Porosity must stay below 1"):
        coarse_cfg(materials={"porosity_reference_fraction": 0.2, "porosity_max": 0.2},
                   optimization={"composite_v_max": 0.8, "allow_pure_diamond": True})


@pytest.mark.parametrize("settings", [
    {"composite_model": "hj"}, {"composite_model": "dem"},
    {"composite_model": "sample", "sample_model": "hj", "k_sample": 610.0, "v_sample": 0.5},
    {"composite_model": "sample", "sample_model": "dem", "k_sample": 610.0, "v_sample": 0.5},
    {"composite_model": "lfa_table", "lfa_table": [[0.5, 610.0], [1.0, 925.0]]},
])
def test_exact_pure_diamond_is_distinct_from_composite_limit(settings):
    cfg = coarse_cfg(materials={**settings, "k_d": 1650.0, "kd_T_exponent": 1.2, "rho_d": 3530.0,
                                "cp_d": [505.0, 0.7], "cte_d_ppm": 1.35, "porosity_max": 0.12},
                     optimization={"v_max": 1.0})
    mat = cfg.material
    left = np.nextafter(1.0, 0.0)
    v = np.array([0.0, left, 1.0])
    limit = (925.0 if mat.model == "lfa_table" else mat.kd_eff) * 0.88 / 1.06
    np.testing.assert_allclose(mat.kappa(v), [mat.k_cu, limit, 1650.0], rtol=1e-12)
    np.testing.assert_allclose(mat.porosity(v), [0.0, 0.12, 0.0], rtol=1e-12)
    assert np.isfinite(mat.dkappa(left)) and mat.dkappa(left) != 0.0
    assert mat.dkappa(1.0) == mat.dporosity(1.0) == 0.0
    assert mat.cte(1.0) == pytest.approx(1.35e-6)
    assert mat.rho(1.0) == 3530.0
    temperature = np.array([cfg.T_ref, cfg.T_ref + 25, cfg.T_ref + 100])
    expected = 1650.0 * (cfg.T_ref / temperature) ** 1.2
    np.testing.assert_allclose(mat.kappa(1.0, temperature), expected)
    np.testing.assert_allclose(mat.dkappa_dT(1.0, temperature), -1.2 * expected / temperature)
    np.testing.assert_allclose(mat.cp(1.0, temperature), 505.0 + 0.7 * (temperature - cfg.T_ref))
    np.testing.assert_allclose(mat.enthalpy(1.0, temperature), 3530.0 * mat.cp_d.h(temperature))
    assert np.all(mat.drho_cp(1.0, temperature) == 0.0)
    assert np.all(mat.denthalpy_dv(1.0, temperature) == 0.0)


@pytest.mark.parametrize("bounds", [
    {"v_min": 1.0, "v_max": 1.0, "v_min_mode": "all"},
    {"composite_v_max": 0.0, "allow_pure_diamond": True},
])
def test_lfa_requires_composite_coverage_only_when_mixtures_are_used(bounds):
    settings = {"composite_model": "lfa_table", "k_d": 1710.0, "lfa_table": [[0.5, 575.0]]}
    with pytest.raises(ConfigError, match="cover the composite range"):
        coarse_cfg(materials=settings, optimization={"v_max": 1.0})
    for table in (settings["lfa_table"], None):
        cfg = coarse_cfg(materials={**settings, "lfa_table": table}, optimization=bounds)
        np.testing.assert_allclose(cfg.material.kappa([0.0, 1.0]), [400.0, 1710.0])
        with pytest.raises(ValueError, match="does not cover"):
            cfg.material.kappa(0.75)


def test_lfa_coverage_stops_at_the_composite_limit_even_with_a_pure_recipe():
    bounds = {"composite_v_max": 0.8, "allow_pure_diamond": True}
    settings = {"composite_model": "lfa_table", "k_d": 1700.0, "lfa_table": [[0.5, 575.0], [0.8, 790.0]]}
    cfg = coarse_cfg(materials=settings, optimization=bounds)
    np.testing.assert_allclose(cfg.material.kappa([0.0, 0.8, 1.0]), [400.0, 790.0, 1700.0])
    with pytest.raises(ValueError, match="does not cover"):
        cfg.material.kappa(0.9)
    with pytest.raises(ConfigError, match="cover the composite range"):
        coarse_cfg(materials={**settings, "lfa_table": [[0.79, 780.0]]}, optimization=bounds)


def test_pure_diamond_does_not_depend_on_coated_particle_gain():
    cfg = coarse_cfg(materials={"k_d": 1780.0, "d_um": 1.0, "R_dc": 0.0001, "porosity_max": 0.6},
                     optimization={"v_min": 1.0, "v_max": 1.0, "v_min_mode": "all"})
    mat = cfg.material
    assert mat.kd_eff < mat.k_cu
    mat.check()
    assert mat.kappa(1.0) == 1780.0


@pytest.mark.parametrize("bounds", [
    {"v_min": 1.0, "v_max": 1.0, "v_min_mode": "all"},
    {"composite_v_max": 0.0, "allow_pure_diamond": True},
])
def test_step_fem_uses_each_solids_intrinsic_diamond_properties(bounds):
    from optimizer.cad_fem import CadBackend
    from optimizer.cad_setup import cad_setup, require_ready
    from .cad_fixtures import box_mesh

    mesh = box_mesh()
    sink = mesh.entity == 2
    x = mesh.points_mm[mesh.tetrahedra, 0].mean(axis=1)
    mesh.entity[sink & (x > 2.0)] = 3
    mesh.entity[sink & (x > 4.0)] = 4
    properties = {"k_Cu": 390, "rho_Cu": 8700, "porosity_max": 0.2}
    parts = {
        "1": {"role": "chip", "material": {"k": 105}},
        "2": {"role": "heatsink", "composite_model": "sample",
              "material": {**properties, "k_sample": 490, "v_sample": 0.5, "k_d": 1670, "rho_d": 3500,
                           "cp_d": 530, "cte_d_ppm": 1.3}},
        "3": {"role": "heatsink", "composite_model": "lfa_table", "lfa_table": [[0.5, 545]],
              "material": {**properties, "rho_d": 3520, "cp_d": 518, "cte_d_ppm": 1.2}},
        "4": {"role": "heatsink", "material": {**properties, "k_d": 1630, "rho_d": 3515}},
    }
    cfg = coarse_cfg(cad={"parts": parts, "mesh_size_mm": 1}, power={"hotspots": []},
                     materials={"k_d": 1790}, exterior={"model": "uniform", "radiation": False},
                     optimization=bounds)
    setup = cad_setup(cfg, {"solids": [{"id": int(tag)} for tag in parts]})
    require_ready(setup, cfg)
    backend = CadBackend(cfg, setup, mesh)
    field = np.ones(backend.n_design)
    ev = backend.evaluate(field, apply_filter=False)
    solid, filler, matrix = backend.cell_material_amounts(cfg, field)
    np.testing.assert_allclose(solid, backend.V_design)
    assert np.all(matrix == 0.0)
    for tag, k_d, rho_d, cp_d, cte_ppm in ((2, 1670, 3500, 530, 1.3), (3, 1790, 3520, 518, 1.2),
                                          (4, 1630, 3515, 510, 1.1)):
        cells = mesh.entity == tag
        design = backend.design_regions[tag]
        np.testing.assert_allclose(ev.fields["kappa"][cells], k_d)
        np.testing.assert_allclose(ev.fields["rho"][cells], rho_d)
        np.testing.assert_allclose(ev.fields["cp"][cells], cp_d)
        np.testing.assert_allclose(ev.fields["cte_ppm"][cells], cte_ppm)
        np.testing.assert_allclose(filler[design], backend.V_design[design] * rho_d)


def test_factory_matches_direct_construction():
    m = build_composite_model({"k_Cu": KC, "k_d": KD, "d_um": 100.0, "R_dc": RDC, "composite_model": "hj"}, 0.6)
    np.testing.assert_allclose(m.kappa(V), HasselmanJohnson(KC, KD, D, RDC, v_max=0.6).kappa(V), rtol=1e-14)


@pytest.mark.parametrize("part", [
    {"role": "heatsink", "composite_model": "dem"},
    {"role": "heatsink", "composite_model": "lfa_table", "lfa_table": [[0.3, 520.0], [0.6, 690.0]]},
])
def test_step_heatsink_parts_accept_dem_and_lfa(part):
    from .cad_fixtures import cad_backend

    b, cfg = cad_backend(parts={1: {"role": "chip"}, 2: part})
    mats = b.design_materials(cfg)
    (mat,) = mats.values()
    assert mat.model == part["composite_model"]
    if part["composite_model"] == "lfa_table":
        assert float(mat.kappa(0.6)) == pytest.approx(690.0)
    ev = b.evaluate(np.full(b.n_design, 0.3), None)
    assert np.isfinite(ev.T_ks) and np.all(np.isfinite(ev.dTks_dx))
