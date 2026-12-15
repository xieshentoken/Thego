"""Read-only Thereg JSON API."""
from __future__ import annotations

import http.client
import json
import re
from urllib.parse import quote, urlencode, urlsplit

from .cards import CardError, MATERIAL_ID_RE, SHA256_RE, parse_ref

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_RESPONSE = 32 * 1024 * 1024
TOKEN = re.compile(r"[A-Za-z0-9._~-]{1,500}")


class RegistryError(ValueError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def active_card_ids(result: dict) -> set[str]:
    effective, suspended, heads = (result.get(key) for key in ("effectiveRefs", "suspended", "cards"))
    if not isinstance(effective, dict) or not isinstance(suspended, dict) or not isinstance(heads, list):
        raise RegistryError("Thereg returned invalid card availability data.")
    return {card["id"] for card in heads if isinstance(card, dict) and isinstance(card.get("id"), str)
            and card.get("status") != "retired" and card["id"] in effective and card["id"] not in suspended}


def approved_revisions(result: dict) -> list[dict]:
    effective = active_card_ids(result)
    revisions = result.get("revisions")
    if not isinstance(revisions, dict):
        raise RegistryError("Thereg returned an invalid revision list.")
    return [{"ref": item["ref"], "title": item.get("title"), "hash": item.get("hash")}
            for card_id, items in revisions.items() if card_id in effective and isinstance(items, list)
            for item in items if isinstance(item, dict) and item.get("status") == "approved"
            and not item.get("deleted") and isinstance(item.get("ref"), str)
            and item["ref"].startswith(f"{card_id}@")]


def base_url(value: str) -> str:
    try:
        address = urlsplit(value)
        host, port = address.hostname, address.port
    except ValueError as exc:
        raise RegistryError("Enter a valid Thereg URL.", 422) from exc
    if (address.scheme not in ("http", "https") or not host or address.username is not None
            or address.query or address.fragment or port == 0
            or any(c.isspace() or c == "\\" for c in value)
            or any(segment in (".", "..") for segment in address.path.split("/"))):
        raise RegistryError("Enter a Thereg HTTP(S) base URL without credentials, a query or a fragment.", 422)
    if address.scheme == "http" and host not in LOOPBACK:
        raise RegistryError("Thereg requires HTTPS for connections outside this computer.", 422)
    authority = f"[{host}]" if ":" in host else host
    default = 443 if address.scheme == "https" else 80
    if port is not None and port != default:
        authority += f":{port}"
    return f"{address.scheme}://{authority}{address.path.rstrip('/')}"


class RegistryClient:
    def __init__(self, url: str, token: str):
        self.address = urlsplit(base_url(url))
        self.token = token

    def get(self, path: str, **query):
        """Make a bounded request directly to the configured server. Redirects stop here."""
        cls = http.client.HTTPSConnection if self.address.scheme == "https" else http.client.HTTPConnection
        connection = cls(self.address.hostname, self.address.port, timeout=8)
        target = self.address.path + path + ("?" + urlencode(query) if query else "")
        try:
            connection.request("GET", target, headers={"Accept": "application/json",
                                                        "Authorization": f"Bearer {self.token}"})
            with connection.getresponse() as response:
                status = response.status
                if status == 200:
                    body = response.read(MAX_RESPONSE + 1)
                    if len(body) > MAX_RESPONSE:
                        raise RegistryError("Thereg returned more than 32 MiB.")
                    return json.loads(body)
        except (OSError, http.client.HTTPException, UnicodeError, json.JSONDecodeError) as exc:
            raise RegistryError("Could not read a JSON response from Thereg. Check the address and connection.") from exc
        finally:
            connection.close()
        if status in (401, 403):
            raise RegistryError("Thereg refused the Viewer token. Check that the token is valid.", 424)
        if status == 404:
            raise RegistryError("Thereg did not find the requested material or revision.", 404)
        if 300 <= status < 400:
            raise RegistryError("Thereg redirected the request. Use its final URL in settings.")
        raise RegistryError(f"Thereg returned HTTP {status}.")

    def viewer(self) -> None:
        identity = self.get("/api/me")
        if not isinstance(identity, dict) or identity.get("role") != "viewer" or identity.get("via") != "token":
            raise RegistryError("Use a Thereg Viewer API token for material import.", 424)

    def search(self, query: str) -> list:
        items = self.get("/api/materials", q=query, view="active")
        if not isinstance(items, list):
            raise RegistryError("Thereg returned an invalid material list.")
        return items

    def material(self, material_id: str) -> dict:
        if not MATERIAL_ID_RE.fullmatch(material_id):
            raise CardError("Choose a valid material ID.")
        result = self.get(f"/api/materials/{quote(material_id)}")
        material = result.get("material") if isinstance(result, dict) else None
        if not isinstance(material, dict) or material.get("id") != material_id:
            raise RegistryError("Thereg returned an invalid material record.")
        return result

    def approved_index(self, ref: str) -> dict:
        card_id, rev = parse_ref(ref)
        if rev is None:
            raise CardError("Choose an exact material card revision.")
        result = self.material(card_id.split("/")[0])
        if result["material"].get("kind") != "solid":
            raise CardError("Choose a solid material reference.")
        index = next((item for item in approved_revisions(result) if item["ref"] == ref), None)
        if not index:
            raise CardError("Choose an approved, active material card.")
        if not isinstance(index["hash"], str) or not SHA256_RE.fullmatch(index["hash"]):
            raise CardError("The Thereg index has no valid revision hash.")
        title = index["title"]
        name = (title.get("en") or title.get("zh")) if isinstance(title, dict) else None
        return {"ref": ref, "hash": index["hash"], "title": name or ref}
