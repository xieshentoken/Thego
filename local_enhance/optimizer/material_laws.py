"""Versioned material functions in K. Independent of the GUI and registry."""

from __future__ import annotations

import hashlib
import math
from typing import Literal

import numpy as np
from numpy.polynomial import Polynomial
from pydantic import Field, model_validator

from .correlations import TOLERANCE, evaluate
from .thermal_curves import EmpiricalPolynomial, Model, Number, Positive, Table

UNITS = {
    "plastic": "MPa",
    "k": "W/(m*K)",
    "rho": "kg/m^3",
    "cp": "J/(kg*K)",
    "mu": "Pa*s",
    "nu_kin": "m^2/s",
    "E": "GPa",
    "nu": "1",
    "cte": "ppm/K",
    "yield": "MPa",
    "strength": "MPa",
    "tensile": "MPa",
    "G": "GPa",
    "bulk": "GPa",
    "beta": "1/K",
    "psat": "Pa",
    "freezing": "K",
    "boiling": "K",
    "emissivity": "1",
    "kx": "W/(m*K)",
    "ky": "W/(m*K)",
    "kz": "W/(m*K)",
    "R_contact": "m^2*K/W",
    "thickness_mm": "mm",
    "d_um": "um",
    "R_dc": "m^2*K/W",
    "porosity_max": "1",
    "k_sample": "W/(m*K)",
    "v_sample": "1",
    "k_d": "W/(m*K)",
    "rho_d": "kg/m^3",
    "cp_d": "J/(kg*K)",
}
MECHANICAL = {"plastic", "E", "nu", "cte", "yield", "strength", "tensile", "G", "bulk"}
BASIC = {"k", "rho", "cp"}


def validate_value(key, x):
    valid = math.isfinite(x)
    if key == "nu":
        valid &= -1 < x < 0.5
    elif key in ("emissivity", "porosity_max", "v_sample"):
        valid &= 0 <= x <= 1 if key == "emissivity" else 0 <= x < 1
    elif key in ("R_contact", "R_dc"):
        valid &= x >= 0
    elif key not in ("cte", "beta"):
        valid &= x > 0
    if not valid:
        raise ValueError(f"{key} outside physical bounds: {x:g} {UNITS[key]}.")


