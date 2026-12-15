"""Hasselman-Johnson model, analytical derivative and critical-diameter pre-check."""
import numpy as np
import pytest

from optimizer.materials import (HasselmanJohnson, MaterialPrecheckError, critical_diameter, kd_effective,
                                 tim_effective_conductivity)

HJ = HasselmanJohnson(k_cu=400.0, k_d=1800.0, d=100e-6, R_dc=1e-8)


def test_kd_effective_value():
    # 1800 / (1 + 2*1800*1e-8/1e-4) = 1800 / 1.36
    assert kd_effective(1800.0, 100e-6, 1e-8) == pytest.approx(1800.0 / 1.36, rel=1e-14)
    assert kd_effective(1800.0, 100e-6, 0.0) == 1800.0


def test_hj_limits_and_monotonicity():
    assert HJ.kappa(0.0) == pytest.approx(400.0, rel=1e-14)
    v = np.linspace(0, 0.7, 50)
    k = HJ.kappa(v)
    assert np.all(np.diff(k) > 0)
    # Maxwell-type bound: never exceeds the particle conductivity
    assert np.all(k < HJ.kd_eff)
    # reference value at v = 0.6 (hand calculation)
    kde = 1800.0 / 1.36
    a, b = kde + 800.0, kde - 400.0
    assert HJ.kappa(0.6) == pytest.approx(400.0 * (a + 1.2 * b) / (a - 0.6 * b), rel=1e-14)


def test_measured_composite_calibration():
    model = HasselmanJohnson.from_sample(391, 487, 0.5)
    model.check()
    assert model.kd_eff == pytest.approx(600.114206)
    assert model.kappa(0.5) == pytest.approx(487)
    assert model.d_crit is None
    with pytest.raises(ValueError, match="cannot be represented"):
        HasselmanJohnson.from_sample(391, 154, 0.5)


@pytest.mark.parametrize("hj", [HJ, HasselmanJohnson(400.0, 1200.0, 30e-6, 3e-8),
                                HasselmanJohnson(400.0, 2000.0, 300e-6, 0.0)])
def test_hj_derivative_matches_finite_difference(hj):
    v = np.linspace(0.0, 0.69, 24)
    e = 1e-6
    fd = (hj.kappa(v + e) - hj.kappa(v - e)) / (2 * e)
    np.testing.assert_allclose(hj.dkappa(v), fd, rtol=1e-7)


def test_critical_diameter_formula_and_consistency():
    dc = critical_diameter(1800.0, 400.0, 1e-8)
    assert dc == pytest.approx(2 * 1800 * 400 * 1e-8 / 1400, rel=1e-14)
    # at d = d_crit the coated particle is exactly as conductive as copper
    assert kd_effective(1800.0, dc, 1e-8) == pytest.approx(400.0, rel=1e-12)
    assert critical_diameter(300.0, 400.0, 1e-8) == float("inf")


def test_precheck_passes_above_critical_diameter():
    HJ.check()


def test_precheck_aborts_below_critical_diameter():
    bad = HasselmanJohnson(k_cu=400.0, k_d=1800.0, d=5e-6, R_dc=1e-8)  # d_crit ~ 10.3 um
    with pytest.raises(MaterialPrecheckError, match="d_crit"):
        bad.check()


def test_precheck_aborts_for_poor_diamond():
    with pytest.raises(MaterialPrecheckError):
        HasselmanJohnson(k_cu=400.0, k_d=350.0, d=100e-6, R_dc=0.0).check()


def test_tim_effective_conductivity():
    # 50 um, k = 5, R_c = 2e-6 -> R = 1e-5 + 2e-6
    assert tim_effective_conductivity(50e-6, 5.0, 2e-6) == pytest.approx(50e-6 / 1.2e-5)
    assert tim_effective_conductivity(50e-6, 5.0, 0.0) == pytest.approx(5.0)
