import json
from zipfile import ZipFile

import pytest

from gui.colab_results import prepare_inputs
from gui.colab_verification import check_parents, verification_inputs
from optimizer.cht.binding import MESH_FILES
from optimizer.cht import shared_workflow
from optimizer.cht.shared_runtime import native_foam
from optimizer.colab_packet import file_hash, unpack
from optimizer.colab_worker import Worker


def write(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value))


@pytest.mark.parametrize("mode", ["problem1", "problem2"])
def test_shared_verification_contract(tmp_path, mode, monkeypatch):
    target = tmp_path / "projects/test/cases/step_test"
    target.mkdir(parents=True)
    case = tmp_path / "step_test"
    case.symlink_to(target)
    study = case / "cht-workflow/0123456789ab"
    base = study / "baseline"
    design = case / "results" / f"cht-{study.name}-{mode}"
    summary = design / f"summary_{mode}.json"
    write(case / "source.step", "cad")
    write(case / "step.json", {"sha256": file_hash(case / "source.step")})
    write(study / "mother.npz", "grid")
    write(study / "binding.json", dict(mesh_kind="shared-tet", cooling_mode="liquid", tags={"body1":1}, ranks=4,
          mesh_sha256="mesh", mother_sha256=file_hash(study / "mother.npz"),
          source_sha256=file_hash(case / "source.step")))
    write(study / "operating.json", {})
    write(study / "config-snapshot.json", {})
    conditions = dict(source_h_relaxation=.98)
    write(study / "conditions.json", conditions)
    write(study / "materials-snapshot.json", {})
    write(study / "wet-addressing.npz", "wall")
    write(base / "input-snapshot.json", dict(conditions=conditions, materials={}, operating={}, mesh_sha256="mesh"))
    write(base / "system/body1/fvSolution", "relax")
    write(base / "constant/body1/polyMesh/points", "mesh")
    for name in MESH_FILES | {"cellDecomposition"}:
        write(study / "mesh/constant/body1/polyMesh" / name, "mesh")
    write(base / "500/body1/T", "temperature")
    write(summary, {"verified_final": {"T_max": 370}})
    write(design / "cad_mesh.npz", "cadmesh")
    csv = design / f"vd_final_{mode}.csv"
    write(csv, "distribution")
    audit = dict(accepted=True, checks={"steady_peaks": True}, mesh_sha256="mesh", iteration=500)
    write(base / "audit.json", audit)
    phases = dict(baseline=dict(status="unverified", result=audit))
    write(study / "stages.json", phases)
    with pytest.raises(ValueError, match="accept"):
        verification_inputs(case, study, mode)
    phases["baseline"]["status"] = "done"
    phases[mode] = dict(status="done", result=dict(accepted=True, T_max=370, peak_K=370,
                        summary=summary.relative_to(case).as_posix()))
    write(study / "stages.json", phases)
    identity = dict(mode=mode, study=study.name, scope="shared-verify")
    job = {"identity": identity}
    prepare_inputs(case, tmp_path, job, None, study, None)
    with ZipFile(tmp_path / "worker.zip") as worker:
        assert worker.namelist().count("optimizer/cht/native/face_map.py") == 1
        assert "optimizer/cht/native/build.sh" in worker.namelist()
        assert "optimizer/cht/native/read_design_alpha.H" in worker.namelist()
    dest = tmp_path / "return"
    dest.mkdir()
    unpack(tmp_path / "input.zip", dest, identity)
    assert not (dest / "case/source.step").exists()
    assert (dest / "case/cht-workflow" / study.name / "baseline/constant/body1/polyMesh/owner").is_file()
    worker = Worker(tmp_path, dict(identity=identity, input={"sha256":"test"}, limit_h=4, foam_bashrc="/foo"))
    rows = []

    def verify(case, path, stage, state, settings, completed, cancel, progress, *, runner):
        assert runner.func == native_foam and runner.keywords["bashrc"] == "/foo"
        assert settings == conditions and completed["baseline"] == audit
        assert (case / completed[mode]["summary"]).parent.joinpath(csv.name).is_file()
        progress("OpenFOAM iteration 525")
        return {"accepted": True}

    monkeypatch.setattr(shared_workflow, "verify", verify)
    monkeypatch.setattr(worker, "publish", lambda stage, *args: rows.append(stage))
    worker.run_cht(dest / "case")
    assert rows == ["verify-" + mode] and worker.status["iteration"] == 525
    check_parents(case, study, job, rows[0])
    with pytest.raises(ValueError, match="stage"):
        check_parents(case, study, job, "baseline")
    write(csv, "modified")
    with pytest.raises(ValueError, match="changed"):
        check_parents(case, study, job, rows[0])
