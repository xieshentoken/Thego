"""Bounded isotropic solid properties for standalone OpenFOAM studies."""
import json

import numpy as np

from .coolant import fit
from ..material_laws import MECHANICAL


def compile_solid(body, part, temperature, standalone):
    laws = {k: v for k, v in part.get("curves", {}).items() if v["kind"] != "constant"}
    for binding in part.get("bindings", {}).values():
        if binding["key"] not in MECHANICAL and (binding["mode"] == "vary" or binding["law"].get("grid")):
            laws[binding["key"]] = binding["law"]
    if not laws:
        return {}
    if (not standalone or part["role"] == "heatsink" or set(laws) - {"k", "rho", "cp"}):
        raise ValueError(f"{body}: use scalar inputs or standalone CFD with an isotropic fixed, TIM or chip role.")
    result = {}
    for key, law in laws.items():
        try:
            coefficients, bounds, error = fit(key, json.dumps(law, sort_keys=True))
        except ValueError as exc:
            raise ValueError(f"{body} · {key}: {exc}") from exc
        result[key] = dict(coefficients=list(coefficients), range_K=list(bounds), error=error)
    check_temperature(body, result, [temperature])
    return result


def check_temperature(name, models, temperatures):
    if not len(temperatures):
        raise ValueError(f"{name}: missing temperature samples for property audit.")
    low, high = np.min(temperatures), np.max(temperatures)
    for key, model in models.items():
        lo, hi = model["range_K"]
        if not lo <= low <= high <= hi:
            raise ValueError(f"{name} · {key}: {low:g}–{high:g} K outside {lo:g}–{hi:g} K.")


def solid_thermo(material, models):
    def coeff(key):
        base = material["k"][0] if key == "k" else material[key]
        values = models.get(key, {}).get("coefficients", [base])
        return "(" + " ".join(format(x, ".17g") for x in [*values, *([0]*(8-len(values)))]) + ")"
    return f"""
thermoType {{ type heSolidThermo; mixture pureMixture; transport polynomial; thermo hPolynomial;
             equationOfState icoPolynomial; specie specie; energy sensibleEnthalpy; }}
mixture {{ specie {{ molWeight 50; }} equationOfState {{ rhoCoeffs<8> {coeff("rho")}; }}
           thermodynamics {{ CpCoeffs<8> {coeff("cp")}; Hf 0; Sf 0; }}
           transport {{ kappaCoeffs<8> {coeff("k")}; }} }}
"""
