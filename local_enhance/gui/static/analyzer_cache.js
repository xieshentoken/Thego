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
  // Attach an entire layer atomically. Full-volume extrema come from the service.
  function attach(pair,data){
    if(pair.skin.token!==data.token)throw new Changed();
    const all=pair.skin.overlay==="ellipsoid", axes=all?[1,2,3]:[pair.skin.overlay==="axis1"?1:3];
    const pending=[];
    for(const role of roles)if(pair[role]){
      const plot=pair[role],layer=data.layers[role],n=plot.values.length,e=layer?.extras;
      const names=all?["Sxx","Syy","Szz","Sxy","Syz","Sxz"]:[];
      for(const j of axes)names.push("sigma"+j+"_MPa","axis"+j+"_valid",...["x","y","z"].map(c=>"e"+j+c));
      if(names.some(k=>e?.[k]?.length!==n))throw Error("Incomplete principal stress data.");
      const glyph=new Float64Array(n);
      for(const j of axes){
        const valid=e["axis"+j+"_valid"],sigma=e["sigma"+j+"_MPa"];
        for(let i=0;i<n;i++)if(all||valid[i])glyph[i]=Math.max(glyph[i],Math.abs(sigma[i]));
      }
      pending.push({plot,layer,extras:{...e,glyph_MPa:glyph}});
    }
    for(const {plot,layer,extras} of pending){
      plot.extras=extras;plot.stats.maxVector=layer.peak;plot.note=layer.note;
    }
    pair.layerPending=false;
  }
  function loadAxes(api,pair,signal){
    if(!pair.layerPending)return Promise.resolve();
    if(!pair.loadingAxes){
      const body={selection:pair.request,token:pair.skin.token};
      pair.loadingAxes=api("/axes",{body,signal}).then(data=>{
        signal.throwIfAborted();
        attach(pair,data);
      }).finally(()=>{delete pair.loadingAxes;});
    }
    return pair.loadingAxes;
  }
  function create(api,{a,b,field,side,plane,signal,overlay},budget=192<<20){
    const active=new Map(),idle=new Map(),pending=new Map(),summary=new Map();
    let bytes=0;
    const base=region=>({a:a.id,b:b?.id??null,field:field.id,side,region,...(overlay&&overlay!=="native"?{overlay}:{}),...(plane?{plane}:{})});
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
        if(pair.skin){
          if(pair.skin.overlay!==(request.overlay||"native"))throw new Changed();
          pair.layerPending=pair.skin.overlay!=="native";
        }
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
        const ids=remaining.splice(0,field.id==="T"&&!plane&&!b?16:8).filter(id=>!summary.has(id));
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
  return {create,Changed,loadAxes};
})();
