/* This canvas exists only within the loading state. No preview plot enters the viewer. */
"use strict";
const AnalyzerProgress=(()=>{
  const busy=()=>document.getElementById("busy");
  function clear(){
    const node=busy();
    node.querySelector("canvas")?.remove();
    node.querySelector("span").textContent="Loading result…";
    delete node.dataset.preview;delete node.dataset.quantity;
  }
  async function show(id,signal,scope,regions,field,plane,overlay){
    if(plane||regions.length>1||(field&&!["T","speed","p","U"].includes(field))||(scope&&!["solid","fluid"].includes(scope))
      ||(scope==="fluid"&&!regions.length)||(overlay&&!["native","velocity"].includes(overlay)))return;
    const path="/source/"+encodeURIComponent(id)+"/field-preview?field="+(field==="U"?"speed":field||"T")+"&region="+encodeURIComponent(regions[0]||"");
    try{
      const plot=await AnalyzerSources.api(path,{signal});
      if(!plot||signal.aborted)return;
      const node=busy(),canvas=document.createElement("canvas");
      const w=Math.min(1400,node.clientWidth),h=Math.min(900,node.clientHeight-70);
      if(w<50||h<50)return;
      canvas.width=w;canvas.height=h;
      const series=[{plot:{...plot,xyz:plot.points,samples:plot.triangles}}];
      const camera=new Preview3D.Camera(),range=AnalyzerPlot.limits(series);
      camera.orthographic=true;
      const frame=AnalyzerPlot.raster(series,AnalyzerPlot.bounds(series),camera,w,h,1,range,{deform:0});
      canvas.getContext("2d").putImageData(new ImageData(frame.pixels,w,h),0,0);
      const label={T:"Temperature",speed:"Speed",p:"Static pressure"}[plot.field];
      node.dataset.preview=plot.region;
      node.dataset.quantity=plot.field;
      node.prepend(canvas);
      node.querySelector("span").textContent="Preview · "+plot.region.split(":")[1]+" · "+label+" · "+
        range.low.toFixed(1)+"–"+range.high.toFixed(1)+" "+plot.unit+" · Loading full precision…";
    }catch(error){
      if(!signal.aborted)console.warn("Field preview unavailable.",error);
    }
  }
  return {show,clear};
})();
