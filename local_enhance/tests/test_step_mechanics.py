import json

import numpy as np
import pytest

from optimizer.cad_setup import CadPart
from optimizer.material_laws import Binding
from optimizer.mechanics import deck
from optimizer.mechanics.from_step import compile_material

from . import test_thermal_registry
from .test_mechanics import ccx, fixture
from .test_thermal_registry import API, CASE

registry = test_thermal_registry.registry

LAWS = {
    "E": {"kind": "table", "points": [[293.15, 90], [343.15, 100]]},
    "nu": {"kind": "constant", "value": 0.25},
    "cte": {
        "kind": "table",
        "basis": "instantaneous",
        "points": [[293.15, 9], [343.15, 11]],
    },
}


def bound(key, law):
    return Binding(
        key=key,
        law=law,
        mode="constant" if law["kind"] == "constant" else "vary",
        role="fixed",
        label="Test",
        profile_id="a" * 32,
        digest="b" * 64,
    )


@pytest.mark.parametrize("mode", ["free", "rod", "plastic"])
def test_selected_material_in_ccx(tmp_path, mode):
    source, settings = fixture(mode=mode)
    part = CadPart(role="fixed", bindings={k: bound(k, l) for k, l in LAWS.items()})
    if mode == "plastic":
        part.bindings["plastic"] = bound(
            "plastic",
            {
                "kind": "hardening",
                "hardening": [
                    [t, None, e, s]
                    for t in [293.15, 343.15]
                    for e, s in [(0.0, 30.0), (0.01, 31.0)]
                ],
            },
        )
    mat = compile_material(part, settings.reference_K)
    assert mat.rows[0].cte_ppm == 9
    assert mat.rows[-1].cte_ppm == pytest.approx(10)
    settings.materials = {1: mat, 2: mat}
    mesh, (u, s, _) = ccx(tmp_path, source, settings)
    if mode == "free":
        np.testing.assert_allclose(u, mesh.points * 0.0005, atol=1.0e-8)
    else:
        np.testing.assert_allclose(
            s[:, 0], -50.0 if mode == "rod" else -30.02, atol=0.05
        )
    settings.reference_K = 295.0
    with pytest.raises(ValueError, match="stress-free"):
        deck.write(tmp_path / "stale.inp", source, settings)


def test_api_to_mechanical_card(registry, tmp_path):
    client, config, *_ = registry
    r = client.post(
        API + "/profiles", json={"name": "Steel", "evidence": "example", "laws": LAWS}
    )
    assert r.status_code == 201, r.text
    body = {
        "case": CASE,
        "config": config,
        "changes": [
            {
                "part": 8,
                "profile_id": r.json()["id"],
                "fields": {
                    k: {"mode": "constant" if k == "nu" else "vary"} for k in LAWS
                },
            }
        ],
    }
    response = client.post(API + "/assignments", json=body)
    assert response.status_code == 200, response.text
    config["cad"]["parts"]["8"]["bindings"] = response.json()["results"][0]["bindings"]
    (tmp_path / "cases" / CASE / "config.json").write_text(json.dumps(config))
    base = f"/api/mechanics/{CASE}/step-material/8?reference_K="
    card = client.get(base + "293.15")
    assert card.status_code == 200, card.text
    assert card.json()["rows"][-1]["cte_ppm"] == pytest.approx(10.0)
    batch = f"/api/mechanics/{CASE}/step-materials?reference_K="
    assert client.get(batch + "293.15").json()["materials"]["8"] == card.json()
    assert "8" in client.get(batch + "288.15").json()["skipped"]
    assert client.get(batch + "nan").status_code == 422
    assert client.get(base + "288.15").status_code == 422


def test_existing_immutable_card_to_step_has_bounded_fraction(registry, tmp_path):
    from gui.mechanics import fingerprint

    client = registry[0]
    _, settings = fixture(mode="plastic")
    material = settings.materials[1]
    material.rows = material.rows[:1]
    raw = material.model_dump(mode="json")
    revision = fingerprint(raw)
    folder = tmp_path / "plugin" / "data" / "mechanics"
    folder.mkdir(parents=True)
    filename = folder / f"{revision}.json"
    filename.write_text(json.dumps(raw))
    url = f"/api/mechanics/cards/{revision}/properties?reference_K=293.15"
    response = client.get(url)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["plastic"] == [[None, None, 0.0, 30.0], [None, None, 0.01, 31.0]]
    laws = result["laws"]
    assert laws["E"]["kind"] == "constant" and revision in laws["E"]["source"]
    assert laws["cte"]["zero_K"] == 293.15
    chosen = {
        k: bound(k, law).model_copy(update={"role": "heatsink"})
        for k, law in laws.items()
    }
    restored = compile_material(CadPart(role="heatsink", bindings=chosen), 293.15)
    assert len(restored.rows) == 1
    with pytest.raises(ValueError, match="fraction outside"):
        restored.curves(np.array([0.1]), [293.15])
    filename.write_text(json.dumps({**raw, "name": "changed"}))
    assert client.get(url).status_code == 409


def test_frozen_cte_references_and_opt_in_approximation():
    law = {"kind":"table", "basis":"secant", "zero_K":300, "points":[[300,10],[400,20]]}
    binding = bound("cte", law).model_copy(update={"mode":"freeze", "at_K":400.0})
    part = CadPart(role="fixed", bindings={"cte":binding, "nu":bound("nu", LAWS["nu"]),
                                          "E":bound("E", {"kind":"constant", "value":100})})
    card = compile_material(part, 350)
    assert card.rows[0].cte_ppm == pytest.approx(25) and "Tref 300" in card.cte_conversion
    kept = compile_material(part, 350, "keep")
    assert kept.rows[0].cte_ppm == 20 and "approximation" in kept.cte_conversion
    assert compile_material(part, 400).rows[0].cte_ppm == pytest.approx(30, abs=.001)
    with pytest.raises(ValueError, match="covering"):
        compile_material(part, 290)
    part.bindings["cte"] = bound("cte", LAWS["cte"]).model_copy(update={"mode":"freeze", "at_K":343.15})
    assert compile_material(part, 293.15).rows[0].cte_ppm == pytest.approx(10)


def test_bad_fit_interval():
    from optimizer.correlations import fit_points
    for points in ([[350, 1], [250, 2]], [[300, 1], [300, 2]]):
        with pytest.raises(ValueError, match="increasing"):
            fit_points(points, 1)
