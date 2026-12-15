/* One store per immutable field context. Active plots belong to the view.
   Only detached plots count toward the eviction budget. Never persist samples. */
"use strict";
const AnalyzerCache=(()=>{
  const roles=["a","b","delta"];
  function size(plot){
    if(!plot)return 0;
    let bytes=1024;
    for(const data of [...Object.values(plot),...Object.values(plot.extras||{})]){
      if(Number.isFinite(data?.byteLength))bytes+=data.byteLength;
      else if(Array.isArray(data))bytes+=data.length*(Array.isArray(data[0])?96:16);
    }
    return bytes;
  }
  class Changed extends Error {
    constructor(){super("Result changed. Select the source again to reload its fields.");}
  }
  function create(api,{a,b,field,side,plane,signal},budget=192<<20){
    const active=new Map(),idle=new Map(),pending=new Map(),summary=new Map();
    let bytes=0;
    const base=region=>({a:a.id,b:b?.id??null,field:field.id,side,region,...(plane?{plane}:{})});
    function verify(response){
      if(!response.revision||response.revision.a!==a.revision||response.revision.b!==(b?.revision??null))
        throw new Changed();
    }
    function evict(id){
      bytes-=idle.get(id).bytes;
      idle.delete(id);
    }
    function clear(){
      idle.clear();bytes=0;
    }
    function retain(regions){
      const ids=new Set(regions.map(r=>r.id));
      for(const [id,job] of pending)if(!ids.has(id)){job.controller.abort();pending.delete(id);}
      for(const id of ids)if(idle.has(id)){
        active.set(id,idle.get(id).pair);evict(id);
      }
      for(const [id,pair] of active)if(!ids.has(id)){
        active.delete(id);
        const weight=roles.reduce((n,role)=>n+size(pair[role]),0);
        if(weight>budget)continue;
        idle.set(id,{pair,bytes:weight});bytes+=weight;
        while(bytes>budget)evict(idle.keys().next().value);
      }
    }
    function load(region){
      const id=region.id;
      if(active.has(id))return Promise.resolve(active.get(id));
      if(pending.has(id))return pending.get(id).promise;
      const request=base(id),controller=new AbortController();
      const cancel=()=>controller.abort();
      signal.addEventListener("abort",cancel,{once:true});
      const promise=api("/view",{body:request,signal:controller.signal}).then(data=>{
        controller.signal.throwIfAborted();signal.throwIfAborted();
        verify(data);
        const pair={...AnalyzerData.decode(data),region,field,request};
        if(!pair.a)throw Error("Missing reference field.");
        const offset=pair.offset??pair.a.offset;
        if(plane&&plane[3]===null){
          if(!Number.isFinite(offset))throw Error("Missing section offset.");
          plane=request.plane=[...plane.slice(0,3),offset];
        }
        const entry={region:id};
        for(const role of roles)if(pair[role]){
          const plot=pair[role],box=AnalyzerPlot.bounds([{plot}]);
          entry[role]={unit:plot.unit,stats:plot.stats,box};
        }
        summary.set(id,entry);
        active.set(id,pair);
        return pair;
      }).finally(()=>{
        signal.removeEventListener("abort",cancel);
        if(pending.get(id)?.controller===controller)pending.delete(id);
      });
      pending.set(id,{controller,promise});
      return promise;
    }
    async function overview(regions){
      const remaining=regions.filter(r=>AnalyzerData.has(r,field.id)&&!summary.has(r.id)).map(r=>r.id);
      const issues=[];
      while(remaining.length){
        signal.throwIfAborted();
        const ids=remaining.splice(0,8).filter(id=>!summary.has(id));
        if(!ids.length)continue;
        const data=await api("/overview",{body:{...base(ids[0]),regions:ids},signal});
        signal.throwIfAborted();
        verify(data);
        if(!Array.isArray(data.regions)||!Array.isArray(data.issues))throw Error("Missing range summary.");
        for(const row of data.regions){
          if(!ids.includes(row.region)||!row.a)throw Error("Unexpected range summary.");
          for(const role of roles)if(row[role]){
            const {stats,box,unit}=row[role];
            if(!unit||!Number.isFinite(stats?.min)||!Number.isFinite(stats?.max)||stats.min>stats.max||
               !Number.isFinite(stats.maxVector)||stats.maxVector<0||!Number.isFinite(box?.maxMotion)||
               ![box.lo,box.hi].every(v=>v?.length===3&&v.every(Number.isFinite)))throw Error("Invalid field range.");
          }
          if(!summary.has(row.region))summary.set(row.region,row);
        }
        issues.push(...data.issues);
      }
      return issues;
    }
    return {load,retain,overview,summary,clear,get:id=>active.get(id),get bytes(){return bytes;},
      get plane(){return plane;},get signal(){return signal;}};
  }
  return {create,Changed};
})();
