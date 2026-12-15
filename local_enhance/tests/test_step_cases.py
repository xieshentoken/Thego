"""STEP source preservation, material assignment and both optimisation modes."""
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pytest

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import RUN_MESH, CadMesh, read_metadata
from optimizer.cad_setup import cad_setup
from optimizer.config import load_config
from optimizer.projection import MultiLevelProjection

from .test_gui_server import _wait, client  # noqa: F401


def write_step(path: Path, boxes: list[tuple[float, ...]]) -> bytes:
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("fixture")
        for box in boxes:
            gmsh.model.occ.addBox(*box)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path.read_bytes()


def import_case(client, data: bytes):
    response = client.post("/api/cad/import", files={"file": ("assembly.step", data, "application/step")})
    assert response.status_code == 201, response.text
    imported = response.json()
    cfg = client.get(f"/api/cases/{imported['case']}").json()
    return imported, cfg


def assert_problem1_peak_limit(state, cfg):
    verified = state["summary"]["verified_final"]
    pre = state["pre"]
    assert pre["ks_beta_effective"] > cfg["optimization"]["ks_beta"]
    assert pre["T_max_vmax"] <= pre["T_KS_vmax"] <= verified["K_j"]
    assert verified["K_j"] == pytest.approx((pre["T_max_Cu"] + pre["T_max_vmax"]) / 2)
    assert verified["T_max"] <= verified["T_KS"]
    assert verified["T_max"] <= verified["K_j"] + 0.01
    assert verified["constraint_satisfied"]


def test_single_solid_preserved_but_cannot_run_without_chip(client, tmp_path):
    data = write_step(tmp_path / "single.step", [(0, 0, 0, 8, 8, 2)])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    assert imported["sha256"] == hashlib.sha256(data).hexdigest()
    assert client.get(f"/api/cad/{case}/source").content == data
    assert client.get(f"/api/cad/{case}/surface").json()["faces"]
    [solid] = imported["solids"]
    cfg["cad"]["parts"][str(solid["id"])]["role"] = "heatsink"
    cfg["optimization"]["composite_v_max"] = 0.5
    cfg["optimization"]["problem2"]["levels"] = [0.0, 0.25, 0.5]
    assert client.put(f"/api/cad/{case}/setup", json=cfg).status_code == 200
    invalid = {**cfg, "optimization": {**cfg["optimization"], "composite_v_max": 1.0}}
    rejected = client.put(f"/api/cad/{case}/setup", json=invalid)
    assert rejected.status_code == 422 and "optimization.composite_v_max" in rejected.json()["detail"]
    assert client.get(f"/api/cases/{case}").json()["optimization"]["v_max"] == 0.5
    preview = client.post("/api/preview", json={"case": case, "config": cfg}).json()
    assert not preview["ready"] and "chip" in preview["issues"][0]
    rejected = client.post("/api/run", json={"case": case, "config": cfg})
    assert rejected.status_code == 422 and "chip" in rejected.json()["detail"]


def test_step_legacy_payload_and_separate_lfa_limit_round_trip(client, tmp_path):
    data = write_step(tmp_path / "single.step", [(0, 0, 0, 8, 8, 2)])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    setup_url, case_url = f"/api/cad/{case}/setup", f"/api/cases/{case}"
    # A legacy client sends only the previous maximum and its matching levels.
    cfg["optimization"] = {"v_max": 1.0, "problem2": {"levels": [0.0, 0.5, 1.0]}}
    del cfg["materials"]["porosity_reference_fraction"]
    assert client.put(setup_url, json=cfg).status_code == 200
    cfg = client.get(case_url).json()
    assert cfg["optimization"]["v_max"] == 1.0
    assert "composite_v_max" not in cfg["optimization"] and "allow_pure_diamond" not in cfg["optimization"]
    assert "porosity_reference_fraction" not in cfg["materials"]

    part = cfg["cad"]["parts"][str(imported["solids"][0]["id"])]
    part.update(role="heatsink", composite_model="lfa_table", lfa_table=[[0.7, 655.0]],
                material={"k_Cu": 395.0, "rho_Cu": 8960.0, "rho_d": 3500.0, "k_d": 1700.0})
    cfg["optimization"].update(composite_v_max=0.8, allow_pure_diamond=True)
    cfg["materials"]["porosity_reference_fraction"] = 1.0
    refused = client.put(setup_url, json=cfg)
    assert refused.status_code == 422 and "cover the composite range" in refused.json()["detail"]
    part["lfa_table"].append([0.8, 735.0])
    assert client.put(setup_url, json=cfg).status_code == 200
    assert client.get(case_url).json()["materials"]["porosity_reference_fraction"] == 1.0
    cfg["optimization"].update(composite_v_max=0.0, problem2={"levels": [0.0, 1.0]})
    part["lfa_table"] = None
    assert client.put(setup_url, json=cfg).status_code == 200
    saved = client.get(case_url).json()
    assert saved["optimization"]["composite_v_max"] == 0.0
    assert saved["optimization"]["allow_pure_diamond"] and saved["optimization"]["v_max"] == 1.0


