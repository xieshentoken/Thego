"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const browser=vm.createContext({window:{devicePixelRatio:1},ImageData:class{constructor(data){this.data=data;}}});
for(const script of ["preview3d","analyzer_plot"]){
  const file=path.join(__dirname,"../gui/static",script+".js");
  vm.runInContext(fs.readFileSync(file,"utf8"),browser,{filename:file});
}
const {P,Camera}=vm.runInContext("({P:AnalyzerPlot,Camera:Preview3D.Camera})",browser);

function part(id,z,value){
  const xyz=[[-.8,-.7,z],[.8,-.7,z],[0,.9,z]],triangles=[[0,1,2]];
  // Count actual mesh reads, including hidden surfaces. A colour/visibility
  // change on warm layers must never access the vertices again.
  const plot={xyz,location:"node",unit:"K",values:[value,value+1,value+3],
    stats:{min:value,max:value+3},vectors:[[1,0,0],[0,2,0],[0,0,0]],reads:0,
    get triangles(){this.reads++;return triangles;}};
  return {region:{id},plot};
}
function scene(){
  const camera=new Camera();camera.setView("top");
  const ctx={putImageData(image){this.image=image;this.lines=0;},save(){},restore(){},scale(){},
    beginPath(){},moveTo(){},lineTo(){this.lines++;},stroke(){},fill(){},closePath(){},strokeText(){},fillText(){}};
  const canvas={clientWidth:149,clientHeight:131,getContext:()=>ctx};
  const front=part("lid",.2,20),back=part("die",-.2,30),series=[front,back];
  const view={canvas,role:"a",series,box:P.bounds(series),range:P.limits(series)};
  function draw(parts,options={}){
    view.series=parts;
    P.draw(view,camera,{opacity:1,edges:true,...options});
    assert.equal(ctx.image.data,view.frame.pixels);
    return view.frame;
  }
  function compareDirect(frame,options={}){
    const ref=P.raster(view.series,view.box,camera,frame.w,frame.h,frame.dpr,view.range,{opacity:1,edges:true,...options});
    for(const key of ["pixels","hit","layer"])assert.deepEqual(frame[key],ref[key],key);
    for(const [i,f] of frame.frames.entries()){
      assert.deepEqual(f.visible,ref.frames[i].visible);
      assert.deepEqual(f.point(1),ref.frames[i].point(1));
    }
  }
  return {front,back,view,camera,ctx,draw,compareDirect};
}

test("hiding and restoring a lid recomposes the visible hit, pixels and vectors without reading either mesh",()=>{
  const {front,back,draw,compareDirect,view}=scene();
  const first=draw([front,back]);
  const reads=[front.plot.reads,back.plot.reads];
  assert.ok(reads.every(n=>n>0));
  assert.equal(first.frames[1].visible.size,0);
  const rear=draw([{...back}]);
  assert.equal(P.probe(rear,73,60).piece,0);
  assert.ok(rear.frames[0].visible.size>0);
  assert.ok(P.arrows(view.series,rear,view.range,1,"all").length>0);
  assert.notDeepEqual(rear.pixels,first.pixels);
  const both=draw([{...back},{...front}]);
  assert.equal(P.probe(both,73,60).piece,1);
  assert.equal(both.frames[0].visible.size,0);
  assert.deepEqual(both.pixels,first.pixels);
  assert.deepEqual([front.plot.reads,back.plot.reads],reads);
  compareDirect(both);
});

