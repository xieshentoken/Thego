import hashlib
import json
from types import SimpleNamespace

from gui.thermal_archive import relocated_summary
from optimizer.mechanics.review import examine
from .test_mechanics import fixture


def test_relocated_output_paths_only(tmp_path):
    (tmp_path / ".thego-data.json").write_text("{}")
    case = tmp_path / "cases/case"
    case.mkdir(parents=True)
    path = case / "summary.json"
    files = SimpleNamespace(case=case,summary_path=path)
    prefix = "/original/cases/case/"
    text = json.dumps(dict(files={"a":prefix+"results/one"},T=310),indent=2)
    expected = hashlib.sha256(text.encode()).hexdigest()
    proofs = tmp_path / "plugin/data/thermal_relocations"
    proofs.mkdir(parents=True)
    for temperature in [310, 311]:
        path.write_text(text.replace(prefix,"").replace("310",str(temperature)))
        current = hashlib.sha256(path.read_bytes()).hexdigest()
        (proofs/(expected+".json")).write_text(json.dumps(dict(original_prefix=prefix,sha256=current)))
        assert relocated_summary(files,path,expected,current) == (temperature==310)
        assert not relocated_summary(files,case/"x",expected,current)


def test_per_solid_validation():
    design, settings = fixture()
    parts = {1:{},2:{}}
    def inspect(raw):
        return examine(parts, raw, settings.reference_K,design,settings.mesh)
    raw = {k:m.model_dump() for k,m in settings.materials.items()}
    assert inspect(raw)==[]
    assert all(not p["check"]["errors"] and p["check"]["load"] for p in parts.values())
    assert not parts[1]["check"]["strength"]
    raw[1]["rows"][1]["K"]-=1
    del raw[2]["rows"][0]["nu"]
    assert inspect({**raw,4:{}})==[4]
    assert "temperature" in parts[1]["check"]["errors"][0]
    assert "nu" in parts[2]["check"]["errors"][0]
    inspect({})
    assert "Missing E" in parts[1]["check"]["errors"][0]


def test_engineering_blocks_proxy_and_demo():
    import pytest
    from optimizer.mechanics.review import engineering_check
    _, settings = fixture()
    engineering_check(settings)
    card = settings.materials[1]
    for name in ["BT substrate proxy", "Soft TIM proxy", "复合体估算"]:
        card.name = name
        with pytest.raises(ValueError, match="solids 1"):
            engineering_check(settings)
    card.name = "copper"
    card.quality = "estimate"
    with pytest.raises(ValueError, match="solids 1"):
        engineering_check(settings)
    settings.basis = "demo"
    engineering_check(settings)


def test_step_round_trip_keeps_estimate_with_neutral_name():
    import pytest
    from optimizer.cad_setup import CadPart
    from optimizer.mechanics.from_step import mechanical_properties, compile_material
    from optimizer.mechanics.review import engineering_check
    from .test_step_mechanics import bound

    _, settings = fixture()
    card = settings.materials[1]
    card.quality = "estimate"
    exported = mechanical_properties(card, "c"*64, settings.reference_K)
    bindings = {key: bound(key, law.model_dump()) for key, law in exported["laws"].items()}
    restored = compile_material(CadPart(role="fixed", bindings=bindings), settings.reference_K)
    assert restored.quality == "estimate"
    settings.materials[1] = restored
    with pytest.raises(ValueError, match="solids 1"):
        engineering_check(settings)


def test_selected_columns_and_parent_pin():
    import pytest
    from gui.mechanics import Submission
    from optimizer.mechanics.review import select_fields
    _, settings = fixture()
    m = settings.materials[1]
    m.rows[-1].nu = .29
    mixed = select_fields(m,["E_GPa"],318.15,293.15)
    assert mixed.rows[0].nu == mixed.rows[1].nu == pytest.approx(.27)
    assert mixed.rows[0].E_GPa != mixed.rows[1].E_GPa
    assert len(select_fields(m,[],318.15,293.15).rows)==1
    assert m.rows[-1].nu==.29
    with pytest.raises(ValueError,match="outside"):
        select_fields(m,[],350,293.15)
    raw=settings.model_dump()
    raw["parent"]=dict(path="first",source="baseline",iteration=222)
    Submission(path="first",source="baseline",iteration=222,settings=raw)
    with pytest.raises(ValueError,match="different thermal"):
        Submission(path="first",source="baseline",iteration=322,settings=raw)