@pytest.mark.parametrize("mode", ["problem1", "problem2"])
def test_step_voxel_distribution_respects_part_z_limit(client, tmp_path, mode):
    data = write_step(tmp_path / "plate.step", [(2, 2, 0, 3, 3, 0.5), (0, 0, 0.5, 8, 8, 2)])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    chip, sink = [str(s["id"]) for s in sorted(imported["solids"], key=lambda s: s["bounds_mm"][2])]
    limit = 1.42
    cfg["cad"].update(mesh_size_mm=1.1, parts={
        chip: {"role": "chip", "material": {"k": 120}},
        sink: {"role": "heatsink", "design_z_max_mm": limit, "material": {
            "k_Cu": 340, "k_d": 1800, "d_um": 100, "R_dc": 1e-8, "rho_Cu": 8960,
            "rho_d": 3600, "porosity_max": 0.05,
        }},
    })
    cfg["manufacturing"]["design_voxel_size_mm"] = 2
    cfg["power"]["Q_chip"] = 2
    cfg["exterior"]["h_uniform"] = 100
    url = f"/api/cad/{case}/setup"
    cfg["cad"]["parts"][chip]["design_z_max_mm"] = limit
    invalid = client.put(url, json=cfg)
    assert invalid.status_code == 422 and "Design heatsink" in invalid.json()["detail"]
    del cfg["cad"]["parts"][chip]["design_z_max_mm"]
    assert client.put(url, json=cfg).status_code == 200
    cfg = client.get(f"/api/cases/{case}").json()
    assert cfg["cad"]["parts"][sink]["design_z_max_mm"] == limit

    started = client.post("/api/run", json={"case": case, "config": cfg, "mode": mode})
    assert started.status_code == 200, started.text
    job = started.json()["job"]
    state = _wait(client, job)
    assert state["status"] == "done", state["error"]
    verified = state["summary"]["verified_final"]
    assert verified["constraint_satisfied"]
    if mode == "problem1":
        assert verified["T_max"] <= verified["K_j"] + 0.01
    else:
        assert verified["V_dia_mm3"] <= verified["V_budget_mm3"]
    out = Path(state["out_dir"])
    mesh = CadMesh.open(out / RUN_MESH)
    plate = mesh.entity == int(sink)
    z = mesh.points_mm[mesh.tetrahedra, 2]
    eligible = plate & (z <= limit).all(axis=1)
    crossing = plate & (z.min(axis=1) < limit) & (z.max(axis=1) > limit)
    assert eligible.any() and crossing.any() and (plate & (z.min(axis=1) >= limit)).any()
    fields = np.genfromtxt(out / f"vd_final_{mode}.csv", delimiter=",", names=True)
    assert np.any(fields["vd"][eligible] > 0)
    assert np.all(fields["vd"][~eligible] == 0)
    assert np.all(fields["kappa"][plate & ~eligible] == 340)
    assert np.array_equal(np.array(client.get(f"/api/jobs/{job}/grid").json()["zone"]) == 3, eligible)
    response = client.get(f"/api/jobs/{job}/manufacturing")
    assert response.status_code == 200
    assert response.headers["content-disposition"].endswith(f'filename="manufacturing_{mode}.csv"')
    response_csv = response.content
    voxels = np.genfromtxt(io.BytesIO(response_csv), delimiter=",", names=True)
    assert len(voxels) == state["summary"]["stage0"]["n_voxels"]
    assert np.all(voxels["z_mm"] <= limit)
    assert voxels["volume_mm3"].sum() == pytest.approx(fields["V"][eligible].sum() * 1e9)
    assert np.any(voxels["material_volume_mm3"] < voxels["volume_mm3"])
    assert np.allclose(voxels["diamond_mass_g"], voxels["material_volume_mm3"]
                       * voxels["diamond_volume_fraction"] * 3600 * 1e-6)
    assert voxels["diamond_mass_g"].sum() == pytest.approx(state["summary"]["bom"]["diamond_mass_g"])

    url = f"/api/jobs/{job}/islands"
    response = client.get(url, params={"threshold": float(voxels["diamond_volume_fraction"].max()) / 2})
    assert response.status_code == 200, response.text
    islands = response.json()
    assert len(verified["thermal_load_sha256"]) == 64
    assert islands["baseline"]["T_max_K"] == pytest.approx(verified["T_max"], abs=1e-6)
    body = {"source": islands["source"], "threshold": islands["threshold"],
            "region_id": islands["regions"][-1]["id"], "action": "remove"}
    scenario = client.post(url + "/evaluate", json=body)
    assert scenario.status_code == 200, scenario.text
    assert scenario.json()["delta_mass_g"] < 0
    assert all(voxels["z_mm"][int(item[0])] <= limit for item in scenario.json()["changes"])
    assert client.get(f"/api/jobs/{job}/manufacturing").content == response_csv
    assert client.post(url + "/evaluate", json={**body, "source": "0" * 64}).status_code == 409
    assert state["island_impact_available"] and islands["thermal_load_fingerprinted"]
    snapshot = out / "config.json"
    saved = json.loads(snapshot.read_text())
    saved["exterior"]["h_uniform"] += 10
    snapshot.write_text(json.dumps(saved))
    assert client.post(url + "/evaluate", json=body).status_code == 409
    mismatch = client.get(url)
    assert mismatch.status_code == 422 and "boundary has changed" in mismatch.json()["detail"]




