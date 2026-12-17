/* Retain one bounded mesh. Large pairs are read column by column so neither
   the response body nor its JSON representation needs a single huge allocation. */
"use strict";
const AnalyzerWire=(()=>{
  const media="application/vnd.thego.field-v1",pairMedia="application/vnd.thego.pair-v1";
  const fixed=["xyz","ids","points","triangles","samples"];
  const padded=n=>Math.ceil(n/8)*8;
  let last=null, epoch=0;
  function clear(){last=null;epoch++;}
  function invalid(){throw Error("Invalid or incomplete binary result.");}
  function headerLength(bytes){
    if(bytes.byteLength!==8)invalid();
    const view=new DataView(bytes.buffer,bytes.byteOffset,8);
    const n=view.getUint32(4,true);
    if(view.getUint32(0)!==0x54474631||!n||n>4*1024*1024)invalid();
    return n;
  }
  function header(bytes,length){
    const head=JSON.parse(new TextDecoder().decode(bytes));
    const {data,geometry,sizes,reuse}=head;
    if((!data?.a&&!data?.layers)||!Array.isArray(sizes)||sizes.length>512||typeof reuse!=="boolean"||
       !/^[0-9a-f]{64}$/.test(geometry))invalid();
    let total=8+padded(bytes.length);
    for(const n of sizes){
      if(!Number.isSafeInteger(n)||n<0||n>512*1024*1024)invalid();
      total+=padded(n);
    }
    if(total!==length)invalid();
    return head;
  }
  function unpack({data,geometry,sizes,reuse,shared={}},columns,previous,version,retainedBytes){
    function read({column,dtype,shape}){
      const Type=dtype==="f8"?Float64Array:dtype==="i4"?Int32Array:dtype==="u1"?Uint8Array:null;
      if(!Type||!Number.isInteger(column)||!Array.isArray(shape)||!(shape.length===1||shape.length===2&&shape[1]===3)
         ||!Number.isSafeInteger(shape[0])||shape[0]<=0)invalid();
      const width=shape[1]||1,n=shape[0]*width,bytes=columns[column];
      if(sizes[column]!==n*Type.BYTES_PER_ELEMENT||bytes?.byteLength!==sizes[column])invalid();
      return AnalyzerData.rows(new Type(bytes.buffer,bytes.byteOffset,n),width);
    }
    if(data.layers){
      if(reuse||!data.layers.a)invalid();
      for(const layer of Object.values(data.layers)){
        if(!Number.isFinite(layer.peak)||layer.peak<0||typeof layer.note!=="string")invalid();
        for(const key of Object.keys(layer.extras))layer.extras[key]=read(layer.extras[key]);
      }
      return {layers:data.layers,token:geometry};
    }
    if(data.skin&&!/^[0-9a-f]{64}$/.test(data.skin.token))invalid();
    for(const role of ["a","b","delta"]){
      const plot=data[role];
      if(!plot)continue;
      for(const name of [...fixed,"values","vectors","displacement"])if(plot[name])plot[name]=read(plot[name]);
      for(const name of Object.keys(plot.extras||{}))plot.extras[name]=read(plot.extras[name]);
      if(data.skin){
        plot.skin=true;
        if(plot.values.length!==data.skin.count)invalid();
        if(plot.samples){
          const owner=plot.samples;
          if(!(owner instanceof Int32Array))invalid();
          const triples=new Int32Array(owner.length*3);
          for(let i=0;i<owner.length;i++){
            if(owner[i]<0||owner[i]>=plot.values.length)invalid();
            triples[i*3]=triples[i*3+1]=triples[i*3+2]=owner[i];
          }
          plot.samples=AnalyzerData.rows(triples,3);
        }
      }
      if(role==="a"&&reuse){
        if(previous?.token!==geometry)invalid();
        Object.assign(plot,previous.parts);
      }
      if(role!=="a"){
        for(const name of shared[role]||[]){
          if(!fixed.includes(name)||plot[name]||!data.a[name])invalid();
          plot[name]=data.a[name];
        }
      }
      if(fixed.some(k=>!plot[k])||plot.displacement&&plot.displacement.length!==plot.points.length)invalid();
    }
    AnalyzerData.decode(data);
    if(!reuse&&epoch===version){
      const parts=Object.fromEntries(fixed.map(k=>[k,data.a[k]]));
      const bytes=retainedBytes||fixed.reduce((n,k)=>n+parts[k].byteLength,0);
      last=bytes<=192*1024*1024?{token:geometry,parts}:null;
    }
    return data;
  }
  function decode(buffer,previous,version){
    if(buffer.byteLength<8)invalid();
    const n=headerLength(new Uint8Array(buffer,0,8));
    if(n>buffer.byteLength-8)invalid();
    const head=header(new Uint8Array(buffer,8,n),buffer.byteLength);
    let offset=8+padded(n);
    const columns=head.sizes.map(size=>{
      const bytes=new Uint8Array(buffer,offset,size);
      offset+=padded(size);
      return bytes;
    });
    return unpack(head,columns,previous,version,buffer.byteLength);
  }
  async function receive(response,previous,version,pair){
    const length=Number(response.headers.get("Content-Length"));
    if(!response.body||!length||(!pair&&length<=192*1024*1024))
      return decode(await response.arrayBuffer(),previous,version);
    const reader=response.body.getReader();
    let chunk,offset=0;
    async function take(n){
      const out=new Uint8Array(n);
      for(let pos=0;pos<n;){
        if(!chunk||offset===chunk.length){
          const next=await reader.read();
          if(next.done)invalid();
          chunk=next.value;offset=0;
        }
        const count=Math.min(chunk.length-offset,n-pos);
        out.set(chunk.subarray(offset,offset+count),pos);
        pos+=count;offset+=count;
      }
      return out;
    }
    try{
      const n=headerLength(await take(8));
      const head=header((await take(padded(n))).subarray(0,n),length);
      const columns=[];
      for(const size of head.sizes)columns.push((await take(padded(size))).subarray(0,size));
      if(offset!==chunk.length||!(await reader.read()).done)invalid();
      return unpack(head,columns,previous,version);
    }finally{
      await reader.cancel().catch(()=>{});
      reader.releaseLock();
    }
  }
  function request(body,layer=false){
    if(body.plane)return null;
    const saved=last,version=epoch,type=layer?"application/vnd.thego.axes-v1":body.b?pairMedia:media;
    const headers={Accept:type+", application/json"};
    if(!layer&&body.region?.startsWith("body:"))headers["X-Thego-Skin"]="1";
    if(!layer&&saved)headers["X-Thego-Geometry"]=saved.token;
    return {headers,media:type,read:buffer=>decode(buffer,saved,version),
      receive:response=>receive(response,saved,version,layer||!!body.b)};
  }
  return {clear,request,media};
})();
