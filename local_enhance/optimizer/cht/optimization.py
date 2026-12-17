"""Use the frozen OpenFOAM wall fields in the existing STEP FEM and MMA."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import time

import numpy as np

from optimizer.cad_fem import CadBackend
from optimizer.cad_mesh import CadMesh, RUN_MESH, read_metadata
from optimizer.cad_setup import cad_setup, material_defaults, require_ready
from optimizer.config import load_config
from optimizer.mma_driver import InfeasibleProblem, finalize, prechecks, run_problem1, run_problem2
from optimizer.voxel_map import VoxelBackend

from .problem1_diagnostic import Problem1Diagnostic
from .drift_review import reviewed
from .solver import Cancelled, geometry_fields
from .transfer import cell_parents


def has_junction_target(settings: dict) -> bool:
    return settings.get("temperature_limit_K") is not None or settings.get("copper_rise_reduction_percent") is not None


def junction_limit(settings: dict, baseline: dict) -> float | None:
    percent = settings.get("copper_rise_reduction_percent")
    if percent is None:
        return settings.get("temperature_limit_K")
    peak, ambient = baseline.get("peak_K"), settings["ambient_K"]
    if not baseline.get("accepted") or peak is None or not np.isfinite(peak) or peak <= ambient:
        raise ValueError("The relative junction limit requires an accepted copper baseline with positive temperature rise.")
    return ambient + (peak - ambient) * (1 - percent / 100)


def workflow_config(raw: dict, case: Path, study: Path, bound: dict, settings: dict):
    config = load_config(None, deepcopy(raw))
    defaults = material_defaults(config)
    previous = config.raw["cad"].get("parts", {})
    parts = {}
    for name, id in bound["tags"].items():
        spec = bound["materials"][name]
        if name == bound["air"]:
            if bound.get("virtual_fluid"):
                continue
            part = {"role": "fluid", "material": {}}
        elif name in settings["design"]:
            original = previous.get(str(id), {})
            part = deepcopy(original) if original.get("role") == "heatsink" else {
                "role": "heatsink", "material": dict(defaults["heatsink"])}
            part["material"].update(k_Cu=spec["k"][0], rho_Cu=spec["rho"], cp_Cu=spec["cp"])
            # Operating files supply copper and filler density. Keep explicit part
            # overrides, and resolve missing particle inputs from this frozen study only.
            if (bound.get("mesh_kind") == "shared-tet" and bound.get("cooling_mode") == "liquid"
                    and part.get("composite_model", "particles") in ("particles", "dem")):
                for key in ("k_d", "d_um", "R_dc"):
                    if key in raw.get("materials", {}):
                        part["material"].setdefault(key, raw["materials"][key])
        else:
            role = "chip" if name in settings["monitors"] else "fixed"
            saved_role = previous.get(str(id), {}).get("role")
            if role == "fixed" and (saved_role == "tim1" or (saved_role is None and name.endswith("_TIM1"))):
                role = "tim1"
            part = {"role": role, "material": {"k": spec["k"][2], "rho": spec["rho"], "cp": spec["cp"]}}
        parts[str(id)] = part
    relative = (study / "baseline/wet-wall.csv").relative_to(case)
    config.raw["cad"]["parts"] = parts
    config.raw["exterior"].update(model="csv", csv=str(relative), radiation=False, T_amb=settings["ambient_K"])
    config.raw["power"].update(Q_chip=sum(m["power_W"] for m in bound["materials"].values()),
                               hotspots=[], waveform={"type": "constant"})
    config.raw["analysis"]["type"] = "steady"
    config.raw["optimization"]["problem1"]["K_j"] = settings["temperature_limit_K"] or {"between_bounds": 0.65}
    budget = settings["budget_mm3"]
    percent = settings.get("budget_percent")
    if percent is not None:
        spec = {"design_percent": percent, "design_parts_mm3": settings["design_parts_mm3"], "budget_mm3": budget}
    elif budget is not None:
        spec = budget * (1e-3 / config.L)**3
    else:
        spec = {"fraction_of_max": 0.25}
    config.raw["optimization"]["problem2"]["V_budget"] = spec
    config = load_config(None, config.raw)
    config.path = case / "config.json"
    return config


class TransferredBackend(CadBackend):
    """Tensor conduction with physically independent heat sources and monitors."""

    comparison_source = "Thego FEM · frozen OpenFOAM wall"

    def __init__(self, config, setup, grid, bound, wall):
        self.wall = wall
        self.recipe_binding = {key: bound[key] for key in ("tags", "materials")}
        self.material_by_id = {bound["tags"][name]: spec for name, spec in bound["materials"].items()}
        super().__init__(config, setup, grid)
        for id, material in self.material_by_id.items():
            k = np.asarray(material["k"])
            if np.all(k == k[2]) or id in self.design_regions:
                continue
            mask = grid.entity == id
            vertices = self.points[self.cells[mask]]
            gradients = np.linalg.inv(vertices[:, 1:] - vertices[:, :1]).transpose(0, 2, 1)
            gradients = np.concatenate([-gradients.sum(axis=1, keepdims=True), gradients], axis=1)
            self.unit_stiffness[mask] = self.V[mask, None, None] * (
                (gradients * (k / k[2])) @ gradients.transpose(0, 2, 1))

    def _power_density(self, setup):
        q = np.zeros(self.n_cells)
        for id, material in self.material_by_id.items():
            if material["power_W"] > 0:
                cells = self.mesh.entity == id
                q[cells] = material["power_W"] / self.V[cells].sum()
        return q

    def _set_exterior(self):
        faces, area, h, tref = self.wall
        self.h = self.accumulate(faces, area * h / 3)
        self.ht = self.accumulate(faces, area * h * tref / 3)
        self.radiation = np.zeros(self.n_nodes)

    def check_energy(self) -> float:
        outgoing = float((self.h * self.temperature - self.ht).sum())
        if not np.isclose(outgoing, self.source.sum(), rtol=1e-7, atol=1e-7):
            raise ValueError("FEM wall heat loss does not balance its total heat input.")
        return outgoing


def run_optimization(case: Path, study: Path, state: dict, settings: dict, raw: dict,
                     mode: str, baseline: dict, cancel, progress, *, allow_test_baseline: bool = False
                     ) -> tuple[dict, Path]:
    test_baseline = allow_test_baseline and baseline.get("accepted_for_test", False)
    manual = reviewed(study, baseline) if not baseline["accepted"] and not test_baseline else None
    if not baseline["accepted"] and not test_baseline and not manual:
        raise ValueError("An accepted OpenFOAM baseline is required.")
    progress("Assembling the FEM and checking the copper replay")
    if mode == "problem1" and settings.get("copper_rise_reduction_percent") is not None:
        settings = {**settings, "temperature_limit_K": junction_limit(settings, baseline)}
    config = workflow_config(raw, case, study, state, settings)
    setup = cad_setup(config, read_metadata(case))
    require_ready(setup, config)
    grid = CadMesh.open(study / "mother.npz")
    with np.load(study / "baseline/frozen-wall.npz", allow_pickle=False) as data:
        wall = [data[key] for key in ("wall_faces", "areas", "h", "tref")]
    inner = TransferredBackend(config, setup, grid, state, wall)
    backend = VoxelBackend(inner, config) if config.manufacturing.get("design_voxel_size_mm") else inner
    for material in inner.composites.values():
        if material.kappa_T_dependent:
            raise ValueError("This steady CHT workflow requires temperature-independent composite conductivity.")
    zero = backend.evaluate(np.zeros(backend.n_design), need_grad=False)
    inner.check_energy()
    difference = zero.T_max - baseline["peak_K"]
    replay_passed = abs(difference) <= settings["replay_tolerance_K"]
    if not replay_passed and not test_baseline:
        raise ValueError(f"Pure copper FEM/CFD replay differs by {difference:.3f} K, outside the configured tolerance.")
    sensitivity = {"adjoint": None, "fd": None}
    # Check the smooth composite branch. A discrete insert has no loading derivative.
    span = config.composite_v_max - config.v_min
    if span > 0:
        x = np.full(backend.n_design, config.v_min + 0.5 * span)
        gradient = backend.evaluate(x).dTks_dx.sum()
        step = min(1e-4, span * 0.01)
        fd = (backend.evaluate(x + step, need_grad=False).T_ks -
              backend.evaluate(x - step, need_grad=False).T_ks) / (2 * step)
        if not np.isclose(gradient, fd, rtol=3e-4, atol=1e-6):
            raise ValueError("Frozen-wall temperature sensitivity failed its finite-difference check.")
        sensitivity = {"adjoint": float(gradient), "fd": float(fd)}
    started = time.monotonic()
    target = case / "results" / f"cht-{study.name}-{mode}"
    target.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(target / RUN_MESH, points_mm=grid.points_mm, tetrahedra=grid.tetrahedra, entity=grid.entity)
    (target / "config.json").write_text(json.dumps(config.raw, indent=2), encoding="utf-8")

    runner = {"problem1": run_problem1, "problem2": run_problem2}[mode]
    baseline_iteration = baseline.get("iteration", settings["iterations"])
    diagnostic = (Problem1Diagnostic(case, study, config, backend.n_cells, baseline, baseline_iteration, test_baseline)
                  if mode == "problem1" else None)
    with (target / f"run_{mode}.log").open("w", encoding="utf-8") as record_log:
        def report(message):
            print(message, file=record_log, flush=True)
            progress(message)

        def iteration(record, evaluation):
            if cancel.is_set():
                raise Cancelled("Thego optimisation cancelled.")
            if diagnostic is not None:
                diagnostic.iteration(record, evaluation)
            report(f"Thego {mode}, iteration {record.iter}")

        def comparison_progress(fraction):
            if cancel.is_set():
                raise Cancelled("Thego optimisation cancelled.")
            report(f"Evaluating uniform diamond at {fraction * 100:.5g} vol%")

        report(f"Using OpenFOAM wall data from study {study.name}, baseline iteration {baseline_iteration}")
        report(f"Pure-copper replay: CFD {baseline['peak_K']:.3f} K, Thego {zero.T_max:.3f} K, difference {difference:.3f} K")
        try:
            pre = prechecks(backend, config, mode, on_uniform=diagnostic.uniform if diagnostic is not None else None)
        except InfeasibleProblem as exc:
            if cancel.is_set():
                raise Cancelled("Thego optimisation cancelled.") from exc
            if diagnostic is not None:
                diagnostic.precheck_failed(str(exc))
            raise
        result = runner(backend, config, pre, callback=iteration)
        if cancel.is_set():
            raise Cancelled("Thego optimisation cancelled.")
        summary = finalize(backend, config, result, target, comparison_progress=comparison_progress)
        if cancel.is_set():
            raise Cancelled("Thego optimisation cancelled.")
        report("Thego optimisation complete")
    summary["verified_final"]["heat_removed_W"] = inner.check_energy()
    summary.update(backend="python", wall_time_s=time.monotonic() - started,
                   baseline_transfer={"CFD_peak_K": baseline["peak_K"], "CFD_iteration": baseline_iteration,
                                      "study_id": study.name, "FEM_pure_Cu_K": zero.T_max,
                                      "replay_difference_K": difference, **sensitivity})
    if manual:
        summary["baseline_transfer"].update(acceptance="manual_peak_drift", review=manual,
                                             checks=baseline["checks"], replay_passed=replay_passed)
        summary["notes"].append("User accepted baseline peak drift. CFD convergence audit remains unverified.")
    lineage = study / "derived.json"
    if lineage.is_file():
        origin = json.loads(lineage.read_text())
        summary["baseline_transfer"].update(baseline_study_id=origin["baseline"],
                                            baseline_audit_sha256=origin["audit_sha256"])
        summary["notes"].append(f"Reused copper baseline {origin['baseline']} · step {baseline_iteration}.")
    mesh_label = "shared solid tetrahedra" if state.get("mesh_kind") == "shared-tet" else "solid mother grid"
    summary["notes"].append(f"Steady CHT workflow with frozen CFD wall heat on the {mesh_label}.")
    if test_baseline:
        summary["baseline_transfer"].update(acceptance="workflow_test", checks=baseline["checks"],
                                            replay_passed=replay_passed,
                                            replay_tolerance_K=settings["replay_tolerance_K"])
        if not replay_passed:
            summary["notes"].append("The baseline replay exceeded the configured temperature tolerance. "
                                    "This result is for the workflow test only.")
    temp = target / f".summary_{mode}.json.tmp"
    temp.write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(target / f"summary_{mode}.json")
    if diagnostic is not None and not summary["verified_final"]["constraint_satisfied"]:
        diagnostic.final_failed(summary, target, result)
    return summary, target


def strict_design(study: Path, target: Path, mode: str, state: dict, settings: dict,
                  baseline_iteration: int) -> tuple[dict, dict]:
    grid = CadMesh.open(study / "mother.npz")
    fields = np.loadtxt(target / f"vd_final_{mode}.csv", delimiter=",", skiprows=1, usecols=(3, 4, 6), ndmin=2)
    if len(fields) != len(grid.entity) or not np.isfinite(fields).all():
        raise ValueError("Saved material fields do not match the mother mesh.")
    if np.any((fields[:, 1] < 0.) | (fields[:, 1] > 1.) | (fields[:, 2] <= 0.)):
        raise ValueError("Saved FEM cells require a diamond fraction in [0, 1] and positive conductivity.")
    conductivities = {}
    totals = [0.0, 0.0]
    for name in settings["design"]:
        id = state["tags"][name]
        centres, volume = geometry_fields(study / "baseline", baseline_iteration, name, state["hex_counts"][name])
        parent = cell_parents(grid, id, centres)
        conductivities[name] = fields[parent, 2]
        totals[0] += float(fields[grid.entity == id, 0] @ fields[grid.entity == id, 1])
        totals[1] += float(volume @ fields[parent, 1])
    if not np.isclose(*totals, rtol=0.005, atol=1e-15):
        raise ValueError("Diamond volume was not conserved on the strict verification mesh.")
    return conductivities, {"mother_diamond_mm3": totals[0] * 1e9, "strict_diamond_mm3": totals[1] * 1e9}