def test_step_assembly_solves_both_modes_and_reopens(client, tmp_path):
    data = write_step(tmp_path / "stack.step", [
        (2, 2, 0, 3, 3, 0.5), (2, 2, 0.5, 3, 3, 0.2), (0, 0, 0.7, 8, 8, 2),
    ])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    assert cfg["optimization"]["v_min"] == 0.0
    assert cfg["optimization"]["v_max"] == cfg["optimization"]["composite_v_max"] == 0.8
    assert cfg["optimization"]["allow_pure_diamond"] is False
    assert cfg["materials"]["porosity_reference_fraction"] == 0.8
    assert cfg["optimization"]["v_min_mode"] == "filled"
    assert cfg["optimization"]["problem2"]["levels"] == [0.0, 0.4, 0.8]
    solids = sorted(imported["solids"], key=lambda solid: solid["bounds_mm"][2])
    assert len(solids) == 3
    assert np.allclose([s["volume_mm3"] for s in solids], [4.5, 1.8, 128])
    chip, tim, sink = [str(solid["id"]) for solid in solids]
    cfg["cad"]["mesh_size_mm"] = 1.1
    cfg["cad"]["parts"] = {
        chip: {"role": "chip", "material": {"k": 120}},
        tim: {"role": "tim1", "material": {"k": 3, "R_contact": 1e-6, "thickness_mm": 0.2}},
        sink: {"role": "heatsink", "material": {"k_Cu": 340, "k_d": 1800, "d_um": 100,
                                                "R_dc": 1e-8, "rho_Cu": 8960, "rho_d": 3600}},
    }
    cfg["power"]["Q_chip"] = 2
    cfg["exterior"]["h_uniform"] = 100
    assert client.put(f"/api/cad/{case}/setup", json=cfg).status_code == 200
    cfg = client.get(f"/api/cases/{case}").json()
    assert cfg["cad"]["parts"][sink]["material"]["rho_d"] == 3600
    assert client.post("/api/preview", json={"case": case, "config": cfg}).json()["ready"]

    for mode in ("problem1", "problem2"):
        start = client.post("/api/run", json={"case": case, "config": cfg, "mode": mode, "max_iter": 12})
        assert start.status_code == 200, start.text
        job = start.json()["job"]
        state = _wait(client, job)
        assert state["status"] == "done", state["error"]
        assert state["pre"]["T_KS_vmax"] < state["pre"]["T_KS_Cu"]
        if mode == "problem1":
            assert_problem1_peak_limit(state, cfg)
        else:
            assert state["pre"]["ks_beta_effective"] == cfg["optimization"]["ks_beta"]
        summary = state["summary"]
        assert summary["mode"] == mode
        assert summary["uniform_comparison"]["uniform"][-1]["fraction"] == cfg["optimization"]["v_max"]
        assert summary["verified_final"]["quantized_to"] == (None if mode == "problem1" else cfg["optimization"]["problem2"]["levels"])
        assert summary["bom"]["diamond_mass_g"] == pytest.approx(summary["bom"]["diamond_volume_mm3"] * 0.0036)
        assert Path(summary["files"]["vtk"]).is_file()
        grid = client.get(f"/api/jobs/{job}/grid").json()
        assert grid["kind"] == "tetra" and set(grid["zone"]) == {1, 2, 3}
        assert len(grid["cells"]) == state["pre"]["n_cells"]
        assert len(set(grid["entity"])) == 3
        assert grid["interfaces"]
        assert all(grid["entity"][a] != grid["entity"][b] for _, _, _, a, b in grid["interfaces"])
        fields = client.get(f"/api/jobs/{job}/fields").json()["fields"]
        assert min(fields["kappa"][i] for i, z in enumerate(grid["zone"]) if z == 1) == 120
        runs = client.get("/api/runs").json()
        run = next(r for r in runs if r["case"] == case and r["mode"] == mode)
        reopened = client.post("/api/runs/open", json={"path": run["path"]})
        assert reopened.status_code == 200, reopened.text
        reopened_id = reopened.json()["job"]
        assert client.get(f"/api/jobs/{reopened_id}/grid").json() == grid
        assert client.get(f"/api/jobs/{reopened_id}/fields").json()["fields"] == fields

    # Check the discrete adjoint and global heat balance on the very mesh used by the GUI.
    folder = tmp_path / "cases" / case
    config = load_config(folder / "config.json")
    solver = CadBackend(config, cad_setup(config, read_metadata(folder)),
                        CadMesh.open(Path(state["out_dir"]) / RUN_MESH))
    rng = np.random.default_rng(81)
    x = rng.uniform(0.12, 0.5, solver.n_design)
    # A nonuniform increase avoids subtracting two almost-cancelling temperature sensitivities.
    perturbation = rng.uniform(0.2, 1.2, solver.n_design)
    projection = MultiLevelProjection(tuple(config.levels), 4)
    base = solver.evaluate(x, projection)
    flux = (solver.h * solver.temperature - solver.ht
            + solver.radiation * (solver.temperature**4 - config.T_amb**4)).sum()
    assert flux == pytest.approx(2, rel=1e-8)
    step = 1e-4
    plus = solver.evaluate(x + step * perturbation, projection, need_grad=False)
    minus = solver.evaluate(x - step * perturbation, projection, need_grad=False)
    assert base.dTks_dx @ perturbation == pytest.approx((plus.T_ks - minus.T_ks) / (2 * step), rel=2e-4, abs=1e-7)
    assert base.dV_dx @ perturbation == pytest.approx((plus.V_dia - minus.V_dia) / (2 * step), rel=2e-5, abs=1e-15)


