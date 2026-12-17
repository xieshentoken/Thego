"""Use the same physical samples, weights and mapping for plots and downloads."""

from __future__ import annotations

import csv
import json
from base64 import b64encode
from io import TextIOWrapper
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

from .compare import stats


def encode(v):
    if v.size < 40000:
        return v.tolist()
    dtype = "f8" if v.dtype.kind == "f" else "i4"
    if dtype == "i4" and (v.min() < -(2**31) or v.max() >= 2**31):
        raise ValueError("Result IDs exceed the supported display range.")
    raw = np.ascontiguousarray(v, dtype="<" + dtype)
    return dict(dtype=dtype, width=1 if v.ndim == 1 else v.shape[1], base64=b64encode(raw).decode("ascii"))


def display(info, plots, *, encoder=encode, statistics=None, per_role=None):
    out = info.copy()
    for role, f in plots.items():
        data = {
            key: encoder(getattr(f, key))
            for key in ("xyz", "ids", "values", "vectors", "triangles", "samples", "points", "displacement")
            if getattr(f, key) is not None
        }
        out[role] = dict(
            data,
            location=f.location,
            unit=f.unit,
            vectorUnit=f.vector_unit or f.unit,
            stats=per_role[role] if per_role is not None else (
                statistics if statistics is not None and role == "a" else stats(f)
            ),
            note=f.note,
            extras={key: encoder(v) for key, v in f.extras.items()},
            offset=info.get("offset"),
        )
    return out


def weight_unit(f):
    if f.weights is None:
        return "Unavailable"
    return "mm³" if f.cells is not None or f.location == "cell" else "mm²"


def write(target, selection, info, plots, sources):
    manifest = dict(
        info,
        schema="thego.comparison.v1",
        selection=selection.model_dump(),
        convention="B − A · independent scalar values, componentwise vector change · reference geometry in mm",
        sources={k: {n: x for n, x in v.items() if n != "regions"} for k, v in sources.items() if v},
        statistics={},
    )
    with ZipFile(target, "w", compression=ZIP_DEFLATED, compresslevel=2) as archive:
        for role, f in plots.items():
            manifest["statistics"][role] = dict(
                stats(f),
                unit=f.unit,
                location=f.location,
                vectorUnit=f.vector_unit or f.unit,
                weight=weight_unit(f),
                basis=f.basis,
                topology=f.topology,
                note=f.note,
            )
            columns = dict(id=f.ids, x_mm=f.xyz[:, 0], y_mm=f.xyz[:, 1], z_mm=f.xyz[:, 2], value=f.values)
            if role == "delta":
                columns["candidate_id"] = plots["b"].ids
            if f.weights is not None:
                columns["weight"] = f.weights
            if f.vectors is not None:
                axes = ("qx_W_m2", "qy_W_m2", "qz_W_m2") if f.vector_unit == "W/m²" else ("vx", "vy", "vz")
                columns.update(zip(axes, f.vectors.T))
                if f.vector_unit == "W/m²":
                    columns["q_magnitude_W_m2"] = np.linalg.norm(f.vectors, axis=1)
            columns.update(f.extras)
            with (
                archive.open(role + ".csv", "w") as file,
                TextIOWrapper(file, encoding="utf-8", newline="") as out,
            ):
                w = csv.writer(out)
                w.writerow(columns.keys())
                w.writerows(zip(*columns.values()))
        if "delta" in plots:
            manifest["peak_difference"] = float(plots["b"].values.max() - plots["a"].values.max())
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
