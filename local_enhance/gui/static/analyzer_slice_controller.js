/* UI state survives a change of field, while decoded values never cross
   data sessions. Camera changes here do not modify the physical plane. */
"use strict";
const AnalyzerSliceController=(()=>{
  const $=id=>document.getElementById(id);
  const modes=["2d","3d","context"],vectors=["plane","normal","full"];
  function create({state,camera,box,available,projection,fit,refresh,rebuild,draw,save,tool,footer}){
    let mode="2d",vectorMode="plane",opacity=.15,flipped=false;
    let preview=null,before=null,pick=null;
    function capture(){
      return {orientation:camera.orientation.slice(),zoom:camera.zoom,pan:camera.panOffset.slice(),
        projection:state.projection,anchor:state.anchor,layout:state.layout,page:state.page};
    }
    function restore(pose){
      if(!pose){camera.reset();projection("orthographic");fit();return;}
      camera.orientation=pose.orientation.slice();camera.zoom=pose.zoom;camera.panOffset=pose.pan.slice();
      state.anchor=pose.anchor;state.layout=pose.layout;state.page=pose.page;
      projection(pose.projection);
    }
    function sync(){
      panel.sync({available:available(),plane:state.plane,box:box(),mode,vectorMode,opacity,flipped,
        vectors:!$("vectors").hidden&&!state.tensorOverlay,arrows:$("arrows").checked,picking:!!pick,busy:!$("busy").hidden});
    }
    function face(){
      if(!state.plane)return;
      projection("orthographic");AnalyzerPlot.orientSlice(camera,state.plane.slice(0,3),flipped);
    }
    function apply(input){
      const plane=AnalyzerSliceSession.normalize(input);
      if(input&&!plane)return;
      preview=null;
      if(!plane&&!state.plane){draw();sync();return;}
      if(!state.plane){
        before=capture();
        state.layout="one";state.page=0;
      }
      const prev=state.plane;
      state.plane=plane;
      if(!plane){
        restore(before);before=null;flipped=false;
      }else{
        // Offsets can jump from a tiny chip to a full lid. Keep the
        // orientation and zoom but re-centre a new bare section.
        if(mode!=="context"&&prev&&prev[3]!==plane[3])state.anchor=null;
        if(!prev||prev.slice(0,3).some((x,i)=>x!==plane[i])){
          fit();flipped=false;
          if(mode==="2d")face();
        }
      }
      refresh(plane);
    }
    function setMode(value){
      if(!state.plane||!modes.includes(value))return;
      const was2d=mode==="2d";
      mode=value;fit();
      if(mode==="2d")face();
      else if(was2d){
        camera.reset();projection(before?.projection||"orthographic");flipped=false;
      }
      rebuild();sync();save();
    }
    function onOrbit(){
      if(state.plane&&mode==="2d"){mode="3d";sync();}
    }
    function finishPick(point){
      if(!pick)return false;
      const previous=pick;
      pick=null;tool(previous.tool);
      if(point)apply([...previous.normal,AnalyzerPlot.dot(previous.normal,point)]);
      else if(previous.plane)apply(previous.plane);
      sync();footer();
      return true;
    }
    const panel=AnalyzerSlice.bind({
      apply,mode:setMode,
      preview(value){preview=value;draw();},
      vectorMode(value){
        if(!vectors.includes(value))return;
        vectorMode=value;
        if(value==="full"&&mode==="2d")setMode("3d");
        draw();save();sync();
      },
      opacity(value){opacity=value;draw();save();},
      flip(){
        if(!state.plane)return;
        flipped=!flipped;
        if(mode==="2d")face();
        else camera.orbit(1,0,2);
        draw();sync();save();
      },
      pick(normal){
        if(pick){finishPick();return;}
        preview=null;
        pick={normal,tool:state.tool,plane:state.plane};
        if(state.plane)apply(null);
        tool("probe");sync();footer();draw();
      },
      arrows(value){
        $("arrows").checked=value;
        if(state.field==="T_flux")$("heat-flux").checked=value;
        draw();sync();save();
      }
    });
    function reset(){
      if(pick){const prior=pick;pick=null;tool(prior.tool);}
      preview=null;before=null;mode="2d";vectorMode="plane";opacity=.15;flipped=false;
    }
    function read(params){
      state.plane=AnalyzerSliceSession.normalize(state.plane);
      if(!state.plane)return;
      mode=modes.includes(params.get("slice"))?params.get("slice"):"2d";
      vectorMode=vectors.includes(params.get("vectors"))?params.get("vectors"):"plane";
      const alpha=Number(params.get("background"));
      opacity=params.has("background")&&alpha>=0&&alpha<=1?alpha:.15;
      flipped=params.get("flip")==="1";
    }
    function write(params){
      if(!state.plane)return;
      params.set("plane",JSON.stringify(state.plane));
      params.set("slice",mode);params.set("vectors",vectorMode);
      params.set("background",String(opacity));
      if(flipped)params.set("flip","1");
    }
    function settings(){
      const p=state.plane||preview;
      if(!p)return null;
      return {normal:p.slice(0,3),offset:p[3],box:box(),mode:state.plane?mode:"preview",
        vectorMode:state.plane&&!state.tensorOverlay?vectorMode:"full",opacity,flipped,preview};
    }
    function forgetDraft(){preview=null;}
    function fullVector(){
      vectorMode="full";
      if(mode==="2d"){
        mode="3d";camera.reset();projection(before?.projection||"orthographic");
      }
    }
    return {sync,fullVector,forgetPose:()=>{before=null;},off:()=>apply(null),reset,read,write,settings,onOrbit,finishPick,face,forgetDraft,
      get context(){return mode==="context"&&!!state.plane;},
      get flat(){return mode==="2d"&&!!state.plane;},get picking(){return !!pick;}};
  }
  return {create};
})();
