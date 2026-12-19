"""CalculiX archive, element tensor, interface and node-star contracts."""

import csv
import json
import shutil
from hashlib import sha256
from io import BytesIO, StringIO
from zipfile import ZipFile

import numpy as np
import pytest

from gui.analyzer import catalog, ccx
from gui.analyzer.section import section

from .test_analyzer_routes import BASE, client


def _hash(path):
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def archive(tmp_path):
    root = tmp_path.resolve() / "case" / "mechanics" / "example"
    root.mkdir(parents=True)
    (root / "recheck").mkdir()
    case = root.parents[1]
    step = case / "step.json"
    step.write_text(json.dumps(dict(solids=[dict(name="Lower", id=1), dict(name="Upper", id=2)])))
    # Triangular area 3, barycentric centre at the origin. The common load
    # direction q=(.75,0,1) passes through both tips. V ∇N_i · q = ±1/3,
    # so a uniaxial stress 12 q q^T gives each node force ±[3, 0, 4] N.
    points = np.array([[-1, -1, 0], [1, -1, 0], [0, 2, 0], [-0.75, 0, -1], [1.5, 0, 2]])
    c, s = np.cos(0.3), np.sin(0.3)
    rotation = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
    arrays = dict(
        points=points,
        cells=np.array([[0, 1, 2, 3], [0, 1, 2, 4]]),
        entity=np.array([1, 2]),
        U=points @ rotation.T - points + [0.1, 0.2, 0.3],
        T=np.arange(5.0) + 295.15,
        vd=np.array([0.0, 0.8]),
        S=np.tile([6.75, 0, 12, 0, 0, 9], (2, 1)),
        E=np.tile([0.0, 0, 0, 0, 0, 2e-5], (2, 1)),
        fixed=np.empty((0, 3)),
    )
    settings = dict(
        materials={"1": {}, "2": {}},
        supports=[],
        contact=None,
        basis="engineering",
        reference_K=293.15,
        steps=[1.0],
    )
    src = dict(folder=root, case_dir=case, case=case.name, stage="result")

    def write():
        np.savez(root / "fields.npz", **arrays)
        np.savez(root / "recheck" / "fields.npz", **dict(arrays, T=arrays["T"] + 1.0))
        files = {name: _hash(root / name) for name in ("fields.npz", "recheck/fields.npz")}
        report = dict(
            id=root.name,
            case=case.name,
            prediction={"peak_K": 299.15},
            verification={"metrics": {"peak_K": 300.15}},
            request=dict(settings=settings),
            files=files,
            inputs={"step.json": _hash(step)},
        )
        (root / "analysis.json").write_text(json.dumps(report))
        return src

    return write, arrays, settings


def _interfaces(src):
    return [r for r in ccx.describe(src)["regions"] if r["kind"] == "interface"]


def test_force_decomposition_on_both_sides(archive):
    write, arrays, _ = archive
    src = write()
    (region,) = _interfaces(src)
    assert region["sides"] == ["Lower", "Upper"]
    assert region["area_mm2"] == 3 and region["nodes"] == 3 and region["coverage"] == 1
    assert region["fields"][0]["id"] == "normal"
    for sign, side in [(1, 0), (-1, 1)]:

        def get(k):
            return ccx.load(src, region["id"], k, side).validate()

        normal, shear, traction = map(get, ("normal", "shear", "traction"))
        np.testing.assert_allclose(normal.values, 4.0)
        np.testing.assert_allclose(normal.vectors, shear.vectors)
        np.testing.assert_allclose(shear.values, 3.0)
        np.testing.assert_allclose(traction.values, 5.0)
        np.testing.assert_allclose(traction.vectors, np.tile([3.0, 0.0, 4.0], (3, 1)) * sign)
        np.testing.assert_allclose(shear.vectors, np.tile([3.0, 0.0, 0.0], (3, 1)) * sign)
        np.testing.assert_allclose(normal.weights, 1.0)
        np.testing.assert_allclose(normal.extras["nz"], sign)
        np.testing.assert_allclose(normal.extras["residual_N"], 0, atol=1e-14)
        np.testing.assert_allclose(normal.extras["Fx_N"].sum(), 9 * sign)
        np.testing.assert_allclose(normal.extras["normal_force_N"].sum(), 12)
        np.testing.assert_allclose(get("warp").values, 0, atol=1e-10)
        np.testing.assert_allclose(get("vd").values, 80 * side)
    arrays["S"] *= -1
    np.testing.assert_allclose(ccx.load(write(), region["id"], "normal").values, -4.0)


