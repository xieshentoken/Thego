"""Resolve one immutable thermal checkpoint, or one old standalone VTU snapshot."""

from __future__ import annotations

import json
import re
from math import prod
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np

from optimizer.cht.analyzer_mesh import MESH_FILES
from optimizer.cht.binding import digest
from optimizer.cht.foam_data import patches
from optimizer.cht.shared_mesh import require


def safe_name(name):
    require(
        isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,180}", name),
        "Unsafe OpenFOAM region or patch identifier.",
    )
    return name


def npz(path, keys):
    # Limit the inner archive too. Reject pickles, huge headers and duplicate names.
    try:
        with ZipFile(path) as z:
            sizes = z.infolist()
            require(
                len(sizes) <= 20000
                and len({x.filename for x in sizes}) == len(sizes)
                and sum(x.file_size for x in sizes) <= 4 << 30
                and all(x.file_size <= 512 << 20 for x in sizes),
                "Invalid thermal data archive.",
            )
            for key in keys:
                info = z.getinfo(key + ".npy")
                with z.open(info) as raw:
                    version = np.lib.format.read_magic(raw)
                    require(version in ((1, 0), (2, 0)), f"Unsupported array format for {key}.")
                    read = (
                        np.lib.format.read_array_header_1_0
                        if version == (1, 0)
                        else np.lib.format.read_array_header_2_0
                    )
                    shape, _, dtype = read(raw)
                    require(
                        dtype.kind in ("U" if key == "patches" else "iuf")
                        and len(shape) in (1, 2)
                        and all(0 <= n <= 32_000_000 for n in shape)
                        and prod(shape) * dtype.itemsize == info.file_size - raw.tell(),
                        f"Invalid {key} shape or type in {path.name}.",
                    )
        with np.load(path, allow_pickle=False) as z:
            return {k: z[k] for k in keys}
    except (BadZipFile, KeyError, EOFError) as exc:
        raise ValueError(f"{path.name}: missing or invalid data.") from exc


