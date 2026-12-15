"""Projection, Helmholtz filter and KS aggregation building blocks."""
import numpy as np
import pytest

from optimizer.fv_backend import FVBackend
from optimizer.ks import ks_aggregate
from optimizer.projection import MultiLevelProjection, grayness, snap_to_levels

LEVELS = (0.0, 0.3, 0.6)


@pytest.mark.parametrize("beta", [1.0, 4.0, 16.0])
def test_projection_fixes_levels_and_is_monotone(beta):
    P = MultiLevelProjection(LEVELS, beta)
    y, _ = P(np.array(LEVELS))
    np.testing.assert_allclose(y, LEVELS, atol=1e-14)
    x = np.linspace(0, 0.6, 1001)
    y, dy = P(x)
    assert np.all(np.diff(y) >= -1e-15)
    assert np.all(dy >= 0)


@pytest.mark.parametrize("beta", [2.0, 8.0])
def test_projection_derivative(beta):
    P = MultiLevelProjection(LEVELS, beta)
    x = np.linspace(0.005, 0.595, 59)
    x = x[np.abs(x - 0.3) > 1e-3]  # derivative is one-sided at interior levels
    e = 1e-7
    fd = (P(x + e)[0] - P(x - e)[0]) / (2 * e)
    np.testing.assert_allclose(P(x)[1], fd, rtol=1e-6, atol=1e-8)


def test_projection_sharpens_towards_levels():
    x = np.array([0.05, 0.12, 0.2, 0.41, 0.55])
    g_soft = grayness(MultiLevelProjection(LEVELS, 2.0)(x)[0], LEVELS)
    g_hard = grayness(MultiLevelProjection(LEVELS, 64.0)(x)[0], LEVELS)
    assert g_hard < 0.05 < g_soft
    np.testing.assert_allclose(snap_to_levels(x, LEVELS), [0.0, 0.0, 0.3, 0.3, 0.6])


def test_identity_projection():
    x = np.array([0.1, 0.2])
    y, dy = MultiLevelProjection(LEVELS, None)(x)
    np.testing.assert_array_equal(y, x)
    np.testing.assert_array_equal(dy, 1.0)


def test_ks_bounds_and_gradient():
    rng = np.random.default_rng(3)
    T = 350 + 5 * rng.random(40)
    V = 0.5 + rng.random(40)
    for beta in (1.0, 5.0, 50.0):
        tks, g = ks_aggregate(T, V, beta, "mean")  # spec form: lower bound of the peak
        assert (T * V).sum() / V.sum() <= tks <= T.max() + 1e-12
        assert g.sum() == pytest.approx(1.0)
        e = 1e-4
        for i in (0, 7, 31):
            Tp, Tm = T.copy(), T.copy()
            Tp[i] += e
            Tm[i] -= e
            fd = (ks_aggregate(Tp, V, beta, "mean")[0] - ks_aggregate(Tm, V, beta, "mean")[0]) / (2 * e)
            assert g[i] == pytest.approx(fd, rel=1e-5, abs=1e-8)
    # sharper beta -> closer to the max
    assert ks_aggregate(T, V, 50.0, "mean")[0] > ks_aggregate(T, V, 1.0, "mean")[0]
    # default sum form approaches the max from above
    assert T.max() <= ks_aggregate(T, V, 50.0)[0] < ks_aggregate(T, V, 1.0)[0]


def test_helmholtz_filter_properties(cfg):
    b = FVBackend(cfg)
    n = b.n_design
    # preserves constants (zero-flux BC) and therefore the bounds
    np.testing.assert_allclose(b.filter_forward(np.full(n, 0.37)), 0.37, rtol=1e-12)
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 0.6, n)
    xf = b.filter_forward(x)
    assert xf.min() >= x.min() - 1e-12 and xf.max() <= x.max() + 1e-12
    # volume-weighted mean is conserved (A^T 1 = V)
    assert (b.V_design @ xf) == pytest.approx(b.V_design @ x, rel=1e-12)
    assert np.std(xf) < np.std(x)  # smoothing
    # backward pass is the exact transpose: <g, F x> == <F^T g, x>
    g = rng.standard_normal(n)
    assert g @ b.filter_forward(x) == pytest.approx(b.filter_backward(g) @ x, rel=1e-11)