def test_stress_strain_components_and_body_sampling(archive):
    write, a, _ = archive
    src = write()

    def get(k):
        return ccx.load(src, "body:Lower", k).validate()

    for key, value in {
        "vm": 18.75,
        "principal": 18.75,
        "minimum": 0.0,
        "Sxx": 6.75,
        "Syy": 0.0,
        "Szz": 12.0,
        "Sxy": 0.0,
        "Syz": 0.0,
        "Sxz": 9.0,
        "Exz": 20.0,
        "Eyz": 0.0,
        "gamma_xz": 40.0,
        "strain": 40 / np.sqrt(3),
    }.items():
        f = get(key)
        assert f.location == "cell" and f.ids[0] == 1 and len(f.triangles) == 4
        np.testing.assert_allclose(f.values, value, atol=1e-12)
        np.testing.assert_allclose(f.weights, 1.0)
        assert not f.samples.any()
    a["S"][0] = [0.0, 0.0, 0.0, 0.0, 8.0, 0.0]
    write()
    for key, value in {
        "vm": 8 * np.sqrt(3),
        "principal": 8.0,
        "minimum": -8.0,
        "Syz": 8.0,
        "Sxz": 0.0,
    }.items():
        np.testing.assert_allclose(get(key).values, value)
    np.testing.assert_allclose(get("rise").values, [2, 3, 4, 5])
    np.testing.assert_allclose(get("U").vectors, a["U"][:4] * 1000)
    np.testing.assert_allclose(get("U").values, np.linalg.norm(a["U"][:4], axis=1) * 1000)
    np.testing.assert_allclose(get("Uz").values, a["U"][:4, 2] * 1000)
    assert get("U").weights.sum() == pytest.approx(1)
    np.testing.assert_array_equal(get("T").ids, [1, 2, 3, 4])
    src["stage"] = "recheck"
    assert ccx.describe(src)["metrics"]["peak_K"] == 300.15
    np.testing.assert_allclose(get("rise").values, [3, 4, 5, 6])


def test_section_displacement_interpolates_components_before_magnitude(archive):
    write, arrays, _ = archive
    arrays["U"][:] = [0.001, 0, 0]
    arrays["U"][3] *= -1
    original = ccx.load(write(), "body:Lower", "U")
    cut, _ = section(original, [0, 0, 1, -0.5])
    assert cut.unit == "µm"
    np.testing.assert_array_equal(original.values, 1.0)
    np.testing.assert_allclose(cut.values, 0.0, atol=1e-14)
    np.testing.assert_allclose(cut.vectors, 0.0, atol=1e-14)
    np.testing.assert_allclose(cut.extras["edge_fraction"], 0.5)