class Source:
    """All paths must descend from the bound case, including shared topology."""

    def __init__(self, src, *, verify=True):
        self.verify = verify
        self.case = Path(src["case_dir"])
        self.work = Path(src["folder"])
        self.legacy = src["stage"] == "legacy"
        self.study = self.work.parent
        self.step = src["step"]
        require(
            self.work.is_relative_to(self.case)
            and self.work.resolve() == self.work
            and self.work.is_dir()
            and self.work != self.case,
            "Wrong checkpoint directory.",
        )
        require(
            self.case.resolve() == self.case
            and self.case.is_dir()
            and (src.get("imported") or src.get("case", self.case.name) == self.case.name),
            "Invalid result case directory.",
        )
        require(
            (self.legacy and self.work == self.case / "cht" and src.get("study") is None)
            or (
                not self.legacy
                and self.work.name == src["stage"]
                and re.fullmatch(r"(baseline|verify-problem[12])(-archive-[0-9a-f]{32})?", self.work.name)
                and self.study.parent == self.case / "cht-workflow"
                and re.fullmatch(r"[a-f0-9]{12}", self.study.name)
                and src.get("study", self.study.name) == self.study.name
            ),
            "OpenFOAM stage mismatch.",
        )
        self.archive = self.work / "visualization-v1"
        self.transfer = self.work / "transfer-v1"
        self.inputs = {}
        self.checked = set()
        self.warnings = []
        self.record = self.read(self.transfer / "manifest.json", optional=True)
        if self.record:
            self.inputs = self.record.get("inputs", {})
            require(isinstance(self.inputs, dict), "Invalid thermal transfer hashes.")
        self.cad = self.read(self.case / "step.json")
        self.manifest = self.read(self.archive / "manifest.json", optional=True)
        self.audit = {} if self.legacy else self.read(self.work / "audit.json")
        self.binding = {} if self.legacy else self.read(self.study / "binding.json", optional=True)
        self.snapshot = self.read(self.work / "input-snapshot.json", optional=True)
        self.parent = []
        # Shared-grid verifications retain only their own writeback and the exact baseline step.
        if "baseline_iteration" in self.snapshot and "conditions" not in self.snapshot:
            base = self.study / "baseline"
            audit = self.read(base / "audit.json", optional=True)
            config = self.read(base / "input-snapshot.json", optional=True)
            if (
                audit.get("iteration") == self.snapshot["baseline_iteration"]
                and config.get("mesh_sha256") == self.binding.get("mesh_sha256")
                and self.binding
            ):
                self.parent = [base / "audit.json", base / "input-snapshot.json"]
                self.snapshot = {**config, **self.snapshot}
            else:
                self.warnings.append("The original baseline conditions are unavailable.")
        self.conditions = self.snapshot.get("conditions", {})
        self.compact = self.read(self.transfer / "compact.json", optional=True)
        if self.legacy:
            require(
                self.manifest and not self.manifest.get("checkpoint"), "Missing standalone OpenFOAM archive."
            )
        else:
            require(
                self.step == self.audit["iteration"] and type(self.step) is int and self.step > 0,
                "Stale OpenFOAM checkpoint iteration.",
            )
            if self.binding:
                require(self.binding["source_sha256"] == self.cad["sha256"], "Study STEP mismatch.")
                for info in (self.audit, self.snapshot):
                    require(
                        info.get("mesh_sha256", self.binding["mesh_sha256"]) == self.binding["mesh_sha256"],
                        "Mismatched OpenFOAM mesh fingerprint.",
                    )
        if self.manifest:
            require(
                self.manifest["schema"] == 1
                and self.manifest["cadSha256"] == self.cad["sha256"]
                and self.manifest["step"] == self.step,
                "OpenFOAM visualization does not match STEP or iteration.",
            )
            if not self.legacy:
                # The existing archive move preserves the original checkpoint identity.
                archived = re.fullmatch(r"(baseline|verify-problem[12])-archive-[0-9a-f]{32}", self.work.name)
                expected = dict(
                    study=self.study.name,
                    stage=archived[1] if archived else self.work.name,
                    iteration=self.step,
                )
                require(
                    self.manifest["checkpoint"] == expected, "Visualization belongs to another checkpoint."
                )
        self.visual = {}
        for entry in self.manifest.get("regions", []):
            name = safe_name(entry["region"])
            require(
                name not in self.visual
                and isinstance(entry["entity"], int)
                and 0 < entry["cells"] <= 20_000_000,
                "Invalid or duplicate region in visualization.",
            )
            self.visual[name] = entry
        self.tags = self.binding.get("tags") or {k: v["entity"] for k, v in self.visual.items()}
        self.counts = self.binding.get("hex_counts") or self.binding.get("cell_counts", {})
        self.air = self.binding.get("air")
        require(
            set(self.counts).issubset(self.tags) and (not self.air or self.air in self.tags),
            "Unbound OpenFOAM cell or fluid region.",
        )
        require(len(set(self.tags.values())) == len(self.tags), "Duplicate region entity IDs.")
        for key, tag in self.tags.items():
            safe_name(key)
            require(isinstance(tag, int) and tag > 0, "Invalid physical entity.")
            if key in self.visual:
                region = self.visual[key]
                require(
                    tag == region["entity"] and self.counts.get(key, region["cells"]) == region["cells"],
                    f"{key}: mismatched visualization region.",
                )
        if self.record:
            expected_source = "baseline" if src["stage"].startswith("baseline") else "verification"
            require(
                self.record["schema"] == 1
                and self.record["study"] == self.study.name
                and self.record["stage"] == self.work.name
                and self.record["iteration"] == self.step
                and self.record["source"] == expected_source
                and self.record["regions"] == self.binding.get("solids")
                and self.record["units"] == dict(points="mm", volume="m3", temperature="K", fraction="1"),
                "Thermal transfer belongs to another study, stage or region set.",
            )
            report = self.record["report"]
            require(
                report["mesh_sha256"] == self.binding["mesh_sha256"]
                and report["iteration"] == self.step
                and report["source"] == expected_source
                and report["accepted"] == self.audit["accepted"],
                "Incorrect thermal mapping provenance.",
            )
            if expected_source == "verification":
                recipe = self.record.get("recipe")
                require(
                    isinstance(recipe, str)
                    and recipe in self.inputs
                    and recipe.startswith("results/")
                    and ".." not in Path(recipe).parts,
                    "Missing verified recipe association.",
                )

    def path(self, path, optional=False, check=True):
        require(
            path.is_relative_to(self.case) and path.resolve() == path, f"Unsafe thermal source: {path.name}"
        )
        if optional and not path.exists():
            return None
        require(path.is_file() and path.stat().st_size <= (2 << 30), f"{path.name} is missing or too large.")
        if self.verify and check and path not in self.checked:
            expected = self.inputs.get(path.relative_to(self.case).as_posix())
            if expected:
                require(
                    digest(path) == expected,
                    f"{path.relative_to(self.case)}: file has changed since transfer.",
                )
            self.checked.add(path)
        return path

    def read(self, path, optional=False):
        f = self.path(path, optional=optional)
        if not f:
            return {}
        require(f.stat().st_size <= 32 << 20, f"{path.name} is too large.")
        data = json.loads(f.read_bytes())
        require(isinstance(data, dict), f"Invalid {path.name}.")
        # FastAPI serializes metadata as finite JSON only.
        json.dumps(data, allow_nan=False)
        return data

    def raw(self, name, field, optional=False, check=True):
        return self.path(self.work / str(self.step) / safe_name(name) / safe_name(field), optional, check)

    def mesh_file(self, name, key, check=True):
        relative = Path("constant") / safe_name(name) / "polyMesh" / key
        local = self.path(self.work / relative, True, check)
        if local:
            return local
        require(
            relative.as_posix() in self.compact.get("retired", []),
            f"{name}: missing {key} without Reanalysis record.",
        )
        shared = self.path(self.study / "mesh" / relative, check=check)
        if check:
            expected = self.inputs.get((self.work / relative).relative_to(self.case).as_posix())
            require(
                expected and digest(shared) == expected, f"{name}: replacement topology is not identical."
            )
        return shared

    def files(self, name):
        return {k: self.mesh_file(name, k) for k in MESH_FILES}

    def groups(self, name):
        raw = patches(self.mesh_file(name, "boundary"))
        for key in raw:
            safe_name(key)
        return {k: v for k, v in raw.items() if int(v["nFaces"]) > 0}

    def vtu(self, name, optional=False):
        return self.path(self.archive / f"{self.visual[name]['entity']}.vtu", optional)

    def is_fluid(self, name):
        return name == self.air if self.air else self.visual.get(name, {}).get("kind") == "fluid"

    def projected(self):
        path = self.path(self.transfer / "solid.npz")
        require(digest(path) == self.record["sha256"], "Damaged solid thermal transfer archive.")
        return path


