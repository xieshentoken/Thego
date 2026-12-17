"""Thereg index access, plugin-owned material cards and STEP assignment."""
import json
import stat
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from gui import server
from optimizer.cad_setup import cad_setup, fixed_conductivity, resolved_materials
from optimizer.config import load_config
from plugin.thermal_registry.client import RegistryClient
from plugin.thermal_registry.routes import API

CASE = "step_001122334455"
URL = "http://127.0.0.1:8737"
REF = "fixture-material/reference@1"
SHA = "a" * 64
MATERIAL = {"id": "fixture-material", "kind": "solid", "name": {"en": "Fixture"}}
DRAFT = {
    "name": "Qualified TIM", "description": "Conductivity from laser flash", "evidence": "Measurement Q1 p. 2",
    "properties": {"k": {"kind": "polynomial", "reference_K": 298.15, "range_K": [275, 350],
                         "coefficients": [3.8, -0.003]}},
}


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.delenv("THEGO_REGISTRY_URL", raising=False)
    monkeypatch.delenv("THEGO_REGISTRY_TOKEN", raising=False)
    folder = tmp_path / "cases" / CASE
    folder.mkdir(parents=True)
    (folder / "source.step").write_text("ISO-10303-21;")
    (folder / "step.json").write_text(json.dumps({"solids": [{"id": 8, "name": "TIM1"}]}))
    config = {"name": "Fixture", "exterior": {"model": "uniform"}, "backend": "python",
              "cad": {"mesh_size_mm": 1.0, "parts": {"8": {"role": "tim1", "material": {
                  "k": 3, "thickness_mm": 0.1, "R_contact": 2e-6,
              }}}}}
    (folder / "config.json").write_text(json.dumps(config))
    row = {"ref": REF, "status": "approved", "id": REF.split("@")[0], "title": {"en": "Fixture revision"},
           "hash": SHA, "values": {"density": {"v": 9999}, "cp": {"v": 9999}, "k": {"v": 9999}}}
    detail = {"material": deepcopy(MATERIAL), "suspended": {}, "effectiveRefs": {row["id"]: REF}, "cards": [row],
              "revisions": {row["id"]: [row, {**row, "ref": REF[:-1] + "2", "status": "draft"}]}}
    calls = []

    def get(client, path, **params):
        calls.append((client.address.netloc, path, client.token))
        if path == "/api/me":
            return {"role": "member" if client.token == "member-token" else "viewer", "via": "token"}
        if path == "/api/materials":
            assert params["view"] == "active"
            return [{"material": MATERIAL, "cards": [row]}]
        assert path == "/api/materials/fixture-material"
        return detail

    monkeypatch.setattr(RegistryClient, "get", get)
    client = TestClient(server.app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 5400), headers={"Origin": "http://127.0.0.1:8766"})
    assert client.put(API + "/settings", json={"url": URL, "token": "viewer-token"}).status_code == 200
    return client, config, row, detail, calls


def review(client, config, profile, part=8):
    url = f"{API}/profiles/{profile['id']}/review"
    return client.post(url, json={"case": CASE, "part": part, "config": config})


def test_connection_is_local_viewer_only_and_hides_token(registry, tmp_path):
    client, _, _, _, calls = registry
    assert client.get(API + "/settings").json() == {"url": URL, "token_set": True, "managed": False}
    assert stat.S_IMODE((tmp_path / ".plugin-state/thermal_registry/settings.json").stat().st_mode) == 0o600
    assert client.get(API + "/search?q=Fixture").json()["materials"] == [
        {"id": MATERIAL["id"], "name": MATERIAL["name"]}]
    index = client.get(API + "/materials/" + MATERIAL["id"]).json()
    assert index == {"registry": URL, "revisions": [{"ref": REF, "title": {"en": "Fixture revision"}, "hash": SHA}]}
    assert client.get(API + "/connection", headers={"Host": "192.0.2.1"}).status_code == 400
    assert client.put(API + "/settings", headers={"Origin": "http://localhost:8765"},
                      json={"url": URL}).status_code == 403
    invalid = client.put(API + "/settings", json={"url": URL, "token": "x" * 501})
    assert invalid.status_code == 422 and "x" * 501 not in invalid.text
    assert client.post(API + "/propose", json={}).status_code == 404
    assert client.post(API + "/resolve", json={}).status_code == 410
    assert client.put(API + "/settings", json={"url": URL, "token": "member-token"}).status_code == 200
    assert client.get(API + "/search").status_code == 424
    assert calls[-1][1] == "/api/me"


