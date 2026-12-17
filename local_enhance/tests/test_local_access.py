import asyncio

from fastapi.testclient import TestClient

from gui import local_access
from gui.server import app

URL = "http://127.0.0.1:8766"


def test_envelope(monkeypatch):
    c = TestClient(app, base_url=URL)
    for host in local_access.HOSTS:
        assert TestClient(app, base_url=f"http://{host}:8766").get("/").status_code == 200
    for host in ("example.invalid", "localhost:1234", "localhost", "testserver"):
        assert c.get("/", headers={"Host": host}).status_code == 400
    monkeypatch.delenv("THEGO_LOCAL_TOKEN", raising=False)
    for headers in ({}, {"Origin": "null"}, {"Origin": "https://localhost"},
                    {"Referer": URL + ".example/"}, {"Origin": URL + "0"}):
        assert c.post("/missing", headers=headers).status_code == 403
    token = "a" * 32
    monkeypatch.setenv("THEGO_LOCAL_TOKEN", token)
    for headers in ({"Origin": URL}, {"Referer": URL + "/"}, {"X-Thego-Token": token}):
        assert c.post("/missing", headers=headers).status_code == 404
    assert c.post("/missing", headers={"X-Thego-Token": token, "Origin": "null"}).status_code == 403
    assert c.post("/api/cad/import", headers={"Origin": URL, "Content-Length": str(66*1024**2)}).status_code == 413
    monkeypatch.setattr(local_access, "body_limit", lambda _: 3)
    assert c.post("/api/preview", headers={"Origin": URL}, content=iter([b"abc", b"de"])).status_code == 413


def test_reject_before_receive_on_every_write():
    async def receive():
        raise AssertionError("read before origin check")

    async def check():
        statuses = []
        async def send(msg):
            if "status" in msg:
                statuses.append(msg["status"])
        for path, methods in app.openapi()["paths"].items():
            for method in {"post", "put", "patch", "delete"} & methods.keys():
                await app(dict(type="http", method=method.upper(), scheme="http", path=path,
                               server=("127.0.0.1", 8766), query_string=b"",
                               headers=[(b"host", b"127.0.0.1:8766"), (b"origin", b"null")]), receive, send)
        assert len(statuses) >= 77 and set(statuses) == {403}
    asyncio.run(check())
