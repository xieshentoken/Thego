"""Run history keeps measured uniform samples with their original thermal study."""
import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from gui.uniform_history import SIDECAR, attach_comparison
from .test_gui_server import client  # noqa: F401
from .test_run_history import upload


def record(mode, *, study="original"):
    v, peak, uniform_peak = (0.25, 299.9, 299.8) if mode == "problem1" else (0.125, 299.3, 299.9)
    design = dict(mode=mode, fraction=v, V_dia_mm3=v * 100., T_max_K=peak,
                  uniform_T_max_K=uniform_peak, constraint_satisfied=True)
    points = [(0., 300.), (v, uniform_peak), (.5, 299.)]
    return {"mode": mode, "verified_final": {"T_max": peak, "T_KS": 301., "V_dia_mm3": v * 100.,
                                              "constraint_satisfied": True},
            "stage0": {"V_hs_mm3": 100., "V_design_parts_mm3": 144., "T_max_Cu": 300.,
                       "T_KS_Cu": 400., "v_best": .5, "T_max_best": 299., "T_max_vmax": 299.},
            "baseline_transfer": {"study_id": study, "CFD_iteration": 230},
            "uniform_comparison": {"version": 1, "source": "Thego FEM · frozen OpenFOAM wall",
                                   "eligible_volume_mm3": 100., "status": "complete", "physics_id": "a"*64,
                                   "uniform": [{"fraction": f, "T_max_K": t} for f, t in points],
                                   "designs": [design]}}


def save(case, folder, summary):
    path = case / "results" / folder / f"summary_{summary['mode']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary))
    return path


def read(path, case):
    summary = json.loads(path.read_bytes())
    attach_comparison(summary, path, case)
    return summary.get("uniform_comparison")


def test_merge_same_study_keeps_solved_sample_for_each_signed_gain(tmp_path):
    first = save(tmp_path, "first", record("problem1"))
    second = save(tmp_path, "second", record("problem2"))
    for path in (first, second):
        merged = read(path, tmp_path)
        assert [p["fraction"] for p in merged["uniform"]] == [0, .125, .25, .5]
        first_design, second_design = merged["designs"]
        assert first_design["uniform_T_max_K"] - first_design["T_max_K"] == pytest.approx(-.1)
        assert second_design["uniform_T_max_K"] - second_design["T_max_K"] == pytest.approx(.6)
        assert len(json.loads(path.read_bytes())["uniform_comparison"]["designs"]) == 1


def test_missing_exact_sample_can_be_supplied_by_the_matched_study(tmp_path):
    p1, p2 = record("problem1"), record("problem2")
    comparison = p1["uniform_comparison"]
    measured = comparison["uniform"].pop(1)
    comparison["designs"][0]["uniform_T_max_K"] = None
    comparison["status"] = "partial"
    p2["uniform_comparison"]["uniform"].append(measured)
    first = save(tmp_path, "first", p1)
    save(tmp_path, "second", p2)
    result = read(first, tmp_path)
    assert result["designs"][0]["uniform_T_max_K"] == measured["T_max_K"]


@pytest.mark.parametrize("difference", ["case", "physics", "study", "step", "source", "reference", "ambiguous",
                                        "bad_duplicate_temperature", "unidentified_baseline", "symlink"])
def test_unrelated_or_ambiguous_peers_are_not_used(tmp_path, difference):
    case = tmp_path / "one"
    original, candidate = record("problem1"), record("problem2")
    second_case = case
    if difference == "case":
        second_case = tmp_path / "two"
    if difference == "physics":
        candidate["uniform_comparison"]["physics_id"] = "b"*64
    if difference == "study":
        candidate["baseline_transfer"]["study_id"] = "other"
    if difference == "step":
        candidate["baseline_transfer"]["CFD_iteration"] -= 1
    if difference == "source":
        candidate["uniform_comparison"]["source"] = "Other solid solver"
    if difference == "reference":
        candidate["reference_only"] = True
    if difference == "ambiguous":
        save(case, "also_compatible", candidate)
    if difference == "bad_duplicate_temperature":
        candidate["uniform_comparison"]["uniform"][0]["T_max_K"] = 308.
    if difference == "unidentified_baseline":
        original["baseline_transfer"].pop("study_id")
        candidate["baseline_transfer"].pop("study_id")
    first = save(case, "first", original)
    second = save(second_case, "second", candidate)
    if difference == "symlink":
        external = tmp_path / "other.json"
        second.rename(external)
        second.symlink_to(external)
    assert read(first, case) == original["uniform_comparison"]


def test_legacy_sweep_uses_true_peak_and_only_exact_loading(tmp_path):
    summary = record("problem2")
    summary.pop("uniform_comparison")
    summary["stage0"]["uniform_sweep"] = [[0, 300., 310.], [.125, 299.9, 314.], [.5, 299., 309.]]
    path = save(tmp_path, "old", summary)
    result = read(path, tmp_path)
    assert result["status"] == "partial"
    assert result["uniform"][1] == {"fraction": .125, "T_max_K": 299.9}
    assert result["designs"][0]["uniform_T_max_K"] == 299.9
    summary["verified_final"]["V_dia_mm3"] = 12.495
    save(tmp_path, "old", summary)
    result = read(path, tmp_path)
    assert result["eligible_volume_mm3"] == 100.
    assert result["designs"][0]["fraction"] == pytest.approx(.12495)
    assert result["designs"][0]["uniform_T_max_K"] is None
    summary["reference_only"] = True
    save(tmp_path, "old", summary)
    assert read(path, tmp_path) is None


