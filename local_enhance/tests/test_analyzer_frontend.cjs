"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const here=f=>path.join(__dirname,"../gui/static",f);
const code=f=>fs.readFileSync(here(f),"utf8");
const sandbox=vm.createContext({atob,Blob});
for(const name of ["preview3d","analyzer_data","analyzer_picker","analyzer_sources","analyzer_view","analyzer_plot","analyzer_export"])
  vm.runInContext(code(name+".js"),sandbox,{filename:name+".js"});
const {P,D,V,Camera,E}=vm.runInContext("({P:AnalyzerPlot,D:AnalyzerData,V:AnalyzerView,Camera:Preview3D.Camera,E:AnalyzerExport})",sandbox);
const positions=[[0,0,0],[1,0,0],[0,1,0]];
function data(z=0){
  const xyz=positions.map(([x,y])=>[x,y,z]);
  return {xyz,points:xyz,values:[1,2,3],unit:"MPa",ids:[11,12,13],location:"node",
    triangles:[[0,1,2]],vectors:[[10,0,0],[20,0,0],[0,0,0]],
    stats:{min:1,max:3,coverage:100,count:3},extras:{normal:[1,2,3]}};
}
function packed(values,dtype="f8",width=1){
  const arr=dtype==="i4"?new Int32Array(values.flat()):new Float64Array(values.flat());
  return {width,dtype,base64:Buffer.from(arr.buffer).toString("base64")};
}
const cam=new Camera();
cam.setView("top");
function scene(parts,camera=cam){
  const range=P.limits(parts),box=P.bounds(parts);
  return P.raster(parts,box,camera,200,200,1,range,{edges:false,deform:0});
}
test("all page scripts, literal DOM IDs and icon hooks resolve",()=>{
  const html=code("analyzer.html");
  const scripts=Array.from(html.matchAll(/src="\/static\/([^?"]+)/g),m=>m[1]);
  assert.ok(scripts.includes("analyzer.js"));
  for(const file of scripts.filter(f=>f.startsWith("analyzer"))){
    for(const [,id] of code(file).matchAll(/\$\("([\w-]+)"\)/g))assert.ok(html.includes('id="'+id+'"'),id+" is missing");
  }
  for(const [,name] of html.matchAll(/data-icon="(\w+)"/g))
    assert.ok(new RegExp(name+':"[Mm]').test(code("analyzer_sources.js")),name+" has no icon");
});
test("packed numeric data retains full precision and can render and probe without flattening",()=>{
  const a=data();
  const rows=[...Array(42002)].map((_,i)=>[1e-8+i,-1.2,0]);
  const decoded=D.unpack(packed(rows,"f8",3));
  assert.equal(decoded.length,rows.length);
  assert.deepEqual(Array.from(decoded[41201]),rows[41201]);
  a.values[1]=2.00000000000012;
  for(const name of ["xyz","points","vectors","triangles","values","ids"]){
    a[name]=packed(a[name],["triangles","ids"].includes(name)?"i4":"f8",["values","ids"].includes(name)?1:3);
  }
  a.extras.normal=packed(a.extras.normal);
  D.decode({a});
  assert.equal(a.values[1],2.00000000000012);
  assert.equal(a.extras.normal[1],2);
  const frame=scene([{plot:a}]);
  assert.equal(P.probe(frame,50,150).index,0);
  assert.equal(P.nearest(a,[1,.1,0]),1);
  assert.throws(()=>D.decode({a:{...data(),ids:[3]}}),/lengths/);
  assert.throws(()=>D.unpack({...packed([5]),width:3}),/Truncated/);
});
test("depth-tested point picking respects front geometry and repeated cell owners",()=>{
  const front=data(.05),back=data(-.05);
  const f=scene([{plot:front},{plot:back}]);
  assert.equal(P.probe(f,50,150).piece,0);
  assert.equal(P.probe(f,180,10),null);
  assert.equal(P.probe(f,-1,0),null);
  const g=scene([{plot:{...front,location:"cell",samples:[[2,2,2]]}}]);
  assert.equal(P.probe(g,50,150).index,2);
});
test("arrow scale is linear, projected, suppresses zeros and preserves statistics",()=>{
  const a=data(),parts=[{plot:a}];
  const range=P.limits(parts);
  const arrows=P.arrows(parts,scene(parts),range,1,"all");
  assert.equal(arrows.length,2);
  assert.deepEqual(Array.from(arrows,item=>Math.hypot(item[2],item[3])).sort((a,b)=>a-b),[10,20]);
  for(const density of ["sparse","auto","all"]){
    P.arrows(parts,scene(parts),range,2,density);
    assert.equal(a.stats.max,3);
  }
  const turned=new Camera();turned.setView("side");
  const [dx,dy]=P.projection(P.bounds(parts),turned,200,200,1).vector([10,0,0],1);
  assert.ok(Math.hypot(dx,dy)<1e-9);
  const probe=D.probe(a,2,"a");
  assert.equal(probe.find(r=>r[0]==="Angles · °")[1],"Undefined");
});
test("A and B share range, difference uses symmetric range, mixing scalar and vector zero is avoided",()=>{
  const a=data(),b=data(),delta=data();
  b.stats.max=12;
  delta.stats={min:-3,max:1,count:3};
  delta.values=[1,0,-3];
  const pair={a,b,delta,request:{field:"vm"},region:{id:"body:Lid"},field:{id:"vm"}};
  const page=V.prepare([pair],"difference",false);
  assert.equal(page.views.length,3);
  assert.equal(page.views[0].range,page.views[1].range);
  assert.equal(page.views[0].range.high,12);
  assert.deepEqual([page.views[2].range.low,page.views[2].range.high],[-3,3]);
  assert.equal(P.limits([{plot:{...delta,stats:{min:0,max:0}}}],true).steps.length,2);
  const nil=V.prepare([{...pair,delta:null}],"difference",false);
  assert.equal(nil.views.length,2);
  const manifest=E.manifest({a:{id:"a"},b:{id:"b"},pairs:[pair],mode:"difference"},cam,()=>({}));
  assert.equal(manifest.selections[0].a.stats.max,3);
  assert.equal(manifest.selections[0].delta.stats.min,-3);
  assert.equal(manifest.selections[0].delta.values,undefined);
});
test("interface default uses Combined only when the chosen patch supports bonded traction",()=>{
  const a={fields:[{id:"vm"}]},b={fields:[{id:"vm"},{id:"normal"}]};
  assert.equal(D.preferred([a,b],"interface"),b);
  assert.equal(D.fields([b])[0].id,"normal");
  assert.deepEqual(Array.from(D.fields([a,b]),f=>f.id),["vm"]);
});
test("multiple ports require an explicit pair with finite area means",()=>{
  const metrics={port_inlet1_Pa:3.125,port_inlet2_Pa:9,port_outlet_Pa:5.5,port_outlet_bad_Pa:null};
  assert.equal(D.ports(metrics).outlet.length,1);
  assert.equal(D.pressure(metrics,"","outlet"),null);
  assert.equal(D.pressure(metrics,"inlet1","outlet").pressure_drop_Pa,-2.375);
  assert.equal(D.pressure(metrics,"inlet2","outlet").pressure_drop_Pa,3.5);
  assert.equal(D.pressure(metrics,"outlet","inlet1"),null);
  assert.equal(D.pressure({},"inlet","outlet"),null);
});

