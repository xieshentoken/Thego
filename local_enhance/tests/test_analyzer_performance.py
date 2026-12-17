"""Correctness contracts for the optional high-volume display path."""

import json
import struct
from collections import OrderedDict

import numpy as np
import pytest

from gui.analyzer import field_cache, field_preview, foam, wire
from gui.analyzer.compare import stats
from gui.analyzer.service import Selection, Service
from gui.analyzer.types import Field


def packet(info, plot, known=None):
    data = wire.encode(info, {"a": plot}, known)
    magic, length = struct.unpack_from("<4sI", data)
    assert magic == b"TGF1"
    body = json.loads(data[8 : 8 + length])
    offset = 8 + length + (-length % 8)
    buffers = []
    for size in body["sizes"]:
        buffers.append(data[offset : offset + size])
        offset += size + (-size % 8)
    assert offset == len(data)
    for name, desc in body["data"]["a"].items():
        if isinstance(desc, dict) and "column" in desc:
            raw = np.frombuffer(buffers[desc["column"]], dtype="<" + desc["dtype"])
            np.testing.assert_array_equal(
                raw.reshape(desc["shape"]), getattr(plot, name)
            )
    return body


def test_incremental_full_precision_and_invalidation():
    xyz = np.array([[0.0, 0, 0], [1.0, 0, 0], [0.0, 1, 0]])
    values = np.array([1.0000000000000002, 2.99, 5.0])
    field = Field(
        xyz, values, "K", "cell", triangles=[[0, 1, 2]], vectors=xyz
    ).validate()
    info = {"revision": {"a": "v1"}}
    first = packet(info, field)
    assert first["data"]["a"]["stats"] == stats(field)
    token = first["geometry"]
    field.values = values + 1
    delta = packet(info, field, token)
    assert delta["reuse"] and not set(wire.GEOMETRY).intersection(delta["data"]["a"])
    field.ids = field.ids[::-1]
    assert not packet(info, field, token)["reuse"]
    field.ids = field.ids[::-1]
    assert not packet({"revision": {"a": "v2"}}, field, token)["reuse"]


def test_lru_accounting_and_clear(monkeypatch):
    monkeypatch.setenv("TEST_CACHE_MB", "0")
    assert field_cache.budget("TEST_CACHE_MB") == 0
    raw = np.zeros((8, 3))
    cache = OrderedDict()
    field_cache.remember(cache, raw.nbytes, "raw", raw)
    field_cache.remember(cache, raw.nbytes, "column", raw[:, 0])
    assert list(cache) == ["raw", "column"]
    field_cache.remember(cache, raw.nbytes, "copy", raw.copy())
    assert list(cache) == ["copy"]
    service = Service(lambda: None)
    q = Selection(a="f" * 64, field="T", region="solid:test")
    f = Field(raw, np.arange(8), "K", "cell").validate()
    assert service.display_stats(q, "one", f)["min"] == 0
    f.values = f.values + 1
    assert service.display_stats(q, "two", f)["min"] == 1
    service.clear()
    assert not service.statistics


def test_native_precision_and_corrupt_input(tmp_path):
    path = tmp_path / "T"
    prefix = (
        "object T; class volScalarField; format ascii; dimensions [0 0 0 1 0 0 0];\n"
    )
    body = (
        "internalField nonuniform List<scalar>\n50000\n(\n"
        + "1.0000000000000002\n" * 50000
        + ")\n;\n"
    )
    path.write_text(prefix + body)
    np.testing.assert_array_equal(
        foam.read_native(path, 50000), foam.read_field(path, 50000)
    )
    with pytest.raises(ValueError):
        foam.read_native(path, 50001)
    path.write_text(prefix + body.replace("1.0000000000000002", "nan", 1))
    with pytest.raises(ValueError):
        foam.read_native(path, 50000)


def test_preview_empty_or_wrong_source():
    assert field_preview.load({"solver": "CalculiX"}, "solid:test", "T") is None
    assert (
        field_preview.load(
            {"solver": "OpenFOAM", "stage": "baseline"}, "solid:test", "T"
        )
        is None
    )


def test_pair_packet_preserves_candidate_ids_and_principal_axes():
    from dataclasses import replace
    from gui.analyzer import overlays, compare

    xyz = np.eye(3)
    tensor = {"S" + k: np.full(3, j + 0.25) for j, k in enumerate(("xx", "yy", "zz", "xy", "xz", "yz"))}
    a = Field(xyz, tensor["Sxx"], "MPa", "cell", triangles=[[0, 1, 2]], extras=tensor).validate()
    b = replace(a, ids=a.ids + 30, values=a.values * -2, extras={k: -2*v for k,v in tensor.items()})
    plots = {r: overlays.principal(f, "axis1", r == "delta") for r, f in
             [("a", a), ("b", b), ("delta", compare.subtract(a,b).validate())]}
    info = {"revision": {"a": "first", "b": "second"}}
    for known in (None, "reuse"):
        chunks = wire.packet(info, plots, token if known else None)
        raw = b"".join(wire.stream(chunks))
        magic, size = struct.unpack_from("<4sI", raw)
        assert magic == b"TGF1"
        header = json.loads(raw[8:8+size])
        assert header["reuse"] == bool(known)
        token = header["geometry"]
        assert "ids" not in header["shared"]["b"]
        assert set(header["shared"]["delta"]) == set(wire.GEOMETRY)
        offset = 8 + size + (-size % 8)
        columns = []
        for length in header["sizes"]:
            columns.append(raw[offset:offset+length])
            offset += length + (-length % 8)
        assert offset == len(raw)
        for role, field in plots.items():
            entry = header["data"][role]
            assert entry["stats"] == stats(field)
            assert field.extras.keys() == entry["extras"].keys()
            for key, spec in {**entry, **entry["extras"]}.items():
                if isinstance(spec, dict) and "column" in spec:
                    values = np.frombuffer(columns[spec["column"]], "<"+spec["dtype"]).reshape(spec["shape"])
                    np.testing.assert_array_equal(values, field.extras.get(key, getattr(field, key, None)))
