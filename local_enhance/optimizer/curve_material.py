"""Non-design STEP solid with bounded thermal properties and exact volumetric enthalpy."""
import numpy as np
from numpy.polynomial import Polynomial
from scipy.interpolate import PPoly

from .materials import FixedMaterial
from .thermal_curves import Constant, Table


def _span(curve):
    if isinstance(curve, Table):
        return curve.points[0][0], curve.points[-1][0]
    return curve.range_K


def _piece(curve, start):
    if isinstance(curve, Constant):
        return Polynomial([curve.value])
    if isinstance(curve, Table):
        x, y = np.asarray(curve.points).T
        i = np.searchsorted(x, start, side="right") - 1
        return Polynomial([np.interp(start, x, y), (y[i+1]-y[i])/(x[i+1]-x[i])])
    return Polynomial(curve.coefficients)(Polynomial([start-curve.reference_K, 1.0]))


class CurveMaterial(FixedMaterial):
    def __init__(self, values, curves, reference, tag):
        super().__init__(values["k"], values["rho"], values["cp"], reference)
        self.tag = tag
        self.reference = reference
        self.resistance = values.get("R_contact", 0)
        if self.resistance:
            self.resistance /= values["thickness_mm"] * 0.001
        curves = {key: curves.get(key) or Constant(kind="constant", value=values[key])
                  for key in ("k", "rho", "cp")}
        spans = [_span(c) for c in curves.values() if not isinstance(c, Constant)]
        lo, hi = max(a for a, _ in spans), min(b for _, b in spans)
        if not lo <= reference <= hi or lo == hi:
            raise ValueError(f"Solid {tag}: no common curve range around the reference temperature.")
        knots = sorted({lo, hi} | {x for c in curves.values() if isinstance(c, Table)
                                  for x, _ in c.points if lo < x < hi})
        self.bounds = lo, hi
        pieces = {key: [_piece(c, x) for x in knots[:-1]] for key, c in curves.items()}
        # Product of two cubics has degree at most six. Integrate each piece with
        # continuity at every table knot, including knots unique to just one table.
        def spline(polys):
            coefficients = np.stack([np.pad(p.coef, (0, 7-len(p.coef))) for p in polys])
            return PPoly(coefficients.T[::-1], knots, extrapolate=False)

        self.conductivity = spline(pieces["k"])
        self.density = spline(pieces["rho"])
        self.capacity = spline([a*b for a, b in zip(pieces["rho"], pieces["cp"])])
        self.integral = self.capacity.antiderivative()
        self.h0 = self.integral(reference)

    def checked(self, temperature):
        lo, hi = self.bounds
        if not np.all((temperature >= lo) & (temperature <= hi)):
            raise ValueError(f"Solid {self.tag}: temperature outside material range {lo:g}–{hi:g} K.")
        return temperature

    def conductivity_at(self, temperature):
        k = self.conductivity(self.checked(temperature))
        denom = 1 + self.resistance*k
        return k/denom, self.conductivity(temperature, nu=1)/denom**2

    def rho_cp(self, T=None):
        return self.capacity(self.checked(self.reference if T is None else T))

    def enthalpy(self, T):
        return self.integral(self.checked(T)) - self.h0
