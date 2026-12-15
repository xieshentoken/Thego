"""Compile a bounded coolant model into OpenFOAM's 8-term polynomial package."""

from __future__ import annotations

import json
from functools import lru_cache

import numpy as np
from numpy.polynomial import Polynomial

from ..material_laws import Law, validate_value

FIELDS = {
    "rho": "density_kg_m3",
    "k": "k_W_mK",
    "cp": "cp_J_kgK",
    "mu": "viscosity_Pa_s",
}
FIT_LIMIT = 0.005


@lru_cache(maxsize=128)
def fit(key, serialized):
    law = Law.model_validate_json(serialized)
    law.check(key)
    if not law.bounds() or law.grid:
        raise ValueError(f"{key}: expected a temperature-only law.")
    lo, hi = law.bounds()
    x = np.unique(np.r_[np.linspace(lo, hi, 513), [t for t, _ in law.points]])
    y = np.array([law.at(float(t)) for t in x])
    for degree in range(1, 8):
        poly = Polynomial.fit(x, y, degree).convert()
        err = float(np.max(abs(poly(x) - y) / y))
        if not np.isfinite(err) or err > FIT_LIMIT:
            continue
        for root in poly.deriv().roots():
            if root.imag == 0 and lo < root.real < hi:
                validate_value(key, float(poly(root.real)))
        return tuple(float(c) for c in poly.coef), (lo, hi), err
    raise ValueError(
        f"{key}: polynomial error exceeds {FIT_LIMIT:.1%}. Narrow the range or explicitly freeze."
    )


def compile_coolant(laws, inlet):
    output = {}
    for key, law in laws.items():
        if key not in FIELDS:
            raise ValueError(f"Unknown liquid property {key}.")
        coeff, interval, error = fit(key, json.dumps(law, sort_keys=True))
        if not interval[0] <= inlet <= interval[1]:
            raise ValueError(f"{key}: inlet {inlet:g} K outside {interval}.")
        output[key] = {
            "coefficients": list(coeff),
            "range_K": list(interval),
            "error": error,
        }
    return output


def check_range(spec, t):
    for key, model in spec.get("coolant_models", {}).items():
        lo, hi = model["range_K"]
        if not np.all((np.asarray(t) >= lo) & (np.asarray(t) <= hi)):
            raise ValueError(
                f"Coolant {key}: {np.min(t):g}–{np.max(t):g} K outside {lo:g}–{hi:g} K."
            )


def property_at(spec, key, t):
    check_range(spec, t)
    field = spec.get("coolant_models", {}).get(key)
    return Polynomial(field["coefficients"])(t) if field else spec[FIELDS[key]]


def delta_h(spec, t, t0):
    check_range(spec, t)
    check_range(spec, t0)
    model = spec.get("coolant_models", {}).get("cp")
    if not model:
        return spec["cp_J_kgK"] * (t - t0)
    h = Polynomial(model["coefficients"]).integ()
    return h(t) - h(t0)


def thermo_text(spec):
    def coeff(key):
        c = spec["coolant_models"].get(key, {}).get("coefficients", [spec[FIELDS[key]]])
        return (
            "("
            + " ".join(format(n, ".17g") for n in list(c) + [0] * (8 - len(c)))
            + ")"
        )

    return f"""
thermoType {{ type heRhoThermo; mixture pureMixture; transport polynomial; thermo hPolynomial;
             equationOfState icoPolynomial; specie specie; energy sensibleEnthalpy; }}
mixture {{ specie {{ molWeight 62; }} equationOfState {{ rhoCoeffs<8> {coeff("rho")}; }}
           thermodynamics {{ CpCoeffs<8> {coeff("cp")}; Hf 0; Sf 0; }}
           transport {{ muCoeffs<8> {coeff("mu")}; kappaCoeffs<8> {coeff("k")}; }} }}
"""
