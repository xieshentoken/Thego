"""Compile independently selected solid properties into a pinned CalculiX card."""

from __future__ import annotations

import numpy as np
from scipy.integrate import quad

from ..material_laws import MECHANICAL, Law
from .model import Material
from .review import estimated


def secant(binding, t, zero, v, frozen_cte="rebase"):
    law = binding.law
    if binding.mode == "constant":
        return binding.at(t, v)
    if binding.mode == "freeze":
        if frozen_cte == "keep":
            return binding.at(t, v)
        if frozen_cte != "rebase":
            raise ValueError("Choose how to handle frozen CTE.")
        t = binding.at_K
        low, high = law.bounds()
        if not low <= zero <= high:
            raise ValueError("Frozen CTE conversion needs data covering the stress-free reference.")
    if law.basis == "instantaneous":
        if t == zero:
            return law.at(t, v)
        knots = [
            p[0] for p in law.points or law.grid if min(zero, t) < p[0] < max(zero, t)
        ]
        return quad(
            lambda x: law.at(x, v),
            zero,
            t,
            points=sorted(set(knots)),
            limit=len(set(knots)) + 64,
        )[0] / (t - zero)
    if law.basis != "secant" or law.zero_K is None:
        raise ValueError("Specify a CTE definition and reference.")
    if law.zero_K == zero:
        return law.at(t, v)

    def strain(x):
        return law.at(x, v) * (x - law.zero_K)

    if t == zero:
        lo, hi = law.bounds()
        step = min((hi - lo) * 1.0e-6, 1.0e-4)
        a, b = max(lo, t - step), min(t + step, hi)
        return (strain(b) - strain(a)) / (b - a)
    return (strain(t) - strain(zero)) / (t - zero)


def compile_material(part, zero, frozen_cte="rebase"):
    data = {k: b for k, b in part.bindings.items() if k in MECHANICAL}
    missing = {"E", "nu", "cte"} - data.keys()
    if missing:
        raise ValueError("Select STEP properties: " + ", ".join(sorted(missing)))
    caps = {data[k].law.composite_max for k in ("E", "nu", "cte")}
    if len(caps) > 1:
        raise ValueError("Choose E, nu and CTE with matching composite and insert limits.")
    cap = caps.pop()
    curves = [b.law for k, b in data.items() if k != "plastic" and b.mode == "vary"]
    temps = {zero}
    if curves:
        low = max(c.bounds()[0] for c in curves)
        high = min(c.bounds()[1] for c in curves)
        if not low <= zero <= high or low >= high:
            raise ValueError(
                "The material temperature range must cover the stress-free reference."
            )
        temps.update([low, high])
        for law in curves:
            temps.update(p[0] for p in law.points or law.grid if low <= p[0] <= high)
        if any(
            law.coefficients
            or law.expression
            or law.basis == "instantaneous"
            or law.zero_K
            and law.zero_K != zero
            for law in curves
        ):
            temps.update(np.linspace(low, high, 33))
    fractions = sorted({p[1] for b in data.values() for p in b.law.grid})
    limited = {
        b.law.only_fraction for b in data.values() if b.law.only_fraction is not None
    }
    if len(limited) > 1:
        raise ValueError(
            "Mechanical cards disagree on their only supported filler fraction."
        )
    if limited:
        fractions = list(limited)
    if not fractions:
        fractions = [0.0, 1.0] if part.role == "heatsink" else [0.0]
    if len(temps) * len(fractions) > 500:
        raise ValueError(
            "Mechanical property grid exceeds 500 rows. Reduce samples explicitly."
        )
    rows = [
        {
            "K": t,
            "fraction": v,
            "E_GPa": data["E"].at(t, v),
            "nu": data["nu"].at(t, v),
            "cte_ppm": secant(data["cte"], t, zero, v, frozen_cte),
        }
        for v in fractions
        for t in sorted(temps)
    ]
    plastic, thermal = [], []
    if "plastic" in data:
        points = data["plastic"].law.hardening
        if any(v is not None for _, v, _, _ in points):
            raise ValueError(
                "Fraction-dependent plasticity is not supported by this CalculiX adapter."
            )
        for t, _, strain, stress in points:
            if t is None:
                plastic.append((stress, strain))
            else:
                thermal.append((stress, strain, t))
        thermal.sort(key=lambda p: p[-1])
    sources = " · ".join(f"{k} {b.profile_id}" for k, b in sorted(data.items()))
    frozen = data["cte"]
    note = None
    if frozen.mode == "freeze":
        reference = frozen.law.zero_K
        basis = f"secant Tref {reference:g} K" if reference else "instantaneous"
        method = "Rebased before freezing" if frozen_cte == "rebase" else "Constant approximation"
        note = f"{method} · {basis} · T* {frozen.at_K:g} K · T₀ {zero:g} K"
    card = Material(
        property_sources={key: f"{b.profile_id} {b.digest} {b.mode} {b.at_K or ''} {b.label} {b.law.source}"
                          for key,b in data.items()},
        quality="estimate" if cap is not None else "reference",
        cte_conversion=note,
        name=data["E"].label[:100],
        composite_max=cap,
        source="STEP · " + sources,
        rows=rows,
        strength_MPa=data["strength"].at(zero) if "strength" in data else None,
        converted_reference_K=zero,
        plastic=plastic,
        hardening_T=thermal,
    )
    if estimated(card):
        card.quality = "estimate"
    return card


def mechanical_properties(card: Material, revision: str, reference_K: float):
    """Read a verified existing mechanical revision as independent STEP laws."""
    if card.norton or card.orthotropic or card.allowables or card.evidence:
        raise ValueError(
            "Load this advanced revision directly in Mechanics to preserve the constitutive model."
        )
    if (
        card.converted_reference_K is not None
        and card.converted_reference_K != reference_K
    ):
        raise ValueError("Use the saved CTE reference temperature.")
    # STEP bindings persist the source of each selected property, even for mixed cards.
    qualifier = "estimate · " if estimated(card) else ""
    source = f"Mechanical revision {revision} · {qualifier}{card.source}"
    rows = sorted(card.rows, key=lambda r: (r.K, r.fraction))
    fractions = {r.fraction for r in rows}
    laws = {}
    for key, attr in (("E", "E_GPa"), ("nu", "nu"), ("cte", "cte_ppm")):
        tags = {"source": source, "composite_max": card.composite_max}
        if key == "cte":
            tags.update(basis="secant", zero_K=reference_K)
        if len(fractions) > 1:
            if rows[0].K == rows[-1].K:
                raise ValueError(
                    "Use Mechanics for a single-temperature, multi-fraction table."
                )
            law = Law(
                kind="grid",
                grid=[(r.K, r.fraction, getattr(r, attr)) for r in rows],
                **tags,
            )
        else:
            tags["only_fraction"] = rows[0].fraction
            if len(rows) == 1:
                law = Law(kind="constant", value=getattr(rows[0], attr), **tags)
            else:
                law = Law(
                    kind="table", points=[(r.K, getattr(r, attr)) for r in rows], **tags
                )
        law.check(key)
        laws[key] = law
    if card.strength_MPa is not None:
        laws["strength"] = Law(kind="constant", value=card.strength_MPa, source=source)
    plastic = [(None, None, strain, stress) for stress, strain in card.plastic]
    plastic.extend((t, None, strain, stress) for stress, strain, t in card.hardening_T)
    return {"laws": laws, "plastic": plastic, "source": source}
