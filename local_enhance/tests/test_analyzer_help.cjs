"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const ctx=vm.createContext({});
for(const name of ["data","overlay","help"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static/analyzer_"+name+".js"),"utf8"),ctx);
const {H,O}=vm.runInContext("({H:AnalyzerHelp,O:AnalyzerOverlay})",ctx);

test("every overlay has a physical explanation, including cut and bond context",()=>{
  for(const mode of ["single","compare","difference"]){
    const state={scope:"body",mode};
    for(const id of Object.keys(O.labels)){
      const text=H.overlay(id,state);
      assert.ok(text.length>28&&!text.includes("undefined"),id);
      if(mode==="difference"&&id!=="native")assert.match(text,/B − σ?A/);
    }
    assert.match(H.overlay("shear",state),/cut/);
    assert.match(H.overlay("traction",{...state,scope:"interface"}),/bond/);
    assert.match(H.overlay("axis3",{...state,stressColour:"alternate"}),/Orange.*teal/);
    assert.match(H.overlay("ellipsoid",state),/Radii.*Non-unique/);
    assert.match(H.overlay("flux",{...state,scope:"fluid"}),/Conduction/);
    assert.match(H.overlay("flux",state),/mapped/);
  }
});
test("colour difference, vector difference and principal axes have distinct meanings",()=>{
  const state={mode:"difference",field:"U"};
  for(const id of ["U","traction","shear","slice_traction","slice_shear"])
    assert.match(H.field({id},state),/‖vB‖ − ‖vA‖/);
  for(const id of ["Ux","normal","slice_normal","vm","Sxy","Exy","gamma_xy","principal","minimum","T"])
    assert.match(H.field({id},state),/Colour shows B − A/);
  const arrows=H.summary(state,"native",true,"Displacement · µm");
  assert.match(arrows,/‖vB‖ − ‖vA‖/);
  assert.match(arrows,/vB − vA/);
  const stress={...state,field:"vm",stressColour:"alternate"};
  assert.match(H.summary(stress,"axis1",true,"von Mises"),/σB − σA.*\nOrange/);
  assert.doesNotMatch(H.summary(stress,"axis1",false,"von Mises"),/axis|Orange/);
  assert.doesNotMatch(H.summary({...stress,mode:"compare"},"axis3",true,"von Mises"),/B − A/);
});
test("display controls and fixed menus have readable help for every option",()=>{
  const html=fs.readFileSync(path.join(__dirname,"../gui/static/analyzer.html"),"utf8");
  for(const [id,[title,description]] of Object.entries(H.controls)){
    assert.ok(html.includes('id="'+id+'"')&&description.length>28,title);
  }
  for(const [id,items] of Object.entries(H.menus)){
    const select=html.split('id="'+id+'"')[1].split("</select>")[0];
    const values=Array.from(select.matchAll(/option value="([^"]+)"/g),m=>m[1]);
    assert.deepEqual(values,Object.keys(items).sort((a,b)=>values.indexOf(a)-values.indexOf(b)));
  }
  assert.match(H.controls.deform[1],/0×.*1×.*100×/);
  assert.match(H.side(1,true),/second.*normal/);
});