def test_slice_stress_fields_require_volume_tensor_and_plane(archive, tmp_path, monkeypatch):
    write, arrays, _ = archive
    key = "a" * 64
    src = dict(write(), id=key, solver=catalog.CCX, status="Accepted")
    monkeypatch.setattr(catalog, "sources", lambda root: {key: src})
    q = dict(a=key, field="slice_normal", region="body:Lower")
    with client(tmp_path) as c:
        regions = c.get(BASE + "source/" + key).json()["regions"]
        for r in regions:
            assert not {field["id"] for field in r["fields"]}.intersection(ccx.SLICE_STRESS)
            if r["kind"] == "body":
                assert [f["id"] for f in r["sliceFields"]] == list(ccx.SLICE_STRESS)
                assert all(f["unit"] == "MPa" and f["vector"] for f in r["sliceFields"])
            else:
                assert "sliceFields" not in r
        plane = [0, 0, 1, -0.5]
        assert c.post(BASE + "view", json=dict(q, plane=plane)).status_code == 200
        # Cached tensors cannot appear as an unsliced scalar or as a bonded result.
        assert c.post(BASE + "view", json=q).status_code == 422
        surface = next(r for r in regions if r["kind"] == "interface")
        assert c.post(BASE + "view", json=dict(q, plane=plane, region=surface["id"])).status_code == 422
        outside = c.post(BASE + "view", json=dict(q, plane=plane, region="body:Upper"))
        assert outside.status_code == 422
        assert outside.json()["detail"] == "Plane does not cut a nonzero area in this region."
        overview = c.post(
            BASE + "overview", json=dict(q, plane=plane, regions=["body:Upper", q["region"], "body:Absent"])
        ).json()
        assert [row["region"] for row in overview["regions"]] == [q["region"]]
        assert len(overview["issues"]) == 1 and "body:Absent" in overview["issues"][0]
        del arrays["S"]
        write()
        assert all("sliceFields" not in r for r in c.get(BASE + "source/" + key).json()["regions"])
        assert c.post(BASE + "view", json=dict(q, plane=plane)).status_code == 422


def test_slice_stress_normals_and_full_tensor(archive, tmp_path, monkeypatch):
    write, arrays, _ = archive
    key = "a" * 64
    arrays["S"][0] = [1.0, 2.0, 3.0, -4.0, -5.0, 6.0]
    src = dict(write(), id=key, solver=catalog.CCX, status="Accepted")
    monkeypatch.setattr(catalog, "sources", lambda root: {key: src})
    q = dict(a=key, field="slice_traction", region="body:Lower")
    tensor = np.array([[1, -4, 6], [-4, 2, -5], [6, -5, 3]])
    with client(tmp_path) as c:
        for n in ([2, 0, 0], [0, -3, 0], [1, 2, 3], [-1, -2, -3]):
            reply = c.post(BASE + "view", json=dict(q, plane=[*n, None])).json()["a"]
            unit = n / np.linalg.norm(n)
            traction = tensor @ unit
            normal = traction @ unit
            shear = traction - normal * unit
            np.testing.assert_allclose(reply["vectors"], [traction])
            np.testing.assert_allclose(reply["values"], np.linalg.norm(traction))
            np.testing.assert_allclose(reply["extras"]["normal"], normal)
            np.testing.assert_allclose(reply["extras"]["shear"], np.linalg.norm(shear))
            assert reply["ids"] == [1] and reply["location"] == "face"
        arrays["S"][0] = [-30, -30, -30, 0, 0, 0]
        write()
        hydrostatic = c.post(
            BASE + "view", json=dict(q, field="slice_normal", plane=[1, -2, 3, None])
        ).json()["a"]
        np.testing.assert_allclose(hydrostatic["values"], -30)
        assert hydrostatic["stats"]["maxVector"] == 0


