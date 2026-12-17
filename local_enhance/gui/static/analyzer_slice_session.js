/* A slice is a view of a volume. Keep the original data and a bounded set
   of exact planes under the same source/revision/quantity abort signal. */
"use strict";
const AnalyzerSliceSession=(()=>{
  function normalize(plane){
    if(!Array.isArray(plane)||plane.length!==4||!plane.every(Number.isFinite))return null;
    const length=Math.hypot(...plane.slice(0,3));
    if(!Number.isFinite(length)||!length)return null;
    return [...plane.slice(0,3).map(x=>x/length),plane[3]];
  }
  function caption(plane){
    const k=plane.slice(0,3).indexOf(1);
    return (k<0?"Offset":"XYZ"[k])+" = "+AnalyzerData.num(plane[3])+" mm";
  }
  function extent({lo,hi},plane){
    let min=0,max=0;
    for(let i=0;i<3;i++){
      const a=lo[i]*plane[i],b=hi[i]*plane[i];
      min+=Math.min(a,b);max+=Math.max(a,b);
    }
    return [min,max];
  }
  function outside(box,plane){
    const [min,max]=extent(box,plane);
    return plane[3]<min-1e-8||plane[3]>max+1e-8;
  }
  function create(api,context,{limit=6,budget=96<<20}={}){
    const {field}=context;
    // Cuts obtain overlays from their own samples. The volume for context
    // geometry must not request traction without a section normal.
    const cutOnly=field.id.startsWith("slice_")||["shear","traction"].includes(context.overlay)&&!field.vector;
    const volume=AnalyzerCache.create(api,{...context,field:context.volumeField||field,plane:null,
      overlay:cutOnly?"native":context.overlay});
    const history=new Map();
    let current=volume;
    function makeSlice(plane,field){
      const cut=AnalyzerCache.create(api,{...context,field,plane},budget);
      const empty=new Set();
      return {
        get:cut.get,signal:cut.signal,summary:cut.summary,plane,field,
        overview:cut.overview,get bytes(){return cut.bytes;},
        retain(rows){volume.retain(rows);cut.retain(rows);},
        clear(){cut.clear();empty.clear();},
        ready:r=>volume.get(r.id)&&(cut.get(r.id)||empty.has(r.id)),
        async load(r){
          const owner=volume.get(r.id)||await volume.load(r);
          if(current!==this||!owner||!volume.get(r.id))return;
          if(outside(volume.summary.get(r.id).a.box,plane)){empty.add(r.id);return;}
          try{return await cut.load(r);}
          catch(e){
            if(e.message!=="Plane does not cut a nonzero area in this region.")throw e;
            empty.add(r.id);
          }
        },
        park(){cut.retain([]);}
      };
    }
    function at(plane,quantity=field){
      if(current.plane)current.park();
      const id=JSON.stringify([quantity.id,plane]);
      current=plane?(history.get(id)||makeSlice(plane,quantity)):volume;
      history.delete(id);
      if(plane)history.set(id,current);
      while(history.size>limit)history.delete(history.keys().next().value);
      let bytes=0;
      for(const [key,item] of Array.from(history).reverse()){
        if(item!==current)bytes+=item.bytes;
        if(bytes>budget)history.delete(key);
      }
      return current;
    }
    function bounds(rows){
      const boxes=rows.map(r=>volume.summary.get(r.id)?.a?.box).filter(Boolean);
      return boxes.length?AnalyzerView.union(boxes):null;
    }
    function contextViews(views,rows,anchor){
      for(const v of views){
        const parts=v.aggregate?rows:[v.series[0].region];
        const group=parts.map(r=>volume.get(r.id)).filter(Boolean);
        v.context=group.flatMap(p=>{
          const plot=p[v.role]||(v.role==="delta"?p.a:null);
          return plot?[{plot,region:p.region,role:v.role}]:[];
        });
        const boxes=group.flatMap(p=>{
          const row=volume.summary.get(p.region.id);
          return [row.a?.box,row.b?.box].filter(Boolean);
        });
        if(boxes.length)v.box=AnalyzerView.assemblyBox(AnalyzerView.union(boxes),v.aggregate?anchor:null);
      }
    }
    function clear(){
      volume.clear();
      current.clear();
      history.clear();
      if(current.plane)history.set(JSON.stringify([current.field.id,current.plane]),current);
    }
    return {at,bounds,contextViews,clear,volume};
  }
  return {create,normalize,caption,extent,outside};
})();
