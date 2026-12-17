"""Read-only conductivity snapshots for local path comparisons."""
from math import isfinite

from .profiles import Profile


def screening_cards(cards: list[Profile], archived: set[str], temperature: float) -> dict:
    usable, skipped = [], []
    for card in cards:
        if card.kind != "solid" or card.id in archived:
            continue
        item = dict(id=card.id, name=card.name, category=card.category)
        laws = card.definitions()
        axes = ("kx", "ky", "kz")
        keys = axes if any(k in laws for k in axes) else ("k",)
        try:
            if not all(k in laws for k in keys):
                raise ValueError("Missing conductivity or incomplete XYZ values.")
            values = [laws[k].at(temperature) for k in keys]
            if any(v is None or not isfinite(v) or v <= 0 for v in values):
                raise ValueError("Expected positive conductivity.")
            # A matrix property is distinct from a calibrated composite law.
            matrix = bool({"k_d", "k_sample", "R_dc", "rho_d"} & laws.keys() or card.recipe)
            usable.append(dict(item, xyz=values if len(values) == 3 else values * 3,
                               tim={k: laws[k].at(temperature) for k in ("R_contact", "thickness_mm") if k in laws},
                               matrix=matrix, varying=any(laws[k].kind != "constant" for k in keys)))
        except (ArithmeticError, ValueError) as exc:
            skipped.append(dict(item, reason=str(exc)))
    return dict(cards=usable, skipped=skipped, reference_K=temperature)
