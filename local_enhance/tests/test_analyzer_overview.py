"""Compact scene extents use the same physical samples and revisions as full views."""

import os
import re
from pathlib import Path

import numpy as np
import pytest
from fastapi import Request

from gui.analyzer import catalog, ccx, service

from .test_analyzer_matching import tetra
from .test_analyzer_routes import BASE, client

A, B = "a" * 64, "b" * 64
Q = dict(a=A, region="body:Lid", field="U")
OVERVIEW = BASE + "overview"


@pytest.fixture
def results(tmp_path, monkeypatch):
    sources = {}
    for key in (A, B):
        folder = tmp_path / key
        folder.mkdir()
        (folder / "fields.npz").write_text("1")
        sources[key] = dict(
            id=key, solver=catalog.CCX, case_dir=tmp_path, folder=folder, stage="result", status="Accepted"
        )

    def load(src, region, field, side):
        if region == "missing" or (region == "onlyA" and src["id"] == B):
            raise ValueError("Missing region.")
        f = tetra()
        f.vectors = f.xyz * (2 if src["id"] == B else 1)
        f.displacement = f.xyz / 100
        f.values = np.linalg.norm(f.vectors, axis=1)
        if region == "mismatch" and src["id"] == B:
            f.unit = "other"
        return f

    monkeypatch.setattr(catalog, "sources", lambda root: sources)
    monkeypatch.setattr(ccx, "load", load)
    monkeypatch.setattr(ccx, "describe", lambda src: dict(warnings=[], conditions={"power": 6}))
    with client(tmp_path) as c:
        yield c


def test_compact_extents_match_full_views(results, tmp_path):
    c = results
    for b in (None, B):
        q = dict(Q, b=b, plane=[0, 0, 1, 0.25])
        r = c.post(OVERVIEW, json=dict(q, regions=["body:Lid", "body:Other", "body:Lid"]))
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        assert str(tmp_path) not in r.text
        seen = r.json()
        assert not seen["issues"] and [x["region"] for x in seen["regions"]] == ["body:Lid", "body:Other"]
        view = c.post(BASE + "view", json=q).json()
        assert seen["revision"] == view["revision"]
        assert seen["revision"]["a"] == c.get(BASE + "source/" + A).json()["revision"]
        assert re.fullmatch("[a-f0-9]{64}", seen["revision"]["a"])
        assert seen["revision"]["b"] == (c.get(BASE + "source/" + B).json()["revision"] if b else None)
        row = seen["regions"][0]
        for role in ("a", "b", "delta") if b else ("a",):
            field, full = row[role], view[role]
            assert set(field) == {"unit", "stats", "box"}
            assert field["stats"] == {key: full["stats"][key] for key in ("min", "max", "maxVector")}
            assert field["box"]["hi"] == [0.75, 0.75, 0.25]
            assert field["box"]["lo"] == [0, 0, 0.25]
            assert field["box"]["maxMotion"] == pytest.approx(
                np.linalg.norm(full["displacement"], axis=1).max() if "displacement" in full else 0
            )
    (tmp_path / A / "fields.npz").write_text("12")
    revision = c.post(OVERVIEW, json=dict(Q, regions=["body:Lid"])).json()["revision"]
    assert revision["a"] != seen["revision"]["a"]


def test_unsupported_regions_and_incompatible_pairs_have_no_invented_extents(results):
    q = dict(Q, b=B, regions=["missing", "onlyA", "mismatch", "body:Lid"])
    reply = results.post(OVERVIEW, json=q).json()
    assert [x["region"] for x in reply["regions"]] == q["regions"][1:]
    single, unaligned, both = reply["regions"]
    assert "b" not in single and "delta" not in single
    assert "b" in unaligned and "delta" not in unaligned
    assert both["delta"]["stats"]["maxVector"] == 1
    assert [issue.split(" · ")[0] for issue in reply["issues"]] == q["regions"][:3]


def test_only_small_same_origin_batches_with_fixed_offset(results):
    q = dict(Q, regions=["body:Lid"])
    assert results.post(OVERVIEW, json=q, headers={"Origin": "https://example.net"}).status_code == 403
    for bad in ([], [""], ["x" * 1201], ["body:Lid"] * 17):
        assert results.post(OVERVIEW, json=dict(q, regions=bad)).status_code == 422
    assert results.post(OVERVIEW, json=dict(q, plane=[0, 0, 1, None])).status_code == 422
    assert results.post(OVERVIEW, json=dict(q, a="c" * 64)).status_code == 422


def test_mixed_revisions_are_rejected(results, tmp_path, monkeypatch):
    read = service.Service.overview_region

    def changed(self, q):
        result = read(self, q)
        if q.region == "first":
            (tmp_path / A / "fields.npz").write_text("updated")
        return result

    monkeypatch.setattr(service.Service, "overview_region", changed)
    r = results.post(OVERVIEW, json=dict(Q, regions=["first", "second"]))
    assert r.status_code == 422 and "changed" in r.json()["detail"]


def test_disconnect_stops_after_current_region(results, monkeypatch):
    loaded = []
    original = ccx.load

    def track(src, region, field, side):
        loaded.append(region)
        return original(src, region, field, side)

    async def disconnected(_):
        return bool(loaded)

    monkeypatch.setattr(ccx, "load", track)
    monkeypatch.setattr(Request, "is_disconnected", disconnected)
    r = results.post(OVERVIEW, json=dict(Q, regions=["first", "second"]))
    assert r.status_code == 400 and loaded == ["first"]


def test_reference_solid_range_matches_real_openfoam_checkpoint():
    from .analyzer_reference import reference

    root = os.environ.get("THEGO_ANALYZER_FIXTURES")
    if not root:
        pytest.skip("Requires isolated example assembly fixtures")
    ref = reference("thermal")
    with client(Path(root).resolve()) as c:
        src = next(
            item
            for item in c.get(BASE + "sources").json()
            if item["study"] == ref["study"] and item["stage"] == "baseline"
        )
        q = dict(a=src["id"], field="T", region=f"solid:{ref['chip']}")
        response = c.post(OVERVIEW, json=dict(q, regions=[f"solid:{ref['chip']}", f"solid:{ref['second_chip']}"]))
        assert response.status_code == 200 and len(response.content) < 2048
        result = response.json()
        assert not result["issues"] and len(result["regions"]) == 2
        assert result["regions"][0]["a"]["stats"]["max"] == pytest.approx(ref["peak_K"][0], abs=1e-5)
        full = c.post(BASE + "view", json=q).json()
        assert full["revision"] == result["revision"]
        assert full["a"]["stats"]["max"] == result["regions"][0]["a"]["stats"]["max"]
