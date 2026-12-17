from .test_thermal_registry import API
from . import test_thermal_registry

registry = test_thermal_registry.registry


def test_screening_library_is_read_only_and_temperature_limited(registry):
    client, *_, calls = registry

    def create(name, **fields):
        reply = client.post(API + "/profiles", json=dict(name=name, evidence="fixture", **fields))
        assert reply.status_code == 201, reply.text
        return reply.json()["id"]

    table = create("T", laws={"k": {"kind": "table", "points": [[290, 10], [310, 20]]}})
    scalar = {"k": {"kind": "constant", "value": 300}}
    xyz = create("XYZ", properties=scalar, extra=dict(kx=200, ky=201, kz=25))
    create("partial", properties=scalar, extra=dict(kx=1))
    create("fluid", kind="fluid", laws=scalar)
    pad = create("TIM", properties=scalar, extra=dict(thickness_mm=0.5, R_contact=0.00002))
    old = create("old", properties=scalar)
    assert client.put(API + f"/library/{old}/archive?archived=true").is_success
    before = client.get(API + "/library").json()
    path = API + "/library/screening?reference_K="
    result = client.get(path + "300").json()
    assert {c["id"]: c["xyz"] for c in result["cards"]} == {table: [15]*3, xyz: [200, 201, 25], pad: [300]*3}
    assert next(c["tim"] for c in result["cards"] if c["id"] == pad) == {"R_contact": 2e-5, "thickness_mm": 0.5}
    assert [c["name"] for c in result["skipped"]] == ["partial"]
    assert {c["id"] for c in client.get(path + "320").json()["cards"]} == {xyz, pad}
    for invalid in ("0", "nan", "inf"):
        assert client.get(path + invalid).status_code == 422
    assert client.get(API + "/library").json() == before
    assert not calls
