"""Identifiers for approved Thereg index entries."""
import re

ID = r"[a-z0-9][a-z0-9-]{0,63}"
CARD_ID_RE = re.compile(rf"^({ID})/({ID})$")
CARD_REF_RE = re.compile(rf"^({ID})/({ID})@([1-9][0-9]*)$")
MATERIAL_ID_RE = re.compile(rf"^{ID}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class CardError(ValueError):
    """A card reference, payload or hash that cannot be trusted or used."""


def parse_ref(ref: str) -> tuple[str, int | None]:
    """'material/variant@rev' -> ('material/variant', rev); 'material/variant' -> (id, None)."""
    if isinstance(ref, str):
        if m := CARD_REF_RE.match(ref):
            return f"{m[1]}/{m[2]}", int(m[3])
        if m := CARD_ID_RE.match(ref):
            return ref, None
    raise CardError(f"'{ref}' is not a card reference (material/variant or material/variant@rev).")
