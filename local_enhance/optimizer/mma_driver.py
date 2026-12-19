"""Optimisation driver: Stage 0 pre-checks, Problem 1 / Problem 2 MMA loops, Stage 2 post-processing.

Problem 1 (min diamond volume s.t. peak junction temperature):
    min  V_dia = sum_i V_i v_d,i      s.t.  T_KS <= K_j and local recipe limits
Problem 2 (min peak temperature with a diamond budget, discrete levels):
    min  T_KS                         s.t.  V_dia <= V_budget
    continuous phase, then multi-level Heaviside projection with beta continuation.
"""
from __future__ import annotations

import csv
import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .backend import Backend, Evaluation
from .config import Config, ConfigError
from .diamond_budget import design_parts_mm3, resolve_percentage
from .geometry import ZONE_CHIP, ZONE_HS
from .local_fraction import enforce_local_bounds, local_fraction_stats
from .manufacturing_export import MANUFACTURING_CSV, write_voxel_distribution
from .materials import MaterialPrecheckError
from .material_gradient import Gradient
from .mma import MMA
from .projection import MultiLevelProjection, grayness, snap_to_levels
from .uniform_comparison import uniform_comparison, uniform_fractions
from .voxel_map import VoxelBackend, rve_check

log = logging.getLogger("optimizer")
TEMPERATURE_TOLERANCE_K = 0.01


class InfeasibleProblem(RuntimeError):
    pass


@dataclass
class IterRecord:
    iter: int
    phase: str
    beta_proj: float
    T_max: float
    T_KS: float
    V_dia_mm3: float
    V_frac: float  # V_dia / (v_max * V_hs)
    objective: float
    constraint: float
    change: float
    grayness: float


#: called after every evaluation with (record, evaluation); may raise to abort the run
IterCallback = Callable[["IterRecord", Evaluation], None]


@dataclass
class OptResult:
    mode: str
    x: np.ndarray  # raw design
    ev: Evaluation  # evaluation at x (with filter/projection)
    history: list[IterRecord]
    pre: dict
    trivial: str | None = None
    continuous: Evaluation | None = None
    continuous_raw: np.ndarray | None = None
    stop_reason: str | None = None


# ============================================================ Stage 0
def _zone_mean(backend: Backend, ev: Evaluation, zone_id: int) -> float:
    m = backend.zone == zone_id
    return float((ev.fields["T"][m] * backend.V[m]).sum() / backend.V[m].sum())


def _temperature_limit(cfg: Config, T_max_low: float, T_max_best: float) -> float:
    limit = cfg.opt["problem1"]["K_j"]
    if not isinstance(limit, dict):
        return float(limit)
    if "between_bounds" not in limit:
        raise ConfigError("problem1.K_j must be a number (K) or {'between_bounds': r}")
    return T_max_best + float(limit["between_bounds"]) * (T_max_low - T_max_best)


def _recipe_endpoints(cfg: Config, mode: str) -> tuple[float, float]:
    levels = cfg.levels if mode == "problem2" else cfg["output"].get("quantize_levels")
    if levels:
        return float(levels[0]), float(levels[-1])
    return (cfg.v_min if cfg.v_min_mode == "all" else 0.0), cfg.v_max


def _endpoint_only(cfg: Config, mode: str) -> bool:
    lower, upper = _recipe_endpoints(cfg, mode)
    levels = cfg.levels if mode == "problem2" else cfg["output"].get("quantize_levels")
    return upper == 1.0 and (lower >= cfg.composite_v_max or bool(levels and len(levels) <= 2))


def _composite_ceiling(cfg: Config, mode: str) -> float:
    levels = cfg.levels if mode == "problem2" else cfg["output"].get("quantize_levels")
    return max((v for v in levels if v < 1.0), default=0.0) if levels else cfg.composite_v_max


def _evaluate_uniform(backend: Backend, fraction: float) -> Evaluation:
    return backend.evaluate(np.full(backend.n_design, fraction), None, need_grad=False, apply_filter=False)


def _bounds(backend: Backend, cfg: Config, mode: str, lower: float, upper: float):
    """Keep pure Cu as the reference and select a usable uniform starting point.

    Transient pulses can be hotter at higher diamond fractions because of lower heat capacity.
    The reference sweep still samples the physically comparable uniform loadings.
    """
    fractions = {0.0, cfg.v_max, upper}
    if mode == "problem1" or cfg.transient:
        fractions.add(lower)
    quantized = cfg["output"].get("quantize_levels") if mode == "problem1" else None
    if cfg.transient and cfg.composite_v_max > 0.0:
        fractions.update(uniform_fractions(cfg, int(cfg.analysis.get("bound_samples", 5))))
        if quantized:
            fractions.update(float(v) for v in quantized)
        elif lower < cfg.v_min < upper:
            fractions.add(cfg.v_min)
    if upper == 1.0 and not _endpoint_only(cfg, mode):
        fractions.add(_composite_ceiling(cfg, mode))
    samples = {v: _evaluate_uniform(backend, v) for v in sorted(fractions)}
    v_best = upper
    if cfg.transient or (upper == 1.0 and mode == "problem1"):
        eligible = [v for v in samples if lower <= v <= upper and (v == 0.0 or v >= cfg.v_min)
                    and (not quantized or v in quantized)]
        v_best = min(eligible, key=lambda v: samples[v].T_max)
        if cfg.transient and v_best < upper:
            log.warning("Stage 0 | transient: v_d = %.4g provides the coolest eligible uniform design in the sweep",
                        v_best)
    return samples, v_best


def _tighten_ks(backend: Backend, cfg: Config, v_best: float, ev_best: Evaluation, target: float) -> Evaluation:
    """Raise KS beta until the measured bias T_KS - T_max at the best design is <= target (capped)."""
    cap = cfg.opt.get("ks_beta_max")
    beta_max = float(cap) if cap is not None else max(cfg.ks_beta, 50.0) if cfg.transient else np.inf
    for _ in range(6):
        bias = ev_best.T_ks - ev_best.T_max
        beta = backend.ks_beta
        if bias <= target or beta >= beta_max:
            break
        backend.configure_ks_beta(min(beta_max, beta * bias / target * 1.2))
        ev_best = _evaluate_uniform(backend, v_best)
    return ev_best


