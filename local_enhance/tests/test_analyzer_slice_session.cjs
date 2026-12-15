"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const env=vm.createContext({AbortController,atob,AnalyzerSources:{}});
for(const name of ["data","plot","view","cache","slice_session"]){
  const file=path.join(__dirname,"../gui/static/analyzer_"+name+".js");
  vm.runInContext(fs.readFileSync(file,"utf8"),env,{filename:file});
}
const Session=vm.runInContext("AnalyzerSliceSession",env);
const stress={id:"slice_normal"},vmField={id:"vm"};
const r={id:"body:1",fields:[vmField],sliceFields:[stress]};
function create(config={},handler){
  const reads=[];
  const api=async(url,{body})=>{
    assert.equal(url,"/view");
    reads.push(body);
    if(handler)await handler(body);
    const z=body.plane?.[3]??0;
    const value=body.field===stress.id?-1:2;
    return {revision:{a:"r",b:null},a:{xyz:[[0,1,z],[1,2,body.plane?z:5]],values:[value,value],ids:[8,9],
      stats:{min:value,max:value},unit:"MPa"}};
  };
  const session=Session.create(api,{a:{id:"source",revision:"r"},field:stress,volumeField:vmField,signal:new AbortController().signal},config);
  async function cut(z,field=stress){
    const store=session.at([0,0,1,z],field);
    store.retain([r]);
    if(!store.ready(r))await store.load(r);
    return store.get(r.id);
  }
  return {session,reads,cut};
}
test("the same plane under normal stress and von Mises cannot share scalar values",async()=>{
  const {session,reads,cut}=create();
  const first=await cut(2);
  assert.equal(first.a.values[0],-1);
  const volume=session.at(null);
  assert.equal(volume.get(r.id).a.values[0],2);
  assert.equal((await cut(2,vmField)).a.values[0],2);
  assert.equal(first,await cut(2));
  assert.deepEqual(reads.map(v=>v.field),["vm","slice_normal","vm"]);
});
test("recent planes reuse data, eviction fetches only the missing slice and clearing preserves the volume",async()=>{
  const {session,reads,cut}=create({limit:2});
  const first=await cut(1);
  await cut(2);assert.equal(await cut(1),first);await cut(3);
  assert.equal(reads.length,4);
  assert.equal(await cut(1),first);await cut(2);
  assert.equal(reads.length,5);
  session.clear();await cut(1);
  assert.equal(reads.length,6);
  assert.equal(reads.filter(v=>!v.plane).length,1);
  assert.equal(await cut(7),undefined);assert.equal(reads.length,6);
});
test("valid gaps are cached independently of failures and stale responses",async()=>{
  const {cut,reads}=create({},q=>{
    if(q.plane?.[3]===2)throw Error("Plane does not cut a nonzero area in this region.");
    if(q.plane?.[3]===3)throw Error("Invalid field");
  });
  assert.equal(await cut(2),undefined);assert.equal(await cut(2),undefined);assert.equal(reads.length,2);
  await assert.rejects(cut(3),/Invalid field/);
  assert.equal((await cut(4)).a.values[0],-1);
});
test("a delayed response from a parked plane cannot overwrite the latest section",async()=>{
  let release;
  const {session,cut}=create({},q=>q.plane?.[3]===1?new Promise(ok=>{release=ok;}):undefined);
  await cut(2);
  const delayed=cut(1);const current=await cut(3);
  release();await assert.rejects(delayed,{name:"AbortError"});
  assert.equal((await cut(3)),current);
  assert.equal(session.volume.get(r.id).a.xyz[0][2],0);
});
