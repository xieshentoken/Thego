"""Thermal curve contract shared by STEP and the local library."""
import math
from typing import Annotated, Literal

from numpy.polynomial import Polynomial
from pydantic import BaseModel, ConfigDict, Field, model_validator

Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Positive = Annotated[float, Field(strict=True, allow_inf_nan=False, gt=0)]
Property = Literal["k", "rho", "cp"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Constant(Model):
    kind: Literal["constant"]
    value: Positive

    def at(self, temperature_K: float) -> float:
        return self.value


class Table(Model):
    kind: Literal["table"]
    points: Annotated[list[tuple[Positive, Positive]], Field(min_length=2, max_length=500)]

    @model_validator(mode="after")
    def ordered(self):
        if any(left[0] >= right[0] for left, right in zip(self.points, self.points[1:])):
            raise ValueError("Table temperatures must be in strictly increasing order.")
        return self

    def at(self, temperature_K: float) -> float:
        if not self.points[0][0] <= temperature_K <= self.points[-1][0]:
            raise ValueError(f"Reference temperature {temperature_K:g} K is outside the table range.")
        for (lo, first), (hi, second) in zip(self.points, self.points[1:]):
            if temperature_K <= hi:
                fraction = (temperature_K - lo) / (hi - lo)
                return (1 - fraction) * first + fraction * second
        return self.points[-1][1]


class EmpiricalPolynomial(Model):
    kind: Literal["polynomial"]
    reference_K: Positive
    range_K: tuple[Positive, Positive]
    coefficients: Annotated[list[Number], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def valid_range(self):
        lo, hi = self.range_K
        if lo >= hi or not lo <= self.reference_K <= hi:
            raise ValueError("Set an increasing validity range containing the polynomial reference temperature.")
        low, high = lo - self.reference_K, hi - self.reference_K
        # Check extrema in the declared range as well as its ends.
        polynomial = Polynomial(self.coefficients)
        try:
            extrema = [root.real for root in polynomial.deriv().roots()
                       if root.imag == 0 and low < root.real < high]
            if any(not math.isfinite(value) or value <= 0 for value in polynomial([low, high, *extrema])):
                raise ValueError("The property must be positive and finite throughout the polynomial range.")
        except (ArithmeticError, ValueError) as exc:
            raise ValueError("Check the polynomial coefficients and their validity range.") from exc
        return self

    def at(self, temperature_K: float) -> float:
        if not self.range_K[0] <= temperature_K <= self.range_K[1]:
            raise ValueError(f"Reference temperature {temperature_K:g} K is outside the polynomial range.")
        value = 0.0
        delta = temperature_K - self.reference_K
        for coefficient in reversed(self.coefficients):
            value = value * delta + coefficient
        if not math.isfinite(value) or value <= 0:
            raise ValueError("The polynomial returned an invalid thermal property.")
        return value


Curve = Annotated[Constant | Table | EmpiricalPolynomial, Field(discriminator="kind")]