test("all-zero vector and scalar self-differences stay readable without glyphs",()=>{
  const delta={...data(),values:[0,0,0],vectors:[[0,0,0],[0,0,0],[0,0,0]],stats:{min:0,max:0,maxVector:0}};
  const series=[{plot:delta}],range=P.limits(series,true),frame=scene(series);
  assert.equal(range.steps[0],range.steps[1]);
  assert.equal(range.vector,0);
  assert.equal(P.arrows(series,frame,range,1,"all").length,0);
  assert.equal(P.probe(frame,50,150).index,0);
  assert.equal(D.probe(delta,2,"delta").find(row=>row[0]==="Angles · °")[1],"Undefined");
});
test("extrema and exact lookup over large fields never spread samples into function arguments",()=>{
  const count=1900000;
  const values=new Float64Array(count),ids=new Int32Array(count);
  values[count-1]=-13.75;values[0]=20;
  ids[count-1]=123456;ids[0]=555555;
  const plot={values,ids,stats:{count,min:values[count-1],max:values[0],maxVector:7}};
  const range=P.limits([{plot}],true);
  assert.deepEqual([range.low,range.high,range.vector],[-20,20,7]);
  assert.equal(D.sample(plot,123456).index,count-1);
  assert.equal(D.sample(plot,555555).index,0);
  assert.match(D.sample(plot,0).error,/several/);
  assert.match(D.sample(plot,100).error,/No sample/);
  assert.equal(plot.values.indexOf(plot.stats.min),count-1);
});
test("SVG embeds the current depth buffer, statuses, direction, ranges and escaped descriptions",async()=>{
  const a=data(),b=data(),delta={...data(),stats:{min:-3,max:2}};
  const pair={a,b,delta,region:{id:"body:Lid",label:"Lid & TIM1"},field:{id:"normal"},match:"Exact match",request:{}};
  const state={mode:"difference",a:{id:"aaaaa",project:"Demo",status:"Accepted",label:"<Lid>"},
    b:{id:"bbbb",project:"example assembly",status:"Demo"},plane:[0,0,1,0.25],field:"normal",pairs:[pair],issues:["No pressure reference."]};
  sandbox.document={documentElement:{},getElementById:()=>({getBoundingClientRect:()=>({left:0,top:0,width:850,height:360})})};
  sandbox.getComputedStyle=()=>({backgroundColor:"white",getPropertyValue:()=>"#171717"});
  state.visible=V.prepare([pair],"difference",false).views.map((v,i)=>({
    ...v,title:"Lid <front> & TIM1",frame:{},canvas:{
      toDataURL:()=>"data:image/png;base64,AAAA",
      getBoundingClientRect:()=>({left:i*280,top:40,width:276,height:250}),
    },block:{},
  }));
  const meta=E.manifest(state,cam,()=>({deform:3,arrows:true}));
  const svg=await E.image(state,meta).text();
  assert.equal((svg.match(/<image /g)||[]).length,3);
  assert.equal((svg.match(/<linearGradient /g)||[]).length,3);
  for(const text of ["Demo","B − A","Exact match","Lid &lt;front&gt; &amp; TIM1","0.25 mm","No pressure reference.",">-3</text>",">3</text>"])
    assert.ok(svg.includes(text),text);
  assert.doesNotMatch(svg,/<Lid>|<front>|NaN|Infinity/);
  assert.ok(meta.view.orientation.every(Number.isFinite));
});

