"""Transaction boundary for reading immutable results and comparing one region."""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from dataclasses import replace
from threading import RLock
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict
from pydantic import Field as Property

from . import catalog, ccx, foam, heat_flux
from .bundles import Attachments
from .compare import Mismatch, match, subtract
from .section import section
from .types import Field

Region = Annotated[str, Property(min_length=1, max_length=1200)]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    a: str = Property(pattern="^[a-f0-9]{48,64}$")
    b: str | None = Property(default=None, pattern="^[a-f0-9]{48,64}$")
    region: Region
    field: str = Property(min_length=1, max_length=80)
    side: int = Property(default=0, ge=0, le=1)
    plane: tuple[float, float, float, float | None] | None = None


class Overview(Selection):
    """One small batch. A section must use the offset resolved by the first view."""

    regions: list[Region] = Property(min_length=1, max_length=16)
    plane: tuple[float, float, float, float] | None = None


def adapter(src):
    return ccx if src["solver"] == catalog.CCX else foam


def stamp(src):
    """Invalidate on added, changed or missing dependencies, even after clearing the project cache."""
    case, folder = src["case_dir"], src["folder"]
    paths = [case / "step.json"]
    if src["solver"] == catalog.CCX:
        d = folder / "recheck" if src["stage"] == "recheck" else folder
        paths.extend(ccx.transfer_paths(src))
        paths.extend((folder / "analysis.json", d / "fields.npz", d / "solve.inp"))
    else:
        # No recursive walk through simulation times. Only the bound checkpoint and shared mesh matter.
        from .foam_source import dependency_paths

        paths.extend(dependency_paths(src))
    result = []
    for path in sorted(set(paths)):
        if path.resolve() != path:
            raise ValueError("Invalid dependency: " + path.name)
        try:
            st = path.stat()
            result.append((path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
        except FileNotFoundError:
            result.append((path, None))
    return tuple(result)


def revision(key, dependencies):
    """Hash dependencies so clients can identify cached records without receiving paths."""
    return catalog.fingerprint(["analyzer-v6", key, [[str(path), *stats] for path, *stats in dependencies]])


def extent(f: Field):
    """Use the display vertices and physical values, without sorting or encoding the field."""

    def maximum(v):
        if v is None:
            return 0.0
        length = max(float(np.linalg.norm(v[i : i + 65536], axis=1).max()) for i in range(0, len(v), 65536))
        if not np.isfinite(length):
            raise ValueError("Invalid vector length in field.")
        return length

    return dict(
        unit=f.unit,
        stats=dict(min=float(f.values.min()), max=float(f.values.max()), maxVector=maximum(f.vectors)),
        box=dict(
            lo=f.points.min(axis=0).tolist(),
            hi=f.points.max(axis=0).tolist(),
            maxMotion=maximum(f.displacement),
        ),
    )


def differences(a, b):
    def brief(v):
        s = json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(", ", ": "))
        return s if len(s) < 115 else s[:110] + "…"

    out = []

    def visit(key, left, right):
        if left == right or len(out) >= 64:
            return
        if isinstance(left, dict) and isinstance(right, dict):
            for k in sorted(left.keys() | right.keys()):
                visit(key + " · " + k, left.get(k), right.get(k))
        elif isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
            for i, (x, y) in enumerate(zip(left, right)):
                visit(key + f" [{i + 1}]", x, y)
        else:
            out.append(f"{key} · A {brief(left)} · B {brief(right)}")

    for key in sorted(a.keys() | b.keys()):
        visit(key, a.get(key), b.get(key))
    if not a or not b:
        out.append("Incomplete operating conditions.")
    return out


def calculate(q, src_a, src_b, a, b):
    info = dict(match="Single", mapping="", reason="", conditions=[], warnings=[])
    plots = {"a": a}
    if b is not None:
        plots["b"] = b
        cross = src_a["solver"] != src_b["solver"]
        try:
            if cross:
                m, t = (src_a, src_b) if src_a["solver"] == catalog.CCX else (src_b, src_a)
                if (
                    m["parent"] != t["id"]
                    or q.field != "T"
                    or not q.region.startswith("body:")
                    or a.location != "node"
                ):
                    raise Mismatch(
                        "Only the exact parent transfer and structural input temperatures can be checked."
                    )
                # Parent and child have different surface ordering. Compare their node incidence, not solver tags.
                a, b = replace(a, topology=""), replace(b, topology="")
            aligned, grade, digest = match(a, b)
            if cross and not np.allclose(a.values, aligned.values, rtol=0, atol=1e-6):
                raise Mismatch("Structural thermal load differs from the saved transfer.")
            plots["a"] = a
            plots["b"] = aligned
            info.update(match=grade, mapping=digest)
        except Mismatch as exc:
            grade = exc.grade
            if (
                len(a.xyz) != len(b.xyz)
                and not cross
                and a.unit == b.unit
                and a.location == b.location
                and a.basis == b.basis
            ):
                try:
                    step_a, step_b = (
                        catalog.read(src["case_dir"] / "step.json").get("sha256") for src in (src_a, src_b)
                    )
                except (OSError, ValueError, KeyError):
                    step_a = step_b = None
                if step_a and step_a == step_b:
                    grade = "Geometry match"
            info.update(match=grade, reason=str(exc))
    if q.plane:
        def cut_volume(volume, plane):
            cut, offset = section(volume, plane)
            if q.field in ccx.SLICE_STRESS:
                cut = ccx.slice_stress(cut, q.field, plane)
            return cut, offset

        plots["a"], offset = cut_volume(plots["a"], q.plane)
        info.update(offset=offset)
        if "b" in plots:
            try:
                plots["b"], _ = cut_volume(plots["b"], [*q.plane[:3], offset])
                if info["mapping"]:
                    plots["b"], _, _ = match(plots["a"], plots["b"])
            except ValueError as exc:
                plots.pop("b", None)
                info.update(match="Incompatible", mapping="", reason=str(exc))
    if info["mapping"]:
        plots["delta"] = subtract(plots["a"], plots["b"]).validate()
    return info, plots


class Service:
    def __init__(self, root, capacity=None):
        self.root = root
        self.attachments = Attachments()
        self.lock = RLock()
        self.limit = (
            capacity
            if capacity is not None
            else max(0, int(os.getenv("THEGO_ANALYZER_CACHE_MB", "192"))) << 20
        )
        self.cache = OrderedDict()
        self.meta = OrderedDict()

    def clear(self):
        self.cache.clear()
        self.meta.clear()

    def records(self):
        self.attachments.sweep()
        rows = catalog.sources(self.root())
        rows.update({k: v.src for k, v in self.attachments.items.items() if v.confirmed})
        return rows

    def lookup(self, key, rows=None):
        src = (self.records() if rows is None else rows).get(key)
        if src is None:
            raise ValueError("Result expired or changed. Select the source again.")
        return src

    def describe(self, src):
        key = (src["id"], stamp(src))
        if key not in self.meta:
            data = adapter(src).describe(src)
            if src.get("stage") == "recheck":
                data["metrics"].update(independent_CFD_accepted=src.get("recheck_accepted"))
                data["warnings"].append("Independent CFD recheck · no standalone parent checkpoint.")
            if key[1] != stamp(src):
                raise ValueError("Source changed during inspection.")
            if len(self.meta) >= 12:
                self.meta.popitem(last=False)
            self.meta[key] = data
        return {**catalog.public(src), **self.meta[key], "revision": revision(*key)}

    def _remember(self, key, value):
        if value.size <= self.limit:
            while self.cache and sum(f.size for f in self.cache.values()) + value.size > self.limit:
                self.cache.popitem(last=False)
            self.cache[key] = value

    def field(self, src, q):
        # All stress cuts reuse the unprojected tensor. Project only after
        # the section is known, so changing the plane cannot reuse old vectors.
        tensor = q.field in ccx.SLICE_STRESS
        if tensor and (q.plane is None or src["solver"] != catalog.CCX or not q.region.startswith("body:")):
            raise ValueError("Slice stress requires a CalculiX body and a section plane.")
        key = (src["id"], q.region, ccx.SLICE_STRESS if tensor else q.field, q.side, stamp(src))
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if q.field == heat_flux.FIELD and src["solver"] == catalog.CCX:
            # Share the hash-checked transfer and expensive boundary reconstruction
            # across visible bodies and the global overview, within the same LRU.
            source_key = (src["id"], "thermal", key[-1])
            thermal = self.cache.get(source_key)
            if thermal is None:
                thermal = ccx.thermal_source(src)
                self._remember(source_key, thermal)
            else:
                self.cache.move_to_end(source_key)
            value = ccx.load(src, q.region, q.field, q.side, thermal=thermal).validate()
        elif tensor:
            value = ccx.load(src, q.region, "Sxx", q.side, with_tensor=True).validate()
        else:
            value = adapter(src).load(src, q.region, q.field, q.side).validate()
        if key[-1] != stamp(src):
            raise ValueError("Source changed during field loading.")
        self._remember(key, value)
        return value

    def view(self, q):
        rows = self.records()
        sa = self.lookup(q.a, rows)
        sb = self.lookup(q.b, rows) if q.b else None
        initial = stamp(sa)
        other = None
        ma = self.describe(sa)
        a = self.field(sa, q)
        b = mb = None
        issue = ""
        if sb:
            try:
                other = stamp(sb)
                mb = self.describe(sb)
                b = self.field(sb, q)
            except ValueError as exc:
                issue = str(exc)
        info, plots = calculate(q, sa, sb, a, b)
        if issue:
            info.update(match="Incompatible", reason="B · " + issue)
        if mb:
            if ma["solver"] == mb["solver"]:
                info["conditions"] = differences(ma["conditions"], mb["conditions"])
            elif info["mapping"]:
                info["warnings"].append("Parent transfer consistency only · mapped nodal temperatures.")
            if ma["status"] != mb["status"]:
                info["conditions"].append("Different review status · inspect both source records.")
            if info["conditions"]:
                info["warnings"].append(
                    "Exploratory comparison · differences cannot be attributed to material alone."
                )
        for role, source in (("A", ma), ("B", mb)):
            if source:
                if source["status"] != "Accepted" and not source.get("demo"):
                    info["warnings"].append(role + " · " + source["status"])
                for w in source["warnings"]:
                    msg = w if "Demonstration only" in w else role + " · " + w
                    if msg not in info["warnings"]:
                        info["warnings"].append(msg)
        if initial != stamp(sa) or (other is not None and other != stamp(sb)):
            raise ValueError("Inputs changed during comparison. Select the records again.")
        info["revision"] = dict(
            a=revision(q.a, initial), b=revision(q.b, other) if other is not None else None
        )
        return info, plots, {"a": ma, "b": mb}

    def revisions(self, q):
        with self.lock:
            rows = self.records()
            return {
                role: revision(key, stamp(self.lookup(key, rows))) if key else None
                for role, key in (("a", q.a), ("b", q.b))
            }

    def overview_region(self, q):
        # Release the lock between regions to let interactive views and other tabs proceed.
        with self.lock:
            info, plots, _ = self.view(q)
        row = {role: extent(field) for role, field in plots.items()}
        return dict(region=q.region, **row), info["reason"], info["revision"]
