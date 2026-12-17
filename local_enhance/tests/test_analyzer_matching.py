"""RA15–19. Exercise physical matching, statistics and the service boundary."""

import json
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import numpy as np
import pytest

from gui.analyzer import catalog, compare, export, service
from gui.analyzer.types import Field

A = "a" * 64
B = "b" * 64
SA = dict(id=A, solver=catalog.CCX, parent=None)
SB = dict(id=B, solver=catalog.CCX, parent=None)


def selection(**kwargs):
    return service.Selection(**dict(dict(a=A, b=B, region="body:Lid", field="T"), **kwargs))


def tetra(values=(300.0, 301.0, 302.0, 303.0)):
    points = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
    faces = np.array([[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]])
    return Field(
        points,
        np.array(values),
        "K",
        "node",
        triangles=faces,
        cells=np.array([[0, 1, 2, 3]]),
        weights=np.full(4, 1 / 24),
        ids=np.arange(1, 5),
        topology="Lid",
        extras={"internal": points[:, 0]},
    ).validate()


def renumbered(b):
    order = [3, 1, 0, 2]
    inverse = np.argsort(order)
    points = b.points[order]
    faces = inverse[b.triangles[[1, 3, 2, 0]]][:, [2, 0, 1]]
    return replace(
        b,
        xyz=points,
        points=points,
        triangles=faces,
        samples=faces,
        values=b.values[order],
        cells=inverse[b.cells][:, [2, 1, 3, 0]],
        weights=b.weights[order],
        displacement=b.displacement[order],
        vectors=b.vectors[order],
        ids=b.ids[order],
        extras={k: v[order] for k, v in b.extras.items()},
    ).validate()


def test_physical_node_and_element_mapping_including_fields_and_deformation():
    a = tetra()
    a = replace(a, vectors=a.xyz, displacement=a.xyz / 100).validate()
    b = replace(
        a,
        values=a.values + 3,
        ids=a.ids + 10,
        vectors=a.xyz * 4,
        displacement=a.xyz / 20,
        weights=a.weights.copy(),
    ).validate()
    original, grade, exact_map = compare.match(a, b)
    assert grade == "Exact match" and original is b
    aligned, grade, digest = compare.match(a, renumbered(b))
    assert grade == "Reindexed match" and len(digest) == 64 and digest != exact_map
    assert compare.match(a, renumbered(b))[2] == digest
    for key in (
        "xyz",
        "weights",
        "points",
        "triangles",
        "cells",
        "samples",
        "values",
        "ids",
        "displacement",
        "vectors",
    ):
        np.testing.assert_array_equal(getattr(aligned, key), getattr(b, key))
    np.testing.assert_array_equal(aligned.extras["internal"], b.extras["internal"])
    delta = compare.subtract(a, aligned)
    assert delta.displacement is None
    np.testing.assert_allclose(delta.vectors, 3 * a.xyz)
    np.testing.assert_allclose(delta.values, 3.0)


def test_element_and_surface_sample_ids_must_match_their_vertices():
    xyz = np.vstack((tetra().xyz, [0.0, 0.0, -1.0]))
    cells = np.array([[0, 1, 2, 3], [0, 1, 2, 4]])
    triangles = np.array([[0, 1, 3], [0, 4, 1]])
    sample = np.array([[0, 0, 0], [1, 1, 1]])
    a = Field(
        xyz[cells].mean(1),
        [3, 7],
        "MPa",
        "cell",
        points=xyz,
        cells=cells,
        triangles=triangles,
        samples=sample,
        weights=[1.0, 2.0],
    ).validate()
    b = replace(
        a,
        xyz=a.xyz[::-1],
        values=a.values[::-1],
        cells=cells[::-1],
        samples=sample[::-1],
        weights=a.weights[::-1],
        ids=a.ids[::-1],
    ).validate()
    aligned, label, _ = compare.match(a, b)
    assert label == "Reindexed match"
    np.testing.assert_array_equal(aligned.ids, a.ids)
    for invalid in (
        replace(b, samples=sample),
        replace(b, cells=cells),
        replace(b, triangles=np.array([[0, 2, 3], [0, 4, 1]])),
    ):
        with pytest.raises(compare.Mismatch):
            compare.match(a, invalid)


@pytest.mark.parametrize(
    "change",
    [
        dict(unit="MPa"),
        dict(basis="relative to a different reference"),
        dict(topology="other body"),
        dict(location="face"),
        dict(vectors=np.ones((4, 3))),
        dict(weights=np.ones(4)),
        dict(cells=None),
        dict(extras={"nx": np.zeros(4), "ny": np.zeros(4), "nz": -np.ones(4)}),
    ],
)
def test_units_basis_topology_sampling_support_and_normal_block_delta(change):
    a = replace(tetra(), extras={"nx": np.zeros(4), "ny": np.zeros(4), "nz": np.ones(4)})
    b = replace(a, **change).validate()
    info, plots = service.calculate(selection(), SA, SB, a, b)
    assert info["match"] == "Incompatible" and info["reason"] and not info["mapping"]
    assert set(plots) == {"a", "b"}


