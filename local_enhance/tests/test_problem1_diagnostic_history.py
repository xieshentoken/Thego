"""Legacy Project studies retain their own temperature and field provenance."""

import json
from pathlib import Path

import pytest

from gui.problem1_diagnostic_history import legacy_problem1_diagnostic


CASE = "step_0123456789ab"
STUDY = "0a298fce6971"
ERROR = ("Problem 1 is INFEASIBLE: even the best uniform design (v_d = 0.60) "
         "reaches T_max = 506.997 K > K_j = 373.150 K.")
CONDITIONS = {"temperature_limit_K": 373.15}
MESH = "a" * 64
CAD = "b" * 64


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def historical(tmp_path):
    folder = tmp_path / "cases" / CASE
    study = folder / "cht-workflow" / STUDY
    write_json(folder / "config.json", {})
    write_json(folder / "step.json", {"sha256": CAD})
    write_json(study / "binding.json", {"mesh_sha256": MESH, "source_sha256": CAD})
    write_json(study / "conditions.json", CONDITIONS)
    cold = {"mesh_sha256": MESH, "iteration": 42, "peak_K": 513.1255771763,
            "accepted": False, "accepted_for_test": True, "source": "OpenFOAM v2512"}
    uniform = {
        **cold, "reference_only": True, "constraint_satisfied": False, "iteration": 27,
        "peak_K": 513.4906607514, "uniform_volume_fraction": .6, "cooling_from_baseline_K": -.3650835751,
    }
    stages = {
        "baseline": {"status": "done", "result": cold},
        "problem1": {"status": "error", "error": "InfeasibleProblem: " + ERROR + "\n  temperature budget"},
        "verify-problem1": {"status": "done", "result": uniform},
    }
    write_json(study / "stages.json", stages)
    for stage, audit in (("baseline", cold), ("verify-problem1", uniform)):
        work = study / stage
        write_json(work / "audit.json", audit)
        write_json(work / "input-snapshot.json", {"mesh_sha256": MESH, "conditions": CONDITIONS})
        archive = work / "visualization-v1"
        step = audit["iteration"]
        write_json(archive / "manifest.json", {
            "schema": 1, "step": step, "cadSha256": CAD,
            "checkpoint": {"study": STUDY, "stage": stage, "iteration": step},
            "regions": [{"entity": 1, "fields": ["T"]}],
        })
        (archive / "1.surface.json.gz").touch()
    return tmp_path, folder, study, stages


def test_precheck_scalar_keeps_fem_provenance_and_opens_test_only_cfd_references(historical):
    root, _, study, _ = historical
    files = {p: p.read_bytes() for p in study.rglob("*") if p.is_file()}
    diagnosis = legacy_problem1_diagnostic(root, CASE, STUDY)
    assert diagnosis["status"] == "precheck_unmet"
    assert diagnosis["baseline_iteration"] == 42
    assert diagnosis["historical"] and diagnosis["baseline_test_only"] and diagnosis["workflow_test"]
    assert diagnosis["peak_K"] == 506.997 and diagnosis["temperature_limit_K"] == 373.15
    assert diagnosis["over_limit_K"] == pytest.approx(133.847)
    assert diagnosis["peak_source"] == "Thego FEM · frozen OpenFOAM wall"
    copper, uniform = diagnosis["views"]
    assert [v["key"] for v in (copper, uniform)] == ["copper", "uniform"]
    assert [v["peak_K"] for v in (copper, uniform)] == [513.1255771763, 513.4906607514]
    assert [v["iteration"] for v in (copper, uniform)] == [42, 27]
    assert uniform["path"] == f"cases/{CASE}/cht-workflow/{STUDY}/verify-problem1/audit.json"
    assert uniform["fraction"] == .6
    assert all(v["available"] and v["test_only"] and v["kind"] == "checkpoint" for v in diagnosis["views"])
    assert files == {p: p.read_bytes() for p in study.rglob("*") if p.is_file()}


def test_recovers_colab_precheck_only_from_study_bound_receipt(historical):
    root, folder, study, stages = historical
    stages.pop("problem1")
    write_json(study / "stages.json", stages)
    receipt = folder / "colab-evidence/warm-restart/operator-42-continuation-status.json"
    cloud = {
        "identity": {"case": CASE, "study": STUDY, "job": "a" * 32},
        "stages": {
            "baseline": {"iteration": 42},
            "problem1": {
                "status": "infeasible", "message": ERROR, "full_fill_K": 506.99716154, "limit_K": 373.15,
            },
            "verify-problem1": {"reference_only": True, "iteration": 27, "peak_K": 513.4906607514},
        },
    }
    write_json(receipt, cloud)
    assert legacy_problem1_diagnostic(root, CASE, STUDY)["peak_K"] == 506.99716154
    cloud["identity"]["study"] = "b" * 12
    write_json(receipt, cloud)
    assert legacy_problem1_diagnostic(root, CASE, STUDY) is None
    cloud["identity"]["study"] = STUDY
    cloud["stages"]["baseline"]["iteration"] = 43
    write_json(receipt, cloud)
    assert legacy_problem1_diagnostic(root, CASE, STUDY) is None


@pytest.mark.parametrize("reason", ["Cancelled.", ERROR.replace("373.150", "473.150")])
def test_does_not_turn_an_unrelated_error_or_temperature_limit_into_a_diagnosis(historical, reason):
    root, _, study, stages = historical
    stages["problem1"]["error"] = reason
    write_json(study / "stages.json", stages)
    assert legacy_problem1_diagnostic(root, CASE, STUDY) is None


def test_rejects_mismatched_reference_and_marks_an_unavailable_archive(historical):
    root, _, study, stages = historical
    folder = study / "verify-problem1"
    manifest = folder / "visualization-v1/manifest.json"
    contents = json.loads(manifest.read_text())
    contents["checkpoint"]["study"] = "b" * 12
    write_json(manifest, contents)
    copper, uniform = legacy_problem1_diagnostic(root, CASE, STUDY)["views"]
    assert copper["available"] and not uniform["available"]
    result = stages["verify-problem1"]["result"]
    result.pop("reference_only")
    write_json(folder / "audit.json", result)
    write_json(study / "stages.json", stages)
    assert [v["key"] for v in legacy_problem1_diagnostic(root, CASE, STUDY)["views"]] == ["copper"]


def test_rejects_symlinked_frozen_input_and_unbound_study(historical, tmp_path):
    root, _, study, _ = historical
    snapshot = study / "baseline/input-snapshot.json"
    snapshot.rename(tmp_path / "outside.json")
    snapshot.symlink_to(tmp_path / "outside.json")
    assert legacy_problem1_diagnostic(root, CASE, STUDY) is None
    assert legacy_problem1_diagnostic(root, CASE, str(Path("..") / STUDY)) is None
