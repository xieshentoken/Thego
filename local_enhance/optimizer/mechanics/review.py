"""Per-solid diagnostic checks. Actual load validation uses the deck's material evaluator."""
import numpy as np
from pydantic import ValidationError

from ..cht.shared_mesh import require
from ..engineering_ccx import structural_snapshot
from .model import Material, mesh_id


def examine(parts, materials, reference, design=None, mesh=None):
    if design is not None:
        grid = design.backend.mesh
        require(mesh_id(grid) == mesh, "Mesh changed. Reopen the parent.")
        snap = structural_snapshot(design.backend, design)
    for tag, part in parts.items():
        row = part["check"] = dict(errors=[], strength=False, load=None, varying=[])
        raw = materials.get(tag)
        if not raw:
            row["errors"].append("Missing E, nu, cte.")
            continue
        try:
            card = Material.model_validate(raw)
            row["strength"] = bool(card.allowables)
            row["criteria"] = list(card.allowables)
            row["estimated"] = estimated(card)
            row["varying"] = varying_fields(card)
            temps = {r.K for r in card.rows}
            row["range"] = [min(temps), max(temps)]
            require(card.converted_reference_K in (None, reference), "Reload CTE for this reference.")
            if design is None:
                card.curves(np.unique([r.fraction for r in card.rows]), [reference])
            else:
                idx = np.flatnonzero(grid.entity == tag)
                require(idx.size, "No matching solid.")
                temperatures = snap.temperature[np.unique(snap.cells[idx])]
                fractions = np.unique(snap.fraction[idx])
                row["load"] = [float(temperatures.min()), float(temperatures.max())]
                row["uncovered"] = [k for k,limit in card.allowables.items() if not limit.covers(*row["load"])]
                row["strength"] = row["strength"] and not row["uncovered"]
                row["fractions"] = [float(fractions.min()), float(fractions.max())]
                card.curves(fractions, [reference, *row["load"]])
        except ValidationError as exc:
            for e in exc.errors()[:5]:
                row["errors"].append(".".join(map(str, e["loc"])) + " " + e["msg"][:150])
        except ValueError as exc:
            row["errors"].append(str(exc)[:220])
    return sorted(set(materials) - set(parts))


def varying_fields(card):
    extra = [k for k in card.orthotropic.model_dump()
             if len({getattr(r,k) for r in card.orthotropic_T}) > 1] if card.orthotropic else []
    return extra + [field for field in ("E_GPa", "nu", "cte_ppm")
            if any(len({getattr(r, field) for r in card.rows if r.fraction == v}) > 1
                   for v in {r.fraction for r in card.rows})]


def estimated(card):
    """Also flag legacy cards that predate structured evidence labels."""
    import re
    provenance = " ".join((card.name, card.source, *card.property_sources.values()))
    if any(item.grade in ("C", "D") for item in card.evidence.values()):
        return True
    return card.quality == "estimate" or bool(re.search(
        r"\b(demo|illustrative|proxy|estimated?|extrapolat\w*|assumed|placeholder)\b|示例|替代|估算|外推|假定",
        provenance, re.I))


def engineering_check(settings):
    if settings.basis != "engineering":
        return
    blocked = [str(tag) for tag, card in settings.materials.items() if estimated(card)]
    require(not blocked, "Replace illustrative or estimated inputs on solids " + ", ".join(blocked))
    require(settings.supports, "Specify mounting restraints.")
    for tag, card in settings.materials.items():
        require(card.converted_reference_K in (None, settings.reference_K), f"Solid {tag}: reload CTE.")
        card.curves(np.unique([r.fraction for r in card.rows]), [settings.reference_K])


def select_fields(card, varying, at_K, reference_K):
    """Freeze columns independently at a specified K, retaining fraction endpoints."""
    require(card.converted_reference_K in (None, reference_K), "Reload CTE for the selected reference.")
    fields = ("E_GPa", "nu", "cte_ppm")
    extra = tuple(card.orthotropic.model_dump()) if card.orthotropic_T else ()
    require(set(varying) <= set(fields+extra), "Unknown temperature property.")
    temperatures = sorted({r.K for r in card.rows})
    if len(temperatures) == 1:
        return card
    require(temperatures[0] <= reference_K <= temperatures[-1], "Reference outside table.")
    require(temperatures[0] <= at_K <= temperatures[-1], "Freeze temperature outside table.")
    rows = []
    provenance = dict(card.property_sources)
    for fraction in sorted({r.fraction for r in card.rows}):
        group = sorted((r for r in card.rows if r.fraction == fraction), key=lambda r:r.K)
        frozen = {k:float(np.interp(at_K, temperatures, [getattr(r,k) for r in group]))
                  for k in fields if k not in varying}
        if varying:
            rows += [r.model_copy(update=frozen) for r in group]
        else:
            rows.append(group[0].model_copy(update=dict(frozen, K=at_K)))
    data = card.model_dump()
    if extra:
        fixed = {k:float(np.interp(at_K,temperatures,[getattr(r,k) for r in card.orthotropic_T]))
                 for k in extra if k not in varying}
        directional = [r.model_copy(update=fixed) for r in card.orthotropic_T]
        data["orthotropic"] = directional[0].model_dump(exclude={"K"})
        data["orthotropic_T"] = directional if varying else []
    for key in fields+extra:
        provenance["selection." + key] = "vary" if key in varying else f"freeze {at_K:g} K"
    return Material.model_validate({**data, "rows": rows, "property_sources": provenance,
                                    "converted_reference_K": reference_K})