def test_missing_points_or_coincident_duplicate_samples_never_silently_match():
    a = tetra()
    altered = a.xyz.copy()
    altered[2] = altered[0]
    b = replace(a, xyz=altered, points=altered).validate()
    with pytest.raises(compare.Mismatch):
        compare.match(a, b)
    with pytest.raises(compare.Mismatch):
        compare.match(b, replace(b, values=b.values[::-1]))
    moved = a.xyz.copy()
    moved[0, 0] += 1e-3
    with pytest.raises(compare.Mismatch):
        compare.match(a, replace(a, xyz=moved, points=moved))


def test_remesh_can_compare_aggregates_only_with_step_identity(tmp_path):
    case_a, case_b = tmp_path.resolve() / "A", tmp_path.resolve() / "B"
    sa, sb = dict(SA, case_dir=case_a), dict(SB, case_dir=case_b)
    a = tetra()
    points = np.vstack((a.points, a.points.mean(0)))
    b = Field(
        points,
        [300, 301, 302, 303, 301.5],
        "K",
        "node",
        topology="remeshed",
        cells=np.column_stack((a.triangles, np.full(4, 4))),
        triangles=a.triangles,
    ).validate()
    for case in (case_a, case_b):
        case.mkdir()
        (case / "step.json").write_text(json.dumps({"sha256": "d" * 64}))
    info, plots = service.calculate(selection(), sa, sb, a, b)
    assert info["match"] == "Geometry match" and not info["mapping"]
    assert "delta" not in plots
    (case_b / "step.json").write_text(json.dumps({"sha256": "e" * 64}))
    info, plots = service.calculate(selection(), sa, sb, a, b)
    assert info["match"] == "Incompatible" and "delta" not in plots
    (case_b / "step.json").unlink()
    info, plots = service.calculate(selection(), sa, sb, a, b)
    assert info["match"] == "Incompatible" and "delta" not in plots


def test_cross_solver_only_matching_parent_projection_temperatures():
    a = tetra()
    b = replace(a, topology="mechanical body")
    parent, child = dict(SA, solver=catalog.CFD), dict(SB, parent=A)
    for x, y, ax, by in [(parent, child, a, b), (child, parent, b, a)]:
        for plane, count in [(None, 4), ((0, 0, 1, None), 3)]:
            info, plots = service.calculate(selection(plane=plane), x, y, ax, by)
            assert info["match"] == "Exact match"
            np.testing.assert_array_equal(plots["delta"].values, np.zeros(count))
    for q, sb, candidate in [
        (selection(), SB, b),
        (selection(), child, replace(b, values=b.values + 0.001)),
        (selection(field="vm"), child, b),
        (selection(region="fluid:Air"), child, b),
        (selection(), child, replace(b, location="cell")),
    ]:
        info, plots = service.calculate(q, parent, sb, a, candidate)
        assert info["match"] == "Incompatible" and "delta" not in plots


def test_different_conditions_and_unverified_origin_are_explicit(monkeypatch, tmp_path):
    # Only the source catalog and adapters are synthetic. Exercise Service.view
    # and its actual condition/status policy on an otherwise valid match.
    svc = service.Service(lambda: tmp_path.resolve(), capacity=0)
    sources = {
        A: dict(SA, conditions={"inlet_K": 298.0, "supports": []}, status="Accepted", warnings=[]),
        B: dict(
            SB,
            conditions={"inlet_K": 300.0, "supports": ["pinned"]},
            status="Demo",
            warnings=["Reference only."],
        ),
    }
    monkeypatch.setattr(svc, "records", lambda: sources)
    monkeypatch.setattr(service, "stamp", lambda _src: ())
    monkeypatch.setattr(svc, "describe", lambda x: x)
    monkeypatch.setattr(svc, "field", lambda _src, _q: tetra())
    info, plots, _ = svc.view(selection())
    assert info["match"] == "Exact match" and "delta" in plots
    summary = " ".join(info["conditions"])
    assert "inlet_K" in summary and "supports" in summary
    warnings = " ".join(info["warnings"])
    assert "Exploratory" in warnings and "Demo" in warnings and "Reference only" in warnings
    assert service.differences({}, {})
    assert not service.differences(sources[A]["conditions"], sources[A]["conditions"])


