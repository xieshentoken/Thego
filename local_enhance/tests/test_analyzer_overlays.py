"""Physical overlay tests independent of the solvers and desktop runtime."""

from dataclasses import replace

import numpy as np
import pytest
from pydantic import ValidationError

from gui.analyzer import catalog, ccx, overlays
from gui.analyzer.compare import stats
from gui.analyzer.service import Selection, calculate, extent
from gui.analyzer.types import Field

CCX = {"solver": catalog.CCX}


def selection(mode, field="vm", plane=None):
    return Selection(a="a" * 64, region="body:lid", field=field, overlay=mode, plane=plane)


def cell(values, scalar=42):
    xyz = np.vstack((np.zeros(3), np.eye(3)))
    return Field(
        xyz.mean(axis=0, keepdims=True),
        [scalar],
        "MPa",
        "cell",
        extras={"S" + k: [v] for k, v in zip(ccx.COMPONENTS, values, strict=True)},
        points=xyz,
        cells=np.arange(4).reshape(1, 4),
        displacement=(xyz * 2 + 1) / 1000,
    ).validate()


@pytest.mark.parametrize(
    "components,expected,axis",
    [
        ([9, 3, -5, 0, 0, 0], [9, 3, -5], [1, 0, 0]),
        ([0, 0, 0, 5, 0, 0], [5, 0, -5], [1, 1, 0]),
        ([1, 4, 4, 0, -2, 0], [6, 2, 1], [0, 1, -1]),
        ([6, 1, 6, 0, 0, 4], [10, 2, 1], [1, 0, 1]),
    ],
)
def test_principal_axes(components, expected, axis):
    f = cell(components)
    result = overlays.principal(f, "ellipsoid")
    e = result.extras
    np.testing.assert_allclose([e[f"sigma{i}_MPa"][0] for i in [1, 2, 3]], expected, atol=1e-10)
    u = [e["e1" + c][0] for c in "xyz"]
    assert abs(np.dot(axis, u)) == pytest.approx(np.linalg.norm(axis), abs=1e-10)
    assert result.vectors is None and result.values[0] == 42
    assert "glyph_MPa" not in f.extras
    assert stats(result)["maxVector"] == pytest.approx(max(map(abs, expected)))
    assert extent(result)["stats"]["maxVector"] == stats(result)["maxVector"]


@pytest.mark.parametrize("p", [0, 2, -9])
def test_isotropic_stress_has_no_unique_axis(p):
    f = cell([p, p, p, 0, 0, 0])
    for mode in overlays.AXES:
        e = overlays.principal(f, mode).extras
        for i in [1, 2, 3]:
            assert not e[f"axis{i}_valid"][0]
            assert all(e[f"e{i}{c}"][0] == 0 for c in "xyz")
        assert e["glyph_MPa"][0] == (abs(p) if mode == "ellipsoid" else 0)
    f = cell([2 + 1e-10, 2, -1, 0, 0, 0])
    assert not overlays.principal(f, "axis1").extras["axis1_valid"][0]
    assert overlays.principal(f, "axis3").extras["axis3_valid"][0]


def test_tensor_difference_is_diagonalised_after_subtraction():
    a, b = cell([8, 7, 1, 0, 0, 0]), cell([6, 9, 2, 0, 0, 0], 17)
    for first, second, axis, delta in [(a, b, "y", -25), (b, a, "x", 25)]:
        _, plots = calculate(selection("axis1"), CCX, CCX, first, second)
        diff = plots["delta"]
        assert diff.values[0] == delta and diff.extras["sigma1_MPa"][0] == 2
        assert abs(diff.extras["e1" + axis][0]) == 1 and diff.vectors is None


def test_slice_and_cell_motion_at_actual_centres():
    base = cell([4, 6, 8, 0, 3, 2])
    for plane in (None, [0, 0, 1, 0.25], [1, 1, 0, 0.3]):
        _, plots = calculate(selection("displacement", plane=plane), CCX, None, base, None)
        f = plots["a"]
        np.testing.assert_allclose(f.vectors, f.xyz * 2 + 1, atol=1e-10)
        assert f.values[0] == 42 and f.vector_unit == "µm"
        constant = replace(base, displacement=np.full((4, 3), 0.005))
        _, plots = calculate(selection("displacement", plane=plane), CCX, None, constant, None)
        np.testing.assert_allclose(plots["a"].vectors, 5, atol=1e-10)


def test_traction_and_shear_leave_slice_scalar_intact():
    for mode, vector in [("traction", [2, 3, 8]), ("shear", [2, 3, 0])]:
        for quantity, expected in [("vm", 42), ("slice_normal", 8)]:
            q = selection(mode, quantity, [0, 0, 1, 0.3])
            assert overlays.needs_tensor(CCX, q)
            f = cell([4, 6, 8, 0, 3, 2], 4 if quantity == "slice_normal" else 42)
            _, plots = calculate(q, CCX, None, f, None)
            np.testing.assert_allclose(plots["a"].vectors[0], vector)
            assert plots["a"].values[0] == expected


def test_velocity_uses_only_matching_samples_and_keeps_pressure():
    f = Field([[1, 2, 3]], [0.5], "Pa", "cell").validate()
    u = replace(f, unit="m/s", vectors=np.array([[0, 1, 2]]))
    result = overlays.velocity(f, u)
    assert result.unit == "Pa" and result.vector_unit == "m/s"
    assert result.values[0] == 0.5 and f.vectors is None
    for bad in [replace(u, ids=[3]), replace(u, xyz=f.xyz + 1), replace(u, vectors=None)]:
        with pytest.raises(ValueError, match="matching"):
            overlays.velocity(f, bad)


def test_invalid_modes_and_unphysical_combinations_rejected():
    with pytest.raises(ValidationError):
        selection("bad")
    for q in [selection("velocity"), selection("traction"), selection("axis1", "T")]:
        with pytest.raises(ValueError, match="unavailable"):
            overlays.needs_tensor(CCX, q)
