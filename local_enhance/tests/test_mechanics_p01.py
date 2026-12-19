import numpy as np
import pytest
from optimizer.mechanics.model import Material
from optimizer.mechanics.review import estimated


def sample():
    return dict(name="test", source="coupon", rows=[dict(K=300, fraction=0, E_GPa=110, nu=0.3, cte_ppm=11)])


def test_evidence():
    legacy = Material(**sample()).model_dump()
    assert "evidence" not in legacy and Material.model_validate(legacy).model_dump() == legacy
    item = dict(grade="B", source="data", condition="soft", valid_K=[300, 400])
    raw = {k: item.copy() for k in ("E_GPa", "nu", "cte_ppm")}
    assert not estimated(Material(**legacy, evidence=raw))
    raw["nu"]["grade"] = "C"
    mat = Material(**legacy, evidence=raw)
    assert estimated(mat)
    with pytest.raises(ValueError, match="outside evidence"):
        mat.curves(np.array([0.0]), [299])
    del raw["nu"]
    with pytest.raises(ValueError, match="Supply evidence"):
        Material(**legacy, evidence=raw)


def test_copper():
    from optimizer.mechanics.references import copper

    cards = copper()
    assert len(cards) == 4
    assert cards["cold worked"].rows[15].E_GPa == 126
    assert not cards["cold worked"].allowables
    assert cards["soft"].allowables["yield"].points[0] == (298.15, 60)
    assert cards["R290 H90"].allowables["yield"].points == [(293.15, 250)]
    assert 17 < cards["soft"].rows[-1].cte_ppm < 17.5
    assert not any(m.hardening_T for m in cards.values())


def test_silicon():
    from optimizer.mechanics.references import silicon, silicon_alpha

    a, b = silicon().rows[::25]
    assert 129 < a.E_GPa < 131 and 0.27 < a.nu < 0.29
    assert 2.5 < a.cte_ppm < 2.62
    assert b.E_GPa < a.E_GPa and 2.8 < b.cte_ppm < silicon_alpha(423.15)


def test_particle():
    from optimizer.mechanics.references import diamond

    m = diamond()
    assert m.rows[-1].E_GPa == 1050 and 1.50 < m.rows[-1].cte_ppm < 1.54
    assert 1.05 < m.rows[0].cte_ppm < 1.07 and not m.allowables


def test_composite():
    from optimizer.mechanics.references import composite, COUPONS

    for var in (True, False):
        mat = composite(var)
        assert not mat.allowables and len(COUPONS) == 2
        assert max(r.K for r in mat.rows) == (423.15 if var else 298.15)
        _, table = mat.curves(np.array([0.45]), [298.15])
        assert table[0, 0, 0] == pytest.approx(249896.66482)
        if not var:
            assert table[0, 0, 2] == pytest.approx(5.3909354e-6)
        with pytest.raises(ValueError, match="composite range"):
            mat.curves(np.array([0.9]), [298.15])


def test_csv_preview(tmp_path):
    from optimizer.mechanics import references, card_csv
    from gui.mechanical_import import publish
    from gui.mechanics import fingerprint

    cards = list(references.library().values()) + [Material(**{**sample(), "name": "=test,quoted"})]
    text = card_csv.encode(cards)
    assert card_csv.decode("\ufeff" + text) == cards and "'=test" in text
    for invalid in (
        text.replace("stress_MPa", "stress_Pa"),
        text.replace("elastic", "typo", 1),
        text + "\nbad",
    ):
        with pytest.raises(ValueError):
            card_csv.decode(invalid)
    raw = [m.model_dump(mode="json") for m in cards]
    batch = {fingerprint(m): m for m in raw}
    assert publish(tmp_path, batch, fingerprint) == len(cards)
    assert publish(tmp_path, batch, fingerprint) == 0


def test_constant_strength_and_nodal_coverage():
    from types import SimpleNamespace
    from optimizer.mechanics.model import StrengthLimit
    from optimizer.mechanics.results import strength_checks

    limit = StrengthLimit(points=[(290, 10)], source="test")
    assert limit.covers(290, 290) and not limit.covers(350, 400)
    mesh = SimpleNamespace(
        entity=np.array([1]), temperature=np.array([289, 291]), cells=np.array([[0, 1, 0, 1]])
    )
    m = Material(**sample(), allowables={"yield": limit})
    assert strength_checks(mesh, {1: m}, *[np.array([5])] * 3)["1"]["yield"]["ratio"] is None
    with pytest.raises(ValueError):
        StrengthLimit(points=[(290, 10), (300, 11)], valid_K=[250, 320], source="test")


