import math

import numpy as np
import pytest

from optimizer.material_laws import Law
from optimizer.mechanics.model import Material, Settings

from . import test_thermal_registry
from .test_mechanics import ccx, fixture
from .test_thermal_registry import API

registry = test_thermal_registry.registry


def test_expression_and_fit(registry):
    client = registry[0]
    model = {
        "kind": "expression",
        "expression": "0.001*exp(1000*(1/T-1/Tref))",
        "range_K": [280.0, 360.0],
        "reference_K": 300.0,
    }
    law = Law(**model)
    law.check("mu")
    assert law.at(330) == pytest.approx(0.001 * math.exp(1000 * (1 / 330 - 1 / 300)))
    assert law.thermal_curve().at(330) == pytest.approx(law.at(330), rel=0.005)
    for expr in [
        "foo(T)",
        "T.real",
        "0/0",
        "exp(800)",
        "T**20",
        "sqrt(-1)",
        "1/(T-320)",
    ]:
        with pytest.raises(ValueError):
            Law(**{**model, "expression": expr}).check("mu")
    path = API + "/fit/k?degree=1"
    points = [[300.0, 390.0], [350.0, 380.0], [400.0, 370.0]]
    r = client.post(path, json={"kind": "table", "points": points})
    assert r.status_code == 200, r.text
    assert r.json()["law"]["measured"] == points
    assert r.json()["report"]["max_relative"] < 1.0e-9
    points[1][1] = 900.0
    assert (
        client.post(path, json={"kind": "table", "points": points}).status_code == 422
    )


def test_concentration(registry):
    client = registry[0]
    files = {
        "materials.csv": "material_id,name,kind,k_W_mK,rho_kg_m3,cp_J_kgK\nf,Test,fluid,.5,980,4000",
        "properties.csv": "material_id,property,T_K,mass_fraction,value,unit\n"
        + "\n".join(
            f"f,mu,{t},{v},{1200 - t + 10 * v},mPa*s"
            for t in (290, 350)
            for v in (0.2, 0.6)
        ),
    }
    p = client.post(API + "/library/tables", json={"files": files})
    assert p.status_code == 200, p.text
    law = Law.model_validate(p.json()["rows"][0]["draft"]["laws"]["mu"])
    assert law.axis == "mass_fraction"
    assert law.at_concentration(0.4).at(320.0) == pytest.approx(0.884)
    with pytest.raises(ValueError):
        law.at_concentration(0.75)


@pytest.mark.parametrize("model", ["orthotropic", "norton"])
def test_advanced_ccx(tmp_path, model):
    source, settings = fixture(mode="rod")
    raw = settings.model_dump()
    raw["steps"] = [1.0]
    for props in raw["materials"].values():
        if model == "orthotropic":
            props["orthotropic"] = {
                "E2_GPa": 75.0,
                "E3_GPa": 60.0,
                "nu13": 0.2,
                "nu23": 0.19,
                "G12_GPa": 33.0,
                "G13_GPa": 30.0,
                "G23_GPa": 31.0,
            }
        else:
            props["norton"] = {"A": 1.0e-9, "n": 3.0}
    validated = Settings.model_validate(raw)
    _, (_, stress, _) = ccx(tmp_path, source, validated)
    if model == "orthotropic":
        np.testing.assert_allclose(stress[:, 0], -50.0, atol=0.06)
        props["orthotropic"]["nu13"] = 4.0
        with pytest.raises(ValueError, match="positive definite"):
            Material.model_validate(props)
    else:
        assert np.all((-50.0 < stress[:, 0]) & (stress[:, 0] < -10.0)), stress[:, 0]
        raw["steps"] = [0.5, 1.0]
        with pytest.raises(ValueError, match="hold"):
            Settings.model_validate(raw)


def test_explicit_mu_conversion_and_stale_inputs(registry):
    client = registry[0]
    rho = {"kind": "constant", "value": 1000.0}
    nu = {"kind": "constant", "value": 1e-6}

    def derive():
        return client.post(API + "/derive-mu", json={"rho": rho, "nu_kin": nu})

    assert derive().json()["law"]["value"] == pytest.approx(0.001)
    rho = {"kind": "table", "points": [[290.0, 1000.0], [350.0, 900.0]]}
    nu = {"kind": "table", "points": [[300.0, 1.0e-6], [360.0, 4.0e-7]]}
    result = derive()
    assert result.status_code == 200, result.text
    mu = Law(**result.json()["law"])
    assert mu.bounds() == (300.0, 350.0)
    for t in np.linspace(300.0, 350.0, 101):
        assert mu.at(t) == pytest.approx(Law(**rho).at(t) * Law(**nu).at(t), rel=0.005)
    card = {
        "name": "conversion",
        "kind": "fluid",
        "evidence": "test",
        "laws": {"rho": rho, "nu_kin": nu, "mu": result.json()["law"]},
    }
    assert client.post(API + "/profiles", json=card).status_code == 201
    rho["points"][0][1] = 980.0
    assert client.post(API + "/profiles", json=card).status_code == 422
    nu["points"][0][0] = 355.0
    assert derive().status_code == 422
