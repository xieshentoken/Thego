"""Physical cuts of C3D4 and VTK hexahedral fields."""

import numpy as np
import pytest

from gui.analyzer.section import section
from gui.analyzer.types import Field


def _nodes(points, cells):
    x = np.asarray(points, dtype=float)
    values = x @ [1.0, 2.0, 3.0] + 3.0
    return Field(
        x,
        values,
        "K",
        "node",
        ids=10 + np.arange(len(x)),
        cells=np.array(cells),
        vectors=x * 3 - 1,
        displacement=x / 100,
        extras={"T": values},
        basis="absolute",
    )


def _tet():
    return _nodes([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], [[0, 1, 2, 3]])


def _cube():
    return _nodes(
        [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
        [list(range(8))],
    )


@pytest.mark.parametrize(
    "field,normal,area,vertices",
    [
        (_tet, [1, 1, 1], 3**0.5 / 8, 3),
        (_tet, [1, 1, 0], 2**0.5 / 4, 4),
        (_cube, [1, 1, 1], 3 * 3**0.5 / 4, 6),
        (_cube, [0, 0, -7], 1.0, 4),
    ],
)
def test_linear_cut(field, normal, area, vertices):
    f = field()
    cut, offset = section(f, [*normal, None])
    assert f.triangles is None  # no writes to the reader cache
    assert cut.location == "node" and cut.basis == f.basis
    assert len(cut.xyz) == vertices and len(cut.triangles) == vertices - 2
    assert (cut.ids < 0).all() and len(np.unique(cut.ids)) == vertices
    assert cut.weights.sum() == pytest.approx(area)
    np.testing.assert_allclose(cut.xyz @ normal, offset * np.linalg.norm(normal))
    np.testing.assert_allclose(cut.values, cut.xyz @ [1.0, 2.0, 3.0] + 3.0)
    np.testing.assert_allclose(cut.extras["T"], cut.values)
    np.testing.assert_allclose(cut.vectors, cut.xyz * 3 - 1)
    np.testing.assert_allclose(cut.displacement, cut.xyz / 100)
    a = cut.extras["edge_start"].astype(int) - 10
    b = cut.extras["edge_end"].astype(int) - 10
    np.testing.assert_allclose(
        f.values[a] + cut.extras["edge_fraction"] * (f.values[b] - f.values[a]), cut.values
    )
    p, q, r = cut.xyz[cut.triangles].transpose(1, 0, 2)
    assert (np.cross(q - p, r - p) @ normal > 0).all()


def test_exact_face_and_tangent():
    cut, offset = section(_tet(), [0, 0, -1, 0])
    assert offset == 0
    assert cut.weights.sum() == pytest.approx(0.5)
    np.testing.assert_array_equal(cut.ids, [10, 11, 12])
    for bad in ([0, 0, 0, 1], [0, 0, 1, 1], [1, 1, 0, 0], [1, 1, 1, 7], [1, 0, 0, np.nan]):
        with pytest.raises(ValueError):
            section(_tet(), bad)
    with pytest.raises(ValueError, match="volume"):
        section(cut, [1, 1, 1, None])


def test_shared_face_single_owner_and_discontinuous_cell_values():
    points = np.vstack([_tet().xyz, [0, 0, -1]])
    cells = np.asarray([[0, 1, 2, 4], [0, 1, 2, 3]])
    f = Field(
        points[cells].mean(1),
        [100.0, 20.0],
        "MPa",
        "cell",
        points=points,
        cells=cells,
        vectors=[[1, 0, 0], [0, 1, 0]],
        ids=np.array([31, 41]),
        extras={"xx": [100, 20]},
    )
    for sign, idx in [(1, 1), (-1, 0)]:
        cut, _ = section(f, [0, 0, sign, 0])
        assert cut.location == "face" and len(cut.triangles) == 1
        np.testing.assert_allclose(cut.xyz, [[1 / 3, 1 / 3, 0]])
        np.testing.assert_allclose(cut.vectors, [f.vectors[idx]])
        np.testing.assert_array_equal(cut.ids, [f.ids[idx]])
        np.testing.assert_array_equal(cut.values, [f.values[idx]])
        np.testing.assert_array_equal(cut.extras["xx"], cut.values)
        assert cut.weights.sum() == pytest.approx(0.5)
    cut, _ = section(f, [1, 0, 0, 0.5])
    assert len(cut.points) == 4
    np.testing.assert_array_equal(cut.values[cut.samples], [[100, 100, 100], [20, 20, 20]])
    np.testing.assert_allclose(cut.weights, [0.125, 0.125])