def test_oriented_thermal_expansion(tmp_path):
    from .test_mechanics import fixture, ccx
    from optimizer.mechanics.model import Orientation
    from optimizer.mechanics.references import crystal
    from optimizer.mechanics.review import select_fields

    m = select_fields(crystal(), ["G13_GPa"], 330.0, 298.15)
    assert len({p.G13_GPa for p in m.orthotropic_T}) == 26
    assert len({p.E2_GPa for p in m.orthotropic_T}) == 1
    assert not select_fields(m, [], 310.0, 298.15).orthotropic_T
    with pytest.raises(ValueError):
        Orientation(axis1=[1, 0, 0], axis2=[1, 1, 0])
    design, s = fixture()
    a = dict(
        E2_GPa=85,
        E3_GPa=60,
        nu13=0.2,
        nu23=0.21,
        G12_GPa=35,
        G13_GPa=32,
        G23_GPa=30,
        cte2_ppm=11,
        cte3_ppm=12,
    )
    b = dict(a, E2_GPa=80, G12_GPa=32, cte2_ppm=15, cte3_ppm=20)
    for tag, mat in s.materials.items():
        s.materials[tag] = Material(
            **mat.model_dump(),
            orthotropic=a,
            orthotropic_T=[dict(a, K=293.15), dict(b, K=343.15)],
            orientation=dict(axis1=[0, 1, 0], axis2=[-1, 0, 0]),
        )
    mesh, (u, stress, _) = ccx(tmp_path, design, s)
    np.testing.assert_allclose(u, mesh.points * [0.00075, 0.0005, 0.001], atol=1e-8)
    assert abs(stress).max() < 1e-4


def test_hardening_csv_and_solver(tmp_path):
    from optimizer.mechanics import card_csv
    from .test_mechanics import fixture, ccx

    design, s = fixture(mode="rod")
    law = [(40, 0, 293.15), (41, 0.01, 293.15), (30, 0, 343.15), (31, 0.01, 343.15)]
    for k, m in s.materials.items():
        raw = dict(m.model_dump(), rows=[m.rows[1]], hardening_T=law)
        (s.materials[k],) = card_csv.decode(card_csv.encode([Material(**raw)]))
    mesh, (_, stress, _) = ccx(tmp_path, design, s)
    np.testing.assert_allclose(stress[:, 0], -30.02, atol=0.05)
    with pytest.raises(ValueError, match="increasing temperature"):
        Material(**dict(raw, hardening_T=law[::2] + law[1::2]))
    with pytest.raises(ValueError, match="curve"):
        Material(**dict(raw, hardening_T=[(40, 0.001, 293.15), *law[1:]]))


@pytest.mark.parametrize("part", ["BT", "Carrier", "Substrate"])
def test_laminate(part):
    from optimizer.mechanics.laminate import homogenize, Stack
    from optimizer.mechanics.references import crystal

    m = crystal()
    spec = Stack(
        part=part,
        source="test stack",
        reference_K=298.15,
        low_K=298.15,
        high_K=423.15,
        layers=[dict(mm=0.1, revision="a" * 64), dict(mm=0.2, revision="a" * 64, angle=90)],
    )
    result = homogenize(spec, {"a" * 64: m})
    for actual, expected in zip(result.orthotropic_T, m.orthotropic_T, strict=True):
        for key, value in expected.model_dump().items():
            assert getattr(actual, key) == pytest.approx(value)
    assert estimated(result) and not result.allowables
    assert result.rows[-1].cte_ppm == pytest.approx(m.rows[-1].cte_ppm)
    spec.high_K = 500
    with pytest.raises(ValueError, match="range"):
        homogenize(spec, {"a" * 64: m})


def test_layer_rules_of_mixtures():
    from optimizer.mechanics.laminate import homogenize, Stack

    cards = {}
    for k, e in [("a", 100.0), ("b", 200.0)]:
        raw = sample()
        raw["rows"][0].update(E_GPa=e, nu=0, cte_ppm=e / 10)
        cards[k * 64] = Material(**raw)
    s = Stack(
        part="BT",
        source="test",
        reference_K=300,
        low_K=300,
        high_K=400,
        layers=[dict(mm=1, revision=k * 64) for k in ("a", "b")],
    )
    r = homogenize(s, cards)
    assert r.rows[0].E_GPa == pytest.approx(150)
    assert r.orthotropic.E3_GPa == pytest.approx(400 / 3)
    assert r.rows[0].cte_ppm == pytest.approx(50 / 3)
    assert r.orthotropic.cte3_ppm == pytest.approx(15)


def test_directional_result():
    from types import SimpleNamespace
    from optimizer.mechanics.references import crystal
    from optimizer.mechanics.results import invariants, strength_checks

    raw = crystal().model_dump()
    raw["orientation"] = dict(axis1=[0, 1, 0], axis2=[0, 0, 1])
    for key in ("tension1", "compression2", "shear12", "shear23", "shear13", "compression1"):
        raw.setdefault("allowables", {})[key] = dict(source="test", points=[(300, 10), (400, 20)])
        raw["evidence"][key] = raw["evidence"]["E_GPa"]
    m = Material.model_validate(raw)
    tensor = np.array([[1, 8, -3, 4, -6, 7], [1, 12, -2, 1, 9, 1]], float)
    mesh = SimpleNamespace(
        entity=np.array([1, 1]),
        temperature=np.array([300.0, 400.0]),
        cells=np.array([[0] * 4, [1] * 4]),
        points=np.eye(3),
    )
    row = strength_checks(mesh, {1: m}, *invariants(tensor), tensor)["1"]
    assert row["tension1"]["ratio"] == 0.8 and row["tension1"]["element"] == 1
    assert row["tension1"]["xyz_mm"] == [1, 0, 0] and row["tension1"]["factor"] == 1.25
    assert row["compression2"]["ratio"] == 0.3 and row["compression1"]["factor"] is None
    assert [row[k]["ratio"] for k in ("shear12", "shear23", "shear13")] == [0.6, 0.7, 0.4]


