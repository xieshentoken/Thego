"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const context=vm.createContext({AbortController,atob,AnalyzerSources:{}});
for(const f of ["data","plot","view","cache"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static/analyzer_"+f+".js"),"utf8"),context);
const [Cache,View]=vm.runInContext("[AnalyzerCache,AnalyzerView]",context);
const field={id:"T"},a={id:"source",revision:"stamp"},revision={a:a.revision,b:null};
const regions=Array.from({length:7},(_,i)=>({id:"solid:"+i,fields:[field]}));
function response(id){
  const k=Number(id.split(":")[1]),n=2+k;
  return {revision,a:{xyz:[[0,0,0],[n,n,n]],values:[k,n],ids:[0,1],unit:"K",stats:{min:k,max:n}}};
}
function store(api,budget,config={}){
  return Cache.create(api,{a,field,side:0,signal:new AbortController().signal,...config},budget);
}
test("seven parts to six to seven has no field reads, same canvas and a stable global frame",async()=>{
  let count=0;
  const data=store(async(path,{body})=>{count++;assert.equal(path,"/view");return response(body.region);});
  const selected=async list=>{
    data.retain(list);
    return Promise.all(list.map(r=>data.load(r)));
  };
  const original=await selected(regions);
  const first=View.prepare(original,"single",true,{summary:data.summary,global:true}).views[0];
  const canvas={},layers={};Object.assign(first,{canvas,layers,frame:{hit:[1]}});
  const subset=await selected(regions.slice(0,6));
  const visible=View.prepare(subset,"single",true,{summary:data.summary}).views[0];
  const next=View.prepare(subset,"single",true,{summary:data.summary,global:true,anchor:first.box});
  const kept=View.reconcile([first],next.views)[0];
  assert.equal(kept.canvas,canvas);assert.equal(kept.layers,layers);assert.equal(kept.frame,undefined);
  assert.equal(kept.range.high,8);assert.equal(visible.range.high,7);
  assert.equal(kept.box.radius,4*Math.sqrt(3));assert.ok(visible.box.radius<kept.box.radius);
  assert.equal((await selected(regions))[6].a,original[6].a);assert.equal(count,7);
  data.retain([]);assert.ok(data.bytes>0);data.clear();assert.equal(data.bytes,0);
  await selected([regions[0]]);assert.equal(count,8);
});
test("detached budget evicts the oldest mesh, never an active field",async()=>{
  let count=0;
  const data=store(async(_,{body})=>{count++;return response(body.region);},1400);
  await Promise.all(regions.slice(0,3).map(r=>data.load(r)));
  data.retain([regions[2]]);assert.ok(data.bytes<=1400);
  data.retain(regions.slice(0,3));assert.ok(data.get(regions[1].id)&&data.get(regions[2].id));
  assert.equal(data.get(regions[0].id),undefined);
  await data.load(regions[0]);assert.equal(count,4);
});
test("rapid check/uncheck shares pending work, ignores stale completion and rejects a changed source",async()=>{
  let finish;
  const data=store(()=>new Promise(ok=>finish=ok));
  const job=data.load(regions[0]);assert.equal(job,data.load(regions[0]));
  data.retain([]);finish(response(regions[0].id));
  await assert.rejects(job,{name:"AbortError"});
  assert.equal(data.summary.size,0);assert.equal(data.get(regions[0].id),undefined);
  const stale=store(async()=>({...response(regions[0].id),revision:{a:"changed",b:null}}));
  await assert.rejects(stale.load(regions[0]),Cache.Changed);
  assert.equal(stale.summary.size,0);
});
test("global range requests only missing summaries at the resolved section offset",async()=>{
  const calls=[];
  const data=store(async(url,{body})=>{
    calls.push(url);
    if(url==="/view")return {...response(body.region),offset:4.25};
    assert.equal(body.plane[3],4.25);assert.deepEqual(Array.from(body.regions),["solid:1"]);
    return {revision,issues:[],regions:[{region:"solid:1",a:{unit:"K",stats:{min:0,max:40,maxVector:0},
      box:{lo:[0,0,0],hi:[4,4,4],maxMotion:0}}}]};
  },undefined,{plane:[0,0,1,null]});
  const part=await data.load(regions[0]);
  await data.overview(regions.slice(0,2));await data.overview(regions.slice(0,2));
  assert.deepEqual(calls,["/view","/overview"]);
  assert.equal(part.request.plane[3],4.25);assert.equal(data.get("solid:1"),undefined);
  assert.equal(View.prepare([part],"single",true,{global:true,summary:data.summary}).views[0].range.high,40);
});
