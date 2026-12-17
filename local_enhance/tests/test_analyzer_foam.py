"""OpenFOAM reader tests. Pass THEGO_ANALYZER_FIXTURES to use isolated project copies."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest

from .analyzer_reference import fixture_name, reference
from gui.analyzer import foam
from gui.analyzer.compare import match, subtract
from gui.analyzer.foam_source import npz
from optimizer.cht.analyzer_mesh import area_average, native_mesh, read_field
from optimizer.cht.analyzer_vtu import HEX, TET


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


def _mesh(root, hexa=False):
    points = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]
    if hexa:
        points = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]
    faces = HEX if hexa else TET
    items = {
        "points": ["(" + " ".join(str(c / 1000) for c in p) + ")" for p in points],
        "faces": [f"{len(face)}(" + " ".join(str(c) for c in face) + ")" for face in faces],
        "owner": ["0"] * len(faces),
        "neighbour": [],
    }
    root.mkdir(parents=True)
    result = {}
    for key, rows in items.items():
        result[key] = root / key
        result[key].write_text(f"{len(rows)}\n(\n" + "\n".join(rows) + "\n)\n")
    (root / "boundary").write_text(
        "FoamFile {}\n1\n(\nwall\n{type wall; startFace 0; nFaces " + str(len(faces)) + ";}\n)"
    )
    return result


def _field(folder, key, dims, value, patch):
    folder.mkdir(parents=True, exist_ok=True)
    cls = "volVectorField" if key == "U" else "volScalarField"
    (folder / key).write_text(
        f"FoamFile {{ format ascii; object {key}; class {cls}; "
        f'location "{folder.parent.name}/{folder.name}"; }}\ndimensions [{dims}];\n'
        f"internalField uniform {value};\nboundaryField\n{{\nwall\n{{ {patch} }}\n}}"
    )


@pytest.mark.parametrize("hexa", [False, True])
def test_native_geometry_and_owner_ids(tmp_path, hexa):
    files = _mesh(tmp_path / "polyMesh", hexa)
    group = dict(wall=dict(type="wall", startFace=0, nFaces=6 if hexa else 4))
    obj = native_mesh(files, group, 1)
    assert obj.weights[0] == pytest.approx(1 if hexa else 1 / 6)
    assert np.allclose(obj.xyz, 0.5 if hexa else 0.25)
    assert obj.cells.shape == (1, 8 if hexa else 4)
    assert len(obj.surface) == (12 if hexa else 4)
    assert (obj.samples == 0).all()
    # Renumber nodes and rotate the local ordering of each face.
    lines = files["points"].read_text().splitlines()
    lines[2:-1] = lines[2:-1][::-1]
    files["points"].write_text("\n".join(lines))
    remapped = np.roll((7 - HEX) if hexa else (3 - TET), 1, axis=1)
    lines = [f"{len(face)}(" + " ".join(str(c) for c in face) + ")" for face in remapped[::-1]]
    files["faces"].write_text(f"{len(lines)}\n(\n" + "\n".join(lines) + "\n)\n")
    assert native_mesh(files, group, 1).topology == obj.topology
    with pytest.raises(ValueError):
        native_mesh(files, group, 2)


def test_pressure_units_port_and_stale_fields(tmp_path):
    assert area_average([8.0, 2.0], [3.0, 1.0]) == pytest.approx(6.5)
    with pytest.raises(ValueError):
        area_average([8.0, 2.0], [3.0, 0.0])
    folder = tmp_path / "12" / "air"
    _field(folder, "p", "0 2 -2 0 0 0 0", "1", "value uniform 2;")
    with pytest.raises(ValueError, match="dimensions"):
        read_field(folder / "p", 1)
    _field(folder, "p", "1 -1 -2 0 0 0 0", "101325", "value nonuniform List<scalar> 2(8 2);")
    assert read_field(folder / "p", 1)[0] == 101325
    assert tuple(read_field(folder / "p", 2, "wall")) == (8, 2)
    with pytest.raises(ValueError):
        read_field(folder / "p", 3, "wall")
    (folder / "p").write_text((folder / "p").read_text().replace("12/air", "11/air"))
    with pytest.raises(ValueError, match="step"):
        read_field(folder / "p", 1)


def test_bad_npz_and_wrong_units(tmp_path):
    p = tmp_path / "solid.npz"
    np.savez(p, points_mm=np.array([{"a": 2}], dtype=object))
    with pytest.raises(ValueError, match="shape or type"):
        npz(p, ["points_mm"])


def _shared_fixture(case, stage):
    root = case / "cht-workflow" / "112233445566"
    work = root / stage
    _write(case / "step.json", dict(sha256="abc"))
    _write(
        work / "audit.json",
        dict(
            iteration=12,
            accepted=False,
            mesh_sha256="def",
            radiation_W=0,
            convection_W=(1.5 + np.sqrt(3) / 2) * 10e-6,
        ),
    )
    _write(work / "input-snapshot.json", dict(conditions=dict(radiation=False), mesh_sha256="def"))
    points = np.vstack([np.zeros(3), np.eye(3)])
    area = np.array([0.5, np.sqrt(3) / 2, 0.5, 0.5]) * 1e-6
    # Put one solid tetrahedron outside each face of the coolant tetrahedron.
    # Fluid and solid therefore face opposite directions at each wet patch.
    centers = points[TET].mean(axis=1)
    tips = centers + (centers - points.mean(axis=0))
    np.savez(
        root / "mother.npz",
        points_mm=np.vstack([points, tips]),
        entity=[1] * 4,
        tetrahedra=np.column_stack([TET, np.arange(4, 8)]),
    )
    _write(
        root / "binding.json",
        dict(
            mesh_kind="shared-tet",
            cell_counts=dict(coolant=1),
            tags=dict(coolant=2, plate=1),
            air="coolant",
            solids=["plate"],
            source_sha256="abc",
            mesh_sha256="def",
            has_ports=False,
            mother_sha256=hashlib.sha256((root / "mother.npz").read_bytes()).hexdigest(),
            wet=[dict(patch="wall", solid="plate", solid_patch="plate_to_wall")],
        ),
    )
    _mesh(work / "constant" / "coolant" / "polyMesh")
    fluid = work / "12" / "coolant"
    _field(fluid, "T", "0 0 0 1 0 0 0", "300", "type zeroGradient;")
    _field(fluid, "U", "0 1 -1 0 0 0 0", "(3 4 0)", "type noSlip;")
    _field(fluid, "wallHeatFlux", "1 0 -3 0 0 0 0", "0", "value uniform 10;")
    np.savez(root / "wet-addressing.npz", wall_faces=TET, wall_area=area)
    np.savez(
        work / "frozen-wall.npz", wall_faces=TET, areas=area, h=np.arange(1.0, 5.0), tref=np.full(4, 300.0)
    )
    rows = np.column_stack((points[TET].mean(axis=1) * 1e-3, np.arange(1.0, 5.0), np.full(4, 300.0)))
    np.savetxt(work / "wet-wall.csv", rows[::-1], delimiter=",", header="x,y,z,h,Tref", comments="")
    return dict(case_dir=case, stage=stage, folder=work, step=12)


@pytest.mark.parametrize("stage", ["baseline", "verify-problem1", "verify-problem2"])
def test_shared_grid_patch_fields_and_five_column_wall(tmp_path, stage):
    src = _shared_fixture(tmp_path.resolve(), stage)
    assert "pressure_drop_Pa" not in foam.describe(src)["metrics"]
    assert foam.load(src, "fluid:coolant", "speed").values[0] == 5
    assert foam.load(src, "fluid:coolant", "Uy").values[0] == 4
    assert (foam.load(src, "patch:coolant:wall", "T").values == 300).all()
    assert (foam.load(src, "patch:coolant:wall", "U").vectors == 0).all()
    assert (foam.load(src, "wall:all", "q_total").values == 10).all()
    assert (foam.load(src, "wall:all", "q_rad").values == 0).all()
    (src["folder"] / "12" / "coolant" / "wallHeatFlux").unlink()
    with pytest.raises(ValueError, match="Unavailable wall"):
        foam.load(src, "wall:all", "q_conv")
    assert foam.load(src, "wall:all", "h").values.tolist() == [1.0, 2.0, 3.0, 4.0]
    with pytest.raises(ValueError, match="Stale"):
        foam.describe(dict(src, step=13))


@pytest.fixture(scope="module")
def projects():
    root = os.environ.get("THEGO_ANALYZER_FIXTURES")
    if not root:
        pytest.skip("Requires read-only example assembly and SiC fixture copies")
    return Path(root).resolve() / "projects"


def _study(projects, kind="study"):
    ref = reference("thermal")
    case = projects / fixture_name(ref["project"]) / "cases" / fixture_name(ref["case"])
    return case / "cht-workflow" / fixture_name(ref[kind])


def _checkpoint(folder):
    audit = json.loads((folder / "audit.json").read_text())
    return dict(folder=folder, case_dir=folder.parents[2], step=audit["iteration"], stage=folder.name)


def test_ra22_native_fields_mapped_nodes_ports_and_walls(projects):
    ref = reference("thermal")
    study = _study(projects)
    sources = [_checkpoint(study / key) for key in ["baseline", "verify-problem2"]]
    assert [src["step"] for src in sources] == [177, 137]
    for i, src in enumerate(sources):
        metrics = foam.describe(src)["metrics"]
        assert metrics["accepted"] and metrics["input_power_W"] == 6
        assert metrics["thermal_mapping_nodes"] == 18359 and metrics["thermal_mapping_elements"] == 90119
        assert metrics["pressure_drop_Pa"] == pytest.approx(ref["pressure_Pa"][i], abs=1e-6)
        assert metrics["strict_faces"] == 19389 and metrics["mother_faces"] == 6463
        assert foam.load(src, f"solid:{ref['chip']}", "T").values.max() == pytest.approx(
            ref["peak_K"][i], abs=1e-5
        )
        for key, expected in (("q_conv", ref["convection_W"]), ("q_rad", ref["radiation_W"])):
            f = foam.load(src, "wall:all", key)
            assert len(f.values) == 6463
            assert f.values @ f.weights * 1e-6 == pytest.approx(expected[i], abs=1e-6)
        assert len(foam.load(src, "patch:Air_Duct:inlet", "p").values) == 162
    for region, field in (
        (f"body:{ref['lid']}", "T"),
        (f"body:{ref['chip']}", "T"),
        ("fluid:Air_Duct", "T"),
        ("fluid:Air_Duct", "p"),
        ("fluid:Air_Duct", "U"),
    ):
        a, b = [foam.load(src, region, field) for src in sources]
        aligned, status, _ = match(a, b)
        d = subtract(a, aligned)
        assert status == "Exact match"
        if region == f"body:{ref['lid']}":
            assert len(a.values) == 7796 and (d.values > 0).sum() == 2289
            assert d.values.max() == pytest.approx(ref["lid_delta"], abs=1e-5)
            assert aligned.values.max() - a.values.max() == pytest.approx(ref["lid_peak_delta"], abs=1e-5)
        elif region == f"body:{ref['chip']}":
            assert aligned.values.max() - a.values.max() == pytest.approx(ref["chip_peak_delta"], abs=1e-5)
        elif field == "T":
            assert len(a.values) == 47488
            assert [d.values.min(), d.values.max()] == pytest.approx(ref["range_delta"], abs=1e-5)
        elif field == "p":
            assert [a.values[551], b.values[551], d.values[551]] == pytest.approx(
                ref["probe"], abs=1e-5
            )
        elif field == "U":
            assert d.values[34924] == pytest.approx(ref["speed_delta"], abs=1e-7)
            assert np.linalg.norm(d.vectors[34924]) == pytest.approx(ref["vector_delta"], abs=1e-7)


def test_ra24_natural_and_unconverged_archive(projects):
    root = _study(projects, "natural")
    for path in [root / "baseline", root / "verify-problem2", next(root.glob("baseline-archive-*"))]:
        src = _checkpoint(path)
        info = foam.describe(src)
        assert "pressure_drop_Pa" not in info["metrics"] and info["metrics"]["radiation"] == "Off"
        assert info["metrics"]["accepted"] == ("archive" not in src["stage"])
        assert (foam.load(src, "wall:all", "q_rad").values == 0).all()


@pytest.mark.parametrize(
    "case_id,step,count", [(0, 166, 1923608), (1, 230, 719889)]
)
def test_ra24_sic_archive_precision_and_no_pressure(projects, case_id, step, count):
    ref = reference("archives")
    case = projects / fixture_name(ref["project"]) / "cases" / fixture_name(ref["cases"][case_id])
    src = dict(case_dir=case, folder=case / "cht", step=step, stage="legacy")
    r = next(r for r in foam.describe(src)["regions"] if r["id"] == "fluid:coolant")
    assert "p" not in {f["id"] for f in r["fields"]}
    with pytest.raises(ValueError):
        foam.load(src, "fluid:coolant", "p")
    for key in ("T", "speed"):
        q = foam.load(src, "fluid:coolant", key)
        assert len(q.values) == count and "Float32" in q.note and q.weights.min() > 0
        del q


def test_summary_only_and_no_nearest_step_fallback(tmp_path):
    case = tmp_path.resolve()
    work = case / "cht-workflow" / "112233445566" / "baseline"
    src = dict(folder=work, case_dir=case, step=12, stage="baseline")
    _write(case / "step.json", dict(sha256="abc"))
    _write(work / "audit.json", dict(accepted=False, iteration=12, peak_K=321, input_power_W=6))
    _field(work / "13" / "coolant", "T", "0 0 0 1 0 0 0", "305", "type zeroGradient;")
    info = foam.describe(src)
    assert not info["regions"] and info["metrics"]["peak_K"] == 321
    assert any("Only the saved audit" in w for w in info["warnings"])
    assert {p.name for p in foam.package_files(src)} == {"step.json", "audit.json"}
    with pytest.raises(ValueError):
        foam.load(src, "fluid:coolant", "T")


def test_missing_frame_leaves_solid_fields_and_cache_paths(tmp_path):
    from gui.analyzer.foam_source import dependency_paths

    src = _shared_fixture(tmp_path.resolve(), "verify-problem1")
    work = src["folder"]
    binding = work.parent / "binding.json"
    data = json.loads(binding.read_text())
    data["cell_counts"]["plate"] = 1
    _write(binding, data)
    _mesh(work / "constant" / "plate" / "polyMesh")
    _field(work / "12" / "plate", "T", "0 0 0 1 0 0 0", "313", "type zeroGradient;")
    original = work / "12" / "coolant"
    original.rename(work / "12" / "unrelated")
    regions = foam.describe(src)["regions"]
    assert "fluid:coolant" not in {r["id"] for r in regions}
    assert "solid:plate" in {r["id"] for r in regions}
    assert (original / "T") in dependency_paths(src)
    assert foam.load(src, "solid:plate", "T").values[0] == 313
    with pytest.raises(ValueError, match="not saved"):
        foam.load(src, "fluid:coolant", "T")
    assert all("unrelated" not in p.parts for p in foam.package_files(src))


def test_shared_radiation_and_wall_sign(tmp_path):
    src = _shared_fixture(tmp_path.resolve(), "verify-problem2")
    work = src["folder"]
    for filename in ("audit.json", "input-snapshot.json"):
        data = json.loads((work / filename).read_text())
        if filename == "audit.json":
            data["radiation_W"] = data["convection_W"] * 0.5
        else:
            data["conditions"]["radiation"] = True
        _write(work / filename, data)
    _field(work / "12" / "coolant", "qr", "1 0 -3 0 0 0 0", "0", "value uniform -5;")
    assert np.allclose(foam.load(src, "wall:plate", "q_total").values, 15)
    assert "linearized radiation" in foam.load(src, "wall:all", "h").basis
    (work / "12" / "coolant" / "qr").unlink()
    assert np.allclose(foam.load(src, "wall:plate", "q_conv").values, 10)
    with pytest.raises(ValueError):
        foam.load(src, "wall:plate", "q_rad")


def test_cross_case_and_symlink_rejection(tmp_path):
    from gui.analyzer.foam_source import dependency_paths

    src = _shared_fixture(tmp_path.resolve() / "case", "baseline")
    for wrong in [
        dict(case_dir=tmp_path.resolve()),
        dict(study="dddddddddddd"),
        dict(stage="verify-problem2"),
    ]:
        with pytest.raises(ValueError, match="mismatch"):
            foam.describe(dict(src, **wrong))
    other = tmp_path / "other"
    other.write_bytes(b"should not be read")
    raw = src["folder"] / "12" / "coolant" / "T"
    raw.unlink()
    raw.symlink_to(other)
    for action in [dependency_paths, foam.package_files, lambda s: foam.load(s, "fluid:coolant", "T")]:
        with pytest.raises(ValueError, match="Unsafe"):
            action(src)


def test_corrupt_patch_order_rejects_flux_without_hiding_valid_fields(tmp_path):
    src = _shared_fixture(tmp_path.resolve(), "baseline")
    faces = src["folder"] / "constant" / "coolant" / "polyMesh" / "faces"
    lines = faces.read_text().splitlines()
    lines[2], lines[3] = lines[3], lines[2]
    faces.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="face order"):
        foam.load(src, "wall:all", "q_conv")
    assert foam.load(src, "fluid:coolant", "T").values.tolist() == [300.0]
    assert foam.load(src, "wall:all", "h").values.tolist() == [1.0, 2.0, 3.0, 4.0]


@pytest.mark.parametrize("hexa", [False, True])
def test_temperature_flux_native_axes_and_design_writeback(tmp_path, hexa):
    src = _shared_fixture(tmp_path.resolve(), "verify-problem1")
    work = src["folder"]
    path = work.parent / "binding.json"
    binding = json.loads(path.read_text())
    binding["cell_counts"]["plate"] = 1
    _write(path, binding)
    snapshot = dict(conditions=dict(design=["plate"]), materials=dict(plate=dict(k=[2, 3, 4])))
    _write(work / "input-snapshot.json", snapshot)
    files = _mesh(work / "constant" / "plate" / "polyMesh", hexa)
    n = 6 if hexa else 4
    m = native_mesh(files, {"wall": dict(type="wall", startFace=0, nFaces=n)}, 1)
    gradient = np.array([2., -1., 3.])  # K/mm
    face_t = 300 + (m.points[HEX if hexa else TET].mean(axis=1) - m.xyz[0]) @ gradient
    folder = work / "12" / "plate"
    patch = f"value nonuniform List<scalar> {n}(" + " ".join(map(str, face_t)) + ");"
    _field(folder, "T", "0 0 0 1 0 0 0", "300", patch)
    with pytest.raises(ValueError, match="conductivity"):
        foam.load(src, "solid:plate", "T_flux")
    assert foam.load(src, "solid:plate", "T").vectors is None
    _field(folder, "betavSolid", "0 0 0 0 0 0 0", "7", "type zeroGradient;")
    f = foam.load(src, "solid:plate", "T_flux")
    assert f.unit == "K" and f.vector_unit == "W/m²" and f.values[0] == 300
    np.testing.assert_allclose(f.vectors[0], -7000 * gradient)
    snapshot["conditions"]["design"] = []
    _write(work / "input-snapshot.json", snapshot)
    f = foam.load(src, "solid:plate", "T_flux")
    np.testing.assert_allclose(f.vectors[0], -1000 * np.array([2, 3, 4]) * gradient)


def test_isothermal_liquid_no_arrows_or_advective_flux(tmp_path):
    src = _shared_fixture(tmp_path.resolve(), "baseline")
    _write(src["folder"] / "input-snapshot.json", dict(operating=dict(mode="liquid", k_W_mK=0.4)))
    field = foam.load(src, "fluid:coolant", "T_flux")
    assert np.all(field.vectors == 0) and "molecular" in field.note
    with pytest.raises(ValueError, match="volume"):
        foam.load(src, "patch:coolant:wall", "T_flux")
