"""Perfectly bonded flat layers. No bending coupling or interfacial failure model."""

from typing import Literal
import numpy as np
from pydantic import Field

from ..cht.shared_mesh import require
from .model import Input, Material, Positive


class Layer(Input):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    mm: Positive
    angle: Literal[0, 90] = 0


class Stack(Input):
    part: Literal["BT", "Carrier", "Substrate"]
    source: str = Field(min_length=1, max_length=160)
    reference_K: Positive
    low_K: Positive
    high_K: Positive
    layers: list[Layer] = Field(min_length=2, max_length=16)


def layer_state(mat, angle, t):
    rows = sorted(mat.rows, key=lambda r: r.K)

    def value(key, data=rows):
        return np.interp(t, [r.K for r in rows], [getattr(r, key) for r in data])

    e, nu, a = [value(k) for k in ("E_GPa", "nu", "cte_ppm")]
    E = [e, e, e]
    poisson = [nu, nu, nu]
    shear = [e / (2 * (1 + nu))] * 3
    alpha = [a, a, a]
    if mat.orthotropic:
        axes = mat.orthotropic_T or [mat.orthotropic] * len(rows)
        E[1:] = [value(k, axes) for k in ("E2_GPa", "E3_GPa")]
        poisson[1:] = [value(k, axes) for k in ("nu13", "nu23")]
        shear = [value(k, axes) for k in ("G12_GPa", "G13_GPa", "G23_GPa")]
        if axes[0].cte2_ppm is not None:
            alpha[1:] = [value(k, axes) for k in ("cte2_ppm", "cte3_ppm")]
    S = np.diag(1 / np.array(E))
    for n, (i, j) in enumerate(((0, 1), (0, 2), (1, 2))):
        S[i, j] = S[j, i] = -poisson[n] / E[i]
    if angle == 90:
        S = S[np.ix_([1, 0, 2], [1, 0, 2])]
        alpha[0], alpha[1] = alpha[1], alpha[0]
        shear[1], shear[2] = shear[2], shear[1]
    require(np.linalg.eigvalsh(S).min() > 0, "Unstable layer at interpolated temperature.")
    # Mixed variables: in-plane strain, normal traction. Eliminate the in-plane stress.
    h = np.linalg.inv(S[:2, :2])
    b = -h @ S[:2, 2]
    return np.r_[
        h.ravel(),
        b,
        S[2, 2] + b @ S[:2, 2],
        h @ alpha[:2],
        alpha[2] + b @ alpha[:2],
        shear[0],
        1 / shear[1],
        1 / shear[2],
    ]


def homogenize(spec, cards):
    lo, hi = spec.low_K, spec.high_K
    require(
        spec.source.strip() and lo <= spec.reference_K <= hi and lo < hi,
        "Supply a stack source and a temperature interval including the reference.",
    )
    temps = {lo, hi, spec.reference_K}
    layers, provenance = [], {}
    for i, layer in enumerate(spec.layers, 1):
        m = cards.get(layer.revision)
        require(m is not None, f"Unknown revision on layer {i}.")
        require(
            not (m.norton or m.hardening_T or m.plastic) and {r.fraction for r in m.rows} == {0},
            "Use elastic layers without fraction grids or creep.",
        )
        require(
            m.orientation is None or np.allclose(m.orientation.matrix(), np.eye(3)),
            "Start with unrotated layers and set 0 or 90 degrees in the stack.",
        )
        require(m.converted_reference_K in (None, spec.reference_K), "Different CTE reference in stack.")
        m.curves(np.array([0.0]), [lo, hi])
        temps.update(r.K for r in m.rows if lo < r.K < hi)
        layers.append((layer, m))
        provenance[f"layer.{i}"] = f"{layer.revision} {m.name} · {layer.mm} mm · {layer.angle}°"
    require(len(temps) <= 500, "Stack has too many temperature knots.")
    rows, directions = [], []
    for t in sorted(temps):
        v = np.average(
            [layer_state(m, layer.angle, t) for layer, m in layers],
            axis=0,
            weights=[layer.mm for layer, _ in layers],
        )
        inv = np.linalg.inv(v[:4].reshape(2, 2))
        b = v[4:6]
        col = -inv @ b
        e1, e2 = 1 / np.diag(inv)
        ap = inv @ v[7:9]
        rows.append(dict(K=t, fraction=0, E_GPa=e1, nu=-inv[0, 1] * e1, cte_ppm=ap[0]))
        directions.append(
            dict(
                K=t,
                E2_GPa=e2,
                E3_GPa=1 / (v[6] - b @ col),
                nu13=-e1 * col[0],
                nu23=-e2 * col[1],
                G12_GPa=v[10],
                G13_GPa=1 / v[11],
                G23_GPa=1 / v[12],
                cte2_ppm=ap[1],
                cte3_ppm=v[9] - b @ ap,
            )
        )
    base = {k: v for k, v in directions[0].items() if k != "K"}
    condition = "Bonded membrane equivalent, no bending coupling, strength or delamination"
    evidence = {
        k: dict(grade="D", source=spec.source, condition=condition, valid_K=[lo, hi])
        for k in ("E_GPa", "nu", "cte_ppm", *base)
    }
    return Material(
        name=spec.part + " · laminate equivalent",
        source=spec.source,
        quality="estimate",
        property_sources=provenance,
        evidence=evidence,
        rows=rows,
        converted_reference_K=spec.reference_K,
        orthotropic=base,
        orthotropic_T=directions,
    )
