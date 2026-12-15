"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const context=vm.createContext({window:{devicePixelRatio:2},ImageData:class{},atob});
for(const name of ["analyzer_data","preview3d","analyzer_plot","analyzer_webgl"]){
  const file=path.join(__dirname,"../gui/static",name+".js");
  vm.runInContext(fs.readFileSync(file,"utf8"),context,{filename:file});
}
const {G,P,Camera,D}=vm.runInContext("({G:AnalyzerWebGL,P:AnalyzerPlot,Camera:Preview3D.Camera,D:AnalyzerData})",context);
function rows(values,dtype="f8"){
  const Type=dtype==="f8"?Float64Array:Int32Array;
  return D.unpack({width:3,dtype,base64:Buffer.from(new Type(values).buffer).toString("base64")});
}
function plot(){
  return {xyz:rows([0,0,0,1,0,0,0,1,0]),triangles:rows([0,1,2],"i4"),
    values:[4,6,8],stats:{min:4,max:8},vectors:rows([1,2,0,2,1,0,0,2,0])};
}
const cfg={opacity:1,deform:0,arrows:true,density:"auto",vectorScale:42,multiplier:1};
test("WebGL keeps separate sample owners, sub-unit CAD offsets, deformation and unclamped field interpolation",()=>{
  const p=plot(),base=1e9;
  p.points=rows([base+.5,0,0,base+1,0,0,base,1,0]);
  p.samples=rows([2,0,1],"i4");
  p.displacement=rows([0,0,.25,0,0,0,0,0,0]);
  const box={center:[base,0,0]};
  const values=G.corners(p,box,{low:5,high:7},2,2);
  assert.deepEqual(Array.from(values),[.25,0,.25,1.5,.5,0,0,-.5,0,.5,0,.5]);
  const constant=G.corners(p,box,{low:7,high:7},2,0);
  assert.equal(Math.round(constant[3]*1023),511);
  p.samples=rows([2,999,0],"i4");
  assert.throws(()=>G.corners(p,box,{low:5,high:7},2,0),/Invalid surface/);
});
test("a whole comparison falls back for unsupported rendering or excess combined buffer size",()=>{
  const p=plot(),view={series:[{plot:p}]};
  assert.equal(G.unsupported([view],cfg),"");
  for(const extra of [{slice:{mode:"context"}},{edges:true},{opacity:0},{opacity:.3},{keepArrows:true}])
    assert.ok(G.unsupported([view],{...cfg,...extra}));
  assert.equal(G.unsupported([view],{...cfg,arrows:false,keepArrows:true}),"");
  p.triangles={length:2000000,packed:[]};
  assert.equal(G.unsupported([view],cfg),"");
  assert.match(G.unsupported([view,view],cfg),/limit/);
  p.triangles=[];
  assert.ok(G.unsupported([view],cfg));
});
test("unavailable WebGL does not attempt a new context for every pointer update",()=>{
  let calls=0;
  const gpu=G.create(()=>{},()=>({addEventListener(){},getContext(type){
    assert.equal(type,"webgl2");calls++;return null;
  }}));
  assert.equal(gpu.prepare([],cfg),false);
  assert.equal(gpu.prepare([],cfg),false);
  assert.match(gpu.reason,/unavailable/);
  assert.equal(calls,1);
  gpu.dispose();
});
test("the motion surface is discarded before picking, full overlays and export",()=>{
  const series=[{plot:plot(),region:{id:"plate"}}],camera=new Camera();
  camera.setView("top");
  const ctx=new Proxy({},{get:()=>()=>{}});
  const view={canvas:{getContext:()=>ctx,clientWidth:180,clientHeight:180},series,box:P.bounds(series),range:P.limits(series)};
  let draws=0;
  const accelerator={draw(){draws++;return true;}};
  P.draw(view,camera,{...cfg,dragging:true,accelerator});
  assert.equal(view.frame.navigationOnly,true);
  assert.equal(view.frame.moving,true);
  assert.equal(view.frame.hit,undefined);
  P.draw(view,camera,{...cfg,accelerator});
  assert.equal(draws,1);
  assert.equal(view.frame.w,360);
  assert.ok(P.probe(view.frame,70,110));
  assert.ok(view.frame.glyphs.data.length);
  P.draw(view,camera,{...cfg,dragging:true,keepArrows:true,accelerator:{draw:()=>false}});
  assert.equal(view.frame.w,180);
  assert.ok(view.frame.glyphs.data.length);
  assert.ok(view.frame.hit);
});
