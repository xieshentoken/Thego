import json
import pytest
from optimizer.cht.operating_input import parse_document
from optimizer.cht.workflow import validate_conditions

META = {"solids": [{"id": 1, "name": "Plate", "bounds_mm": [0, 0, 0, 6, 2, 1]}]}
PLATE = dict(role="fixed", k=205, rho=2700, cp=900, power_W=1)
AIR = dict(mode="natural-convection", ambient_K=298.15, enclosure=dict(lo_mm=[-1]*3, hi_mm=[8]*3),
           solids={"Plate": PLATE})


def test_standalone_uses_real_solid_and_no_design():
    data = json.dumps(AIR).encode()
    with pytest.raises(ValueError, match="chip"):
        parse_document("case.json", data, META)
    assert parse_document("case.json", data, META, standalone=True).solids["Plate"].k == 205
    state = dict(study_type="standalone", mesh_kind="shared-tet", solids=["body1"], air="air",
                 materials={"body1": PLATE, "air": {"power_W": 0}})
    settings = dict(design=[], monitors=["body1"])
    validate_conditions(None, None, state, settings, {})
    with pytest.raises(ValueError, match="Standalone"):
        validate_conditions(None, None, state, dict(settings, budget_percent=5), {})
    with pytest.raises(ValueError, match="distinct"):
        validate_conditions(None, None, dict(state, study_type="optimization"), settings, {})


def solid_step(tmp_path, overlap=False):
    import gmsh
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("plate")
        gmsh.model.occ.addBox(0, 0, 0, 6, 2, 1)
        if overlap:
            gmsh.model.occ.addBox(1, 0, 0, 6, 2, 1)
        gmsh.model.occ.synchronize()
        path = tmp_path / "source.step"
        gmsh.write(str(path))
        gmsh.clear()
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        from optimizer.cad_worker import volume_ids
        tags = volume_ids(gmsh, path)
        return path, {"solids": [{"id": t, "name": gmsh.model.getEntityName(3, t).split("/")[-1] or f"Solid {t}",
                                  "bounds_mm": gmsh.model.getBoundingBox(3, t)} for t in tags]}
    finally:
        gmsh.finalize()


def test_geometry(tmp_path):
    pytest.importorskip("gmsh")
    from optimizer.cht.cfd_geometry import inspect
    path, metadata = solid_step(tmp_path)
    surface = inspect(path, metadata)
    assert len(surface["surfaces"]) == 6
    assert sum(s["area_mm2"] for s in surface["surfaces"]) == pytest.approx(40)
    with pytest.raises(ValueError, match="Duplicate"):
        inspect(path, {"solids": metadata["solids"]*2})
    envelope = inspect(path, metadata, AIR["enclosure"])
    assert len([s for s in envelope["surfaces"] if s["owners"] == ["Generated air enclosure"]]) == 6
    path, metadata = solid_step(tmp_path, True)
    with pytest.raises(ValueError, match="overlap|Duplicate"):
        inspect(path, metadata)


from optimizer.cht.cfd_setup import Draft, document

CONFIG = {"cad": {"parts": {"1": dict(role="fixed", power_W=1, material=dict(k=205, rho=2700, cp=900))}}}


def draft(**changes):
    return Draft.model_validate(dict(dict(study_type="standalone", mode="natural-convection",
                                           temperature_C=25, enclosure=AIR["enclosure"], mesh={}), **changes))


def checked(value, metadata=META, config=CONFIG):
    doc = document(value, metadata, config)
    return parse_document("gui.json", json.dumps(doc).encode(), metadata, standalone=value.study_type=="standalone")


def test_saved_material():
    assert checked(draft()).solids["Plate"].k == 205
    with pytest.raises(ValueError, match="Plate: missing"):
        checked(draft(), config={"cad": {"parts": {"1": {"role": "fixed", "material": {}}}}})


def test_power():
    assert checked(draft(powers={"Plate": 7})).solids["Plate"].power_W == 7
    with pytest.raises(ValueError, match="positive power"):
        checked(draft(powers={"Plate": 0}))


