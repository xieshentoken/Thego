"""Contract for the original shared liquid mesh, baseline-only Colab path."""
import json
from threading import Event

import pytest

from gui.colab_shared import baseline_inputs, verify_audit
from optimizer.cht import shared_workflow
from optimizer.cht.shared_runtime import native_foam
from optimizer.colab_worker import Worker


def test_shared_worker_stops_after_baseline(tmp_path, monkeypatch):
    request = dict(identity={"study": "123456789abc", "scope": "shared-baseline"},
                   input={"sha256":"test"}, limit_h=1, foam_bashrc="/example/bashrc")
    folder = tmp_path / "cht-workflow" / request["identity"]["study"]
    folder.mkdir(parents=True)
    (folder / "binding.json").write_text(json.dumps({"mesh_kind":"shared-tet"}))
    for name in ("conditions", "config-snapshot", "materials-snapshot"):
        (folder / (name+".json")).write_text("{}")
    worker = Worker(tmp_path, request)
    rows = []

    def solve(case, path, state, settings, cancel, progress, *, runner):
        assert path == folder and runner.func == native_foam
        assert runner.keywords["bashrc"] == request["foam_bashrc"]
        progress("OpenFOAM iteration 150")
        assert worker.status["iteration"] == 150
        return {"accepted":True}

    monkeypatch.setattr(shared_workflow, "baseline", solve)
    monkeypatch.setattr(worker, "publish", lambda *args: rows.append(args))
    worker.run_cht(tmp_path)
    assert rows == [("baseline", folder/"baseline", {"accepted":True})]


def test_disallow_overwrite_and_wrong_mesh(tmp_path):
    path = tmp_path / "binding.json"
    path.write_text('{"mesh_kind":"strict"}')
    with pytest.raises(ValueError, match="original"):
        baseline_inputs(tmp_path, tmp_path, {}, None)
    path.write_text('{"mesh_kind":"shared-tet"}')
    (tmp_path/"baseline").mkdir()
    with pytest.raises(ValueError, match="already"):
        baseline_inputs(tmp_path, tmp_path, {}, None)


def test_check_monitored_max_and_heat(tmp_path):
    expected = {"conditions":{"monitors":["body6","body8"], "energy_tolerance":0.025},
                "materials":{"body6":{"power_W":400}, "body8":{"power_W":400}}}
    binding = {"cell_counts":{"body6":1,"body8":1}}
    audit = dict(region="body8", peak_K=362, iteration=150, input_power_W=800,
                 solid_out_W=795, farfield_out_W=799, accepted=True)
    for region, value in (("body6",350),("body8",362)):
        path = tmp_path/"150"/region
        path.mkdir(parents=True)
        (path/"T").write_text(f"internalField uniform {value};\n")
    verify_audit(tmp_path, binding, expected, audit)
    for key, value in (("region","body6"), ("peak_K",350), ("input_power_W",801), ("solid_out_W",700)):
        with pytest.raises(ValueError):
            verify_audit(tmp_path, binding, expected, {**audit,key:value})


def test_native_command_requires_pinned_version(tmp_path):
    rc = tmp_path/"environment file"
    rc.write_text("export WM_PROJECT_VERSION=v2512\n")
    native_foam(tmp_path, 'echo "$OMPI_MCA_rmaps_base_oversubscribe"', "out", Event(), 5, bashrc=str(rc))
    assert (tmp_path/"out").read_text().strip() == "1"
    rc.write_text("export WM_PROJECT_VERSION=v2412\n")
    with pytest.raises(ValueError, match="exited"):
        native_foam(tmp_path, "true", "out", Event(), 5, bashrc=str(rc))
