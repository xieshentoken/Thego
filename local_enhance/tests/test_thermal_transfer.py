"""Solid thermal export contracts independent of any user's saved data."""
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gui.engineering_export import engineering_export_formats, engineering_router
from gui.thermal_sources import Inputs
from optimizer.cad_mesh import CadMesh
from optimizer.cht.temperature_transfer import addressing, project, scalar
from optimizer.engineering_ccx import mechanics_template
from .cad_fixtures import box_mesh, cad_backend


def saved_job(case):
    run = case / "results" / "ordinary"
    run.mkdir(parents=True)
    parts = {1: {"role": "chip"}, 2: {"role": "heatsink"}}
    mesh = box_mesh(n=(2, 2, 2), chip=(0, 2))
    inner, cfg = cad_backend({"cad": {"mesh_size_mm": 1, "parts": parts}}, parts=parts, mesh=mesh)
    cfg.path = case / "config.json"
    ev = inner.evaluate(np.full(inner.n_design, .4), need_grad=False, apply_filter=False)
    (case / "source.step").write_bytes(b"fixture")
    (case / "step.json").write_text(json.dumps({"sha256": sha256(b"fixture").hexdigest(),
                                                "solids": [{"id": i} for i in parts]}))
    (run / "config.json").write_text(json.dumps(cfg.raw))
    np.savez(run / "cad_mesh.npz", points_mm=mesh.points_mm, tetrahedra=mesh.tetrahedra, entity=mesh.entity)
    np.savetxt(run / "vd_final_problem1.csv", np.column_stack((inner.centre, inner.V, ev.fields["vd_phys"],
               ev.fields["T"], ev.fields["kappa"])), delimiter=",", header="x,y,z,V,vd,T,kappa", comments="")
    summary = dict(mode="problem1", backend="python", verified_final=dict(
        T_max=ev.T_max, V_dia_mm3=ev.V_dia * 1e9, thermal_load_sha256=inner.thermal_load_signature()))
    (run / "summary_problem1.json").write_text(json.dumps(summary))
    return SimpleNamespace(status="done", cfg=cfg, summary=summary, mode="problem1", backend_name="python",
                           out_dir=run), inner


def test_ordinary_tetra_and_mismatched_inputs(tmp_path):
    job, inner = saved_job(tmp_path)
    assert engineering_export_formats(job) == ["calculix"]
    app = FastAPI()
    app.include_router(engineering_router(lambda _: job))
    client = TestClient(app)
    url = "/api/jobs/t/engineering-export"
    payload = {"formats": ["calculix"], "mechanics": mechanics_template(), "temperature_source": "final"}
    response = client.post(url, json=payload)
    assert response.status_code == 200, response.text[:100]
    with ZipFile(BytesIO(response.content)) as archive:
        assert json.loads(archive.read("manifest.json"))["transfer"]["load_check"] == "exact"
        deck = archive.read("calculix/thermal_stress.inp").decode()
        nodes = deck.split("*TEMPERATURE\n")[1].split("*")[0]
        np.testing.assert_allclose(np.loadtxt(nodes.splitlines(), delimiter=",")[:, 1], inner.temperature)
    for key in ("verification", "baseline", "continuous", "unknown"):
        assert client.post(url, json=dict(payload, temperature_source=key)).status_code == 422
    assert client.post(url, json=dict(payload, formats=["step"])).status_code == 422
    path = job.out_dir / "vd_final_problem1.csv"
    data = np.loadtxt(path, delimiter=",", skiprows=1)
    for col in [0, 3, 4, 5, 6]:
        changed = data.copy()
        changed[0, col] += 1
        np.savetxt(path, changed, delimiter=",", header="changed")
        assert client.post(url, json=payload).status_code == 422


def test_foreign_verification_and_input_drift(tmp_path):
    job, _ = saved_job(tmp_path)
    job.summary["baseline_transfer"] = {"study_id": "a" * 12}
    (job.out_dir / "summary_problem1.json").write_text(json.dumps(job.summary))
    files = Inputs.for_job(job)
    files.study.mkdir(parents=True)
    stages = files.study / "stages.json"
    stages.write_text(json.dumps({"problem1": {"result": {"summary": "results/other/summary_problem1.json"}}}))
    with pytest.raises(ValueError, match="different run"):
        files.checkpoint("verification")
    stages.write_text("{}")
    with pytest.raises(ValueError, match="during export"):
        files.verify()
    with pytest.raises(ValueError, match="unsafe"):
        files.track(tmp_path / ".." / "outside")


def test_solid_interface_and_coverage():
    grid = CadMesh(np.zeros((5, 3)), np.array([[0, 1, 2, 3], [0, 1, 2, 4]]), np.array([1, 2]))
    shape = np.full((1, 4), .25)
    chunks = [("a", 1, np.array([0]), shape, np.array([1.]), np.array([300.])),
              ("b", 2, np.array([1]), shape, np.array([3.]), np.array([340.]))]
    temp, report = project(grid, chunks)
    np.testing.assert_allclose(temp, [330, 330, 330, 300, 340])
    assert report["max_interface_spread_K"] == 40
    assert report["volume_mean_shift_K"] == pytest.approx(0)
    with pytest.raises(ValueError, match="coverage"):
        project(grid, chunks[:1])
    chunks[0][-1][0] = np.nan
    with pytest.raises(ValueError, match="absolute temperature"):
        project(grid, chunks)


def test_shared_tet_native_order(tmp_path):
    grid = CadMesh(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1.]]),
                   np.array([[0, 1, 2, 3], [0, 1, 2, 4]]), np.array([1, 1]))
    def foam(name, items):
        (tmp_path / name).write_text(f"{len(items)}\n(\n" + "\n".join(items) + "\n)\n")
    foam("points", ["(" + " ".join(map(str, xyz)) + ")" for xyz in grid.points_mm / 1000])
    foam("faces", ["3(0 1 2)", "3(0 1 4)", "3(0 2 4)", "3(1 2 4)", "3(0 1 3)", "3(0 2 3)", "3(1 2 3)"])
    foam("owner", list("0000111"))
    foam("neighbour", ["1"])
    parent, shape, volume = addressing(grid, 1, tmp_path, 2, np.array([1, 0]))
    np.testing.assert_array_equal(parent, [1, 0])
    np.testing.assert_allclose(shape, .25)
    np.testing.assert_allclose(volume, 1e-9 / 6)
    with pytest.raises(ValueError, match="coordinates"):
        addressing(grid, 1, tmp_path, 2, np.array([0, 1]))


def test_invalid_foam_temperature(tmp_path):
    path = tmp_path / "T"
    def check(dims, value):
        path.write_text(f"class volScalarField; object T; dimensions [{dims}]; internalField uniform {value};")
        return scalar(path, 3, "0 0 0 1 0 0 0")
    np.testing.assert_allclose(check("0 0 0 1 0 0 0", 304), [304] * 3)
    with pytest.raises(ValueError, match="dimensions"):
        check("0 0 0 0 0 0 0", 304)
    with pytest.raises(ValueError, match="Non-finite"):
        check("0 0 0 1 0 0 0", "nan")

    path.write_text('location "999/not_this_solid";')
    with pytest.raises(ValueError, match="another region"):
        scalar(path, 3, "0 0 0 1 0 0 0")