class Law(Model):
    kind: Literal[
        "constant",
        "table",
        "polynomial",
        "power",
        "exponential",
        "grid",
        "hardening",
        "expression",
    ]
    hardening: list[tuple[Positive | None, Number | None, Number, Positive]] = Field(
        default_factory=list, max_length=1000
    )
    expression: str | None = Field(None, max_length=200)
    measured: list[tuple[Positive, Number]] = Field(
        default_factory=list, max_length=500
    )
    composite_max: float | None = Field(None, gt=0, lt=1, exclude_if=lambda v: v is None)
    only_fraction: float | None = Field(
        None, ge=0, le=1, exclude_if=lambda v: v is None
    )
    axis: Literal["fraction", "mass_fraction", "volume_fraction"] = "fraction"
    value: Number | None = None
    points: list[tuple[Positive, Number]] = Field(default_factory=list, max_length=500)
    grid: list[tuple[Positive, Number, Number]] = Field(
        default_factory=list, max_length=10000
    )
    coefficients: list[Number] = Field(default_factory=list, max_length=4)
    reference_K: Positive | None = None
    range_K: tuple[Positive, Positive] | None = None
    source: str = Field("", max_length=1000)
    derived_from: str | None = Field(
        None, pattern="^[0-9a-f]{64}$", exclude_if=lambda s: s is None
    )
    basis: Literal["instantaneous", "secant"] | None = None
    zero_K: Positive | None = None

    @model_validator(mode="after")
    def shape(self):
        present = {
            name
            for name in (
                "expression",
                "hardening",
                "value",
                "points",
                "grid",
                "coefficients",
                "range_K",
                "reference_K",
            )
            if getattr(self, name) not in (None, [])
        }
        if self.axis != "fraction" and not self.grid:
            raise ValueError("Concentration requires a grid.")
        if self.measured and self.kind != "polynomial":
            raise ValueError("Measured points must accompany a polynomial fit.")
        fields = {
            "expression": {"expression", "reference_K", "range_K"},
            "hardening": {"hardening"},
            "constant": {"value"},
            "table": {"points"},
            "grid": {"grid"},
            "exponential": {"coefficients", "range_K"},
        }
        required = fields.get(self.kind, {"coefficients", "reference_K", "range_K"})
        if present != required:
            raise ValueError(f"{self.kind} requires only {sorted(required)}.")
        if self.hardening:
            prev = {}
            for t, v, strain, stress in self.hardening:
                last = prev.get((t, v))
                if (
                    v is not None
                    and not 0 <= v <= 1
                    or last is None
                    and strain != 0
                    or last
                    and (strain <= last[0] or stress < last[1])
                ):
                    raise ValueError("Invalid hardening sequence.")
                prev[t, v] = strain, stress
        if self.points:
            t = [p[0] for p in self.points]
            if len(t) < 2 or t != sorted(set(t)):
                raise ValueError("Use at least two strictly increasing temperatures.")
        if self.grid:
            t, v, _ = zip(*self.grid)
            if (
                len(set(zip(t, v))) != len(self.grid)
                or len(set(t)) * len(set(v)) != len(t)
                or min(v) < 0
                or max(v) > 1
            ):
                raise ValueError("Complete the unique T × fraction grid within [0,1].")
        if self.range_K:
            lo, hi = self.range_K
            if lo >= hi or self.reference_K and not lo <= self.reference_K <= hi:
                raise ValueError("Invalid temperature interval or reference.")
            if self.kind in ("power", "exponential") and len(self.coefficients) != 2:
                raise ValueError("Supply exactly a0 and a1.")
        return self

    def bounds(self):
        if self.points:
            return self.points[0][0], self.points[-1][0]
        if self.grid:
            return min(p[0] for p in self.grid), max(p[0] for p in self.grid)
        return self.range_K

    def check(self, key):
        if key not in UNITS:
            raise ValueError(f"Unknown material property {key}.")
        if self.composite_max is not None:
            fractions = {v for _, v, _ in self.grid}
            if (key not in {"E", "nu", "cte"} or self.axis != "fraction"
                    or not {0., self.composite_max, 1.} <= fractions
                    or any(self.composite_max < v < 1 for v in fractions)):
                raise ValueError("Keep the composite grid separate from the pure insert.")
        if self.only_fraction is not None and (
            key not in {"E", "nu", "cte"} or self.grid
        ):
            raise ValueError(
                "Single-fraction limits require a mechanical property without a grid."
            )
        if self.derived_from and key != "mu":
            raise ValueError(
                "Only dynamic viscosity can reference a density conversion."
            )
        if self.hardening or key == "plastic":
            if key != "plastic" or not self.hardening:
                raise ValueError("Use plasticity.csv for hardening.")
            return
        if self.basis and key != "cte" or self.zero_K and self.basis != "secant":
            raise ValueError("Review CTE definition and reference.")
        if self.kind == "constant":
            validate_value(key, self.value)
        elif self.points or self.grid:
            for p in self.points or self.grid:
                validate_value(key, p[-1])
        else:
            temps = list(self.range_K)
            if self.kind == "expression":
                temps.extend(np.linspace(*self.range_K, 513))
            if self.kind == "polynomial":
                for r in Polynomial(self.coefficients).deriv().roots():
                    if r.imag == 0 and temps[0] < self.reference_K + r.real < temps[1]:
                        temps.append(self.reference_K + r.real)
            for t in temps:
                validate_value(key, self.at(t))
            if self.measured:
                scale = max(abs(y) for _, y in self.measured)
                for t, y in self.measured:
                    validate_value(key, y)
                    if abs(self.at(t) - y) > TOLERANCE * max(
                        abs(y), scale * 1.0e-9, 1.0e-12
                    ):
                        raise ValueError("Fit error exceeds tolerance.")

    def at(self, t, fraction=None):
        if self.kind == "constant":
            return self.value
        lo, hi = self.bounds()
        if not lo <= t <= hi:
            raise ValueError(f"{t:g} K outside {lo:g}–{hi:g} K.")
        if self.grid:
            if (self.composite_max is not None and fraction is not None
                    and self.composite_max < fraction < 1):
                raise ValueError("Outside composite range. Pure inserts require exactly 100%.")
            vs = sorted({p[1] for p in self.grid})
            if fraction is None or not vs[0] <= fraction <= vs[-1]:
                raise ValueError(f"Fraction outside grid {vs[0]:g}–{vs[-1]:g}.")
            groups = {v: [] for v in vs}
            for x, v, y in self.grid:
                groups[v].append((x, y))
            return float(
                np.interp(
                    fraction, vs, [np.interp(t, *zip(*sorted(groups[v]))) for v in vs]
                )
            )
        if self.points:
            return float(np.interp(t, *zip(*self.points)))
        if self.kind == "expression":
            return evaluate(self.expression, t, self.reference_K)
        a = self.coefficients
        try:
            if self.kind == "power":
                y = a[0] * (t / self.reference_K) ** a[1]
            elif self.kind == "exponential":
                y = a[0] * math.exp(a[1] / t)
            else:
                y = float(np.polynomial.polynomial.polyval(t - self.reference_K, a))
        except ArithmeticError as exc:
            raise ValueError(f"Invalid correlation at {t:g} K.") from exc
        if not math.isfinite(y):
            raise ValueError(f"Nonfinite correlation at {t:g} K.")
        return y

    def at_concentration(self, c):
        if not self.grid or self.axis == "fraction" or c is None:
            raise ValueError(
                "Choose a concentration within the supplied mass or volume grid."
            )
        temps = sorted({t for t, _, _ in self.grid})
        return Law(
            kind="table",
            points=[(t, self.at(t, c)) for t in temps],
            source=f"{self.axis}={c:g} · {self.source}"[:1000],
        )

    def thermal_curve(self):
        if self.points:
            return Table(kind="table", points=self.points)
        if self.kind == "polynomial":
            return EmpiricalPolynomial(
                kind="polynomial",
                reference_K=self.reference_K,
                range_K=self.range_K,
                coefficients=self.coefficients,
            )
        if self.kind in ("power", "exponential", "expression"):
            for n in (17, 33, 65, 129, 257, 500):
                ts = np.linspace(*self.range_K, n)
                ys = [self.at(t) for t in ts]
                tests = np.linspace(*self.range_K, 4 * (n - 1) + 1)
                values = np.asarray([self.at(t) for t in tests])
                if (
                    np.all(values > 0)
                    and np.max(abs(np.interp(tests, ts, ys) - values) / values)
                    <= TOLERANCE
                ):
                    return Table(kind="table", points=list(zip(ts, ys)))
        raise ValueError(
            "Cannot represent this law within 0.5% sampled error. Use a table or explicitly freeze."
        )


