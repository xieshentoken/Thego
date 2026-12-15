import base64
import io
import re
from pathlib import Path
from zipfile import ZipFile

from . import test_thermal_registry
from .test_thermal_registry import API

registry = test_thermal_registry.registry


def examples():
    doc = (Path(__file__).resolve().parents[2] / "SPEC.md").read_text()
    sections = re.findall(r"```csv\n(.*?)```", doc, re.DOTALL)
    return dict(
        zip(
            ("materials.csv", "properties.csv", "correlations.csv"),
            sections[1:],
            strict=True,
        )
    )


def test_bundle(registry):
    client = registry[0]

    def post(**args):
        return client.post(API + "/library/tables", json=args)

    files = examples()
    preview = post(files=files)
    assert preview.status_code == 200, preview.text
    token = preview.json()["confirm"]
    copper = preview.json()["rows"][1]
    assert any(
        "properties.csv · 2" in field and "unit=W/(m*K)" in field
        for field in copper["inputs"]
    )
    assert token and preview.json()["count"] == 3
    for name, extra in [
        ("properties.csv", "cu-demo,k,300,,390,W/(m*K)"),
        ("properties.csv", "cu-demo,rho,300,,390,lb"),
        ("properties.csv", "x,k,300,,390,W/(m*K)"),
        ("correlations.csv", "cu-demo,k,polynomial,300,300,400,380,0.2,,,W/(m*K)"),
    ]:
        assert post(files={**files, name: files[name] + extra}).status_code == 422
    assert not client.get(API + "/profiles").json()["profiles"]
    with io.BytesIO() as stream:
        with ZipFile(stream, "w") as z:
            for name, content in files.items():
                z.writestr(name, content)
        resp = post(archive=base64.b64encode(stream.getvalue()).decode(), confirm=token)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["created"]) == 3
    assert post(files=files, confirm=token).status_code == 409
    profiles = client.get(API + "/library").json()["cards"]
    coolant = next(c for c in profiles if c["kind"] == "fluid")
    assert coolant["laws"]["mu"]["coefficients"] == [1e-5, 1400]
    assert coolant["laws"]["rho"]["points"][-1] == [370, 960]


def test_extra_files(registry):
    client = registry[0]
    files = examples()
    files["plasticity.csv"] = (
        "material_id,T_K,fraction,plastic_strain,yield_MPa\ncu-demo,,,0,110\ncu-demo,,,0.2,120"
    )
    files["sources.csv"] = (
        "material_id,property,source,revision,method\ncu-demo,cp,fixture,r1,measured"
    )
    files["materials.csv"] += "mix,Mix,solid,,,,,,,,\n"
    files["composites.csv"] = (
        "material_id,matrix_id,filler_id,model,d_um,R_dc,porosity_max\nmix,cu-demo,al-demo,hj,30,0,0.05"
    )
    response = client.post(API + "/library/tables", json={"files": files})
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 4
    files["composites.csv"] = files["composites.csv"].replace("mix,cu-demo", "mix,mix")
    assert (
        client.post(API + "/library/tables", json={"files": files}).status_code == 422
    )


def test_thereg_mechanical_and_coolant_tables(registry):
    from .test_thermal_registry import REF, SHA, URL

    client, _, row, detail, _ = registry

    def preview():
        return client.post(
            API + "/library/thereg", json={"registry": URL, "ref": REF, "hash": SHA}
        )

    table = {"x": "temperatureC", "points": [{"x": 0, "v": 110}, {"x": 100, "v": 105}]}
    row["values"].update(
        E={"table": table},
        nu={"v": 0.3},
        cte={"v": 16, "method": "mean from 25 °C"},
        yield_={"v": 100},
    )
    data = preview().json()["laws"]
    assert data["E"]["points"][0] == [273.15, 110]
    assert data["cte"]["zero_K"] == 298.15
    assert data["nu"]["value"] == 0.3
    row["values"] = {
        k: v for k, v in row["values"].items() if k in ("k", "cp", "density")
    }
    row["values"]["viscosity"] = {"table": table}
    detail["material"] = {**detail["material"], "kind": "fluid"}
    assert preview().json()["laws"]["mu"]["points"][1][0] == 373.15
    row["values"]["viscosity"]["unit"] = "unrecognized"
    assert preview().status_code >= 400
    row["values"]["viscosity"].pop("unit")
    table["x"] = "pressure"
    assert preview().status_code >= 400


def test_supplement_creates_version_without_overwriting_constants(registry):
    client = registry[0]

    def post(**data):
        return client.post(API + "/library/tables", json=data)

    wide = {
        "materials.csv": "name,category,k_W_mK,E_GPa,nu\nCopper,Metals,380,110,0.33"
    }
    first = post(files=wide).json()
    uid = post(files=wide, confirm=first["confirm"]).json()["created"][0]
    supplement = {
        "properties.csv": "material_id,property,T_C,value,unit\nCu,k,20,385,W/(m*K)\nCu,k,80,360,W/(m*K)"
    }
    assert post(files=supplement).json()["needs_targets"] == ["Cu"]
    updates = {"files": supplement, "targets": {"Cu": uid}}
    preview = post(**updates).json()
    assert preview["rows"][0]["changed"] == ["k"]
    confirm = preview["confirm"]
    reply = post(**updates, confirm=confirm)
    assert reply.status_code == 200, reply.text
    assert post(**updates, confirm=confirm).status_code == 409
    cards = {p["id"]: p for p in client.get(API + "/library").json()["cards"]}
    new = cards[reply.json()["created"][0]]
    assert len(cards) == 2 and new["based_on"] == uid and new["category"] == "Metals"
    assert cards[uid]["laws"]["k"]["value"] == 380
    assert new["laws"]["k"]["points"] == [[293.15, 385], [353.15, 360]]
    assert new["laws"]["E"] == cards[uid]["laws"]["E"]
    assert post(files=supplement, targets={"Cu": uid, "Other": uid}).status_code == 422
    assert (
        post(
            files={
                **supplement,
                "correlations.csv": "material_id,property,model\nCu,k,power",
            },
            targets={"Cu": uid},
        ).status_code
        == 422
    )
