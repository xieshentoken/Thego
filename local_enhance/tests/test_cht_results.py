import gzip
import json

import numpy as np

from gui import cht_results, server
from optimizer.cad_mesh import CadMesh, entity_interfaces, tetrahedron_faces

from .test_gui_server import client  # noqa: F401


def test_entity_interfaces_return_the_shared_face_only_between_distinct_entities():
    mesh = CadMesh(
        np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, -1]]),
        np.array([[0, 1, 2, 3], [0, 2, 1, 4]]), np.array([5, 9]),
    )
    _, _, contacts = tetrahedron_faces(mesh)
    [interface] = entity_interfaces(mesh, contacts)
    assert set(interface[:3]) == {0, 1, 2}
    assert set(interface[3:]) == {0, 1}


def test_cht_assets_and_section_field_validation(client, monkeypatch):
    case = server.ROOT / "cases" / "coarse"
    archive = case / cht_results.ARCHIVE
    archive.mkdir(parents=True)
    (case / "step.json").write_text(json.dumps({"sha256": "source-sha"}))
    info = {
        "schema": 1, "cadSha256": "source-sha", "step": 166,
        "bounds": {"lo": [0, 0, 0], "hi": [20, 30, 60]},
        "regions": [{"entity": 1, "fields": ["T"]}, {"entity": 3, "fields": ["T", "speed"]}],
    }
    (archive / "manifest.json").write_text(json.dumps(info))
    (archive / "3.surface.json.gz").write_bytes(gzip.compress(b'{"points": []}'))
    flow = {"lines": [[[0, 0, 0, 1.5], [2, 0, 0, 1.5]]]}
    (archive / "flow.json.gz").write_bytes(gzip.compress(json.dumps(flow).encode()))
    query = []

    def slice_result(path, revision, plane, coordinate, field, entities):
        assert path == archive
        query.append((plane, coordinate, field, entities))
        return gzip.compress(b'{"parts": []}')

    monkeypatch.setattr(cht_results, "section_bytes", slice_result)
    root = "/api/cht/coarse"
    assert client.get(root + "/manifest").json() == info
    assert client.get(root + "/manifest?optional=true").json() == info
    assert client.get(root + "/surface/3").json() == {"points": []}
    assert client.get(root + "/surface/17").status_code == 404
    assert client.get(root + "/flow").json() == flow
    assert client.get(root + "/section?plane=xy&position=500&field=speed&entity=1").status_code == 422
    assert client.get(root + "/section?plane=xy&position=1001&field=T&entity=1").status_code == 422
    valid = client.get(root + "/section?plane=xy&position=500&field=T&entity=3&entity=1")
    assert valid.json() == {"parts": []}
    assert query == [("xy", 30.0, "T", (1, 3))]
    (case / "step.json").write_text(json.dumps({"sha256": "different-source"}))
    assert client.get(root + "/flow").status_code == 409
    assert client.get(root + "/manifest?optional=true").status_code == 409


def test_checkpoint_fields_are_bound_to_study_stage_and_iteration(client, monkeypatch):
    case = server.ROOT / "cases/coarse"
    (case / "step.json").write_text(json.dumps({"sha256": "source-sha"}))
    study = "0a298fce6971"
    work = case / "cht-workflow"
    work.mkdir()
    (work / "current.json").write_text(json.dumps({"id": "b01234567890"}))
    api = "/api/cht/coarse"
    source = {}
    for stage, iteration, pressure in [("baseline", 42, 103620), ("verify-problem1", 27, 103621)]:
        folder = work / study / stage
        archive = folder / "visualization-v1"
        archive.mkdir(parents=True)
        audit = folder / "audit.json"
        audit.write_text(json.dumps({"iteration": iteration, "peak_K": 513, "reference_only": stage != "baseline"}))
        info = {"schema": 1, "step": iteration, "cadSha256": "source-sha",
                "checkpoint": {"study": study, "stage": stage, "iteration": iteration},
                "ranges": {"p": [pressure, pressure + 1]},
                "bounds": {"lo": [0, 0, 0], "hi": [20, 30, 60]},
                "regions": [{"entity": 1, "fields": ["T"]}, {"entity": 49, "fields": ["T", "p", "speed"]}]}
        (archive / "manifest.json").write_text(json.dumps(info))
        (archive / "49.surface.json.gz").write_bytes(gzip.compress(json.dumps({"fields": {"p": [pressure]}}).encode()))
        (archive / "flow.json.gz").write_bytes(gzip.compress(json.dumps({"stage": stage}).encode()))
        source[stage] = {"checkpoint": audit.relative_to(server.ROOT).as_posix()}

    baseline = source["baseline"]
    reference = source["verify-problem1"]
    assert client.get(f"{api}/manifest", params=baseline).json()["step"] == 42
    assert client.get(f"{api}/manifest", params=reference).json()["step"] == 27
    assert client.get(f"{api}/flow", params=reference).json()["stage"] == "verify-problem1"
    assert client.get(f"{api}/surface/49", params=reference).json()["fields"]["p"] == [103621]
    assert client.get(f"{api}/manifest").status_code == 404
    optional = client.get(f"{api}/manifest?optional=true")
    assert optional.status_code == 200 and optional.json() is None
    assert client.get("/api/cht/unknown-case/manifest?optional=true").status_code == 404
    assert all(run["has_fields"] for run in client.get("/api/runs").json())

    def sliced(path, revision, plane, coordinate, field, entities):
        assert path == work / study / "baseline/visualization-v1"
        assert (plane, coordinate, field, entities) == ("xy", 30.0, "p", (49,))
        return gzip.compress(b'{"parts": []}')

    monkeypatch.setattr(cht_results, "section_bytes", sliced)
    section = {**baseline, "plane": "xy", "position": 500, "field": "p"}
    assert client.get(f"{api}/section", params={**section, "entity": 49}).json() == {"parts": []}
    assert client.get(f"{api}/section", params={**section, "entity": 1}).status_code == 422

    manifest = work / study / "verify-problem1/visualization-v1/manifest.json"
    info = json.loads(manifest.read_text())
    info["checkpoint"]["stage"] = "verify-problem2"
    manifest.write_text(json.dumps(info))
    assert client.get(f"{api}/manifest", params=reference).status_code == 409
    assert client.get(f"{api}/manifest", params={**reference, "optional": "true"}).status_code == 409
