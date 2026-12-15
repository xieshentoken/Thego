"""Default and additional manufacturing recipes share one authentic continuous field."""
import json
import time
from pathlib import Path

import numpy as np
import pytest

from gui import server
from optimizer.colab_packet import file_hash
from .test_colab import FilesystemTransport
from .test_gui_server import _wait, client  # noqa: F401


@pytest.mark.parametrize(("mode", "location"), [("problem1", "local"), ("problem2", "local"), ("problem2", "colab")])
def test_append_from_original_field_and_reopen(client, tmp_path, monkeypatch, mode, location):
    project = client.post("/api/projects", json={"name": "Recipe comparison"}).json()
    assigned = client.post(f"/api/projects/{project['id']}/cases", json={"case": "coarse"})
    assert assigned.status_code == 200, assigned.text
    cfg = client.get("/api/cases/coarse").json()
    levels = [0., 0.4, 0.8]
    cfg["optimization"].update(v_min=0., v_max=0.8, composite_v_max=0.8, allow_pure_diamond=False)
    cfg["optimization"]["problem2"].update(levels=levels, continuous_iter=3, beta_schedule=[2], iter_per_beta=2)
    cfg["output"]["quantize_levels"] = levels
    r = client.post("/api/run", json={"case": "coarse", "config": cfg, "mode": mode, "max_iter": 6})
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    state = _wait(client, job)
    assert state["status"] == "done", state["error"]
    source = Path(state["out_dir"])
    checkpoint = source / f"continuous_{mode}.npz"
    before = {p.name: file_hash(p) for p in source.iterdir() if p.is_file()}
    with np.load(checkpoint, allow_pickle=False) as data:
        assert np.dot(data["volumes"], data["physical"]) * 1e9 == pytest.approx(state["summary"]["continuous_design"]["V_dia_mm3"])
    if mode == "problem2":
        assert state["summary"]["continuous_design"]["T_max"] == pytest.approx(
            [row for row in state["history"] if row["phase"] == "cont"][-1]["T_max"], abs=1e-9)
    api = f"/api/jobs/{job}/recipes"
    assert client.post(api, json={"levels": levels, "location": location}).status_code == 409
    assert client.post(api, json={"levels": [0., 0.85], "location": location}).status_code == 422
    new = [0., 0.2, 0.4, 0.6, 0.8]
    if location == "colab":
        client.put("/api/colab/settings", json={"session": "recipe-test"})
        monkeypatch.setattr(server.colab_jobs, "transport", lambda *args: FilesystemTransport(tmp_path / "runtime", *args))
        monkeypatch.setattr(server.colab_jobs, "poll_seconds", 0.01)
    added = client.post(api, json={"levels": new, "location": location})
    assert added.status_code == 202, added.text
    if location == "local":
        done = _wait(client, added.json()["job"])
        assert done["status"] == "done", done["error"]
    else:
        until = time.monotonic() + 30
        while time.monotonic() < until:
            done = client.get("/api/colab/jobs").json()[0]
            if done["state"] in {"done", "error", "interrupted", "partial"}:
                break
            time.sleep(.05)
        assert done["state"] == "done", done
    rows = client.get(api).json()["schemes"]
    assert [row["levels"] for row in rows] == [levels, new]
    assert before == {p.name: file_hash(p) for p in source.iterdir() if p.is_file()}
    saved = json.loads((tmp_path / rows[1]["path"]).read_text())
    assert saved["continuous_design"] == state["summary"]["continuous_design"]
    assert saved["verified_final"]["constraint_satisfied"] is rows[1]["passed"]
    reopened = client.post("/api/runs/open", json={"path": rows[1]["path"]}).json()["job"]
    assert client.get(f"/api/jobs/{reopened}/recipes").json()["schemes"] == rows
    if mode == "problem1":
        refused = client.post(api, json={"levels": [0], "location": "local"})
        assert refused.status_code == 202
        copper = _wait(client, refused.json()["job"])
        assert copper["status"] == "done" and not copper["summary"]["verified_final"]["constraint_satisfied"]


def test_graded_voxels_reuse_frozen_cht_faces_and_heat_sources(tmp_path):
    from optimizer.cad_mesh import METADATA, RUN_MESH, tetrahedron_faces
    from optimizer.cad_setup import cad_setup
    from optimizer.cht.optimization import TransferredBackend
    from optimizer.config import load_config
    from optimizer.mma_driver import finalize, prechecks, run_problem2
    from optimizer.recipe_study import analyze, recipe_config
    from optimizer.voxel_map import VoxelBackend
    from .cad_fixtures import box_mesh

    cfg = load_config()
    cfg.path = tmp_path / "config.json"
    cfg.raw["cad"] = {"mesh_size_mm": 1, "parts": {"1": {"role": "chip"}, "2": {"role": "heatsink"}}}
    cfg.raw["manufacturing"]["design_voxel_size_mm"] = 2
    cfg.opt["problem2"].update(continuous_iter=3, iter_per_beta=2, beta_schedule=[2])
    meta = {"solids": [{"id": 1, "volume_mm3": 4}, {"id": 2, "volume_mm3": 108}]}
    (tmp_path / METADATA).write_text(json.dumps(meta))
    mesh = box_mesh()
    faces, owners, _ = tetrahedron_faces(mesh)
    faces = faces[mesh.entity[owners] == 2]
    xyz = mesh.points_mm[faces] * 1e-3
    area = np.linalg.norm(np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), axis=1) / 2
    wall = [faces, area, np.linspace(75, 100, len(faces)), np.full(len(faces), 298.15)]
    bound = {"tags": {"chip": 1, "lid": 2}, "materials": {
        "chip": {"k": [120, 120, 90], "power_W": 6}, "lid": {"k": [390]*3, "power_W": 0}}}
    backend = VoxelBackend(TransferredBackend(cfg, cad_setup(cfg, meta), mesh, bound, wall), cfg)
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    np.savez_compressed(first / RUN_MESH, points_mm=mesh.points_mm, tetrahedra=mesh.tetrahedra, entity=mesh.entity)
    result = run_problem2(backend, cfg, prechecks(backend, cfg, "problem2"))
    summary = finalize(backend, cfg, result, first)
    summary["baseline_transfer"] = {"study_id": "synthetic"}
    variant = recipe_config(cfg.raw, "problem2", [0, .2, .4, .6, .8])
    variant.path = cfg.path
    derived = analyze(first, second, variant, "problem2", summary, lambda _: None, lambda: None)
    assert derived["verified_final"]["heat_removed_W"] == pytest.approx(6)
    assert derived["verified_final"]["thermal_load_sha256"] == summary["verified_final"]["thermal_load_sha256"]
    assert derived["continuous_design"] == summary["continuous_design"]
