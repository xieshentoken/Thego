"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const ctx=vm.createContext({});
for(const script of ["preview3d","analyzer_slice_plot","analyzer_distribution"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static/"+script+".js"),"utf8"),ctx);
const [Camera,Slice,Stats]=vm.runInContext("[Preview3D.Camera,AnalyzerSlicePlot,AnalyzerDistribution]",ctx);
test("axis labels use model coordinates, even when viewed from below",()=>{
  const camera=new Camera();
  const names=()=>Stats.orientation(camera.matrix(),false).names.join("");
  assert.equal(names(),"XYZ");
  for(const [k,s] of Object.entries({top:"XY",bottom:"XY",front:"XZ",side:"YZ"})){
    camera.setView(k);assert.equal(names(),s);
    camera.setProjection("perspective");assert.equal(names(),s);
  }
  camera.orbit(20,30,100);assert.equal(names(),"XYZ");
});
test("slice axes use the cut basis and never make up a third global component",()=>{
  const camera=new Camera();
  for(const flip of [false,true])for(const [n,axes] of [[[1,0,0],"YZ"],[[0,1,0],"XZ"],[[0,0,1],"XY"],[[1,-2,3],"UV"]]){
    Slice.orient(camera,n,flip);
    const q=Stats.orientation(camera.matrix(),true);
    assert.equal(q.names.join(""),axes);
    if(q.basis)for(const a of q.basis)assert.ok(Math.abs(a.reduce((sum,x,i)=>sum+x*n[i],0))<1e-10);
  }
});
