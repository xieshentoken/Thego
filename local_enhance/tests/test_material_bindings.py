"""Contract tests for the owner of sparse per-part material choices."""

import json

import numpy as np
import pytest

from gui.colab_results import freeze_config
from optimizer.cad_setup import cad_setup
from optimizer.config import load_config
from optimizer.curve_material import CurveMaterial
from optimizer.material_laws import Law

from . import test_thermal_registry
from .test_thermal_registry import API, CASE

registry = test_thermal_registry.registry

COPPER = {
    "name": "cu-test",
    "evidence": "test",
    "laws": {
        "k": {"kind": "table", "points": [[300, 400], [400, 380]]},
        "rho": {"kind": "constant", "value": 8900},
        "cp": {
            "kind": "polynomial",
            "reference_K": 300,
            "range_K": [300, 400],
            "coefficients": [380, 0.2],
        },
        "E": {"kind": "table", "points": [[300, 110], [400, 105]]},
    },
}


def sample(registry, tmp_path):
    client, config, *_ = registry
    meta = {"solids": [{"id": i} for i in range(8, 12)], "sha256": "a" * 64}
    (tmp_path / "cases" / CASE / "step.json").write_text(json.dumps(meta))
    config["materials"] = {"T_ref": 300}
    config["cad"]["parts"] = {
        str(i): {"role": "fixed", "material": {"k": 350}} for i in range(8, 12)
    }
    card = client.post(API + "/profiles", json=COPPER)
    assert card.status_code == 201, card.text
    vary = {"mode": "vary"}
    fixed = {"mode": "freeze", "at_K": 300}
    choices = [
        {"k": vary, "cp": fixed},
        {"k": fixed, "cp": {**fixed, "at_K": 350}},
        {"cp": vary},
    ]
    body = {
        "case": CASE,
        "config": config,
        "changes": [
            {
                "part": i,
                "profile_id": card.json()["id"],
                "fields": {**fields, "rho": {"mode": "constant"}},
            }
            for i, fields in enumerate(choices, 8)
        ],
    }
    return client, body, meta


def test_per_field_review_stale_offline_and_solver(registry, tmp_path):
    client, body, meta = sample(registry, tmp_path)
    post = lambda: client.post(API + "/assignments", json=body)
    result = post()
    assert result.status_code == 200, result.text
    body["confirm"] = result.json()["confirm"]
    assert post().status_code == 200
    config = body["config"]
    for row in result.json()["results"]:
        part = config["cad"]["parts"][str(row["part"])]
        part.update(
            material=row["values"], curves=row["curves"], bindings=row["bindings"]
        )
    assert post().status_code == 409
    (tmp_path / "plugin" / "data").rename(tmp_path / "offline")
    cfg = load_config(None, json.loads(json.dumps(freeze_config(config))))
    setup = cad_setup(cfg, meta)
    assert not setup.parts[11].bindings and setup.parts[11].material == {"k": 350}
    for i, expected in enumerate([(380, 380), (400, 390), (350, 400)], 8):
        part = setup.parts[i]
        if part.curves:
            mat = CurveMaterial(part.material, part.curves, cfg.T_ref, i)
            t = np.array([400.0])
            k, dk = mat.conductivity_at(t)
            assert (k[0], mat.rho_cp(t)[0] / 8900) == pytest.approx(expected)
            assert dk[0] == pytest.approx(-0.2 if i == 8 else 0)
        else:
            assert (part.material["k"], part.material["cp"]) == expected
    with pytest.raises(ValueError, match="STEP model changed"):
        cad_setup(cfg, {**meta, "sha256": "b" * 64})


def test_conflict_and_constant_rejected_as_dynamic(registry, tmp_path):
    client, body, _ = sample(registry, tmp_path)
    body["changes"].append(body["changes"][0])
    assert "Conflicting" in client.post(API + "/assignments", json=body).text
    body["changes"].pop()
    body["changes"][0]["fields"]["rho"]["mode"] = "vary"
    assert client.post(API + "/assignments", json=body).status_code == 422


def test_bounds():
    with pytest.raises(ValueError):
        Law(
            kind="polynomial",
            reference_K=300,
            range_K=[300, 400],
            coefficients=[2400, -100, 1],
        ).check("k")
    Law(kind="constant", value=-1).check("cte")
    with pytest.raises(ValueError):
        Law(kind="constant", value=0.5).check("nu")


def test_correlation_interpolation_and_legacy_constant_preservation(registry, tmp_path):
    client, body, meta = sample(registry, tmp_path)
    new_law = {
        "kind": "exponential",
        "coefficients": [200.0, 180.0],
        "range_K": [275.0, 365.0],
    }
    card = client.post(
        API + "/profiles",
        json={"name": "Fit", "laws": {"k": new_law}, "evidence": "fixture"},
    ).json()
    body["changes"] = [
        {"part": 8, "fields": {"k": {"mode": "vary"}}, "profile_id": card["id"]}
    ]
    config = body["config"]
    target = config["cad"]["parts"]["8"]
    target.update(
        material={"rho": 8900.0, "k": 350.0},
        curves={"rho": {"kind": "constant", "value": 8900.0}},
    )

    def apply():
        review = client.post(API + "/assignments", json=body)
        assert review.status_code == 200, review.text
        row = review.json()["results"][0]
        target.update(
            material=row["values"], curves=row["curves"], bindings=row["bindings"]
        )
        response = client.put(f"/api/cad/{CASE}/setup", json=config)
        assert response.status_code == 200, response.text
        return cad_setup(load_config(None, config), meta).parts[8]

    assigned = apply()
    assert assigned.material["k"] == pytest.approx(Law(**new_law).at(300.0), rel=0.005)
    body["changes"][0]["fields"]["k"] = {"mode": "freeze", "at_K": 315.0}
    frozen = apply()
    assert frozen.material == {"rho": 8900.0, "k": Law(**new_law).at(315.0)}
    config["materials"]["T_ref"] = 320.0
    assert (
        cad_setup(load_config(None, config), meta).parts[8].material == frozen.material
    )