def test_settings_bind_token_to_registry(registry, monkeypatch):
    client, _, _, _, calls = registry
    changed = client.put(API + "/settings", json={"url": URL + "/other"})
    assert not changed.json()["token_set"]
    assert client.get(API + "/connection").status_code == 422
    assert calls == []
    assert client.put(API + "/settings", json={"url": "http://registry.invalid", "token": "test"}).status_code == 422
    assert client.put(API + "/settings", json={"url": URL + "/other", "token": "test"}).status_code == 200
    assert client.get(API + "/connection").status_code == 200
    assert calls[-1][2] == "test"
    monkeypatch.setenv("THEGO_REGISTRY_URL", URL)
    assert not client.get(API + "/settings").json()["token_set"]
    assert client.put(API + "/settings", json={"url": URL, "token": "test"}).status_code == 409


@pytest.mark.parametrize("state", ["draft", "retired", "deleted", "suspended", "bad_hash", "different_ref", "fluid"])
def test_invalid_index_cannot_be_linked(registry, state):
    client, _, row, detail, _ = registry
    if state in ("draft", "retired"):
        row["status"] = state
    elif state == "deleted":
        row["deleted"] = True
    elif state == "suspended":
        detail["suspended"] = {row["id"]: True}
    elif state == "bad_hash":
        row["hash"] = "invalid"
    elif state == "different_ref":
        row["ref"] = REF[:-1] + "2"
    else:
        detail["material"]["kind"] = "fluid"
    response = client.post(API + "/profiles", json={**DRAFT, "card_ref": REF})
    assert response.status_code == 422
    assert client.get(API + "/profiles").json() == {"profiles": []}


def test_thereg_is_index_only_and_step_pins_local_card_offline(registry, tmp_path):
    client, config, _, _, calls = registry
    response = client.post(API + "/profiles", json={**DRAFT, "card_ref": REF})
    assert response.status_code == 201, response.text
    profile = response.json()
    assert profile["supplier"] == {"registry": URL, "ref": REF, "hash": SHA, "title": "Fixture revision"}
    assert profile["properties"] == DRAFT["properties"]
    assert {path for _, path, _ in calls} == {"/api/me", "/api/materials/fixture-material"}
    count = len(calls)
    plugin_file = tmp_path / f"plugin/data/thermal_registry/profiles/{profile['id']}.json"
    assert json.loads(plugin_file.read_text()) == profile
    assert not (tmp_path / ".plugin-state/thermal_registry/cards").exists()
    result = review(client, config, profile).json()
    assert result["values"] == {"k": 3.8, "thickness_mm": 0.1, "R_contact": 2e-6}
    assert set(result["assignment"]) == {"profile_id", "name", "role", "values", "T_ref_K", "varies_with_temperature"}
    config["cad"]["parts"]["8"]["material"] = result["values"]
    config["plugins"] = {"thermal_registry": {"profiles": {"8": result["assignment"]}}}
    saved = client.put(f"/api/cad/{CASE}/setup", json=config)
    assert saved.status_code == 200, saved.text
    reopened = client.get(f"/api/cases/{CASE}").json()
    assert reopened["plugins"] == config["plugins"]
    cfg = load_config(tmp_path / "cases" / CASE / "config.json")
    setup = cad_setup(cfg, {"solids": [{"id": 8}]})
    assert fixed_conductivity(resolved_materials(setup, cfg)[8]) == pytest.approx(1e-4 / (1e-4 / 3.8 + 2e-6))
    reopened["materials"]["T_ref"] = 370
    assert review(client, reopened, profile).status_code == 422
    checked = client.post("/api/preview", json={"case": CASE, "config": reopened})
    assert "reference temperature changed" in " ".join(checked.json()["warnings"])
    assert len(calls) == count


def test_supplement_selected_revision_and_apply_all_three_properties(registry):
    client, config, _, _, calls = registry
    index = client.get(f"{API}/materials/{MATERIAL['id']}").json()
    revision = index["revisions"][0]
    source = {"registry": index["registry"], "ref": revision["ref"], "hash": revision["hash"]}
    properties = DRAFT["properties"] | {
        "rho": {"kind": "constant", "value": 2600},
        "cp": {"kind": "table", "points": [[290, 500], [310, 700]]},
    }
    response = client.post(API + "/profiles", json={**DRAFT, "source_revision": source, "properties": properties})
    assert response.status_code == 201, response.text
    profile = response.json()
    assert profile["properties"] == properties
    assert profile["supplier"] == source | {"title": "Fixture revision"}
    entry, = client.get(API + "/profiles").json()["profiles"]
    assert entry["id"] == profile["id"] and entry["varies_with_temperature"]
    assert entry["supplier"] == profile["supplier"]
    assert client.get(f"{API}/profiles/{entry['id']}/export").json()["properties"] == properties

    assert client.put(API + "/settings", json={"url": URL, "clear_token": True}).status_code == 200
    count = len(calls)
    revised = client.post(API + "/profiles", json={**DRAFT, "based_on": profile["id"], "properties": properties})
    assert revised.status_code == 201
    assert revised.json()["supplier"] == profile["supplier"]
    config["materials"] = {"T_ref": 305}
    values = review(client, config, revised.json()).json()["values"]
    assert values["k"] == pytest.approx(3.8 - 0.003 * (305 - 298.15))
    assert values["rho"] == 2600
    assert values["cp"] == 650
    assert len(calls) == count