test("only confirmed session attachments can invoke DELETE",async()=>{
  const source=vm.runInContext("AnalyzerSources",sandbox);
  const id="9".repeat(48),row={id,imported:true,path:"import/"+id};
  const requests=[];
  const send=async(path,opts)=>{requests.push([path,opts.method]);return {removed:true};};
  for(const invalid of [{...row,imported:false},{...row,imported:"true"},{...row,id:"f".repeat(64)},
    {...row,path:"cases/original"},{...row,path:"import/"+id+"1"},{...row,id:"../cases"}]){
    assert.equal(source.temporary(invalid),false);
    await assert.rejects(source.removeImport(invalid,send),/Only temporary imports/);
  }
  assert.equal(requests.length,0);
  await source.removeImport(row,send);
  assert.deepEqual(requests,[["/import/"+id,"DELETE"]]);
  await assert.rejects(source.removeImport(row,async()=>({removed:false})),/not confirmed/);
});
test("source picker keeps project entries and asks to relink an active imported source",async()=>{
  const id="9".repeat(48);
  const project={id:"a".repeat(64),project:"Lid",path:"cases/step",stage:"result"};
  const imported={id,project:"Imported · Lid",path:"import/"+id,stage:"result",imported:true};
  const calls=[],lost=[];
  const dom=()=>({children:[],selectedOptions:[],dataset:{},value:"",style:{},append(...nodes){this.children.push(...nodes);},
    prepend(node){this.children.unshift(node);},replaceChildren(...nodes){this.children=nodes;},
    querySelector(){return null;},querySelectorAll(){return [];},focus(){},addEventListener(){},showModal(){this.open=true;},setAttribute(){},toggleAttribute(){}});
  const nodes={};
  const document={createElement:dom,createElementNS:dom,getElementById(name){return nodes[name]??=dom();}};
  const fetch=async(url,opts)=>{
    calls.push([url,opts.method]);
    return {ok:true,json:async()=>opts.method==="DELETE"?{removed:true}:[project,imported]};
  };
  const context=vm.createContext({Blob,document,fetch,AbortController,SelectLabel:{fit(){}},
    Option:class {constructor(text,value){this.value=value;this.textContent=text;}}});
  context.ResizeObserver=class {observe(){}};
  vm.runInContext(code("analyzer_previews.js"),context);
  vm.runInContext(code("analyzer_gallery.js"),context);
  vm.runInContext(code("analyzer_studies.js"),context);
  vm.runInContext(code("analyzer_picker.js"),context);
  vm.runInContext(code("analyzer_sources.js"),context);
  const picker=vm.runInContext("AnalyzerSources",context).picker(()=>assert.fail("No auto-selection"),
    ()=>({a:project.id,b:imported.id}),rowId=>{lost.push(rowId);return "b";});
  await picker.refresh();picker.open("a");
  const all=node=>[node,...(node.children||[]).flatMap(all)];
  const picks=()=>all(nodes.choices).filter(n=>n.className==="ra-result-pick");
  assert.equal(picks().length,2);
  assert.equal(typeof picks()[0].onclick,"function");
  const removes=all(nodes.choices).filter(n=>n.className==="ra-remove");
  assert.equal(removes.length,1);
  const [remove]=removes;
  assert.equal(remove.textContent,"Remove");
  await remove.onclick();
  assert.equal(picks().length,1);
  assert.equal(all(nodes.choices).find(n=>n.className==="ra-result").dataset.result,project.id);
  assert.deepEqual(lost,[id]);
  assert.equal(nodes["chooser-title"].textContent,"Relink · B");
  assert.match(nodes["import-message"].textContent,/Select a new source for B/);
  assert.deepEqual(calls,[["/api/analyzer/sources","GET"],["/api/analyzer/import/"+id,"DELETE"]]);
});
test("analyzer assets are served as a consistent version",()=>{
  const assets=Array.from(code("analyzer.html").matchAll(/"\/static\/(analyzer[^"]+)"/g),m=>m[1]);
  assert.equal(assets.length,25);
  assert.ok(assets.every(path=>path.endsWith("?v=21")));
});

