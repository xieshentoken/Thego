"""Card catalogue, archiving, CSV preview and confirmed, collision-checked import."""
import csv
import hashlib
import io
import json
from typing import Literal

from fastapi import HTTPException, Query
from pydantic import Field, ValidationError

from gui.cases import CASE_LOCK, atomic_json
from .import_tables import Tables, prepare_tables, HEADERS
from .profile_store import ProfileStore
from .profiles import Draft, EXTRAS, Model, Profile, SourceRevision
from .supplements import EstimateRequest, composite_draft, references
from .screening import screening_cards
from .supplier import MissingThermalData, convert

COLUMNS = {"name": "name", "category": "category", "kind": "kind", "source": "source",
           "description": "description", "k_W_mK": "k", "rho_kg_m3": "rho", "cp_J_kgK": "cp",
           "rho_g_cm3": "rho", "cp_kJ_kgK": "cp", **{k: k for k in EXTRAS}}
FACTORS = {"rho_g_cm3": 1000, "cp_kJ_kgK": 1000}


class Batch(Model):
    text: str = Field(max_length=1_048_576)
    ignored: list[str] = Field(default_factory=list, max_length=60)
    mapping: dict[str, str] | None = None
    duplicates: Literal["skip", "version"] = "skip"
    confirm: str | None = None


def preview(batch, existing):
    reader = csv.reader(io.StringIO(batch.text.lstrip("\ufeff"), newline=""), strict=True)
    headers = [v.strip() for v in next(reader, [])]
    if not headers or len(headers) > 60 or not all(headers) or len(set(headers)) != len(headers):
        raise ValueError("Use 1–60 distinct, nonempty column names.")
    mapping = batch.mapping
    if mapping is None:
        return {"headers": headers, "fields": COLUMNS, "units": EXTRAS}
    if not set(mapping) <= set(headers) or not set(mapping.values()) <= set(COLUMNS):
        raise ValueError("Review column mappings.")
    if set(headers) - mapping.keys() - set(batch.ignored):
        raise ValueError("Map each column or explicitly confirm ignored columns.")
    fields = [COLUMNS[v] for v in mapping.values()]
    if "name" not in fields or len(set(fields)) != len(fields):
        raise ValueError("Map name and use each field once.")
    latest = {p.name.casefold(): p for p in sorted(existing, key=lambda p: p.created_at)}
    seen, rows, profiles = set(), [], []
    for line in reader:
        if not line:
            continue
        if len(rows) >= 1000:
            raise ValueError("Import at most 1,000 rows at a time.")
        status = {"line": reader.line_num}
        rows.append(status)
        try:
            if len(headers) != len(line):
                raise ValueError("Wrong number of columns.")
            raw = {mapping[key]: v.strip() for key, v in zip(headers, line) if key in mapping and v.strip()}
            name = raw.pop("name", "")
            status["name"] = name
            key = name.casefold()
            if key in seen:
                raise ValueError("Duplicate name in this file.")
            seen.add(key)
            old = latest.get(key)
            attrs = {k: raw.pop(k) for k in ("kind", "category", "description") if k in raw}
            evidence = raw.pop("source", "CSV")
            values = {COLUMNS[k]: float(v) * FACTORS.get(k, 1) for k, v in raw.items()}
            props = {k: dict(kind="constant", value=values.pop(k)) for k in ("k", "rho", "cp") if k in values}
            draft = Draft(name=name, origin="CSV", evidence=evidence, properties=props, extra=values,
                          based_on=old.id if old else None, **attrs)
            if old and batch.duplicates == "version" and (old.kind != draft.kind or old.supplier):
                raise ValueError("Rename this material to keep its source and kind separate.")
            action = batch.duplicates if old else "create"
            status.update(action=action, draft=draft.model_dump())
            if action != "skip":
                profiles.append(Profile.create(draft, None))
        except ValidationError as exc:
            issue = exc.errors()[0]
            status["error"] = f"{'.'.join(map(str, issue['loc']))} {issue['msg']}"
        except ValueError as exc:
            status["error"] = str(exc)[:200]
    valid = bool(profiles) and not any("error" in r for r in rows)
    digest = hashlib.sha256(json.dumps([batch.model_dump(exclude={"confirm"}), rows], sort_keys=True).encode()).hexdigest() if valid else None
    return {"rows": rows, "confirm": digest, "count": len(profiles)}, profiles


