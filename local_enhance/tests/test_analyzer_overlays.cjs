"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const script=fs.readFileSync(path.join(__dirname,"../gui/static/analyzer_overlay.js"),"utf8");
const O=vm.runInNewContext(script+"\nAnalyzerOverlay");
const ids=(kind,id,fields=[],cut=false)=>Array.from(O.choices(kind,id,fields.map(id=>({id})),cut).items,item=>item[0]);

test("only physically supported overlays are offered",()=>{
  assert.deepEqual(ids("fluid","p",["speed"]),["native"]);
  assert.deepEqual(ids("fluid","T",["U","T_flux"]),["native","flux","velocity"]);
  assert.deepEqual(ids("body","T",["U","T_flux"]),["native","flux"]);
  assert.deepEqual(ids("body","vm"),["native","axis1","axis3","ellipsoid"]);
  assert.deepEqual(ids("body","minimum",["U"],true),["native","axis1","axis3","ellipsoid","displacement","shear","traction"]);
  assert.deepEqual(ids("interface","normal"),["shear","traction"]);
  assert.deepEqual(ids("solid","T"),["native"]);
});

test("projected ellipsoid radii are invariant to stress sign and basis",()=>{
  for(const columns of [[[3,0],[0,-2],[0,0]],[[0,2],[-3,0],[0,0]],[[1.8,1.6],[2.4,-1.2],[0,0]]]){
    const [a,b,angle]=O.ellipse(columns);
    assert.ok(Math.abs(a-3)<1e-10 && Math.abs(b-2)<1e-10 && Math.abs(angle)<1e-10);
  }
  assert.deepEqual(Array.from(O.ellipse([[0,0],[0,0],[0,0]])),[0,0,0]);
});
