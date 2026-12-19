"""Statistical population, coordinate basis and optical visibility contracts."""

import numpy as np
import pytest
from gui.analyzer.distribution import directions, moments, summarize
from gui.analyzer.types import Field
from gui.analyzer.visible_area import Eye, surface_weights


def face(z, value, area=2):
    points = np.array([[0, 0, z], [2, 0, z], [0, 2, z]], float)
    return Field(
        points.mean(0, keepdims=True),
        np.array([value]),
        "K",
        "face",
        weights=None if area is None else np.array([area]),
        points=points,
        triangles=np.array([[0, 1, 2]]),
        samples=np.zeros((1, 3), int),
    ).validate()


def test_multi_region_population_and_missing_measures():
    a, b = face(0, 0, 1), face(1, 4, 3)
    row, _ = summarize([(a, None), (b, None)], None, None)
    c = row["colour"]
    assert row["weight"] == "mm²" and row["total"] == 4 and row["axes"] == {}
    assert c["mean"] == 3 and c["radius"] == pytest.approx(3 * np.sqrt(3))
    assert c["lower"] < 0 and c["coverage"] == 100
    assert c["p01"] == 0 and c["p99"] == 4 and c["positive"] == 75
    unweighted = face(2, 1, None)
    assert summarize([(unweighted, None)], None, None)[0]["weight"] == "Unavailable"
    with pytest.raises(ValueError):
        summarize([(a, None), (unweighted, None)], None, None)
    assert moments(np.array([1.0, 1.0, 5.0]), np.array([49.0, 50.0, 1.0]))["coverage"] == 99


def test_delta_uses_matched_vector_differences():
    from gui.analyzer.compare import subtract

    pts = np.eye(3)

    def sample(v):
        return Field(pts, np.linalg.norm(v, axis=1), "µm", "node", weights=np.ones(3), vectors=v).validate()

    a, b = sample(pts), sample(-pts)
    delta = subtract(a, b)
    row, _ = summarize([(delta, directions(delta, "U", "native", None, None))], None, None)
    assert row["colour"]["radius"] == 0
    for axis in "XYZ":
        assert row["axes"][axis]["mean"] == pytest.approx(-2 / 3)
        assert row["axes"][axis]["radius"] == pytest.approx(2 * np.sqrt(2))


def test_signed_projection_and_tensor_shear():
    f = face(0, 1)
    f.unit = "MPa"
    uv = np.array([[1.0, 1.0, 0.0], [0.0, 0.0, np.sqrt(2)]]) / np.sqrt(2)
    tensor = np.array([[1, 3, -5, 7, 0, 0]])
    d = directions(f, "vm", "axis1", tensor, uv)
    row, _ = summarize([(f, d)], None, uv)
    assert row["axes"]["U"]["mean"] == pytest.approx(9)
    assert row["axes"]["V"]["mean"] == pytest.approx(-5)
    f.vectors, f.vector_unit = np.array([[1, -3, 5]]), "µm"
    name, unit, v = directions(f, "vm", "displacement", tensor, uv)
    assert name == "Displacement" and unit == "µm"
    np.testing.assert_allclose(v, [[-np.sqrt(2), 5]])


def test_depth_occlusion_and_nodal_area():
    near, far = face(1, 4), face(0, 2)
    top = Eye(matrix=tuple(np.eye(3).ravel()), center=(0, 0, 0))
    bottom = Eye(matrix=tuple(np.diag([1, -1, -1]).ravel()), center=(0, 0, 0))
    for camera, expected in [(top, 4), (bottom, 2), (top.model_copy(update={"distance": 4.0}), 4)]:
        row, _ = summarize([(near, None), (far, None)], camera, None)
        assert row["count"] == 1 and row["colour"]["mean"] == expected and row["total"] == 2
    f = Field(near.points, np.arange(3.0), "K", "node", triangles=near.triangles).validate()
    np.testing.assert_allclose(surface_weights([f], top)[0], np.full(3, 2 / 3))
