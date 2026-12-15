"""Opt-in references and unsaved drafts. Never infer a grade from a part name."""
from pydantic import Field

from optimizer.material_laws import Binding, Law
from optimizer.mechanics.composite import KEYS, estimate
from optimizer.thermal_curves import Model, Positive
from .assignment import digest
from .profiles import Draft

PACKAGE = "https://pmc.ncbi.nlm.nih.gov/articles/PMC12669554/ Table 1"
POLYMERS = "https://www.mdpi.com/2073-4360/13/5/807 Table 1"
BOARD = "https://www.mdpi.com/2227-7390/10/17/3055 Table 2"


def references():
    """Mechanical values are isotropic approximations. No inferred yield or creep."""
    def card(name, e, nu, alpha, note, ref, **extra):
        evidence = f"Literature reference · {ref}. {note} Linear CTE assumed constant."
        values = {"E": e, "nu": nu, "cte": alpha, **extra}
        laws = {k: Law(kind="constant", value=v, source=evidence,
                       basis="instantaneous" if k == "cte" else None)
                for k, v in values.items()}
        return Draft(name=name+" · Literature", category="Packaging references",
                     evidence=evidence, description=note, laws=laws)
    return [
        card("FR-4 · Room temperature", 22.4, 0.39, 13.62,
             "E at 30 °C, CTE at 27 °C. Isotropic bare board estimate. Check stack-up and copper coverage.",
             BOARD, k=0.29, rho=1820, cp=840),
        card("SnAg · Bump", 55, 0.37, 21, "Elastic alloy only. Excludes creep and fatigue.", PACKAGE),
        card("Underfill + bumps · Effective layer", 9, 0.35, 11,
             "T-Underfill in a TFT-FOPLP stack. Includes the bump array. Avoid double counting.", PACKAGE),
        card("Epoxy mould compound · Below Tg", 25, 0.3, 9,
             "Below glass transition only. Verify the grade and Tg before use.", PACKAGE),
        card("Polyimide · Film", 5.2, 0.3, 3.1, "PI in a TFT-FOPLP stack.", PACKAGE),
        card("Epoxy · TIM matrix", 3.45, 0.32, 55,
             "Unfilled polymer. A filled adhesive needs its own properties.", POLYMERS, k=0.185),
        card("Silicone · TIM matrix", 0.028, 0.47, 270,
             "Unfilled matrix. Excludes grease, filled pads and contact behaviour.", POLYMERS, k=0.2),
        card("TPU · Polymer", 0.0035, 0.49, 190,
             "Unfilled polymer. Check near-incompressibility and grade.", POLYMERS, k=0.22),
        card("HDPE · Polymer", 0.45, 0.46, 150,
             "Generic polymer. Verify connector grade and service temperature.", POLYMERS, k=0.8),
    ]


class EstimateRequest(Model):
    matrix: str = Field(pattern=r"^[0-9a-f]{32}$")
    particle: str = Field(pattern=r"^[0-9a-f]{32}$")
    low: Positive
    high: Positive
    zero: Positive


def composite_draft(req, store):
    ids = {req.matrix, req.particle}
    if len(ids) != 2 or ids & store.archived():
        raise ValueError("Choose two different active solid cards.")

    def inputs(card):
        if card.kind != "solid" or not set(KEYS) <= card.laws.keys():
            raise ValueError("Each solid needs E, nu and CTE.")
        signature = digest(card.model_dump(mode="json"))
        return {k: Binding(key=k, profile_id=card.id, digest=signature, label=card.name,
                           role="heatsink", law=card.laws[k],
                           mode="constant" if card.laws[k].kind == "constant" else "vary")
                for k in KEYS}

    cu, diamond = store.get(req.matrix), store.get(req.particle)
    a, b = inputs(cu), inputs(diamond)
    stamp = (f"Mori–Tanaka / Levin estimate · matrix {cu.id} ({a['E'].digest}) · "
             f"particle {diamond.id} ({b['E'].digest}) · secant at {req.zero:g} K")
    laws = estimate(a, b, req.low, req.high, req.zero, stamp)
    return Draft(name=f"Cu / diamond · Estimate · {cu.id[:6]} + {diamond.id[:6]}",
                 category="Composite mechanics", laws=laws,
                 description="0–80% composite plus a separate 100% insert. Spherical, perfectly bonded inclusions. High fractions require calibration.",
                 evidence=f"{stamp}. {cu.name} + {diamond.name}. Isotropic estimate only. "
                          "https://www.mdpi.com/2073-4360/12/2/286 · https://www.mdpi.com/2075-4701/12/8/1335")