def add_catalogue(router, root, viewer, invoke, get):
    def cards(store):
        records = []
        for profile_id in store.ids():
            try:
                records.append(store.get(profile_id))
            except (ValueError, OSError) as exc:
                raise HTTPException(422, f"Cannot read material card {profile_id}. Check the file.") from exc
        return sorted(records, key=lambda p: p.created_at, reverse=True)

    @router.get("/library")
    def library():
        with CASE_LOCK:
            store = ProfileStore(root())
            return {"cards": cards(store), "archived": sorted(store.archived()), "units": EXTRAS}

    @router.get("/library/screening")
    def screening(reference_K: float = Query(gt=0, allow_inf_nan=False)):
        with CASE_LOCK:
            store = ProfileStore(root())
            records, archived = cards(store), store.archived()
        return screening_cards(records, archived, reference_K)

    @router.put("/library/{profile_id}/archive")
    def archive(profile_id: str, archived: bool):
        with CASE_LOCK:
            item = get(profile_id)
            store = ProfileStore(root())
            ids = store.archived()
            (ids.add if archived else ids.discard)(item.id)
            atomic_json(store.directory.parent / "archive.json", sorted(ids))
            return {"archived": archived}

    @router.get("/library/references")
    def reference_drafts():
        return [card.model_dump(mode="json", exclude_none=True) for card in references()]

    @router.post("/library/composite")
    def preview_composite(body: EstimateRequest):
        try:
            with CASE_LOCK:
                result = composite_draft(body, ProfileStore(root()))
            return result.model_dump(mode="json", exclude_none=True)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Refresh the constituent list.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/library/templates")
    def templates():
        return HEADERS

    @router.post("/library/tables")
    def import_tables(batch: Tables):
        return import_batch(batch)

    @router.post("/library/csv")
    def import_csv(batch: Batch):
        return import_batch(batch)

    def import_batch(batch):
        with CASE_LOCK:
            store = ProfileStore(root())
            try:
                if isinstance(batch, Tables):
                    if store.archived().intersection(batch.targets.values()):
                        raise ValueError("Choose an active material version.")
                    report, items = prepare_tables(batch, cards(store))
                elif batch.mapping is None:
                    return preview(batch, [])
                else:
                    report, items = preview(batch, cards(store))
            except (ValueError, csv.Error) as exc:
                raise HTTPException(422, str(exc)) from exc
            if batch.confirm is not None:
                if batch.confirm != report["confirm"]:
                    raise HTTPException(409, "The data or library changed. Preview again.")
                written = []
                try:
                    for item in items:
                        store.save(item)
                        written.append(item.id)
                except OSError as exc:
                    for key in written:
                        (store.directory / f"{key}.json").unlink()
                    raise HTTPException(500, "Could not save the batch.") from exc
                return {"created": written}
            return report

    @router.get("/library/thereg")
    def browse(q: str = ""):
        config, client = viewer()
        rows = invoke(client.search, q.strip()[:200])
        return {"registry": config.url, "materials": [
            {"id": m["id"], "name": m.get("name"), "kind": m["kind"]}
            for row in rows if isinstance(row, dict) and isinstance(m := row.get("material"), dict)
            and m.get("kind") in ("solid", "fluid") and isinstance(m.get("id"), str)]}

    @router.post("/library/thereg")
    def fetch(source: SourceRevision, save: bool = False):
        config, client = viewer()
        if config.url != source.registry:
            raise HTTPException(409, "The connection changed. Refresh Thereg.")
        result = invoke(client.material, source.ref.split("/")[0])
        try:
            card = invoke(convert, result, config.url, source.ref)
        except MissingThermalData as exc:
            if save:
                raise HTTPException(422, str(exc)) from exc
            return {"unavailable": str(exc)}
        except (TypeError, KeyError, ValueError, AttributeError, OverflowError) as exc:
            raise HTTPException(422, "Invalid Thereg properties. Check units, ranges and required fields.") from exc
        if card.supplier.hash != source.hash:
            raise HTTPException(409, "Revision changed. Refresh Thereg.")
        if save:
            with CASE_LOCK:
                store = ProfileStore(root())
                archived = store.archived()
                for old in cards(store):
                    if old.origin == "Thereg" and old.supplier == card.supplier and old.id not in archived:
                        return old
                store.save(card)
        return card
