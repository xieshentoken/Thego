"""Composite material models for Diamond/Cu metal-matrix composites (v0.04).

Conductivity models (``materials.composite_model``)
    ``"hj"`` (alias ``"particles"``)  Hasselman-Johnson with interfacial resistance
    ``"dem"``                         differential effective medium (Bruggeman), implicit
    ``"sample"``                      one measured composite point -> equivalent k_d,eff
                                      under HJ or DEM (``sample_model``)
    ``"lfa_table"``                   measured (v_d, kappa) points, monotone PCHIP spline

All models share one interface: ``kappa(v, T)``, ``dkappa(v, T)`` (d/dv),
``dkappa_dT(v, T)``, ``rho(v)``, ``rho_cp(v, T)`` (volumetric heat capacity C),
``drho_cp(v, T)``, ``enthalpy(v, T)`` (H = integral of C dT from T_ref),
``denthalpy_dv(v, T)``, ``cp(v, T)``, ``cte(v)``, ``check()``, ``ratio(v)``.

Porosity  phi(v) = phi_max (v / porosity_reference_fraction)^p  reduces conductivity with the
Maxwell-Eucken insulating-pore factor (1 - phi)/(1 + phi/2) and scales density
and heat capacity by (1 - phi).

At exactly v = 1 the cell is dense diamond. This is a separate recipe, so
fraction sensitivities are zero there. Temperature derivatives remain physical.

Temperature dependence (v0.04)  k_d(T) = k_d0 (T_ref/T)^n_d,
k_Cu(T) = k_Cu0 [1 + beta_Cu (T - T_ref)], c_p(T) = polynomial in (T - T_ref).
With the defaults (n_d = 0, beta_Cu = 0, constant c_p) every property is
temperature independent and the solvers stay linear (except radiation).

All quantities are SI: W/(m K), m, m^2 K/W, kg/m^3, J/(kg K), 1/K.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np

from .composite_laws import value_derivative

DEFAULT_DIAMOND_K = 1800.0
DEFAULT_POROSITY_REFERENCE_FRACTION = 0.8


def legacy_composite_limit(v_min: float, v_max: float) -> float:
    """Before the separate pure-diamond switch, v_max=1 allowed the full left branch."""
    if v_min == 1.0:
        return 0.0
    return math.nextafter(1.0, 0.0) if v_max == 1.0 else v_max


class MaterialPrecheckError(ValueError):
    """Raised when the diamond/Cu material combination cannot improve conductivity."""


# ---------------------------------------------------------------------------- helpers
def kd_effective(k_d: float, d: float, R_dc: float) -> float:
    """Effective conductivity of a single coated diamond particle: k_d / (1 + 2 k_d R_dc / d)."""
    if d <= 0.0:
        raise ValueError(f"particle diameter must be > 0, got {d}")
    if k_d <= 0.0:
        raise ValueError(f"diamond conductivity must be > 0, got {k_d}")
    if R_dc < 0.0:
        raise ValueError(f"interfacial resistance must be >= 0, got {R_dc}")
    return k_d / (1.0 + 2.0 * k_d * R_dc / d)


def critical_diameter(k_d: float, k_cu: float, R_dc: float) -> float:
    """Particle diameter above which diamond raises the composite conductivity (inf if k_d <= k_Cu)."""
    if k_d <= k_cu:
        return float("inf")
    return 2.0 * k_d * k_cu * R_dc / (k_d - k_cu)


def tim_effective_conductivity(thickness: float, k_tim: float, R_contact: float) -> float:
    """Fold TIM1 bulk + contact resistance into one cellZone conductivity: t / (t/k + R_c)."""
    if thickness <= 0.0 or k_tim <= 0.0 or R_contact < 0.0:
        raise ValueError("TIM1 thickness/conductivity must be > 0 and R_contact >= 0")
    return thickness / (thickness / k_tim + R_contact)


def _poly(coeffs) -> tuple[float, ...]:
    if coeffs is None:
        return (0.0,)
    if np.ndim(coeffs) == 0:
        return (float(coeffs),)
    c = tuple(float(v) for v in coeffs)
    if not c:
        raise ValueError("heat-capacity polynomial needs at least one coefficient")
    return c


class HeatCapacity:
    """Specific heat c_p(T) = sum_k c_k (T - T_ref)^k and its integral h(T) = int_{T_ref}^T c_p."""

    def __init__(self, coeffs, T_ref: float):
        self.c = _poly(coeffs)
        self.T_ref = float(T_ref)

    @property
    def constant(self) -> bool:
        return all(v == 0.0 for v in self.c[1:])

    def cp(self, T):
        x = np.asarray(T, dtype=float) - self.T_ref
        return sum(ck * x**k for k, ck in enumerate(self.c))

    def h(self, T):
        x = np.asarray(T, dtype=float) - self.T_ref
        return sum(ck * x ** (k + 1) / (k + 1) for k, ck in enumerate(self.c))


class FixedMaterial:
    """Non-design solid (chip, TIM1, fixed part): constant k, density and c_p(T)."""

    def __init__(self, k: float, rho: float = 0.0, cp=0.0, T_ref: float = 298.15, cte_ppm: float = 0.0):
        self.k, self.rho_value = float(k), float(rho)
        self.heat = HeatCapacity(cp, T_ref)
        self.cte = float(cte_ppm) * 1e-6

    def rho_cp(self, T=None):
        T = self.heat.T_ref if T is None else T
        return self.rho_value * self.heat.cp(T)

    def enthalpy(self, T):
        return self.rho_value * self.heat.h(T)


def _porosity_factor(phi):
    return (1.0 - phi) / (1.0 + 0.5 * phi)


# ---------------------------------------------------------------------------- base class
class CompositeMaterial:
    """Shared porosity / density / heat-capacity / CTE / temperature logic.

    Subclasses provide ``_k0(v, kc, kde) -> (k0, dk0_dv, dk0_dkc, dk0_dkde)``.
    """

    model = "base"

    def __init__(self, k_cu: float, *, k_d: float = DEFAULT_DIAMOND_K, v_min: float = 0.0,
                 v_max: float = 0.7, composite_v_max: float | None = None, porosity_max: float = 0.0,
                 porosity_reference_fraction: float | None = None, porosity_exponent: float = 2.0,
                 rho_Cu: float = 8960.0, rho_d: float = 3510.0,
                 cp_Cu=385.0, cp_d=510.0, cte_Cu_ppm: float = 16.5, cte_d_ppm: float = 1.1,
                 K_Cu_GPa: float | None = 140.0, K_d_GPa: float | None = 443.0, T_ref: float = 298.15,
                 kd_T_exponent: float = 0.0, kCu_T_coeff: float = 0.0):
        self.components = None
        self.k_cu = float(k_cu)
        self.k_d = float(k_d)
        self.v_min = float(v_min)
        self.v_max = float(v_max)
        self.composite_v_max = (legacy_composite_limit(self.v_min, self.v_max) if composite_v_max is None
                                else float(composite_v_max))
        if composite_v_max is not None and not 0 <= self.composite_v_max < 1:
            raise ValueError("composite_v_max must be at least 0 and below 1")
        if porosity_reference_fraction is None:
            # Legacy fits used the original v_max exactly, including 1.0.
            self.porosity_reference_fraction = (self.v_max if composite_v_max is None
                                                else DEFAULT_POROSITY_REFERENCE_FRACTION)
        else:
            self.porosity_reference_fraction = float(porosity_reference_fraction)
            if not 0.0 < self.porosity_reference_fraction <= 1.0:
                raise ValueError("porosity_reference_fraction must be greater than 0 and at most 1")
        if self.v_max == 1.0 and not 0.0 < self.k_d < math.inf:
            raise ValueError("intrinsic diamond conductivity k_d must be finite and positive")
        self.porosity_max, self.porosity_exponent = float(porosity_max), float(porosity_exponent)
        self.rho_Cu, self.rho_d = float(rho_Cu), float(rho_d)
        self.T_ref = float(T_ref)
        self.cp_Cu, self.cp_d = HeatCapacity(cp_Cu, T_ref), HeatCapacity(cp_d, T_ref)
        self.cte_Cu, self.cte_d = float(cte_Cu_ppm) * 1e-6, float(cte_d_ppm) * 1e-6
        self.K_Cu = None if K_Cu_GPa is None else float(K_Cu_GPa) * 1e9
        self.K_d = None if K_d_GPa is None else float(K_d_GPa) * 1e9
        self.n_d, self.beta_cu = float(kd_T_exponent), float(kCu_T_coeff)
        if self.v_max == 1.0 and not (math.isfinite(self.cte_d) and math.isfinite(self.n_d)):
            raise ValueError("cte_d_ppm and kd_T_exponent must be finite for pure diamond")
        if not 0.0 <= self.porosity_max < 1.0:
            raise ValueError("porosity_max must be in [0, 1)")
        if self.porosity_exponent < 1.0:
            raise ValueError("porosity_exponent must be >= 1 (smooth at v_d = 0)")
        if self.porosity_max > 0.0:
            with np.errstate(over="ignore", invalid="ignore"):
                if not float(self.porosity(self.composite_v_max)) < 1.0:
                    raise ValueError("Porosity must stay below 1 throughout the composite range. "
                                     "Check porosity_max and porosity_reference_fraction.")

    # ---------------------------------------------------------- temperature dependence
    @property
    def kappa_T_dependent(self) -> bool:
        return self.n_d != 0.0 or self.beta_cu != 0.0 or bool(self.components and (
            {"k_Cu","k_d"} & self.components.laws.keys() or "effective_k" in self.components.surfaces))

    @property
    def cp_T_dependent(self) -> bool:
        return bool(self.components and self.components.storage) or not (self.cp_Cu.constant and self.cp_d.constant)

    def _kc(self, T):
        """Matrix conductivity and d/dT."""
        T = np.asarray(T, dtype=float)
        if self.components and "k_Cu" in self.components.laws:
            return value_derivative(self.components.laws["k_Cu"],T)
        return self.k_cu * (1.0 + self.beta_cu * (T - self.T_ref)), self.k_cu * self.beta_cu * np.ones_like(T)

    def _kde_ref(self) -> float:
        raise NotImplementedError

    def _diamond_conductivity(self, k0, T):
        """Apply the temperature law to an intrinsic or coated reference value."""
        T = np.asarray(T, dtype=float)
        if self.components and "k_d" in self.components.laws:
            return value_derivative(self.components.laws["k_d"],T)
        if self.n_d == 0.0:
            return k0 * np.ones_like(T), np.zeros_like(T)
        k = k0 * (self.T_ref / T) ** self.n_d
        return k, -self.n_d * k / T

    def _kde(self, T):
        if self.components and "k_d" in self.components.laws:
            k,dk=self._diamond_conductivity(self.k_d,T)
            denom=1+2*k*self.R_dc/self.d
            return k/denom,dk/denom**2
        return self._diamond_conductivity(self._kde_ref(), T)

    def _k0(self, v, kc, kde):
        raise NotImplementedError

    # ---------------------------------------------------------- porosity
    def porosity(self, v):
        v = np.asarray(v, dtype=float)
        if self.porosity_max == 0.0 or self.porosity_reference_fraction == 0.0:
            return np.zeros_like(v)
        fraction = np.where(v == 1.0, 0.0, v)
        return self.porosity_max * np.clip(fraction / self.porosity_reference_fraction, 0.0, None) ** self.porosity_exponent

    def dporosity(self, v):
        v = np.asarray(v, dtype=float)
        if self.porosity_max == 0.0 or self.porosity_reference_fraction == 0.0:
            return np.zeros_like(v)
        p = self.porosity_exponent
        reference = self.porosity_reference_fraction
        fraction = np.where(v == 1.0, 0.0, v)
        derivative = p * self.porosity_max / reference * np.clip(fraction / reference, 0.0, None) ** (p - 1.0)
        return np.where(v == 1.0, 0.0, derivative)

    # ---------------------------------------------------------- conductivity
    def _composite_parts(self, v, T):
        if self.components and "effective_k" in self.components.surfaces:
            if np.any(v>self.composite_v_max+1.e-12):
                raise ValueError("Fraction outside the design interval.")
            return self.components.surfaces["effective_k"].evaluate(v,T)
        kc, dkc = self._kc(T)
        kde, dkde = self._kde(T)
        k0, dk0_dv, dk0_dkc, dk0_dkde = self._k0(v, kc, kde)
        phi, dphi = self.porosity(v), self.dporosity(v)
        f = _porosity_factor(phi)
        df_dphi = -1.5 / (1.0 + 0.5 * phi) ** 2
        return k0 * f, dk0_dv * f + k0 * df_dphi * dphi, (dk0_dkc * dkc + dk0_dkde * dkde) * f

    def _parts(self, v, T):
        v, T = np.broadcast_arrays(np.asarray(v, dtype=float), np.asarray(self.T_ref if T is None else T, dtype=float))
        pure = v == 1.0
        if not np.any(pure):
            return self._composite_parts(v, T)
        k, dv, dT = np.empty_like(v), np.zeros_like(v), np.empty_like(v)
        k[pure], dT[pure] = self._diamond_conductivity(self.k_d, T[pure])
        composite = ~pure
        if np.any(composite):
            k[composite], dv[composite], dT[composite] = self._composite_parts(v[composite], T[composite])
        return k, dv, dT

    def kappa(self, vd, T=None):
        return self._parts(vd, T)[0]

    def dkappa(self, vd, T=None):
        """Composite derivative at T, or zero for a discrete pure-diamond cell."""
        return self._parts(vd, T)[1]

    def dkappa_dT(self, vd, T=None):
        return self._parts(vd, T)[2]

    # ---------------------------------------------------------- density & heat capacity
    def rho(self, vd, T=None):
        if self.components and self.components.storage:
            return self.components.storage_fields(self,vd,self.T_ref if T is None else T)[0]
        v = np.asarray(vd, dtype=float)
        return (1.0 - self.porosity(v)) * ((1.0 - v) * self.rho_Cu + v * self.rho_d)

    def _mix(self, v, a_cu, a_d):
        return (1.0 - v) * self.rho_Cu * a_cu + v * self.rho_d * a_d

    def rho_cp(self, vd, T=None):
        """Volumetric heat capacity C = (rho c_p)_eff (J/(m^3 K))."""
        v = np.asarray(vd, dtype=float)
        T = self.T_ref if T is None else T
        if self.components and self.components.storage:
            return self.components.storage_fields(self,v,T)[1]
        return (1.0 - self.porosity(v)) * self._mix(v, self.cp_Cu.cp(T), self.cp_d.cp(T))

    def drho_cp(self, vd, T=None):
        """d C / d v_d."""
        v = np.asarray(vd, dtype=float)
        T = self.T_ref if T is None else T
        if self.components and self.components.storage:
            return self.components.storage_fields(self,v,T)[2]
        a, b = self.cp_Cu.cp(T), self.cp_d.cp(T)
        return self._dmix_dv(v, a, b)

    def enthalpy(self, vd, T):
        """Volumetric enthalpy H(v, T) = int_{T_ref}^T C dT  (J/m^3)."""
        v = np.asarray(vd, dtype=float)
        if self.components and self.components.storage:
            return self.components.integral(self,v,T,1)
        return (1.0 - self.porosity(v)) * self._mix(v, self.cp_Cu.h(T), self.cp_d.h(T))

    def denthalpy_dv(self, vd, T):
        v = np.asarray(vd, dtype=float)
        if self.components and self.components.storage:
            return self.components.integral(self,v,T,2)
        return self._dmix_dv(v, self.cp_Cu.h(T), self.cp_d.h(T))

    def _dmix_dv(self, v, a, b):
        derivative = -self.dporosity(v) * self._mix(v, a, b) + (1.0 - self.porosity(v)) * (self.rho_d * b - self.rho_Cu * a)
        return np.where(v == 1.0, 0.0, derivative)

    def cp(self, vd, T=None):
        return self.rho_cp(vd, T) / self.rho(vd,T)

    def cte(self, vd):
        """Turner CTE (1/K); linear rule of mixtures when bulk moduli are not given."""
        v = np.asarray(vd, dtype=float)
        if self.K_Cu is None or self.K_d is None:
            return (1.0 - v) * self.cte_Cu + v * self.cte_d
        wc, wd = (1.0 - v) * self.K_Cu, v * self.K_d
        return np.where(v == 1.0, self.cte_d, (wc * self.cte_Cu + wd * self.cte_d) / (wc + wd))

    # ---------------------------------------------------------- checks / reporting
    @property
    def kd_eff(self) -> float | None:
        return self._kde_ref()

    @property
    def d_crit(self) -> float | None:
        return None

    def ratio(self, vd) -> float:
        """k~ = kappa(v_d) / k_Cu (Zhang & Liu morphology indicator)."""
        return float(self.kappa(vd)) / self.k_cu

    def check(self) -> None:
        """Abort when diamond (after porosity) does not raise the conductivity at v_max."""
        if self.composite_v_max == 0.0:
            return
        k_max = float(self.kappa(self.v_max))
        if not k_max > self.k_cu:
            reason = (f" Porosity at v_max is {float(self.porosity(self.v_max)):.1%}."
                      if self.porosity_max else "")
            raise MaterialPrecheckError(
                f"The composite does not improve on copper: kappa(v_max={self.v_max:g}) = {k_max:.1f} W/(m K) "
                f"<= k_Cu = {self.k_cu:.1f} W/(m K).{reason}")

    def describe(self) -> dict[str, Any]:
        return {"model": self.model, "kd_eff": self.kd_eff, "d_crit_um": None if self.d_crit is None
                else self.d_crit * 1e6, "kappa_vmax": float(self.kappa(self.v_max)),
                "ratio": self.ratio(self.v_max), "porosity_vmax": float(self.porosity(self.v_max)),
                "T_dependent": self.kappa_T_dependent or self.cp_T_dependent}


# ---------------------------------------------------------------------------- models
class HasselmanJohnson(CompositeMaterial):
    """Hasselman-Johnson: kappa0 = kc (kde(1+2v) + kc(2-2v)) / (kde(1-v) + kc(2+v))."""

    model = "hj"

    def __init__(self, k_cu: float, k_d: float | None = None, d: float | None = None,
                 R_dc: float | None = None, fitted_kd_eff: float | None = None, **props):
        super().__init__(k_cu, k_d=DEFAULT_DIAMOND_K if k_d is None else k_d, **props)
        self.d, self.R_dc, self.fitted_kd_eff = d, R_dc, fitted_kd_eff
        if fitted_kd_eff is None and None in (k_d, d, R_dc):
            raise ValueError("particle models need k_d, d and R_dc (or a fitted k_d,eff)")

    @classmethod
    def _sample_fit(cls, k_cu: float, k_sample: float, v_sample: float, **props):
        if not (0 < k_cu < math.inf and 0 < k_sample < math.inf and 0 < v_sample < 1):
            raise ValueError("Composite calibration requires positive conductivities and a fraction between 0 and 1.")
        # Use the same porosity law and defaults for the fit and subsequent evaluation.
        material = cls(k_cu, fitted_kd_eff=k_sample, **props)
        phi = float(material.porosity(v_sample))
        if not 0.0 <= phi < 1.0:
            raise ValueError("Porosity at the sample fraction must be in [0, 1).")
        return material, k_sample / _porosity_factor(phi)

    @classmethod
    def from_sample(cls, k_cu: float, k_sample: float, v_sample: float, **props) -> HasselmanJohnson:
        """Fit the equivalent filler conductivity to one composite measurement (closed form)."""
        material, k_dense = cls._sample_fit(k_cu, k_sample, v_sample, **props)
        ratio = k_dense / k_cu
        contrast = (ratio - 1) / (v_sample * (ratio + 2))
        if not -0.5 < contrast < 1:
            raise ValueError("The measured composite conductivity cannot be represented by the Hasselman–Johnson model.")
        material.fitted_kd_eff = k_cu * (1 + 2 * contrast) / (1 - contrast)
        return material

    def _kde_ref(self) -> float:
        if self.fitted_kd_eff is not None:
            return float(self.fitted_kd_eff)
        return kd_effective(self.k_d, self.d, self.R_dc)

    @property
    def d_crit(self) -> float | None:
        if self.fitted_kd_eff is not None or self.composite_v_max == 0.0:
            return None
        return critical_diameter(self.k_d, self.k_cu, self.R_dc)

    @staticmethod
    def _k0(v, kc, kde):
        N = kde * (1.0 + 2.0 * v) + kc * (2.0 - 2.0 * v)
        D = kde * (1.0 - v) + kc * (2.0 + v)
        k0 = kc * N / D
        b = kde - kc
        dk_dv = kc * b * (2.0 * D + N) / D**2
        dk_dkde = kc * ((1.0 + 2.0 * v) * D - N * (1.0 - v)) / D**2
        dk_dkc = N / D + kc * ((2.0 - 2.0 * v) * D - N * (2.0 + v)) / D**2
        return k0, dk_dv, dk_dkc, dk_dkde

    def check(self) -> None:
        if self.v_max in (0.0, 1.0) or self.components and "effective_k" in self.components.surfaces:
            return super().check()
        kde = self.kd_eff
        if not kde > self.k_cu:
            if self.fitted_kd_eff is not None:
                raise MaterialPrecheckError("The calibrated composite does not improve on the matrix conductivity.")
            raise MaterialPrecheckError(
                "Critical-diameter pre-check FAILED: adding diamond would LOWER the "
                f"conductivity.\n  k_d_eff = {kde:.2f} W/(m K) <= k_Cu = {self.k_cu:.2f} W/(m K)\n"
                f"  particle diameter d = {self.d * 1e6:.2f} um, but d must exceed "
                f"d_crit = 2 k_d k_Cu R_dc / (k_d - k_Cu) = {self.d_crit * 1e6:.2f} um\n"
                "  Fix: use larger particles, a better interface (lower R_dc), or "
                "higher-quality diamond (higher k_d).")
        super().check()


class DEMModel(HasselmanJohnson):
    """Differential effective medium for spheres, solved implicitly for kappa0 in [k_Cu, k_d,eff]:

        1 - v = (kde - k0)/(kde - kc) * (kc/k0)^(1/3)
        dk0/dv = 3 k0 (kde - k0) / ((1 - v)(2 k0 + kde))
    """

    model = "dem"

    @classmethod
    def from_sample(cls, k_cu: float, k_sample: float, v_sample: float, **props) -> DEMModel:
        """Closed form: kde = (k_s - c kc)/(1 - c) with c = (1 - v)(k_s/kc)^(1/3)."""
        material, k_dense = cls._sample_fit(k_cu, k_sample, v_sample, **props)
        c = (1.0 - v_sample) * (k_dense / k_cu) ** (1.0 / 3.0)
        if not c < 1.0 or abs(k_dense - k_cu) < 1e-12 * k_cu:
            raise ValueError("The measured composite conductivity cannot be represented by the DEM model.")
        kde = (k_dense - c * k_cu) / (1.0 - c)
        if kde <= 0:
            raise ValueError("The measured composite conductivity cannot be represented by the DEM model.")
        material.fitted_kd_eff = kde
        return material

    @staticmethod
    def _k0(v, kc, kde):
        v, kc, kde = np.broadcast_arrays(np.asarray(v, float), np.asarray(kc, float), np.asarray(kde, float))
        lo, hi = np.minimum(kc, kde), np.maximum(kc, kde)
        k = HasselmanJohnson._k0(v, kc, kde)[0]  # good initial guess
        same = np.abs(kde - kc) <= 1e-12 * kc
        den = np.where(same, 1.0, kde - kc)

        def F(k):
            return (kde - k) / den * np.cbrt(kc / k) - (1.0 - v)

        def dF(k):
            return -np.cbrt(kc / k) * (2.0 * k + kde) / (3.0 * k * den)

        for _ in range(60):
            step = F(k) / dF(k)
            k_new = np.clip(k - step, lo, hi)
            if np.max(np.abs(k_new - k) / k) < 1e-15:
                k = k_new
                break
            k = k_new
        k = np.where(same, kc, k)
        Fk = np.where(same, -1.0, dF(k))
        dk_dv = -1.0 / Fk
        s = np.cbrt(kc / k)
        dF_dkc = (1.0 - v) * (1.0 / (3.0 * kc) + 1.0 / den)
        dF_dkde = s * (k - kc) / den**2
        dk_dkc = np.where(same, 1.0, -dF_dkc / Fk)
        dk_dkde = np.where(same, 0.0, -dF_dkde / Fk)
        dk_dv = np.where(same, 0.0, dk_dv)
        return k, dk_dv, dk_dkc, dk_dkde


class LFATableModel(CompositeMaterial):
    """Measured, temperature-independent PCHIP for the composite branch only."""

    model = "lfa_table"

    def __init__(self, k_cu: float, table: Sequence[Sequence[float]], **props):
        from scipy.interpolate import PchipInterpolator

        super().__init__(k_cu, **props)
        # An explicit domain can disable its pure recipe without discarding its temperature law.
        explicit = props.get("composite_v_max") is not None
        if self.beta_cu != 0.0 or (not explicit and self.n_d != 0.0 and self.v_max < 1.0):
            raise ValueError("lfa_table conductivity is temperature independent. Set kCu_T_coeff to 0. "
                             "kd_T_exponent applies only when a pure diamond recipe is available.")
        pts = np.asarray(table, dtype=float)
        if self.composite_v_max == 0.0 and pts.size == 0:
            pts = np.array([[0.0, self.k_cu]])
        if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 1:
            raise ValueError("lfa_table must be a list of [v_d, kappa] pairs")
        if not np.isfinite(pts).all() or np.any((pts[:, 0] < 0.0) | (pts[:, 0] > 1.0)):
            raise ValueError("lfa_table must have finite measurements at fractions between 0 and 1")
        if not np.any(pts[:, 0] == 0.0):
            pts = np.vstack([[0.0, self.k_cu], pts])
        pts = pts[np.argsort(pts[:, 0])]
        if np.any(np.diff(pts[:, 0]) <= 0) or np.any(pts[:, 1] <= 0):
            raise ValueError("lfa_table fractions must be distinct and conductivities positive")
        if self.v_max == 1.0 and pts[-1, 0] < self.composite_v_max:
            raise ValueError(f"lfa_table must cover the composite range up to composite_v_max = {self.composite_v_max:g} "
                             f"(last point v = {pts[-1, 0]:g}). The pure diamond k_d does not extend the measured table.")
        tolerance = 0.0 if explicit else 1e-12
        if self.v_max < 1.0 and pts[-1, 0] < self.composite_v_max - tolerance:
            raise ValueError(f"lfa_table must cover v_max = {self.composite_v_max:g} (last point v = {pts[-1, 0]:g})")
        self.table = pts
        pure_copper_point = self.composite_v_max == 0.0 and len(pts) == 1 and pts[0, 0] == 0.0
        self.spline = None if pure_copper_point else PchipInterpolator(pts[:, 0], pts[:, 1], extrapolate=False)
        self.dspline = self.spline.derivative() if self.spline is not None else None

    @property
    def kappa_T_dependent(self) -> bool:
        return self.v_max == 1.0 and self.n_d != 0.0

    def _kde_ref(self) -> float | None:
        return None

    def _kde(self, T):
        T = np.asarray(T, dtype=float)
        return np.zeros_like(T), np.zeros_like(T)

    def _k0(self, v, kc, kde):
        if self.v_max == 1.0 and np.any(v > self.table[-1, 0]):
            raise ValueError("lfa_table does not cover this composite fraction")
        v = np.clip(np.asarray(v, dtype=float), self.table[0, 0], self.table[-1, 0])
        if self.spline is None:
            z = np.zeros_like(v)
            return np.full_like(v, self.table[0, 1]), z, z, z
        k0 = self.spline(v)
        z = np.zeros_like(k0)
        return k0, self.dspline(v), z, z


MODELS = {"hj": HasselmanJohnson, "particles": HasselmanJohnson, "dem": DEMModel}
PROP_KEYS = ("porosity_max", "porosity_reference_fraction", "porosity_exponent", "rho_Cu", "rho_d", "cp_Cu", "cp_d", "cte_Cu_ppm",
             "cte_d_ppm", "K_Cu_GPa", "K_d_GPa", "T_ref", "kd_T_exponent", "kCu_T_coeff")


def build_composite_model(m: dict, v_max: float, *, v_min: float = 0.0,
                          composite_v_max: float | None = None) -> CompositeMaterial:
    """Factory used by parametric configs and STEP heatsink parts alike."""
    props = {k: m[k] for k in PROP_KEYS if k in m and m[k] is not None}
    props.update(v_min=v_min, v_max=v_max, composite_v_max=composite_v_max)
    model = str(m.get("composite_model", "hj"))
    k_cu = float(m["k_Cu"])
    if model in ("hj", "particles", "dem"):
        return MODELS[model](k_cu, float(m["k_d"]), float(m["d_um"]) * 1e-6, float(m["R_dc"]), **props)
    props["k_d"] = float(m.get("k_d", DEFAULT_DIAMOND_K))
    if model == "sample":
        if m.get("k_sample") is None or m.get("v_sample") is None:
            raise ValueError("composite_model 'sample' needs k_sample and v_sample")
        base = MODELS[str(m.get("sample_model", "hj"))]
        return base.from_sample(k_cu, float(m["k_sample"]), float(m["v_sample"]), **props)
    if model == "lfa_table":
        return LFATableModel(k_cu, m.get("lfa_table") or [], **props)
    raise ValueError(f"unknown composite_model '{model}' (hj | dem | sample | lfa_table)")


def is_number(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)
