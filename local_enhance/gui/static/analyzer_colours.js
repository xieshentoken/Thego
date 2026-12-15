/* Display preferences belong to a quantity and its unit, never to a mesh or a
   solver record. The draft is previewed on the existing plots until Apply. */
"use strict";
const AnalyzerColours=(()=>{
  const palettes={auto:"Automatic",spectrum:"Spectrum",viridis:"Viridis",turbo:"Turbo",
    inferno:"Inferno",jet:"Jet",gray:"Grayscale",diverging:"Blue–orange",
    coolwarm:"Coolwarm",bwr:"Blue–white–red"};
  const diverging=new Set(["auto","diverging","coolwarm","bwr"]);
  const quantity=field=>field==="T_flux"?"T":field;
  const identity=(field,unit)=>JSON.stringify([quantity(field),unit]);
  const defaults=()=>({palette:"auto",manual:false,locked:false});
  const initial=()=>({linked:true,a:defaults(),b:defaults(),delta:defaults()});
  const valid=(lo,hi)=>Number.isFinite(lo)&&Number.isFinite(hi)&&lo<hi&&
    Number.isFinite(hi-lo)&&Number.isFinite(1023/(hi-lo));

  function settings(value,delta){
    if(!value||typeof value.palette!=="string"||!Object.hasOwn(palettes,value.palette)||
       (delta&&!diverging.has(value.palette)))return defaults();
    const result={palette:value.palette,manual:value.manual===true,locked:value.locked===true};
    if(result.manual||result.locked){
      const {low,high}=value;
      if(!valid(low,high)||(delta&&low!==-high))return defaults();
      Object.assign(result,{low,high});
    }
    return result;
  }
  function store(saved){
    const entries=new Map();
    let draft=null;
    if(saved&&saved.length<8192){
      try{
        const data=JSON.parse(saved);
        if(Array.isArray(data))for(const item of data.slice(0,12)){
          if(!Array.isArray(item))continue;
          const [field,unit,p]=item;
          if(typeof field!=="string"||typeof unit!=="string"||!p||field.length>80||unit.length>80)continue;
          const a=settings(p.a,false),linked=p.linked!==false;
          entries.set(identity(field,unit),{linked,a,b:linked?{...a}:settings(p.b,false),delta:settings(p.delta,true)});
        }
      }catch{} // Old and malformed links open with automatic scales.
    }
    const get=(field,unit)=>{
      const id=identity(field,unit);
      return (draft?.id===id?draft.value:entries.get(id))||initial();
    };
    function resolve({field,unit,role,base,inputs,sameUnit}){
      const entry=get(field,unit),delta=role==="delta";
      const linked=!delta&&sameUnit&&entry.linked;
      const cfg=entry[linked?"a":role];
      const low=cfg.low??base.low,high=cfg.high??base.high;
      const palette=cfg.palette==="auto"?base.palette:cfg.palette;
      const result=low===base.low&&high===base.high&&palette===base.palette?
        {...base}:AnalyzerPlot.colourRange(low,high,base.vector,palette);
      return Object.assign(result,{field,unit,manual:cfg.manual,locked:cfg.locked,
        linked:delta?null:linked,sameUnit,autoLow:base.low,autoHigh:base.high,
        below:inputs.some(s=>s.plot.stats.min<low),above:inputs.some(s=>s.plot.stats.max>high)});
    }
    function preview(field,unit,value){
      draft={id:identity(field,unit),value};
    }
    function commit(){
      if(!draft)return;
      entries.delete(draft.id);
      entries.set(draft.id,draft.value);draft=null;
      if(entries.size>12)entries.delete(entries.keys().next().value);
    }
    function automatic(field){
      for(const [id,item] of entries){
        if(field&&quantity(field)!==JSON.parse(id)[0])continue;
        for(const role of ["a","b","delta"]){
          const setting=item[role];
          if(!setting.locked) item[role]={...defaults(),palette:setting.palette};
        }
      }
    }
    function write(params,field){
      const selected=[];
      for(const [id,item] of entries){
        const [name,unit]=JSON.parse(id);
        if(name===quantity(field))selected.push([name,unit,item]);
      }
      if(selected.length)params.set("colour",JSON.stringify(selected));
    }
    return {get,resolve,preview,commit,automatic,write,linked:(f,u)=>get(f,u).linked,
      cancel(){draft=null;},reset(){entries.clear();draft=null;}};
  }

  function editor(model,state,rebuild,pending){
    const $=id=>document.getElementById(id);
    const dialog=$("colour-editor"),palette=$("colour-map"),lock=$("colour-lock"),link=$("colour-link");
    const min=$("colour-min"),max=$("colour-max"),auto=$("colour-auto"),manual=$("colour-manual");
    let target,original,field,unit,role,delta,canLink,custom,frame,anchor;
    let frozen;
    function position(){
      if(!dialog.open||!anchor)return;
      const rect=anchor.getBoundingClientRect();
      const w=dialog.offsetWidth,h=dialog.offsetHeight;
      // Prefer the neighbouring space so the edited plot stays visible.
      const right=rect.right+20,left=rect.left-20-w;
      const x=right+w<=innerWidth-12?right:left>=12?left:
        rect.left+rect.width/2<innerWidth/2?innerWidth-w-12:12;
      dialog.style.left=Math.max(12,Math.min(innerWidth-w-12,x))+"px";
      dialog.style.top=Math.max(12,Math.min(innerHeight-h-12,rect.top-h-8))+"px";
    }
    new ResizeObserver(position).observe(dialog);
    window.addEventListener("resize",position);
    function current(){return state.views.find(v=>v.identity===target)?.range;}
    function values(low,high){
      min.value=custom?String(low):AnalyzerData.num(low);
      max.value=custom?String(high):AnalyzerData.num(high);
    }
    function sync(){
      if(!target)return;
      const range=current();
      if(!range)return;
      if(!custom&&!lock.checked)values(range.autoLow,range.autoHigh);
      $("colour-strip").style.background="linear-gradient(to right,"+range.steps.join(",")+")";
      $("colour-low").textContent=AnalyzerData.num(range.low);
      $("colour-high").textContent=AnalyzerData.num(range.high);
      const note=delta?"B − A stays centred on zero.":canLink?
        (link.checked?"Palette and bounds apply to A and B.":"A and B use independent scales."):"";
      const behaviour=lock.checked?"Locked across results and slices for this quantity.":
        custom?"Manual bounds reset on result change.":"Auto · "+(state.range==="global"?"Global":"Visible")+" range.";
      $("colour-hint").textContent=[note,behaviour,range.below||range.above?"Outside values use the end colours.":""].filter(Boolean).join(" ");
      if(!custom&&!lock.checked)lock.disabled=!!pending()||!valid(range.autoLow,range.autoHigh);
      else lock.disabled=false;
    }
    function applyDraft(){
      const low=custom?(delta?-max.valueAsNumber:min.valueAsNumber):frozen.low;
      const high=custom?max.valueAsNumber:frozen.high;
      const invalid=(custom||lock.checked)&&!valid(low,high);
      const error=$("colour-error");
      error.hidden=!invalid;
      $("colour-apply").disabled=invalid;
      if(invalid){
        error.textContent=delta?"Enter a finite, positive limit.":"Enter finite bounds with minimum below maximum.";
        return false;
      }
      const cfg={palette:palette.value,manual:custom,locked:lock.checked};
      if(custom||cfg.locked)Object.assign(cfg,{low,high});
      const next={...original,[role]:cfg};
      if(canLink)next.linked=link.checked;
      if(!delta&&next.linked&&current()?.sameUnit){next.a=cfg;next.b={...cfg};}
      model.preview(field,unit,next);
      return true;
    }
    function update(){
      auto.setAttribute("aria-pressed",String(!custom));
      manual.setAttribute("aria-pressed",String(custom));
      min.disabled=max.disabled=!custom;
      cancelAnimationFrame(frame);
      if(!applyDraft())return;
      frame=requestAnimationFrame(()=>{if(target)rebuild();});
    }
    function chooseMode(value){
      if(custom===value)return;
      custom=value;
      if(value&&lock.checked)values(frozen.low,frozen.high);
      if(!value){
        lock.checked=false;
        const range=current();values(range.autoLow,range.autoHigh);
      }
      update();
      if(value)(delta?max:min).focus();
    }
    function resetControls(cfg,linked){
      custom=cfg.manual;lock.checked=cfg.locked;link.checked=linked;
      palette.value=cfg.palette;
      const range=current();
      frozen={low:cfg.low??range.autoLow,high:cfg.high??range.autoHigh};
      values(frozen.low,frozen.high);
      update();
    }
    function open(view,button){
      const range=view.range;
      target=view.identity;field=range.field;unit=range.unit;role=view.role;
      delta=role==="delta";
      canLink=!delta&&range.sameUnit&&state.mode!=="single"&&state.views.some(v=>v.role==="b");
      original=model.get(field,unit);
      $("colour-title").textContent="Colour scale · "+AnalyzerData.key(role);
      $("colour-unit").textContent=(delta?"0 · ":"")+unit;
      $("colour-min-label").hidden=delta;
      $("colour-max-label").textContent=delta?"Symmetric limit (±)":"Maximum";
      $("colour-link-label").hidden=!canLink;
      const cfg=original[role];
      AnalyzerSources.options(palette,Object.entries(palettes).filter(([id])=>!delta||diverging.has(id)),cfg.palette);
      resetControls(cfg,original.linked);
      sync();
      anchor=button;dialog.showModal();position();
    }
    auto.onclick=()=>chooseMode(false);
    manual.onclick=()=>chooseMode(true);
    for(const input of [min,max,palette,link])input.oninput=update;
    lock.oninput=()=>{
      if(lock.checked&&!custom){
        const range=current();
        frozen={low:range.low,high:range.high};
      }
      update();
    };
    $("colour-reset").onclick=()=>resetControls(defaults(),true);
    $("colour-form").onsubmit=e=>{
      e.preventDefault();
      if(!target||!applyDraft())return;
      cancelAnimationFrame(frame);
      model.commit();target=null;dialog.close();rebuild();
    };
    dialog.addEventListener("close",()=>{
      if(dialog.open)return;
      anchor=null;
      if(!target)return;
      cancelAnimationFrame(frame);
      model.cancel();target=null;rebuild();
    });
    dialog.onclick=e=>{
      if(e.target!==dialog)return;
      const r=dialog.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();
    };
    return {open,sync};
  }
  return {store,editor};
})();