def test_thermal_strength_per_criterion():
    import numpy as np
    import pytest
    from optimizer.mechanics.results import strength_checks
    from optimizer.mechanics.model import StrengthLimit
    _, settings=fixture()
    mat=settings.materials[1]
    tab=StrengthLimit(points=[(300,20),(400,10)],source="analytic test")
    mat.allowables={"tension":tab,"compression":tab,"yield":StrengthLimit(points=[(290,10)],source="test",valid_K=(290,400))}
    mesh=SimpleNamespace(entity=np.array([1,1]),temperature=np.array([350.,400.]),cells=np.array([[0]*4,[1]*4]))
    def checks():
        return strength_checks(mesh,{1:mat},np.array([4.,5.]),np.array([12.,-1.]),np.array([-2.,-7.]))["1"]
    assert checks()["tension"]["ratio"] == pytest.approx(.8)
    assert checks()["compression"]["ratio"] == pytest.approx(.7)
    assert checks()["yield"]["ratio"] == pytest.approx(.5)
    mesh.temperature[0]=299
    assert checks()["tension"]["ratio"] is None
    with pytest.raises(ValueError):
        StrengthLimit(points=[(300,1),(300,2)],source="test")


def test_directional_expansion(tmp_path):
    import numpy as np
    from optimizer.mechanics.model import Orthotropic
    from .test_mechanics import ccx
    design,settings=fixture()
    for mat in settings.materials.values():
        mat.orthotropic=Orthotropic(E2_GPa=80,E3_GPa=70,nu13=.2,nu23=.2,G12_GPa=31,G13_GPa=30,
                                   G23_GPa=29,cte2_ppm=12,cte3_ppm=15)
    mesh,(u,s,_)=ccx(tmp_path,design,settings)
    np.testing.assert_allclose(u,mesh.points*np.array([.0005,.0006,.00075]),atol=1e-8)
    assert abs(s).max()<1e-4


def test_preflight_matches_deck_constraints():
    import pytest
    from optimizer.mechanics import deck
    design,settings=fixture()
    deck.preflight(design,settings)
    settings.supports=settings.supports[:1]
    with pytest.raises(ValueError,match="rigid"):
        deck.preflight(design,settings)


def test_iterative_linear_solve_and_nonconvergence(tmp_path):
    import pytest
    import numpy as np
    from optimizer.mechanics.model import Settings
    from optimizer.mechanics.solver import convergence, runtime
    from optimizer.mechanics import results,study
    from threading import Event
    try:
        runtime()
    except ValueError as error:
        pytest.skip(str(error))
    design,settings=fixture()
    raw=settings.model_dump()
    raw.update(linear_solver="iterative_cholesky",steps=[1.])
    settings=Settings.model_validate(raw)
    mesh,engine=study.linear_study(tmp_path,design,settings,1,Event(),lambda _:None)
    u,s,_=results.read(tmp_path,mesh,1)
    trial=tmp_path/"iterative"
    assert "SOLVER=ITERATIVE CHOLESKY" in (trial/"solve.inp").read_text()
    assert "SOLVER=ITERATIVE" not in (tmp_path/"solve.inp").read_text()
    raw_u,raw_s,_=results.read(trial,mesh,1)
    error=float(np.max(np.abs(raw_u-u)))
    check=engine["iterative_check"]
    assert check["max_displacement_difference_mm"]==error
    assert check["displacement_within_1e_7_mm"]==(error<=1e-7)
    assert check["max_stress_difference_MPa"]==np.max(np.abs(raw_s-s))
    assert abs(s).max()<1e-5
    log=(trial/"solve.log").read_text()
    assert convergence(log)["iteration"]>0
    np.testing.assert_allclose(u,mesh.points*.0005,atol=1e-7)
    with pytest.raises(ValueError,match="Unconverged"):
        convergence(log+"\niteration= 999, error= 1.0, limit=1e-7\n")
    with pytest.raises(ValueError,match="single linear"):
        Settings.model_validate(dict(raw,steps=[.5,1.]))