def test_slice_stress_comparison_summary_and_export(archive, tmp_path, monkeypatch):
    write, arrays, _ = archive
    a, b = "a" * 64, "b" * 64
    first = dict(write(), id=a, solver=catalog.CCX, status="Accepted")
    saved = tmp_path / "A" / "case"
    shutil.copytree(first["case_dir"], saved)
    first.update(case_dir=saved, folder=saved / "mechanics" / "example")
    arrays["S"] *= -1
    second = dict(write(), id=b, solver=catalog.CCX, status="Accepted")
    monkeypatch.setattr(catalog, "sources", lambda root: {a: first, b: second})
    q = dict(a=a, b=b, region="body:Lower", plane=[0, 0, 1, -0.5])
    with client(tmp_path) as c:
        for field, scalar, vec, diff in (
            ("slice_normal", 12, [9, 0, 0], -24),
            ("slice_shear", 9, [9, 0, 0], 0),
            ("slice_traction", 15, [9, 0, 12], 0),
        ):
            q["field"] = field
            view = c.post(BASE + "view", json=q).json()
            assert view["match"] == "Exact match"
            assert view["a"]["values"] == [scalar] and view["delta"]["values"] == [diff]
            assert view["a"]["vectors"] == [vec]
            np.testing.assert_array_equal(view["delta"]["vectors"], -2 * np.array([vec]))
            assert view["a"]["stats"]["normalForce_N"] == pytest.approx(9)
            assert view["a"]["stats"]["shearForce_N"] == pytest.approx(6.75)
            assert view["delta"]["stats"]["normalForce_N"] == pytest.approx(-18)
            assert view["delta"]["stats"]["shearForce_N"] == pytest.approx(13.5)
            overview = c.post(BASE + "overview", json=dict(q, regions=[q["region"]])).json()
            for role in ("a", "b", "delta"):
                stats = overview["regions"][0][role]["stats"]
                assert stats == {k: view[role]["stats"][k] for k in ("min", "max", "maxVector")}
        result = c.post(BASE + "export", json=q)
        with ZipFile(BytesIO(result.content)) as z:
            manifest = json.loads(z.read("manifest.json"))
            assert manifest["selection"]["field"] == "slice_traction"
            assert manifest["statistics"]["a"]["weight"] == "mm²"
            assert manifest["statistics"]["a"]["unit"] == "MPa"
            row, = csv.DictReader(StringIO(z.read("delta.csv").decode()))
            assert row["id"] == row["candidate_id"] == "1"
            assert float(row["weight"]) == pytest.approx(0.75)
            assert float(row["vector_change_magnitude"]) == 30
            assert [float(row[k]) for k in ("value", "vx", "vy", "vz")] == [0, -18, 0, -24]


def test_two_disconnected_patches_same_pair(archive):
    write, a, _ = archive
    for key in ("points", "U", "T", "vd", "S", "E", "entity", "cells"):
        shift = [5, 0, 0] if key == "points" else 5 if key == "cells" else 0
        a[key] = np.concatenate((a[key], a[key] + shift))
    src = write()
    first, second = _interfaces(src)
    assert first["id"] != second["id"] and first["label"] != second["label"]
    for item, x in ((first, 0), (second, 5)):
        q = ccx.load(src, item["id"], "shear")
        np.testing.assert_allclose(q.xyz.mean(0), [x, 0, 0])
        np.testing.assert_allclose(q.values, 3.0)


def test_renumbered_nodes_and_cells_preserve_topology(archive):
    write, a, _ = archive
    (region,) = _interfaces(write())
    before = ccx.load(write(), region["id"], "normal")
    order = [3, 2, 4, 1, 0]
    for key in ("U", "T", "points"):
        a[key] = a[key][order]
    for key in ("vd", "S", "E", "entity", "cells"):
        a[key] = a[key][::-1]
    a["cells"] = np.argsort(order)[a["cells"]][:, ::-1]
    after = ccx.load(write(), region["id"], "normal")
    assert before.topology == after.topology
    np.testing.assert_allclose(before.values, after.values)
    np.testing.assert_allclose(before.vectors, after.vectors)
    a["points"][0, 0] -= 1.0
    changed = ccx.load(write(), region["id"], "Szz")
    assert before.topology != changed.topology


