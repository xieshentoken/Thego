"""Read a bounded set of CSV tables. Preview only, no filesystem extraction."""

from __future__ import annotations

import base64
import csv
import io
from collections import defaultdict
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from pydantic import Field

from optimizer.material_laws import UNITS, Law
from optimizer.thermal_curves import Model

from .assignment import digest
from .profiles import EXTRAS, Draft, Profile

HEADERS = {
    "materials.csv": "material_id,name,kind,k_W_mK,rho_kg_m3,cp_J_kgK,E_GPa,nu,cte_ppm_K,cte_basis,cte_ref_K",
    "properties.csv": "material_id,property,T_K,fraction,value,unit",
    "correlations.csv": "material_id,property,model,Tref_K,Tmin_K,Tmax_K,a0,a1,a2,a3,unit",
    "plasticity.csv": "material_id,T_K,fraction,plastic_strain,yield_MPa",
    "composites.csv": "material_id,matrix_id,filler_id,model,d_um,R_dc,porosity_max",
    "sources.csv": "material_id,property,source,revision,method",
}
WIDE = {
    "k_W_mK": "k",
    "rho_kg_m3": "rho",
    "cp_J_kgK": "cp",
    "viscosity_Pa_s": "mu",
    "E_GPa": "E",
    "nu": "nu",
    "cte_ppm_K": "cte",
    "cte_ppm": "cte",
    "yield_MPa": "yield",
    "strength_MPa": "strength",
    "tensile_MPa": "tensile",
    "G_GPa": "G",
    "bulk_GPa": "bulk",
    **{k: k for k in EXTRAS if k != "viscosity_Pa_s"},
}
SCALE = {
    ("rho", "g/cm^3"): 1000,
    ("cp", "kJ/(kg*K)"): 1000,
    ("mu", "mPa*s"): 0.001,
    ("mu", "cP"): 0.001,
    ("E", "MPa"): 0.001,
    ("E", "Pa"): 1e-9,
    ("cte", "1/K"): 1e6,
}


class Tables(Model):
    files: dict[str, str] = Field(default_factory=dict, max_length=6)
    archive: str | None = Field(default=None, max_length=3000000)
    targets: dict[str, str] = Field(default_factory=dict, max_length=1000)
    duplicates: str = Field(default="skip", pattern="^(skip|version)$")
    confirm: str | None = None


def unpack(request):
    files = request.files.copy()
    if request.archive:
        if files:
            raise ValueError("Choose CSV files or one ZIP.")
        try:
            with ZipFile(
                io.BytesIO(base64.b64decode(request.archive, validate=True))
            ) as z:
                if (
                    len(z.infolist()) > 6
                    or sum(f.file_size for f in z.infolist()) > 6 * 1048576
                ):
                    raise ValueError("Too many or oversized CSV entries.")
                for f in z.infolist():
                    if (
                        f.filename not in HEADERS
                        or f.filename in files
                        or f.file_size > 1048576
                        or f.flag_bits & 1
                        or f.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    ):
                        raise ValueError(f"Invalid ZIP entry: {f.filename}")
                    files[f.filename] = z.read(f).decode("utf-8-sig")
        except (BadZipFile, EOFError) as exc:
            raise ValueError("Invalid material ZIP.") from exc
    if not files or files.keys() - HEADERS.keys():
        raise ValueError("Use named material CSV templates.")
    return files


def rows(name, text):
    if len(text.encode()) > 1048576:
        raise ValueError("Maximum 1 MiB per CSV.")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    headers = reader.fieldnames or []
    allowed = set(HEADERS[name].split(","))
    if name == "materials.csv":
        allowed.update(WIDE)
        allowed.update(("category", "source", "description"))
    if name == "properties.csv":
        allowed.update(("T_C", "mass_fraction", "volume_fraction"))
    if name == "correlations.csv":
        allowed.add("expression")
    if (
        not headers
        or len(headers) != len(set(headers))
        or ("material_id" not in headers and name != "materials.csv")
        or set(headers) - allowed
    ):
        raise ValueError(
            f"Check required or unmapped columns: {sorted(set(headers) - allowed)}"
        )
    for n, r in enumerate(reader, 1):
        if n > 1000 or None in r or None in r.values():
            raise ValueError(
                f"Line {reader.line_num}: wrong column count or over 1,000 rows."
            )
        if name == "materials.csv" and "material_id" not in headers:
            r["material_id"] = f"row-{reader.line_num}"
        yield reader.line_num, {k: v.strip() for k, v in r.items()}


def factor(key, unit):
    if key not in UNITS:
        raise ValueError(f"Unknown property {key}.")
    if unit == UNITS[key]:
        return 1
    if (key, unit) not in SCALE:
        raise ValueError(f"Supply {UNITS[key]} for {key} (got {unit}).")
    return SCALE[key, unit]


