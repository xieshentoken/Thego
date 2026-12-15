"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const browser=vm.createContext({window:{devicePixelRatio:1},ImageData:class{constructor(data){this.data=data;}}});
for(const file of ["preview3d","analyzer_slice_plot","analyzer_plot"]){
  const script=path.join(__dirname,"../gui/static",file+".js");
  vm.runInContext(fs.readFileSync(script,"utf8"),browser,{filename:script});
}
const [P,S,Camera]=vm.runInContext("[AnalyzerPlot,AnalyzerSlicePlot,Preview3D.Camera]",browser);
const near=(a,b)=>assert.ok(Math.abs(a-b)<1e-9,a+" ≉ "+b);

test("XY, XZ, YZ and custom sections face the requested side without moving or rolling on flip",()=>{
  const c=new Camera();
  c.setProjection("orthographic");c.zoom=2;c.pan(17,8);
  for(const n of [[0,0,1],[1,0,0],[0,1,0],[0,0,-1],[1,-2,-3],[-4,5,6]]){
    let up;
    for(const flip of [false,true]){
      P.orientSlice(c,n,flip);
      const m=c.matrix();
      near(Math.hypot(...c.orientation),1);
      near(P.dot(n,[m[2],m[5],m[8]]),Math.hypot(...n)*(flip?-1:1));
      if(up)near(P.dot(up,[m[1],m[4],m[7]]),1);
      up=[m[1],m[4],m[7]];
      if(!n[2])near(up[2],1);
      assert.equal(c.zoom,2);assert.equal(c.panOffset.join(), "17,8");assert.ok(c.orthographic);
    }
  }
});

test("preview outline intersects only the source box and includes coincident faces",()=>{
  const box={lo:[-1,-1,-1],hi:[1,1,1]};
  for(const [plane,count] of [[[0,0,1,0],4],[[1,0,0,-1],4],[[0,1,0,2],0],[[1,1,1,0],6],[[1,1,1,3],1]]){
    const points=S.polygon(box,plane);
    assert.equal(points.length,count);
    for(const p of points){
      assert.ok(p.every(x=>x>=-1&&x<=1));
      near(P.dot(plane,p),plane[3]);
    }
  }
});

function surface(id,size,z){
  const xyz=[[-size,-size,z],[size,-size,z],[size,size,z],[-size,size,z]];
  const plot={xyz,values:[1,2,3,4],stats:{min:1,max:4},location:"node",unit:"m/s",
    vectors:[[0,0,1],[0,0,-2],[0,0,0],[3,0,0]],reads:0,
    get triangles(){this.reads++;return [[0,1,2],[0,2,3]];}};
  return {plot,region:{id}};
}
function sample(){
  const c=new Camera();c.setView("top");
  const field=surface("flow",.65,0), model=surface("housing",1.5,.3);
  const box=P.bounds([field,model]);
  const ctx={putImageData(im){this.image=im.data;this.labels=[];this.arcs=[];},save(){},restore(){},scale(){},
    beginPath(){},moveTo(){},lineTo(){},stroke(){},fill(){},closePath(){},strokeText(){},
    fillText(s){this.labels.push(s);},arc(x,y,r){this.arcs.push([x,y,r]);},setLineDash(){}};
  const canvas={clientWidth:220,clientHeight:180,getContext:()=>ctx};
  const view={canvas,role:"a",series:[field],context:[model],box,range:P.limits([field])};
  const draw=(options={},slice={})=>{
    P.draw(view,c,{opacity:1,edges:false,arrows:true,vectorScale:42,multiplier:1,density:"all",
      ...options,slice:{mode:"context",vectorMode:"normal",opacity:.15,normal:[0,0,1],offset:0,box,...slice}});
    return view.frame;
  };
  return {draw,view,c,field,model,ctx};
}

test("arrow signs and sizes use the plane normal while the in-plane component excludes through-flow",()=>{
  const {draw,c,view}=sample();
  const section={mode:"2d",normal:[0,0,1],offset:0};
  function glyphs(vectorMode){
    const frame=draw({},{...section,vectorMode});
    return P.arrows(view.series,frame,view.range,2,"all",{...section,vectorMode});
  }
  for(const perspective of ["orthographic","perspective"]){
    c.setProjection(perspective);
    for(const sign of [1,-1]){
      P.orientSlice(c,section.normal,sign<0);
      const normal=glyphs("normal").sort((a,b)=>a[2]-b[2]);
      assert.deepEqual(Array.from(normal,a=>[a[2],a[4]]),[[2,sign],[4,-sign]]);
      const plane=glyphs("plane");
      assert.equal(plane.length,1);
      near(Math.hypot(plane[0][2],plane[0][3]),6);
      assert.equal(glyphs("full").length,3);
    }
  }
  c.reset();
  assert.equal(glyphs("plane").length,1);
  assert.ok(glyphs("full").every(a=>a.length===4));
});

