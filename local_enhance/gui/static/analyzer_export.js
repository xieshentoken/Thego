/* Export the same projected field layer as the interactive depth buffer.
   SVG text, legend and provenance remain selectable. */
"use strict";
const AnalyzerExport=(()=>{
  const $=id=>document.getElementById(id);
  const {api,alert,title}=AnalyzerSources;
  const {num,key}=AnalyzerData;
  function fileName(state,pack,save,extension){
    const roles=pack?[pack]:state.mode==="single"?["a"]:["a","b"];
    const clean=s=>Array.from(s.normalize("NFC").replace(/[^\p{L}\p{N}._-]+/gu,"-")).slice(0,16).join("");
    const names=roles.filter(role=>state[role]).map(role=>{
      const r=state[role];
      return [clean(r.design||r.stage),r.solver,r.result_kind?clean(r.result_kind.replace("Thermal verification","Verification").replace("Maximum-loading reference","Max reference")):"",r.alias?clean(r.alias):"",r.id.slice(0,8)].filter(Boolean).join("-");
    });
    return ["Thego",names.join("-vs-"),pack?"result":save==="csv"?"samples":state.field].join("-")+"."+extension;
  }
  function download(blob,name){
    const href=URL.createObjectURL(blob),link=document.createElement("a");
    link.href=href;link.download=name;
    document.body.append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(href),30000);
  }
  function manifest(state,camera,display){
    const sources={};
    for(const role of state.mode==="single"?["a"]:["a","b"]){
      if(!state[role])continue;
      const {regions,...record}=state[role];
      sources[role]=record;
    }
    const selections=state.pairs.map(pair=>{
      const {match,conditions,reason,warnings,mapping,region,request,field}=pair;
      const info={match,conditions,reason,warnings,mapping,region,request,field};
      for(const role of ["a","b","delta"])if(pair[role]){
        const {stats,unit,vectorUnit,location,note}=pair[role];info[role]={stats,unit,vectorUnit,location,note};
      }
      return info;
    });
    const settings=display();
    if(state.visible?.some(v=>v.distribution?.root.dataset.status==="loading"))throw Error("Wait for the statistics to finish.");
    if(settings.slice?.preview)throw Error("Apply the slice or dismiss the preview before exporting.");
    return {format:"Thego Results Analyzer",date:new Date().toISOString(),sources,selections,
      mode:state.mode,layout:state.layout,page:state.page,display:settings,warnings:state.issues,
      ...(state.plane?{slice:{plane:state.plane,selected:(state.selected||state.pairs.map(p=>p.region)).map(r=>r.id),
        intersected:state.pairs.map(p=>p.region.id),coordinates:"Undeformed mm",weights:"Section area"}}:{}),
      distributions:(state.visible||[]).map(v=>v.distributionSummary).filter(Boolean),
      vectorMaxima:(state.views||[]).map(v=>({role:v.role,max:v.range.vector,unit:v.series[0].plot.vectorUnit||v.series[0].plot.unit})),
      colourRanges:(state.views||[]).map(({role,range,series})=>({
        role,low:range.low,high:range.high,unit:series[0].plot.unit,palette:range.palette,stops:range.steps,
        locked:!!range.locked,manual:!!range.manual,linked:range.linked,
        clippedLow:!!range.below,clippedHigh:!!range.above
      })),
      view:{frame:state.anchor?{center:state.anchor.center,radius:state.anchor.radius,maxMotion:state.anchor.maxMotion,eyeRadius:state.anchor.eyeRadius}:null,orientation:camera.orientation,pan:camera.panOffset,zoom:camera.zoom,
        projection:camera.orthographic===false?"perspective":"orthographic",opacity:settings.opacity??1},
      geometry:"Reference coordinates in mm. Display deformation does not alter samples.",
      difference:settings.tensor?"B − A scalar. Principal axes and radii use the tensor difference σB − σA.":"B − A. Scalar magnitudes are evaluated before subtraction. Arrows show vector differences.",
      statistics:"Weighted by cell volume, surface area or nodal tributary weights when available. Percentiles use the first cumulative weight reaching the quantile."};
  }
  function image(state,meta){
    const esc=str=>String(str).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
    const root=$("plots").getBoundingClientRect();
    const style=getComputedStyle(document.documentElement);
    const ink=style.getPropertyValue("--ink").trim();
    const background=getComputedStyle(state.visible[0].block).backgroundColor;
    const width=Math.ceil(root.width+32);
    const columns=Math.max(26,Math.floor((width-36)/8));
    const status=Object.entries(meta.sources).map(([k,s])=>key(k)+"   "+title(s)+"   "+s.id.slice(0,8));
    const annotations=[];
    if(meta.display.range){
      const status=meta.display.rangeStatus;
      const scales=meta.colourRanges||[];
      if(!scales.length||scales.some(s=>!s.manual&&!s.locked))
        annotations.push(meta.display.range==="visible"?"Auto range · visible parts":
          "Auto range · global"+(status&&status!=="Complete"?" · "+status:""));
      for(const role of ["a","b","delta"]){
        const s=scales.find(s=>s.role===role);
        if(s&&(s.locked||s.manual||s.linked===false||s.clippedLow||s.clippedHigh)){
          annotations.push([key(role),s.palette,s.manual?"Manual":null,s.locked?"Locked":null,
            s.linked===false?"Independent":null,s.clippedLow||s.clippedHigh?"Outside values clipped":null].filter(Boolean).join(" · "));
        }
      }
    }
    if(meta.view?.projection==="perspective")annotations.push("Perspective · Scale at model centre");
    if(meta.view?.opacity<1)annotations.push("Model opacity · "+Math.round(meta.view.opacity*100)+"%");
    if(state.mode!=="single"){
      for(const s of meta.selections)annotations.push(s.region.label+" · "+s.match+(s.delta?" · B − A available":" · No difference"));
    }
    if(meta.display.arrows&&meta.display.overlayLabel&&meta.display.overlay!=="native")
      annotations.push("Overlay · "+meta.display.overlayLabel+(meta.display.tensor?" · ± axes · tension + / compression −":""));
    if(meta.display.arrows&&meta.display.tensor&&state.mode==="difference")annotations.push(meta.difference);
    if(meta.display.arrows && state.mode==="difference" && state.pairs.some(p=>p.delta?.vectors))
      annotations.push("Arrow scales · A and B share a scale. B − A uses its own scale.");
    if(state.plane){
      annotations.push("Slice · n = "+AnalyzerData.vector(state.plane.slice(0,3))+" · "+num(state.plane[3])+" mm");
      const slice=meta.display.slice;
      if(slice)annotations.push("View · "+slice.mode+(slice.mode==="context"?" · model "+Math.round(slice.opacity*100)+"%":"")+
        (meta.display.arrows&&!meta.display.tensor?" · Vectors · "+({plane:"in-plane",normal:"normal (⊙ out / ⊗ in)",full:"full 3D"})[slice.vectorMode]:""));
    }
    if(meta.display.deform)annotations.push("Deformation ×"+meta.display.deform);
    if(meta.display.extrema)annotations.push("* Hidden sample");
    if(["normal","slice_normal"].includes(state.field))annotations.push("Colour · normal stress. Tension positive.");
    const lines=["Thego  /  Results Analyzer",...status,...annotations,...meta.warnings].flatMap(v=>v.match(new RegExp(".{1,"+columns+"}","gu"))||[]);
    const offset=lines.length*20+12;
    const extra=new Map();
    for(const view of state.visible){
      if(!view.distributionSummary)continue;
      const lines=AnalyzerDistribution.exported(view.distributionSummary);
      const b=view.block.getBoundingClientRect(),c=view.canvas.getBoundingClientRect();
      extra.set(b.top,Math.max(extra.get(b.top)||0, c.bottom+62+lines.length*15-b.bottom));
    }
    const height=Math.ceil(root.height+offset+20+Array.from(extra.values()).reduce((a,b)=>a+b,0));
    const payload=[];
    const text=(x,y,s,anchor="start",bold=false)=>payload.push('<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'" font-weight="'+(bold?600:400)+'">'+esc(s)+'</text>');
    lines.forEach((s,i)=>text(16,22+i*20,s,"start",!i));
    for(const [i,view] of state.visible.entries()){
      const {canvas,range,role,series}=view;
      if(!view.frame)throw Error("Wait for the view to finish drawing.");
      const b=canvas.getBoundingClientRect(),x=b.left-root.left+16,y=b.top-root.top+offset+
        Array.from(extra).reduce((sum,[top,h])=>top<view.block.getBoundingClientRect().top?sum+h:sum,0);
      const w=b.width,h=b.height;
      payload.push('<image x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" href="'+canvas.toDataURL("image/png")+'"/>');
      const caption=key(role)+"   "+view.title;
      const count=Math.floor(w/7.8);
      text(x,y-10,caption.length>count?caption.slice(0,count-1)+"…":caption,"start",true);
      const stops=range.steps.map((s,j)=>'<stop offset="'+j/(range.steps.length-1)+'" stop-color="'+s+'"/>');
      payload.push('<defs><linearGradient id="r'+i+'">'+stops.join("")+'</linearGradient></defs>');
      payload.push('<rect x="'+x+'" y="'+(y+h+6)+'" width="'+w+'" height="8" fill="url(#r'+i+')"/>');
      text(x,y+h+30,(range.below?"≤ ":"")+num(range.low));
      text(x+w/2,y+h+(w<=315?46:30),(role==="delta"?"B − A · ":"")+series[0].plot.unit,"middle");
      text(x+w,y+h+30,(range.above?"≥ ":"")+num(range.high),"end");
      if(view.distributionSummary){
        const rows=AnalyzerDistribution.exported(view.distributionSummary);
        rows.forEach((line,j)=>{
          const size=Math.min(12,w/(.65*line.length));
          payload.push('<text x="'+x+'" y="'+(y+h+63+j*15)+'" font-size="'+size+'">'+esc(line)+'</text>');
        });
      }
    }
    const svg='<svg xmlns="http://www.w3.org/2000/svg" width="'+width+'" height="'+height+'" font-size="12" font-family="monospace" fill="'+esc(ink)+'">'+
      '<metadata>'+esc(JSON.stringify(meta))+'</metadata><rect width="100%" height="100%" fill="'+esc(background)+'"/>'+payload.join("")+'</svg>';
    return new Blob([svg],{type:"image/svg+xml;charset=utf-8"});
  }
  async function png(svg){
    const href=URL.createObjectURL(svg);
    try{
      const img=new Image();
      img.src=href;await img.decode();
      const canvas=document.createElement("canvas");
      canvas.width=img.width*2;canvas.height=img.height*2;
      canvas.getContext("2d").drawImage(img,0,0,canvas.width,canvas.height);
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
      if(!blob)throw Error("Image too large. Try a smaller layout.");
      return blob;
    }finally{URL.revokeObjectURL(href);}
  }
  function bind(state,camera,display){
    const dialog=$("downloads"), output=$("download-message");
    const actions=Array.from(dialog.querySelectorAll("[data-pack],[data-save]"));
    let current;
    function configure(){
      for(const b of actions){
        const {save,pack}=b.dataset;
        b.hidden=pack==="b"&&(state.mode==="single"||!state.b);
        b.disabled=Boolean(current)||(save&&save!=="json"&&!state.focus);
      }
      $("csv-region").textContent=state.focus?"CSV · "+state.focus.region.label:"";
    }
    $("export").onclick=()=>{alert(output,"");configure();dialog.showModal();};
    dialog.addEventListener("close",()=>{current?.abort();current=null;});
    async function run(button){
      if(current)return;
      current=new AbortController();
      const {signal}=current;
      const {save,pack}=button.dataset;
      configure();
      const extension=pack||save==="csv"?"zip":save;
      const name=fileName(state,pack,save,extension);
      alert(output,"Preparing download…");
      try{
        let blob;
        if(pack){
          blob=await api("/package/"+AnalyzerSources.key(state[pack].id),{binary:true,signal});
        }else if(save==="csv"){
          blob=await api("/export",{body:state.focus.request,binary:true,signal});
        }else{
          const meta=manifest(state,camera,display);
          if(save==="json")blob=new Blob([JSON.stringify(meta,null,2)],{type:"application/json"});
          else{
            const svg=image(state,meta);
            blob=save==="png"?await png(svg):svg;
          }
        }
        if(signal.aborted)return;
        download(blob,name);
        alert(output,"Download prepared.");
      }catch(error){if(!signal.aborted)alert(output,error.message,true);}
      finally{if(!signal.aborted){current=null;configure();}}
    }
    for(const button of actions)button.onclick=()=>run(button);
  }
  return {bind,manifest,image,fileName};
})();

