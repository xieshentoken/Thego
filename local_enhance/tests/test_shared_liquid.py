"""Contracts used by the common-grid CHT workflows."""
from pathlib import Path
import json

import pytest

from optimizer.cht.operating_input import parse_document, thermal_conditions
from optimizer.cht.liquid_input import stage_config
from optimizer.cht.shared_workflow import convergence, sample_series
from optimizer.cht.step_materials import snapshot
from optimizer.cht.optimization import workflow_config


def test_native_min_max_writer_columns(tmp_path):
    folder = tmp_path / "postProcessing/body7/peak_body7/0"
    folder.mkdir(parents=True)
    (folder / "fieldMinMax.dat").write_text(
        "# Time min(T) max(T)\n10 332.0 354.0\n20 332.1 353.9\n", encoding="ascii")
    assert sample_series(tmp_path, "body7", "peak_body7", peak=True) == {10: 354.0, 20: 353.9}


def test_generated_enclosure_does_not_change_step_part_ids(tmp_path):
    metadata = {"solids": [{"id": 1, "name": "Sink", "bounds_mm": [1, 1, 1, 2, 2, 2]},
                           {"id": 2, "name": "Chip", "bounds_mm": [1, 1, 2, 2, 2, 3]}]}
    body = {"k": 391, "rho": 8910, "cp": 385, "emissivity": 0.8}
    document = {"mode": "radiation", "ambient_K": 298.15,
                "enclosure": {"lo_mm": [0, 0, 0], "hi_mm": [4, 4, 4]},
                "solids": {"Sink": {**body, "role": "heatsink"},
                           "Chip": {**body, "role": "chip", "power_W": 1}}}
    raw_spec = json.dumps(document).encode()
    spec = parse_document("test.json", raw_spec, metadata)
    raw, names = stage_config(spec, metadata, "test")
    assert set(raw["cad"]["parts"]) == {"1", "2"}
    assert names["air"]["virtual"] and names["air"]["physical"] == 3
    settings = {**thermal_conditions(spec.model_dump(mode="json")), "design": ["body1"], "monitors": ["body2"],
                "temperature_limit_K": None, "budget_mm3": None}
    bound = {"mesh_kind": "shared-tet", "air": "air", "virtual_fluid": True, "solids": ["body1", "body2"],
             "tags": {key: value["physical"] for key, value in names.items()}}
    bound["materials"] = snapshot(raw, metadata, bound, settings, operating=spec.model_dump(mode="json"))
    cfg = workflow_config(raw, tmp_path, tmp_path, bound, settings)
    assert set(cfg.raw["cad"]["parts"]) == {"1", "2"}
    assert bound["materials"]["body1"]["epsilon"] == 0.8
    assert bound["materials"]["air"]["name"] == "Air"
    document["solids"]["Sink"].pop("emissivity")
    with pytest.raises(ValueError, match="emissivity"):
        parse_document("test.json", json.dumps(document).encode(), metadata)


def test_shared_snapshot_uses_operating_liquid_properties():
    metadata = {"solids": [{"id": 1, "name": "Plate"}, {"id": 2, "name": "Heater"}, {"id": 3, "name": "Channel"}]}
    document = {"mode": "liquid", "fluid_body": "Channel", "fluid_label": "Glycol mix",
                "density_kg_m3": 1050, "cp_J_kgK": 3650, "k_W_mK": 0.42, "viscosity_Pa_s": 0.0031,
                "inlet_K": 295, "flow_L_min": 1, "inlet": {"center_mm": [1, 0, 0]},
                "outlet": {"center_mm": [8, 0, 0]},
                "solids": {"Plate": {"role": "heatsink", "k": 391, "cp": 385, "rho": 8910},
                           "Heater": {"role": "chip", "k": 130, "cp": 700, "rho": 3200, "power_W": 5}}}
    spec = parse_document("glycol.json", json.dumps(document).encode(), metadata)
    source = {"cad": {"parts": {"1": {"role": "heatsink", "material": {"k_d": 1660.}}}},
              "materials": {"porosity_reference_fraction": .62}, "output": {"quantize_levels": [0., .3, 1.]}}
    raw, names = stage_config(spec, metadata, "glycol", {"v_min": 0., "composite_v_max": .6,
                              "allow_pure_diamond": True, "problem2": {"levels": [0., .6, 1.]}}, source_config=source)
    assert raw["cad"]["parts"]["1"]["material"]["k_d"] == 1660.
    assert raw["materials"]["porosity_reference_fraction"] == .62
    assert raw["output"]["quantize_levels"] == [0., .3, 1.]
    bound = {"mesh_kind": "shared-tet", "air": "coolant", "solids": ["body1", "body2"],
             "tags": {key: value["physical"] for key, value in names.items()}}
    settings = {"design": ["body1"], "radiation": False}
    materials = snapshot(raw, metadata, bound, settings, operating=spec.model_dump(mode="json"))
    assert materials["coolant"] == {"name": "Glycol mix", "k": [0.42] * 3, "rho": 1050, "cp": 3650,
                                    "viscosity_Pa_s": 0.0031, "power_W": 0.0, "epsilon": 0.0}
    with pytest.raises(ValueError, match="operating file"):
        snapshot(raw, metadata, bound, settings)


