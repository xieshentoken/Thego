"""Lossless local display protocol. Offsets are relative to the padded JSON header."""

import hashlib
import hmac
import json
import struct

import numpy as np

from . import export

MEDIA = "application/vnd.thego.field-v1"
PAIR_MEDIA = "application/vnd.thego.pair-v1"
GEOMETRY = ("xyz", "ids", "points", "triangles", "samples")


def packet(info, plots, known, statistics=None, *, per_role=None):
    arrays = []

    def column(array):
        dtype = "f8" if array.dtype.kind == "f" else "i4"
        if (
            dtype == "i4"
            and array.size
            and (array.min() < -(2**31) or array.max() >= 2**31)
        ):
            raise ValueError("Result IDs exceed the supported display range.")
        raw = np.ascontiguousarray(array, dtype="<" + dtype)
        arrays.append(memoryview(raw).cast("B"))
        return {"column": len(arrays) - 1, "dtype": dtype, "shape": raw.shape}

    data = export.display(info, plots, encoder=column, statistics=statistics, per_role=per_role)
    plot = data["a"]
    digest = hashlib.sha256(info["revision"]["a"].encode())
    for name in GEOMETRY:
        if name in plot:
            desc = plot[name]
            digest.update(json.dumps([name, desc["dtype"], desc["shape"]]).encode())
            digest.update(arrays[desc["column"]])
    token = digest.hexdigest()
    shared = {}
    for role in ("b", "delta"):
        if role not in data:
            continue
        shared[role] = []
        for name in GEOMETRY:
            desc = data[role].get(name)
            ref = plot.get(name)
            if (desc and ref and desc["dtype"] == ref["dtype"] and desc["shape"] == ref["shape"]
                    and hmac.compare_digest(arrays[desc["column"]], arrays[ref["column"]])):
                # Even a reindexed B can have different original element IDs.
                shared[role].append(name)
                arrays[desc["column"]] = None
                del data[role][name]
    if token == known:
        for name in GEOMETRY:
            if name in plot:
                arrays[plot.pop(name)["column"]] = None
    return _chunks(data, token, arrays, token == known, shared)


def layers(token, meta, arrays):
    layers = {}
    columns = []
    for role, item in meta.items():
        extras = {}
        for name in item["names"]:
            index = len(columns)
            value = arrays[index]
            dtype = "u1" if name.endswith("_valid") else "<f8"
            columns.append(memoryview(np.ascontiguousarray(value, dtype=dtype)).cast("B"))
            extras[name] = dict(dtype=dtype.lstrip("<"), column=index, shape=value.shape)
        layers[role] = dict(extras=extras, peak=item["peak"], note=item["note"])
    return _chunks(dict(layers=layers), token, columns, False, {})


def _chunks(data, token, arrays, reuse, shared):
    sizes = [len(v) if v is not None else 0 for v in arrays]
    header = json.dumps(
        {"data": data, "geometry": token, "sizes": sizes, "reuse": reuse, "shared": shared},
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    chunks = [
        struct.pack("<4sI", b"TGF1", len(header)),
        header,
        bytes(-len(header) % 8),
    ]
    for array in arrays:
        if array is not None:
            chunks.extend((array, bytes(-len(array) % 8)))
    return chunks


def encode(info, plots, known, statistics=None):
    return b"".join(packet(info, plots, known, statistics))


def stream(chunks):
    """Bound each socket write, retaining views instead of joining large comparison fields."""
    block = 1 << 20
    for chunk in chunks:
        for start in range(0, len(chunk), block):
            yield chunk[start : start + block]
