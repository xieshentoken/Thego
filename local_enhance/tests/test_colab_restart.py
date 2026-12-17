"""Exercise the complete job/packet boundary with a file transport and synthetic CFD fields."""
import json
import shutil
import time
from threading import Event

import pytest

from gui import server
from gui.cases import atomic_json
from gui.colab_jobs import ColabJobs
from optimizer.cht import shared_workflow
from optimizer.cht.binding import MESH_FILES
from optimizer.cht.liquid_input import stage_config
from optimizer.cht.operating_input import parse_document
from optimizer.cht.shared_restart import SaveWindow, SavedIteration, required_fields, validate_fields, salvage
from optimizer.colab_packet import file_hash
from .test_cht_workflow import add_bound_case
from .test_colab import FilesystemTransport
from .test_gui_server import client  # noqa: F401


def shared_case(root):
    case, study, cfg = add_bound_case(root)
    meta = json.loads((case/"step.json").read_text())
    document = dict(mode="liquid", fluid_body="Air", fluid_label="Water", density_kg_m3=997,
                    cp_J_kgK=4181, k_W_mK=.607, viscosity_Pa_s=.00089, inlet_K=298.15,
                    flow_L_min=1, inlet={"center_mm":[1,0,0]}, outlet={"center_mm":[8,0,0]},
                    solids={"Chip":dict(role="chip", k=130, cp=700, rho=3200, power_W=3),
                            "Lid":dict(role="heatsink", k=391.2, cp=385, rho=8910)})
    spec = parse_document("water.json", json.dumps(document).encode(), meta)
    raw, names = stage_config(spec, meta, "Water", {"problem2":{"levels":[0., .6]}})
    spec = spec.model_dump(mode="json")
    atomic_json(study/"shared-config.json", raw)
    atomic_json(study/"operating.json", spec)
    for item in ["mother.npz","wet-addressing.npz","mesh/mesh-mm.msh","mesh/constant/regionProperties",
                 "mesh/system/decomposeParDict","mesh/system/fvSchemes","mesh/system/fvSolution"]:
        (study/item).parent.mkdir(exist_ok=True, parents=True)
        (study/item).write_text("test mesh")
    log = ""
    for region in names:
        poly = study/"mesh/constant"/region/"polyMesh"
        poly.mkdir(parents=True)
        for key in MESH_FILES:
            (poly/key).write_text("FoamFile {}\nwall { type wall; nFaces 4; startFace 1; }")
        log += (f"Mesh stats {region}\n cells: 2\n Min volume = 1\n Max aspect ratio = 2\n"
                " Mesh non-orthogonality Max: 30 average: 10\n Max skewness = 0.1\nMesh OK.\n")
    (study/"mesh/log.checkMesh").write_text(log+"End\n")
    state = dict(mesh_kind="shared-tet", air="coolant", has_ports=True, solids=["body1","body2"],
                 tags={key:v["physical"] for key,v in names.items()}, cell_counts=dict.fromkeys(names,2),
                 ranks=1, source_sha256=meta["sha256"], mother_sha256=file_hash(study/"mother.npz"),
                 mesh_sha256=file_hash(study/"mesh/mesh-mm.msh"))
    atomic_json(study/"binding.json", state)
    cfg.update(design=["body2"], monitors=["body1"], gravity=[0,0,0], ambient_K=298.15,
               radiation=False, runtime_limit_h=3)
    return case, study, cfg, state, spec


def fields_at(folder, state, spec):
    for region, fields in required_fields(state, spec).items():
        (folder/region).mkdir(parents=True)
        for field in fields:
            kind = {"U":"volVectorField", "phi":"surfaceScalarField"}.get(field, "volScalarField")
            value = "(1 0 0)" if field == "U" else "340"
            (folder/region/field).write_text(f'FoamFile {{ format ascii; location "{folder.name}/{region}"; class {kind}; object {field}; }}\n'
                f"internalField uniform {value};\nboundaryField\n{{\nwall {{ type calculated; }}\n}}\n")


