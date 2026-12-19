"""Transaction boundary for reading immutable results and comparing one region."""

from __future__ import annotations

import json
import stat
from collections import OrderedDict
from dataclasses import replace
from threading import RLock
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict
from pydantic import Field as Property

from . import catalog, ccx, ccx_source, foam, heat_flux, overlays
from .bundles import Attachments
from .compare import Mismatch, match, stats, subtract
from .section import section
from .types import Field
from . import body_ranges, field_cache, geometry_cache
from .disk_cache import DiskCache, fingerprint

Region = Annotated[str, Property(min_length=1, max_length=1200)]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    a: str = Property(pattern="^[a-f0-9]{48,64}$")
    b: str | None = Property(default=None, pattern="^[a-f0-9]{48,64}$")
    region: Region
    overlay: overlays.Overlay = "native"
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
        paths.extend(ccx.transitions.mechanics_paths(src))
        paths.extend((folder / "analysis.json", d / "fields.npz", d / "solve.inp"))
    else:
        # No recursive walk through simulation times. Only the bound checkpoint and shared mesh matter.
        from .foam_source import dependency_paths

        paths.extend(dependency_paths(src))
    result = []
    for path in sorted(set(paths)):
        if src["solver"] == catalog.CCX and path.resolve() != path:
            raise ValueError("Invalid dependency: " + path.name)
        try:
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                raise ValueError("Invalid dependency: " + path.name)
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

    peak = float(f.extras["glyph_MPa"].max()) if "glyph_MPa" in f.extras else maximum(f.vectors)
    return dict(
        unit=f.unit,
        stats=dict(min=float(f.values.min()), max=float(f.values.max()), maxVector=peak),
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


def calculate(q, src_a, src_b, a, b, *, certificates=None, defer=False):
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
            aligned, grade, digest = match(a, b, certificates=certificates)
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
                raw = cut
                cut = ccx.slice_stress(raw, q.field, plane)
                if q.overlay in overlays.AXES:
                    cut = replace(cut, extras={**cut.extras, **raw.extras})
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
    if q.overlay != "native":
        plots = {role: overlays.project(f, q) for role, f in plots.items()}
    if info["mapping"]:
        plots["delta"] = subtract(plots["a"], plots["b"]).validate()
    if q.overlay in overlays.AXES and not defer:
        plots = {role: overlays.principal(f, q.overlay, role == "delta") for role, f in plots.items()}
    return info, plots


class Service:
    def __init__(self, root, capacity=None):
        self.root = root
        self.disk = DiskCache(root)
        self.attachments = Attachments()
        self.lock = RLock()
        self.limit = capacity if capacity is not None else field_cache.budget("THEGO_ANALYZER_CACHE_MB")
        self.statistics = OrderedDict()
        self.summaries = OrderedDict()
        self.cache = OrderedDict()
        self.meta = OrderedDict()

    def clear(self):
        self.statistics.clear()
        self.summaries.clear()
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

    def _structural(self, src, dependencies):
        # Small records and disabled caches keep the direct adapter path.
        if not self.limit or adapter(src) is not ccx or not any(
            row[0].name == "fields.npz" and len(row) > 2 and row[2] >= 1 << 20
            for row in dependencies
        ):
            return {}
        key = (src["id"], "structural", dependencies)
        if key in self.cache:
            self.cache.move_to_end(key)
            dataset = self.cache[key]
        else:
            previous = (v for v in reversed(self.cache.values()) if isinstance(v, ccx_source.Source))
            dataset = ccx.read(src, previous, disk=None if src.get("imported") else self.disk)
            if stamp(src) != dependencies:
                raise ValueError("Source changed during structural loading.")
            self.remember(key, dataset)
        return {"dataset": dataset}

    def _body_geometry(self, mesh_key, tag, build):
        key = ("structural-body", mesh_key, tag)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        value = geometry_cache.body(self.disk, mesh_key, tag, build)
        self.remember(key, value)
        return value

    def describe(self, src):
        key = (src["id"], stamp(src))
        if key not in self.meta:
            data = adapter(src).describe(src, **self._structural(src, key[1]))
            if src.get("stage") == "recheck":
                data["metrics"].update(independent_CFD_accepted=src.get("recheck_accepted"))
                data["warnings"].append("Independent CFD recheck · no standalone parent checkpoint.")
            if key[1] != stamp(src):
                raise ValueError("Source changed during inspection.")
            if len(self.meta) >= 12:
                self.meta.popitem(last=False)
            self.meta[key] = data
        return {**catalog.public(src), **self.meta[key], "revision": revision(*key)}

    def remember(self, key, value):
        field_cache.remember(self.cache, self.limit, key, value)

    def field(self, src, q):
        tensor = overlays.needs_tensor(src, q)
        base = self._base_field(src, q, tensor)
        if q.overlay == "velocity":
            return overlays.velocity(base, self._base_field(src, q.model_copy(update={"field": "U"})))
        return base

    def _base_field(self, src, q, with_tensor=False):
        # All stress cuts reuse the unprojected tensor. Project only after
        # the section is known, so changing the plane cannot reuse old vectors.
        tensor = q.field in ccx.SLICE_STRESS
        if tensor and (q.plane is None or src["solver"] != catalog.CCX or not q.region.startswith("body:")):
            raise ValueError("Slice stress requires a CalculiX body and a section plane.")
        field = ccx.SLICE_STRESS if tensor else (q.field, "tensor") if with_tensor else q.field
        key = (src["id"], q.region, field, q.side, stamp(src))
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        pending = {}
        if q.field == heat_flux.FIELD and src["solver"] == catalog.CCX:
            # Share the hash-checked transfer and expensive boundary reconstruction
            # across visible bodies and the global overview, within the same LRU.
            source_key = (src["id"], "thermal", key[-1])
            thermal = self.cache.get(source_key)
            if thermal is None:
                thermal = ccx.thermal_source(src, self._structural(src, key[-1]).get("dataset"))
                self.remember(source_key, thermal)
            else:
                self.cache.move_to_end(source_key)
            value = ccx.load(src, q.region, q.field, q.side, thermal=thermal).validate()
        elif adapter(src) is ccx:
            options = self._structural(src, key[-1])
            if options:
                options["reuse"] = self._body_geometry
                if q.b and not q.plane and not src.get("imported"):
                    options["certificates"] = self.disk
                if q.field in (*ccx.STRESS[:3], "strain") and not src.get("imported"):
                    saved_key = (src["id"], "invariants", "principal" if q.field == "minimum" else q.field, key[-1])
                    saved = self.cache.get(saved_key)
                    if saved is None:
                        saved = ccx.verified_scalars(src, options["dataset"], self.disk, q.field)
                        self.remember(saved_key, saved)
                    options["scalars"] = saved
            if q.field in ccx.transitions.LABELS:
                def material_cache(loader):
                    saved_key = (src["id"], q.region, "material_fields", key[-1])
                    if saved_key in self.cache:
                        self.cache.move_to_end(saved_key)
                        return self.cache[saved_key]
                    pending[saved_key] = loader()
                    return pending[saved_key]
                options["material_cache"] = material_cache
            if tensor or with_tensor:
                options["with_tensor"] = True
            value = ccx.load(src, q.region, "Sxx" if tensor else q.field, q.side, **options).validate()
        elif adapter(src) is foam and q.region.startswith(("solid:", "fluid:")):
            def reuse(part, loader):
                subkey = (src["id"], q.region, part, key[-1])
                if subkey in self.cache:
                    self.cache.move_to_end(subkey)
                    return self.cache[subkey]
                pending[subkey] = loader()
                return pending[subkey]

            value = foam.load(src, q.region, q.field, q.side, reuse=reuse)
        else:
            value = adapter(src).load(src, q.region, q.field, q.side).validate()
        if key[-1] != stamp(src):
            raise ValueError("Source changed during field loading.")
        for subkey, data in pending.items():
            self.remember(subkey, data)
        self.remember(key, value)
        return value

    def view(self, q, *, defer=False):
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
        saved = self.limit and not sa.get("imported") and not (sb and sb.get("imported"))
        certificates = self.disk if saved and q.region.startswith("body:") and not q.plane else None
        info, plots = calculate(q, sa, sb, a, b, certificates=certificates, defer=defer)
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

    def tensor_fields(self, key):
        src = self.lookup(key)
        cached = self._structural(src, stamp(src)).get("dataset")
        if cached is not None:
            return cached.fields
        return ccx.read(src).fields

    def revisions(self, q):
        with self.lock:
            rows = self.records()
            return {
                role: revision(key, stamp(self.lookup(key, rows))) if key else None
                for role, key in (("a", q.a), ("b", q.b))
            }

    def has_field(self, source_id, region, field):
        # Only a hint to skip the loading illustration. The actual view always checks its revision.
        return any(len(k) == 5 and k[0] == source_id and (not region or k[1] == region)
                   and k[2] == field for k in self.cache)

    def display_stats(self, q, version, field):
        # Single unsliced cell plot. Overlay affects vector extrema.
        key = (q.a, version, q.region, q.field, q.side, q.overlay)
        with self.lock:
            if key not in self.statistics:
                data = stats(field)
                if not self.limit:
                    return data
                self.statistics[key] = data
                if len(self.statistics) > 64:
                    self.statistics.popitem(last=False)
            self.statistics.move_to_end(key)
            return self.statistics[key]

    def structural_batch(self, q, version):
        if not self.limit or not body_ranges.eligible(q):
            return None
        regions = list(dict.fromkeys(q.regions))
        key = fingerprint("structural-ranges", version, regions, q.field, q.overlay)
        with self.lock:
            if key in self.summaries:
                return self.summaries[key]
            records = self.records()
            sources = {r: self.lookup(k, records) for r, k in (("a", q.a), ("b", q.b)) if k}
            if any(adapter(src) is not ccx or src.get("imported") for src in sources.values()):
                return None
            entry = self.disk.get(key)
            if entry:
                return entry[0]
            datasets = {}
            for role, src in sources.items():
                dataset = self.cache.get((src["id"], "structural", stamp(src)))
                if dataset is None or "S" not in dataset.fields:
                    return None
                if role == "b" and (dataset.mesh is not datasets["a"].mesh or dataset.names != datasets["a"].names):
                    return None
                datasets[role] = dataset
        try:
            result = [body_ranges.row(q, region, datasets, extent) for region in regions]
        except ValueError:
            return None  # Preserve per-region diagnostics and incompatibility reasons.
        if version != self.revisions(q):
            raise ValueError("Inputs changed during overview. Select the records again.")
        with self.lock:
            self.summaries[key] = result
            while len(self.summaries) > 256:
                self.summaries.popitem(last=False)
        self.disk.put(key, result)
        return result

    def temperature_batch(self, q, version):
        """Hidden regions share the outer revision checks. Never evict visible volumes."""
        if q.b or q.plane or q.side or q.field != "T" or q.overlay != "native":
            return None
        with self.lock:
            src = self.lookup(q.a)
            if adapter(src) is not foam or not all(r.startswith(("solid:", "fluid:")) for r in q.regions):
                return None
        result = []
        source = None
        pending = {}
        for region in dict.fromkeys(q.regions):
            key = (q.a, version["a"], region)
            with self.lock:
                row = self.summaries.get(key)
            if row is None:
                try:
                    if source is None:
                        source = foam.Source(src)
                    row = {"region": region, "a": foam.temperature_extent(source, region)}
                except foam.ERRORS:
                    return None  # Preserve the detailed per-region diagnostics.
                pending[key] = row
            result.append(row)
        with self.lock:
            if pending and self.limit:
                if version != self.revisions(q):
                    raise ValueError("Inputs changed during overview. Select the records again.")
                self.summaries.update(pending)
                while len(self.summaries) > 256:
                    self.summaries.popitem(last=False)
        return result

    def overview_region(self, q):
        # Release the lock between regions to let interactive views and other tabs proceed.
        with self.lock:
            key = None
            if self.limit and q.region.startswith("body:") and not q.plane:
                rev = self.revisions(q)
                key = fingerprint("extent", rev, q.model_dump(exclude={"regions"}))
                cached = self.summaries.get(key)
                if cached is not None:
                    return cached
                if len(q.a) == 64 and (not q.b or len(q.b) == 64):
                    entry = self.disk.get(key)
                    if entry:
                        return tuple(entry[0])
            info, plots, _ = self.view(q)
        row = {role: extent(field) for role, field in plots.items()}
        answer = dict(region=q.region, **row), info["reason"], info["revision"]
        if key and not info["reason"] and info["revision"] == rev:
            with self.lock:
                self.summaries[key] = answer
                if len(self.summaries) > 256:
                    self.summaries.popitem(last=False)
                if len(q.a) == 64 and (not q.b or len(q.b) == 64):
                    self.disk.put(key, answer)
        return answer