def test_coolant_is_a_boundary_and_fixed_solid_is_not_designable(client, tmp_path):
    data = write_step(tmp_path / "coolant.step", [
        (2, 2, 0, 3, 3, 0.5), (2, 2, 0.5, 3, 3, 0.2), (2, 2, 0.7, 3, 3, 0.3),
        (0, 0, 1, 8, 8, 2), (0, 0, 3, 8, 8, 1),
    ])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    solids = sorted(imported["solids"], key=lambda solid: solid["bounds_mm"][2])
    chip, tim, spreader, sink, fluid = [str(solid["id"]) for solid in solids]
    cfg["cad"]["mesh_size_mm"] = 1.3
    cfg["cad"]["parts"] = {
        chip: {"role": "chip", "material": {"k": 120}, "power_W": 0.7},
        tim: {"role": "tim1", "material": {"k": 3}},
        spreader: {"role": "fixed", "material": {"k": 250}},
        sink: {"role": "heatsink", "composite_model": "sample", "material": {
            "k_Cu": 391, "k_sample": 487, "v_sample": 0.5, "rho_Cu": 8910, "rho_d": 3520,
        }},
        fluid: {"role": "fluid"},
    }
    body = {"case": case, "config": cfg, "max_iter": 10}
    refused = client.post("/api/run", json=body)
    assert refused.status_code == 422 and "wet-wall CSV" in refused.json()["detail"]
    cfg["exterior"].update({"model": "csv", "csv": "wet.csv"})
    folder = tmp_path / "cases" / case
    (folder / "wet.csv").write_text("x,y,z,h,Tref\n0.004,0.004,0.003,1500,298.15\n")
    assert client.put(f"/api/cad/{case}/setup", json=cfg).status_code == 200
    for mode in ("problem1", "problem2"):
        started = client.post("/api/run", json={**body, "mode": mode})
        assert started.status_code == 200, started.text
        job = started.json()["job"]
        state = _wait(client, job)
        assert state["status"] == "done", state["error"]
        if mode == "problem1":
            assert_problem1_peak_limit(state, cfg)
        assert state["pre"]["design_materials"][sink]["kd_eff"] == pytest.approx(600.114206)
        grid = client.get(f"/api/jobs/{job}/grid").json()
        assert int(fluid) not in grid["entity"]
        assert 4 in grid["zone"] and state["pre"]["V_hs_mm3"] == pytest.approx(128)
    mesh = CadMesh.open(Path(state["out_dir"]) / RUN_MESH)
    saved = load_config(folder / "config.json")
    backend = CadBackend(saved, cad_setup(saved, read_metadata(folder)), mesh)
    assert backend.h.sum() == pytest.approx(1500 * 8 * 8 * 1e-6)
    assert backend.source.sum() == pytest.approx(0.7)