def test_csv_api_and_isolation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from gui import server
    from gui.mechanics import fingerprint
    from optimizer.mechanics.card_csv import encode
    import json

    monkeypatch.setattr(server, "ROOT", tmp_path)
    root = tmp_path / "plugin/data/mechanics"
    root.mkdir(parents=True)
    raw = Material(**sample()).model_dump(mode="json")
    old = root / (fingerprint(raw) + ".json")
    old.write_text(json.dumps(raw))
    before = old.read_bytes()
    base = "http://127.0.0.1:8766"
    client = TestClient(server.app, base_url=base, client=("127.0.0.1", 1234), headers={"Origin": base})
    api = "/api/mechanics/"
    csv = client.get(api + "references").json()["csv"]

    def send(text, **kw):
        return client.post(api + "import-csv", json=dict(csv=text, **kw))

    review = send(csv)
    assert review.status_code == 200, review.text[:200]
    keys = list(review.json()["cards"])
    assert len(keys) == 10
    assert send(csv + "\nbad", confirm=keys).status_code == 422
    assert send(csv, confirm=keys[:-1]).status_code == 409
    assert len(client.get(api + "cards").json()) == 1
    assert send(csv, confirm=keys).json()["added"] == 10
    assert send(csv, confirm=keys).json()["added"] == 0
    assert send(encode([Material(**sample())]), confirm=[fingerprint(raw)]).json()["added"] == 0
    assert old.read_bytes() == before and len(list((root / "v3").glob("*.json"))) == 10
    cards = client.get(api + "cards").json()
    assert len(cards) == 11
    assert client.post(api + "cards", json=cards[keys[0]]).json()["id"] == keys[0]
    assert client.post(api + "export-csv", json=cards[keys[0]]).status_code == 200


def test_batch_rollback(tmp_path, monkeypatch):
    from gui.mechanical_import import publish
    from gui.mechanics import fingerprint
    import os

    link = os.link
    raw = [Material(**dict(sample(), name=n)).model_dump(mode="json") for n in ["first", "second"]]
    batch = {fingerprint(m): m for m in raw}

    def conflict(src, dst):
        if dst.stem == fingerprint(raw[1]):
            dst.write_text("concurrent user file")
        link(src, dst)

    monkeypatch.setattr(os, "link", conflict)
    with pytest.raises(FileExistsError):
        publish(tmp_path, batch, fingerprint)
    (only,) = tmp_path.iterdir()
    assert only.read_text() == "concurrent user file"


def test_engineering_constants_bounds():
    from optimizer.mechanics.card_csv import encode, decode

    raw = sample()
    raw["rows"][0]["nu"] = 0.6
    with pytest.raises(ValueError, match="Poisson"):
        Material(**raw)
    card = Material(
        **raw, orthotropic=dict(E2_GPa=10, E3_GPa=10, nu13=0.2, nu23=0.3, G12_GPa=3, G23_GPa=4, G13_GPa=5)
    )
    assert decode(encode([card])) == [card]
    with pytest.raises(ValueError, match="positive definite"):
        Material(**raw, orthotropic=dict(card.orthotropic.model_dump(), E2_GPa=1000))


def test_rotated_calculix_global_tensor(tmp_path):
    from .test_mechanics import fixture, ccx
    from optimizer.mechanics.results import invariants, strength_checks

    design, settings = fixture(mode="rod")
    for key, m in settings.materials.items():
        settings.materials[key] = Material(
            **m.model_dump(),
            orthotropic=dict(E2_GPa=80, E3_GPa=60, nu13=0.2, nu23=0.2, G12_GPa=38, G13_GPa=33, G23_GPa=31),
            orientation=dict(axis1=[0, 1, 0], axis2=[-1, 0, 0]),
            allowables={"compression2": dict(source="coupon", points=[[343.15, 60]])},
        )
    mesh, (_, stress, _) = ccx(tmp_path, design, settings)
    np.testing.assert_allclose(stress[:, 0], -40, atol=0.001)
    np.testing.assert_allclose(stress[:, 1:], 0, atol=0.001)
    checks = strength_checks(mesh, settings.materials, *invariants(stress), stress)
    assert checks["1"]["compression2"]["factor"] == pytest.approx(1.5, rel=1e-4)


def test_diamond_crystal_range():
    from optimizer.mechanics.references import crystal

    m = crystal(carbon=True)
    assert m.converted_reference_K == 300 and m.rows[0].K == 300
    assert m.orthotropic_T[0].G12_GPa == 576.6
    assert m.rows[-1].E_GPa < m.rows[0].E_GPa
    assert m.rows[-1].nu != m.rows[0].nu
    with pytest.raises(ValueError, match="outside evidence"):
        m.curves(np.array([0]), [298.15, 400])