test("small velocity changes keep a separate linear arrow scale across every selected region",()=>{
  const options={arrows:true,vectorScale:42,multiplier:1};
  const pair=(region,speed,change)=>{
    const a=data(),b=data(),delta=data();
    a.stats.maxVector=10;
    b.stats.maxVector=speed;
    delta.stats.maxVector=change;
    return {a,b,delta,region:{id:region},field:{id:"U"},request:{field:"U"}};
  };
  const {views}=V.prepare([pair("duct",11,.014),pair("outlet",12,.007)],"difference",false);
  const scale=views.map(view=>P.arrowFactor(view.range,options));
  assert.deepEqual(Array.from(scale),[3.5,3.5,3000,3.5,3.5,3000]);
  assert.equal(scale[2]*.014,42);
  assert.equal(P.arrowFactor({vector:0},options),0);
  assert.equal(P.arrowFactor({vector:.014},{...options,arrows:false}),0);
});

test("perspective foreshortening, depth and node selection agree on a sloping face",()=>{
  const camera=new Camera(), box={center:[0,0,0],radius:1};
  camera.setView("top");
  const span=proj=>z=>proj.point([.5,0,z])[0]-proj.point([-.5,0,z])[0];
  const ortho=span(P.projection(box,camera,200,200,1));
  assert.equal(ortho(.6),ortho(-.6));
  camera.setProjection("perspective");
  const perspective=span(P.projection(box,camera,200,200,1));
  assert.ok(Math.abs(perspective(.6)/perspective(-.6)-3.8/2.6)<1e-9);

  const face=xyz=>({plot:{...data(),xyz,points:xyz}});
  const slope=face([[-.5,-.5,-.6],[.5,-.5,.6],[0,.5,.6]]);
  const plane=face([[-.5,-.5,.2],[.5,-.5,.2],[0,.5,.2]]);
  const parts=[slope,plane];
  const f=P.raster(parts,box,camera,200,200,1,P.limits(parts),{});
  // At pixel centre (104.5,117.5), ray intersection z ≈ .245, weights ≈ (.296,.392,.312).
  // Affine screen weights (.380,.345,.275) would choose node 0 and put the plane in front.
  const hit=P.probe(f,104,117);
  assert.equal(hit.piece,0);
  assert.equal(hit.index,1);
});

test("model opacity reveals rear colours without changing front-surface picking or draw order",()=>{
  const front={plot:{...data(.1),values:[1,1,1]}},back={plot:{...data(-.1),values:[3,3,3]}};
  const box=P.bounds([front,back]),range=P.limits([front,back]);
  const render=(parts,opacity)=>P.raster(parts,box,cam,200,200,1,range,{opacity});
  const rgba=f=>Array.from(f.pixels.slice(4*(125*200+75),4*(125*200+76)));
  const solid=rgba(render([front,back])),rear=rgba(render([back]));
  assert.deepEqual(solid,rgba(render([front],1)));
  assert.equal(solid[3],255);
  assert.equal(rgba(render([front],.5))[3],128);
  const a=render([front,back],.5),b=render([back,front],.5);
  const mixed=rgba(a);
  assert.deepEqual(mixed,rgba(b));
  assert.equal(mixed[3],191);
  for(let c=0;c<3;c++)assert.ok(Math.abs(mixed[c]-(2*solid[c]+rear[c])/3)<=1);
  assert.equal(P.probe(a,75,125).piece,0);
  assert.equal(P.probe(b,75,125).piece,1);
  assert.equal(rgba(render([front,back],0))[3],0);
});

