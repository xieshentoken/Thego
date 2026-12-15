"""Resolve a saved tetrahedral job and its own CHT checkpoints without modifying it."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Literal

import numpy as np

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import CadMesh, METADATA, RUN_MESH, SOURCE, read_metadata
from optimizer.cad_setup import cad_setup
from optimizer.cht.binding import MESH_FILES, digest
from optimizer.cht.optimization import TransferredBackend, workflow_config
from optimizer.cht.shared_mesh import require
from optimizer.cht.temperature_transfer import from_checkpoint
from optimizer.config import load_config

from .cases import case_config_path
from .run_history import read_checkpoint

ThermalSource = Literal["final", "continuous", "baseline", "verification"]


def supports_tetra(job):
    return bool(job.status == "done" and job.backend_name == "python" and job.cfg.path
                and job.cfg.raw.get("cad") and not job.cfg.transient
                and not job.cfg.manufacturing.get("design_voxel_size_mm")
                and job.mode in ("problem1", "problem2") and job.summary
                and job.summary.get("verified_final") and job.out_dir
                and all((job.out_dir / name).is_file() for name in
                        (RUN_MESH, "config.json", f"vd_final_{job.mode}.csv")))


class Inputs:
    """Fingerprint only explicitly selected case-local files before reading and after packing."""
    def __init__(self, case, run, mode):
        self.case = case.resolve()
        self.run = run.resolve()
        self.mode = mode
        self.hashes = {}
        if mode == "baseline":
            self.study = self.run.parent
            self.summary = None
            audit = self.read(self.run / "audit.json")
            self.link = dict(study_id=self.study.name, CFD_iteration=audit["iteration"], CFD_peak_K=audit["peak_K"])
            return
        require(mode in ("problem1", "problem2") and self.run.is_relative_to(self.case / "results"),
                "Invalid result directory.")
        self.summary_path = self.run / f"summary_{mode}.json"
        self.summary = self.read(self.summary_path)
        require(self.summary["mode"] == mode and self.summary.get("backend", "python") == "python",
                "Expected a saved steady STEP design.")
        self.link = self.summary.get("baseline_transfer")
        if self.link:
            key = self.link["study_id"]
            require(re.fullmatch(r"[0-9a-f]{12}", key), "Invalid study identifier.")
            self.study = self.case / "cht-workflow" / key

    @classmethod
    def for_job(cls, job):
        require(supports_tetra(job), "Open a finished steady tetrahedral STEP design.")
        files = cls(job.cfg.base_dir, job.out_dir, job.mode)
        require(files.summary["verified_final"] == job.summary["verified_final"]
                and files.link == job.summary.get("baseline_transfer"),
                "The saved result changed. Reopen the run.")
        return files

    @classmethod
    def for_checkpoint(cls, root, path, iteration, source):
        item = read_checkpoint(root, path)
        stage = item["stage"]
        require(item["accepted"] and not item["reference_only"] and item["iteration"] == iteration
                and Path(path).parent.name == stage, "Reopen the accepted current checkpoint.")
        case = case_config_path(root, item["case"]).parent.resolve()
        study = case / "cht-workflow" / item["study"]
        if stage == "baseline":
            require(source == "baseline", "Select the copper baseline.")
            files = cls(case, study / stage, stage)
        else:
            require(source == "verification" and stage in ("verify-problem1", "verify-problem2"),
                    "Select a recipe verification.")
            mode = stage.removeprefix("verify-")
            stages = study / "stages.json"
            require(stages.resolve() == stages, "Invalid stage record.")
            summary = Path(json.loads(stages.read_text())[mode]["result"]["summary"])
            files = cls(case, case / summary.parent, mode)
            require(files.link and files.study == study, "Different verification study.")
        _, audit = files.checkpoint(source)
        require(audit["iteration"] == iteration, "The checkpoint changed. Reopen the result.")
        return files

    def track(self, path):
        require(path.is_relative_to(self.case) and path.resolve() == path and path.is_file(),
                f"Missing or unsafe input: {path.name}.")
        name = path.relative_to(self.case).as_posix()
        value = digest(path)
        require(self.hashes.setdefault(name, value) == value, f"{path.name} changed during export.")
        return path

    def read(self, path):
        return json.loads(self.track(path).read_text())

    def verify(self):
        for name in self.hashes:
            self.track(self.case / name)

    def checkpoint(self, source):
        require(self.link, "No linked CHT study.")
        verify = source == "verification"
        stage = "verify-" + self.mode if verify else "baseline"
        stages = self.read(self.study / "stages.json")
        work = self.study / stage
        if verify:
            saved = stages.get(self.mode, {}).get("result", {}).get("summary")
            require(saved == self.summary_path.relative_to(self.case).as_posix(),
                    "No verification for this recipe. A different run cannot supply its temperatures.")
        entry = stages.get(stage, {})
        require(entry.get("status") == "done", "No completed " + stage + " checkpoint.")
        audit = self.read(work / "audit.json")
        require(audit.get("accepted") is True and not audit.get("reference_only") and entry.get("result") == audit
                and type(audit["iteration"]) is int and audit["iteration"] > 0,
                "Checkpoint is unaccepted or differs from its stage record.")
        if verify:
            require(np.isclose(audit["mother_diamond_mm3"], self.summary["verified_final"]["V_dia_mm3"],
                               rtol=1e-8, atol=1e-8), "Verification diamond volume mismatch.")
        else:
            require(audit["iteration"] == self.link["CFD_iteration"]
                    and audit["peak_K"] == self.link["CFD_peak_K"], "Baseline changed after optimisation.")
        return work, audit


def choices(job):
    files = Inputs.for_job(job)
    options = [{"value": "final", "label": "Thego · Final design"}]
    if files.summary.get("continuous_design"):
        options.append({"value": "continuous", "label": "Thego · Continuous design"})
    if files.link:
        for key, name in (("baseline", "Copper baseline"), ("verification", "Recipe verification")):
            item = {"value": key, "label": "OpenFOAM · " + name}
            try:
                _, audit = files.checkpoint(key)
                item["label"] += f" · Step {audit['iteration']}"
            except (ValueError, OSError, KeyError, TypeError) as exc:
                item["reason"] = str(exc) if isinstance(exc, ValueError) else "Checkpoint records unavailable."
            options.append(item)
    return options


def _backend(files, source):
    files.track(files.case / METADATA)
    metadata = read_metadata(files.case)
    step = files.track(files.case / SOURCE)
    require(metadata["sha256"] == digest(step), "STEP fingerprint mismatch.")
    if files.mode == "baseline":
        study = files.study
        snapshot = files.read(study / "baseline/input-snapshot.json")
        binding = files.read(study / "binding.json")
        require(binding.get("mesh_kind") != "standalone-block", "Structured CFD grids have no FEM transfer mesh.")
        binding["materials"] = snapshot["materials"]
        cfg = workflow_config(files.read(study / "config-snapshot.json"), files.case, study, binding,
                              snapshot["conditions"])
        grid = CadMesh.open(files.track(study / "mother.npz"))
    else:
        cfg = load_config(files.track(files.run / "config.json"), for_history=True)
        cfg.path = files.case / "config.json"
        require(cfg.raw.get("cad") and not cfg.transient and
                (not cfg.manufacturing.get("design_voxel_size_mm") or (source == "verification" and files.link)),
                "Expected a steady tetrahedral STEP configuration.")
        grid = CadMesh.open(files.track(files.run / RUN_MESH))
    setup = cad_setup(cfg, metadata)
    wall_path = None
    if cfg["exterior"]["model"] == "csv":
        wall_path = files.track(files.case / cfg["exterior"]["csv"])
        require(wall_path.suffix.lower() == ".csv", "Expected a saved wet-wall CSV.")
    if not files.link:
        return CadBackend(cfg, setup, grid), None
    study = files.study
    binding = files.read(study / "binding.json")
    require(binding["source_sha256"] == metadata["sha256"], "Different STEP in linked study.")
    require(all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", n) for n in binding["solids"])
            and binding["air"] not in binding["solids"], "Invalid solid region list.")
    mother = files.track(study / "mother.npz")
    original = mother if binding.get("mesh_kind") == "shared-tet" else files.track(study / "mother.msh.gz")
    require(digest(original) == binding["mother_sha256"], "Mother mesh fingerprint mismatch.")
    bound = CadMesh.open(mother)
    require(all(np.array_equal(getattr(grid, key), getattr(bound, key))
                for key in ("points_mm", "tetrahedra", "entity")), "Saved solid mesh mismatch.")
    base = study / "baseline"
    snapshot = files.read(base / "input-snapshot.json")
    require(snapshot["mesh_sha256"] == binding["mesh_sha256"] and wall_path is not None
            and digest(wall_path) == digest(files.track(base / "wet-wall.csv")), "Different CHT wall or mesh.")
    binding["materials"] = snapshot["materials"]
    with np.load(files.track(base / "frozen-wall.npz"), allow_pickle=False) as data:
        wall = [data[k] for k in ("wall_faces", "areas", "h", "tref")]
    assigned = {binding["tags"][name] for name in snapshot["conditions"]["design"]}
    require((assigned or (files.mode == "baseline" and binding.get("study_type") == "standalone"))
            and assigned == {int(tag) for tag, part in cfg.raw["cad"]["parts"].items()
                                      if part["role"] == "heatsink"}, "Design region mismatch.")
    return TransferredBackend(cfg, setup, grid, binding, wall), binding


def _design(files, backend, source):
    if source == "baseline":
        return np.zeros(backend.n_design), None
    if source == "continuous":
        path = files.track(files.run / f"continuous_{files.mode}.npz")
        require(digest(path) == files.summary["continuous_design"]["sha256"], "Continuous design changed.")
        with np.load(path, allow_pickle=False) as data:
            require(str(data["mesh_sha256"]) == digest(files.run / RUN_MESH)
                    and np.allclose(backend.V_design, data["volumes"], rtol=1e-10, atol=0)
                    and np.allclose(backend.centre[backend.hs], data["centres_m"], rtol=1e-10, atol=1e-14),
                    "Continuous design mesh mismatch.")
            return data["physical"], None
    path = files.track(files.run / f"vd_final_{files.mode}.csv")
    data = np.loadtxt(path, delimiter=",", skiprows=1, usecols=range(7), ndmin=2)
    require(data.shape == (backend.n_cells, 7) and np.isfinite(data).all(), "Invalid saved element rows.")
    matching = (np.allclose(backend.centre, data[:, :3], atol=1e-12, rtol=1e-9)
                and np.allclose(backend.V, data[:, 3], rtol=1e-9, atol=1e-22))
    if not matching and backend.cfg.manufacturing.get("design_voxel_size_mm"):
        # The historical native voxel writer serialized geometry with %.9g.
        # Reproduce that exact representation without relaxing the mesh tolerance.
        geometry = np.column_stack((backend.centre, backend.V))
        matching = np.array_equal(np.char.mod("%.9g", geometry).astype(float), data[:, :4])
    require(matching, "Saved design coordinates or volumes do not match the mesh.")
    return data[backend.hs, 4], data


def _checkpoint_field(files, backend, source, binding, fields):
    work, audit = files.checkpoint(source)
    base, _ = files.checkpoint("baseline")
    snapshot = files.read(work / "input-snapshot.json")
    initial = files.read(base / "input-snapshot.json")
    require(audit["mesh_sha256"] == snapshot["mesh_sha256"] == binding["mesh_sha256"],
            "Checkpoint mesh fingerprint mismatch.")
    verify = source == "verification"
    if verify and binding.get("mesh_kind") == "shared-tet":
        require(snapshot["source_design"] == files.summary_path.relative_to(files.case).as_posix()
                and snapshot["baseline_iteration"] == files.link["CFD_iteration"]
                and audit.get("conductivity_writeback"), "Wrong shared-mesh verification.")
    elif verify:
        from .cht_derivation import same_thermal_inputs
        require(same_thermal_inputs(files.study, initial, snapshot), "Verification inputs changed.")
    from . import thermal_archive
    if (work / thermal_archive.PACKAGE).exists():
        return thermal_archive.load(files, work, binding, backend, fields, source, audit)
    design = initial["conditions"]["design"]
    for name in binding["solids"]:
        region = work / str(audit["iteration"]) / name
        files.track(region / "T")
        if verify and name in design:
            files.track(region / "betavSolid")
        for part in MESH_FILES - {"boundary"}:
            relative = Path("constant") / name / "polyMesh" / part
            actual = files.track(work / relative)
            original = files.track(files.study / "mesh" / relative)
            require(digest(actual) == digest(original), f"Mesh changed for {name}/{part}.")
    nodes, report = from_checkpoint(backend, files.study, work, binding, audit, design,
                                    fields["kappa"] if verify else None, getattr(files, "capture", None))
    report.update(iteration=audit["iteration"], accepted=audit["accepted"], source_peak_K=audit["peak_K"],
                  radiation=initial["conditions"]["radiation"], mesh_kind=binding.get("mesh_kind", "strict"),
                  mesh_sha256=binding["mesh_sha256"])
    return nodes, report


def _check_colab_replay(files, backend, signature):
    # The old hash covers assembled float64 nodal sums, including LAPACK
    # determinants. Cross-platform exports must have independent evidence.
    require(files.link and (files.run / "colab-return.json").is_file(), "Thermal load fingerprint mismatch.")
    receipt = files.read(files.run / "colab-return.json")
    stage = files.read(files.study / "stages.json")[files.mode]["result"]
    require(receipt["case"] == files.case.name and receipt["stage"] == files.mode
            and receipt["study"] in (None, files.study.name)
            and signature == stage["thermal_load_sha256"], "Different archived Colab heat load.")
    base = files.study / "baseline"
    snapshot = files.read(base / "input-snapshot.json")
    require(files.read(files.study / "materials-snapshot.json") == snapshot["materials"],
            "Archived CHT materials changed.")
    faces, areas, h, tref = backend.wall
    rows = np.loadtxt(base / "wet-wall.csv", delimiter=",", skiprows=1, ndmin=2)
    expected = np.column_stack([backend.points[faces].mean(axis=1), h, tref, areas])
    if rows.shape[1] == 5:
        expected = expected[:, :5]
    else:
        rows = rows[:, [0, 1, 2, 3, 4, 6]]
    require(rows.shape == expected.shape and np.allclose(rows, expected,
            rtol=1e-10, atol=1e-13), "Frozen boundary differs from the archived wall.")
    v, saved = _design(files, backend, "final")
    ev = backend.evaluate(v, need_grad=False, apply_filter=False)
    require(np.allclose(ev.fields["T"], saved[:, 5], atol=1e-4, rtol=0)
            and np.allclose(ev.fields["kappa"], saved[:, 6], atol=1e-7, rtol=1e-8)
            and np.allclose(ev.fields["vd_phys"], saved[:, 4], atol=1e-10, rtol=0),
            "Cross-platform full-field replay failed.")
    backend.check_energy()
    return ev


@dataclass
class ThermalDesign:
    backend: CadBackend
    cell_v: np.ndarray
    fields: dict
    report: dict


def _verified_voxel_elements(files, backend, binding, saved):
    """Require native writeback and reconstruct the saved manufacturing-to-cell expansion."""
    from optimizer.voxel_map import VoxelBackend
    require(binding.get("mesh_kind") == "shared-tet", "Expected native voxel verification.")
    work, audit = files.checkpoint("verification")
    snap = files.read(work / "input-snapshot.json")
    base = files.read(files.study / "baseline/input-snapshot.json")
    require(snap["source_design"] == files.summary_path.relative_to(files.case).as_posix()
            and snap["writeback"]["conductivity_writeback"] == audit["conductivity_writeback"]
            and base["materials"] == files.read(files.study / "materials-snapshot.json"),
            "Voxel verification input mismatch.")
    voxel = VoxelBackend(backend, backend.cfg)
    table = np.loadtxt(files.track(files.run / f"manufacturing_{files.mode}.csv"),
                       delimiter=",", skiprows=1, ndmin=2)
    ids = np.loadtxt(files.track(files.run / f"vd_final_{files.mode}.csv"),
                     delimiter=",", skiprows=1, usecols=(10,), ndmin=1)
    require(table.shape == (voxel.n_vox, 8) and np.isfinite(table).all()
            and np.array_equal(table[:, 0], np.arange(voxel.n_vox))
            and np.allclose(table[:, 1:4], voxel.voxel_centre * 1e3, rtol=1e-9, atol=1e-9)
            and np.allclose(table[:, 4], voxel.V_design * 1e9, rtol=1e-9, atol=1e-10)
            and np.array_equal(ids[backend.hs], voxel.cell_voxel), "Voxel-to-cell identification failed.")
    expanded = voxel.cell_design(table[:, 6])
    require(np.allclose(expanded, saved, rtol=0, atol=1e-10)
            or np.array_equal(np.char.mod("%.9g", expanded).astype(float), saved),
            "Material rows do not expand to the verified distribution.")


def resolve(files: Inputs, source: ThermalSource) -> ThermalDesign:
    if source in ("verification", "baseline"):
        files.checkpoint(source)
    backend, binding = _backend(files, source)
    voxel_verification = source == "verification" and backend.cfg.manufacturing.get("design_voxel_size_mm")
    signature = files.summary["verified_final"].get("thermal_load_sha256") if files.summary else None
    legacy = bool(voxel_verification and "thermal_load_sha256" not in files.summary["verified_final"])
    local_signature = backend.thermal_load_signature()
    replay = None
    if files.summary and not legacy and signature != local_signature:
        replay = _check_colab_replay(files, backend, signature)
    v, rows = _design(files, backend, source)
    if voxel_verification:
        _verified_voxel_elements(files, backend, binding, v)
    require(v.shape == (backend.n_design,) and np.isfinite(v).all() and ((v >= 0) & (v <= 1)).all(),
            "Invalid design fractions.")
    if replay is not None and rows is not None:
        ev = replay
    else:
        ev = backend.evaluate(v, need_grad=False, apply_filter=False)
    fields = ev.fields
    if source != "baseline":
        record = files.summary["continuous_design" if source == "continuous" else "verified_final"]
        require(np.isclose(ev.T_max, record["T_max"], atol=.01, rtol=0)
                and np.isclose(ev.V_dia * 1e9, record["V_dia_mm3"], rtol=1e-8, atol=1e-8),
                "Cannot reproduce the saved design temperature or volume.")
    if rows is not None:
        require(np.allclose(fields["T"], rows[:, 5], atol=.01, rtol=0)
                and np.allclose(fields["vd_phys"], rows[:, 4], atol=1e-10, rtol=0)
                and np.allclose(fields["kappa"], rows[:, 6], atol=1e-7, rtol=1e-8),
                "Saved cell temperatures, material or conductivity differ from replay.")
    if legacy:
        require(np.allclose(fields["T"], rows[:, 5], atol=1e-4, rtol=0),
                "Legacy voxel temperature replay failed.")
        backend.check_energy()
    if source in ("verification", "baseline"):
        backend.temperature, report = _checkpoint_field(files, backend, source, binding, fields)
        fields["T"] = backend.temperature[backend.cells].mean(axis=1)
    else:
        report = dict(method="steady_FEM_replay", source_peak_K=ev.T_max, coverage=1.0,
                      saved_peak_error_K=float(ev.T_max - record["T_max"]))
    report.update(source=source, nodes=backend.n_nodes, elements=backend.n_cells,
                  volume_mm3=float(ev.V_dia * 1e9), thermal_load_sha256=signature,
                  local_thermal_load_sha256=local_signature,
                  load_check=("legacy_voxel_full_field_and_native_writeback" if legacy else
                              "checkpoint" if files.summary is None else
                              "exact" if signature == local_signature else "colab_stage_and_full_cell_replay"),
                  nodal_min_K=float(backend.temperature.min()), nodal_max_K=float(backend.temperature.max()))
    return ThermalDesign(backend, fields["vd_phys"], fields, report)