def test_pause_and_resume_through_job_api(client, tmp_path, monkeypatch):
    case, study, cfg, state, spec = shared_case(tmp_path)
    class Transport(FilesystemTransport):
        def probe(self, identity=None):
            return {**super().probe(identity), "openfoam2512": True}

    def solve(case, folder, binding, settings, limit, progress, *, runner, resume_from=0):
        base = folder/"baseline"
        assert settings["monitors"] == ["body1"]
        if not resume_from:
            fields_at(base/"37", binding, spec)
            raise SavedIteration(37)
        assert resume_from == 37 and settings["runtime_limit_h"] == 2
        validate_fields(folder/"restart", folder/"mesh", binding, spec, resume_from)
        fields_at(base/"137", binding, spec)
        shutil.copytree(folder/"mesh/constant", base/"constant")
        for name in ("wet-wall.csv", "frozen-wall.npz"):
            (base/name).write_bytes(b"fixture")
        atomic_json(base/"input-snapshot.json", dict(mesh_sha256=binding["mesh_sha256"], conditions=settings,
                    materials=binding["materials"], operating=spec))
        audit = dict(mesh_sha256=binding["mesh_sha256"], iteration=137, resume_from_iteration=37, accepted=True,
                     checks=dict.fromkeys(("steady_peaks","steady_pressure","residuals","mass_balance","energy_balance"),True),
                     region="body1", peak_K=340, input_power_W=3, solid_out_W=3, farfield_out_W=3)
        atomic_json(base/"audit.json", audit)
        return audit

    def submit(**kwargs):
        response = client.post("/api/colab/jobs", json={**payload, **kwargs})
        assert response.status_code == 202, response.text
        for _ in range(300):
            job = client.get("/api/colab/jobs").json()[0]
            if job["state"] in ("done","partial","error","interrupted"):
                return job
            time.sleep(.02)
        pytest.fail("The job did not finish")

    monkeypatch.setattr(server.colab_jobs, "transport", lambda *a: Transport(tmp_path/"runtime", *a))
    monkeypatch.setattr(server.colab_jobs, "poll_seconds", .02)
    monkeypatch.setattr(shared_workflow, "baseline", solve)
    monkeypatch.setattr("gui.colab_jobs.prepare_fields", lambda root,path: {"has_fields":False})
    client.put("/api/colab/settings", json={"session":"fixture"})
    payload = dict(case=case.name, study=study.name, mode="problem1", scope="shared-baseline")
    paused = submit(conditions=cfg)
    assert paused["state"] == "partial", paused
    assert paused["restart"]["iteration"] == 37 and paused["results"] == {}
    assert paused["stages"]["baseline"]["status"] == "paused"
    assert not (study/"baseline").exists()
    parent = paused["identity"]["job"]
    resume = dict(resume_job=parent, resume_hours=2)
    assert client.post("/api/colab/jobs", json={**payload, **resume, "study":"aa"*6}).status_code == 409
    assert client.post("/api/colab/jobs", json={**payload, **resume, "conditions":cfg}).status_code == 422
    mesh = study/"mesh/constant/body1/polyMesh/points"
    original = mesh.read_bytes()
    mesh.write_bytes(b"changed")
    response = client.post("/api/colab/jobs", json={**payload, **resume})
    assert response.status_code == 422 and "changed" in response.text
    mesh.write_bytes(original)
    returned = submit(**resume)
    assert returned["state"] == "done", returned
    assert returned["identity"]["resume_job"] == parent
    assert list(returned["results"]) == ["baseline"]
    receipt = json.loads((study / "baseline/run_manifest.json").read_text())
    inputs = receipt["submission"]["inputs"]
    assert inputs["identity"]["resume_job"] == parent
    assert any("/restart/" in name for name in inputs["packet"])
    assert receipt["metrics"]["iteration"] == 137
    assert json.loads((study/"baseline/audit.json").read_text())["iteration"] == 137
    assert client.post("/api/colab/jobs", json={**payload, **resume}).status_code == 422


def test_window_and_periodic_fallback(tmp_path):
    (tmp_path/"cases").mkdir()
    _, study, _, state, spec = shared_case(tmp_path)
    window = SaveWindow(1000, time.monotonic()+500)
    assert 420 < window.seconds <= 425
    assert not window.request(tmp_path, lambda message: None)
    window.deadline = time.monotonic()+5
    assert window.request(tmp_path, lambda message: None)
    assert (tmp_path/"thego-steady-stop").exists()
    target = study/"mesh"
    fields_at(target/"50", state, spec)
    fields_at(target/"100", state, spec)
    (target/"100/coolant/phi").unlink()
    with pytest.raises(SavedIteration) as exc:
        salvage(target, state, spec, 0, 100, None, Event(), lambda message: None)
    assert exc.value.iteration == 50
    with pytest.raises(ValueError, match="Invalid restart"):
        validate_fields(target/"50", target, state, spec, 51)
    (target/"50/body1/T").write_text("#include broken")
    with pytest.raises(ValueError, match="Invalid restart"):
        validate_fields(target/"50", target, state, spec, 50)


@pytest.mark.parametrize("end", ["error","cancelled","untracked"])
def test_legacy_failure_display_preserves_record(end):
    original = dict(state=end, stages={"baseline":{"status":"running"}, "problem1":{"status":"done"}})
    result = ColabJobs.public(original)
    assert result["stages"]["baseline"]["status"] == end
    assert result["stages"]["problem1"]["status"] == "done"
    assert original["stages"]["baseline"]["status"] == "running"
