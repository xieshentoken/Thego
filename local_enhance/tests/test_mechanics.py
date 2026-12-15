from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest

from optimizer.mechanics import deck, design, model, results, solver
from tests.cad_fixtures import box_mesh, cad_backend


def fixture(n=2, mode="free"):
    backend, _ = cad_backend(mesh=box_mesh(n=(n, n, n), chip=(0, n)))
    grid = backend.mesh
    t = 293.15 if mode in ("contact", "sliding", "preload") else 343.15
    backend.temperature = np.full(len(grid.points_mm), t)
    v = np.zeros(len(grid.entity))
    source = SimpleNamespace(backend=backend, fields={"T": v + t, "vd_phys": v}, cell_v=v)
    rows = [
        {"fraction": 0, "K": k, "E_GPa": e, "nu": 0.25, "cte_ppm": 10} for k, e in [(293.15, 90), (343.15, 100)]
    ]
    m = model.Material(
        name="Reference",
        source="Analytic fixture",
        rows=rows,
        plastic=[(30, 0), (31, 0.01)] if mode == "plastic" else [],
    )
    _, patches = model.faces(grid)

    def face(tag, code):
        return next(key for key in patches if key.startswith(f"{tag}:outer:{code}:"))

    supports = [
        {"face": face(tag, axis), "type": "normal"}
        for tag in (1, 2)
        for axis in (["X-", "Y-", "X+"] if mode in ("rod", "plastic") else ["X-", "Y-"])
    ]
    supports.append({"face": face(1, "Z-"), "type": "normal"})
    contact = None
    if mode in ("contact", "sliding"):
        supports.append({"face": face(2, "Z+"), "type": "pressure", "value": 0.1})
        contact = {"slave": 2, "master": 1, "stiffness": 1e5, "friction": 0.15 if mode == "contact" else 0}
    if mode == "preload":
        supports.append({"face": face(2, "Z+"), "type": "preload", "opposite": face(1, "Z-"), "value": 3.6})
    settings = model.Settings(
        basis="engineering",
        materials={1: m, 2: m.model_copy(deep=True)},
        supports=supports,
        steps=[0.5, 1],
        mesh=model.mesh_id(grid),
        lid_face=face(2, "Z+"),
        contact=contact,
    )
    return source, settings


def ccx(folder, source, settings):
    try:
        solver.runtime()
    except ValueError as error:
        pytest.skip(str(error))
    mesh = deck.write(folder / "solve.inp", source, settings)
    solver.solve(folder, 1, Event(), lambda _: None, timeout=60)
    return mesh, results.read(folder, mesh, len(settings.steps))


@pytest.mark.parametrize("mode", ["free", "rod", "plastic", "contact", "sliding", "preload"])
def test_ccx_benchmark(tmp_path, mode):
    source, settings = fixture(mode=mode)
    mesh, (u, s, _e) = ccx(tmp_path, source, settings)
    if mode == "free":
        assert abs(s).max() < 1e-5
        assert np.allclose(u, mesh.points * 0.0005, atol=1e-8)
    elif mode in ("rod", "plastic"):
        assert np.allclose(s[:, 0], -50 if mode == "rod" else -30.02, atol=0.05)
        assert abs(s[:, 1:]).max() < 0.01
    else:
        assert np.allclose(s[:, 2], -0.1, atol=0.005)
        assert u[:, 2].min() < 0
    (tmp_path / "solve.dat").write_text("")
    with pytest.raises(ValueError):
        results.read(tmp_path, mesh, 2)


def test_tables_face_identity_and_rigid_motion(tmp_path):
    source, settings = fixture()
    mat = settings.materials[1]
    mat.rows += [row.model_copy(update={"fraction": 0.6, "E_GPa": row.E_GPa + 60}) for row in mat.rows]
    _, table = mat.curves(np.array([0, 0.3, 0.6]), [293.15, 343.15])
    assert np.allclose(table[:, 1, 0], [100000, 130000, 160000])
    with pytest.raises(ValueError, match="cover"):
        mat.curves(np.array([0]), [344])
    with pytest.raises(ValueError, match="fraction"):
        mat.curves(np.array([0.7]), [300])
    for update, reason in [
        ({"mesh": "other"}, "Mesh changed"),
        ({"materials": {1: mat}}, "every solid"),
        ({"supports": settings.supports[:1]}, "six rigid"),
        ({"lid_face": "missing"}, "existing face"),
    ]:
        with pytest.raises(ValueError, match=reason):
            deck.write(tmp_path / "solve.inp", source, settings.model_copy(update=update))
    p = np.array([[0.0, 0.0, 0.0], [0, 1, 0], [1, 0, 0], [1, 1, 0], [0.5, 0.5, 0]])
    moved = p.copy()
    moved[-1, 2] = 0.001
    r = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]])
    assert np.isclose(np.ptp(results.warp(p, moved @ r + 5 - p)), 1.0)
    assert np.isclose(np.ptp(results.warp(p, p @ r + 2 - p)), 0.0)


