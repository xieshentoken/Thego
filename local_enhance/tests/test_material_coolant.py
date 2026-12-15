import io
import json

import numpy as np
import pytest
from fastapi import UploadFile

from gui.cht_workflow import operating_upload
from optimizer.cht.coolant import compile_coolant, delta_h, property_at, thermo_text
from optimizer.material_laws import Binding

FIELDS = {"k": 0.5, "rho": 1000.0, "cp": 4000.0, "viscosity_Pa_s": 0.001}
CP = {"kind": "table", "points": [[290.0, 3980.0], [350.0, 4100.0]]}
MU = {
    "kind": "exponential",
    "range_K": [290.0, 350.0],
    "coefficients": [1.0e-5, 1400.0],
}


def test_temperature_models():
    spec = {
        "inlet_K": 300.0,
        "density_kg_m3": 1000.0,
        "k_W_mK": 0.5,
        "cp_J_kgK": 4000.0,
        "viscosity_Pa_s": 0.001,
        "coolant_models": compile_coolant({"mu": MU, "cp": CP}, 300.0),
    }
    assert property_at(spec, "mu", 310.0) == pytest.approx(
        1.0e-5 * np.exp(1400 / 310), rel=0.005
    )
    assert delta_h(spec, np.array([300.0, 310.0]), 300.0) == pytest.approx(
        [0.0, 40100.0]
    )
    assert "icoPolynomial" in thermo_text(spec) and "Pr " not in thermo_text(spec)
    with pytest.raises(ValueError, match="outside"):
        property_at(spec, "k", 360.0)
    with pytest.raises(ValueError, match="error"):
        compile_coolant(
            {
                "cp": {
                    "kind": "table",
                    "points": [
                        [290, 100],
                        [299, 10],
                        [300, 2000],
                        [301, 10],
                        [350, 100],
                    ],
                }
            },
            300,
        )


def test_real_preview_binding_and_checksum(tmp_path):
    metadata = {
        "solids": [
            {"id": 1, "name": "Plate"},
            {"id": 2, "name": "Heater"},
            {"id": 3, "name": "Liquid"},
        ]
    }
    (tmp_path / "step.json").write_text(json.dumps(metadata))
    spec = {
        "fluid_body": "Liquid",
        "fluid_label": "Liquid",
        "density_kg_m3": 995,
        "cp_J_kgK": 3900,
        "k_W_mK": 0.52,
        "viscosity_Pa_s": 0.001,
        "inlet_K": 310,
        "flow_L_min": 1,
        "inlet": {"center_mm": [1, 0, 0]},
        "outlet": {"center_mm": [8, 0, 0]},
        "solids": {
            "Plate": {"role": "heatsink", "k": 391, "cp": 385, "rho": 8910},
            "Heater": {"role": "chip", "k": 130, "cp": 700, "rho": 3200, "power_W": 5},
        },
    }
    binding = Binding(
        key="cp",
        label="test",
        role="fluid",
        mode="vary",
        law=CP,
        profile_id="a" * 32,
        digest="a" * 64,
    )

    def read(bindings):
        part = {"role": "fluid", "material": FIELDS, "bindings": bindings}
        (tmp_path / "config.json").write_text(
            json.dumps({"cad": {"parts": {"3": part}}})
        )
        return operating_upload(
            UploadFile(io.BytesIO(json.dumps(spec).encode()), filename="liquid.json"),
            tmp_path,
        )

    *_, old = read({})
    _, _, eff, new = read({"cp": binding.model_dump()})
    assert new != old and eff.cp_J_kgK == pytest.approx(4020.0)
    assert eff.model_dump()["coolant_models"]["cp"]["error"] < 1.0e-8
