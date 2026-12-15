"""Local workbench endpoints for importing material values from Thereg."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from gui.cases import CASE_LOCK, atomic_json, require_workbench_origin

from . import settings
from .cards import CardError
from .client import LOOPBACK, RegistryClient, RegistryError, approved_revisions
from .profile_routes import add_profile_routes
from .profiles import Supplier
from .snapshots import PLUGIN_ID

API = "/api/plugins/thermal_registry"


class SettingsBody(BaseModel):
    url: str = Field(max_length=500)
    token: str = ""
    clear_token: bool = False


def require_local(request: Request) -> None:
    try:
        host = request.url.hostname
    except ValueError:
        host = None
    if host not in LOOPBACK or request.client is None or request.client.host not in LOOPBACK:
        raise HTTPException(403, "Open Thego on this computer to use Thereg.")
    require_workbench_origin(request)


def create_router(root: Callable[[], Path]) -> APIRouter:
    router = APIRouter(prefix=API, dependencies=[Depends(require_local)])

    def state() -> Path:
        return root() / ".plugin-state" / PLUGIN_ID

    def invoke(fn, *args):
        try:
            return fn(*args)
        except RegistryError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except CardError as exc:
            raise HTTPException(422, str(exc)) from exc

    def connection() -> settings.Connection:
        return invoke(settings.load, state() / "settings.json")

    def viewer() -> tuple[settings.Connection, RegistryClient]:
        config = connection()
        if not config.url or not config.token:
            raise HTTPException(422, "Set the Thereg URL and Viewer token first.")
        client = RegistryClient(config.url, config.token)
        invoke(client.viewer)
        return config, client

    @router.get("/settings")
    def get_settings() -> dict:
        return connection().public()

    @router.put("/settings")
    def put_settings(body: SettingsBody) -> dict:
        if settings.managed():
            raise HTTPException(409, "This connection is set by the Thego environment.")
        with CASE_LOCK:
            path = state() / "settings.json"
            current = connection()
            updated = invoke(settings.Connection.create, body.url.strip(), body.token.strip())
            if not body.clear_token and not updated.token and updated.url == current.url:
                updated = current
            elif body.clear_token:
                updated = settings.Connection(updated.url)
            try:
                path.parent.parent.mkdir(mode=0o700, exist_ok=True)
                path.parent.mkdir(mode=0o700, exist_ok=True)
                atomic_json(path, settings.serialize(updated))
            except OSError as exc:
                raise HTTPException(500, "The Thereg connection could not be saved locally.") from exc
        return updated.public()

    @router.get("/connection")
    def check_connection() -> dict:
        viewer()
        return {"role": "viewer"}

    @router.get("/search")
    def search(q: str = "") -> dict:
        _, client = viewer()
        items = invoke(client.search, q.strip()[:200])
        materials = [item.get("material") for item in items if isinstance(item, dict)]
        materials = [item for item in materials if isinstance(item, dict)
                     and item.get("kind") == "solid" and isinstance(item.get("id"), str)]
        return {"materials": [{"id": item["id"], "name": item.get("name")} for item in materials[:50]],
                "more": len(materials) > 50}

    @router.get("/materials/{material_id}")
    def material(material_id: str) -> dict:
        config, client = viewer()
        return {"registry": config.url, "revisions": invoke(approved_revisions, invoke(client.material, material_id))}

    @router.post("/resolve", include_in_schema=False)
    def resolve():
        raise HTTPException(410, "Select a local material card to apply thermal properties.")

    def supplier_for(ref: str) -> Supplier:
        connection, client = viewer()
        return Supplier(registry=connection.url, **invoke(client.approved_index, ref))

    add_profile_routes(router, root, supplier_for, viewer, invoke)
    return router


def install(app: FastAPI, root: Callable[[], Path]) -> None:
    app.include_router(create_router(root))
    app.mount("/plugins/thermal_registry/static", StaticFiles(directory=Path(__file__).with_name("static")),
              name=PLUGIN_ID)