def prepare_tables(request, existing):
    files = unpack(request)
    latest = {
        p.name.casefold(): p for p in sorted(existing, key=lambda p: p.created_at)
    }
    by_id = {p.id: p for p in existing}
    cards, points, sources, refs = {}, defaultdict(list), {}, {}
    seen, updated, linked = set(), set(), set()
    axes, inputs = {}, defaultdict(list)
    name = "targets"
    line = 0
    try:
        if not request.targets and "materials.csv" not in files:
            needed = set()
            for name, content in files.items():
                for line, row in rows(name, content):
                    mid = row["material_id"]
                    if not mid or len(mid) > 160:
                        raise ValueError("Missing or invalid material ID.")
                    needed.add(mid)
            if not 0 < len(needed) <= 1000:
                raise ValueError("Choose 1–1,000 distinct material IDs.")
            return {
                "needs_targets": sorted(needed),
                "count": 0,
                "rows": [],
                "confirm": None,
            }, []
        for mid, uid in request.targets.items():
            p = by_id[uid]
            if p.name.casefold() in seen:
                raise ValueError("Use one target per material name.")
            seen.add(p.name.casefold())
            if p.laws.get("cte"):
                refs[mid] = (p.laws["cte"].basis, p.laws["cte"].zero_K)
            cards[mid] = {
                "category": p.category,
                "description": p.description,
                "name": p.name,
                "kind": p.kind,
                "evidence": p.evidence,
                "based_on": p.id,
                "laws": {k: v for k, v in p.definitions().items() if k != "plastic"},
                "recipe": p.recipe.copy(),
                "plastic": list(p.plastic),
            }
        for name in HEADERS:
            if name not in files:
                continue
            line = 1
            for line, r in rows(name, files[name]):
                mid = r["material_id"]
                if not mid or len(mid) > 160:
                    raise ValueError("Missing or invalid material ID.")
                if name == "materials.csv":
                    if mid in cards or r["name"].casefold() in seen:
                        raise ValueError("Duplicate ID or name.")
                    seen.add(r["name"].casefold())
                    cards[mid] = {
                        "name": r["name"],
                        "kind": r.get("kind") or "solid",
                        "category": r.get("category", ""),
                        "description": r.get("description", ""),
                        "evidence": r.get("source") or "CSV",
                        "laws": {},
                        "plastic": [],
                        "recipe": {},
                    }
                if mid not in cards:
                    raise ValueError(
                        f"Unknown material {mid}. Include materials.csv or select a version."
                    )
                fields = ", ".join(
                    f"{column}={x}"
                    for column, x in r.items()
                    if x and column != "material_id"
                )
                inputs[mid].append(f"{name} · {line} · {fields}")
                card = cards[mid]
                laws = card["laws"]
                key = r.get("property", "")
                if mid in request.targets:
                    linked.add(mid)
                    if name in {"properties.csv", "correlations.csv", "plasticity.csv"}:
                        prop = "plastic" if name == "plasticity.csv" else key
                        if (mid, prop) not in updated:
                            updated.add((mid, prop))
                            if prop == "plastic":
                                card["plastic"].clear()
                            else:
                                laws.pop(prop, None)
                    if name == "composites.csv":
                        raise ValueError(
                            "Define composite references together with materials.csv."
                        )
                if name in ("materials.csv", "composites.csv"):
                    for col, prop in WIDE.items():
                        if r.get(col):
                            if prop in laws:
                                raise ValueError(f"Conflicting {prop}.")
                            laws[prop] = Law(kind="constant", value=float(r[col]))
                    if name == "materials.csv":
                        refs[mid] = (r.get("cte_basis"), r.get("cte_ref_K"))
                    else:
                        if card["recipe"] or r["model"] not in ("hj", "dem", "grid"):
                            raise ValueError(
                                "Choose one composite model (hj, dem, grid)."
                            )
                        card["recipe"] = {
                            k: r[k] for k in ("matrix_id", "filler_id", "model")
                        }
                elif name == "properties.csv":
                    if bool(r.get("T_K")) == bool(r.get("T_C")):
                        raise ValueError("Supply T_K or T_C.")
                    t = float(r["T_K"]) if r.get("T_K") else float(r["T_C"]) + 273.15
                    y = float(r["value"]) * factor(key, r["unit"])
                    dims = [
                        k
                        for k in ("fraction", "mass_fraction", "volume_fraction")
                        if r.get(k)
                    ]
                    if (
                        len(dims) > 1
                        or dims
                        and axes.setdefault((mid, key), dims[0]) != dims[0]
                    ):
                        raise ValueError(
                            "Choose one consistent concentration or fraction axis."
                        )
                    node = (t, float(r[dims[0]]), y) if dims else (t, y)
                    group = points[mid, key]
                    if group and (
                        len(group[-1]) != len(node)
                        or any(p[:-1] == node[:-1] for p in group)
                    ):
                        raise ValueError(
                            f"Duplicate or inconsistent {key} coordinates."
                        )
                    group.append(node)
                elif name == "correlations.csv":
                    if key in laws or (mid, key) in points:
                        raise ValueError(f"Conflicting {key}.")
                    co = [r.get(f"a{i}") for i in range(4)]
                    while co and not co[-1]:
                        co.pop()
                    scale = factor(key, r["unit"])
                    coeff = [
                        float(v)
                        * (scale if r["model"] == "polynomial" or i == 0 else 1)
                        for i, v in enumerate(co)
                    ]
                    if r.get("expression") and scale != 1:
                        raise ValueError("Use canonical units in custom expressions.")
                    laws[key] = Law(
                        kind=r["model"],
                        expression=r.get("expression") or None,
                        range_K=(float(r["Tmin_K"]), float(r["Tmax_K"])),
                        reference_K=float(r["Tref_K"]) if r.get("Tref_K") else None,
                        coefficients=coeff,
                    )
                elif name == "plasticity.csv":
                    card["plastic"].append(
                        (
                            float(r["T_K"]) if r.get("T_K") else None,
                            float(r["fraction"]) if r.get("fraction") else None,
                            float(r["plastic_strain"]),
                            float(r["yield_MPa"]),
                        )
                    )
                else:
                    if (mid, key) in sources or not r["source"]:
                        raise ValueError("Missing or duplicate source.")
                    sources[mid, key] = " · ".join(
                        r[k] for k in ("source", "revision", "method") if r.get(k)
                    )
        if linked != request.targets.keys():
            raise ValueError("A target has no corresponding rows.")
        for (mid, key), p in points.items():
            name, line = "properties.csv", mid + " / " + key
            if key in cards[mid]["laws"]:
                raise ValueError(f"Conflicting {key}.")
            cards[mid]["laws"][key] = (
                Law(kind="table", points=p)
                if len(p[0]) == 2
                else Law(kind="grid", grid=p, axis=axes[mid, key])
            )
        for (mid, key), source in sources.items():
            name, line = "sources.csv", mid
            if key:
                cards[mid]["laws"][key] = cards[mid]["laws"][key].model_copy(
                    update={"source": source}
                )
            else:
                cards[mid]["evidence"] = source
        report, created, ids = [], {}, {}
        for mid, c in cards.items():
            name, line = "materials.csv", mid
            if "cte" in c["laws"]:
                basis, zero = refs.get(mid, (None, None))
                if (
                    basis not in ("instantaneous", "secant")
                    or basis == "secant"
                    and not zero
                ):
                    raise ValueError("Specify CTE basis and secant reference.")
                c["laws"]["cte"] = Law.model_validate(
                    {
                        **c["laws"]["cte"].model_dump(),
                        "basis": basis,
                        "zero_K": float(zero) if zero else None,
                    }
                )
            old = by_id.get(c.get("based_on")) or latest.get(c["name"].casefold())
            skip = old and mid not in request.targets and request.duplicates == "skip"
            if old:
                if old.kind != c["kind"]:
                    raise ValueError("Duplicate name with incompatible phase.")
                c["based_on"] = old.id
            draft = Draft(**c, origin="CSV")
            report.append(
                {
                    "line": mid,
                    "inputs": inputs[mid],
                    "name": draft.name,
                    "draft": draft.model_dump(mode="json"),
                    "action": "skip" if skip else "version" if old else "create",
                    "changed": sorted(k for m, k in updated if m == mid),
                    "latest": latest[c["name"].casefold()].id if old else None,
                }
            )
            if skip:
                ids[mid] = old.id
            else:
                created[mid] = Profile.create(draft, None)
                ids[mid] = created[mid].id
        for mid, p in created.items():
            if p.recipe and mid not in request.targets:
                name, line = "composites.csv", mid
                for key in ("matrix_id", "filler_id"):
                    target = p.recipe[key]
                    if cards[target]["recipe"] or cards[target]["kind"] != "solid":
                        raise ValueError("Choose a single-phase solid component.")
                    p.recipe[key] = ids[target]
        if not report:
            raise ValueError("No materials.")
    except (ValueError, KeyError, TypeError, csv.Error) as exc:
        raise ValueError(f"{name} · {line}: {exc}") from exc
    token = (
        digest([files, request.targets, request.duplicates, report])
        if created
        else None
    )
    return {
        "rows": report,
        "count": len(created),
        "confirm": token,
        "units": UNITS,
    }, list(created.values())
