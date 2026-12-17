/* Temporary surface for orbit/pan only. Cluster vertices, keeping actual sample IDs.
   The scene, section, static picking buffer and export never receive this mesh. */
"use strict";
const AnalyzerNavigation=(()=>{
  const reduced=new WeakMap();
  function simplify(plot){
    const input=plot.triangles?.packed,points=plot.points?.packed,samples=plot.samples?.packed;
    if(plot.location!=="cell"||plot.displacement||!input||!points||!samples||input.length<600000)return plot;
    if(reduced.has(plot))return reduced.get(plot);
    const {lo,hi}=AnalyzerPlot.bounds([{plot}]),span=Math.max(...hi.map((x,i)=>x-lo[i]));
    if(!span)return plot;
    const scale=112/span,grid=new Map(),remap=new Int32Array(points.length/3).fill(-1);
    const xyz=[],faces=[],ids=[];
    function vertex(index){
      if(remap[index]>=0)return remap[index];
      const i=index*3,x=points[i],y=points[i+1],z=points[i+2];
      const key=Math.round((x-lo[0])*scale)*16384+Math.round((y-lo[1])*scale)*128+Math.round((z-lo[2])*scale);
      let id=grid.get(key);
      if(id===undefined){
        id=grid.size;grid.set(key,id);xyz.push(x,y,z);
      }
      remap[index]=id;
      return id;
    }
    for(let i=0;i<input.length;i+=3){
      const a=vertex(input[i]),b=vertex(input[i+1]);
      if(a===b)continue;
      const c=vertex(input[i+2]);
      if(c===a||c===b)continue;
      faces.push(a,b,c);ids.push(samples[i],samples[i+1],samples[i+2]);
    }
    const rows=a=>AnalyzerData.rows(Int32Array.from(a),3);
    const result=faces.length&&faces.length<input.length*.8?
      {...plot,points:AnalyzerData.rows(Float64Array.from(xyz),3),triangles:rows(faces),samples:rows(ids)}:plot;
    reduced.set(plot,result);
    return result;
  }
  function scene(views,cfg){
    if(cfg.edges||cfg.slice||cfg.opacity!==1||cfg.arrows&&cfg.keepArrows)return views;
    return views.map(view=>{
      const series=view.series.map(part=>({...part,plot:simplify(part.plot)}));
      return {...view,series};
    });
  }
  return {scene};
})();
