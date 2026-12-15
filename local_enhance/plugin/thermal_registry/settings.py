"""Keep the connection and credential together outside STEP cases."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from .client import TOKEN, RegistryError, base_url


@dataclass(frozen=True)
class Connection:
    url: str = ""
    token: str = ""

    @classmethod
    def create(cls, url: str, token: str) -> Connection:
        if not isinstance(url, str) or not isinstance(token, str) or (token and (not url or not TOKEN.fullmatch(token))):
            raise RegistryError("Enter a Thereg URL and a valid API token.", 422)
        return cls(base_url(url) if url else "", token)

    def public(self) -> dict:
        return {"url": self.url, "token_set": bool(self.token), "managed": managed()}


def managed() -> bool:
    return "THEGO_REGISTRY_URL" in os.environ or "THEGO_REGISTRY_TOKEN" in os.environ


def load(path: Path) -> Connection:
    if managed():
        return Connection.create(os.environ.get("THEGO_REGISTRY_URL", ""), os.environ.get("THEGO_REGISTRY_TOKEN", ""))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Connection.create(data["url"], data["token"])
    except FileNotFoundError:
        return Connection()
    except (OSError, TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RegistryError("The saved Thereg connection could not be read.") from exc


def serialize(connection: Connection) -> dict:
    return asdict(connection)