def viscosity_inputs(rho, nu_kin):
    if not rho or not nu_kin:
        raise ValueError(
            "Keep both density and kinematic viscosity or remove derived mu."
        )
    inputs = [law.model_dump_json(exclude_defaults=True) for law in (rho, nu_kin)]
    return hashlib.sha256("\n".join(inputs).encode()).hexdigest()


def dynamic_viscosity(rho: Law, nu_kin: Law):
    """Sample a product on the shared temperature domain and keep source identities."""
    rho.check("rho")
    nu_kin.check("nu_kin")
    pair = (rho, nu_kin)
    if any(law.grid for law in pair):
        raise ValueError(
            "Supply both properties at one concentration before conversion."
        )
    source = {"derived_from": viscosity_inputs(*pair), "source": "mu = rho × nu_kin"}
    domains = [law.bounds() for law in pair if law.bounds()]
    if not domains:
        result = Law(kind="constant", value=rho.value * nu_kin.value, **source)
        result.check("mu")
        return result, 0.0
    lo, hi = max(d[0] for d in domains), min(d[1] for d in domains)
    if lo >= hi:
        raise ValueError(
            "Density and kinematic viscosity have no shared temperature interval."
        )
    knots = {lo, hi} | {t for law in pair for t, _ in law.points if lo < t < hi}

    def value(t):
        mu = rho.at(t) * nu_kin.at(t)
        validate_value("mu", mu)
        return mu

    while len(knots) <= 500:
        xs = sorted(knots)
        ys = [value(x) for x in xs]
        ts = np.unique(
            np.r_[np.linspace(lo, hi, 513), np.linspace(xs[:-1], xs[1:], 5).ravel()]
        )
        exact = np.array([value(t) for t in ts])
        relative = np.abs(np.interp(ts, xs, ys) - exact) / exact
        error = float(relative.max())
        if error <= TOLERANCE:
            return Law(kind="table", points=list(zip(xs, ys)), **source), error
        bad = np.searchsorted(xs, ts[relative > TOLERANCE])
        mids = {(xs[i - 1] + xs[i]) / 2 for i in bad}
        if mids <= knots:
            break
        knots.update(mids)
    raise ValueError(
        "Product exceeds the 500 point or sampled error limit. Supply a mu table."
    )


