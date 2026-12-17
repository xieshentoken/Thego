"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const ctx=vm.createContext({TextDecoder});
for(const key of ["data","plot","navigation","wire"])
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../gui/static/analyzer_"+key+".js"),"utf8"),ctx);
const {D,N,W}=vm.runInContext("({D:AnalyzerData,N:AnalyzerNavigation,W:AnalyzerWire})",ctx);

test("orbit preserves the static mesh and skips transparent, section and live vector views",()=>{
  const rows=values=>D.rows(values,3);
  const faces=new Int32Array(600000);
  faces.set([0,1,2]);
  const plot={location:"cell",points:rows(Float64Array.from([0,0,0,1,0,0,0,1,0])),
    samples:rows(faces),triangles:rows(faces)};
  const views=[{series:[{plot}]}],cfg={opacity:1};
  const nav=N.scene(views,cfg)[0].series[0].plot;
  assert.equal(nav.triangles.length,1);
  assert.deepEqual(Array.from(nav.samples[0]),[0,1,2]);
  assert.equal(plot.triangles.length,200000);
  for(const options of [{edges:true},{slice:{}},{opacity:.5},{arrows:true,keepArrows:true}])
    assert.equal(N.scene(views,{...cfg,...options}),views);
});
test("reject truncated fields, missing geometry and unexpected data",()=>{
  assert.equal(W.request({plane:[0,0,1,0]}),null);
  assert.match(W.request({b:"candidate"}).headers.Accept,/thego\.pair-v1/);
  assert.equal(W.request({b:"candidate",plane:[0,0,1,0]}),null);
  const request=W.request({});
  assert.throws(()=>request.read(new ArrayBuffer(4)),/incomplete/);
  const head=Buffer.from(JSON.stringify({data:{a:{}},sizes:[],geometry:"a".repeat(64),reuse:true}));
  const packet=Buffer.alloc(8+Math.ceil(head.length/8)*8);
  packet.write("TGF1");packet.writeUInt32LE(head.length,4);head.copy(packet,8);
  assert.throws(()=>request.read(packet.buffer),/incomplete/);
});

test("paired fields share exact columns and retain B IDs across geometry reuse",async()=>{
  W.clear();
  const fixed=["xyz","ids","points","triangles","samples"];
  function packet(reuse=false){
    const columns=[];
    function col(values,width=1){
      const i=columns.push(Buffer.from(values.buffer))-1;
      return {column:i,dtype:values instanceof Int32Array?"i4":"f8",shape:width===3?[1,3]:[1]};
    }
    const plot=x=>({values:col(Float64Array.of(x)),stats:{},extras:{e1x:col(Float64Array.of(1))}});
    const a=plot(1),b=plot(3),delta=plot(2);
    if(!reuse)Object.assign(a,{xyz:col(Float64Array.of(1,2,3),3),points:col(Float64Array.of(1,2,3),3),
      ids:col(Int32Array.of(3)),triangles:col(Int32Array.of(0,0,0),3),samples:col(Int32Array.of(0,0,0),3)});
    b.ids=col(Int32Array.of(7));
    const h=Buffer.from(JSON.stringify({data:{a,b,delta},sizes:columns.map(c=>c.length),geometry:"a".repeat(64),
      reuse,shared:{b:fixed.filter(k=>k!=="ids"),delta:fixed}}));
    const head=Buffer.alloc(8);
    head.write("TGF1");head.writeUInt32LE(h.length,4);
    const buf=Buffer.concat([head,...[h,...columns].flatMap(v=>[v,Buffer.alloc((8-v.length%8)%8)])]);
    return buf.buffer.slice(buf.byteOffset,buf.byteOffset+buf.length);
  }
  const req=()=>W.request({b:"B"});
  const full=packet();
  function response(bytes,length){
    const body=new ReadableStream({start(controller){
      for(let i=0;i<bytes.byteLength;i+=7)controller.enqueue(new Uint8Array(bytes.slice(i,i+7)));
      controller.close();
    }});
    return {body,headers:{get:()=>String(length)}};
  }
  await assert.rejects(req().receive(response(full.slice(0,-1),full.byteLength)),/incomplete/);
  const a=await req().receive(response(full,full.byteLength));
  assert.equal(a.b.xyz,a.a.xyz);
  assert.equal(a.b.ids[0],7);
  assert.equal(a.delta.ids[0],3);
  assert.equal(a.delta.extras.e1x[0],1);
  assert.equal(req().read(packet(true)).b.points,a.a.points);
  assert.throws(()=>req().read(full.slice(0,-1)),/incomplete/);
  W.clear();
  assert.throws(()=>req().read(packet(true)),/incomplete/);
});