@pytest.mark.parametrize("sym", ["x", "y", "xy", "plane"])
def test_group_adjoint_and_recipes(sym):
    b, c = cad_backend()
    spec = design.Search(kind="problem2", symmetry=sym, plane=(0, 1, 0, 3), iterations=2)
    group, _ = design.partition(b, spec)
    weights = np.bincount(group, weights=b.V_design * 1e9)
    x = np.full(len(weights), 0.35)
    direction = np.random.default_rng(31).uniform(-1, 1, len(x))
    v = b.evaluate(x[group], need_grad=True, apply_filter=False)
    grad = np.bincount(group, weights=v.dTks_dx)
    h = 1e-4
    plus, minus = [
        b.evaluate((x + i * h * direction)[group], need_grad=False, apply_filter=False).T_ks for i in [1, -1]
    ]
    assert np.isclose((plus - minus) / (2 * h), grad @ direction, atol=2e-7, rtol=2e-4)
    for mode in ["problem1", "problem2", "problem3"]:
        task = spec.model_copy(update={"kind": mode, "limit_K": 2000.0})
        trials, info = design.recipes(b, task, weights.sum(), Event(), lambda _: None)
        for trial in trials:
            assert all(np.ptp(trial[group == i]) == 0 for i in range(len(weights)))
            assert b.V_design @ trial * 1e9 <= info["budget_mm3"] + 1e-7
            assert np.isin(trial, c.levels).all()
            if mode == "problem1":
                assert trial.max() == 0
    with pytest.raises(ValueError, match="coverage"):
        design.partition(b, design.Search(symmetry="plane", plane=(0, 1, 0, 18)))


def test_joint_response_mesh_and_difference(tmp_path):
    # A uniform thermal perturbation of a laterally free, axially fixed rod.
    # Evaluate a central difference of the full temperature -> structure chain.
    for n in [2, 4]:
        source, settings = fixture(n, "rod")
        for m in settings.materials.values():
            m.rows = m.rows[1:]
        response = []
        for dt in [-0.5, 0.5]:
            source.backend.temperature[:] = 343.15 + dt
            source.fields["T"][:] = 343.15 + dt
            folder = tmp_path / f"{n}_{dt}"
            folder.mkdir()
            _, (_u, s, _e) = ccx(folder, source, settings)
            response.append(results.invariants(s)[0].max())
        assert np.isclose(response[1] - response[0], 1, rtol=1e-5)


def test_cloud_result_integrity(tmp_path):
    import hashlib
    from zipfile import ZipFile

    from gui.mechanics_cloud import OUTPUT, unpack
    from optimizer.cht.binding import digest

    with ZipFile(tmp_path / "result.zip", "w") as z:
        for name in OUTPUT:
            z.writestr(name, name)
    owner = {"id": "local"}
    data = {
        "owner": owner,
        "sha": digest(tmp_path / "result.zip"),
        "files": {n: hashlib.sha256(n.encode()).hexdigest() for n in OUTPUT},
    }
    unpack(tmp_path, owner, data)
    with pytest.raises(ValueError, match="identity"):
        unpack(tmp_path, {}, data)
    data["files"]["solve.dat"] = "0" * 64
    with pytest.raises(ValueError, match="hash"):
        unpack(tmp_path, owner, data)
    (tmp_path / "result.zip").write_bytes(b"changed")
    with pytest.raises(ValueError, match="identity"):
        unpack(tmp_path, owner, data)


def test_rigid_sliding_and_conflict(tmp_path):
    source, s = fixture(mode="sliding")
    s.supports = [r for r in s.supports if not (r.face.startswith("2:") and r.type == "normal")]
    with pytest.raises(ValueError, match="sliding"):
        deck.write(tmp_path / "input.inp", source, s)
    s.supports.append(model.Support(face=s.supports[0].face, type="displacement", axis=0, value=1.0))
    with pytest.raises(ValueError, match="Conflicting"):
        deck.write(tmp_path / "input.inp", source, s)


def test_failed_solver_does_not_publish(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(solver, "runtime", lambda: ("/usr/bin/false", os.environ.copy(), "test"))
    with pytest.raises(ValueError, match="CalculiX failed"):
        solver.solve(tmp_path, 1, Event(), lambda _: None, timeout=5)
    assert not (tmp_path / "fields.npz").exists()


def test_infeasible_and_cloud_submission_guards():
    from gui.mechanics import Submission
    from optimizer.mechanics.study import constraints, merit

    _, settings = fixture()
    spec = design.Search(kind="problem3", verify=True)
    metrics = {"peak_K": 340, "vm_MPa": 307, "principal_MPa": 100, "warpage_um": 30, "diamond_mm3": 3}
    assert constraints(metrics, spec, 2) == {
        "budget": False,
        "lid": False,
        "chip": True,
        "warp": False,
        "junction": True,
    }
    feasible = metrics | {"peak_K": 350, "vm_MPa": 200, "warpage_um": 10}
    assert merit(feasible, spec, 4) < merit(metrics, spec, 4)
    with pytest.raises(ValueError, match="saved design"):
        Submission(path="case", settings=settings, search=spec, execution="colab", session="test")
    with pytest.raises(ValueError, match="saved final"):
        Submission(path="case", settings=settings, search=spec, source="baseline")


def test_heat_to_stress_directional_response(tmp_path):
    from optimizer.mechanics.study import evaluate_field

    source, s = fixture(mode="rod")
    b = source.backend
    for m in s.materials.values():
        m.rows = [m.rows[-1]]
    s.materials[2].rows.append(s.materials[2].rows[0].model_copy(update={"fraction": 0.6, "E_GPa": 160}))
    slopes = []
    for h in [0.02, 0.01]:
        values = []
        for sign in [-1, 1]:
            folder = tmp_path / f"{sign}_{h}"
            folder.mkdir()
            d = evaluate_field(b, np.full(b.n_design, 0.3 + sign * h))
            _, (_, stress, _) = ccx(folder, d, s)
            values.append(results.invariants(stress)[0][b.hs].mean())
        slopes.append((values[1] - values[0]) / (2 * h))
    assert abs(slopes[0]) > 0.01
    assert np.isclose(*slopes, rtol=0.02)
