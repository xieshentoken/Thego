"""Lossless, unit-labelled long format for multiple mechanical revisions."""

import csv
import io
import json

from pydantic import ValidationError

from ..cht.shared_mesh import require
from .model import Material, Orthotropic, Row

FIELDS = (
    "card",
    "record",
    "name",
    "source",
    "quality",
    "K",
    "fraction",
    "E_GPa",
    "nu",
    "cte_ppm",
    "property",
    "grade",
    "condition",
    "min_K",
    "max_K",
    "stress_MPa",
    "plastic_strain",
    "options_json",
    *Orthotropic.model_fields,
)
OPTIONS = {
    "strength_MPa",
    "revision",
    "property_sources",
    "norton",
    "converted_reference_K",
    "cte_conversion",
    "composite_max",
    "orientation",
}


def encode(cards):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=FIELDS)
    writer.writeheader()
    for i, m in enumerate(cards, 1):

        def emit(kind, **kw):
            for k, v in kw.items():
                if isinstance(v, str) and v.lstrip().startswith(("=", "@", "+", "-", "'")):
                    kw[k] = "'" + v
            writer.writerow(dict(card=i, record=kind, **kw))

        opts = m.model_dump(mode="json", include=OPTIONS, exclude_none=True)
        emit(
            "material",
            name=m.name,
            source=m.source,
            quality=m.quality,
            options_json=json.dumps(opts, ensure_ascii=False),
        )
        for r in m.rows:
            emit("elastic", **r.model_dump())
        if m.orthotropic_T:
            for a in m.orthotropic_T:
                emit("directional", **a.model_dump())
        elif m.orthotropic:
            emit("directional", **m.orthotropic.model_dump())
        for key, e in m.evidence.items():
            emit(
                "evidence",
                property=key,
                source=e.source,
                grade=e.grade,
                condition=e.condition,
                min_K=e.valid_K[0],
                max_K=e.valid_K[1],
            )
        for key, limit in m.allowables.items():
            for t, value in limit.points:
                bounds = limit.valid_K or ("", "")
                emit(
                    "strength",
                    property=key,
                    K=t,
                    stress_MPa=value,
                    source=limit.source,
                    min_K=bounds[0],
                    max_K=bounds[1],
                )
        for stress, strain, t in m.hardening_T:
            emit("hardening", stress_MPa=stress, plastic_strain=strain, K=t)
        for stress, strain in m.plastic:
            emit("hardening", stress_MPa=stress, plastic_strain=strain)
    return buf.getvalue()


def decode(text):
    require(len(text) <= 4_000_000 and "\x00" not in text, "CSV is too large or contains null bytes.")
    reader = csv.DictReader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    cards = {}
    try:
        require(
            sorted(reader.fieldnames or []) == sorted(FIELDS),
            "Use the mechanical CSV template with exact units.",
        )
        for row in reader:
            require(None not in row and None not in row.values(), "Wrong column count.")
            key, kind = row.pop("card").strip(), row.pop("record")
            require(0 < len(key) <= 64 and reader.line_num <= 30000, "Invalid card key or too many rows.")
            row = {k: v.removeprefix("'") for k, v in row.items() if v}
            if kind == "material":
                require(key not in cards and len(cards) < 100, "Duplicate material or over 100 cards.")
                options = json.loads(row.pop("options_json", "{}"))
                require(isinstance(options, dict) and options.keys() <= OPTIONS, "Unexpected card options.")
                cards[key] = dict(
                    options,
                    name=row.pop("name"),
                    source=row.pop("source"),
                    quality=row.pop("quality", None),
                    rows=[],
                    evidence={},
                    allowables={},
                )
            elif kind == "elastic":
                cards[key]["rows"].append(Row(**{k: row.pop(k) for k in Row.model_fields}))
            elif kind == "directional":
                target = cards[key]
                entry = {k: row.pop(k) for k in Orthotropic.model_fields if k in row}
                if "K" in row:
                    require(
                        "orthotropic" not in target or "orthotropic_T" in target,
                        "Mixed directional tables.",
                    )
                    target.setdefault("orthotropic", entry)
                    target.setdefault("orthotropic_T", []).append(dict(entry, K=row.pop("K")))
                else:
                    require("orthotropic" not in target, "Duplicate directional constants.")
                    target["orthotropic"] = entry
            elif kind == "evidence":
                target = cards[key]["evidence"]
                prop = row.pop("property")
                require(prop not in target, "Duplicate evidence.")
                target[prop] = dict(
                    source=row.pop("source"),
                    grade=row.pop("grade"),
                    condition=row.pop("condition"),
                    valid_K=(row.pop("min_K"), row.pop("max_K")),
                )
            elif kind == "strength":
                prop = row.pop("property")
                metadata = dict(source=row.pop("source"))
                if "min_K" in row or "max_K" in row:
                    metadata["valid_K"] = (row.pop("min_K"), row.pop("max_K"))
                limit = cards[key]["allowables"].setdefault(prop, dict(metadata, points=[]))
                require(
                    limit == dict(metadata, points=limit["points"]), "Conflicting strength source or range."
                )
                limit["points"].append((row.pop("K"), row.pop("stress_MPa")))
            elif kind == "hardening":
                pair = [row.pop("stress_MPa"), row.pop("plastic_strain")]
                if "K" in row:
                    cards[key].setdefault("hardening_T", []).append([*pair, row.pop("K")])
                else:
                    cards[key].setdefault("plastic", []).append(pair)
            else:
                raise ValueError("Unknown record type.")
            require(not row, "Unexpected columns for this record.")
        require(cards, "Empty mechanical CSV.")
    except (KeyError, ValueError, csv.Error, RecursionError) as exc:
        raise ValueError(f"CSV line {reader.line_num}: {str(exc)[:240]}") from exc
    result = []
    for key, raw in cards.items():
        try:
            result.append(Material.model_validate(raw))
        except ValidationError as exc:
            raise ValueError(f"Card {key}: {str(exc)[:320]}") from exc
    return result
