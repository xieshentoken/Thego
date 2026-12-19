"""Mechanical CSV adapter. Validate a whole batch before publishing immutable files."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException, Request
from pydantic import Field

from optimizer.mechanics import card_csv, references
from optimizer.mechanics.model import Input, Material
from .cases import require_workbench_origin


class CsvBatch(Input):
    csv: str = Field(max_length=4_000_000)
    confirm: list[str] | None = Field(None, max_length=100)


def publish(folder, batch, fingerprint):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp:
        pending = []
        for key, raw in batch.items():
            dest = folder / (key + ".json")
            if dest.is_symlink() or (dest.exists() and fingerprint(json.loads(dest.read_bytes())) != key):
                raise ValueError("Changed mechanical card. Nothing added.")
            if not dest.exists():
                src = Path(temp) / key
                src.write_text(json.dumps(raw, ensure_ascii=False, allow_nan=False))
                src.chmod(0o600)
                pending.append((src, dest))
        added = []
        try:
            for src, dest in pending:
                os.link(src, dest)
                added.append((src, dest))
        except OSError:
            for src, dest in added:
                if src.samefile(dest):
                    dest.unlink()
            raise
        return len(added)


def register(api, cards_path, read_cards, fingerprint, lock):
    @api.get("/references")
    def references_csv():
        return dict(csv=card_csv.encode(references.library().values()), coupons=references.COUPONS)

    @api.post("/export-csv")
    def export_card(card: Material, request: Request):
        require_workbench_origin(request)
        return {"csv": card_csv.encode([card])}

    @api.post("/import-csv")
    def import_csv(body: CsvBatch, request: Request):
        require_workbench_origin(request)
        try:
            batch = {}
            for card in card_csv.decode(body.csv):
                raw = card.model_dump(mode="json")
                batch[fingerprint(raw)] = raw
            added = 0
            if body.confirm is not None:
                if body.confirm != list(batch):
                    raise HTTPException(409, "CSV changed. Preview again.")
                with lock:
                    existing = read_cards()
                    pending = {k: v for k, v in batch.items() if k not in existing}
                    if pending:
                        added = publish(cards_path(current=True), pending, fingerprint)
            return dict(cards=batch, added=added)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "Unable to publish mechanical revisions.") from exc