@pytest.mark.parametrize("changed", ["registry", "hash"])
def test_supplement_cannot_attach_to_a_different_registry_or_content(registry, changed):
    client, _, row, _, _ = registry
    source = {"registry": URL, "ref": REF, "hash": SHA}
    if changed == "registry":
        assert client.put(API + "/settings", json={"url": URL + "/other", "token": "viewer-token"}).status_code == 200
    else:
        row["hash"] = "b" * 64
    response = client.post(API + "/profiles", json={**DRAFT, "source_revision": source})
    assert response.status_code == 409
    assert client.get(API + "/profiles").json() == {"profiles": []}


def test_legacy_thermal_curves_migrate_to_plugin_and_old_case_link_compacts_on_save(registry, tmp_path):
    client, config, _, _, calls = registry
    key = "a" * 32
    legacy = {"schema_version": 1, "id": key, "name": "Saved profile", "evidence": "Test report",
              "created_at": "2026-12-06T12:00:00+00:00", "properties": DRAFT["properties"],
              "supplier": {"registry": URL, "ref": REF, "hash": SHA, "title": "Fixture",
                           "properties": {"k": {"kind": "constant", "value": 9999},
                                          "rho": {"kind": "constant", "value": 2500}}}}
    old = tmp_path / f".plugin-state/thermal_registry/profiles/{key}.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps(legacy))
    index = client.get(API + "/profiles").json()["profiles"]
    assert index[0]["id"] == key
    data = tmp_path / f"plugin/data/thermal_registry/profiles/{key}.json"
    upgraded = json.loads(data.read_text())
    assert upgraded["schema_version"] == 2 and "properties" not in upgraded["supplier"]
    assert upgraded["properties"] == DRAFT["properties"] | {"rho": {"kind": "constant", "value": 2500}}
    assert json.loads(old.read_text()) == legacy

    config["plugins"] = {"thermal_registry": {"profiles": {"8": {"profile": legacy, "role": "tim1",
                "T_ref_K": 298.15, "values": {"k": 3.8, "rho": 2500}}}}}
    assert client.put(f"/api/cad/{CASE}/setup", json=config).status_code == 200
    pinned = client.get(f"/api/cases/{CASE}").json()["plugins"]["thermal_registry"]["profiles"]["8"]
    assert pinned["profile_id"] == key and pinned["varies_with_temperature"]
    assert "profile" not in pinned
    assert calls == []


def test_local_table_polynomial_validation_and_export(registry):
    client, config, _, _, calls = registry
    for curve in [
        {"kind": "table", "points": [[300, 2], [290, 3]]},
        {"kind": "table", "points": [[300, 2], [300, 3]]},
        {"kind": "polynomial", "reference_K": 300, "range_K": [299, 301], "coefficients": [-1, 0, 4]},
    ]:
        assert client.post(API + "/profiles", json={**DRAFT, "properties": {"k": curve}}).status_code == 422
    draft = {**DRAFT, "properties": {"k": {"kind": "table", "points": [[290, 2], [310, 6]]},
                                    "rho": {"kind": "constant", "value": 2400}}}
    response = client.post(API + "/profiles", json=draft)
    assert response.status_code == 201, response.text
    profile = response.json()
    assert client.get(API + "/profiles").json()["profiles"][0]["description"] == DRAFT["description"]
    exported = client.get(f"{API}/profiles/{profile['id']}/export")
    assert exported.headers["Content-Disposition"].startswith("attachment;")
    assert exported.json() == profile
    assert profile["units"] == {"temperature": "K", "k": "W/(m K)", "rho": "kg/m^3", "cp": "J/(kg K)"}
    assert review(client, config, profile).json()["values"]["k"] == pytest.approx(3.63)
    config["analysis"] = {"type": "transient"}
    assert review(client, config, profile).status_code == 422
    assert review(client, config, profile, part=9).status_code == 422
    assert calls == []


def test_heatsink_card_updates_matrix_and_keeps_filler(registry):
    client, config, _, _, _ = registry
    part = config["cad"]["parts"]["8"]
    part.update(role="heatsink", material={"k_Cu": 390, "k_d": 1750, "rho_d": 3500})
    data = {**DRAFT, "properties": {"rho": {"kind": "constant", "value": 8900},
                                   "cp": {"kind": "constant", "value": 385}}}
    profile = client.post(API + "/profiles", json=data).json()
    result = review(client, config, profile)
    assert result.status_code == 200, result.text
    assert result.json()["values"] == {"k_Cu": 390, "k_d": 1750, "rho_d": 3500, "rho_Cu": 8900, "cp_Cu": 385}