def _problem2_budget(backend: Backend, cfg: Config, reference: float | None) -> dict:
    levels = cfg.levels
    capacity = levels[-1] * backend.V_hs
    spec = cfg.opt["problem2"]["V_budget"]
    zero_capacity = False
    if isinstance(spec, dict):
        if "design_percent" in spec:
            budget_mm3 = resolve_percentage(spec, reference)
        elif "fraction_of_max" in spec:
            share = float(spec["fraction_of_max"])
            zero_capacity = capacity == 0.0 and math.isfinite(share) and share > 0.0
            budget_mm3 = share * cfg.v_max * backend.V_hs * 1e9
        else:
            raise ConfigError("V_budget must be a volume or specify design_percent or fraction_of_max.")
    else:
        budget_mm3 = float(spec) * cfg.L**3 * 1e9
    budget = budget_mm3 * 1e-9
    if not zero_capacity and (not math.isfinite(budget) or budget <= 0.0):
        raise ConfigError("problem2.V_budget must be finite and > 0")

    minimum = levels[0] * backend.V_hs
    tol = 1e-12 * max(budget, 1e-30)
    if budget + tol < minimum:
        raise InfeasibleProblem(
            f"Problem 2 is INFEASIBLE: V_budget = {budget * 1e9:.9g} mm^3 is below the minimum diamond "
            f"volume of {minimum * 1e9:.9g} mm^3 for a {levels[0]:.4%} minimum recipe on the eligible design.")
    pre = {"V_budget_mm3": budget_mm3, "V_min_dia_mm3": minimum * 1e9}
    log.info("Stage 0 | Problem 2 budget V_budget = %.3f mm^3 | minimum %.3f mm^3 | capacity %.3f mm^3",
             budget_mm3, minimum * 1e9, capacity * 1e9)
    if len(levels) == 1 or budget + tol < minimum + (levels[1] - levels[0]) * backend.V_design.min():
        pre.update(trivial="the lowest recipe is the only feasible design at this budget", v_trivial=levels[0])
    elif budget + tol >= capacity and not cfg.transient and not cfg.allow_pure_diamond:
        pre.update(trivial="the budget is inactive and the trivial optimum uses the maximum recipe everywhere",
                   v_trivial=levels[-1])
    return pre


