"""GUI server API (in-process, no sockets): preview, a full coarse run, live fields, reopening runs."""
import re
import time

import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from gui import server  # noqa: E402

from .conftest import COARSE  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch, isolated_trash):
    # write GUI runs into a temporary "cases" tree
    case_dir = tmp_path / "cases" / "coarse"
    case_dir.mkdir(parents=True)
    import json

    (case_dir / "config.json").write_text(json.dumps(COARSE))
    monkeypatch.setattr(server, "ROOT", tmp_path)
    server.JOBS.clear()
    server.CURRENT["id"] = None
    return TestClient(server.app, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"})


def test_index_and_static(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Conductivity Workbench" in response.text
    for asset in ("app.css", "app.js"):
        linked_url = re.search(rf'"(/static/{re.escape(asset)}\?v=[^"]+)"', response.text)
        assert linked_url is not None
        assert client.get(linked_url[1]).status_code == 200


@pytest.mark.parametrize(("config", "field"), [
    ({"analysis": {"type": "transient", "dt": "abc"}}, "analysis.dt"),
    ({"analysis": {"type": "transient", "ks_window_start": 1.1}}, "analysis.ks_window_start"),
    ({"analysis": {"type": "transient", "time_steps": [0.1, 0.3], "ks_window_start": 0.4}}, "analysis.ks_window_start"),
    ({"analysis": {"type": "transient", "time_steps": []}}, "analysis.time_steps"),
    ({"manufacturing": {"min_mesh_size_mm": -1}}, "manufacturing.min_mesh_size_mm"),
    ({"manufacturing": {"design_voxel_size_mm": [2]}}, "manufacturing.design_voxel_size_mm"),
])
def test_preview_and_run_reject_invalid_new_settings(client, config, field):
    for endpoint in ("preview", "run"):
        response = client.post(f"/api/{endpoint}", json={"case": "coarse", "config": config})
        assert response.status_code == 422
        assert field in response.json()["detail"]


def test_design_is_displayed_before_convergence(client):
    html = client.get("/").text
    assert html.index('aria-labelledby="h-design"') < html.index('aria-labelledby="h-conv"')


def test_step_setup_is_a_separate_page_with_its_own_assets(client):
    html = client.get("/").text
    assert '<main class="main" id="results-page">' in html
    assert 'aria-controls="step-setup" aria-expanded="false" disabled' in html
    assert '<main class="main model-setup" id="step-setup" aria-labelledby="step-setup-heading" hidden>' in html
    assert 'id="step-editor-scroll" role="region" aria-label="Material card settings" tabindex="0"' in html
    setup = html.split('class="step-workspace"', 1)[1].split("</main>", 1)[0]
    editor, parts = setup.split('class="card step-parts-panel"', 1)
    assert 'id="step-preview"' in editor and 'id="step-editor"' in editor and 'id="step-parts"' not in editor
    assert 'id="step-part-fields"' in parts and 'id="step-parts"' in parts
    assert html.index('id="step-save"') < html.index('class="step-workspace"')
    assert 'id="step-save-status" role="status"' in html
    search = re.search(r'<input\b[^>]*\bid="step-part-filter"[^>]*>', parts)
    assert search is not None
    assert all(attribute in search[0] for attribute in (
        'type="search"', 'aria-label="Find a part"', 'aria-controls="step-parts"',
    ))
    assert 'id="step-defaults"' in parts
    assert 'id="step-column-scroll" type="range"' in html and 'aria-controls="step-table-scroll"' in html
    assert 'data-step-projection="orthographic"' in html and 'data-step-projection="perspective"' in html
    for asset in ("cad_setup.css", "cad_setup_preview.js", "cad_setup_table.js"):
        linked_url = re.search(rf'"(/static/{re.escape(asset)}(?:\?v=[^"]+)?)"', html)
        assert linked_url is not None
        assert client.get(linked_url[1]).status_code == 200


def test_cases_and_preview(client):
    assert [c["case"] for c in client.get("/api/cases").json()] == ["coarse"]
    cfg = client.get("/api/cases/coarse").json()
    p = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()
    assert p["cells"] > p["design_cells"] > 0
    assert p["material"]["ok"] and p["material"]["ratio"] > 1
    assert {b["zone"] for b in p["blocks"]} == {"chip", "tim1", "heatsink"}
    bad = dict(cfg, optimization={**cfg["optimization"], "v_max": 1.5})
    r = client.post("/api/preview", json={"config": bad})
    assert r.status_code == 422 and "v_max" in r.json()["detail"]
    cfg["materials"]["d_um"] = 1.0
    p = client.post("/api/preview", json={"config": cfg}).json()
    assert not p["material"]["ok"] and "d_crit" in p["material"]["message"]


def test_preview_with_empty_quantize_levels(client):
    cfg = client.get("/api/cases/coarse").json()
    default = client.post("/api/preview", json={"config": cfg, "case": "coarse"})
    assert default.status_code == 200

    cfg["output"]["quantize_levels"] = []
    preview = client.post("/api/preview", json={"config": cfg, "case": "coarse"})
    assert preview.status_code == 200
    assert preview.json() == default.json()


def test_preview_and_viewer_keep_the_pure_phase_distinct(client, tmp_path):
    from gui.server import Job
    from .conftest import coarse_cfg
    import numpy as np

    cfg = client.get("/api/cases/coarse").json()
    cfg["optimization"].update(v_min=1., v_max=1.)
    cfg["optimization"]["problem2"]["levels"] = [0., 1.]
    cfg["materials"].update(composite_model="lfa_table", lfa_table=[[0.4, 520]], k_d=1650.)
    result = client.post("/api/preview", json={"config": cfg}).json()
    assert result["material"]["curve"] == [[0., cfg["materials"]["k_Cu"]], [1., 1650.]]
    job = Job(coarse_cfg(), "problem1", "python", None, tmp_path)
    job.order = np.array([1, 0])
    job.set_fields({"vd_phys": np.array([np.nextafter(1., 0.), 1.])})
    assert job.fields["vd_phys"] == [1., np.nextafter(1., 0.)]


def test_preview_composite_limit_and_optional_insert(client):
    cfg = client.get("/api/cases/coarse").json()
    cfg["optimization"].update(v_min=.15, composite_v_max=.65, allow_pure_diamond=True)
    cfg["optimization"]["problem2"]["levels"] = [0., .15, .65, 1.]
    cfg["materials"].update(composite_model="lfa_table", lfa_table=[[.4, 520], [.65, 680]], k_d=1640.)
    response = client.post("/api/preview", json={"config": cfg})
    assert response.status_code == 200, response.text
    curve = response.json()["material"]["curve"]
    assert curve[-2:] == [[.65, 680.], [1., 1640.]]
    assert all(f == 0 or .15 <= f <= .65 or f == 1. for f, _ in curve)


def _wait(client, jid, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f"/api/jobs/{jid}/state").json()
        if st["status"] in ("done", "error", "cancelled"):
            return st
        time.sleep(0.1)
    raise AssertionError("job did not finish")


@pytest.mark.parametrize("mode", ["problem1", "problem2"])
def test_full_run_and_reopen(client, mode):
    cfg = client.get("/api/cases/coarse").json()
    jid = client.post("/api/run", json={"config": cfg, "case": "coarse", "mode": mode, "max_iter": 6}).json()["job"]
    st = _wait(client, jid)
    assert st["status"] == "done", st["error"]
    assert st["history"] and st["pre"]["T_KS_vmax"] < st["pre"]["T_KS_Cu"]
    assert st["summary"]["verified_final"]["T_KS"] > 0
    assert any("Stage 0" in line for line in st["logs"])
    g = client.get(f"/api/jobs/{jid}/grid").json()
    f = client.get(f"/api/jobs/{jid}/fields").json()
    n = len(g["cells"])
    assert n == st["pre"]["n_cells"] and len(g["zone"]) == n
    assert all(len(f["fields"][k]) == n for k in ("vd_phys", "T", "kappa"))
    assert client.get(f"/api/jobs/{jid}/fields?version={f['version']}").json()["unchanged"]
    # cells are sorted, unique lattice indices
    assert g["cells"] == sorted(set(g["cells"]))

    runs = client.get("/api/runs").json()
    assert runs and runs[0]["mode"] == mode
    jid2 = client.post("/api/runs/open", json={"path": runs[0]["path"]}).json()["job"]
    st2 = client.get(f"/api/jobs/{jid2}/state").json()
    assert st2["status"] == "done" and len(st2["history"]) == len(st["history"])
    f2 = client.get(f"/api/jobs/{jid2}/fields").json()["fields"]
    assert f2["vd_phys"] == f["fields"]["vd_phys"]  # same final design, same grid ordering


def test_run_rejects_bad_requests(client):
    cfg = client.get("/api/cases/coarse").json()
    assert client.post("/api/run", json={"config": cfg, "mode": "problem3"}).status_code == 422
    assert client.post("/api/runs/open", json={"path": "../../etc/passwd"}).status_code == 404
    assert client.get("/api/jobs/nope/state").status_code == 404


def test_cancel(client):
    cfg = client.get("/api/cases/coarse").json()
    cfg["optimization"]["problem1"]["max_iter"] = 400
    cfg["optimization"]["mma"]["tol_change"] = 0.0
    cfg["optimization"]["mma"]["tol_obj"] = 0.0
    jid = client.post("/api/run", json={"config": cfg, "case": "coarse", "mode": "problem1"}).json()["job"]
    while not client.get(f"/api/jobs/{jid}/state").json()["history"]:
        time.sleep(0.05)
    client.post(f"/api/jobs/{jid}/cancel")
    st = _wait(client, jid)
    assert st["status"] == "cancelled"


def test_uniform_reference_stage_reports_loading_and_honours_stop(client, monkeypatch):
    from threading import Event

    started, resume = Event(), Event()

    def pause_between_references(_backend, _cfg, _result, _directory, *, comparison_progress):
        comparison_progress(0.12)
        started.set()
        assert resume.wait(timeout=10)
        comparison_progress(0.24)
        pytest.fail("The comparison started another reference after Stop")

    monkeypatch.setattr(server, "finalize", pause_between_references)
    config = client.get("/api/cases/coarse").json()
    response = client.post("/api/run", json={"case": "coarse", "mode": "problem2", "config": config, "max_iter": 2})
    response.raise_for_status()
    job = response.json()["job"]
    try:
        assert started.wait(timeout=10)
        state = client.get(f"/api/jobs/{job}/state").json()
        assert state["status"] == "running" and state["stage"] == "Uniform reference · 12 vol%"
        client.post(f"/api/jobs/{job}/cancel").raise_for_status()
    finally:
        resume.set()
    assert _wait(client, job)["status"] == "cancelled"
    assert client.get("/api/runs").json() == []


def test_tutorial_assets_served(client):
    html = client.get("/").text
    assert "/static/tutorial.js" in html and 'id="learn-btn"' in html
    assert html.index("/static/tutorial_detail.js") < html.index("/static/tutorial_rx.js") < html.index("/static/tutorial.js")
    assert "Quick Start, Detailed Guide and workbench tour" in html
    assert "ThegoForcedAirExample" in client.get("/static/tutorial_rx.js").text
    lesson = client.get("/static/tutorial_rx.js")
    assert lesson.status_code == 200 and "javascript" in lesson.headers["content-type"]
    assert "data-rx-zoom" in lesson.text and ".png" not in lesson.text
    assert "/static/tutorial.css" in html
    assert "ThegoGuide" in client.get("/static/tutorial_detail.js").text
    assert ".learn-header" in client.get("/static/tutorial.css").text
    js = client.get("/static/tutorial.js")
    assert js.status_code == 200 and "window.HELP" in js.text and "LESSONS" in js.text


def test_every_field_and_help_reference_has_help_text():
    """Each sidebar field, ⓘ icon and helpIcon() call must have an entry in tutorial.js HELP."""
    import re

    static = server.STATIC
    app_js = (static / "app.js").read_text()
    tut_js = (static / "tutorial.js").read_text()
    index = (static / "index.html").read_text()
    help_block = tut_js[tut_js.index("window.HELP = {"):tut_js.index("\n};", tut_js.index("window.HELP = {"))]
    keys = set(re.findall(r'^\s*"([^"]+)":\s*\{\s*t:', help_block, re.M))
    sections = app_js[app_js.index("const SECTIONS = ["):app_js.index("];", app_js.index("const SECTIONS = ["))]
    used = set(re.findall(r'\{ p: "([^"]+)"', sections))
    used |= set(re.findall(r'helpIcon\("([^"]+)"\)', app_js))
    used |= set(re.findall(r'data-help="([^"$]+)"', index))
    used.add("power.hotspots")
    missing = sorted(used - keys)
    assert not missing, f"no help text for: {missing}"
    assert len(keys) >= 60


def test_preview_warns_for_large_python_meshes(client):
    cfg = client.get("/api/cases/coarse").json()
    assert client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()["warnings"] == []
    cfg["solver"]["python_cell_warning"] = 10
    warns = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()["warnings"]
    assert len(warns) == 1 and "OpenFOAM backend" in warns[0]
    cfg["backend"] = "openfoam"
    assert client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()["warnings"] == []


def test_preview_v003_materials_voxels_and_transient(client):
    cfg = client.get("/api/cases/coarse").json()
    cfg["materials"].update(composite_model="lfa_table", lfa_table=[[0.3, 520.0], [0.6, 690.0]])
    p = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()
    assert p["material"]["kd_eff"] is None and p["material"]["d_crit_um"] is None
    assert p["material"]["model"] == "lfa_table" and p["manufacturing"]["n_voxels"] is None

    cfg["manufacturing"].update(design_voxel_size_mm=4.0)
    cfg["analysis"].update(type="transient", t_end=0.2, dt=0.05)
    p = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()
    mf = p["manufacturing"]
    assert 1 < mf["n_voxels"] < mf["n_design"] == p["design_cells"]
    assert p["analysis"] == {"type": "transient", "steps": 4}

    from optimizer.voxel_map import VoxelBackend
    from optimizer.fv_backend import FVBackend
    from optimizer.config import load_config

    full = load_config(None, cfg)
    assert mf["n_voxels"] == VoxelBackend(FVBackend(full), full).n_vox   # lattice shim == real backend

    cfg["manufacturing"].update(design_voxel_size_mm=0.5, min_rve_diameter_ratio=20.0)
    p = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()
    assert p["manufacturing"]["rve"]["status"] == "not_applicable"
    assert not any("RVE" in warning for warning in p["warnings"])

    cfg["materials"]["composite_model"] = "dem"
    warns = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()["warnings"]
    assert any("RVE" in w and "voxel pitch" in w for w in warns)
    cfg["manufacturing"]["rve_policy"] = "error"
    p = client.post("/api/preview", json={"config": cfg, "case": "coarse"}).json()
    assert any("RVE" in w for w in p["warnings"])          # preview reports; the run itself stops

    cfg["materials"]["composite_model"] = "sample"           # k_sample missing -> clear 422
    assert client.post("/api/preview", json={"config": cfg, "case": "coarse"}).status_code == 422


def test_parametric_rve_preview_uses_active_problem_and_default(client):
    cfg = client.get("/api/cases/coarse").json()
    body = {"config": cfg, "case": "coarse"}

    def report(mode=None):
        request = body if mode is None else {**body, "mode": mode}
        response = client.post("/api/preview", json=request)
        assert response.status_code == 200, response.text
        return response.json()["manufacturing"]["rve"]

    p1, p2 = report("problem1"), report("problem2")
    assert p1["reference_fraction"] == cfg["optimization"]["v_max"]
    assert p2["reference_fraction"] == cfg["optimization"]["problem2"]["levels"][1]
    assert p1["min_particle_count"] == pytest.approx(2 * p2["min_particle_count"])
    assert report() == p2
    assert client.post("/api/preview", json={**body, "mode": "other"}).status_code == 422