test("range and contour changes reuse the projected field while camera, box and plot replacements invalidate it",()=>{
  const {front,back,view,camera,draw,ctx,compareDirect}=scene();
  const first=draw([front,back]),baseline=ctx.lines,reads=front.plot.reads;
  assert.equal(draw([front,back],{highlight:"lid"}),first);
  assert.ok(ctx.lines>baseline);
  assert.equal(draw([front,back],{highlight:"die"}),first);
  assert.equal(ctx.lines,baseline,"do not outline occluded samples");
  view.range=P.limits([front]);
  const changed=draw([front]);
  assert.notDeepEqual(changed.pixels,first.pixels);
  assert.equal(front.plot.reads,reads);
  compareDirect(changed);
  camera.setProjection("perspective");
  const perspective=draw([front]);
  assert.notDeepEqual(perspective.pixels,changed.pixels);
  view.box={...view.box,radius:view.box.radius*1.5};
  const fitted=draw([front]);
  assert.notDeepEqual(fitted.pixels,perspective.pixels);
  const other=part("lid",.2,29);
  assert.notDeepEqual(draw([other]).pixels,fitted.pixels);
  assert.ok(other.plot.reads>0);
});

test("transparent layers use complete depth stacks and mix only visible parts",()=>{
  const {front,back,draw,compareDirect}=scene();
  const opaque=draw([front,back]);
  const mix={opacity:.4};
  const together=draw([front,back],mix);
  compareDirect(together,mix);
  const sample=4*(60*together.w+73)+3;
  assert.equal(together.pixels[sample],163);
  const rear=draw([back],mix);
  assert.equal(rear.pixels[sample],102);
  compareDirect(rear,mix);
  assert.deepEqual(draw([front,back]).pixels,opaque.pixels);
});

test("bounded recordings fall back to correct pixels, including clipped triangles and deformed nodes",()=>{
  const {front,back,view,draw,compareDirect}=scene();
  front.plot.displacement=[[.04,0,0],[.02,.05,-.01],[0,0,.03]];
  view.box=P.bounds([front,back]);
  const tiny={layerBudget:18000,deform:2};
  compareDirect(draw([front,back],tiny),tiny);
  assert.ok(view.layers.bytes<=tiny.layerBudget);
  compareDirect(draw([back],tiny),tiny);
  assert.ok(view.layers.bytes<=tiny.layerBudget);
  const normal={deform:2};
  draw([front,back],normal);
  const reads=front.plot.reads;
  compareDirect(draw([front],normal),normal);
  assert.equal(front.plot.reads,reads+1,"only the direct reference may read this mesh");
  const off={layerBudget:0};
  compareDirect(draw([front],off),off);
  assert.equal(view.layers,undefined);
});

test("a very small cache keeps the resident part through repeated over-budget combinations",()=>{
  const {front,back,view,draw,compareDirect}=scene();
  draw([front]);
  const limit={layerBudget:view.layers.bytes};
  draw([front,back],limit);
  const reads=front.plot.reads;
  for(let i=0;i<3;i++){
    draw([back],limit);
    draw([front,back],limit);
    assert.ok(view.layers.bytes<=limit.layerBudget);
    assert.equal(front.plot.reads,reads);
  }
  compareDirect(view.frame,limit);
});

test("restoring an outer part across a perspective camera clips geometry without shifting the fitted eye",()=>{
  const {camera,view,draw,back,compareDirect}=scene();
  camera.setProjection("perspective");
  view.box={center:[0,0,0],radius:1};
  const hidden=part("behind",4,27),eye=part("eye-plane",3.2,26);
  const first=draw([back]);
  const restored=draw([back,hidden,eye]);
  assert.deepEqual(first.pixels,restored.pixels);
  assert.deepEqual(first.hit,restored.hit);
  const crosses=part("wall",0,25);
  crosses.plot.xyz[2][2]=4.4;
  for(const opacity of [1,.5]){
    const f=draw([crosses,hidden],{opacity});
    // The base at y=-0.7 projects to y≈105. The apex is behind the
    // eye, so the visible region expands above the base, never below.
    assert.equal(P.probe(f,74,12).piece,0);
    assert.equal(P.probe(f,74,119),null);
    const visible=P.probe(f,74,96);
    assert.ok(visible.index===0||visible.index===1);
    assert.equal(f.proj.distance,3.2);
    compareDirect(f,{opacity});
  }
  camera.setProjection("orthographic");
  assert.equal(P.probe(draw([back,hidden]),74,60).piece,1);
});