PORTS = {"inlet": {"center_mm": [-1, 3.5, 3.5]}, "outlet": {"center_mm": [8, 3.5, 3.5]}}


def test_modes_and_boundaries():
    with pytest.raises(ValueError, match="Plate: enter emissivity"):
        checked(draft(mode="radiation"))
    assert checked(draft(mode="radiation", emissivities={"Plate": .7})).solids["Plate"].emissivity == .7
    fan = draft(mode="forced-air", inlet_velocity_m_s=1, gravity=[0]*3, **PORTS)
    assert checked(fan).inlet_velocity_m_s == 1
    with pytest.raises(ValueError, match="distinct"):
        checked(fan.model_copy(update={"inlet": fan.outlet}))
    with pytest.raises(ValueError, match="fluid body"):
        checked(draft(mode="liquid"))
    water = dict(role="fluid", material={"k": .6, "rho": 1000, "cp": 4200, "viscosity_Pa_s": .001})
    config = {"cad": {"parts": {"1": CONFIG["cad"]["parts"]["1"], "2": water}}}
    metadata = {"solids": [*META["solids"], {"id": 2, "name": "Water"}]}
    assert checked(draft(mode="liquid", enclosure=None, fluid_body="Water", flow_L_min=2, **PORTS),
                   metadata, config).density_kg_m3 == 1000


def test_refinement():
    assert checked(draft(mesh={"gap_lo_mm": [0]*3, "gap_hi_mm": [1]*3})).mesh.gap_mm == .7
    for fields in ({"gap_lo_mm": [10]*3, "gap_hi_mm": [11]*3}, {"min_mm": 10}, {"fluid_mm": 20}):
        with pytest.raises(ValueError):
            checked(draft(mesh=fields))


def test_mesh_quality():
    from optimizer.cht.mesh_review import report
    log = """Mesh stats air
       cells: 10
       Max aspect ratio = 2.5 OK.
       Min volume = 1.3e-11.
       Mesh non-orthogonality Max: 69 average: 15
       Max skewness = 0.44 OK.
Mesh OK.
End
"""
    result = lambda text: report(text, {"air": 10})["verdict"]
    assert result(log) == "PASS"
    assert result(log.replace("69", "72")) == "WARNING"
    for key, value in (("End", ""), ("10", "12"), ("1.3e", "-1.3e"), ("Mesh OK.", "Failed 1 mesh checks.")):
        assert result(log.replace(key, value)) == "FAIL"


def test_mesh_view_and_quality(tmp_path):
    import numpy as np
    from optimizer.cht.mesh_view import mesh_view
    path = tmp_path/"mesh.npz"
    np.savez(path, points=np.array([[0., 0., 0.], [1., 0., 0.], [.5, 3**.5/2, 0.], [.5, 3**.5/6, (2/3)**.5]]),
             cells=[[0, 1, 2, 3]], tags=[4], entities=[1], names=["body1"], physical=[1])
    assert len(mesh_view(path)["faces"]) == 4
    assert len(mesh_view(path, axis="z")["faces"]) == 1
    worst = mesh_view(path, worst=True)
    assert worst["worst"]["quality"] == pytest.approx(1)
    assert worst["worst"]["element"] == 4
    with pytest.raises(ValueError, match="Unknown"):
        mesh_view(path, "absent")


def duct_step(tmp_path):
    import gmsh
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("Duct")
        occ = gmsh.model.occ
        box = occ.addBox(0, 0, 0, 12, 6, 6)
        bore = occ.addCylinder(-1, 3, 3, 14, 0, 0, 1.25)
        occ.cut([(3, box)], [(3, bore)])
        occ.synchronize()
        path = tmp_path/"duct.step"
        gmsh.write(str(path))
        return path
    finally:
        gmsh.finalize()


