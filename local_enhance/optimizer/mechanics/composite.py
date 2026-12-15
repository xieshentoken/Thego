"""Isotropic spherical inclusions. Moduli in GPa, linear expansion in ppm/K."""
import numpy as np

from ..material_laws import Law, Binding
from .from_step import secant

KEYS = ("E", "nu", "cte")
CAP = 0.80


def effective(matrix, particle, v):
    """Mori–Tanaka K, G and Levin expansion, with an independent pure insert."""
    if not (0 <= v <= CAP or v == 1):
        raise ValueError("Choose 0–80% composite or 100% pure diamond.")
    if v == 0:
        return matrix
    if v == 1:
        return particle

    def moduli(e, nu, _):
        return e / (3 * (1 - 2 * nu)), e / (2 * (1 + nu))

    k, g = moduli(*matrix)
    ki, gi = moduli(*particle)
    shear_factor = g * (9 * k + 8 * g) / (6 * (k + 2 * g))
    bulk = k + v * (ki - k) / (1 + (1 - v) * (ki - k) / (k + 4 * g / 3))
    shear = g + v * (gi - g) / (1 + (1 - v) * (gi - g) / (g + shear_factor))
    # Equivalent to (1/Keff - 1/Km)/(1/Ki - 1/Km), also defined for Ki == Km.
    weight = v * ki * (k + 4 * g / 3) / (k * ki + (4 * g / 3) * ((1 - v) * k + v * ki))
    return (9 * bulk * shear / (3 * bulk + shear),
            (3 * bulk - 2 * shear) / (2 * (3 * bulk + shear)),
            matrix[2] + weight * (particle[2] - matrix[2]))


def estimate(matrix: dict[str, Binding], particle: dict[str, Binding],
             low: float, high: float, zero: float, source: str) -> dict[str, Law]:
    if not 0 < low <= zero <= high or low >= high:
        raise ValueError("Include the stress-free reference in a positive temperature interval.")
    temps = set(np.linspace(low, high, 13)) | {zero}
    for phase in (matrix, particle):
        for key in KEYS:
            b = phase[key]
            if b.law.grid or b.law.only_fraction is not None or b.key != key:
                raise ValueError("Select unconstrained bulk constituents.")
            if key == "cte" and (not b.law.basis or b.law.basis == "secant" and not b.law.zero_K):
                raise ValueError("Check CTE basis and reference.")
            temps.update(t for t, _ in b.law.points if low <= t <= high)
    if len(temps) > 50:
        raise ValueError("Narrow the interval to fit the 500-row CalculiX limit.")

    def phase_at(phase, t):
        return phase["E"].at(t), phase["nu"].at(t), secant(phase["cte"], t, zero, 0)

    grids = {k: [] for k in KEYS}
    for t in sorted(temps):
        a, b = phase_at(matrix, t), phase_at(particle, t)
        for v in [i / 10 for i in range(9)] + [1.0]:
            for k, value in zip(KEYS, effective(a, b, v)):
                grids[k].append((t, v, value))
    return {k: Law(kind="grid", grid=rows, composite_max=CAP, source=source,
                   **({"basis": "secant", "zero_K": zero} if k == "cte" else {}))
            for k, rows in grids.items()}