def test_radiation_window_counts_wall_flux_and_qr_once(tmp_path):
    for region, monitor, value in (
        ("air", "wetHeat", ".65"), ("air", "wetRadiation", "-.35"),
        ("air", "farHeat", "-.65"), ("air", "farRadiation", ".35"),
        ("body2", "peak_body2", "315 316"),
    ):
        folder = tmp_path / "postProcessing" / region / monitor / "0"
        folder.mkdir(parents=True)
        (folder / "monitor.dat").write_text(
            "".join(f"{time} {value}\n" for time in range(10, 61, 10)), encoding="ascii")

    class Residuals:
        def maximum(self, end, window_size):
            assert window_size == 50
            return {"h": 1e-7}

    audit = convergence(tmp_path, ["body2"], {"mode": "radiation"}, {"air": "air", "has_ports": False},
                        1.0, {"radiation": True, "peak_tolerance_K": .1,
                              "energy_tolerance": .025, "residual_tolerance": .02}, Residuals(), 60)
    assert audit["checks"]["energy_balance"] and all(audit["checks"].values())
    assert audit["energy_error"] == {"wet_window": 0, "farfield_window": 0}

    partial = tmp_path / "postProcessing/air/farRadiation/0/monitor.dat"
    partial.write_text(partial.read_text().rstrip("\n"), encoding="ascii")
    assert convergence(tmp_path, ["body2"], {"mode": "radiation"}, {"air": "air", "has_ports": False},
                       1.0, {"radiation": True, "peak_tolerance_K": .1,
                             "energy_tolerance": .025, "residual_tolerance": .02}, Residuals(), 60) is None


def test_v2512_restart_uses_absolute_samples_and_only_new_steps(tmp_path):
    for region, monitor, value in (("air", "wetHeat", "1"), ("air", "farHeat", "-1"),
                                   ("body16", "peak_body16", "310 353.46")):
        folder = tmp_path / "postProcessing" / region / monitor / "222"
        folder.mkdir(parents=True)
        (folder / "monitor.dat").write_text(
            "".join(f"{t} {value}\n" for t in range(220, 281, 10)), encoding="ascii")

    class Residuals:
        def maximum(self, end, window_size):
            assert window_size == 50
            return {"h_initial": .01}

    def audit(end):
        return convergence(tmp_path, ["body16"], {}, {"air": "air", "has_ports": False}, 1.,
                           {"radiation": False, "peak_tolerance_K": .1, "energy_tolerance": .025,
                            "residual_tolerance": .02}, Residuals(), end, start=222)

    assert audit(271) is None
    assert audit(272)["window"] == [230, 270]
    assert audit(281)["window"] == [240, 280]
    log = tmp_path / "postProcessing/body16/peak_body16/222/monitor.dat"
    log.write_text(log.read_text().replace("250 310 353.46", "250 310 353.58"))
    assert not audit(281)["checks"]["steady_peaks"]
    log.write_text(log.read_text().replace("250 310 353.58\n", ""))
    assert audit(281) is None


