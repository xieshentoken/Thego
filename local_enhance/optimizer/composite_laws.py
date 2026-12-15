"""Constituent temperature functions and measured effective surfaces for STEP designs."""

from __future__ import annotations

import numpy as np
from numpy.polynomial import Polynomial
from numpy.polynomial.legendre import leggauss


def _segment(axis, x):
    if np.any((x < axis[0]) | (x > axis[-1])) or np.any(~np.isfinite(x)):
        raise ValueError(f"Material outside [{axis[0]:g}, {axis[-1]:g}].")
    i = np.clip(np.searchsorted(axis, x, side="right") - 1, 0, len(axis) - 2)
    dx = axis[i + 1] - axis[i]
    return i, (x - axis[i]) / dx, dx


class Surface:
    """Bilinear effective property with a separate, discrete pure-filler endpoint."""

    def __init__(self, binding, limit):
        self.fixed = binding.at_K
        points = {(t, v): y for t, v, y in binding.law.grid if v < 1}
        self.t = np.array(sorted({t for t, _ in points}))
        self.v = np.array(sorted({v for _, v in points}))
        if len(self.v) < 2 or self.v[0] != 0 or self.v[-1] < limit or len(self.t) < 2:
            raise ValueError(
                f"{binding.key}: cover two temperatures and fractions 0–{limit:g} without pure filler."
            )
        self.z = np.array([[points[t, v] for v in self.v] for t in self.t])

    def evaluate(self, v, t):
        t, v = np.broadcast_arrays(self.fixed if self.fixed is not None else t, v)
        i, u, dt = _segment(self.t, t)
        j, w, dv = _segment(self.v, v)
        a, b, c, d = (
            self.z[i, j],
            self.z[i, j + 1],
            self.z[i + 1, j],
            self.z[i + 1, j + 1],
        )
        low, high = a + (b - a) * w, c + (d - c) * w
        return (
            low + (high - low) * u,
            ((b - a) * (1 - u) + (d - c) * u) / dv,
            (high - low) / dt if self.fixed is None else np.zeros_like(t),
        )


def value_derivative(law, t):
    t = np.asarray(t, dtype=float)
    lo, hi = law.bounds()
    if np.any((t < lo) | (t > hi)) or not np.all(np.isfinite(t)):
        raise ValueError(f"Constituent temperature outside {lo:g}–{hi:g} K.")
    if law.points:
        x, y = np.asarray(law.points).T
        i, w, dx = _segment(x, t)
        return y[i] + (y[i + 1] - y[i]) * w, (y[i + 1] - y[i]) / dx
    if law.kind == "polynomial":
        p = Polynomial(law.coefficients)
        return p(t - law.reference_K), p.deriv()(t - law.reference_K)
    a, b = law.coefficients
    if law.kind == "power":
        val = a * (t / law.reference_K) ** b
        return val, b * val / t
    val = a * np.exp(b / t)
    return val, -b * val / t**2


class Components:
    def __init__(self, bindings, limit):
        self.laws = {
            k: b.law for k, b in bindings.items() if b.mode == "vary" and not b.law.grid
        }
        self.surfaces = {
            k: Surface(b, limit)
            for k, b in bindings.items()
            if k.startswith("effective_")
        }
        self.storage = any(
            k.startswith(("rho", "cp", "effective_rho", "effective_cp"))
            for k in self.laws.keys() | self.surfaces.keys()
        )
        self.knots = sorted(
            {
                p[0]
                for k, law in self.laws.items()
                if k.startswith(("rho", "cp"))
                for p in law.points
            }
            | {
                t
                for k, s in self.surfaces.items()
                if k != "effective_k" and s.fixed is None
                for t in s.t
            }
        )

    def phase(self, key, t, default):
        law = self.laws.get(key)
        return value_derivative(law, t)[0] if law else default

    def storage_fields(self, mat, v, t):
        v, t = np.broadcast_arrays(np.asarray(v, float), np.asarray(t, float))
        a = self.phase("rho_Cu", t, mat.rho_Cu)
        b = self.phase("rho_d", t, mat.rho_d)
        ma = a * self.phase("cp_Cu", t, mat.cp_Cu.cp(t))
        mb = b * self.phase("cp_d", t, mat.cp_d.cp(t))
        density = (1 - v) * a + v * b
        cap = (1 - v) * ma + v * mb
        f = 1 - mat.porosity(v)
        df = -mat.dporosity(v)
        rho, dr = f * density, f * (b - a) + df * density
        volumetric, dc = f * cap, f * (mb - ma) + df * cap
        if "effective_rho" in self.surfaces or "effective_cp" in self.surfaces:
            cp = volumetric / rho
            dcp = (dc - cp * dr) / rho
            for key in ("effective_rho", "effective_cp"):
                if key in self.surfaces:
                    y, dy, _ = self.surfaces[key].evaluate(np.where(v == 1, 0, v), t)
                    if key == "effective_rho":
                        rho, dr = np.where(v == 1, rho, y), dy
                    else:
                        cp, dcp = np.where(v == 1, cp, y), dy
            volumetric, dc = rho * cp, rho * dcp + dr * cp
        return rho, volumetric, np.where(v == 1, 0, dc)

    def integral(self, mat, v, t, index):
        # Split at all table knots before Gauss integration. Cubic products are exact.
        x, w = leggauss(6)
        t = np.asarray(t, float)
        lo, hi = np.minimum(t, mat.T_ref), np.maximum(t, mat.T_ref)
        self.storage_fields(mat, v, t)
        result = 0.0
        for end in [*self.knots, None]:
            upper = hi if end is None else np.clip(end, lo, hi)
            if np.any(upper > lo):
                half = (upper - lo) * 0.5
                result = result + half * sum(
                    weight * self.storage_fields(mat, v, lo + half * (point + 1))[index]
                    for point, weight in zip(x, w)
                )
            lo = upper
        return result * np.sign(t - mat.T_ref)
