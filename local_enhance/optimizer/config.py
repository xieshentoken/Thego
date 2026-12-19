"""Configuration loading / validation.

The JSON config uses engineering units for geometry (``geometry.length_unit``,
default mm) and SI for everything else.  Everything is converted to SI here so
that the rest of the code base never has to think about units.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import material_gradient
from .materials import (DEFAULT_DIAMOND_K, DEFAULT_POROSITY_REFERENCE_FRACTION, CompositeMaterial,
                        FixedMaterial, build_composite_model, legacy_composite_limit, tim_effective_conductivity)

_LENGTH_UNITS = {"m": 1.0, "mm": 1.0e-3, "um": 1.0e-6}
MAX_DIAMOND_FRACTION = 1.0
NEW_CASE_V_MAX = 0.8
NEW_DESIGN_BUDGET_PERCENT = 20.0  # independent of local process limits

DEFAULTS: dict[str, Any] = {
    "name": "case",
    "backend": "python",
    "geometry": {
        "length_unit": "mm",
        "base": {"size": [40.0, 40.0], "thickness": 4.0},
        "fins": {"count": 6, "thickness": 1.5, "height": 15.0},
        "chip": {"size": [10.0, 10.0], "thickness": 0.5, "offset": [0.0, 0.0]},
        "tim1": {"thickness": 0.05},
    },
    "mesh": {"cell_size": 1.0, "cells_z": {"chip": 2, "tim1": 1, "base": 4, "fins": 8}},
    "power": {
        "Q_chip": 20.0,
        "hotspots": [],
        # transient only: power(t) = Q_chip * scale(t)
        "waveform": {"type": "constant", "t_on": 0.0, "t_off": 0.2, "period": None,
                     "peak_scale": 1.0, "base_scale": 0.0, "points": None},
    },
    "materials": {
        "k_Cu": 400.0,
        "k_d": DEFAULT_DIAMOND_K,
        "d_um": 100.0,
        "R_dc": 1.0e-8,
        "rho_Cu": 8960.0,
        "rho_d": 3510.0,
        "composite_model": "hj",      # hj | dem | sample | lfa_table
        "sample_model": "hj",         # mixing law used to fit k_d,eff from (k_sample, v_sample)
        "k_sample": None,
        "v_sample": None,
        "lfa_table": None,            # [[v_d, kappa], ...]
        "porosity_max": 0.0,
        "porosity_exponent": 2.0,
        "cp_Cu": 385.0,               # J/(kg K), number or polynomial [c0, c1, ...] in (T - T_ref)
        "cp_d": 510.0,
        "cte_Cu_ppm": 16.5,
        "cte_d_ppm": 1.1,
        "K_Cu_GPa": 140.0,
        "K_d_GPa": 443.0,
        "T_ref": 298.15,
        "kd_T_exponent": 0.0,         # k_d(T) = k_d0 (T_ref/T)^n_d
        "kCu_T_coeff": 0.0,           # k_Cu(T) = k_Cu0 (1 + beta (T - T_ref)), 1/K
        "k_chip": 150.0,
        "rho_chip": 2330.0,
        "cp_chip": 700.0,
        "cte_chip_ppm": 2.6,
        "tim1": {"k": 5.0, "R_contact": 2.0e-6, "rho": 2500.0, "cp": 1000.0, "cte_ppm": 30.0},
    },
    "exterior": {
        "model": "correlation",
        "U_air": 5.0,
        "T_in": 298.15,
        "flow_axis": "y",
        "h_uniform": 50.0,
        "h_bottom": 5.0,
        "h_chip_bottom": 0.0,
        "h_min": 2.0,
        "emissivity": 0.8,
        "radiation": True,
        "radiation_view_factor": "channel",   # "channel" (fin-channel view factors) | "one" (legacy F = 1)
        "velocity_basis": "channel",          # U_air is the in-channel speed ("channel") or the approach speed ("approach")
        "T_amb": 298.15,
        "csv": None,
        "duct_height_mm": None,       # no-fin plates: duct height for the bulk air heating (None = no heating)
    },
    "manufacturing": {
        "design_voxel_size_mm": None,  # None = one design variable per mesh cell; number or [dx, dy, dz]
        "voxel_origin_mm": None,
        "voxel_filter": "voxel",       # voxel | none
        "min_voxel_fill": 0.3,         # merge boundary voxels filled less than this share of a full voxel
        "min_rve_diameter_ratio": 5.0, # design scale must be >= ratio * particle diameter
        "rve_policy": "warn",          # warn | error | off
        "min_mesh_size_mm": None,      # STEP meshes: Gmsh Mesh.MeshSizeMin
    },
    "analysis": {
        "type": "steady",              # steady | transient
        "t_end": 1.0,
        "dt": 0.05,
        "time_steps": None,            # explicit increasing step end times [t1, t2, ...] (overrides dt)
        "initial_condition": "uniform",  # uniform | steady (steady state at baseline_power_scale)
        "T_init": None,                # uniform start temperature, default T_amb
        "baseline_power_scale": 0.0,
        "ks_time_scale": None,         # tau for the space-time KS weights dt/tau; default t_end/100
        "ks_window_start": 0.0,        # only times t >= this count for the peak
        "bound_samples": 5,            # uniform-fraction sweep for the Stage 0 bounds (transient)
    },
    "optimization": {
        "v_min": 0.0,
        "v_min_mode": "filled",
        # Existing sparse configs used this fallback. New cases persist their range.
        "v_max": 0.6,
        "filter_radius": 1.5,
        "ks_beta": 5.0,
        "ks_form": "sum",   # "sum": upper bound of T_max (safe); "mean": spec form, lower bound
        "ks_beta_max": None,  # explicit cap; by default only transient runs use a cap (50)
        # stop when the PHYSICAL design changes < tol_change (max-norm, share of v_max) AND |df| < tol_obj
        # for stable_iters consecutive iterations, after at least min_stage_iter iterations per stage
        "mma": {"move": 0.2, "tol_change": 1.0e-2, "tol_obj": 1.0e-5, "stable_iters": 2, "min_stage_iter": 3},
        "problem1": {"K_j": {"between_bounds": 0.5}, "max_iter": 80,
                     "ks_adaptive_shift": "auto", "ks_shift_damping": 0.5},
        "problem2": {
            "V_budget": {"fraction_of_max": 0.25},
            "continuous_iter": 30,
            "beta_schedule": [2.0, 4.0, 8.0, 16.0],
            "iter_per_beta": 15,
        },
    },
    "solver": {"nonlinear_tol": 1.0e-9, "max_nonlinear_iter": 60, "python_cell_warning": 40000},
    "openfoam": {"solver": "gradThermalOptFoam", "blockMesh": "blockMesh", "foamToVTK": "foamToVTK"},
    "output": {"dir": "results", "quantize_levels": None},
}


class ConfigError(ValueError):
    pass


def _finite_number(value, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{name} must be a finite number") from exc
    if isinstance(value, bool) or not math.isfinite(number):
        raise ConfigError(f"{name} must be a finite number")
    return number


def default_diamond_levels(v_min: float, v_max: float, mode: str, *, allow_pure_diamond: bool = False) -> list[float]:
    """Build evenly spaced composite recipes and optionally add a separate pure phase."""
    levels = {v_min, (v_min + v_max) / 2.0, v_max}
    if mode == "filled":
        levels.add(0.0)
    if allow_pure_diamond:
        levels.add(1.0)
    return sorted(levels)


def new_case_optimization() -> dict:
    return {"v_min": 0.0, "v_max": NEW_CASE_V_MAX, "v_min_mode": "filled",
            "composite_v_max": NEW_CASE_V_MAX, "allow_pure_diamond": False,
            "problem2": {"V_budget": {"design_percent": NEW_DESIGN_BUDGET_PERCENT},
                         "levels": default_diamond_levels(0.0, NEW_CASE_V_MAX, "filled")}}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k.startswith("_"):  # allow "_comment" keys in JSON
            continue
        # Problem 2's budget objects express different units. Replacing one
        # form must discard the fields of the earlier form.
        replace_budget = k == "V_budget" and isinstance(v, dict) and (
            "design_percent" in v or "design_percent" in (out.get(k) if isinstance(out.get(k), dict) else {}))
        if isinstance(v, dict) and isinstance(out.get(k), dict) and not replace_budget:
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


@dataclass
class Config:
    raw: dict
    path: Path | None = None
    _legacy_history: bool = field(default=False, repr=False)
    # resolved SI quantities (filled in __post_init__)
    L: float = field(init=False)  # length unit -> metres

    def __post_init__(self) -> None:
        g = self.raw["geometry"]
        unit = g.get("length_unit", "mm")
        if unit not in _LENGTH_UNITS:
            raise ConfigError(f"unknown length_unit '{unit}', use one of {list(_LENGTH_UNITS)}")
        self.L = _LENGTH_UNITS[unit]
        try:
            self._validate()
        except ConfigError:
            raise
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            raise ConfigError(f"Invalid case configuration: {exc}") from exc

    # ------------------------------------------------------------------ access
    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def base_dir(self) -> Path:
        return self.path.parent if self.path else Path.cwd()

    @property
    def material(self) -> CompositeMaterial:
        try:
            return build_composite_model(self.raw["materials"], self.v_max, v_min=self.v_min,
                                         composite_v_max=self.opt.get("composite_v_max"))
        except ValueError as exc:
            raise ConfigError(f"materials: {exc}") from exc

    @property
    def chip_material(self) -> FixedMaterial:
        m = self.raw["materials"]
        return FixedMaterial(m["k_chip"], m.get("rho_chip", 0.0), m.get("cp_chip", 0.0), self.T_ref,
                             m.get("cte_chip_ppm", 2.6))

    @property
    def tim_material(self) -> FixedMaterial:
        tm = self.raw["materials"]["tim1"]
        return FixedMaterial(self.k_tim_eff, tm.get("rho", 0.0), tm.get("cp", 0.0), self.T_ref,
                             tm.get("cte_ppm", 30.0))

    @property
    def T_ref(self) -> float:
        return float(self.raw["materials"].get("T_ref", 298.15))

    # ------------------------------------------------------------------ transient analysis
    @property
    def analysis(self) -> dict:
        return self.raw["analysis"]

    @property
    def transient(self) -> bool:
        return self.analysis["type"] == "transient"

    def time_step_count(self) -> int:
        a = self.analysis
        if a.get("time_steps") is not None:
            return len(a["time_steps"])
        return max(1, math.ceil(float(a["t_end"]) / float(a["dt"]) - 1e-9))

    def time_points(self) -> np.ndarray:
        """t_0 = 0 < t_1 < ... < t_N (Backward Euler step end times)."""
        a = self.analysis
        if a.get("time_steps") is not None:
            t = np.asarray([float(v) for v in a["time_steps"]])
        else:
            t_end, dt = float(a["t_end"]), float(a["dt"])
            n = self.time_step_count()
            t = np.minimum(np.arange(1, n + 1) * dt, t_end)
            t[-1] = t_end
        return np.concatenate([[0.0], t])

    @property
    def T_init(self) -> float:
        v = self.analysis.get("T_init")
        return self.T_amb if v is None else float(v)

    def ks_time_scale(self, t: np.ndarray) -> float:
        v = self.analysis.get("ks_time_scale")
        return float(v) if v else float(t[-1]) / 100.0

    def power_scale(self, t) -> np.ndarray:
        """Instantaneous waveform scale s(t)."""
        w = self.raw["power"].get("waveform") or {"type": "constant"}
        t = np.asarray(t, dtype=float)
        kind, peak, base = w.get("type", "constant"), float(w.get("peak_scale", 1.0)), float(w.get("base_scale", 0.0))
        if kind == "constant":
            return np.full_like(t, peak)
        if kind == "pulse":
            return np.where((t >= float(w["t_on"])) & (t < float(w["t_off"])), peak, base)
        if kind == "periodic_pulse":
            P = float(w["period"])
            ph = np.mod(t - float(w["t_on"]), P)
            return np.where((t >= float(w["t_on"])) & (ph < float(w["t_off"]) - float(w["t_on"])), peak, base)
        pts = np.asarray(w["points"], dtype=float)
        return np.interp(t, pts[:, 0], pts[:, 1])

    def step_power_scale(self, t: np.ndarray) -> np.ndarray:
        """Exact mean of s(t) over each step [t_{n-1}, t_n] (energy-consistent for any dt)."""
        w = self.raw["power"].get("waveform") or {"type": "constant"}
        kind, peak, base = w.get("type", "constant"), float(w.get("peak_scale", 1.0)), float(w.get("base_scale", 0.0))
        a, b = t[:-1], t[1:]
        if kind == "constant":
            return np.full(len(a), peak)
        if kind in ("pulse", "periodic_pulse"):
            on, off = float(w["t_on"]), float(w["t_off"])
            if kind == "pulse":
                windows = [(on, off)]
            else:
                P = float(w["period"])
                windows = [(on + k * P, off + k * P) for k in range(int(math.ceil((t[-1] - on) / P)) + 1)]
            overlap = np.zeros(len(a))
            for lo, hi in windows:
                overlap += np.clip(np.minimum(b, hi) - np.maximum(a, lo), 0.0, None)
            return base + (peak - base) * overlap / (b - a)
        pts = np.asarray(w["points"], dtype=float)
        out = np.empty(len(a))
        for n, (lo, hi) in enumerate(zip(a, b)):
            knots = np.unique(np.concatenate([[lo, hi], pts[(pts[:, 0] > lo) & (pts[:, 0] < hi), 0]]))
            vals = np.interp(knots, pts[:, 0], pts[:, 1])
            out[n] = np.trapezoid(vals, knots) / (hi - lo) if hasattr(np, "trapezoid") else np.trapz(vals, knots) / (hi - lo)
        return out

    @property
    def manufacturing(self) -> dict:
        return self.raw["manufacturing"]

    @property
    def k_chip(self) -> float:
        return float(self.raw["materials"]["k_chip"])

    @property
    def k_tim_eff(self) -> float:
        t = float(self.raw["geometry"]["tim1"]["thickness"]) * self.L
        tm = self.raw["materials"]["tim1"]
        return tim_effective_conductivity(t, float(tm["k"]), float(tm["R_contact"]))

    @property
    def opt(self) -> dict:
        return self.raw["optimization"]

    @property
    def v_min(self) -> float:
        return float(self.opt["v_min"])

    @property
    def v_min_mode(self) -> str:
        return self.opt["v_min_mode"]

    @property
    def v_max(self) -> float:
        return float(self.opt["v_max"])

    @property
    def composite_v_max(self) -> float:
        if "composite_v_max" in self.opt:
            return self.opt["composite_v_max"]
        return legacy_composite_limit(self.v_min, self.v_max)

    @property
    def allow_pure_diamond(self) -> bool:
        return self.opt.get("allow_pure_diamond", self.v_max == 1.0)

    @property
    def porosity_reference_fraction(self) -> float:
        return self.raw["materials"].get("porosity_reference_fraction", self.v_max)

    def allowed_fractions(self, values):
        """Boolean mask of legal local recipes, with an exact test for dense diamond."""
        v = np.asarray(values, dtype=float)
        return (((v >= self.v_min) & (v <= self.composite_v_max))
                | ((v == 0.0) & (self.v_min_mode == "filled"))
                | ((v == 1.0) & self.allow_pure_diamond))

    @property
    def filter_radius(self) -> float:
        """Helmholtz filter length r_min in metres."""
        return float(self.opt["filter_radius"]) * self.L

    @property
    def ks_beta(self) -> float:
        return float(self.opt["ks_beta"])

    @property
    def ks_form(self) -> str:
        return str(self.opt.get("ks_form", "sum"))

    @property
    def T_amb(self) -> float:
        return float(self.raw["exterior"]["T_amb"])

    @property
    def levels(self) -> list[float]:
        return [float(v) for v in self.opt["problem2"]["levels"]]

    # -------------------------------------------------------------- validation
    def _validate(self) -> None:
        o = self.opt
        self._validate_diamond_fractions()
        try:
            material_gradient.validate(o["problem2"].get("xy_gradient"))
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if float(o["filter_radius"]) < 0.0:
            raise ConfigError("optimization.filter_radius must be >= 0")
        if float(o["ks_beta"]) <= 0.0:
            raise ConfigError("optimization.ks_beta must be > 0")
        if o.get("ks_form", "sum") not in ("sum", "mean"):
            raise ConfigError("optimization.ks_form must be 'sum' or 'mean'")
        budget = o["problem2"]["V_budget"]
        if isinstance(budget, dict) and "design_percent" in budget:
            percent = _finite_number(budget["design_percent"], "Diamond budget (%)")
            if not 0 < percent <= 100:
                raise ConfigError("Diamond budget (%) must be greater than 0 and at most 100.")
        ext = self.raw["exterior"]
        if ext.get("radiation_view_factor", "channel") not in ("channel", "one"):
            raise ConfigError("exterior.radiation_view_factor must be 'channel' or 'one'")
        if ext.get("velocity_basis", "channel") not in ("channel", "approach"):
            raise ConfigError("exterior.velocity_basis must be 'channel' or 'approach'")
        fins = self.raw["geometry"]["fins"]
        if int(fins["count"]) == 1:
            raise ConfigError("geometry.fins.count must be 0 or >= 2")
        if self.raw["backend"] not in ("python", "openfoam"):
            raise ConfigError("backend must be 'python' or 'openfoam'")
        tot = sum(float(h.get("fraction", 0.0)) for h in self.raw["power"].get("hotspots", []))
        if tot > 1.0 + 1e-12:
            raise ConfigError("sum of hotspot power fractions must be <= 1")
        cap = o.get("ks_beta_max")
        if cap is not None and _finite_number(cap, "optimization.ks_beta_max") < float(o["ks_beta"]):
            raise ConfigError("optimization.ks_beta_max must be >= ks_beta")
        if o["problem1"].get("ks_adaptive_shift", "auto") not in ("auto", True, False):
            raise ConfigError("problem1.ks_adaptive_shift must be 'auto', true or false")
        self._validate_materials()
        self._validate_manufacturing()
        self._validate_analysis()

    def _validate_diamond_fractions(self) -> None:
        o = self.opt
        v_min = _finite_number(o["v_min"], "optimization.v_min")
        mode = o["v_min_mode"]
        if mode not in ("filled", "all"):
            raise ConfigError("optimization.v_min_mode must be 'filled' or 'all'")
        explicit = "composite_v_max" in o
        if explicit != ("allow_pure_diamond" in o):
            raise ConfigError("Supply optimization.composite_v_max and optimization.allow_pure_diamond together")
        if explicit:
            cap = _finite_number(o["composite_v_max"], "optimization.composite_v_max")
            if not 0.0 <= cap < 1.0:
                raise ConfigError("optimization.composite_v_max must be at least 0 and below 1")
            if not isinstance(o["allow_pure_diamond"], bool):
                raise ConfigError("optimization.allow_pure_diamond must be true or false")
            o["composite_v_max"] = cap
            v_max = 1.0 if o["allow_pure_diamond"] else cap
        else:
            v_max = _finite_number(o["v_max"], "optimization.v_max")
            if not 0.0 <= v_max <= MAX_DIAMOND_FRACTION:
                raise ConfigError(f"optimization.v_max must be between 0 and {MAX_DIAMOND_FRACTION}, got {v_max:g}")
            cap = v_max
        if not 0.0 <= v_min <= cap:
            raise ConfigError(f"optimization.v_min must be between 0 and {cap:g}, got {v_min:g}")
        o.update(v_min=v_min, v_max=v_max)

        endpoint_tol = 1e-12 if self._legacy_history and v_max < 1.0 else 0.0
        p2 = o["problem2"]
        if "levels" in p2:
            levels = self._validated_levels(p2["levels"], "problem2.levels", endpoint_tol)
            starts = (0.0, v_min) if mode == "filled" else (v_min,)
            pure_only = explicit and self.allow_pure_diamond and levels == [1.0]
            if not pure_only and (not levels or not any(abs(levels[0] - start) <= endpoint_tol for start in starts)
                                  or (not explicit and abs(levels[-1] - v_max) > endpoint_tol)):
                start_text = f"0 or v_min={v_min:g}" if mode == "filled" else f"v_min={v_min:g}"
                ending = "" if explicit else f" and end at v_max={v_max:g}"
                raise ConfigError(f"problem2.levels must start at {start_text}{ending}")
        else:
            levels = default_diamond_levels(v_min, cap, mode, allow_pure_diamond=explicit and self.allow_pure_diamond)
        p2["levels"] = levels

        output = self.raw["output"]
        if output.get("quantize_levels") is not None:
            output["quantize_levels"] = self._validated_levels(
                output["quantize_levels"], "output.quantize_levels", endpoint_tol)

    def _validated_levels(self, value, name: str, endpoint_tol: float) -> list[float]:
        if not isinstance(value, (list, tuple)):
            raise ConfigError(f"{name} must be a list of fractions")
        levels = [_finite_number(level, name) for level in value]
        if any(b <= a for a, b in zip(levels, levels[1:])):
            raise ConfigError(f"{name} must be strictly increasing")
        if endpoint_tol:
            # Old snapshots accepted slight rounding at their endpoints.
            low = -endpoint_tol if name == "problem2.levels" else 0.0
            valid = all(low <= level <= self.v_max + endpoint_tol for level in levels)
        else:
            valid = np.all(self.allowed_fractions(levels))
        if not valid:
            raise ConfigError(f"{name} must respect the local diamond bounds and pure diamond setting")
        return levels

    def _validate_materials(self) -> None:
        m = self.raw["materials"]
        if "composite_v_max" in self.opt:
            m.setdefault("porosity_reference_fraction", DEFAULT_POROSITY_REFERENCE_FRACTION)
        if "porosity_reference_fraction" in m:
            reference = _finite_number(m["porosity_reference_fraction"], "materials.porosity_reference_fraction")
            if not 0.0 < reference <= 1.0:
                raise ConfigError("materials.porosity_reference_fraction must be greater than 0 and at most 1")
            m["porosity_reference_fraction"] = reference
        if m.get("composite_model", "hj") not in ("hj", "particles", "dem", "sample", "lfa_table"):
            raise ConfigError("materials.composite_model must be hj, dem, sample or lfa_table")
        if m.get("sample_model", "hj") not in ("hj", "dem"):
            raise ConfigError("materials.sample_model must be hj or dem")
        if self.v_max == 1.0 and _finite_number(m["k_d"], "materials.k_d") <= 0:
            raise ConfigError("materials.k_d must be positive for pure diamond")
        mat = self.material  # builds and validates the model (raises ConfigError)
        for name in ("rho_Cu", "rho_d"):
            if not _finite_number(m[name], f"materials.{name}") > 0:
                raise ConfigError(f"materials.{name} must be > 0")
        T = np.linspace(self.T_ref - 50.0, self.T_ref + 250.0, 31)
        samples = [0.0, self.v_max]
        if self.allow_pure_diamond and self.composite_v_max > 0.0:
            samples.append(self.composite_v_max)
        for v in samples:
            heat_capacity = mat.rho_cp(np.full_like(T, v), T)
            if not np.all(np.isfinite(heat_capacity) & (heat_capacity > 0)):
                raise ConfigError("materials: heat capacity must stay positive between T_ref - 50 K and T_ref + 250 K")
            if mat.kappa_T_dependent:
                with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                    kappa = mat.kappa(np.full_like(T, v), T)
                if not np.all(np.isfinite(kappa) & (kappa > 0)):
                    raise ConfigError(f"materials: temperature-dependent conductivity must stay finite and positive at v={v:g}")

    def _validate_manufacturing(self) -> None:
        mf = self.raw["manufacturing"]
        size = mf.get("design_voxel_size_mm")
        if size is not None:
            is_vector = isinstance(size, (list, tuple))
            vals = size if is_vector else [size]
            if (is_vector and len(vals) != 3) or not all(
                    _finite_number(v, "manufacturing.design_voxel_size_mm") > 0 for v in vals):
                raise ConfigError("manufacturing.design_voxel_size_mm must be null, a positive number or [dx, dy, dz]")
        origin = mf.get("voxel_origin_mm")
        if origin is not None:
            if not isinstance(origin, (list, tuple)) or len(origin) != 3:
                raise ConfigError("manufacturing.voxel_origin_mm must be null or [x, y, z]")
            for value in origin:
                _finite_number(value, "manufacturing.voxel_origin_mm")
        min_size = mf.get("min_mesh_size_mm")
        if min_size is not None and _finite_number(min_size, "manufacturing.min_mesh_size_mm") <= 0:
            raise ConfigError("manufacturing.min_mesh_size_mm must be > 0")
        if mf.get("voxel_filter", "voxel") not in ("voxel", "none"):
            raise ConfigError("manufacturing.voxel_filter must be 'voxel' or 'none'")
        if mf.get("rve_policy", "warn") not in ("warn", "error", "off"):
            raise ConfigError("manufacturing.rve_policy must be warn, error or off")
        if not 0.0 <= float(mf.get("min_voxel_fill", 0.3)) < 1.0:
            raise ConfigError("manufacturing.min_voxel_fill must be in [0, 1)")
        if _finite_number(mf["min_rve_diameter_ratio"], "manufacturing.min_rve_diameter_ratio") < 0:
            raise ConfigError("manufacturing.min_rve_diameter_ratio must be >= 0")

    def _validate_analysis(self) -> None:
        a = self.raw["analysis"]
        if a["type"] not in ("steady", "transient"):
            raise ConfigError("analysis.type must be 'steady' or 'transient'")
        steps = a.get("time_steps")
        if steps is not None:
            if not isinstance(steps, (list, tuple)) or not steps:
                raise ConfigError("analysis.time_steps must contain step end times")
            t = [_finite_number(v, "analysis.time_steps") for v in steps]
            if t[0] <= 0 or any(y <= x for x, y in zip(t, t[1:])):
                raise ConfigError("analysis.time_steps must be positive and strictly increasing")
            end = t[-1]
        else:
            end = _finite_number(a["t_end"], "analysis.t_end")
            dt = _finite_number(a["dt"], "analysis.dt")
            if end <= 0 or dt <= 0 or not math.isfinite(end / dt):
                raise ConfigError("analysis.t_end and analysis.dt must be > 0 with a finite step count")
        window = _finite_number(a["ks_window_start"], "analysis.ks_window_start")
        if not 0 <= window <= end:
            raise ConfigError("analysis.ks_window_start must be between 0 and the final time")
        if a.get("initial_condition", "uniform") not in ("uniform", "steady"):
            raise ConfigError("analysis.initial_condition must be 'uniform' or 'steady'")
        if a["T_init"] is not None and _finite_number(a["T_init"], "analysis.T_init") <= 0:
            raise ConfigError("analysis.T_init must be > 0 K")
        if _finite_number(a["baseline_power_scale"], "analysis.baseline_power_scale") < 0:
            raise ConfigError("analysis.baseline_power_scale must be >= 0")
        if a["ks_time_scale"] is not None and _finite_number(a["ks_time_scale"], "analysis.ks_time_scale") <= 0:
            raise ConfigError("analysis.ks_time_scale must be > 0")
        samples = _finite_number(a["bound_samples"], "analysis.bound_samples")
        if not samples.is_integer() or samples < 2:
            raise ConfigError("analysis.bound_samples must be >= 2")
        w = self.raw["power"].get("waveform") or {}
        kind = w.get("type", "constant")
        if kind not in ("constant", "pulse", "periodic_pulse", "piecewise_linear"):
            raise ConfigError("power.waveform.type must be constant, pulse, periodic_pulse or piecewise_linear")
        if any(_finite_number(w.get(key, default), f"power.waveform.{key}") < 0
               for key, default in (("peak_scale", 1.0), ("base_scale", 0.0))):
            raise ConfigError("power.waveform scales must be >= 0")
        if kind in ("pulse", "periodic_pulse"):
            on = _finite_number(w["t_on"], "power.waveform.t_on")
            off = _finite_number(w["t_off"], "power.waveform.t_off")
            if not off > on >= 0:
                raise ConfigError("power.waveform needs 0 <= t_on < t_off")
            if kind == "periodic_pulse" and _finite_number(w["period"], "power.waveform.period") <= off - on:
                raise ConfigError("power.waveform.period must exceed the pulse length")
        if kind == "piecewise_linear":
            pts = w.get("points")
            if not pts or np.ndim(pts) != 2 or len(pts[0]) != 2:
                raise ConfigError("power.waveform.points must be [[t0, s0], [t1, s1], ...]")
            ts = [_finite_number(p[0], "power.waveform.points time") for p in pts]
            scales = [_finite_number(p[1], "power.waveform.points scale") for p in pts]
            if any(y <= x for x, y in zip(ts, ts[1:])) or min(scales) < 0:
                raise ConfigError("power.waveform.points need increasing times and non-negative scales")


def load_config(path: str | Path | None = None, overrides: dict | None = None, *, for_history: bool = False) -> Config:
    """Load an existing configuration or create a new one when neither input is supplied."""
    raw: dict = {}
    p = None
    if path is None and overrides is None and not for_history:
        optimization = new_case_optimization()
        raw = {"optimization": optimization, "output": {"quantize_levels": optimization["problem2"]["levels"].copy()}}
    if path is not None:
        p = Path(path).resolve()
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ConfigError("The case configuration must be a JSON object")
    merged = _deep_merge(DEFAULTS, raw)
    if overrides:
        merged = _deep_merge(merged, overrides)
    provided = [source.get("optimization") for source in (raw, overrides or {})]
    allow_legacy = for_history and not any(
        isinstance(opt, dict) and opt.keys() & {"v_min", "v_min_mode", "composite_v_max", "allow_pure_diamond"}
        for opt in provided)
    return Config(raw=merged, path=p, _legacy_history=allow_legacy)
