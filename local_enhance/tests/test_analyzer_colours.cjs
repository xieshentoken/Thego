"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const ctx=vm.createContext({Blob});
for(const f of ["data","sources","plot","colours","view","export"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static/analyzer_"+f+".js"),"utf8"),ctx);
const {C,V,E}=vm.runInContext("({C:AnalyzerColours,V:AnalyzerView,E:AnalyzerExport})",ctx);
function plot(min,max,unit="K"){
  return {stats:{min,max,maxVector:max},unit,points:[[0,0,0],[1,1,1]],values:[min,max]};
}
const row={field:{id:"T"},region:{id:"solid:1",label:"Base"},
  a:plot(320,360),b:plot(330,370),delta:plot(-3,8)};
function views(colours,pair=row,opts={}){
  return V.prepare([pair],"difference",false,{colours,...opts}).views;
}
const scale=(...args)=>Array.from(views(...args),v=>[v.range.low,v.range.high,v.range.palette]);
function setting(palette,low,high,locked=false){
  return {palette,low,high,manual:true,locked};
}
function save(store,cfg){
  store.preview("T","K",{...store.get("T","K"),...cfg});
  store.commit();
}
test("linked fields share the raw range while the zero-centred difference stays independent",()=>{
  const m=C.store();
  assert.deepEqual(scale(m),[[320,370,"spectrum"],[320,370,"spectrum"],[-8,8,"diverging"]]);
  save(m,{a:setting("viridis",325,350,true),delta:setting("bwr",-4,4)});
  assert.deepEqual(scale(m),[[325,350,"viridis"],[325,350,"viridis"],[-4,4,"bwr"]]);
  const [a,b,d]=views(m);
  assert.ok(a.range.above&&a.range.below&&b.range.above&&d.range.above);
  assert.equal(d.range.steps[2],"rgb(255,255,255)");
  assert.deepEqual(row.a.values,[320,360]);
  assert.equal(a.range.vector,370);
});
test("independent auto ranges, preview cancellation and global summaries",()=>{
  const m=C.store();
  save(m,{linked:false,b:{palette:"turbo"}});
  assert.deepEqual(scale(m),[[320,360,"spectrum"],[330,370,"turbo"],[-8,8,"diverging"]]);
  const box={lo:[0,0,0],hi:[1,1,1],maxMotion:0};
  const info=r=>({...r,box});
  const summary=new Map([["solid:1",{a:info(row.a),b:info(row.b),delta:info(row.delta)}],
    ["hidden",{a:info(plot(200,390)),b:info(plot(300,460)),delta:info(plot(-16,4))}]]);
  assert.deepEqual(scale(m,row,{global:true,summary}),[[200,390,"spectrum"],[300,460,"turbo"],[-16,16,"diverging"]]);
  m.preview("T","K",{...m.get("T","K"),linked:true,a:setting("gray",1,3)});
  assert.deepEqual(scale(m)[1],[1,3,"gray"]);
  m.cancel();
  assert.deepEqual(scale(m)[1],[330,370,"turbo"]);
});
test("locked scale survives source changes and URL restoration, isolated across fields and units",()=>{
  const m=C.store(),params=new URLSearchParams();
  save(m,{linked:false,a:setting("coolwarm",320,333,true),b:setting("inferno",2,8)});
  m.write(params,"T");
  const restored=C.store(params.get("colour"));
  restored.automatic();
  assert.deepEqual(scale(restored).slice(0,2),[[320,333,"coolwarm"],[330,370,"inferno"]]);
  assert.equal(restored.get("T_flux","K").a.low,320);
  assert.equal(restored.get("T","°C").a.low,undefined);
  assert.equal(restored.get("other","K").a.low,undefined);
  restored.reset();
  assert.deepEqual(scale(restored),scale(C.store()));
});
test("malformed view links and asymmetric difference limits fall back to safe automatic scales",()=>{
  for(const cfg of [setting("bwr",0,4),setting("bwr",1,1),setting("jet",-4,4),setting("__proto__",-1,1)]){
    const m=C.store(JSON.stringify([["T","K",{a:setting("jet",360,350),delta:cfg}]]));
    assert.deepEqual(scale(m),scale(C.store()));
  }
  assert.deepEqual(scale(C.store("broken")),scale(C.store()));
});
test("a palette-only edit invalidates old pixels and exports the exact stops and clipping",async()=>{
  const m=C.store(),old=views(m);
  old[0].frame={signature:"stale"};
  save(m,{a:setting("viridis",320,370,true),delta:setting("coolwarm",-2,2)});
  const next=V.reconcile(old,views(m));
  assert.equal(next[0].frame,undefined);
  ctx.document={documentElement:{},getElementById:()=>({getBoundingClientRect:()=>({left:0,top:0,width:960,height:400})})};
  ctx.getComputedStyle=()=>({backgroundColor:"white",getPropertyValue:()=>"#111"});
  const visible=next.map((v,i)=>({...v,title:"Cold plate",frame:{},block:{},canvas:{
    toDataURL:()=>"data:image/png;base64,AAAA",getBoundingClientRect:()=>({left:i*320,top:40,width:320,height:300})}}));
  const state={visible,views:next,mode:"difference",pairs:[row],issues:[],field:"T"};
  const meta=E.manifest(state,{},()=>({range:"global"}));
  assert.equal(meta.colourRanges[0].locked,true);
  assert.equal(meta.colourRanges[2].clippedLow,true);
  const svg=await E.image(state,meta).text();
  for(const stop of next.flatMap(v=>v.range.steps))assert.ok(svg.includes('stop-color="'+stop+'"'));
  assert.ok(svg.includes("≤ -2")&&svg.includes("≥ 2"));
});