def prechecks(backend: Backend, cfg: Config, mode: str, *,
              on_uniform: Callable[[float, float, Evaluation, Evaluation], None] | None = None) -> dict:
    """Mandatory start-up checks and feasibility bounds (spec 2.2, 2.4, 3.1 Stage 0)."""
    if mode not in ("problem1", "problem2"):
        raise ConfigError(f"unknown mode '{mode}'")
    vmax = cfg.v_max
    eligible_volume_mm3 = backend.V_hs * 1e9
    reference = design_parts_mm3(cfg, lattice_mm3=eligible_volume_mm3)
    budget = _problem2_budget(backend, cfg, reference) if mode == "problem2" else {}
    lower, upper = _recipe_endpoints(cfg, mode)
    if mode == "problem1" and lower < upper < cfg.composite_v_max and not cfg.transient:
        upper = cfg.composite_v_max
    materials = backend.design_materials(cfg)
    material_report = {}
    for tag, mat in materials.items():
        try:
            mat.check()
        except MaterialPrecheckError as exc:
            if tag:
                raise MaterialPrecheckError(f"Solid {tag}: {exc}") from exc
            raise
        kt = mat.ratio(vmax)
        label = f"Solid {tag} | " if tag else ""
        diameter, kde = mat.d_crit, mat.kd_eff
        if vmax == 1.0:
            log.info("Stage 0 | %spure diamond recipe: kappa = %.1f W/mK", label, float(mat.kappa(1.0)))
        elif vmax == 0.0:
            log.info("Stage 0 | %spure copper recipe: kappa = %.1f W/mK", label, float(mat.kappa(0.0)))
        elif kde is None:
            log.info("Stage 0 | %s%s composite from measured points", label, mat.model)
        elif diameter is None:
            log.info("Stage 0 | %sk_d_eff = %.1f W/mK from the composite calibration (%s)", label, kde, mat.model)
        else:
            log.info("Stage 0 | %sk_d_eff = %.1f W/mK (d_crit = %.2f um < d = %.2f um)  OK  [%s]",
                     label, kde, diameter * 1e6, mat.d * 1e6, mat.model)
        if 0.0 < vmax < 1.0:
            log.info("Stage 0 | %skappa(v_max=%.2f) = %.1f W/mK  ->  conductivity ratio k~ = %.2f %s", label, vmax,
                     float(mat.kappa(vmax)), kt,
                     "(low ratio: Zhang & Liu predict a compact core above the hotspot, no dendrites)"
                     if kt < 5 else "(high ratio: branched conducting paths possible)")
        material_report[tag] = {"kd_eff": kde, "d_crit_um": None if diameter is None else diameter * 1e6,
                                "k_ratio_vmax": kt, "model": mat.model}
    rve = rve_check(backend, cfg, mode)
    backend.configure_ks_beta(cfg.ks_beta)
    samples, v_best = _bounds(backend, cfg, mode, lower, upper)
    ev_cu, ev_best = samples[0.0], samples[v_best]
    K_j = None
    ks_shift = cfg.opt["problem1"].get("ks_adaptive_shift", "auto") is True
    if mode == "problem1":
        T_max_low = samples[lower].T_max
        K_j = _temperature_limit(cfg, T_max_low, ev_best.T_max)
    if (K_j is not None and lower < upper and samples[lower].T_max > K_j and cfg.ks_form == "sum"
            and not _endpoint_only(cfg, mode)):
        span = T_max_low - ev_best.T_max
        bias = ev_best.T_ks - ev_best.T_max
        targets = []
        if (cfg.transient or cfg.opt.get("ks_beta_max") is not None) and span > 0 and bias > 0.2 * span:
            targets.append(0.2 * span)  # KS bias would eat a large share of the achievable cooling
        if ev_best.T_max < K_j < min(T_max_low, ev_best.T_ks):
            targets.append(0.5 * (K_j - ev_best.T_max))  # leave half the physical headroom
        if targets:
            ev_best = _tighten_ks(backend, cfg, v_best, ev_best, min(targets))
            if backend.ks_beta > cfg.ks_beta:
                log.info("Stage 0 | tightened KS beta from %.4g to %.4g 1/K (bias at the best design now "
                         "%.3f K)", cfg.ks_beta, backend.ks_beta, ev_best.T_ks - ev_best.T_max)
                samples = {v: ev_best if v == v_best else _evaluate_uniform(backend, v) for v in samples}
                ev_cu = samples[0.0]

    representative = min(material_report.values(), key=lambda report: report["k_ratio_vmax"])
    pre = {**representative, **budget,
           "T_KS_Cu": ev_cu.T_ks, "T_max_Cu": ev_cu.T_max,
           "T_KS_vmax": samples[vmax].T_ks, "T_max_vmax": samples[vmax].T_max,
           "T_KS_best": ev_best.T_ks, "T_max_best": ev_best.T_max, "v_best": v_best,
           "V_hs_mm3": eligible_volume_mm3, "n_design": backend.n_design, "n_cells": backend.n_cells,
           "ks_beta_effective": backend.ks_beta, "analysis": cfg.analysis["type"], "rve": rve}
    if reference is not None:
        pre["V_design_parts_mm3"] = reference
    if cfg.transient:
        table = [[v, ev.T_max, ev.T_ks] for v, ev in samples.items()]
        pre["uniform_sweep"] = table
        log.info("Stage 0 | transient uniform sweep (v_d, T_max, T_KS): %s",
                 ", ".join(f"({v:.2f}, {tm:.2f}, {tk:.2f})" for v, tm, tk in table))
    if hasattr(backend, "n_vox"):
        pre["n_voxels"] = backend.n_vox
    if "" not in material_report:
        pre["design_materials"] = material_report
    log.info("Stage 0 | pure Cu      : T_KS = %.3f K, T_max = %.3f K", ev_cu.T_ks, ev_cu.T_max)
    log.info("Stage 0 | best uniform : v_d = %.2f, T_KS = %.3f K, T_max = %.3f K  (best achievable bound%s)",
             v_best, ev_best.T_ks, ev_best.T_max, " among uniform designs" if cfg.transient else "")
    if vmax > 0.0 and ev_cu.T_ks - ev_best.T_ks <= 1e-6:
        log.warning("Stage 0 | diamond gives no measurable benefit (span %.2e K) - check the setup",
                    ev_cu.T_ks - ev_best.T_ks)

    if K_j is not None:
        ev_low = samples[lower]
        pre.update(K_j=K_j, v_low=lower, T_max_low=ev_low.T_max, T_KS_low=ev_low.T_ks)
        if on_uniform is not None:
            on_uniform(K_j, v_best, ev_cu, ev_best)
        log.info("Stage 0 | Problem 1 limit K_j = %.3f K on the peak junction temperature T_max", K_j)
        if lower == upper and ev_low.T_max > K_j + TEMPERATURE_TOLERANCE_K:
            raise InfeasibleProblem(
                f"Problem 1 is INFEASIBLE: the fixed {lower:.4%} recipe reaches T_max = {ev_low.T_max:.3f} K, "
                f"above K_j = {K_j:.3f} K.")
        if lower == upper or ev_low.T_max <= K_j:
            message = ("pure Cu already satisfies K_j: no diamond needed" if lower == 0.0 else
                       "the lowest eligible recipe already satisfies K_j")
            pre.update(trivial=message, v_trivial=lower)
        elif ev_best.T_max > K_j:
            T_hs = _zone_mean(backend, ev_best, ZONE_HS)
            T_ch = _zone_mean(backend, ev_best, ZONE_CHIP)
            msg = (f"Problem 1 is INFEASIBLE: even the best uniform design (v_d = {v_best:.2f}) reaches "
                   f"T_max = {ev_best.T_max:.3f} K > K_j = {K_j:.3f} K.\n"
                   f"  temperature budget: T_amb = {cfg.T_amb:.2f} K -> mean heat sink "
                   f"{T_hs:.2f} K (air side / convection: {T_hs - cfg.T_amb:.2f} K) -> mean chip "
                   f"{T_ch:.2f} K (TIM1 + spreading: {T_ch - T_hs:.2f} K)\n"
                   "  The bottleneck is TIM1 or exterior convection, not the heat-sink conductivity: "
                   "improve the TIM, airflow or fin area, or relax K_j.")
            if not cfg.transient:
                raise InfeasibleProblem(msg)
            log.warning("Stage 0 | %s\n  (transient: a non-uniform design may still meet it; continuing)", msg)
        elif ev_best.T_ks > K_j and not ks_shift and not _endpoint_only(cfg, mode):
            if cfg.opt["problem1"].get("ks_adaptive_shift", "auto") == "auto" and ev_best.T_max <= K_j:
                ks_shift = True
                log.warning("Stage 0 | K_j is within the KS margin even at beta = %.3g (cap); switching to the "
                            "damped KS shift. Acceptance is still judged on the true T_max.", backend.ks_beta)
            elif ev_best.T_max <= K_j:
                raise InfeasibleProblem(
                    f"Problem 1: K_j = {K_j:.3f} K lies within the KS smoothing margin of the best design "
                    f"(T_max = {ev_best.T_max:.3f} K, T_KS = {ev_best.T_ks:.3f} K). "
                    "Increase optimization.ks_beta_max, enable problem1.ks_adaptive_shift or relax K_j.")
        pre["ks_shift"] = bool(ks_shift)
    if pre.get("trivial"):
        log.warning("Stage 0 | trivial problem: %s", pre["trivial"])
    return pre


# ============================================================ Stage 1
class _StopRule:
    """Convergence on the PHYSICAL (filtered + projected) design, not the raw MMA variables.

    Raw variables drift freely where the projection is flat (dP/dx ~ 0), so their change says
    nothing about the design.  Converged when, for `stable_iters` consecutive evaluations,
    max|dv_phys| / v_max < tol_change AND |df| < tol_obj AND the constraint is feasible,
    and at least `min_stage_iter` iterations were done in the current stage.
    """

    def __init__(self, mcfg: dict, vmax: float):
        self.tol_change = float(mcfg.get("tol_change", 1e-2))
        self.tol_obj = float(mcfg.get("tol_obj", 1e-5))
        self.stable = max(1, int(mcfg.get("stable_iters", 2)))
        self.min_iter = max(1, int(mcfg.get("min_stage_iter", 3)))
        self.vmax = vmax
        self.reset()

    def reset(self) -> None:
        self.prev_v = None
        self.prev_f = None
        self.count = 0

    def update(self, k: int, v_phys: np.ndarray, f: float, feasible: bool) -> tuple[float, bool]:
        change = math.inf if self.prev_v is None else float(np.max(np.abs(v_phys - self.prev_v))) / self.vmax
        df = math.inf if self.prev_f is None else abs(f - self.prev_f)
        ok = feasible and change < self.tol_change and df < self.tol_obj
        self.count = self.count + 1 if ok else 0
        self.prev_v, self.prev_f = np.array(v_phys, copy=True), f
        return change, (k >= self.min_iter and self.count >= self.stable)


