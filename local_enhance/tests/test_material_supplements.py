
import numpy as np
import pytest

from optimizer.cad_setup import CadPart
from optimizer.mechanics.composite import effective
from optimizer.mechanics.from_step import compile_material, mechanical_properties
from optimizer.material_laws import Law
from . import test_thermal_registry
from .test_thermal_registry import API, CASE
from .test_mechanics import fixture, ccx

registry = test_thermal_registry.registry


def test_phase_limits_and_levin_identity():
    a,b=(115,.34,17.7),(1050,.10,1.5)
    assert effective(a,b,0)==a and effective(a,b,1)==b
    with pytest.raises(ValueError):
        effective(a,b,.9)
    for v in [.01,.4,.8]:
        e,nu,alpha=effective(a,b,v)
        compliance=lambda x: 3*(1-2*x[1])/x[0]
        assert 115 < e < 1050 and .1 < nu < .34
        assert (alpha-a[2])/(b[2]-a[2]) == pytest.approx(
            (compliance((e,nu))-compliance(a))/(compliance(b)-compliance(a)))
        assert effective(a,a,v)==pytest.approx(a)


def test_references_are_opt_in_and_versioned(registry):
    client=registry[0]
    before=client.get(API+"/library").json()
    refs=client.get(API+"/library/references").json()
    assert len(refs)==9 and client.get(API+"/library").json()==before
    for card in refs:
        assert "https://" in card["evidence"]
        assert {"E","nu","cte"}<=card["laws"].keys()
        r=client.post(API+"/profiles",json=card)
        assert r.status_code==201,r.text
    old=r.json()
    derived=client.post(API+"/profiles",json=dict(card,based_on=old["id"],name="Revision")).json()
    assert derived["based_on"]==old["id"]!=derived["id"]
    assert client.get(API+"/profiles/"+old["id"]).json()==old


def test_estimate_to_step_and_ccx(registry,tmp_path):
    client,config,*_=registry
    def phase(name, e, nu, alpha):
        card=client.post(API+"/profiles",json={"name":name,"evidence":"fixture",
            "laws":{"E":{"kind":"constant","value":e},"nu":{"kind":"constant","value":nu},
            "cte":{"kind":"table","basis":"instantaneous","points":[[293.15,alpha],[343.15,alpha+1]]}}})
        assert card.status_code==201
        return card.json()["id"]
    body=dict(matrix=phase("Cu",115,.34,17.7),particle=phase("Diamond",1050,.1,1.5),
              low=293.15,high=343.15,zero=293.15)
    url=API+"/library/composite"
    for invalid in [dict(high=400.),dict(zero=260.),dict(particle=body["matrix"])]:
        assert client.post(url,json={**body,**invalid}).status_code==422
    response=client.post(url,json=body)
    assert response.status_code==200,response.text
    draft=response.json()
    card=client.post(API+"/profiles",json=draft)
    assert card.status_code==201,card.text
    laws={k:Law.model_validate(v) for k,v in draft["laws"].items()}
    assert laws["cte"].at(343.15,1)==pytest.approx(2)
    assert laws["E"].at(320,.8)==pytest.approx(effective((115,.34,0),(1050,.1,0),.8)[0])
    with pytest.raises(ValueError): laws["nu"].at(320,.81)
    config["cad"]["parts"]["8"]={"role":"heatsink","material":{}}
    changes=[dict(part=8,profile_id=card.json()["id"],location="effective",
                  fields={k:{"mode":"vary"} for k in laws})]
    result=client.post(API+"/assignments",json=dict(config=config,case=CASE,changes=changes))
    assert result.status_code==200,result.text
    bindings=result.json()["results"][0]["bindings"]
    mat=compile_material(CadPart(role="heatsink",bindings=bindings),293.15)
    assert mat.composite_max==.8
    assert mechanical_properties(mat,"x",293.15)["laws"]["E"].composite_max==.8
    with pytest.raises(ValueError): mat.curves(np.array([.9]),[300.])
    with pytest.raises(ValueError): mat.curves(np.array([.7]),[500.])
    source,settings=fixture(mode="rod")
    source.cell_v[:]=np.resize([0.,.4,.65,.8,1.],source.cell_v.shape)
    settings.materials={1:mat,2:mat}
    mesh,(_,stress,_)=ccx(tmp_path,source,settings)
    assert np.all(np.isfinite(stress)) and np.max(abs(stress))>0
    np.testing.assert_equal(mesh.fraction,source.cell_v)
    inp=(tmp_path/"solve.inp").read_text()
    assert inp.count("*ELASTIC")==10 and inp.count("*EXPANSION")==10
    assert "1.05000000000e+06" in inp and "1.15000000000e+05" in inp