test("live drawing updates the projected pixels and retains the probe value when surfaces are hidden",t=>{
  const camera=new Camera();
  camera.setView("top");
  const series=[{plot:data(.1),region:{id:"lid"}},{plot:data(-.1),region:{id:"chip"}}];
  const labels=[];
  const ctx={putImageData(){},save(){},restore(){},scale(){},beginPath(){},moveTo(){},lineTo(){},
    stroke(){},fill(){},closePath(){},arc(){},strokeText(){},fillText(label){labels.push(label);},
    measureText(label){return {width:label.length*6};}};
  sandbox.window={devicePixelRatio:1};
  sandbox.ImageData=class{constructor(data){this.data=data;}};
  t.after(()=>{delete sandbox.window;delete sandbox.ImageData;});
  const canvas={clientWidth:200,clientHeight:200,getContext:()=>ctx};
  const view={series,canvas,role:"a",box:P.bounds(series),range:P.limits(series)};
  const config={opacity:1,pin:{region:"lid",role:"a",index:0}};
  P.draw(view,camera,config);
  const first=view.frame.pixels.slice();
  camera.setProjection("perspective");
  P.draw(view,camera,config);
  assert.ok(view.frame.pixels.some((v,i)=>v!==first[i]),"perspective must invalidate the previous frame");
  labels.length=0;
  P.draw(view,camera,{...config,opacity:0});
  assert.equal(view.frame.pixels[4*(125*200+75)+3],0);
  assert.ok(labels.some(label=>/#11.*1 MPa/.test(label)),labels.join(", "));
});

test("probe picks a sample on release, navigation clicks only select regions and misses clear pins",()=>{
  const series=[{plot:data(-.1),role:"delta",region:{label:"Chip"}},{plot:data(.1),role:"delta",region:{label:"Lid"}}];
  const canvas={setPointerCapture(){},addEventListener(){},getBoundingClientRect:()=>({left:20,top:10,width:200,height:200})};
  const tip={hidden:true,firstChild:{},lastChild:{},style:{},offsetWidth:100,offsetHeight:50};
  const view={canvas,series,frame:scene(series),block:{querySelector:()=>({})},tip};
  const picked=[];
  let tool="probe",hidden=false;
  V.controls(view,{camera:new Camera(),draw(){},save(){},getTool:()=>tool,hidden:()=>hidden,
    select:(part,index)=>picked.push([series.indexOf(part),index]),clearPin:()=>picked.push("clear")});
  function click(mode,x=50,y=150,move=0,options={}){
    tool=mode;
    const e={button:0,pointerId:1,clientX:x+20,clientY:y+10,...options};
    canvas.onpointerdown(e);
    if(move){e.clientX+=move;canvas.onpointermove(e);}
    canvas.onpointerup(e);
  }
  const hover={clientX:70,clientY:160,pointerType:"mouse"};
  canvas.onpointermove(hover);
  assert.equal(tip.hidden,false);
  assert.match(tip.firstChild.textContent,/B − A.*Lid/);
  assert.match(tip.lastChild.textContent,/#11.*1 MPa/);
  assert.equal(picked.length,0);
  canvas.onpointerleave();
  assert.equal(tip.hidden,true);
  click("orbit");
  canvas.onpointermove(hover);
  assert.equal(tip.hidden,true);
  click("pan");
  click("probe");
  click("probe",92,150,5); // cross the boundary between samples 0 and 1
  click("probe",50,150,5,{shiftKey:true});
  click("probe",50,150,5,{button:1});
  click("probe",180,10);
  canvas.onkeydown({key:"Escape",preventDefault(){}});
  hidden=true;
  click("probe");
  canvas.onpointermove(hover);
  assert.equal(tip.hidden,true);
  assert.deepEqual(picked,[[1,undefined],[1,undefined],[1,0],[1,1],"clear","clear"]);
});

test("export records projection and opacity including fully hidden surfaces",()=>{
  const state={a:{id:"a"},pairs:[],mode:"single"},camera=new Camera();
  camera.setView("top");
  const original=E.manifest(state,camera,()=>({})).view;
  assert.equal(original.projection,"orthographic");
  assert.equal(original.opacity,1);
  camera.setProjection("perspective");
  for(const opacity of [.35,0]){
    const next=E.manifest(state,camera,()=>({opacity})).view;
    assert.equal(next.projection,"perspective");
    assert.equal(next.opacity,opacity);
  }
});

test("drawers isolate keyboard navigation, defer to a native picker and restore the opener",()=>{
  const media={matches:true,addEventListener(_,f){this.resize=f;}};
  const nodes={};
  const doc={documentElement:{dataset:{}},activeElement:null,
    getElementById:id=>nodes[id]??=node(),querySelector:s=>s==="dialog[open]"?null:doc.getElementById(s),
    querySelectorAll:()=>[],addEventListener(_,f){this.key=f;}};
  function node(name=""){
    return {isConnected:true,tabIndex:0,hidden:false,attrs:{},dataset:{},items:[],
      getClientRects(){return this.hidden?[]:[{}];},focus(){doc.activeElement=this;},
      matches:s=>s===name,contains(el){return el===this||this.items.includes(el);},
      setAttribute(k,v){this.attrs[k]=v;},removeAttribute(k){delete this.attrs[k];},
      querySelector(s){return s==="select:open"&&this.picker;},querySelectorAll(){return this.items;}};
  }
  const context=vm.createContext({document:doc,matchMedia:()=>media,CSS:{supports:()=>true}});
  vm.runInContext(code("analyzer_sources.js"),context);
  const ui=vm.runInContext("AnalyzerSources.chrome()",context);
  const key=(key,shiftKey=false)=>doc.key({key,shiftKey,preventDefault(){}});
  const canvas=node("canvas"),first=node(),last=node();
  nodes.inspector.items=[first,last];
  canvas.focus();ui.show("right",true);
  assert.equal(doc.activeElement,nodes.inspector);
  assert.equal(nodes.workspace.inert,true);
  assert.equal(nodes.inspector.attrs["aria-modal"],"true");
  key("Tab");assert.equal(doc.activeElement,first);
  key("Tab",true);assert.equal(doc.activeElement,last);
  key("Tab");assert.equal(doc.activeElement,first);
  nodes.inspector.picker=true;
  key("Escape");assert.equal(nodes.inspector.hidden,false);
  nodes.inspector.picker=false;
  key("Escape");assert.equal(doc.activeElement,canvas);
  assert.equal(nodes.workspace.inert,false);
  nodes["left-toggle"].focus();nodes["left-toggle"].onclick();
  nodes.scrim.onclick();assert.equal(doc.activeElement,nodes["left-toggle"]);
  media.matches=false;media.resize();
  assert.equal(nodes.selection.hidden,false);assert.equal(nodes.inspector.hidden,false);
  assert.equal(nodes.inspector.attrs["aria-modal"],undefined);
});

test("patch quantities remain selectable after All and follow compatible selections in source order",()=>{
  const field=id=>({id});
  const patch=(id,...fields)=>({id,kind:"patch",fields:fields.map(field)});
  const inlet=patch("inlet","U","p","T"),solid=patch("lid","T"),outlet=patch("outlet","T","U","p");
  const group=[inlet,solid,patch("empty"),outlet];
  const ids=items=>Array.from(items,x=>x.id);
  assert.deepEqual(ids(D.patchFields(group)),["T","U","p"]);
  assert.deepEqual(ids(D.fields([inlet,solid])),["T"]);
  const velocity=D.patchSelection(group,[outlet,solid,inlet],"U","T");
  assert.deepEqual(ids(velocity),["inlet","outlet"]);
  assert.deepEqual(ids(D.patchSelection(group,velocity,"T","U")),["inlet","lid","outlet"]);
  assert.deepEqual(ids(D.patchSelection(group,[solid,outlet],"U","T")),["outlet"]);
  assert.deepEqual(ids(D.patchSelection(group,[solid],"p","T")),["inlet"]);
  assert.deepEqual(ids(D.patchSelection(group,[solid,inlet,outlet],"U")),["inlet","outlet"]);
  assert.deepEqual(ids(D.patchSelection(group,[solid],"absent")),[]);
});

test("heat flux keeps temperature in K and scales tilted and end-on arrows by |q|",()=>{
  const plot={...data(),unit:"K",vectorUnit:"W/m²",values:[310,320,330],vectors:[[3,0,4],[6,0,8],[0,0,-7]]};
  const parts=[{plot}],frame=scene(parts);
  const arrows=P.arrows(parts,frame,P.limits(parts),1,"all");
  assert.deepEqual(Array.from(arrows,a=>Math.hypot(a[2],a[3])).sort((a,b)=>a-b),[5,7,10]);
  assert.equal(arrows.find(a=>a.length===5)[4],-1);
  const rows=new Map(D.probe(plot,0,"a",[0,0,1]));
  assert.equal(rows.get("Value · K"),"310");
  assert.equal(rows.get("|q| · W/m²"),"5");
  assert.equal(rows.get("Normal · W/m²"),"4");
  assert.equal(rows.get("q (x, y, z) · W/m²"),"3, 0, 4");
  assert.equal(new Map(D.probe(plot,0,"delta")).get("|Δq| · W/m²"),"5");
});

test("hidden chip does not shrink heat flux on a plate with a global temperature legend",()=>{
  const a=data(),b=data();
  a.stats.maxVector=4;b.stats.maxVector=7;
  const box=P.bounds([{plot:a}]);
  const summary=new Map([["plate",{a:{...a,box},b:{...b,box}}],
    ["chip",{a:{unit:a.unit,stats:{min:0,max:500,maxVector:1000},box}}]]);
  const pair={a,b,region:{id:"plate"},field:{id:"T_flux"}};
  const {views}=V.prepare([pair],"compare",false,{global:true,summary});
  assert.equal(views[0].range.high,500);
  assert.deepEqual(Array.from(views,v=>v.range.vector),[7,7]);
});

const Picker=vm.runInContext("AnalyzerPicker",sandbox);
test("study grouping, traced siblings and filtering keep distinct histories addressable",()=>{
  const p2={project_id:"pin",case:"step1",study:"st",stage:"verify-problem2",design:"Problem 2",
    solver:"OpenFOAM",status:"Accepted",id:"a1",summary:{peak_K:361.20}};
  const p1={...p2,id:"b1",stage:"verify-problem1",design:"Problem 1",alias:"Low fill"};
  const ccx={...p1,id:"c1",stage:"result",solver:"CalculiX",parent:p1.id,parent_status:"Accepted",
    summary:{similarity:"same",warpage_um:11.111,max_vm_MPa:192.234}};
  const rows=[{...p1,id:"e",project_id:"other"},p2,ccx,{...ccx,id:"c2"},p1,{...ccx,id:"c3",parent:"d"}];
  const groups=Picker.groups(rows,p2,p2,{a:p2.id,b:"c2"});
  assert.equal(groups.length,2);
  const design=groups[0].designs[0];
  assert.equal(design.name,"Problem 1");
  assert.ok(design.suggested);
  assert.equal(design.items.length,3);
  assert.equal(design.items[1].length,2);
  assert.equal(design.items[1][0].id,"c2");
  assert.equal(Picker.metrics(p2)[0][1],"88.050 °C");
  assert.equal(Picker.metrics(ccx)[1][1],"192.23 MPa");
  for(const term of ["Problem 1","p1","low fill","b1"])
    assert.deepEqual(Picker.filter(rows,term,"pin","OpenFOAM"),[p1]);
  for(const row of [rows[0],ccx,{...p1,status:"Reference only"},{...p1,stage:"verify-problem1-archive-123"}])
    assert.equal(Picker.suggestion(p2,row),false);
});
test("match check requires exact saved deltas for every intersected region and stable revisions",async()=>{
  const selection={a:"A",field:"T",revision:"r",side:0,plane:null,regions:Array.from({length:9},(_,i)=>"body:"+i)};
  let hits=0,revision="s",issues=[];
  const check=async fn=>Picker.compatibility(async(path,{body})=>{
    assert.equal(path,"/overview");assert.equal(body.b,"B");assert.equal(body.field,"T");
    assert.ok(body.regions.length<=8);hits++;
    return {revision:{a:"r",b:revision},regions:body.regions.map(region=>({region,a:{},...fn(region)})),issues};
  },selection,"B");
  assert.equal((await check(()=>({b:{},delta:{}})))[0],"Can subtract");
  assert.equal(hits,2);
  assert.equal((await check(()=>({b:{}})))[0],"Side by side");
  assert.equal((await check(id=>id==="body:8"?{}:{b:{},delta:{}}))[0],"Partial match");
  assert.equal((await check(()=>({})))[0],"Unavailable");
  await assert.rejects(check(id=>{revision=id;return {b:{},delta:{}};}),/changed/);
});
test("export names preserve both design identities, aliases and short source IDs",()=>{
  const a={id:"111111111",solver:"CalculiX",design:"Problem 2",result_kind:"Thermal stress",alias:"散热/盖板"};
  const b={...a,design:"Baseline",id:"222222222"};
  const state={mode:"difference",a,b,field:"T"};
  const name=E.fileName(state,null,"json","json");
  assert.match(name,/Problem-2-CalculiX-Thermal-stress-散热-盖板-11111111-vs-Baseline.*22222222-T.json/);
  assert.doesNotMatch(E.fileName(state,"b",null,"zip"),/11111111/);
  assert.match(E.fileName({...state,b:null},null,"json","json"),/11111111-T.json$/);
});

test("STEP frames are rendered from triangles, rotated, cached and restored deterministically",async()=>{
  const buffer=new ArrayBuffer(8+36+12);
  new Uint32Array(buffer,0,2).set([3,1]);
  new Float32Array(buffer,8,9).set([-.5,-.25,0,.5,-.25,0,-.2,.25,.3]);
  new Uint32Array(buffer,44).set([0,1,2]);
  const frames=[],requests=[];
  const ctx=vm.createContext({
    self:{postMessage(msg){frames.push(msg);}},
    fetch:async url=>{requests.push(url);return {ok:true,arrayBuffer:async()=>buffer};},
  });
  vm.runInContext(code("analyzer_surface_worker.js"),ctx);
  const key="a".repeat(64);
  for(const angle of [.48,.81,.48])await ctx.self.onmessage({data:{id:"b".repeat(64),key,angle}});
  assert.equal(requests.length,1);
  assert.ok(frames[0].pixels.some(v=>v>0));
  assert.notDeepEqual(frames[0].pixels,frames[1].pixels);
  assert.deepEqual(frames[0].pixels,frames[2].pixels);
  await ctx.self.onmessage({data:{key:"bad",id:"b".repeat(64),angle:0}});
  assert.match(frames[3].error,/reference/);
});

test("project navigation prioritises A, preserves subset scope, supports imports and never writes Workbench state",()=>{
  const dom=()=>({children:[],dataset:{},value:"",addEventListener(){},append(){},setAttribute(){},
    replaceChildren(...nodes){this.children=nodes;}});
  const nodes={};
  const context=vm.createContext({document:{getElementById(id){return nodes[id]??=dom();}},
    localStorage:{getItem(k){assert.equal(k,"cw-last-project");return "p2";}},
    ResizeObserver:class {observe(){}},AnalyzerPreviews:{create:()=>({})}});
  vm.runInContext(code("analyzer_gallery.js"),context);
  const gallery=vm.runInContext("AnalyzerGallery",context).create({el:dom,options(){},update(){}});
  const rows=[{project_id:"p1",project:"A"},{project_id:"p2",project:"B"},{imported:true,project_id:"p1",project:"A"}];
  gallery.reset(null,null);assert.deepEqual(gallery.projects(rows),[rows[1]]);
  gallery.reset(rows[0],null);assert.deepEqual(gallery.projects(rows),[rows[0]]);
  gallery.reset(rows[0],[rows[1]]);assert.deepEqual(gallery.projects(rows),[rows[1]]);
  gallery.reset(rows[2],null);assert.deepEqual(gallery.projects(rows),[rows[2]]);
  gallery.reset(null,null,true);assert.deepEqual(gallery.projects(rows),rows);
});

test("field help covers every scope and distinguishes mechanical and fluid units",()=>{
  for(const k of Object.keys(D.scopes))assert.ok(D.scopeHelp[k]?.length>24,k);
  for(const id of ("vm principal minimum Sxx Syy Szz Sxy Syz Sxz strain Exx Eyy Ezz Exy Eyz Exz "+
    "gamma_xy gamma_yz gamma_xz T rise vd warp U Ux Uy Uz normal shear traction "+
    "slice_normal slice_shear slice_traction speed p p_rgh h Tref q_conv q_rad q_total").split(" ")){
    assert.ok(D.fieldHelp({id})?.length>24,id);
  }
  for(const id of ["U","Ux","Uy","Uz"]){
    assert.match(D.fieldHelp({id,unit:"m/s"}),/velocity/);
    assert.match(D.fieldHelp({id,unit:"µm"}),/displacement/);
  }
  assert.match(D.fieldHelp({id:"gamma_xy"}),/twice/);
  assert.match(D.fieldHelp({id:"slice_normal"}),/tension/);
});

test("packed geometry, displacements and separate sample IDs preserve pixels and picks",()=>{
  const camera=new Camera(),a={...data(),displacement:[[.1,.1,0],[.1,0,.2],[0,.15,.2]],samples:[[2,0,1]]};
  const b={...a};
  for(const k of ["points","triangles","displacement","samples"])
    b[k]=D.unpack(packed(a[k],["samples","triangles"].includes(k)?"i4":"f8",3));
  const parts=[{plot:a}],box=P.bounds(parts),range=P.limits(parts);
  for(const mode of ["orthographic","perspective"])for(const opacity of [1,.5]){
    camera.setProjection(mode);
    const render=plot=>P.raster([{plot}],box,camera,154,137,1,range,{opacity,deform:1,edges:true});
    const actual=render(b),expected=render(a);
    assert.ok(actual.hit.includes(2));
    for(const key of ["pixels","hit","layer"])assert.deepEqual(actual[key],expected[key]);
    assert.deepEqual(actual.frames[0].point(2),expected.frames[0].point(2));
  }
});
test("motion restores full resolution, pins and cached vector overlays at rest",t=>{
  sandbox.window={devicePixelRatio:2};
  sandbox.ImageData=class{};
  t.after(()=>{delete sandbox.window;delete sandbox.ImageData;});
  const labels=[],ctx=new Proxy({fillText:label=>labels.push(label),measureText:()=>({width:20})},
    {get:(target,name)=>target[name]||(()=>{})});
  const series=[{plot:data(),region:{id:"plate"}}];
  const view={series,canvas:{clientWidth:168,clientHeight:170,getContext:()=>ctx},box:P.bounds(series),range:P.limits(series)};
  const cfg={arrows:true,density:"auto",vectorScale:42,multiplier:1,pin:{region:"plate",linked:true,index:0}};
  P.draw(view,cam,{...cfg,dragging:true});
  assert.equal(view.frame.w,168);
  assert.equal(view.frame.glyphs,undefined);
  assert.ok(!labels.some(s=>s.startsWith("#")));
  P.draw(view,cam,cfg);
  assert.equal(view.frame.w,336);
  assert.ok(labels.some(s=>s.startsWith("#11")));
  const arrows=view.frame.glyphs.data;
  assert.ok(arrows.length);
  P.draw(view,cam,cfg);
  assert.equal(view.frame.glyphs.data,arrows);
  P.draw(view,cam,{...cfg,multiplier:2});
  assert.notEqual(view.frame.glyphs.data,arrows);
});

test("design-only fields stay available alongside fixed solids without inventing values",()=>{
  const plate={id:"plate",fields:[{id:"T"},{id:"vd"},{id:"xy_jump"},{id:"exclusive"}]};
  const chip={id:"chip",fields:[{id:"T"}]};
  const both=[chip,plate];
  const ids=items=>Array.from(items,r=>r.id);
  assert.deepEqual(ids(D.bodyFields(both,both,false)),["T","vd","xy_jump"]);
  assert.deepEqual(ids(D.bodyFields(both,[chip],false)),["T","vd","xy_jump"]);
  assert.deepEqual(ids(D.patchSelection(both,both,"xy_jump","T")),["plate"]);
  assert.deepEqual(ids(D.patchSelection(both,[plate],"T","xy_jump")),["chip","plate"]);
});