def test_restraint_external_load_and_missing_results_disable_force(archive):
    write, a, settings = archive
    a["fixed"] = np.array([[1.0, 2.0, 0.0]])
    (r,) = _interfaces(write())
    assert r["coverage"] == pytest.approx(2 / 3)
    assert "normal" not in {f["id"] for f in r["fields"]}
    with pytest.raises(ValueError, match="junction"):
        ccx.load(write(), r["id"], "normal")
    a["fixed"] = np.empty((0, 3))
    settings["supports"] = [{"type": "pressure"}]
    assert _interfaces(write())[0]["coverage"] == 0
    settings["supports"] = []
    a["S"][0, 0] += 3
    with pytest.raises(ValueError, match="Unbalanced"):
        ccx.load(write(), r["id"], "normal")
    del a["S"]
    settings["reference_K"] = None
    (r,) = _interfaces(write())
    assert r["coverage"] == 0
    assert {"T", "U", "Exx"} <= {f["id"] for f in r["fields"]}
    assert not {"rise", "vm", "normal"}.intersection(f["id"] for f in r["fields"])


def test_split_contact_is_not_a_bonded_interface(archive):
    write, a, settings = archive
    settings["contact"] = {"type": "split"}
    for key in ("T", "U", "points"):
        a[key] = np.concatenate((a[key], a[key][:3]))
    a["cells"][1, :3] = [5, 6, 7]
    src = write()
    assert not _interfaces(src)
    surfaces = [r for r in ccx.describe(src)["regions"] if r["kind"] == "surface"]
    assert len(surfaces) == 8
    for r in surfaces:
        assert not {"traction", "normal", "shear"}.intersection(f["id"] for f in r["fields"])
        assert ccx.load(src, r["id"], "T").validate().weights.sum() == pytest.approx(r["area_mm2"])


def test_corruption_or_wrong_archive_fails_closed(archive):
    write, a, _ = archive
    src = write()
    (src["folder"] / "fields.npz").write_bytes(b"altered")
    with pytest.raises(ValueError, match="Changed fields"):
        ccx.describe(src)
    with pytest.raises(ValueError, match="identity"):
        ccx.describe(dict(write(), case="other"))
    a["T"][0] = np.nan
    with pytest.raises(ValueError, match="Non-finite"):
        ccx.describe(write())
    a["T"][0] = 300.0
    a["entity"] = np.array([1, 2], dtype=object)
    with pytest.raises(ValueError, match="dtype"):
        ccx.describe(write())
    a["entity"] = np.array([1, 2])
    a["cells"][1, 0] = -1
    with pytest.raises(ValueError, match="connectivity"):
        ccx.describe(write())


def test_temperature_flux_keeps_sides_and_checks_transfer(archive):
    from gui.analyzer import export
    from gui.analyzer.compare import subtract
    from gui.analyzer.service import Selection

    write, a, _ = archive
    a["T"] = 310. - 2 * a["points"][:, 2]
    src = write()
    case = src["case_dir"]
    root = case / "cht-workflow" / "112233445566"
    solid = root / "baseline" / "transfer-v1" / "solid.npz"
    solid.parent.mkdir(parents=True)
    np.savez(solid, points_mm=a["points"], tetrahedra=a["cells"], entity=a["entity"],
             nodes_K=a["T"], fraction=a["vd"], kappa=[2., 7.])
    binding = root / "binding.json"
    binding.write_text(json.dumps(dict(tags=dict(lo=1, hi=2))))
    snapshot = root / "baseline" / "input-snapshot.json"
    snapshot.write_text(json.dumps(dict(materials=dict(lo=dict(k=[2]*3), hi=dict(k=[7]*3)))))
    report = src["folder"] / "analysis.json"
    info = json.loads(report.read_text())
    info["request"]["source"] = "baseline"
    info["inputs"].update({str(k.relative_to(case)): _hash(k) for k in (solid, binding, snapshot)})
    report.write_text(json.dumps(info))
    (surface,) = _interfaces(src)
    for side, expected in [(0, 4000.), (1, 14000.)]:
        field = ccx.load(src, surface["id"], "T_flux", side).validate()
        assert np.allclose(field.vectors, [0, 0, expected])
    field = ccx.load(src, "body:Upper", "T_flux").validate()
    cut, _ = section(field, [0, 0, 1, 1.0])
    assert np.allclose(cut.vectors, [0, 0, 14000]) and np.allclose(cut.values, 308)
    delta = subtract(cut, cut)
    assert delta.vector_unit == "W/m²" and not np.any(delta.vectors)
    out = export.display({}, {"a": cut})["a"]
    assert out["vectorUnit"] == "W/m²" and out["unit"] == "K"
    buf = BytesIO()
    export.write(buf, Selection(a="a"*64, region="body:Upper", field="T_flux"), {}, {"a": cut}, {})
    with ZipFile(buf) as z:
        row = next(csv.DictReader(StringIO(z.read("a.csv").decode())))
        assert float(row["q_magnitude_W_m2"]) == pytest.approx(14000.)
        assert float(row["qz_W_m2"]) == pytest.approx(14000.)
    solid.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="Changed thermal transfer"):
        ccx.load(src, "body:Upper", "T_flux")
    assert ccx.load(src, "body:Upper", "T").vectors is None


