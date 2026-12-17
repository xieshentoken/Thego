"""The rendered skin must not change the volume results or source boundaries."""
import json
import struct

import numpy as np
import pytest

from gui.analyzer import catalog, ccx, skin
from gui.analyzer.disk_cache import DiskCache, fingerprint
from gui.analyzer.types import Field
from optimizer.cad_mesh import CadMesh, tetrahedron_faces
from optimizer.mechanics import results
from .test_analyzer_routes import BASE, client


def test_limit_checksum_and_retention(tmp_path):
    d = DiskCache(lambda: tmp_path)
    assert d.settings(limit=1) == {"limit": 1, "bytes": 0}
    a, b = fingerprint("first"), fingerprint("second")
    data = np.arange(80000, dtype=np.float64)
    d.put(a, {"group": 3}, [data])
    meta, (restored,) = d.get(a)
    assert restored.flags.aligned and data.tobytes() == restored.tobytes() and meta["group"] == 3
    d.put(b, {}, [data])
    assert d.get(a) is None and d.settings()["bytes"] <= 1 << 20
    (d.folder() / (b + ".tgc")).write_bytes(b"bad" * 50)
    assert d.get(b) is None
    keep = d.folder() / "foreign.tgc"
    keep.write_bytes(b"keep")
    assert not d.settings(limit=0)["bytes"]
    d.put(a, {}, [data])
    assert not d.settings()["bytes"] and keep.read_bytes() == b"keep"
    assert not (d.folder() / (a + ".tgc")).exists()


def test_cache_link_and_storage_routes(tmp_path):
    path = "/api/storage/analyzer/cache"
    with client(tmp_path) as c:
        assert c.get(path).json()["limit"] == 2048
        for invalid in (-1, 16385, True, 2.1):
            assert c.put(path, json={"limit": invalid}).status_code == 422
        assert c.put(path, json={"limit": 8}).json()["limit"] == 8
        assert c.delete(path, headers={"origin": "https://example.org"}).status_code == 403
        assert c.delete(path).json() == {"limit": 8, "bytes": 0}
    other = tmp_path / "other"
    other.mkdir()
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    (unsafe / "cache").symlink_to(other, target_is_directory=True)
    disk = DiskCache(lambda: unsafe)
    disk.put(fingerprint("a"), True)
    with pytest.raises(ValueError):
        disk.settings(clear=True)
    assert not list(other.iterdir())


def test_face_sort_exact():
    mesh = CadMesh(np.eye(5, 3), np.array([[1, 2, 3, 0], [0, 3, 2, 4]]), np.array([1, 1]))
    for actual, expected in zip(tetrahedron_faces(mesh, packed=True), tetrahedron_faces(mesh)):
        np.testing.assert_array_equal(actual, expected)


def header(response, media):
    assert response.status_code == 200 and response.headers["content-type"] == media
    magic, size = struct.unpack_from("<4sI", response.content)
    assert magic == b"TGF1"
    return json.loads(response.content[8:8+size])


def test_skin_axes_and_hidden_extrema(tmp_path, monkeypatch):
    key = "a" * 64
    src = dict(id=key, case_dir=tmp_path, folder=tmp_path, solver=catalog.CCX, stage="result", status="Accepted")
    monkeypatch.setattr(catalog, "sources", lambda root: {key: src})
    monkeypatch.setattr(ccx, "describe", lambda src: dict(warnings=[], conditions={"power": 5}))
    n = 40000
    values = np.arange(n, dtype=float)
    xyz = np.column_stack([values, values+1, values+2])
    f = Field(xyz, values, "MPa", "cell", ids=np.arange(n)+1, triangles=np.array([[0, 1, 2], [1, 2, 3]]),
              samples=np.array([[5, 5, 5], [0, 0, 0]]), weights=np.ones(n),
              extras={"S"+k: values if k=="xx" else np.zeros(n) for k in ccx.COMPONENTS}).validate()
    monkeypatch.setattr(ccx, "load", lambda *args, **kwargs: f)
    selection = dict(a=key, field="Sxx", overlay="axis1", region="body:Base")
    with client(tmp_path) as c:
        hdr = {"X-Thego-Skin": "1"}
        first = header(c.post(BASE+"view", json=selection, headers=hdr), skin.MEDIA)
        data = first["data"]
        assert data["skin"]["count"] == 2 and data["a"]["stats"]["count"] == n
        assert data["a"]["stats"]["maxId"] == n and not data["a"]["extras"]
        hdr["X-Thego-Geometry"] = first["geometry"]
        assert header(c.post(BASE+"view", json=selection, headers=hdr), skin.MEDIA)["reuse"]
        q = dict(selection=selection, token=data["skin"]["token"])
        layer = header(c.post(BASE+"axes", json=q), skin.LAYER)["data"]["layers"]["a"]
        assert layer["peak"] == n-1 and layer["extras"]["axis1_valid"]["dtype"] == "u1"
        assert "e3x" not in layer["extras"]
        hidden = c.post(BASE+"probe", json=dict(q, role="a", sample=n)).json()
        assert hidden["index"] == -1 and hidden["a"]["extras"]["sigma1_MPa"] == [n-1]
        assert c.post(BASE+"probe", json=dict(q, role="a", position=xyz[5].tolist())).json()["index"] == 1
        assert c.post(BASE+"probe", json=dict(q, role="a", sample=2, position=[0,0,0])).status_code == 422
        (tmp_path / "fields.npz").write_bytes(b"new revision")
        assert c.post(BASE+"axes", json=q).status_code == 422
        assert c.post(BASE+"probe", json=dict(q, role="a", sample=n)).status_code == 422


def test_vm_and_strain_are_exact_reference_scalars():
    from types import SimpleNamespace
    tensor = np.random.default_rng(357).normal(size=(5000, 6))
    ids = np.arange(0, len(tensor), 2)
    ds = SimpleNamespace(fields={"S": tensor, "E": tensor})
    expected = results.invariants(tensor[ids])[0]
    assert ccx.cell_value(ds, "vm", ids).tobytes() == expected.tobytes()
    assert ccx.cell_value(ds, "strain", ids).tobytes() == (expected * (2e6/3)).tobytes()
