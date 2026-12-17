"""Exercise the public result boundary without touching project or solver commands."""

import hashlib
import json
import os
import stat
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gui.analyzer import bundles, catalog, service
from gui.analyzer.routes import router

BASE = "/api/analyzer/"
ZIP = {"content-type": "application/zip"}


def client(root):
    app = FastAPI()
    app.include_router(router(lambda: root, Path(__file__).resolve().parents[1] / "gui/static"))
    return TestClient(app)


def pack(entries):
    blob = BytesIO()
    with ZipFile(blob, "w") as z:
        for name, data in entries:
            z.writestr(name, data)
    return blob.getvalue()


def test_boundaries(tmp_path):
    with client(tmp_path) as c:
        assert "Results Analyzer" in c.get("/analyzer").text
        assert c.post(BASE + "import", content=b"x").status_code == 415
        assert c.delete(BASE + "cache", headers={"origin": "https://example.org"}).status_code == 403
        assert c.post(BASE + "view", json={"a": "../test", "region": "x", "field": "T"}).status_code == 422


def test_reject_packages_without_leaving_payloads(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    link = ZipInfo("payload/link")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    test = {"schema": bundles.SCHEMA, "files": {"x": hashlib.sha256(b"y").hexdigest()}}
    bad = [
        b"unreadable",
        pack([("payload/../x", "x")]),
        pack([("/x", "x")]),
        pack([(link, "x")]),
        pack([("result.json", "{}"), ("RESULT.JSON", "{}")]),
        pack([("result.json", json.dumps(test)), ("payload/x", "x")]),
        pack([("result.json", '{"schema":"future","files":{}}')]),
        pack([("result.json", "[]")]),
        pack([("result.json", '{"schema":"thego.analyzer.v1","files":{}}'), ("payload/extra", "x")]),
    ]
    with client(tmp_path) as c:
        for data in bad:
            r = c.post(BASE + "import", content=data, headers=ZIP)
            assert r.status_code == 422 and r.json()["detail"]
        monkeypatch.setattr(bundles, "UNPACKED", 16)
        large = pack([("payload/data", bytes((1 << 20) + 30))])
        assert c.post(BASE + "import", content=large, headers=ZIP).status_code == 422
        monkeypatch.setattr(bundles, "LIMIT", 4)
        assert c.post(BASE + "import", content=b"12345", headers=ZIP).status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_recheck_identity(tmp_path):
    case = tmp_path / "step_001"
    aid = "a" * 32
    p = case / "mechanics" / aid / "analysis.json"
    p.parent.mkdir(parents=True)
    p.write_text(
        json.dumps(
            {
                "id": aid,
                "case": case.name,
                "engine": {"version": "2.23"},
                "request": {
                    "source": "baseline",
                    "iteration": 177,
                    "path": "cases/step_001/example",
                    "settings": {"basis": "demo"},
                },
                "verification": {"iteration": 52, "accepted": False, "engine": {"version": "2.24"}},
                "verdict": "unverified",
            }
        )
    )

    def rows(name):
        return list(catalog.rows_for_file(tmp_path, case, {"id": "pid", "name": name}, p))

    a, b = rows("Example")
    assert [r["id"] for r in rows("Renamed")] == [a["id"], b["id"]]
    assert a["id"] != b["id"] and b["parent_path"] is None
    assert [a["step"], b["step"]] == [177, 52]
    assert b["version"] == "2.24" and b["demo"] and not b["recheck_accepted"]


def test_cache_expiry_and_source_removal(tmp_path, monkeypatch):
    import numpy as np

    from gui.analyzer.types import Field

    s = service.Service(lambda: tmp_path, capacity=1024)
    obj = dict(id="a" * 64, solver="CalculiX", case_dir=tmp_path, folder=tmp_path, stage="result")
    q = service.Selection(a=obj["id"], region="body:s", field="T")
    p = tmp_path / "fields.npz"
    p.write_text("1")
    reads = []

    def load(*args):
        reads.append(1)
        return Field(np.zeros((2, 3)), np.repeat(float(p.read_text()), 2), "K", "node")

    monkeypatch.setattr(service.ccx, "load", load)
    assert s.field(obj, q) is s.field(obj, q)
    assert len(reads) == 1
    p.write_text("12")
    assert s.field(obj, q).values[0] == 12
    s.clear()
    assert s.field(obj, q).values[0] == 12 and len(reads) == 3
    p.unlink()
    with pytest.raises(FileNotFoundError):
        s.field(obj, q)


@pytest.mark.parametrize("solver", ["CalculiX", "OpenFOAM"])
def test_readonly_attachment_and_csv(solver):
    from .analyzer_reference import reference

    root = os.getenv("THEGO_ANALYZER_FIXTURES")
    if not root:
        pytest.skip("Requires isolated example assembly fixtures")
    ref = reference("thermal")
    with client(Path(root).resolve()) as c:
        sources = lambda: c.get(BASE + "sources").json()
        original = sources()
        record = next(
            r
            for r in original
            if r["solver"] == solver and r.get("study") == ref["study"] and r["step"] == 137
        )
        assert record["version"] != "Unknown"
        key = record["id"]
        data = c.get(BASE + "package/" + key)
        assert data.status_code == 200

        def preview():
            r = c.post(BASE + "import", content=data.content, headers=ZIP)
            assert r.status_code == 200, r.text[:150]
            assert sources() == original
            return r.json()["token"]

        path = BASE + "import/" + preview()
        assert c.delete(path).is_success and not c.post(path).is_success
        token = preview()
        r = c.post(BASE + "import/" + token)
        assert r.is_success and r.json()["id"] == token != key
        assert len(sources()) == len(original) + 1
        q = dict(a=key, b=token, region=f"body:{ref['chip']}", field="T")
        view = c.post(BASE + "view", json=q).json()
        assert view["match"] == "Exact match"
        assert view["delta"]["stats"]["min"] == view["delta"]["stats"]["max"] == 0
        out = c.post(BASE + "export", json=q)
        with ZipFile(BytesIO(out.content)) as z:
            m = json.loads(z.read("manifest.json"))
            assert m["mapping"] == view["mapping"]
            assert m["sources"]["b"]["package_sha256"]
            assert len(z.read("delta.csv").splitlines()) == m["statistics"]["a"]["count"] + 1
        assert c.delete(BASE + "cache").is_success
        assert c.delete(BASE + "import/" + token).is_success and sources() == original
        assert c.post(BASE + "view", json=q).status_code == 422