def test_partial_and_missing_early_data_never_borrow_the_current_configuration(tmp_path):
    summary = record("problem2")
    declared = summary["uniform_comparison"]
    declared.update(status="partial", reason="Matching uniform solve unavailable.")
    declared["uniform"].pop(1)
    declared["designs"][0]["uniform_T_max_K"] = None
    path = save(tmp_path, "partial", summary)
    assert read(path, tmp_path) == declared
    summary.pop("uniform_comparison")
    summary["stage0"] = None
    summary["bom"] = {"heat_sink_volume_mm3": 100.}
    save(tmp_path, "partial", summary)
    result = read(path, tmp_path)
    assert result["uniform"] == [] and result["designs"][0]["uniform_T_max_K"] is None
    del summary["stage0"], summary["bom"]
    save(tmp_path, "partial", summary)
    assert read(path, tmp_path) is None


def test_rounded_full_loading_can_have_zero_gain(tmp_path):
    summary = record("problem1")
    fraction = float.fromhex("0x1.0000000000001p+0")
    summary["verified_final"].update(V_dia_mm3=100.*fraction, T_max=299.)
    comparison = summary["uniform_comparison"]
    comparison["uniform"][-1]["fraction"] = 1.
    comparison["designs"][0].update(fraction=fraction, V_dia_mm3=100.*fraction, T_max_K=299., uniform_T_max_K=299.)
    path = save(tmp_path, "full", summary)
    actual = read(path, tmp_path)
    assert actual["status"] == "complete"
    assert actual["designs"][0]["fraction"] == 1.
    assert actual["designs"][0]["uniform_T_max_K"] == actual["designs"][0]["T_max_K"]


@pytest.mark.parametrize("bad", ["stale", "linked", "nonfinite", "peak_mismatch", "invalid_json"])
def test_unusable_attachment_preserves_archived_results(tmp_path, bad):
    original = record("problem2")
    comparison = original.pop("uniform_comparison")
    path = save(tmp_path, "old", original)
    sidecar_path = path.with_name(SIDECAR.format("problem2"))
    attached = {"summary_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "comparison": comparison}
    if bad == "stale":
        attached["summary_sha256"] = "0"*64
    if bad == "nonfinite":
        comparison["uniform"][1]["T_max_K"] = float("nan")
    if bad == "peak_mismatch":
        comparison["designs"][0]["T_max_K"] = 299.2
    sidecar_path.write_text("[" if bad == "invalid_json" else json.dumps(attached))
    if bad == "linked":
        target = tmp_path / "external"
        sidecar_path.rename(target)
        sidecar_path.symlink_to(target)
    result = read(path, tmp_path)
    assert result["status"] == "partial" and "validation" in result["reason"]
    assert result["uniform"] == [{"fraction": 0, "T_max_K": 300.}, {"fraction": .5, "T_max_K": 299.}]
    assert result["designs"][0]["uniform_T_max_K"] is None
    assert original == json.loads(path.read_bytes())


def test_runs_zip_carries_attachment_and_reopens_both_designs_without_a_neighbour(client, tmp_path):
    case = tmp_path / "cases/coarse"
    summary = record("problem1")
    comparison = summary.pop("uniform_comparison")
    peer = record("problem2")["uniform_comparison"]
    comparison["designs"].extend(peer["designs"])
    comparison["uniform"].insert(1, peer["uniform"][1])
    original = save(case, "portable", summary)
    sidecar = original.with_name(SIDECAR.format("problem1"))
    sidecar.write_text(json.dumps({"summary_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
                                  "comparison": comparison}))
    (original.parent / "vd_final_problem1.csv").write_text("x,y,z,V,vd,T,kappa\n.001,.001,.001,1e-9,.25,299.9,390\n")
    (original.parent / "history_problem1.csv").write_text("iter,T_max\n0,300\n")
    rel = str(original.relative_to(tmp_path))

    def opened(path):
        response = client.post("/api/runs/open", json={"path": path})
        assert response.status_code == 200, response.text
        job = response.json()["job"]
        return client.get(f"/api/jobs/{job}/state").json()["summary"]["uniform_comparison"]

    assert opened(rel) == comparison
    archive = client.get("/api/runs/export", params={"path": rel})
    assert archive.status_code == 200
    with ZipFile(io.BytesIO(archive.content)) as data:
        exported = json.loads(data.read("case/results/portable/summary_problem1.json"))
        assert exported["uniform_comparison"] == comparison
    response = client.post("/api/runs/import", files={"file": ("portable.zip", archive.content)})
    assert response.status_code == 201, response.text
    imported, = response.json()["runs"]
    assert opened(imported) == comparison
    assert original.read_text() == json.dumps(summary)

    # A mismatched comparison in a ZIP fails validation before creating a case.
    exported["uniform_comparison"]["designs"][0]["uniform_T_max_K"] += 1.
    payload = {"config.json": case / "config.json", "summary_problem1.json": json.dumps(exported),
               "vd_final_problem1.csv": original.parent / "vd_final_problem1.csv",
               "history_problem1.csv": original.parent / "history_problem1.csv"}
    failed = upload(client, payload)
    assert failed.status_code == 422 and "uniform solve" in failed.json()["detail"]
