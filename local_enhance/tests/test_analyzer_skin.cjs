"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const ctx=vm.createContext({TextDecoder,Uint8Array,Int32Array,Float64Array});
for(const name of ["analyzer_data","analyzer_wire","analyzer_cache"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static",name+".js"),"utf8"),ctx);
const {wire,cache}=vm.runInContext("({wire:AnalyzerWire,cache:AnalyzerCache})",ctx);
const token="a".repeat(64);
function packet(data,arrays){
  const header=Buffer.from(JSON.stringify({data,geometry:token,sizes:arrays.map(a=>a.byteLength),reuse:false}));
  const start=Buffer.alloc(8);
  start.write("TGF1");start.writeUInt32LE(header.length,4);
  const bytes=Buffer.concat([start,...[header,...arrays].flatMap(a=>[
    Buffer.from(a.buffer,a.byteOffset,a.byteLength),Buffer.alloc((8-a.byteLength%8)%8)])]);
  return bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.length);
}
test("surface triangles retain exact sample references and full statistics",()=>{
  const arrays=[],col=(array,shape)=>{
    const column=arrays.push(array)-1;
    return {column,shape,dtype:array instanceof Int32Array?"i4":"f8"};
  };
  const plot={stats:{count:10},ids:col(new Int32Array([6]),[1]),values:col(new Float64Array([Math.PI]),[1]),
    xyz:col(new Float64Array(3),[1,3]),triangles:col(new Int32Array([0,1,2]),[1,3]),
    points:col(new Float64Array(9),[3,3]),samples:col(new Int32Array([0]),[1])};
  const data={a:plot,skin:{count:1,token,overlay:"native"}};
  const r=wire.request({region:"body:test"});
  assert.equal(r.headers["X-Thego-Skin"],"1");
  const out=r.read(packet(data,arrays));
  assert.deepEqual([...out.a.samples[0]],[0,0,0]);
  assert.equal(out.a.stats.count,10);
  assert.equal(out.a.values[0],Math.PI);
  arrays[plot.samples.column][0]=1;
  assert.throws(()=>r.read(packet(data,arrays)),/Invalid/);
  assert.equal(wire.request({plane:[0,0,1,0]}),null);
});
test("direction layers verify token, validity and peak before atomic attachment",async()=>{
  const signal=new AbortController().signal;
  const plot=()=>({stats:{},values:[1,2]});
  const p={request:{},skin:{token,overlay:"axis1"},layerPending:true,a:plot(),b:plot()};
  const extras={e1x:[1,0],e1y:[0,0],e1z:[0,0],sigma1_MPa:[-4,7],axis1_valid:[1,0]};
  const a={peak:12,extras,note:"principal"};
  await assert.rejects(cache.loadAxes(async()=>({token:"changed",layers:{a}}),p,signal),/changed/);
  await assert.rejects(cache.loadAxes(async()=>({token,layers:{a}}),p,signal),/Incomplete/);
  assert.equal(p.a.extras,undefined);
  let calls=0;
  const run=()=>cache.loadAxes(async()=>{calls++;return {token,layers:{a,b:a}};},p,signal);
  await Promise.all([run(),run()]);
  assert.equal(calls,1);
  assert.deepEqual([...p.a.extras.glyph_MPa],[4,0]);
  assert.equal(p.a.stats.maxVector,12);
  assert.equal(p.layerPending,false);
});
