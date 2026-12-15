import numpy as np
import pytest

from optimizer.cad_setup import composite
from optimizer.config import load_config
from optimizer.material_laws import Binding


def binding(key, law, mode="vary", at_K=None):
    return Binding(
        key=key,
        law=law,
        mode=mode,
        role="heatsink",
        label="test",
        at_K=at_K,
        profile_id="0" * 32,
        digest="f" * 64,
    )


def curve(a, b):
    return {"kind": "table", "points": [(280.0, a), (380.0, b)]}


def make(bindings, model="particles"):
    m = {
        "k_Cu": 400.0,
        "k_d": 1800.0,
        "R_dc": 1.0e-8,
        "d_um": 100.0,
        "cp_Cu": 385.0,
        "rho_Cu": 8900.0,
        "rho_d": 3500.0,
        "cp_d": 510.0,
        "porosity_max": 0.04,
    }
    cfg = load_config(
        None,
        {
            "materials": {
                "T_ref": 300.0,
                "kCu_T_coeff": 0.001,
                "kd_T_exponent": 0.7,
                "cp_Cu": [385.0, 0.3],
            }
        },
    )
    for key, b in bindings.items():
        if not b.law.grid:
            m[key] = b.at(300.0)
    return composite(m, model, cfg, bindings=bindings)


@pytest.mark.parametrize("model", ["particles", "dem"])
def test_constituent_derivatives(model):
    mat = make(
        {
            "k_Cu": binding("k", curve(405.0, 380.0)),
            "k_d": binding("k", curve(1960.0, 1500.0)),
            "rho_Cu": binding("rho", curve(8900.0, 8700.0)),
            "cp_d": binding("cp", curve(480.0, 610.0)),
        },
        model,
    )
    x = np.array([0.15, 0.32])
    t = np.array([305.0, 317.0])
    for f, dx, dt in [
        (mat.kappa, mat.dkappa, mat.dkappa_dT),
        (mat.enthalpy, mat.denthalpy_dv, mat.rho_cp),
    ]:
        for derivative, a, b in [(dx, 1.0e-5, 0), (dt, 0, 1.0e-4)]:
            numeric = (f(x + a, t + b) - f(x - a, t - b)) / (2 * (a + b))
            np.testing.assert_allclose(derivative(x, t), numeric, rtol=2.0e-6)
    assert mat.kappa(1.0, 330.0) == pytest.approx(1730.0)
    assert mat.dkappa(1.0, 330.0) == 0
    with pytest.raises(ValueError, match="outside"):
        mat.kappa(0.2, 381.0)


def test_frozen_matrix_grid_and_constant_override():
    grid = {
        "kind": "grid",
        "grid": [
            (t, v, 400 + 600 * v - 0.1 * (t - 300))
            for t in [280, 380]
            for v in [0, 0.4, 0.99]
        ],
    }
    mat = make(
        {
            "effective_k": binding("k", grid, "freeze", 320.0),
            "k_d": binding("k", curve(1800.0, 1500.0), "freeze", 300.0),
            "cp_Cu": binding("cp", {"kind": "constant", "value": 385.0}, "constant"),
        }
    )
    assert mat.kappa(0.3, 350.0) == pytest.approx(578.0)
    assert mat.dkappa(0.3, 350.0) == pytest.approx(600.0)
    assert mat.dkappa_dT(0.3, 350.0) == 0
    assert mat.kappa(1.0, 350.0) == pytest.approx(1740.0)
    assert mat.cp(0.0, 350.0) == pytest.approx(385.0)
    assert mat.cp_T_dependent is False
    live = make({"effective_k": binding("k", grid)})
    assert live.dkappa_dT(0.3, 350.0) == pytest.approx(-0.1)
    with pytest.raises(ValueError):
        live.kappa(0.999, 320.0)


def test_constituent_requires_explicit_effective_removal():
    from optimizer.cad_setup import CadPart
    from plugin.thermal_registry.assignment import Change, apply_fields
    from plugin.thermal_registry.profiles import Draft, Profile

    grid = {
        "kind": "grid",
        "grid": [[t, v, 400.0 + v] for t in [295.0, 360.0] for v in [0.0, 0.7]],
    }
    part = CadPart(
        role="heatsink",
        composite_model="particles",
        bindings={"effective_k": binding("k", grid)},
    )
    card = Profile.create(
        Draft(name="Matrix", evidence="test", laws={"k": curve(400.0, 390.0)}), None
    )
    data = Change(
        part=1, profile_id=card.id, location="matrix", fields={"k": {"mode": "vary"}}
    )
    with pytest.raises(ValueError, match="Confirm removing effective_k"):
        apply_fields(part, data, card, 300.0, None, set())
    _, removed = apply_fields(
        part,
        data.model_copy(update={"replace_effective": True}),
        card,
        300.0,
        None,
        set(),
    )
    assert removed == ["effective_k"] and list(part.bindings) == ["k_Cu"]