test("custom in-plane projection subtracts the physical normal before perspective",()=>{
  const {view,c}=sample();
  c.reset();
  const normal=[.6,.8,0];
  const proj=P.projection(view.box,c,220,180,1);
  const point=proj.point([.4,-.3,0]);
  const project=S.projector(proj,{normal,offset:0,vectorMode:"plane"},3);
  const tangent=[-.8,.6,2], expected=proj.vector(tangent,3,point);
  const result=project(tangent.map((x,i)=>x+normal[i]*5),point);
  near(result[0],expected[0]);near(result[1],expected[1]);
  near(Math.hypot(...project(normal,point)),0);
});

test("the translucent volume only contributes a neutral guide, never scalar colours, hits, probe or scale",()=>{
  const {draw,view,field,model,ctx}=sample();
  Object.defineProperty(model.plot,"values",{get(){throw Error("context must not read the original field");}});
  const first=draw(), i=90*220+68;
  assert.equal(P.probe(first,68,90),null);
  assert.equal(P.probe(first,110,90).piece,0);
  assert.equal(first.pixels[4*i+3],0);assert.equal(ctx.image[4*i+3],38);
  const center=(90*220+110)*4;
  assert.deepEqual(ctx.image.slice(center,center+4),first.pixels.slice(center,center+4));
  const reads=[field.plot.reads,model.plot.reads];
  assert.ok(draw({},{opacity:.7})===first);
  assert.equal(ctx.image[4*i+3],178);
  assert.ok(draw({},{opacity:0})===first);assert.ok(ctx.image===first.pixels);
  assert.deepEqual([field.plot.reads,model.plot.reads],reads);
  assert.equal(view.range.low,1);assert.equal(view.range.high,4);
  assert.ok(draw({},{mode:"3d"})===first);
  assert.ok(ctx.image===first.pixels);assert.equal(view.backdrop,undefined);
});

test("drag previews, arrow controls and density changes preserve both the field and body projection",()=>{
  const {draw,view,c,field,model,ctx}=sample();
  const first=draw(),mask=view.backdrop.mask,composed=ctx.image,reads=[field.plot.reads,model.plot.reads];
  assert.ok(ctx.labels.some(s=>s.includes("Toward")));
  const slider=[];
  for(const offset of [.05,.1,.25]){
    assert.ok(draw({arrows:false},{preview:[0,0,1,offset]})===first);
    assert.ok(ctx.labels.includes("Preview · Z "+offset+" mm"));
    assert.equal(ctx.arcs.length,1);slider.push(ctx.arcs[0][0]);
    assert.ok(ctx.image===composed);
  }
  assert.ok(slider[0]<slider[1]&&slider[1]<slider[2]);
  assert.ok(draw({arrows:false})===first);
  assert.equal(ctx.arcs.length,0);
  assert.ok(draw({density:"sparse",multiplier:2},{vectorMode:"plane"})===first);
  assert.ok(ctx.labels.some(s=>s.includes("In-plane")));
  assert.ok(view.backdrop.mask===mask);assert.deepEqual([field.plot.reads,model.plot.reads],reads);
  c.orbit(12,14,220);draw();
  assert.ok(view.backdrop.mask!==mask);assert.ok(model.plot.reads>reads[1]);
  const after=view.backdrop.mask;
  view.context=[surface("new",1,.6)];draw();
  assert.ok(view.backdrop.mask!==after);
});

test("previewing before Apply leaves volume vectors, hits and camera intact",()=>{
  const {draw,view,field,c,ctx}=sample();
  const pose=c.orientation.slice();
  const frame=draw({},{mode:"preview",preview:null});
  const initial=ctx.image,reads=field.plot.reads;
  const preview={mode:"preview",vectorMode:"full",normal:[0,0,1],offset:0,preview:[0,0,1,.1]};
  assert.ok(draw({},preview)===frame);
  assert.deepEqual(c.orientation,pose);
  assert.ok(ctx.image===initial);
  assert.equal(field.plot.reads,reads);
  assert.deepEqual(P.arrows(view.series,frame,view.range,1,"all",preview),
    P.arrows(view.series,frame,view.range,1,"all"));
  assert.ok(ctx.labels.includes("Preview · Z 0.1 mm"));
  assert.equal(ctx.arcs.length,1);
  assert.equal(view.backdrop,undefined);
});

test("perspective normal symbols use eye position on an offset plane",()=>{
  const {view,c}=sample();
  c.setProjection("perspective");
  const proj=P.projection(view.box,c,220,180,1);
  const normal=[Math.sqrt(.99),0,.1], offset=1.1;
  const f=S.projector(proj,{normal,offset,vectorMode:"normal"},1);
  assert.ok(P.dot(normal,[proj.m[2],proj.m[5],proj.m[8]])>0);
  assert.equal(f(normal)[2],-1);
  assert.equal(f(normal.map(x=>-x))[2],1);
});