class Binding(Model):
    """One applied property. No registry access required to replay it."""

    mode: Literal["constant", "freeze", "vary"]
    key: str
    profile_id: str = Field(pattern="^[0-9a-f]{32}$")
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    role: str
    model_hash: str | None = Field(None, pattern="^[0-9a-f]{64}$")
    label: str = Field(max_length=160)
    law: Law
    at_K: Positive | None = None

    @model_validator(mode="after")
    def valid(self):
        self.law.check(self.key)
        if self.law.axis != "fraction":
            raise ValueError("Resolve the coolant concentration before saving.")
        if self.key == "plastic":
            if self.at_K is not None or self.mode != (
                "vary"
                if any(p[0] is not None for p in self.law.hardening)
                else "constant"
            ):
                raise ValueError("Select the full plastic hardening data.")
            return self
        if (self.mode == "constant") != (self.law.kind == "constant"):
            raise ValueError("Choose a compatible mode for the source.")
        if (self.mode == "freeze") != (self.at_K is not None):
            raise ValueError("Only frozen properties require an explicit temperature.")
        if self.at_K is not None:
            lo, hi = self.law.bounds()
            if not lo <= self.at_K <= hi:
                raise ValueError(f"{self.key} outside {lo:g}–{hi:g} K.")
        return self

    def at(self, t, fraction=None):
        return self.law.at(self.at_K if self.mode == "freeze" else t, fraction)


def target_field(key, role, location="body"):
    if key in BASIC and role == "heatsink":
        return key + ("_d" if location == "filler" else "_Cu")
    return "viscosity_Pa_s" if key == "mu" else key


def check_target(part, field, binding):
    key = binding.key
    role = part.role
    if key in MECHANICAL:
        if (
            role not in ("chip", "fixed", "tim1", "heatsink")
            or role != binding.role
            or field != key
        ):
            raise ValueError("Mechanical properties require a matching STEP solid.")
        if key not in {"E", "nu", "cte", "strength", "plastic"}:
            raise ValueError(
                f"{key} is stored for reference. Supply E, nu, CTE or a hardening table."
            )
        if role != "heatsink" and binding.law.composite_max is not None:
            raise ValueError("Use this composite model on a design solid.")
        if role != "heatsink" and binding.law.only_fraction not in {None, 0}:
            raise ValueError("This mechanical card does not cover zero filler content.")
        if key == "strength" and (binding.mode == "vary" or binding.law.grid):
            raise ValueError("Use a fixed diagnostic strength.")
        if key == "cte" and (
            not binding.law.basis
            or binding.law.basis == "secant"
            and not binding.law.zero_K
        ):
            raise ValueError("Specify CTE definition and reference before assignment.")
        return None
    allowed = BASIC | {"emissivity"}
    if role == "fluid":
        allowed = BASIC | {"mu"}
    elif role == "heatsink":
        allowed |= {
            "k_d",
            "rho_d",
            "cp_d",
            "d_um",
            "R_dc",
            "porosity_max",
            "k_sample",
            "v_sample",
        }
    elif role in ("chip", "tim1", "fixed"):
        allowed |= {"kx", "ky", "kz"}
        if role == "tim1":
            allowed |= {"R_contact", "thickness_mm"}
    else:
        raise ValueError("Assign a role first.")
    if (
        role == binding.role == "heatsink"
        and key in BASIC
        and binding.law.grid
        and field == "effective_" + key
    ):
        if part.composite_model not in ("particles", "dem"):
            raise ValueError(
                "Remove the previous measured calibration before assigning a grid."
            )
        return None
    if (
        key not in allowed
        or role != binding.role
        or field not in {target_field(key, role, loc) for loc in ("body", "filler")}
    ):
        raise ValueError(f"{field} cannot be applied to {role}.")
    if binding.law.grid:
        raise ValueError("This target cannot consume a fraction grid.")
    if binding.mode == "vary":
        if role == "fluid":
            return None
        if role == "heatsink" and field in {
            "k_Cu",
            "k_d",
            "rho_Cu",
            "rho_d",
            "cp_Cu",
            "cp_d",
        }:
            if binding.law.kind == "expression":
                raise ValueError(
                    "Use a tabulated constituent law for composite expressions."
                )
            if field in {"k_Cu", "k_d"} and part.composite_model not in (
                "particles",
                "dem",
            ):
                raise ValueError(
                    "Temperature-dependent constituents require HJ or DEM."
                )
            return None
        if role not in {"chip", "fixed", "tim1"} or key not in BASIC:
            raise ValueError(
                f"{role} cannot yet use {key}(T). Choose a fixed temperature."
            )
        return binding.law.thermal_curve()
    return None


def validate_bindings(part, reference, model_hash=None):
    for field, binding in part.bindings.items():
        if binding.model_hash and model_hash and binding.model_hash != model_hash:
            raise ValueError("STEP model changed. Review material assignments.")
        curve = check_target(part, field, binding)
        if binding.key in MECHANICAL:
            continue
        if field.startswith("effective_"):
            binding.at(reference, 0)
            continue
        if field not in part.material or not math.isclose(
            part.material[field],
            curve.at(reference) if curve else binding.at(reference),
        ):
            raise ValueError(f"Review edited {field} value or remove its assignment.")
        if curve != part.curves.get(field):
            raise ValueError(f"Review {field} temperature mode.")
