"""Review sparse property assignments without mutating the library or case."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from gui.cad_cases import case_folder
from optimizer.cad_mesh import read_metadata
from optimizer.cad_setup import DIRECTIONAL_K
from optimizer.material_laws import (
    MECHANICAL,
    UNITS,
    Binding,
    check_target,
    target_field,
    validate_bindings,
)
from optimizer.thermal_curves import Model, Positive

from .step_target import Selection, current_parts


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


class Choice(Model):
    mode: Literal["keep", "constant", "freeze", "vary"]
    at_K: Positive | None = None


class Change(Model):
    part: int = Field(gt=0)
    profile_id: str = Field(pattern="^[0-9a-f]{32}$")
    location: Literal["body", "matrix", "filler", "effective"] = "body"
    fields: dict[str, Choice] = Field(min_length=1, max_length=64)
    replace_axes: bool = False
    replace_effective: bool = False
    concentration: float | None = Field(default=None, ge=0, le=1)


class Review(Model):
    case: str = Field(max_length=30)
    config: dict
    changes: list[Change] = Field(min_length=1, max_length=10000)
    confirm: str | None = None


def apply_fields(part, change, card, reference, model_hash, touched):
    if (part.role == "fluid") != (card.kind == "fluid"):
        raise ValueError("Choose a material matching the part phase.")
    if change.location != "body" and part.role != "heatsink":
        raise ValueError("Matrix and filler require a design solid.")
    definitions = card.definitions()
    fingerprint = digest(card.model_dump(mode="json"))
    altered, removed = [], []
    for key, choice in change.fields.items():
        if choice.mode == "keep":
            continue
        if key not in definitions:
            raise ValueError(f"{key} is missing on this card.")
        field = target_field(key, part.role, change.location)
        if change.location == "effective" and key in {"k", "cp", "rho"}:
            if not definitions[key].grid:
                raise ValueError(
                    "Effective thermal properties require T × fraction data."
                )
            field = "effective_" + key
        if part.role == "heatsink" and field in {
            "k_Cu",
            "k_d",
            "cp_Cu",
            "cp_d",
            "rho_Cu",
            "rho_d",
        }:
            override = "effective_" + field.split("_")[0]
            if override in part.bindings:
                if override in touched:
                    raise ValueError(f"Conflicting assignments for {override}.")
                if not change.replace_effective:
                    raise ValueError(
                        f"Confirm removing {override} to use constituent properties."
                    )
                removed.append(override)
                touched.add(override)
                del part.bindings[override]
        if field.startswith("effective_") and any(
            f"{key}_{suffix}" in touched for suffix in ("Cu", "d")
        ):
            raise ValueError(
                f"Do not combine {field} with constituent overrides in one review."
            )
        if field in touched:
            raise ValueError(f"Conflicting assignments for {field}.")
        touched.add(field)
        law = definitions[key]
        if law.axis != "fraction":
            if part.role != "fluid":
                raise ValueError(
                    "Mass and volume concentration grids require a coolant."
                )
            law = law.at_concentration(change.concentration)
        if not law.source:
            law = law.model_copy(update={"source": card.evidence[:1000]})
        binding = Binding(
            key=key,
            profile_id=card.id,
            label=card.name,
            role=part.role,
            digest=fingerprint,
            model_hash=model_hash,
            law=law,
            **choice.model_dump(),
        )
        curve = check_target(part, field, binding)
        if part.role == "fluid" and binding.mode == "vary":
            from optimizer.cht.coolant import compile_coolant

            compile_coolant({key: law.model_dump(mode="json")}, reference)
        if field == "k":
            axes = [
                axis
                for axis in DIRECTIONAL_K
                if axis in part.material
                and (axis not in change.fields or change.fields[axis].mode == "keep")
            ]
            if axes and not change.replace_axes:
                raise ValueError(
                    "Explicitly confirm removing directional fields: " + ", ".join(axes)
                )
            for axis in axes:
                if axis in touched:
                    raise ValueError("Conflicting directional choices.")
                removed.append(axis)
                part.material.pop(axis)
                part.bindings.pop(axis, None)
        old = part.bindings.get(field)
        if key in MECHANICAL:
            if part.role == "heatsink" and change.location != "effective":
                raise ValueError(
                    "Choose Effective for the design solid's mechanical properties."
                )
            value = (
                f"{len(law.hardening)} hardening points"
                if key == "plastic"
                else (
                    binding.at(reference)
                    if not (law.grid or choice.mode == "vary")
                    else law.kind
                )
            )
            previous = old.label if old else None
        else:
            value = (
                curve.at(reference)
                if curve
                else binding.at(
                    reference, 0 if field.startswith("effective_") else None
                )
            )
            previous = (
                old.label
                if old and field.startswith("effective_")
                else part.material.get(field)
            )
        altered.append(
            {
                "field": field,
                "before": previous,
                "after": value,
                "unit": UNITS[key],
                "previous": old.mode
                if old
                else "vary"
                if field in part.curves
                else "manual",
                "mode": choice.mode,
                "at_K": choice.at_K,
                "range_K": law.bounds(),
                "source": f"{card.name} ({card.id[:8]}) · {law.source}",
                "stage": (
                    "CalculiX · load saved STEP properties"
                    if key in MECHANICAL
                    else "OpenFOAM · confirm operating file"
                    if part.role == "fluid"
                    else "Transient storage · unused in steady heat balance"
                    if key in {"rho", "cp", "rho_d", "cp_d"}
                    else "STEP FEM · shared CFD solids use the operating file"
                ),
                "conversion": "Converted to linear table · sampled error ≤ 0.5%"
                if curve and law.kind != curve.kind
                else "",
            }
        )
        part.bindings[field] = binding
        if key not in MECHANICAL and not field.startswith("effective_"):
            part.material[field] = value
        if curve:
            part.curves[field] = curve
        else:
            part.curves.pop(field, None)
    if part.curves and set(DIRECTIONAL_K) & part.material.keys():
        raise ValueError("STEP FEM curves require isotropic conductivity.")
    return altered, removed


def review(root, body, get):
    ids = list(dict.fromkeys(c.part for c in body.changes))
    cfg, parts = current_parts(
        root, Selection(case=body.case, parts=ids, config=body.config)
    )
    folder = case_folder(root, body.case)
    metadata = read_metadata(folder)
    cache, results = {}, {}
    for tag in ids:
        results[tag] = {"part": tag, "changes": [], "removed": []}
    touched = {tag: set() for tag in ids}
    try:
        for change in body.changes:
            tag, uid = change.part, change.profile_id
            if uid not in cache:
                cache[uid] = get(uid)
            changes, removed = apply_fields(
                parts[tag],
                change,
                cache[uid],
                cfg.T_ref,
                metadata.get("sha256"),
                touched[tag],
            )
            results[tag]["changes"].extend(changes)
            results[tag]["removed"].extend(removed)
        for tag, part in parts.items():
            if not results[tag]["changes"]:
                raise ValueError("Select at least one property.")
            if part.curves and all(c.kind == "constant" for c in part.curves.values()):
                for key, constant in part.curves.items():
                    if part.material.get(key) != constant.value:
                        raise ValueError(f"Review edited {key} before applying.")
                part.curves.clear()
            validate_bindings(part, cfg.T_ref, metadata.get("sha256"))
            results[tag].update(
                values=part.material,
                curves=part.curves,
                bindings=part.bindings,
                retained=sorted(
                    (part.material.keys() | part.bindings.keys()) - touched[tag]
                ),
            )
    except ValueError as exc:
        raise HTTPException(422, f"Solid {tag} · {exc}") from exc
    stamp = digest(
        [
            body.model_dump(exclude={"confirm"}),
            metadata,
            hashlib.sha256((folder / "config.json").read_bytes()).hexdigest(),
            {uid: card.model_dump(mode="json") for uid, card in cache.items()},
        ]
    )
    if body.confirm is not None and body.confirm != stamp:
        raise HTTPException(409, "Setup or material changed. Preview again.")
    return {
        "confirm": stamp,
        "results": list(results.values()),
        "reference_K": cfg.T_ref,
    }