def test_transient_step_voxels_keep_interfaces_and_peak_on_reopen(client, tmp_path):
    data = write_step(tmp_path / "pulse.step", [(1, 1, 0, 2, 2, 0.5), (0, 0, 0.5, 4, 4, 2)])
    imported, cfg = import_case(client, data)
    case = imported["case"]
    chip, sink = [str(s["id"]) for s in sorted(imported["solids"], key=lambda s: s["bounds_mm"][2])]
    cfg["cad"].update(mesh_size_mm=1.0, parts={
        chip: {"role": "chip", "material": {"k": 120, "rho": 2330, "cp": 710}},
        sink: {"role": "heatsink", "material": {
            "k_Cu": 390, "k_d": 1800, "d_um": 100, "R_dc": 1e-8, "rho_Cu": 8960, "rho_d": 3510,
        }},
    })
    cfg["power"].update(Q_chip=1, waveform={"type": "pulse", "t_on": 0, "t_off": 0.01})
    cfg["analysis"].update(type="transient", time_steps=[0.01, 0.02, 0.03])
    cfg["manufacturing"].update(design_voxel_size_mm=[2.0, 2.5, 3.0], min_rve_diameter_ratio=25)
    cfg["optimization"]["problem1"]["K_j"] = 500
    assert client.put(f"/api/cad/{case}/setup", json=cfg).status_code == 200

    for mode in ("problem1", "problem2"):
        preview = client.post("/api/preview", json={"case": case, "config": cfg, "mode": mode})
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["ready"] and data["analysis"] == {"type": "transient", "steps": 3}
        manufacturing = data["manufacturing"]
        assert manufacturing["mesh_required"] and manufacturing["n_voxels"] is None
        assert manufacturing["voxel_size_mm"] == [2.0, 2.5, 3.0]
        assert manufacturing["rve"]["status"] == "mesh_required"
        assert manufacturing["rve"]["reference_fraction"] == (0.8 if mode == "problem1" else 0.4)
        assert any("voxel pitch" in warning for warning in data["warnings"])
        start = client.post("/api/run", json={"case": case, "config": cfg, "mode": mode, "max_iter": 6})
        assert start.status_code == 200, start.text
        job = start.json()["job"]
        state = _wait(client, job)
        assert state["status"] == "done", state["error"]
        summary = state["summary"]
        assert summary["stage0"]["n_voxels"] < summary["stage0"]["n_cells"]
        assert summary["stage0"]["rve"]["status"] == "checked"
        count = f"{summary['stage0']['n_cells']} cells, {summary['stage0']['n_voxels']} design voxels"
        assert any("Case '" in line and count in line for line in state["logs"])
        assert summary["verified_final"]["constraint_satisfied"]
        assert summary["transient"]["step_power_scale"] == pytest.approx([1, 0, 0])
        assert summary["verified_final"]["t_peak_s"] in cfg["analysis"]["time_steps"]
        assert Path(summary["files"]["transient_trace"]).is_file()
        grid = client.get(f"/api/jobs/{job}/grid").json()
        assert grid["interfaces"]
        run = next(r for r in client.get("/api/runs").json() if r["case"] == case and r["mode"] == mode)
        reopen = client.post("/api/runs/open", json={"path": run["path"]})
        assert reopen.status_code == 200, reopen.text
        reopened_job = reopen.json()["job"]
        assert client.get(f"/api/jobs/{reopened_job}/grid").json()["interfaces"] == grid["interfaces"]
        assert client.get(f"/api/jobs/{reopened_job}/state").json()["summary"]["transient"] == summary["transient"]
