"use strict";
const AnalyzerView = (() => {
  const {el,options}=AnalyzerSources;
  const {num,vector,key}=AnalyzerData;
  const $=id=>document.getElementById(id);
  const iterable=value=>value!==null&&typeof value==="object";
  function list(rows){
    const dl=el("dl","ra-dl");
    for(const [name,value] of rows){
      const dd=el("dd");
      if(value instanceof HTMLElement)dd.append(value);
      else if(iterable(value))dd.textContent=JSON.stringify(value);
      else dd.textContent=value??"Unknown";
      dl.append(el("dt","",name),dd);
    }
    return dl;
  }
  function disclosures(label,obj){
    const root=el("details");
    root.append(el("summary","",label),el("pre","",JSON.stringify(obj,null,2)));
    return root;
  }
  function ports(role,source){
    const saved=AnalyzerData.ports(source.metrics);
    if(saved.inlet.length*saved.outlet.length<=1)return null;
    const controls=el("div","ra-stack"), output=el("output","caption");
    const inputs={};
    function compute(){
      const pair=AnalyzerData.pressure(source.metrics,inputs.inlet.value,inputs.outlet.value);
      output.textContent=pair?"Area-weighted pressure drop · "+num(pair.pressure_drop_Pa)+" Pa":"Select both ports.";
      if(pair)controls.dataset.pressure=JSON.stringify(pair);
      else delete controls.dataset.pressure;
    }
    controls.dataset.role=role;
    controls.append(el("strong","","Pressure drop"));
    for(const port of ["inlet","outlet"]){
      const label=el("label","ra-label",port==="inlet"?"Inlet":"Outlet");
      const sel=el("select","select");
      const choices=saved[port].map(k=>[k,k]);
      const chosen=choices.length===1?choices[0][0]:"";
      if(!chosen)choices.unshift(["","Select "+port]);
      options(sel,choices,chosen);
      sel.onchange=compute;
      label.append(sel);controls.append(label);inputs[port]=sel;
    }
    controls.append(output);compute();
    return controls;
  }
  function record(role,source){
    const root=el("article","ra-source-data");
    root.append(el("strong","",key(role)+" · "+AnalyzerSources.title(source)),list([
      ["Project",source.project],["Case",source.case],["Stage",source.stage],
      ["Version",source.version||"Unknown"],["Step",source.step],["ID",source.id],
    ]),el("div","caption",AnalyzerSources.detail(source)));
    for(const note of source.warnings||[])root.append(el("p","ra-note",note));
    const picker=ports(role,source);
    if(picker)root.append(picker);
    if(source.metrics)root.append(list(Object.entries(source.metrics).filter(([,v])=>!iterable(v)).map(([k,v])=>[k.replaceAll("_"," "),v])));
    const {regions,...snapshot}=source;
    root.append(disclosures("Conditions",source.conditions),disclosures("Source details",snapshot));
    return root;
  }
  function compatibility(pair){
    if(!pair)return;
    const {match,mapping,conditions,reason,warnings,delta}=pair;
    const rows=[["Geometry",match],["B − A",delta?"Available":"Unavailable"],["Mapping",mapping||"Unavailable"]];
    const root=$("match-detail");
    root.replaceChildren(list(rows));
    for(const msg of [reason,...(warnings||[]),...(conditions||[])].filter(Boolean))root.append(el("p","ra-note",msg));
    if(delta)root.append(list([["max(B) − max(A)",num(pair.b.stats.max-pair.a.stats.max)],["max(B − A)",num(delta.stats.max)]]));
  }
  function inspect(item,pin,setPin){
    const expanded=new Set(Array.from($("statistics").querySelectorAll("details[open]"),d=>d.className));
    $("statistics").replaceChildren();$("plot-meta").replaceChildren();
    $("readout").replaceChildren();
    $("unpin").hidden=!pin;
    $("coordinates").hidden=$("number-probe").hidden=!item;
    $("sample-message").hidden=true;
    if(!item){$("readout").textContent="Choose a field.";return;}
    const {region,role,plot,pair,field,request}=item;
    const {stats,location,unit,note}=plot;
    const rows=[["Quantity",AnalyzerData.label({...field,unit})],["Location",location]];
    if(region.source)rows.push(["Source",region.source]);
    if(region.material)rows.push(["Material",region.material]);
    if(region.area_mm2!=null)rows.push(["Area · mm²",num(region.area_mm2)]);
    if(request.plane)rows.push(["Section n",vector(request.plane.slice(0,3))],["Offset · mm",num(plot.offset??request.plane[3])]);
    if(region.sides?.length>1)rows.push(["Viewed from",region.sides[request.side]]);
    if(region.normal)rows.push(["Normal",vector(region.normal.map(v=>request.side?-v:v))]);
    if(region.coverage!=null)rows.push(["Eligible",num(region.coverage<=1?region.coverage*100:region.coverage)+"%"]);
    $("plot-meta").append(list(rows));
    if(note)$("plot-meta").append(el("p","caption",note));
    if(region.reason)$("plot-meta").append(el("p","ra-note",region.reason));
    const numbers=AnalyzerData.stats(plot);
    for(const [name,k] of [["Min","min"],["Max","max"]]){
      const b=el("button","",num(stats[k]));
      b.title="#"+stats[k+"Id"]+" · "+vector(stats[k+"XYZ"])+" mm";
      b.onclick=()=>setPin(item,plot.skin?{sample:stats[k+"Id"]}:plot.values.indexOf(stats[k]));
      numbers.splice(k==="min"?0:1,0,[name+" · "+unit,b]);
    }
    const extent=el("details","ra-locations");
    extent.open=expanded.has(extent.className);
    extent.append(el("summary","","Extrema · mm"),list([["Min #"+stats.minId,vector(stats.minXYZ)],["Max #"+stats.maxId,vector(stats.maxXYZ)]]));
    const more=el("details","ra-locations ra-stats");
    more.open=expanded.has(more.className);
    more.append(el("summary","","More statistics"),list(numbers.slice(4)));
    $("statistics").append(list(numbers.slice(0,4)),more,extent);
    if(!pin||pin.region!==region.id||(!pin.linked&&pin.role!==role)){
      $("readout").textContent="Click a surface with the Probe tool.";return;
    }
    $("sample").value=String(pin.detail?.[role].ids[0]??plot.ids[pin.index]);
    const roles=pin.linked?["a","b","delta"]:[pin.role];
    for(const r of roles){
      const part=pair[r];
      if(!part)continue;
      const block=el("div","ra-source-data");
      const [id,xyz,value,...components]=AnalyzerData.probe(pin.detail?.[r]||part,pin.detail?0:pin.index,r,request.plane);
      block.append(el("strong","",key(r)+" · "+region.label),list([value,id,xyz]));
      if(components.length){
        const detail=el("details","ra-components");
        detail.open=roles.length===1;
        detail.append(el("summary","","Components"),list(components));
        block.append(detail);
      }
      $("readout").append(block);
    }
  }
  function pane(view,tool,edit){
    const {role,series,range}=view, plot=series[0].plot;
    const title=(series.length>1?series.length+" visible":series[0].region.label)+" · "+AnalyzerData.label({...series[0].field,unit:plot.unit});
    if(!view.block){
      const block=el("article","ra-pane"), head=el("header"), stage=el("div","ra-stage");
      head.append(el("span","ra-key",key(role)),el("span"));
      const canvas=el("canvas");
      canvas.tabIndex=0;
      const tip=el("div","ra-probe-tip");
      tip.setAttribute("aria-hidden","true");
      tip.append(el("span"),el("strong"));
      stage.append(canvas,tip);
      const legend=el("button","ra-legend"),ramp=el("span","ra-ramp"),labels=el("span","ra-range");
      legend.type="button";
      legend.setAttribute("aria-haspopup","dialog");
      legend.setAttribute("aria-controls","colour-editor");
      labels.append(el("span"),el("span"),el("span"));
      legend.append(ramp,labels);
      block.append(head,stage,legend);
      Object.assign(view,{block,canvas,tip,head,ramp,labels});
    }
    const {head,canvas,tip,ramp,labels}=view;
    view.title=title;
    head.lastChild.textContent=title;
    head.title=key(role)+" · "+title;
    canvas.dataset.tool=tool;
    canvas.setAttribute("aria-label",head.title);
    tip.hidden=true;
    ramp.style.background="linear-gradient(to right,"+range.steps.join(",")+")";
    const legend=ramp.parentElement;
    legend.onclick=()=>edit(view,legend);
    const flags=[range.locked?"Locked":range.manual?"Manual":"",range.linked===false?"Independent":""].filter(Boolean);
    legend.title=["Edit colour scale",key(role),range.palette,...flags].join(" · ");
    legend.setAttribute("aria-label",legend.title+" · "+num(range.low)+" to "+num(range.high)+" "+plot.unit);
    legend.dataset.locked=String(!!range.locked);
    legend.dataset.independent=String(range.linked===false);
    legend.dataset.manual=String(!!range.manual);
    labels.firstChild.textContent=(range.below?"≤ ":"")+num(range.low);
    labels.children[1].textContent=(role==="delta"?"B − A · ":range.linked===false?"Split · ":"")+plot.unit;
    labels.lastChild.textContent=(range.above?"≥ ":"")+num(range.high);
    return view;
  }
  function union(boxes){
    const lo=[Infinity,Infinity,Infinity],hi=[-Infinity,-Infinity,-Infinity];
    let maxMotion=0;
    for(const box of boxes){
      for(let i=0;i<3;i++){
        lo[i]=Math.min(lo[i],box.lo[i]);hi[i]=Math.max(hi[i],box.hi[i]);
      }
      maxMotion=Math.max(maxMotion,box.maxMotion||0);
    }
    return {lo,hi,maxMotion,center:lo.map((v,i)=>(v+hi[i])/2),radius:AnalyzerPlot.dist(lo,hi)/2||1};
  }
  // The framing radius controls image scale. The eye must also clear the
  // farthest corner relative to the orbit centre for every orientation.
  // Never move the eye closer when hiding parts. A fresh Fit drops the anchor.
  function assemblyBox(visible,anchor){
    if(!anchor)return {...visible,eyeRadius:visible.radius};
    const {center,radius}=anchor;
    const reach=Math.hypot(...center.map((x,i)=>Math.max(Math.abs(visible.lo[i]-x),Math.abs(visible.hi[i]-x))));
    const previous=Math.max(radius,anchor.eyeRadius||0);
    // Subtracting the centre from endpoints can introduce roundoff relative
    // to half the original diagonal, especially for translated CAD models.
    const tolerance=8*Number.EPSILON*Math.max(previous,...center.map(Math.abs));
    const eyeRadius=reach>previous+tolerance?reach:previous;
    return {...visible,center,radius,eyeRadius,maxMotion:Math.max(anchor.maxMotion||0,visible.maxMotion)};
  }
  function prepare(pairs,mode,aggregate,{summary,global,anchor,colours}={}){
    const roles=mode==="single"?["a"]:mode==="compare"?["a","b"]:["a","b","delta"];
    const parts=[];
    for(const pair of pairs)for(const role of roles){
      if(pair[role])parts.push({role,plot:pair[role],pair,region:pair.region,field:pair.field,request:pair.request});
    }
    if(mode!=="single"&&pairs.some(p=>!p.b||!p.delta))aggregate=false;
    const views=[];
    if(!parts.length)return {views,parts};
    // Only small numerical summaries survive eviction. Never scan the mesh again on a toggle.
    const ranges=global&&summary?.size?Array.from(summary.values()).flatMap(row=>
      roles.filter(role=>row[role]).map(role=>({role,plot:row[role]}))):parts;
    const raw=ranges.filter(p=>p.role!=="delta");
    const difference=ranges.filter(p=>p.role==="delta");
    const sameUnit=new Set(raw.map(p=>p.plot.unit)).size===1;
    const shared=AnalyzerPlot.limits(raw,["normal","slice_normal"].includes(parts[0].field.id));
    const change=difference.length?AnalyzerPlot.limits(difference,true):null;
    // Keep the temperature colour range global if requested, but calibrate
    // q on selected bodies so a hidden chip cannot mask the cold plate.
    if(parts[0].field.id==="T_flux"){
      shared.vector=Math.max(0,...parts.filter(p=>p.role!=="delta").map(p=>p.plot.stats.maxVector));
      if(change)change.vector=Math.max(0,...parts.filter(p=>p.role==="delta").map(p=>p.plot.stats.maxVector));
    }
    const scales=new Map();
    function scale(role,series){
      const unit=series[0].plot.unit;
      const id=JSON.stringify([role,unit]);
      if(scales.has(id))return scales.get(id);
      const delta=role==="delta",field=parts[0].field.id;
      const linked=sameUnit&&colours?.linked(field,unit)!==false;
      const inputs=(delta?difference:raw).filter(p=>p.plot.unit===unit&&(linked||p.role===role));
      let base=delta?change:shared;
      if(!delta&&!linked){
        base=AnalyzerPlot.limits(inputs,["normal","slice_normal"].includes(field));
        if(sameUnit)base.vector=shared.vector;
      }
      const result=colours?colours.resolve({field,role,unit,base,inputs,sameUnit}):base;
      scales.set(id,result);
      return result;
    }
    for(const group of aggregate?[pairs]:pairs.map(p=>[p])){
      const all=parts.filter(p=>group.includes(p.pair));
      if(!all.length)continue;
      const visible=summary?union(all.map(p=>summary.get(p.region.id)[p.role].box)):AnalyzerPlot.bounds(all);
      const box=aggregate?assemblyBox(visible,anchor):visible;
      for(const role of roles){
        const series=all.filter(p=>p.role===role);
        const identity=JSON.stringify([role,aggregate?null:group[0].region.id]);
        if(series.length)views.push({identity,aggregate,role,series,box,context:[],range:scale(role,series)});
      }
    }
    return {views,parts};
  }
  // Event listeners close over the retained view. A stale hit buffer must never
  // address a new series while its animation frame is still queued.
  function reconcile(previous,next){
    const old=new Map(previous.map(v=>[v.identity,v]));
    return next.map(v=>{
      const keep=old.get(v.identity);
      if(!keep)return v;
      if(keep.series.length!==v.series.length||v.series.some((part,i)=>part.plot!==keep.series[i].plot)||
         keep.box.radius!==v.box.radius||keep.box.center.some((x,i)=>x!==v.box.center[i])||
         (keep.frame?.proj?.perspective&&(keep.box.eyeRadius!==v.box.eyeRadius||keep.box.maxMotion!==v.box.maxMotion))||
         keep.range.low!==v.range.low||keep.range.high!==v.range.high||keep.range.palette!==v.range.palette)delete keep.frame;
      return Object.assign(keep,v);
    });
  }
  function controls(view,controller){
    const {canvas,block,tip}=view, {camera,draw,getTool,select,save,clearPin}=controller;
    let drag;
    function pick(e,preview=false){
      if(!view.frame||controller.hidden?.())return null;
      if(preview&&view.frame.moving)return null;
      if(!preview)controller.finishMotion?.();
      const r=canvas.getBoundingClientRect(), x=e.clientX-r.left, y=e.clientY-r.top;
      const hit=AnalyzerPlot.probe(view.frame,x,y);
      if(preview&&tip){
        tip.hidden=!hit;
        if(hit){
          const {plot,region,role}=view.series[hit.piece], i=hit.index;
          tip.firstChild.textContent=key(role)+" · "+region.label;
          tip.lastChild.textContent="#"+plot.ids[i]+" · "+num(plot.values[i])+" "+plot.unit;
          if(plot.vectorUnit==="W/m²")tip.lastChild.textContent+=" · "+num(Math.hypot(...plot.vectors[i]))+" W/m²";
          const place=(pos,limit,size)=>Math.max(4,pos+size+20<=limit?pos+14:pos-14-size)+"px";
          tip.style.left=place(x,r.width,tip.offsetWidth);
          tip.style.top=place(y,r.height,tip.offsetHeight);
        }
      }
      return hit;
    }
    function hideTip(){if(tip)tip.hidden=true;}
    function zoom(amount){
      hideTip();
      camera.zoom=Math.min(80,Math.max(.1,camera.zoom*Math.exp(amount)));
      draw(true);save();
    }
    canvas.addEventListener("wheel",event=>{
      event.preventDefault(); zoom(-Math.sign(event.deltaY)*Math.min(.2,Math.abs(event.deltaY)*.002));
    },{passive:false});
    block.querySelector("header").onclick=()=>select(view.series[0]);
    canvas.onpointerdown=e=>{
      if(drag||e.button>1)return;
      hideTip();
      canvas.setPointerCapture(e.pointerId);
      const tool=getTool(), temporaryPan=e.button===1||e.shiftKey;
      drag={x:e.clientX,y:e.clientY,id:e.pointerId,moved:false,tool,temporaryPan,pan:temporaryPan||tool==="pan"};
    };
    canvas.onpointerleave=hideTip;
    canvas.onpointermove=e=>{
      if(!drag){
        if(getTool()==="probe"&&e.pointerType!=="touch")pick(e,true);
        return;
      }
      if(drag.id!==e.pointerId)return;
      if(drag.tool==="probe"&&!drag.pan){pick(e,true);return;}
      const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
      if(!drag.moved&&Math.hypot(dx,dy)<3)return;
      drag.moved=true; drag.x=e.clientX;drag.y=e.clientY;
      if(drag.pan)camera.pan(dx,dy);
      else {controller.onOrbit?.();camera.orbit(dx,dy,Math.max(canvas.clientWidth,canvas.clientHeight),e.altKey);}
      draw(true);
    };
    canvas.onlostpointercapture=canvas.onpointercancel=e=>{
      if(drag&&drag.id===e.pointerId){drag=null;hideTip();draw();save();}
    };
    canvas.onpointerup=e=>{
      if(!drag||drag.id!==e.pointerId)return;
      hideTip();
      if(!drag.moved&&!drag.temporaryPan&&view.frame&&drag.tool===getTool()&&!controller.hidden?.()){
        const hit=pick(e);
        if(hit)select(view.series[hit.piece],drag.tool==="probe"?hit.index:undefined);
        else if(drag.tool==="probe")clearPin();
      }
      drag=null;draw();save();
    };
    canvas.onkeydown=e=>{
      if(e.key==="Escape"&&getTool()==="probe"){hideTip();clearPin();}
      else if(e.key==="+"||e.key==="=")zoom(.12);
      else if(e.key==="-")zoom(-.12);
      else if(e.key==="Enter")select(view.series[0]);
      else {
        const step={ArrowLeft:[-12,0],ArrowRight:[12,0],ArrowUp:[0,-12],ArrowDown:[0,12]}[e.key];
        if(!step)return;
        if(e.shiftKey)camera.pan(...step);else {controller.onOrbit?.();camera.orbit(...step,550);}
        draw();save();
      }
      e.preventDefault();
    };
  }
  return {prepare,reconcile,pane,controls,record,inspect,compatibility,union,assemblyBox};
})();