def test_restart_stops_after_two_stable_pressure_windows(tmp_path):
    from optimizer.cht.shared_workflow import native_solve, STOP_FILE

    ports = dict(wetHeat=950, inlet_mass=-.02, outlet_mass=.02, inlet_bulk=300,
                 outlet_bulk=311.875, inlet_pressure=50, outlet_pressure=0)
    for key, value in {**ports, "peak_body16": "310 353.46"}.items():
        folder = tmp_path / "postProcessing" / ("coolant" if key in ports else "body16") / key / "222"
        folder.mkdir(parents=True)
        (folder / "monitor.dat").write_text("".join(f"{t} {value}\n" for t in range(230, 331, 10)))

    def run(root, command, log, cancel, timeout, collect):
        with (root / log).open("w") as stream:
            for step in range(223, 332):
                stream.write(f"Time = {step}\n")
                for field in ("h", "p_rgh", "Ux", "Uy", "Uz"):
                    stream.write(f"Solving for {field}, Initial residual = 0.01, Final residual = 0.0001,\n")
                stream.write("ExecutionTime = 1 s\n")
                stream.flush()
                collect()
                if (root / STOP_FILE).exists():
                    assert step >= 320
                    checkpoint = root / str(step) / "coolant"
                    checkpoint.mkdir(parents=True)
                    (checkpoint / "U").touch()
                    return
        pytest.fail("Restart never requested writeNow")

    step, reason, report = native_solve(
        tmp_path, dict(density_kg_m3=1000, flow_L_min=1.2, cp_J_kgK=4000),
        dict(air="coolant", has_ports=True, materials={"body16": {"power_W": 950}}),
        dict(monitors=["body16"], runtime_limit_h=3, radiation=False, peak_tolerance_K=.1,
             energy_tolerance=.025, residual_tolerance=.02), 222, 1200, None, lambda _: None,
        verify=True, runner=run)
    assert reason == "threshold_stop" and step < 332
    assert all(report["checks"].values())


def test_shared_mesh_is_local_for_colab(tmp_path):
    from gui.colab_results import study_inputs

    (tmp_path / "binding.json").write_text(json.dumps({"mesh_kind": "shared-tet"}))
    with pytest.raises(ValueError, match="Shared STEP mesh studies run locally"):
        study_inputs(tmp_path, tmp_path, None)


def test_operating_preview_uses_saved_coolant_and_binds_confirmation(tmp_path):
    from io import BytesIO
    from fastapi import UploadFile
    from gui.cht_workflow import operating_upload

    metadata = {"solids": [{"id": 1, "name": "Plate"}, {"id": 2, "name": "Heater"}, {"id": 3, "name": "Channel"}]}
    document = {"mode": "liquid", "fluid_body": "Channel", "fluid_label": "File liquid",
                "density_kg_m3": 1050, "cp_J_kgK": 3650, "k_W_mK": 0.42, "viscosity_Pa_s": 0.0031,
                "inlet_K": 295, "flow_L_min": 1, "inlet": {"center_mm": [1, 0, 0]},
                "outlet": {"center_mm": [8, 0, 0]},
                "solids": {"Plate": {"role": "heatsink", "k": 391, "cp": 385, "rho": 8910},
                           "Heater": {"role": "chip", "k": 130, "cp": 700, "rho": 3200, "power_W": 5}}}
    (tmp_path/"step.json").write_text(json.dumps(metadata))

    def preview(k):
        values = {"k": k, "rho": 998, "cp": 4111, "viscosity_Pa_s": .001}
        raw = {"cad":{"parts":{"3":{"role":"fluid", "material": values}}}}
        (tmp_path/"config.json").write_text(json.dumps(raw))
        file = UploadFile(BytesIO(json.dumps(document).encode()), filename="liquid.json")
        return operating_upload(file, tmp_path)[2:]

    spec, digest = preview(.62)
    assert (spec.k_W_mK, spec.cp_J_kgK, spec.density_kg_m3, spec.viscosity_Pa_s) == (.62,4111,998,.001)
    assert digest != preview(.60)[1]