RAW_FIELDS = ("T", "U", "p", "p_rgh", "wallHeatFlux", "qr")


def dependency_paths(src):
    """Stat inputs only. Include future files, both compact and expanded mesh paths."""
    s = Source(src, verify=False)
    paths = {
        s.case / "step.json",
        s.archive / "manifest.json",
        s.transfer / "manifest.json",
        s.transfer / "compact.json",
        s.work / "input-snapshot.json",
    }
    for entry in s.visual.values():
        paths.add(s.archive / f"{entry['entity']}.vtu")
    if not s.legacy:
        paths.update(s.work / name for name in ("audit.json", "wet-wall.csv", "frozen-wall.npz"))
        paths.update(
            s.study / name
            for name in ("binding.json", "mother.npz", "wall-geometry.npz", "wet-addressing.npz")
        )
        from .transitions import design_path
        design = design_path(s.case, s.study.name, s.work.name)
        if design:
            paths.update((design, design.parent / "run_manifest.json", s.study / "config-snapshot.json"))
        paths.add(s.transfer / "solid.npz")
        if "baseline_iteration" in s.snapshot:
            paths.update(s.study / "baseline" / key for key in ("audit.json", "input-snapshot.json"))
        for name in s.counts:
            safe_name(name)
            paths.update(s.work / str(s.step) / name / key for key in (*RAW_FIELDS, "betavSolid"))
            for folder in (s.work, s.study / "mesh"):
                paths.update(
                    folder / "constant" / name / "polyMesh" / key for key in (*MESH_FILES, "boundary")
                )
    require(
        all(p.resolve() == p for p in {f.parent for f in paths})
        and all(f.is_relative_to(s.case) and not f.is_symlink() for f in paths), "Unsafe OpenFOAM cache dependency."
    )
    return sorted(paths)


def package_files(src):
    s = Source(src)
    out = {s.path(s.case / "step.json")}
    keys = [s.archive / "manifest.json", *s.parent]
    for name in s.visual:
        keys.append(s.vtu(name, optional=True))
    if not s.legacy:
        keys += [s.work / k for k in ("audit.json", "input-snapshot.json", "wet-wall.csv", "frozen-wall.npz")]
        keys += [
            s.study / k for k in ("binding.json", "mother.npz", "wall-geometry.npz", "wet-addressing.npz")
        ]
        for name in s.counts:
            fields = RAW_FIELDS if s.is_fluid(name) else ("T", "betavSolid")
            paths = [s.raw(name, field, optional=True) for field in fields]
            keys.extend(paths)
            if any(paths):
                for key in (*MESH_FILES, "boundary"):
                    rel = Path("constant") / name / "polyMesh" / key
                    if (s.work / rel).exists() or rel.as_posix() in s.compact.get("retired", []):
                        keys.append(s.mesh_file(name, key))
        if s.record:
            keys += [s.transfer / "manifest.json", s.transfer / "compact.json", s.projected()]
    for key in keys:
        if key and s.path(key, optional=True):
            out.add(key)
    return sorted(out)