def _log_iter(rec: IterRecord) -> None:
    log.info("it %3d %-6s bp=%5.1f | T_max %.3f  T_KS %.3f  V_dia %9.3f mm3 (%.3f) | f %.5f g %+.4f "
             "| dx %.4f grey %.3f", rec.iter, rec.phase, rec.beta_proj, rec.T_max, rec.T_KS,
             rec.V_dia_mm3, rec.V_frac, rec.objective, rec.constraint, rec.change, rec.grayness)


def _mixed_trial(backend: Backend, cfg: Config, mode: str, order: np.ndarray, pure_count: int,
                 budget: float) -> np.ndarray | None:
    """Keep the highest-ranked inserts, then spend the remainder on legal composite recipes."""
    lower, _ = _recipe_endpoints(cfg, mode)
    cap = _composite_ceiling(cfg, mode)
    recipes = cfg.levels if mode == "problem2" else cfg["output"].get("quantize_levels")
    levels = np.asarray([v for v in recipes if v < 1.0]) if recipes else None
    trial = np.full(backend.n_design, lower)
    trial[order[:pure_count]] = 1.0
    available = budget - float(backend.V_design @ trial)
    if available <= 0.0:
        return None
    for i in order[pure_count:]:
        affordable = min(cap, lower + available / backend.V_design[i])
        if levels is not None:
            affordable = levels[np.searchsorted(levels, affordable, side="right") - 1]
        if affordable <= lower or affordable < cfg.v_min:
            continue
        trial[i] = affordable
        available -= (affordable - lower) * backend.V_design[i]
        if available <= budget * 1e-12:
            break
    return trial if np.any((trial > lower) & (trial < 1.0)) else None