def test_catalogue_preview_pin_exact_and_archive(registry):
    client, config, row, _, _ = registry
    path = API + "/library"
    source = {"registry": URL, "ref": REF, "hash": SHA}
    row["values"]["k"] = {"v": 10, "table": {"x": "temperatureC",
                          "points": [{"x": 0, "v": 12}, {"x": 50, "v": 8}]}}
    assert client.post(path+"/thereg", json=source).json()["properties"]["k"]["points"][0] == [273.15, 12]
    assert not client.get(path).json()["cards"]
    for bad in ({"registry": "http://localhost"}, {"hash": "b"*64}, {"ref": REF[:-1]+"2"}):
        assert client.post(path+"/thereg?save=true", json=source | bad).status_code >= 400
    saved = client.post(path+"/thereg?save=true", json=source).json()
    assert client.post(path+"/thereg?save=true", json=source).json()["id"] == saved["id"]
    assert review(client, config, saved).json()["values"]["k"] == pytest.approx(10)
    for archived in (True, False):
        assert client.put(path+"/"+saved["id"]+"/archive", params={"archived": archived}).status_code == 200
        assert bool(client.get(API+"/profiles").json()["profiles"]) != archived
        assert client.get(API+"/profiles/"+saved["id"]).json() == saved


def test_library_csv_preview_atomic_duplicates_mapping(registry):
    client, *_ = registry
    path = API + "/library/csv"
    body = {"text": '\ufeffMaterial,k,d,cp\r\n"Copper, Cu",400,8.9,0.385\r\nAl,205,2.7,0.9\r\n',
            "mapping": {"Material": "name", "k": "k_W_mK", "d": "rho_g_cm3", "cp": "cp_kJ_kgK"}}
    def post(**kwargs):
        return client.post(path, json=body | kwargs)

    for bad in ("Al,2,3,4", "X,nan,2,3", "X,1,-3,2", "X,4,2", "X,0,3,4"):
        assert post(text=body["text"] + bad).json()["confirm"] is None
    preview = post().json()
    assert preview["rows"][0]["draft"]["properties"]["rho"]["value"] == 8900
    assert preview["rows"][0]["draft"]["properties"]["cp"]["value"] == 385
    assert not client.get(API+"/profiles").json()["profiles"]
    assert post(confirm="stale").status_code == 409
    keys = post(confirm=preview["confirm"]).json()["created"]
    assert len(keys) == 2 and post(confirm=preview["confirm"]).status_code == 409
    version = post(duplicates="version").json()
    assert version["rows"][0]["draft"]["based_on"] == keys[0]
    assert len(post(duplicates="version", confirm=version["confirm"]).json()["created"]) == 2


def test_phase_and_extended_roles(registry):
    client, config, *_ = registry
    props = {key: {"kind": "constant", "value": value} for key, value in zip(("k","rho","cp"),(.5,980,4100))}
    card = client.post(API+"/profiles", json={**DRAFT, "properties": props, "kind":"fluid",
                                              "extra":{"viscosity_Pa_s":0.001}}).json()
    assert review(client, config, card).status_code == 422
    part = config["cad"]["parts"]["8"]
    part.update(role="fluid", material={})
    part["material"] = review(client, config, card).json()["values"]
    assert client.put(f"/api/cad/{CASE}/setup", json=config).status_code == 200
    assert part["material"]["viscosity_Pa_s"] == .001
    part.update(role="fixed", material={"kx": 300, "k": 302})
    card = client.post(API+"/profiles", json={**DRAFT, "extra":{"kz":120, "emissivity":.7}}).json()
    result = review(client, config, card).json()
    assert result["removed"] == ["kx"] and result["values"]["kz"] == 120
    assert result["values"]["emissivity"] == .7
    part.update(role="heatsink", material={})
    assert review(client, config, card).status_code == 422
    assert client.post(API+"/check", json=config).json()["ready"] == 0


def test_batch_reviews_all_targets_before_returning(registry, tmp_path):
    client, config, *_ = registry
    path = tmp_path / "cases" / CASE / "step.json"
    path.write_text(json.dumps({"solids": [{"id": 8}, {"id": 9}]}))
    profile = client.post(API+"/profiles", json=DRAFT).json()
    selection = {"case": CASE, "parts": [9, 8], "config": config}
    url = API+"/profiles/"+profile["id"]+"/selection"
    config["cad"]["parts"]["9"] = {"role":"fluid", "material":{}}
    assert client.post(url,json=selection).status_code == 422
    config["cad"]["parts"]["9"]["role"] = "chip"
    response = client.post(url,json=selection)
    assert [row["part"] for row in response.json()] == [9,8]
    assert client.post(url,json=selection | {"parts":[8,8]}).status_code == 422