def test_vector_rotation_magnitude_delta_and_resultant_integral_are_distinct():
    def shear(v):
        x = np.array(v, dtype=float)
        vec = np.column_stack((x, np.zeros((2, 2))))
        return Field(
            [[0, 0, 0], [1, 0, 0]],
            abs(x),
            "MPa",
            "node",
            weights=[3, 3],
            vectors=vec,
            extras=dict(
                shear=abs(x), shear_x=x, shear_y=vec[:, 1], shear_z=vec[:, 2], normal_force_N=np.array([1, 2])
            ),
        ).validate()

    a, b = shear([10, -10]), shear([-10, 10])
    info, plots = service.calculate(selection(field="shear"), SA, SB, a, b)
    assert info["match"] == "Exact match"
    d = plots["delta"]
    np.testing.assert_array_equal(d.values, [0.0, 0.0])
    np.testing.assert_array_equal(d.vectors[:, 0], [-20.0, 20.0])
    np.testing.assert_array_equal(d.extras["shear_vector_change"], [20.0, 20.0])
    np.testing.assert_array_equal(d.extras["vector_change_magnitude"], [20.0, 20.0])
    np.testing.assert_array_equal(compare.subtract(b, a).vectors, -d.vectors)
    np.testing.assert_array_equal(compare.subtract(a, a).vectors, np.zeros((2, 3)))
    assert compare.stats(d)["maxVector"] == 20
    stats = compare.stats(a)
    assert stats["mean"] == 10 and stats["normalForce_N"] == 3.0 and stats["shearForce_N"] == 0.0


def test_weighted_first_crossing_fraction_coverage_and_flux_integral():
    f = replace(
        tetra(), values=np.array([4.0, 0.0, 1.0, -1.0]), weights=np.array([1.0, 94.0, 4.0, 1.0]), unit="W/m²"
    )
    stats = compare.stats(f)
    assert (stats["p95"], stats["p99"]) == (0.0, 1.0)
    assert (stats["negative"], stats["zero"], stats["positive"]) == (1.0, 94.0, 5.0)
    assert stats["mean"] == pytest.approx(0.07) and stats["coverage"] == 100.0
    assert stats["integral"] == pytest.approx(7.0e-6) and stats["integralUnit"] == "W"
    no_weights = compare.stats(replace(f, weights=None))
    for key in ("mean", "p95", "p99", "integral", "totalWeight", "positive", "negative", "zero"):
        assert no_weights[key] is None
    a = replace(f, unit="%", values=np.full(4, 20.0))
    b = replace(f, unit="%", values=np.full(4, 35.0))
    delta = compare.subtract(a, b)
    assert delta.unit == "pp"
    np.testing.assert_array_equal(delta.values, np.full(4, 15.0))


def test_moving_hotspot_manifest_keeps_the_two_different_peak_definitions():
    q = selection()
    a = tetra([340.0, 300.0, 301.0, 302.0])
    b = tetra([305.0, 312.0, 301.0, 338.0])
    info, plots = service.calculate(q, SA, SB, a, b)
    output = BytesIO()
    export.write(output, q, info, plots, {"a": SA, "b": SB})
    with ZipFile(output) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["peak_difference"] == -2.0
    assert manifest["statistics"]["delta"]["max"] == 36.0
    assert manifest["statistics"]["delta"]["maxXYZ"] == [0.0, 0.0, 1.0]
    assert manifest["statistics"]["a"]["maxId"] == 1
    assert manifest["statistics"]["b"]["maxId"] == 4
    reverse = compare.subtract(b, a)
    np.testing.assert_array_equal(reverse.values, -plots["delta"].values)


def test_section_match_preserves_reference_edge_ids_and_delta():
    a = tetra()
    info, plots = service.calculate(
        selection(plane=(0.0, 0.0, 1.0, None)), SA, SB, a, replace(a, values=a.values + 10.0)
    )
    assert info["offset"] == 0.5
    delta = plots["delta"]
    np.testing.assert_allclose(delta.values, 10.0)
    for key in ("edge_start", "edge_end", "edge_fraction"):
        np.testing.assert_array_equal(delta.extras[key], plots["a"].extras[key])
    assert compare.stats(delta)["totalWeight"] == pytest.approx(1 / 8)


def test_section_treats_a_nearly_coplanar_vertex_once_at_mapping_resolution():
    # A CAD node less than 1e-8 mm from the cut produced two near-coincident
    # edge samples in the mid-plane of example assembly chip B.
    points = np.array([[0.0, 0.0, -1e-10], [1.0, 0.0, 1.0], [0.0, 1.0, 1.0], [0.0, 0.0, -1.0]])
    a = replace(tetra(), points=points, xyz=points)
    info, plots = service.calculate(
        selection(plane=(0.0, 0.0, 1.0, 0.0)), SA, SB, a, replace(a, values=a.values + 3.0)
    )
    assert info["match"] == "Exact match"
    delta = plots["delta"]
    assert len(delta.values) == 3
    np.testing.assert_allclose(delta.values, 3.0)
    np.testing.assert_allclose(delta.xyz[:, 2], 0.0, atol=1e-14)
    assert np.count_nonzero(delta.ids == a.ids[0]) == 1
    assert a.xyz[0, 2] == -1e-10