def test_shared_result_can_exceed_step_generator_limit():
    from gui.analyzer.ccx_source import _mesh
    cells = np.broadcast_to(np.arange(4), (455675, 4))
    arrays = dict(points=np.vstack((np.zeros(3), np.eye(3))), cells=cells, entity=np.ones(len(cells), int))
    assert len(_mesh(arrays).tetrahedra) == 455675
    with pytest.raises(ValueError, match="connectivity"):
        _mesh(dict(arrays, cells=cells + 1))


def test_structural_reuse_requires_identical_mesh_and_valid_archive(archive):
    from gui.analyzer import ccx_source, field_cache

    write, arrays, _ = archive
    src = write()
    first = ccx_source.read(src)
    arrays["S"] *= 3
    second = ccx_source.read(write(), [first])
    assert first.mesh_key is second.mesh_key and first.patches is second.patches
    np.testing.assert_array_equal(first.fields["S"] * 3, second.fields["S"])
    assert sum(dict(field_cache.buffers((first, second))).values()) < sum(
        sum(dict(field_cache.buffers(ds)).values()) for ds in (first, second)
    )
    arrays["points"][3, 2] -= .125
    third = ccx_source.read(write(), [first, second])
    assert third.mesh_key is not first.mesh_key
    (src["folder"] / "fields.npz").write_bytes(b"bad")
    with pytest.raises(ValueError, match="Changed"):
        ccx_source.read(src, [first, second, third])


def test_full_and_slice_api(archive, tmp_path, monkeypatch):
    write, arrays, _ = archive
    arrays["S"][1, 0] = -6.75
    key = "a" * 64
    src = dict(write(), id=key, solver=catalog.CCX, status="Accepted")
    monkeypatch.setattr(catalog, "sources", lambda root: {key: src})
    with client(tmp_path) as c:
        url = BASE + "distribution"
        rev = c.get(BASE + "source/" + key).json()["revision"]
        q = dict(a=key, field="vm", region="body:Lower")
        body = dict(selection=q, regions=["body:Lower", "body:Upper"], revision=dict(a=rev, b=None))
        row = c.post(url, json=body).json()["a"]
        # The two tetrahedra have volumes 1 and 2 mm³.
        assert row["total"] == pytest.approx(3)
        assert row["axes"]["X"]["mean"] == pytest.approx(-2.25)
        assert row["axes"]["X"]["radius"] == pytest.approx(13.5 * np.sqrt(2))
        assert c.post(url, json=dict(body, revision={})).status_code == 422
        assert c.post(url, json=body, headers={"origin": "https://example.org"}).status_code == 403
        q.update(plane=[0, 0, 1, -0.5], overlay="displacement")
        body.update(regions=["body:Lower"])
        cut = c.post(url, json=body).json()["a"]
        assert cut["weight"] == "mm²" and cut["axisUnit"] == "µm"
        assert c.post(url, json=dict(body, basis=[[1, 0, 0], [0, 0, 1]])).status_code == 422
