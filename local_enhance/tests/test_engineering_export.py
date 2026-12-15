"""A saved voxel STEP fixture exercises the engineering ZIP API with a real deck writer."""
from io import BytesIO
import hashlib
import json
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from gui.engineering_export import engineering_router
from optimizer.manufacturing_export import write_voxel_distribution
from optimizer.voxel_map import VoxelBackend
from tests.cad_fixtures import box_mesh, cad_backend


def _saved_job(case):
    run = case / "results" / "problem2"
    run.mkdir(parents=True)
    parts = {1: {"role": "chip"}, 2: {"role": "heatsink"}}
    inner, cfg = cad_backend(
        {"cad": {"mesh_size_mm": 1, "parts": parts},
         "manufacturing": {"design_voxel_size_mm": 2}},
        parts=parts, mesh=box_mesh(n=(2, 2, 2), chip=(0, 2)),
    )
    cfg.path = case / "config.json"
    backend = VoxelBackend(inner, cfg)
    v = np.zeros(backend.n_vox)
    v[0], v[-1] = 0.25, 0.5
    result = backend.evaluate(v, need_grad=False, apply_filter=False)

    (run / "config.json").write_text(json.dumps(cfg.raw))
    mesh = inner.mesh
    np.savez(run / "cad_mesh.npz", points_mm=mesh.points_mm, tetrahedra=mesh.tetrahedra, entity=mesh.entity)
    manufacturing = run / "manufacturing_problem2.csv"
    write_voxel_distribution(manufacturing, backend, v)
    source = case / "source.step"
    source.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n")
    metadata = case / "step.json"
    metadata.write_text(json.dumps({"sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                                    "solids": [{"id": i} for i in parts]}))
    summary = {
        "mode": "problem2", "backend": "python",
        "stage0": {"ks_beta_effective": cfg.ks_beta},
        "verified_final": {
            "quantized_to": [0, 0.25, 0.5], "T_max": result.T_max, "T_KS": result.T_ks,
            "V_dia_mm3": float(result.V_dia * 1e9), "V_budget_mm3": float(result.V_dia * 1e9),
            "thermal_load_sha256": inner.thermal_load_signature(),
        },
        "bom": {"diamond_mass_g": float(backend.voxel_material_amounts(v)[1].sum() * 1000)},
        "files": {"manufacturing_csv": str(manufacturing)},
    }
    (run / "summary_problem2.json").write_text(json.dumps(summary))
    job = SimpleNamespace(status="done", backend_name="python", cfg=cfg, out_dir=run,
                          mode="problem2", summary=summary)
    sources = {
        "run_config": run / "config.json", "mesh": run / "cad_mesh.npz",
        "manufacturing": manufacturing, "run_summary": run / "summary_problem2.json",
        "step_metadata": metadata,
    }
    return job, v, sources


def _unpack(response):
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        csv = np.genfromtxt(BytesIO(archive.read("manufacturing.csv")), names=True, delimiter=",")
        fractions = csv["diamond_volume_fraction"]
        assert hashlib.sha256(fractions.astype("<f8").tobytes()).hexdigest() == (
            manifest["design"]["voxel_fraction_sha256"]
        )
        for member, expected in manifest["files"].items():
            assert hashlib.sha256(archive.read(member)).hexdigest() == expected
        assert archive.read("calculix/thermal_stress.inp").startswith(b"*HEADING\n")
    return manifest, fractions


def test_engineering_zip_verifies_original_and_island_replay(tmp_path):
    job, original, sources = _saved_job(tmp_path)
    original_hashes = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in sources.items()}
    app = FastAPI()
    app.include_router(engineering_router(lambda _: job))
    route = "/api/jobs/fixture/engineering-export"
    with TestClient(app) as client:
        assert client.post(route, json={"formats": ["calculix"]}).status_code == 422
        demo = client.get(route + "/mechanics-template")
        assert demo.status_code == 200
        request = {"formats": ["calculix"], "mechanics": demo.json()}
        manifest, fractions = _unpack(client.post(route, json=request))
        np.testing.assert_equal(fractions, original)
        assert manifest["source"]["input_sha256"] == original_hashes
        assert manifest["source"]["thermal_load_fingerprinted"]
        assert manifest["design"]["kind"] == "original"
        change = {"source": "0" * 64, "threshold": 0.5, "region_id": len(original) - 1, "action": "remove"}
        assert client.post(route, json={**request, "change": change}).status_code == 409
        change["source"] = manifest["source"]["replay_version"]
        modified, fractions = _unpack(client.post(route, json={**request, "change": change}))
    assert modified["source"]["input_sha256"] == original_hashes
    assert modified["design"]["kind"] == "island_change"
    assert modified["design"]["changes"] == [{"voxel_id": len(original) - 1, "before": 0.5, "after": 0.0}]
    assert modified["design"]["metrics"]["mass_g"] < manifest["design"]["metrics"]["mass_g"]
    np.testing.assert_equal(fractions[:-1], original[:-1])
    assert fractions[-1] == 0
    assert {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in sources.items()} == original_hashes