def _endpoint_search(backend: Backend, cfg: Config, mode: str, pre: dict, *,
                     incumbent: Evaluation | None = None, report=None) -> Evaluation:
    """Test actual pure-diamond assignments separately from the smooth composite branch.

    Rank whole design units by cooling sensitivity at the lowest recipe. Temperature
    breaks ties, including measured tables with no slope at the copper endpoint.
    Only unfiltered thermal solves can accept a replacement.
    """
    lower, _ = _recipe_endpoints(cfg, mode)
    base = np.full(backend.n_design, lower)
    baseline = backend.evaluate(base, None, need_grad=True, apply_filter=False)
    temperatures = baseline.fields["T"][backend.zone == ZONE_HS]
    if isinstance(backend, VoxelBackend):
        temperatures = (backend.M.T @ (backend.inner.V_design * temperatures)) / backend.V_design
    order = np.lexsort((-temperatures, baseline.dTks_dx / backend.V_design))
    best = baseline if incumbent is None else incumbent

    def solve(candidate):
        evaluated = backend.evaluate(candidate, None, need_grad=False, apply_filter=False)
        if report is not None:
            report(evaluated)
        return evaluated

    if mode == "problem1":
        limit = pre["K_j"] + TEMPERATURE_TOLERANCE_K
        low, high = 0, backend.n_design
        if best.T_max > limit and pre["T_max_vmax"] <= limit:
            best = solve(np.ones_like(base))
        # Bounded prefix search is a heuristic. Every retained design must pass its own peak check.
        for _ in range(8):
            if high - low <= 1:
                break
            count = (low + high) // 2
            trial = base.copy()
            trial[order[:count]] = 1.0
            candidate = solve(trial)
            if candidate.T_max <= limit:
                high = count
                if best.T_max > limit or candidate.V_dia < best.V_dia:
                    best = candidate
            else:
                low = count
        pure_count = high
        # A mixed alternative must save diamond against the feasible incumbent.
        budget = best.V_dia * 0.99 if best.T_max <= limit else backend.V_hs
    else:
        budget = pre["V_budget_mm3"] * 1e-9
        tolerance = 1e-12 * budget
        if baseline.T_max <= best.T_max and baseline.T_ks < best.T_ks:
            best = baseline
        remaining = budget - baseline.V_dia
        costs = (1.0 - lower) * backend.V_design
        trial = base.copy()
        for i in order:
            if costs[i] <= remaining + tolerance:
                trial[i] = 1.0
                remaining -= costs[i]
        pure_count = int(np.count_nonzero(trial == 1.0))
        if np.any(trial == 1.0) and not np.array_equal(trial, best.vd_phys):
            candidate = solve(trial)
            if (candidate.V_dia <= budget + tolerance and candidate.T_max <= best.T_max
                    and candidate.T_ks < best.T_ks):
                best = candidate
    if incumbent is not None and pure_count and "composite_v_max" in cfg.opt:
        # Test a small set of insert counts. The first candidate leaves room for
        # one replacement, the second for broader reinforcement around the core.
        counts = sorted({max(1, pure_count - 1), max(1, pure_count // 2), pure_count})
        for count in counts:
            mixed = _mixed_trial(backend, cfg, mode, order, count, budget)
            if mixed is None or np.array_equal(mixed, best.vd_phys):
                continue
            candidate = solve(mixed)
            if mode == "problem1":
                if candidate.T_max <= limit and (best.T_max > limit or candidate.V_dia < best.V_dia):
                    best = candidate
            elif (candidate.V_dia <= budget + tolerance and candidate.T_max <= best.T_max
                  and candidate.T_ks < best.T_ks):
                best = candidate
    # Re-establish the selected field, including backend warm state, energy audit and export sensitivities.
    return backend.evaluate(best.vd_phys, None, need_grad=True, apply_filter=False)


def _run_endpoints(backend: Backend, cfg: Config, mode: str, pre: dict, callback: IterCallback | None,
                   prior: list[IterRecord] | None = None) -> OptResult:
    history = list(prior or ())

    def record(ev: Evaluation):
        fraction = ev.V_dia / backend.V_hs
        if mode == "problem1":
            objective, constraint = fraction, ev.T_max - pre["K_j"]
        else:
            objective, constraint = ev.T_ks, ev.V_dia * 1e9 / pre["V_budget_mm3"] - 1.0
        rec = IterRecord(len(history), "endpoint", 0.0, ev.T_max, ev.T_ks, ev.V_dia * 1e9,
                         fraction, objective, constraint, 0.0, 0.0)
        history.append(rec)
        _log_iter(rec)
        if callback is not None:
            callback(rec, ev)

    ev = _endpoint_search(backend, cfg, mode, pre, report=record)
    return OptResult(mode, ev.vd_phys.copy(), ev, history, pre, stop_reason="endpoint_search")


def run_problem1(backend: Backend, cfg: Config, pre: dict, max_iter: int | None = None,
                 callback: IterCallback | None = None) -> OptResult:
    vmax = cfg.v_max
    n = backend.n_design
    p1 = cfg.opt["problem1"]
    mcfg = cfg.opt["mma"]
    max_iter = int(max_iter if max_iter is not None else p1["max_iter"])
    K_j = pre["K_j"]
    Vref = vmax * backend.V_hs
    dTs = max(pre["T_KS_low"] - pre["T_KS_best"], 1e-3)
    shift = bool(pre.get("ks_shift"))
    eta = float(p1.get("ks_shift_damping", 0.5))
    delta = 0.0
    feas_tol = TEMPERATURE_TOLERANCE_K / dTs
    hist: list[IterRecord] = []
    if pre.get("trivial"):
        fraction = pre["v_trivial"]
        x = np.full(n, fraction)
        ev = _evaluate_uniform(backend, fraction)
        return OptResult("problem1", x, ev, hist, pre, trivial=pre["trivial"], stop_reason="uniform_recipe")
    endpoint_only = _endpoint_only(cfg, "problem1")
    if endpoint_only and cfg.composite_v_max <= cfg.v_min:
        return _run_endpoints(backend, cfg, "problem1", pre, callback)

    lower = cfg.v_min if cfg.v_min_mode == "all" else 0.0
    upper = cfg.composite_v_max
    x = np.full(n, min(pre["v_best"], upper))
    mma = MMA(n, lower, upper, move=float(mcfg["move"]))
    stop = _StopRule(mcfg, vmax)
    ev = None
    stop_reason = "iteration_limit"
    for it in range(max_iter + 1):
        ev = backend.evaluate(x, None)
        f0 = ev.V_dia / Vref
        if shift:  # K_eff = K_j + delta, delta -> T_KS - T_max (damped); acceptance stays on T_max
            gap = max(0.0, ev.T_ks - ev.T_max)
            delta = gap if it == 0 else (1.0 - eta) * delta + eta * gap
        g = (ev.T_ks - (K_j + delta)) / dTs
        change, converged = stop.update(it, ev.vd_phys, f0, g <= feas_tol)
        rec = IterRecord(it, "cont", 0.0, ev.T_max, ev.T_ks, ev.V_dia * 1e9, f0, f0, g,
                         change if it else 0.0, grayness(ev.vd_phys, (lower, upper), backend.V_design))
        hist.append(rec)
        _log_iter(rec)
        if callback is not None:
            callback(rec, ev)
        if converged or it == max_iter:
            if converged:
                stop_reason = "converged"
                log.info("Problem 1 converged after %d iterations", it)
            break
        x = mma.update(x, f0, ev.dV_dx / Vref, g, ev.dTks_dx / dTs)
    if endpoint_only:
        discrete = _run_endpoints(backend, cfg, "problem1", pre, callback, hist)
        discrete.continuous, discrete.continuous_raw = ev, x.copy()
        return discrete
    return OptResult("problem1", x, ev, hist, pre, stop_reason=stop_reason)


def run_problem2(backend: Backend, cfg: Config, pre: dict, max_iter: int | None = None,
                 callback: IterCallback | None = None, *, from_continuous: np.ndarray | None = None) -> OptResult:
    vmax = cfg.v_max
    n = backend.n_design
    p2 = cfg.opt["problem2"]
    mcfg = cfg.opt["mma"]
    levels = tuple(v for v in cfg.levels if v < 1.0)
    V_budget = pre["V_budget_mm3"] * 1e-9
    dTs = max(pre["T_KS_Cu"] - pre["T_KS_best"], 1e-3)
    hist: list[IterRecord] = []
    gradient = Gradient.for_run(backend, cfg)
    discrete_shortcut = None
    if pre.get("trivial"):
        fraction = pre["v_trivial"]
        x = np.full(n, fraction)
        ev = _evaluate_uniform(backend, fraction)
        discrete_shortcut = OptResult("problem2", x, ev, [], pre, trivial=pre["trivial"])
        # A small budget may admit continuous material even when one voxel of the
        # default manufacturing grade would already exceed it.
        if (from_continuous is not None or len(cfg.levels) <= 1 or cfg.composite_v_max <= cfg.v_min
                or fraction == cfg.composite_v_max or V_budget <= 0):
            return discrete_shortcut
    endpoint_only = _endpoint_only(cfg, "problem2")
    if endpoint_only and (from_continuous is not None or cfg.composite_v_max <= cfg.v_min):
        return _run_endpoints(backend, cfg, "problem2", pre, callback)

    stages: list[tuple[float | None, int]] = [(None, int(p2["continuous_iter"]))]
    if discrete_shortcut is None and not endpoint_only:
        stages += [(float(b), int(p2["iter_per_beta"])) for b in p2["beta_schedule"]]
    if from_continuous is not None:
        stages = stages[1:] or [(None, 0)]
    if max_iter is not None:  # global cap, distributed proportionally over the stages
        tot = sum(k for _, k in stages)
        if tot:
            stages = [(b, max(1, round(k * max_iter / tot))) for b, k in stages]

    x = np.full(n, V_budget / backend.V_hs) if from_continuous is None else from_continuous.copy()
    stop = _StopRule(mcfg, vmax)
    it_glob = 0
    ev = None
    continuous = continuous_raw = None
    for beta, n_it in stages:
        if beta is None:
            lower = cfg.v_min if cfg.v_min_mode == "all" else 0.0
            upper = cfg.composite_v_max
            proj = None
        else:
            lower, upper = levels[0], levels[-1]
            proj = MultiLevelProjection(levels, beta)
        x = np.clip(x, lower, upper)
        mma = MMA(n, lower, upper, move=float(mcfg["move"]))
        stop.reset()
        phase = "cont" if beta is None else "proj"
        for k in range(n_it + 1):
            ev = backend.evaluate(x, proj)
            f0 = (ev.T_ks - pre["T_KS_best"]) / dTs
            df = ev.dTks_dx / dTs
            if gradient is not None:
                penalty, derivative = gradient.penalty(ev.vd_phys)
                f0 += penalty / dTs
                df = df + backend.pullback(x, proj, derivative) / dTs
            g = ev.V_dia / V_budget - 1.0
            change, converged = stop.update(k, ev.vd_phys, f0, g <= 1e-3)
            rec = IterRecord(it_glob, phase, beta or 0.0, ev.T_max, ev.T_ks, ev.V_dia * 1e9,
                             ev.V_dia / (vmax * backend.V_hs), f0, g, change if k else 0.0,
                             grayness(ev.vd_phys, levels, backend.V_design))
            hist.append(rec)
            _log_iter(rec)
            if callback is not None:
                callback(rec, ev)
            if converged or k == n_it:
                break
            x = mma.update(x, f0, df, g, ev.dV_dx / V_budget)
            it_glob += 1
        if beta is None and from_continuous is None:
            continuous, continuous_raw = ev, x.copy()
        it_glob += 1
    if endpoint_only and discrete_shortcut is None:
        discrete_shortcut = _run_endpoints(backend, cfg, "problem2", pre, callback, hist)
    if discrete_shortcut is not None:
        if discrete_shortcut.trivial:
            discrete_shortcut.history = hist
        discrete_shortcut.continuous, discrete_shortcut.continuous_raw = continuous, continuous_raw
        return discrete_shortcut
    return OptResult("problem2", x, ev, hist, pre, continuous=continuous, continuous_raw=continuous_raw)


# ============================================================ Stage 2
def _level_index(v: np.ndarray, levels) -> np.ndarray:
    lv = np.asarray(levels, dtype=float)
    return np.abs(np.asarray(v)[:, None] - lv[None, :]).argmin(axis=1)


def repair_budget(backend: Backend, v: np.ndarray, levels, V_budget: float, max_passes: int = 8):
    """Lower the recipes of a snapped design that exceeds its budget.

    Cost of a step = predicted temperature rise per saved diamond volume, |dT_KS/dv_i| / V_i
    (exact discrete sensitivity at the snapped design).  Repeats until V_dia <= V_budget.
    Returns (v, evaluation, number of cell steps).
    """
    lv = np.asarray(levels, dtype=float)
    v = np.array(v, dtype=float)
    steps = 0
    ev = backend.evaluate(v, None, need_grad=True, apply_filter=False)
    for iteration in range(max_passes):
        excess = ev.V_dia - V_budget
        if excess <= 1e-12 * max(V_budget, 1e-30):
            break
        idx = _level_index(v, lv)
        cand = np.nonzero(idx > 0)[0]
        if not len(cand):
            break
        # Allow larger final moves when a long recipe ladder would exhaust the repair passes.
        next_idx = np.zeros_like(cand) if iteration == max_passes - 1 else idx[cand] - 1
        dv = lv[idx[cand]] - lv[next_idx]
        saved = backend.V_design[cand] * dv
        rise = -ev.dTks_dx[cand] * dv  # signed: stepping down a "heating" cell even cools
        order = np.argsort(rise / saved, kind="stable")
        take = order[: int(np.searchsorted(np.cumsum(saved[order]), excess) + 1)]
        v[cand[take]] = lv[next_idx[take]]
        steps += int((idx[cand[take]] - next_idx[take]).sum())
        ev = backend.evaluate(v, None, need_grad=True, apply_filter=False)
    return v, ev, steps


def _try_recipe_upgrade(backend: Backend, v: np.ndarray, ev: Evaluation, levels, budget: float):
    """Recover one feasible cooling step when snapping erased every recipe upgrade."""
    lower, next_level = levels[:2]
    tol = 1e-12 * max(budget, 1e-30)
    costs = (next_level - lower) * backend.V_design
    eligible = np.flatnonzero((costs <= budget - ev.V_dia + tol) & (ev.dTks_dx < 0.0))
    if not len(eligible):
        return v, ev
    i = eligible[np.argmin(ev.dTks_dx[eligible])]
    trial = v.copy()
    trial[i] = next_level
    candidate = backend.evaluate(trial, None, need_grad=True, apply_filter=False)
    if candidate.V_dia <= budget + tol and candidate.T_max < ev.T_max and candidate.T_ks <= ev.T_ks:
        log.info("Stage 2 | recovered one feasible cooling step from the lowest recipe after snapping")
        return trial, candidate
    # Restore the final solver state and its audit fields after rejecting the trial.
    return v, backend.evaluate(v, None, need_grad=True, apply_filter=False)


def repair_temperature(backend: Backend, v: np.ndarray, levels, K_j: float, max_passes: int = 8, *,
                       continuous_bounds: tuple[float, float] | None = None):
    """Increase legal recipes where the predicted cooling per unit of diamond is highest.

    Uses the linearised T_KS sensitivity to pick enough cells for the remaining excess
    (x1.25 safety), re-solves, and repeats. Continuous recipes activate at the minimum
    and can increase fractionally up to the maximum. Returns (v, evaluation, cell steps).
    """
    lv = None if continuous_bounds else np.asarray(levels, dtype=float)
    v = np.array(v, dtype=float)
    steps = 0
    ev = backend.evaluate(v, None, need_grad=True, apply_filter=False)
    for _ in range(max_passes):
        excess = ev.T_max - K_j
        if excess <= 0.0:
            break
        if continuous_bounds:
            lower, upper = continuous_bounds
            next_v = np.where((v == 0.0) & (lower > 0.0), lower, upper)
        else:
            idx = _level_index(v, lv)
            next_v = lv[np.minimum(idx + 1, len(lv) - 1)]
        dv = next_v - v
        gain = -ev.dTks_dx * dv
        cand = np.flatnonzero((dv > 0.0) & (gain > 0.0))
        if not len(cand):
            break
        order = cand[np.argsort(-gain[cand] / (backend.V_design[cand] * dv[cand]), kind="stable")]
        total = np.cumsum(gain[order])
        target = 1.25 * excess
        count = int(np.searchsorted(total, target) + 1)
        take = order[:count]
        if continuous_bounds and count <= len(order):
            # Increment the last recipe just enough to meet the cooling estimate, including its activation floor.
            last = take[-1]
            previous = total[count - 2] if count > 1 else 0.0
            increment = dv[last] * (target - previous) / gain[last]
            next_v[last] = np.clip(v[last] + increment, lower, next_v[last])
        v[take] = next_v[take]
        steps += len(take)
        ev = backend.evaluate(v, None, need_grad=True, apply_filter=False)
    return v, ev, steps


def finalize(backend: Backend, cfg: Config, res: OptResult, out_dir: Path, *,
             comparison_progress: Callable[[float], None] | None = None, save_continuous=True) -> dict:
    """Quantise/regularise, re-verify the final design, export VTK / CSV / BOM."""
    out_dir.mkdir(parents=True, exist_ok=True)
    vp = res.ev.vd_phys
    if vp.shape != (backend.n_design,) or not np.all(np.isfinite(vp)):
        raise ValueError("The optimiser returned an invalid physical design field.")
    q_levels = cfg["output"].get("quantize_levels")
    if res.mode == "problem2":
        q_levels = cfg.levels
    if q_levels:
        v_final = snap_to_levels(vp, q_levels)
    else:
        v_final = enforce_local_bounds(vp, cfg.v_min, cfg.v_max, cfg.v_min_mode,
                                       composite_v_max=cfg.composite_v_max)
    repair = None
    gradient = Gradient.for_run(backend, cfg) if res.mode == "problem2" else None
    if gradient is not None:
        budget = res.pre["V_budget_mm3"] * 1e-9
        snapped = v_final
        v_final = gradient.repair(vp, backend.V_design, q_levels, budget)
        repair = {"kind": "xy_budget", "changed_voxels": int(np.sum(v_final != snapped))}
        ev_f = backend.evaluate(v_final, None, need_grad=True, apply_filter=False)
    elif q_levels and res.mode == "problem2" and not res.trivial:
        budget = res.pre["V_budget_mm3"] * 1e-9
        v_final, ev_f, steps = repair_budget(backend, v_final, q_levels, budget)
        if steps:
            repair = {"kind": "budget", "cell_steps": steps}
            log.info("Stage 2 | snapping exceeded the budget: applied %d downward recipe steps", steps)
        if (cfg.v_min > 0.0 or "composite_v_max" in cfg.opt) and np.all(v_final == q_levels[0]):
            v_final, ev_f = _try_recipe_upgrade(backend, v_final, ev_f, q_levels, budget)
    elif q_levels and res.mode == "problem1" and not res.trivial:
        v_final, ev_f, steps = repair_temperature(backend, v_final, q_levels, res.pre["K_j"])
        if steps:
            repair = {"kind": "temperature", "cell_steps": steps}
            log.info("Stage 2 | snapping exceeded K_j: %d cells stepped up one level", steps)
    else:
        ev_f = backend.evaluate(v_final, None, need_grad=True, apply_filter=False)
    continuous_gap = not q_levels and cfg.v_min_mode == "filled" and np.any((vp > 0.0) & (vp < cfg.v_min))
    if res.mode == "problem1" and (q_levels or continuous_gap):
        K_j = res.pre["K_j"]
        if continuous_gap and ev_f.T_max > K_j + TEMPERATURE_TOLERANCE_K:
            v_final, ev_f, steps = repair_temperature(backend, v_final, None, K_j,
                                                      continuous_bounds=(cfg.v_min, cfg.composite_v_max))
            if steps:
                log.info("Stage 2 | local bounds repair increased %d recipe assignments", steps)
        # A feasible starting recipe is a recovery candidate when local gradient moves stall.
        if not res.trivial and ev_f.T_max > K_j + TEMPERATURE_TOLERANCE_K:
            fallback = res.pre["v_best"]
            if (not q_levels or fallback in q_levels) and res.pre["T_max_best"] <= K_j:
                v_final = np.full(backend.n_design, fallback)
                ev_f = backend.evaluate(v_final, None, need_grad=True, apply_filter=False)
                log.info("Stage 2 | using verified uniform recipe %.4g after temperature repair", fallback)

    refine_inserts = (res.history and not _endpoint_only(cfg, res.mode)
                      or not res.history and res.continuous is not None and q_levels and len(q_levels) > 1)
    if refine_inserts and not res.trivial and _recipe_endpoints(cfg, res.mode)[1] == 1.0:
        ev_f = _endpoint_search(backend, cfg, res.mode, res.pre, incumbent=ev_f)
        v_final = ev_f.vd_phys

    domain = {}
    if "composite_v_max" in cfg.opt:
        domain.update(composite_v_max=cfg.composite_v_max, allow_pure_diamond=cfg.allow_pure_diamond)
    local = local_fraction_stats(ev_f.vd_phys, backend.V_design, allowed_min=cfg.v_min,
                                 allowed_max=cfg.v_max, min_mode=cfg.v_min_mode, **domain)
    if not local["within_bounds"]:
        log.warning("Stage 2 | final physical design violates the local recipe limits")

    V_dia = ev_f.V_dia
    filler_mass, matrix_mass = backend.material_masses(cfg, v_final)
    V_hs = backend.V_hs
    if cfg.v_max == 1.0 and np.all(v_final == 1.0):
        V_dia = V_hs
    bom = {
        "heat_sink_volume_mm3": V_hs * 1e9,
        "diamond_volume_mm3": V_dia * 1e9,
        "diamond_mass_g": filler_mass * 1e3,
        "copper_volume_mm3": float(backend.V_design @ (1.0 - v_final)) * 1e9,
        "copper_mass_g": matrix_mass * 1e3,
        "mean_diamond_fraction": local["mean"],
    }
    if q_levels:
        bom["composite_volume_per_level_mm3"] = {
            str(float(lv)): float(backend.V_design[v_final == float(lv)].sum() * 1e9) for lv in q_levels}
    if cfg.allow_pure_diamond and domain:
        pure = v_final == 1.0
        bom["pure_diamond_volume_mm3"] = float(backend.V_design[pure].sum()) * 1e9
        bom["pure_diamond_mass_g"] = backend.material_masses(cfg, pure.astype(float))[0] * 1e3
    summary = {
        "mode": res.mode,
        "trivial": res.trivial,
        "stage0": res.pre,
        "iterations": len(res.history),
        "optimised": {"T_KS": res.ev.T_ks, "T_max": res.ev.T_max, "V_dia_mm3": res.ev.V_dia * 1e9},
        "verified_final": {"T_KS": ev_f.T_ks, "T_max": ev_f.T_max, "V_dia_mm3": V_dia * 1e9,
                           "quantized_to": list(q_levels) if q_levels else None,
                           "ks_form": cfg.ks_form, "quantization_repair": repair, "local_fraction": local},
        "bom": bom,
        "notes": [
            "Verification uses the frozen exterior h(x)/T_ref(x) of Stage 0 with full nonlinear "
            "radiation; an unfrozen CFD verification must be run separately (see README).",
        ],
    }
    if hasattr(backend, "energy_ledger"):
        summary["thermal_energy"] = backend.energy_ledger(ev_f)
    if ev_f.transient is not None:
        tr = ev_f.transient
        summary["verified_final"]["t_peak_s"] = tr["t_peak"]
        summary["transient"] = {"t_s": tr["t"].tolist(), "power_scale": tr["power_scale"].tolist(),
                                "step_power_scale": np.asarray(tr["step_power_scale"]).tolist(),
                                "T_max_K": tr["T_max_trace"].tolist(), "T_KS_K": tr["T_ks_trace"].tolist(),
                                "energy_in_J": tr["energy_in"], "energy_out_J": tr["energy_out"],
                                "energy_stored_J": tr["energy_stored"]}
    if hasattr(backend, "thermal_load_signature"):
        summary["verified_final"]["thermal_load_sha256"] = backend.thermal_load_signature()
    if "V_design_parts_mm3" in res.pre:
        summary["verified_final"]["V_design_parts_mm3"] = res.pre["V_design_parts_mm3"]
    vf = summary["verified_final"]
    if res.mode == "problem1":
        # judged on the TRUE peak junction temperature; 0.01 K = optimiser feasibility tolerance
        K_j = res.pre["K_j"]
        thermal_ok = ev_f.T_max <= K_j + TEMPERATURE_TOLERANCE_K
        vf.update(K_j=K_j, T_max_margin_K=K_j - ev_f.T_max, T_KS_margin_K=K_j - ev_f.T_ks,
                  constraint_tolerance_K=TEMPERATURE_TOLERANCE_K,
                  constraint_satisfied=bool(thermal_ok and local["within_bounds"]))
        if not thermal_ok:
            log.warning("Stage 2 | final design violates K_j: T_max exceeds it by %.3f K", ev_f.T_max - K_j)
    else:
        budget = res.pre["V_budget_mm3"]
        budget_ok = V_dia * 1e9 <= budget * (1 + 1e-6)
        vf.update(V_budget_mm3=budget, constraint_satisfied=bool(budget_ok and local["within_bounds"]))
        if gradient is not None:
            check = gradient.audit(ev_f.vd_phys)
            vf["xy_gradient"] = check
            if not np.array_equal(ev_f.vd_phys, v_final) or not vf["constraint_satisfied"] or (
                    gradient.hard and check["violations"]):
                raise ValueError("Final gradient design failed physical verification.")
            log.info("Verified XY transitions: %s", check)
        if not budget_ok:
            log.warning("Stage 2 | snapping to levels exceeds the budget by %.3f mm^3", V_dia * 1e9 - budget)

    summary["uniform_comparison"] = uniform_comparison(
        backend, cfg, res.pre, res.mode, summary["verified_final"], v_final, comparison_progress)

    # ---- files
    hist_path = out_dir / f"history_{res.mode}.csv"
    with open(hist_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(IterRecord.__dataclass_fields__))
        w.writeheader()
        for r in res.history:
            w.writerow(asdict(r))
    vd_full = np.zeros(backend.n_cells)
    vd_full[np.nonzero(backend.zone == ZONE_HS)[0]] = backend.cell_design(v_final)
    f = ev_f.fields
    cols = [backend.centre, backend.V, vd_full, f["T"], f["kappa"], f["rho"], f["cp"], f["cte_ppm"]]
    header = "x,y,z,V,vd,T,kappa,rho,cp,cte_ppm"
    if "voxel_id" in f:
        cols.append(f["voxel_id"])
        header += ",voxel_id"
    formats = ["%.12g"] * len(header.split(","))
    formats[4] = "%.17g"  # preserve the closest composite fraction below pure diamond
    np.savetxt(out_dir / f"vd_final_{res.mode}.csv", np.column_stack(cols),
               delimiter=",", header=header, comments="", fmt=formats)
    if ev_f.transient is not None:
        tr = ev_f.transient
        np.savetxt(out_dir / f"transient_trace_{res.mode}.csv",
                   np.column_stack([tr["t"], tr["power_scale"], tr["T_max_trace"], tr["T_ks_trace"],
                                    tr["step_power_scale"]]),
                   delimiter=",", header="t_s,power_scale,T_max_K,T_KS_K,step_power_scale", comments="", fmt="%.9g")
    ev_f.fields["vd_optimised"] = res.ev.fields["vd_phys"]
    vtk = backend.export_vtk(out_dir / f"result_{res.mode}.vtk", ev_f, v_final)
    summary["files"] = {"history": str(hist_path), "vtk": str(vtk),
                        "vd_csv": str(out_dir / f"vd_final_{res.mode}.csv")}
    if isinstance(backend, VoxelBackend):
        manufacturing_path = out_dir / MANUFACTURING_CSV.format(res.mode)
        write_voxel_distribution(manufacturing_path, backend, v_final)
        summary["files"]["manufacturing_csv"] = str(manufacturing_path)
    if ev_f.transient is not None:
        summary["files"]["transient_trace"] = str(out_dir / f"transient_trace_{res.mode}.csv")
    if save_continuous:
        from .recipe_study import save_source
        save_source(backend, cfg, res, out_dir, summary)
    log.info("Stage 2 | final (verified) T_KS = %.3f K, T_max = %.3f K, V_dia = %.3f mm3, diamond %.3f g",
             ev_f.T_ks, ev_f.T_max, V_dia * 1e9, bom["diamond_mass_g"])
    return summary