def test_extract_channel(tmp_path):
    pytest.importorskip("gmsh")
    from optimizer.cht.cfd_geometry import inspect
    from optimizer.cht.liquid_input import stage_config
    import gmsh
    from optimizer.cad_worker import volume_ids
    source = duct_step(tmp_path)
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        tag, = volume_ids(gmsh, source)
        name = gmsh.model.getEntityName(3, tag).split("/")[-1] or f"Solid {tag}"
    finally:
        gmsh.finalize()
    metadata = {"solids": [{"id": tag, "name": name}]}
    box = dict(lo_mm=[0, .25, .25], hi_mm=[12, 5.75, 5.75])
    surface = inspect(source, metadata, box, True)
    ends = [s for s in surface["surfaces"] if s["owners"] == ["Generated channel"]]
    assert len(ends) == 2
    assert all(abs(s["area_mm2"]-4.90874)<1e-4 for s in ends)
    with pytest.raises(ValueError, match="ends|connected"):
        inspect(source, metadata, dict(lo_mm=[-2]*3, hi_mm=[14]*3), True)
    spec = checked(draft(mode="liquid", flow_L_min=.1, channel=True, enclosure=box, **PORTS,
                         channel_properties={"k": .6, "rho": 1000, "cp": 4200, "viscosity_Pa_s": .001}), metadata)
    _, regions = stage_config(spec, metadata, "Duct")
    assert regions["coolant"]["virtual"]


from .test_gui_server import client  # noqa: F401


def test_new_setup_cannot_start_from_stale_review(client, tmp_path):
    pytest.importorskip("gmsh")
    from gui.cases import atomic_json
    source, _ = solid_step(tmp_path)
    case = client.post("/api/cad/import", files={"file": ("Plate.step", source.read_bytes())}).json()["case"]
    folder = tmp_path/"cases"/case
    atomic_json(folder/"config.json", dict(CONFIG, name="plate", cad={**CONFIG["cad"], "mesh_size_mm": .6}))
    base = f"/api/cht-workflow/{case}"
    assert client.get(base).json()["setup_available"]
    url = base+"/setup"
    assert client.get(url).json()["parts"][0]["material"]["k"] == 205
    domain = client.post(url+"/geometry", json={"enclosure": AIR["enclosure"]})
    assert domain.status_code == 200, domain.text
    assert len(domain.json()["surfaces"]) == 12
    inputs = draft().model_dump(mode="json")
    record = client.post(url+"/preview", json=inputs).json()
    request = dict(draft=inputs, expected=record["confirmation"])
    assert client.post(url+"/prepare", json=request, headers={"origin": "https://example.invalid"}).status_code == 403
    inputs["temperature_C"] += 1
    assert client.post(url+"/prepare", json=request).status_code == 409
    assert client.post(url+"/accept", json={"study": "0"*12, "fingerprint": "bad"}).status_code == 409
    assert not (folder/"cht-workflow").exists()


def test_series_only_compares_like_for_like():
    from gui.cfd_series import comparison
    rows = [dict(id="big", group="A", mesh="x", cells=1000, peak_K=300, pressure_Pa=11),
            dict(id="different", group="B", mesh="z", cells=500, peak_K=311),
            dict(id="small", group="A", mesh="y", cells=20, peak_K=302, pressure_Pa=10),
            dict(id="failed", status="unverified")]
    comparison(rows)
    assert rows[0]["compared_to"] == "small" and rows[0]["delta_K"] == -2
    assert rows[0]["pressure_percent"] == pytest.approx(10.)
    assert not any("compared_to" in row for row in rows[1:])


def test_solid_curve_is_bounded():
    from optimizer.cht.solid_properties import check_temperature, solid_thermo
    plate = CONFIG["cad"]["parts"]["1"]
    part = dict(plate, curves={"k": {"kind": "table", "points": [[275, 220], [375, 180]]}})
    cfg = dict(cad=dict(parts={"1": part}))
    model = checked(draft(), config=cfg).solids["Plate"].model_dump()["thermal_models"]
    assert model["k"]["coefficients"] == pytest.approx([330, -.4])
    assert "kappaCoeffs<8>" in solid_thermo(dict(k=[205]*3, cp=900, rho=2700), model)
    with pytest.raises(ValueError, match="outside"):
        check_temperature("Plate", model, [345, 376])
    with pytest.raises(ValueError, match="scalar"):
        checked(draft(study_type="optimization"), config=cfg)


