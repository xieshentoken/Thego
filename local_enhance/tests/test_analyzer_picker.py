"""Saved-result picker identity, provenance and workspace-only aliases."""

import json
import os
from pathlib import Path

import pytest

from gui.analyzer import catalog, presentation
from .test_analyzer_routes import BASE, client


def test_alias_api_is_separate_from_results(tmp_path, monkeypatch):
    key = "a" * 64
    imported = "b" * 48
    records = {key: {"id": key}, imported: {"id": imported, "imported": True}}
    monkeypatch.setattr(catalog, "sources", lambda root: records.copy())
    path = BASE + "source/" + key + "/alias"
    with client(tmp_path) as c:
        for value in ["w" * 61, "x\ny", None]:
            assert c.put(path, json={"alias": value}).status_code == 422
        body = {"alias": " 复核 A "}
        assert c.put(path, json=body, headers={"origin": "https://example.org"}).status_code == 403
        for other in (imported, "c" * 64):
            assert c.put(path.replace(key, other), json=body).status_code == 422
        assert not (tmp_path / "workspace").exists()
        assert c.put(path, json=body).json() == {"id": key, "alias": "复核 A"}
        file = tmp_path / "workspace" / "analyzer-aliases" / (key + ".json")
        assert json.loads(file.read_text()) == {"alias": "复核 A"}
        assert c.put(path, json={"alias": ""}).json()["alias"] == ""
        assert list(tmp_path.rglob("*.json")) == [file]


def test_alias_never_follows_links(tmp_path):
    (tmp_path / "workspace").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        presentation.save_alias(tmp_path, "a" * 64, "x")
    with pytest.raises(ValueError):
        presentation.save_alias(tmp_path, "../file", "x")


def test_unknown_parent_and_reference_are_not_verified_designs():
    row = dict(solver="CalculiX", stage="result", step=312, summary=dict(similarity="x"))
    presentation.identify(row)
    assert row["design"] == "Other analyses" and "similarity" not in row["summary"]
    source = dict(solver="OpenFOAM", stage="verify-problem1-archive-" + "a" * 32,
                  study="0011223344cc", status="Reference only")
    presentation.identify(source)
    assert source["design"] == "Problem 1"
    assert source["result_kind"] == "Maximum-loading reference · Previous attempt"
    presentation.identify(row, source)
    assert row["parent_status"] == "Reference only"
    assert row["design"] == "Problem 1" and "Previous attempt" in row["result_kind"]


def test_similarity_requires_same_inputs_and_settings_but_does_not_equal_identity():
    report = dict(prediction={"warpage_um": 11.111}, files={"solve.inp": "a" * 64},
                  request={"settings": {"temperature": 300}})
    sample = presentation.mechanical(report, False)
    report["files"]["fields.npz"] = "b" * 64
    assert presentation.mechanical(report, False)["similarity"] == sample["similarity"]
    report["request"]["settings"]["temperature"] = 301
    assert presentation.mechanical(report, False)["similarity"] != sample["similarity"]
    report["files"].clear()
    assert "similarity" not in presentation.mechanical(report, False)


def test_pin_fin_saved_sources():
    root = os.getenv("THEGO_ANALYZER_FIXTURES")
    if not root or not (Path(root) / "projects" / "pin fin coldplate").is_dir():
        pytest.skip("Requires isolated pin fin coldplate results")
    from .analyzer_reference import reference

    ref = reference("pin_fin")
    with client(Path(root).resolve()) as c:
        rows = [r for r in c.get(BASE + "sources").json() if r["study"] == ref["study"]]
        assert len({r["id"] for r in rows}) == 7
        assert [r[0] for r in ref["results"]] == ["Problem 1", "Problem 2"]
        for name, peak, stress in ref["results"]:
            stress_row, thermal = sorted([r for r in rows if r["design"] == name], key=lambda r: r["solver"])
            assert stress_row["parent"] == thermal["id"] and stress_row["step"] == thermal["step"] == 312
            assert stress_row["summary"]["max_vm_MPa"] == pytest.approx(stress, abs=.005)
            assert thermal["summary"]["peak_K"] - 273.15 == pytest.approx(peak, abs=.0005)
        a, b = [r for r in rows if r["solver"] == "CalculiX" and r["design"] == "Baseline"]
        assert a["parent"] == b["parent"] and a["matrix"] == b["matrix"] == "Pure copper"
        assert a["summary"]["similarity"] == b["summary"]["similarity"]
        assert a["summary"]["field_digest"] != b["summary"]["field_digest"]


def test_gallery_surface_requires_bound_step_and_valid_geometry(tmp_path, monkeypatch):
    import struct
    import numpy as np
    from gui.analyzer import preview

    case = tmp_path / "part"
    binding = case / "cht-workflow" / "0123456789ab" / "binding.json"
    binding.parent.mkdir(parents=True)
    digest = "a" * 64
    binding.write_text(json.dumps({"source_sha256": digest}))
    step = case / "step.json"
    step.write_text(json.dumps({"sha256": digest}))
    pts = np.array([[1, 2, 3], [3, 2, 3], [1, 4, 3]], dtype=float)
    mesh = case / "step_surface.npz"
    np.savez_compressed(mesh, points=pts, faces=[[0, 1, 2]])
    row = dict(case_dir=case, id="b" * 64, study=binding.parent.name)
    monkeypatch.setattr(catalog, "sources", lambda root: {row["id"]: row})
    url = BASE + "source/" + row["id"] + "/surface/"
    with client(tmp_path) as c:
        assert c.get(BASE + "sources").json()[0]["preview"] == digest
        response = c.get(url + digest)
        assert response.headers["cache-control"] == "no-store"
        assert struct.unpack_from("<II", response.content) == (3, 1)
        assert struct.unpack_from("<3f", response.content, 8) == (-.5, -.5, 0.)
        assert struct.unpack_from("<3I", response.content, 44) == (0, 1, 2)
        assert c.get(url + "f" * 64).status_code == 422
        assert preview.geometry_key({**row, "imported": True}) is None
        step.write_text(json.dumps({"sha256": "f" * 64}))
        assert c.get(BASE + "sources").json()[0]["preview"] is None
        assert c.get(url + digest).status_code == 422
        step.write_text(json.dumps({"sha256": digest}))
        np.savez(mesh, points=pts, faces=[[0, 1, 3]])
        assert c.get(url + digest).status_code == 422
        mesh.unlink()
        mesh.symlink_to(binding)
        assert c.get(url + digest).status_code == 422
