"use strict";
const test=require("node:test"), assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const ctx=vm.createContext({AnalyzerSources:{},window:{devicePixelRatio:1},ImageData:class{}});
for(const name of ["preview3d","analyzer_data","analyzer_plot","analyzer_view"]){
  const file=path.join(__dirname,"../gui/static",name+".js");
  vm.runInContext(fs.readFileSync(file,"utf8"),ctx,{filename:file});
}
const [P,V,Camera]=vm.runInContext("[AnalyzerPlot,AnalyzerView,Preview3D.Camera]",ctx);
function plot(xyz,value=1){
  return {xyz,values:xyz.map(()=>value),ids:xyz.map((_,i)=>100*value+i),unit:"K",stats:{min:value,max:value}};
}
const pair=(id,xyz)=>({region:{id},field:{id:"T"},a:plot(xyz)});
function assembly(pairs,anchor){
  const summary=new Map(pairs.map(p=>[p.region.id,{a:{box:P.bounds([{plot:p.a}])}}]));
  return V.prepare(pairs,"single",true,{summary,anchor}).views[0].box;
}

test("a small anchored frame can reveal a larger assembly without pushing vertices through the eye",()=>{
  const inner=pair("body:chip",[[-1,-1,0],[1,1,0]]);
  const outer=pair("body:sink",[[-6,-8,1],[6,9,16]]);
  const first=assembly([inner]),full=assembly([inner,outer],first);
  const cam=new Camera();
  cam.setView("top");cam.setProjection("perspective");
  cam.pan(10,15);cam.zoom=.1;
  const before=P.projection(first,cam,800,600,1),after=P.projection(full,cam,800,600,1);
  assert.ok(before.distance<16);
  assert.equal(before.scale,after.scale);
  assert.deepEqual(after.point(first.center),before.point(first.center));
  assert.ok(after.distance>16);
  assert.equal(full.eyeRadius,Math.hypot(6,9,16));
  for(const zoom of [.1,1,80]){
    cam.zoom=zoom;
    for(let j=0;j<12;j++){
      cam.orbit(25,56,250);
      const projection=P.projection(full,cam,800,600,1);
      assert.equal(projection.distance,after.distance);
      for(const p of [...inner.a.xyz,...outer.a.xyz]){
        const q=projection.point(p);
        assert.ok(q.every(Number.isFinite)&&q[2]<projection.near);
        assert.ok(q[2]<=projection.distance/3.2+1e-10);
      }
    }
  }
  const hidden=assembly([inner],full),restored=assembly([inner,outer],hidden);
  assert.equal(hidden.eyeRadius,full.eyeRadius);
  assert.equal(restored.eyeRadius,full.eyeRadius);
  assert.equal(assembly([inner]).eyeRadius,first.eyeRadius);
});

test("a fitted assembly keeps the same eye and pixel coordinates when hiding its extremal part",()=>{
  const a=pair("body:A",[[-18.4,-7.02,0],[-9.4,1.77,6.18]]);
  const b=pair("body:B",[[-7.6,1.62,4.64],[.27,7.7,15.92]]);
  const full=assembly([a,b]),subset=assembly([b],full),restored=assembly([a,b],subset);
  const c=new Camera();
  const project=box=>P.projection(box,c,640,380,1).point(b.a.xyz[0]);
  assert.equal(full.radius,full.eyeRadius);
  assert.deepEqual(project(full),project(subset));
  assert.deepEqual(project(full),project(restored));
  assert.deepEqual(Array.from(subset.lo),b.a.xyz[0]);
});

test("A, B and the difference use the same distance including candidate motion at high magnification",()=>{
  const a=pair("body:lid",[[-1,-1,-1],[1,1,1]]);
  a.b=plot([[2,0,0],[2,0,5]]);
  a.b.displacement=[[0,0,0],[0,0,.2]];
  a.delta=plot(a.a.xyz,0);
  const anchor={radius:.5,center:[0,0,0],maxMotion:0};
  const {views}=V.prepare([a],"difference",true,{anchor});
  assert.equal(views.length,3);
  const cam=new Camera();
  cam.setView("top");cam.setProjection("perspective");
  for(const v of views){
    assert.equal(v.box,views[0].box);
    assert.equal(v.box.maxMotion,.2);
    const proj=P.projection(v.box,cam,900,600,1,10000);
    assert.ok(proj.near>proj.point([2,0,2005])[2]);
    assert.equal(proj.scale,P.projection(v.box,cam,900,600,1).scale);
  }
});

test("only a changed perspective distance invalidates projected layers, with coplanar IDs kept distinct",()=>{
  const xyz=[[-.8,-.7,.35],[.8,-.7,.35],[0,.9,.35]];
  const parts=[pair("patch:A:toB",xyz),pair("patch:B:toA",xyz)];
  parts[1].a=plot(xyz,2);
  for(const p of parts)p.a.triangles=[[0,1,2]];
  const view=V.prepare(parts,"single",true).views[0];
  const gfx={putImageData(){},save(){},restore(){},scale(){},beginPath(){},moveTo(){},
    lineTo(){},stroke(){},fill(){},closePath(){},strokeText(){},fillText(){}};
  view.canvas={clientWidth:131,clientHeight:131,getContext:()=>gfx};
  const cam=new Camera();cam.setView("top");
  const draw=()=>P.draw(view,cam,{opacity:1});
  draw();
  const orthographic=view.layers;
  view.box={...view.box,eyeRadius:8};
  draw();
  assert.equal(view.layers,orthographic);
  cam.setProjection("perspective");draw();
  const original=view.layers, distance=view.frame.proj.distance;
  view.box={...view.box,eyeRadius:12};draw();
  assert.notEqual(view.layers,original);
  assert.ok(view.frame.proj.distance>distance);
  const hitId=()=>{
    const hit=P.probe(view.frame,65,65);
    return view.series[hit.piece].plot.ids[hit.index];
  };
  const first=hitId();
  assert.ok(first>=100&&first<200);
  view.series=view.series.slice(1);draw();
  assert.equal(hitId(),first+100);
});

test("Bottom looks from −Z, keeps +X right and reverses top depth in both projections",()=>{
  const camera=new Camera(),box=P.bounds([{plot:plot([[-1,-1,-1],[1,1,1]])}]);
  for(const mode of ["orthographic","perspective"]){
    camera.zoom=1.5;
    camera.pan(12,-4);
    camera.setView("bottom");
    camera.setProjection(mode);
    const bottom=P.projection(box,camera,400,300,1).point;
    assert.equal(camera.zoom,1.5);
    assert.deepEqual(Array.from(bottom([0,0,0])),[200,150,0]);
    assert.ok(bottom([1,0,0])[0]>200 && bottom([0,1,0])[1]>150);
    assert.ok(bottom([0,0,-1])[2]>bottom([0,0,1])[2]);
    camera.setView("top");
    camera.setProjection(mode);
    const top=P.projection(box,camera,400,300,1).point;
    assert.deepEqual(top([1,-1,1]),bottom([1,1,-1]));
  }
});

test("wide and compact view controls offer the same directions including Bottom",()=>{
  const html=fs.readFileSync(path.join(__dirname,"../gui/static/analyzer.html"),"utf8");
  const views=html.split('id="views"')[1].split("</select>")[0];
  const buttons=Array.from(views.matchAll(/data-view="([^"]+)"/g),m=>m[1]).filter(v=>v!=="fit");
  const menu=Array.from(views.matchAll(/option value="([^"]+)"/g),m=>m[1]);
  assert.ok(buttons.includes("bottom"));
  assert.deepEqual(menu,buttons);
});