@pytest.mark.parametrize("width, triangles, outline", [(6, 8, 3), (8, 12, 4)])
def test_block_view_uses_native_edges_and_ids(tmp_path, width, triangles, outline):
    import numpy as np
    from optimizer.cht.mesh_view import mesh_view
    pts = [(x,y,z) for z in (0.,1.) for x,y in [(0.,0.),(1.,0.),(1.,1.),(0.,1.)][:width//2]]
    path = tmp_path/"grid.npz"
    np.savez(path, points=pts, cells=[np.arange(width)], tags=[17], entities=[1], names=["body1"], physical=[1])
    exterior = mesh_view(path)
    assert len(exterior["faces"]) == triangles
    assert sum(mask.bit_count() for mask in exterior["wire"]) == (18 if width==6 else 24)
    section = mesh_view(path, axis="z")
    assert sum(mask.bit_count() for mask in section["wire"]) == outline
    assert mesh_view(path, worst=True)["worst"]["element"] == 17


def test_multiple_loops_validate_and_bind_independently():
    from gui.cfd_setup import mesh_key
    water = dict(role="fluid", material={"k": .6, "rho": 1000, "cp": 4200, "viscosity_Pa_s": .001})
    other = dict(water, material=dict(water["material"], rho=1050, cp=3800))
    config = {"cad": {"parts": {"1": CONFIG["cad"]["parts"]["1"], "2": water, "3": other}}}
    metadata = {"solids": [*META["solids"], {"id": 2, "name": "Water"}, {"id": 3, "name": "Mix"}]}
    loop = dict(temperature_C=30, flow_L_min=1, inlet={"center_mm":[0,0,0]}, outlet={"center_mm":[8,0,0]})
    d = draft(mode="liquid", enclosure=None, fluid_body="Water", flow_L_min=2, regime="laminar",
              circuits={"Mix":loop}, **PORTS)
    spec = checked(d, metadata, config)
    assert spec.circuits[0].density_kg_m3 == 1050 and spec.circuits[0].inlet_K == 303.15
    assert spec.density_kg_m3 == 1000
    data = spec.model_dump(mode="json")
    key = mesh_key(data)
    data["circuits"][0]["inlet"]["center_mm"][0] += .1
    assert mesh_key(data) != key
    with pytest.raises(ValueError, match="laminar"):
        checked(d.model_copy(update={"regime":"SST"}), metadata, config)
    with pytest.raises(ValueError, match="distinct"):
        checked(Draft.model_validate(dict(d.model_dump(), circuits={"Mix":dict(loop, outlet=loop["inlet"])})),
                metadata, config)


def test_non_orthogonal_face_set_uses_region_indices(tmp_path):
    from optimizer.cht.mesh_view import flagged_faces
    (tmp_path/"binding.json").write_text(json.dumps({"tags":{"body1":5},"cell_counts":{"body1":2}}))
    mesh = tmp_path/"mesh/constant/body1/polyMesh"
    (mesh/"sets").mkdir(parents=True)
    (mesh/"sets/nonOrthoFaces").write_text("1(1)\n")
    (mesh/"faces").write_text("2\n(\n3(0 1 2)\n3(1 2 3)\n)\n")
    (mesh/"points").write_text("4\n(\n(0 0 0)\n(.003 0 0)\n(0 .003 0)\n(0 0 .003)\n)\n")
    result = flagged_faces(tmp_path, "body1")
    assert result["flagged"] == {"face":1, "center":[1,1,1], "count":1}
    with pytest.raises(ValueError, match="region"):
        flagged_faces(tmp_path, "missing")
    (mesh/"sets/nonOrthoFaces").write_text("1(5)\n")
    with pytest.raises(ValueError, match="Missing face"):
        flagged_faces(tmp_path, "body1")
