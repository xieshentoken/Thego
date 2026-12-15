"""Convert the exact approved Thereg revision, using its stored SI units."""
import re

from optimizer.material_laws import Law
from .cards import CardError, parse_ref
from .client import approved_revisions
from .profiles import Draft, Profile, Supplier


# Units in the Thereg registry's stored values. Entries normally omit the unit.
STORED_UNITS = {
    "k": "W/(m·K)", "kInPlane": "W/(m·K)", "kThroughPlane": "W/(m·K)",
    "density": "kg/m³", "cp": "J/(kg·K)", "viscosity": "Pa·s", "E":"GPa",
    "nu": "1", "cte": "ppm/K", "yield": "MPa", "emissivity": "1",
    "blt": "mm", "contactResistance": "m²·K/W",
}


class MissingThermalData(ValueError):
    """Approved catalogue entry with no usable thermal data."""


def convert(result, registry, ref):
    card, rev = parse_ref(ref)
    material = result["material"]
    row = next((r for r in approved_revisions(result) if r["ref"] == ref), None)
    if not rev or not row or material["id"] != card.split("/")[0]:
        raise CardError("Choose an active, approved revision.")
    data = next(r for r in result["revisions"][card] if r["ref"] == ref)
    if (data.get("id") != card or data.get("hash") != row["hash"] or
            data.get("status") != "approved" or data.get("deleted") or data.get("rev", rev) != rev):
        raise CardError("The revision identity changed. Refresh Thereg.")
    title = row["title"] or {}
    name = title.get("en") or title.get("zh") or ref
    values = data["values"]
    if not isinstance(values, dict):
        raise CardError("Invalid Thereg properties.")
    for key in values.keys() & STORED_UNITS.keys():
        entry = values[key]
        if not isinstance(entry,dict) or entry.get("unit",STORED_UNITS[key])!=STORED_UNITS[key]:
            raise CardError(f"{key}: expected Thereg stored unit {STORED_UNITS[key]}.")
    properties, extra, laws = {}, {}, {}
    for key, field in (("E","E"), ("nu","nu"), ("cte","cte"), ("yield","yield"),
                       ("viscosity","mu"), ("kInPlane","kx"), ("kThroughPlane","kz")):
        if key not in values:
            continue
        entry = values[key]
        method = entry.get("method") or ""
        if not isinstance(method, str):
            raise CardError(f"{key} has an unknown measurement method.")
        attrs = {"source": f"{ref} · {method}" if method else ref}
        if key == "cte":
            if re.search(r"mean|average|secant|平均|割线",method,re.I):
                attrs["basis"]="secant"
                m=re.search(r"(?:from|自|始于)\s*(-?\d+(?:\.\d+)?)\s*(°?C|℃|K)\b",method,re.I)
                if m:
                    attrs["zero_K"]=float(m[1])+(0 if m[2].upper()=="K" else 273.15)
            else:
                attrs["basis"]="instantaneous"
        table=entry.get("table")
        if table is None:
            if field in {"mu","kx","kz"}:
                continue
            laws[field]=Law(kind="constant",value=entry["v"],**attrs)
        else:
            if table["x"]!="temperatureC":
                raise CardError(f"{key} depends on {table['x']}. Select an explicit fit.")
            laws[field]=Law(kind="table",points=[(p["x"]+273.15,p["v"]) for p in table["points"]],**attrs)
    if "kx" in laws:
        laws["ky"]=laws["kx"]
    for key, field in (("k", "k"), ("density", "rho"), ("cp", "cp")):
        if key not in values:
            continue
        value = values[key]
        table = value.get("table")
        if table is None:
            properties[field] = {"kind": "constant", "value": value["v"]}
        elif table["x"] == "temperatureC":
            properties[field] = {"kind": "table", "points": [
                [p["x"] + 273.15, p["v"]] for p in table["points"]]}
        else:
            raise CardError(f"{key} depends on {table['x']}. Specify a local fit.")
    for key, field in (("emissivity", "emissivity"), ("contactResistance", "R_contact"),
                       ("blt", "thickness_mm"), ("viscosity", "viscosity_Pa_s"),
                       ("kInPlane", "kx"), ("kThroughPlane", "kz")):
        if key in values:
            if field in laws or field=="viscosity_Pa_s" and "mu" in laws:
                continue
            if values[key].get("table") is not None:
                raise CardError(f"{key} requires a local fit.")
            extra[field] = values[key]["v"]
    if {"kx","kz"} & (extra.keys() | laws.keys()):
        if not {"kx", "kz"} <= (extra.keys() | laws.keys()):
            raise CardError("Both in-plane and through-plane conductivity are required.")
        if "kx" in extra:
            extra["ky"] = extra["kx"]
        if "kz" in extra:
            properties.setdefault("k", {"kind": "constant", "value": extra["kz"]})
    if not properties and not laws:
        raise MissingThermalData("No k, density or specific heat on this revision. Add a local supplement.")
    draft = Draft(name=name, kind=material["kind"], origin="Thereg", evidence=ref,
                  description="XY in-plane · Z through-plane" if "kx" in extra or "kx" in laws else "",
                  properties=properties, extra=extra, laws=laws)
    return Profile.create(draft, Supplier(registry=registry, ref=ref, hash=row["hash"], title=name))
