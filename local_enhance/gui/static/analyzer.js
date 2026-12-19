/* A page is bound only to its own source IDs. Source and field changes
   start a new session. Geometry visibility only reconciles the current panes. */
"use strict";
(() => {
  const {api,chrome,picker,options,el,title,alert}=AnalyzerSources;
  const {scopes,preferred,fields,label,key}=AnalyzerData;
  const $=id=>document.getElementById(id);
  const distribution=AnalyzerDistribution.create(api,el,draw);
  const ui=chrome(), camera=new Preview3D.Camera();
  const dismissHelp=AnalyzerHints.bind($,el,options);
  const saved=new URLSearchParams(location.search);
  const state={a:null,b:null,mode:"single",scope:"",field:"",overlay:"native",arrowColour:"auto",stressColour:"auto",side:0,selected:[],plane:null,
    range:"global",anchor:null,highlight:null,projection:"orthographic",tool:"orbit",layout:"grid",page:0,pin:null,focus:null,previous:null,pairs:[],views:[],parts:[],visible:[],issues:[]};
  const browser=picker(selectSource,()=>({a:state.a?.id,b:state.mode==="single"?null:state.b?.id}),missingSource,
    ()=>state.a&&state.field?{a:state.a.id,revision:state.a.revision,regions:state.selected.map(r=>r.id),
      field:state.field,side:state.side,plane:state.plane,
      label:state.field==="T_flux"?"Temperature + heat flux":$("field").selectedOptions[0]?.textContent}:null,
    row=>{
      for(const item of [state.a,state.b])if(item?.id===row.id)item.alias=row.alias;
      sources();
    });
  const narrow=matchMedia("(max-width:780px)");
  const compare=()=>state.mode!=="single";
  const active=()=>compare()&&state.b?["a","b"]:["a"];
  const universe=()=>state.a?.regions||[];
  const regions=()=>universe().filter(r=>r.kind===state.scope);
  const filtered=()=>regions().filter(r=>r.label.toLowerCase().includes($("filter").value.toLowerCase().trim()));
  const canCut=()=>["fluid","solid","body","projection"].includes(state.scope);
  const canCombine=()=>["solid","body","projection","patch"].includes(state.scope);
  const bodies=()=>["solid","body"].includes(state.scope);
  const scoped=field=>state.scope==="patch"||(bodies()&&AnalyzerData.material(field));
  const eligible=r=>scoped(state.field)&&state.field?AnalyzerData.has(r,state.field):!!r.fields.length;
  let probeSequence=0,loadTask, animation, saveTimer, cache, generation=0, rangePending=false, rangeNote="";
  let session;
  // Measure through the final CPU draw, independent of browser automation and
  // the accessibility polling interval. The existing footer exposes the times.
  let timing={start:0},booting=true;
  function trackFrame(){
    if(!state.focus)return;
    const now=performance.now();
    if(!timing.first)timing.first=Math.round(now-timing.start);
    if(!timing.full&&!state.pairs.some(p=>p.layerPending)&&
       (state.range!=="global"||(!rangePending&&!rangeNote)))
      timing.full=Math.round(now-timing.start);
    if(timing.action){
      timing.last=timing.action+" "+Math.round(now-timing.since)+" ms";
      timing.action=null;
    }
    footer();
  }
  const accelerator=typeof AnalyzerWebGL==="undefined"?null:AnalyzerWebGL.create(()=>draw());
  const colours=AnalyzerColours.store(saved.get("colour"));
  const colourEditor=AnalyzerColours.editor(colours,state,rebuild,()=>state.range==="global"&&rangePending);
  const slices=AnalyzerSliceController.create({state,camera,projection,fit,rebuild,draw,save,tool,footer,
    box:()=>session?.bounds(state.selected)||null,available:canCut,refresh:switchPlane});
  function setRange(mode){
    state.range=mode==="visible"?"visible":"global";
    press("ranges","range",state.range);
  }
  function persist(){
    clearTimeout(saveTimer);
    if(!state.a)return;
    const p=new URLSearchParams({source:state.a.id,mode:state.mode,scope:state.scope,field:state.field,
      side:String(state.side),layout:state.layout,page:String(state.page)});
    if(compare()&&state.b)p.set("b",state.b.id);
    colours.write(p,state.field);
    if(state.overlay!=="native")p.set("overlay",state.overlay);
    if(state.arrowColour!=="auto")p.set("arrowColour",state.arrowColour);
    if(state.stressColour!=="auto")p.set("stressColour",state.stressColour);
    if($("renderer").value==="cpu")p.set("renderer","cpu");
    if($("live-arrows").checked)p.set("liveArrows","1");
    if(state.range==="visible")p.set("range","visible");
    if(state.hiddenAll)p.set("visible","none");
    if(state.anchor)p.set("frame",JSON.stringify([...state.anchor.center,state.anchor.radius,state.anchor.maxMotion,state.anchor.eyeRadius??state.anchor.radius]));
    for(const r of state.selected)p.append("region",r.id);
    p.set("camera",JSON.stringify([...camera.orientation,camera.zoom,...camera.panOffset]));
    if(state.projection==="perspective")p.set("projection",state.projection);
    if($("opacity").value!=="100")p.set("opacity",$("opacity").value);
    const flags=["edges","extrema","arrows"].filter(id=>$(id).checked);
    p.set("show",flags.join(","));
    p.set("density",$("density").value);
    p.set("scale",$("scale").value);
    if(Number($("deform").value))p.set("deform",$("deform").value);
    slices.write(p);
    history.replaceState(null,"",location.pathname+"?"+p);
  }
  function save(){clearTimeout(saveTimer);saveTimer=setTimeout(persist,160);}
  const arrayParam=(id,n)=>{
    try{
      const v=JSON.parse(saved.get(id));
      return Array.isArray(v)&&v.length===n&&v.every(Number.isFinite)?v:null;
    }catch{return null;}
  };
  function projection(value){
    state.projection=value==="perspective"?"perspective":"orthographic";
    camera.setProjection(state.projection);
    press("projection","projection",state.projection);
  }
  function opacity(value){
    $("opacity").value=String(Number.isInteger(value)&&value>=0&&value<=100?value:100);
    $("opacity-value").textContent=$("opacity").value+"%";
    $("opacity").setAttribute("aria-valuetext",$("opacity-value").textContent);
  }
  function fit(){
    state.anchor=null;
    camera.zoom=1;camera.panOffset=[0,0];
  }
  function setCamera(view){
    if(view!=="fit")slices.onOrbit();
    if(view==="fit")fit();
    else if(view==="iso")camera.reset();
    else camera.setView(view);
    camera.setProjection(state.projection);
    if(view==="fit"&&state.pairs.length)rebuild();
    else draw();
    save();
  }
  function resetCamera(){
    camera.reset();
    const first=state.selected[0];
    if(slices.flat)slices.face();
    else if(first?.normal)AnalyzerPlot.orient(camera,first.normal);
    camera.setProjection(state.projection);
  }
  function press(group,key,value){
    for(const item of $(group).querySelectorAll("button"))
      item.setAttribute("aria-pressed",String(item.dataset[key]===value));
  }
  function notices(items=[]){
    const panel=$("notices");
    if(panel.matches(":popover-open"))panel.hidePopover();
    $("notice-tools").hidden=!items.length;
    $("notice-list").replaceChildren(...items.map(item=>el("li","",item)));
  }
  function start(keepPreview=false){
    if(!keepPreview)AnalyzerProgress.clear();
    releaseSurface();
    loadTask?.abort();clearTimeout(saveTimer);
    loadTask=new AbortController();
    AnalyzerPlot.clearFrames();
    if(!booting)timing={start:performance.now()};
    distribution.clear();
    probeSequence++;generation++;cache=null;session=null;rangePending=false;rangeNote="";
    slices.forgetDraft();
    $("busy").removeAttribute("data-inline");
    state.anchor=null;state.highlight=null;state.hiddenAll=false;state.previous=null;
    $("restore").disabled=true;
    Object.assign(state,{pin:null,focus:null,views:[],parts:[],pairs:[],visible:[],issues:[]});
    $("plots").replaceChildren();
    $("foot").textContent=$("foot").title="";
    $("export").disabled=true;
    $("busy").hidden=false;$("empty").hidden=true;
    slices.sync();
    $("pages").hidden=$("match").hidden=true;
    $("inspect").replaceChildren();
    $("isolate").disabled=true;
    clearFields();
    AnalyzerView.inspect(null,null);
    notices();alert($("message"),"");
    return loadTask.signal;
  }
  function blank(message,error=false){
    notices();
    $("busy").hidden=true;$("empty").hidden=false;
    $("empty-hint").textContent=message;
    $("export").disabled=!state.a;
    $("retry").hidden=!state.a||(compare()&&!state.b);
    if(error)alert($("message"),message,true);
  }
  function sources(){
    press("mode","mode",state.mode);
    $("candidate").hidden=$("swap").hidden=!compare();
    $("swap").disabled=!state.a||!state.b;
    $("records").replaceChildren();
    for(const which of ["a","b"]){
      const item=state[which],button=$("source-"+which);
      const text=item?title(item):"From project";
      const choice=button.querySelector(".ra-choice");
      const main=item?[AnalyzerSources.shortName(item),item.solver,item.project].filter(Boolean).join(" · "):text;
      choice.replaceChildren(el("span","ra-source-name",main));
      if(item){
        const metric=AnalyzerPicker.metrics(item)[0];
        const stage=metric?metric[1]:item.step==null?item.id.slice(0,8):"Step "+item.step;
        choice.append(el("span","ra-source-step",stage),el("span","ra-status",AnalyzerSources.status(item)));
      }
      button.setAttribute("aria-label",which.toUpperCase()+" · "+text);
      button.title=text;
      $("parent-"+which).hidden=!item||!browser.related(item).length;
      if(item&&active().includes(which))$("records").append(AnalyzerView.record(which,item));
    }
  }
  function missingSource(id){
    const affected=["a","b"].filter(k=>state[k]?.id===id);
    if(!affected.length)return;
    const target=affected.find(k=>k==="a"||compare());
    for(const k of affected)state[k]=null;
    if(!target)return;
    start();
    if(!state.a){
      state.previous=null;state.selected=[];state.scope="";state.field="";state.plane=null;
      options($("scope"),[],"");
      $("all").hidden=true;slices.reset();slices.sync();
      geometry();configure();
    }
    sources();
    if($("downloads").open)$("downloads").close();
    blank("Result unavailable. Relink "+target.toUpperCase()+" or import the package again.",true);
    $("export").disabled=true;
    return target;
  }
  async function selectSource(which,id){
    const signal=start();
    try{
      if(which==="a"&&!compare())await AnalyzerProgress.show(id,signal,state.scope,state.selected.map(r=>r.id),state.field,state.plane,state.overlay);
      if(signal.aborted)return;
      const data=await api("/source/"+AnalyzerSources.key(id),{signal});
      if(signal.aborted)return;
      if(data.id!==id||!Array.isArray(data.regions))throw Error("Invalid source. Select a saved result again.");
      if(state[which]?.id!==id)colours.automatic();
      state[which]=data;
      if(which==="a"){
        slices.forgetPose();
        state.previous=null;
        $("filter").value="";
        const missing=state.selected.some(r=>!data.regions.some(x=>r.id===x.id));
        if(missing)state.selected=[];
      }
      sources();setup(which==="a");
    }catch(error){
      if(signal.aborted)return;
      sources();blank(error.message,true);
    }
  }
  function setScope(scope){
    slices.reset();state.scope=scope;
    state.selected=[];
    state.side=0;state.field="";state.plane=null;state.previous=null;
    $("filter").value="";
    setup(true);
  }
  function setup(reset=false,restore=false){
    if(!state.a){blank("Select reference A.");return;}
    const kinds=[...new Set(universe().map(r=>r.kind))].sort((a,b)=>Object.keys(scopes).indexOf(a)-Object.keys(scopes).indexOf(b));
    if(!kinds.includes(state.scope)){
      const linked=universe().find(r=>r.id===state.selected[0]?.id);
      state.scope=linked?.kind||kinds[0]||"";
    }
    options($("scope"),kinds.map(k=>[k,scopes[k]||k,false,AnalyzerData.scopeHelp[k]]),state.scope);
    const group=regions();
    const chosen=new Set(state.selected.map(x=>x.id));
    state.selected=group.filter(r=>chosen.has(r.id));
    if(!state.selected.length){
      const first=preferred(group,state.scope);
      if(first)state.selected=[first];
    }
    $("all").hidden=group.length<2;
    $("all").title=state.scope==="patch"
      ?"Fit all patches with this quantity · Hide outer walls or isolate a side to see inside"
      :"Show and fit all parts in this scope";
    if(!canCut()){state.plane=null;slices.reset();}
    geometry();
    if(reset)resetCamera();
    if(restore){
      const v=arrayParam("camera",7);
      if(v&&Math.abs(Math.hypot(...v.slice(0,4))-1)<1e-4&&v[4]>=.1&&v[4]<=80&&v.slice(5).every(n=>Math.abs(n)<1e6)){
        camera.orientation=v.slice(0,4);camera.zoom=v[4];camera.panOffset=v.slice(5);
      }
    }
    if(slices.flat)slices.face();
    update(restore);
  }
  function geometry(){
    const rows=filtered().map(r=>{
      const row=el("div","ra-part"),check=el("label"),box=el("input"),text=el("button","",r.label);
      row.dataset.region=r.id;
      box.setAttribute("aria-label",r.label);
      box.type="checkbox";box.checked=state.selected.includes(r);
      box.disabled=!eligible(r);
      box.onchange=()=>{
        const next=box.checked?[...state.selected,r]:state.selected.filter(p=>p!==r);
        changeRegions(next);
      };
      text.setAttribute("aria-label","Highlight "+r.label);
      text.disabled=box.disabled;
      text.onclick=()=>{
        state.highlight=r.id;
        const item=state.parts.find(p=>p.region===r&&p.role===state.focus?.role)||state.parts.find(p=>p.region===r);
        if(item)select(item);
        else {markSelected();draw();}
      };
      text.ondblclick=()=>isolate(r);
      check.append(box);row.append(check,text);
      return row;
    });
    const tree=$("tree"), y=tree.scrollTop,focus=document.activeElement?.closest(".ra-part")?.dataset.region;
    const control=document.activeElement?.tagName==="BUTTON"?"button":"input";
    tree.replaceChildren(...(rows.length?rows:[el("div","caption","No matching geometry.")]));
    tree.scrollTop=y;
    if(focus)rows.find(x=>x.dataset.region===focus)?.querySelector(control).focus({preventScroll:true});
    markSelected();
  }
  function markSelected(){
    const ids=new Set(state.selected.map(r=>r.id));
    const picked=state.highlight||state.focus?.region.id;
    const byId=new Map(regions().map(r=>[r.id,r]));
    for(const row of $("tree").querySelectorAll(".ra-part")){
      const r=byId.get(row.dataset.region);
      if(!r)continue;
      const box=row.querySelector("input"),button=row.querySelector("button");
      box.disabled=button.disabled=!eligible(r);
      row.title=button.title=box.disabled
        ?r.reason||r.label+" · "+($("field").selectedOptions[0]?.textContent||"Quantity")+" unavailable"
        :r.label+" · Highlight · Double-click to isolate";
      row.toggleAttribute("data-picked",row.dataset.region===picked);
      box.checked=ids.has(r.id);
      button.setAttribute("aria-pressed",String(r.id===picked));
    }
    const shown=new Set(state.visible.flatMap(v=>v.series.map(p=>p.region.id)).filter(id=>ids.has(id)));
    const count=$("selection-count");
    count.textContent=state.plane?state.pairs.length+" / "+ids.size+" cut":
      shown.size===ids.size?ids.size+" visible":shown.size+" of "+ids.size+" shown";
    count.title=state.plane?state.pairs.length+" intersected · "+ids.size+" selected · "+shown.size+" on this page":"";
    $("isolate").disabled=!picked||(ids.size===1&&ids.has(picked));
    $("restore").disabled=!state.previous;
  }
  function isolate(r){
    if(!r||(state.selected.length===1&&state.selected[0]===r))return;
    if(!eligible(r))return;
    const previous=state.previous||(state.selected.length?{
      items:state.selected.slice(),layout:state.layout,page:state.page,anchor:state.anchor,
      orientation:camera.orientation.slice(),zoom:camera.zoom,pan:camera.panOffset.slice(),projection:state.projection
    }:null);
    state.highlight=r.id;
    changeRegions([r],{kind:"isolate",previous});
  }
  // Commit a navigation action only after its data is ready. A cancelled
  // cold load must leave the previous layout and camera intact.
  function navigate(action){
    if(action.kind==="restore"){
      const prev=action.previous;
      state.previous=null;state.layout=prev.layout;state.page=prev.page;state.anchor=prev.anchor;
      camera.orientation=prev.orientation;camera.zoom=prev.zoom;camera.panOffset=prev.pan;
      projection(prev.projection);
      return;
    }
    state.previous=action.previous||null;
    if(action.kind==="all"&&canCombine())state.layout="one";
    state.page=0;fit();
  }
  function hideAll(){
    if(!cache){markSelected();return;}
    generation++;
    notices();alert($("message"),"");
    releaseSurface();
    distribution.update([],{});
    cache.retain([]);
    Object.assign(state,{selected:[],pairs:[],views:[],parts:[],pin:null,focus:null,highlight:null,hiddenAll:true});
    // Empty the pixels and drop sample references, retaining the pane itself.
    for(const v of state.visible){
      v.series=[];v.context=[];delete v.backdrop;delete v.frame;v.tip.hidden=true;v.block.hidden=true;
      v.canvas.getContext("2d").clearRect(0,0,v.canvas.width,v.canvas.height);
    }
    $("empty").hidden=$("busy").hidden=$("pages").hidden=$("match").hidden=true;
    $("export").disabled=true;
    $("inspect").replaceChildren();
    $("foot").textContent="All parts hidden · Select a part in Geometry";
    $("field").disabled=$("side").disabled=$("overlay").disabled=true;
    slices.sync();
    clearFields();AnalyzerView.inspect(null,null);markSelected();save();
  }
  function changeRegions(selection,action=null){
    if(!selection.length){hideAll();return;}
    // The source order also decides coincident-surface ties. Rechecking a
    // part must restore its original position in the depth order.
    state.hiddenAll=false;
    const ids=new Set(selection.map(r=>r.id));
    state.selected=regions().filter(r=>ids.has(r.id));
    if(!ids.has(state.highlight))state.highlight=null;
    if(!cache||cache.signal.aborted||(!state.plane&&state.field.startsWith("slice_"))||
       !state.selected.every(r=>AnalyzerData.has(r,state.field))){
      update(false,action);return;
    }
    const {side,overlay}=state;configure();
    if(state.side!==side||state.overlay!==overlay){update(false,action);return;}
    refreshSelection(cache,action);
  }
  function describeOverlay(select,items,current){
    options(select,items.map(([id,name])=>[id,name,false,select.id==="overlay"?
      AnalyzerHelp.overlay(id,state):AnalyzerHelp.colour(id,AnalyzerOverlay.tensor($("overlay").value))]),current);
  }
  function explain(){
    const field=$("field").selectedOptions[0]?.textContent||"";
    const hint=$("field-hint");
    let text=AnalyzerHelp.summary(state,$("overlay").value,$("arrows").checked,field);
    if(state.field==="T"&&!Array.from($("overlay").options).some(o=>o.value==="flux"))
      text+=(text?"\n":"")+(state.scope==="patch"?"Select a volume for heat flux.":
        "Heat flux needs a matching thermal archive and conductivity.");
    hint.textContent=text;
    hint.hidden=!text;
  }
  function configure(){
    dismissHelp();
    const patches=state.scope==="patch"?regions():null;
    const choices=patches?AnalyzerData.patchFields(patches):
      bodies()?AnalyzerData.bodyFields(regions(),state.selected,!!state.plane):fields(state.selected,!!state.plane);
    const hasFlux=choices.some(x=>x.id==="T_flux");
    if(state.field==="T_flux"&&!hasFlux)state.field="T";
    state.field=choices.find(x=>x.id===state.field)?.id||choices[0]?.id||"";
    const f=choices.find(x=>x.id===state.field);
    const flux=state.field==="T_flux";
    options($("field"),choices.filter(v=>v.id!=="T_flux").map(v=>[v.id,label(v),false,AnalyzerHelp.field(v,state)]),flux?"T":state.field);
    const layer=AnalyzerOverlay.configure(state,choices,describeOverlay,$);
    state.tensorOverlay=AnalyzerOverlay.tensor(layer);
    $("flux-label").hidden=!flux;
    $("heat-flux").disabled=!hasFlux;
    $("heat-flux").checked=flux&&$("arrows").checked;

    if(f&&scoped(f.id))state.selected=AnalyzerData.patchSelection(regions(),state.selected,f.id);
    markSelected();
    const sides=state.selected[0]?.sides||[];
    if(sides.length<2)state.side=0;
    $("side-label").hidden=sides.length<2;
    options($("side"),sides.map((s,i)=>[i,state.selected.length>1?(i?"Second side":"First side"):s,false,AnalyzerHelp.side(i,state.selected.length>1)]),state.side);
    if(!cache||!state.pairs.length){
      $("vectors").hidden=!f?.vector&&layer==="native";
      $("deform-label").hidden=true;
    }
    explain();
    return f;
  }
  async function update(restore=false,action=null){
    const signal=start(!compare()&&!state.plane&&($("busy").dataset.quantity===(state.field==="U"?"speed":state.field||"T"))&&state.selected.length===1&&
      $("busy").dataset.preview===state.selected[0].id),f=configure();
    if(!restore)state.page=0;
    persist();
    if(!state.a){blank("Select reference A.");return;}
    if(compare()&&!state.b){blank("Select candidate B.");return;}
    if(!f){
      blank(state.selected.length?"No common quantity. Select a different region.":"No field data. See Source & checks.");
      $("provenance").open=true;
      return;
    }
    if(restore){
      const frame=arrayParam("frame",6)||arrayParam("frame",5);
      if(frame&&frame.every(v=>Math.abs(v)<1e9)&&frame[3]>1e-12&&frame[4]>=0&&(frame.length===5||frame[5]>=frame[3]))
        state.anchor={center:frame.slice(0,3),radius:frame[3],maxMotion:frame[4],eyeRadius:frame[5]};
    }
    const volumeField=f.id.startsWith("slice_")?state.selected[0].fields.find(item=>item.id==="vm"):f;
    session=AnalyzerSliceSession.create(api,{a:state.a,b:compare()?state.b:null,field:f,volumeField,side:state.side,overlay:state.overlay,signal});
    cache=session.at(state.plane);
    if(restore&&saved.get("visible")==="none"){hideAll();return;}
    await refreshSelection(cache,action);
  }
  function switchPlane(plane){
    if(!session||!cache||cache.signal.aborted)return;
    state.pin=state.previous=null;
    state.focus=null;state.pairs=[];state.parts=[];state.views=[];
    clearFields();AnalyzerView.inspect(null,null);
    for(const v of state.visible){v.tip.hidden=true;delete v.frame;delete v.backdrop;}
    $("match").hidden=true;
    rangePending=false;rangeNote="";
    if(state.hiddenAll){
      cache=session.at(plane);hideAll();return;
    }
    const previous=state.overlay,quantity=state.field;
    const field=configure();
    if(previous!==state.overlay||quantity!==state.field){update();return;}
    if(!field){blank("No common quantity. Select a different region.");return;}
    cache=session.at(plane,field);
    refreshSelection(cache);
  }
  function invalidate(message){
    start();
    blank(message,true);
    $("export").disabled=true;
  }
  async function globalRange(store){
    if(state.range!=="global"||!state.pairs.length)return;
    if(store.checked){
      rangePending=!!store.pendingRange;rangeNote=store.rangeNote||"";footer();return;
    }
    store.checked=true;
    const items=regions().filter(r=>AnalyzerData.has(r,state.field));
    if(items.every(r=>store.summary.has(r.id)))return;
    store.pendingRange=rangePending=true;footer();
    try{
      const issues=await store.overview(items);
      if(issues.length)store.rangeNote="Range covers available regions only. "+issues[0];
    }catch(error){
      if(store.signal.aborted)return;
      if(error instanceof AnalyzerCache.Changed){invalidate(error.message);return;}
      store.rangeNote="Incomplete global range · "+error.message;
    }finally{store.pendingRange=false;}
    if(store!==cache||store.signal.aborted)return;
    rangePending=false;rangeNote=store.rangeNote||"";
    if(state.range==="global"&&state.pairs.length)rebuild();
    footer();
  }
  async function refreshSelection(store,action){
    const token=++generation;
    const wanted=state.selected;
    AnalyzerPlot.clearFrames();
    store.retain(wanted);
    const missing=wanted.filter(r=>!(store.ready?store.ready(r):store.get(r.id)));
    const issues=[];
    if(missing.length){
      $("busy").toggleAttribute("data-inline",!!state.pairs.length);
      $("busy").hidden=false;$("export").disabled=true;
      $("empty").hidden=true;slices.sync();
    }
    for(const region of missing){
      try{await store.load(region);}
      catch(err){
        if(token!==generation||store.signal.aborted)return;
        if(err instanceof AnalyzerCache.Changed){invalidate(err.message);return;}
        issues.push(region.label+" · "+err.message);
      }
      if(token!==generation||store.signal.aborted)return;
    }
    const pairs=wanted.map(r=>store.get(r.id)).filter(Boolean);
    if(!pairs.length&&state.plane){
      // No intersection is a valid position, including a gap between solids.
      // Do not remove those solids from the next slider position.
      if(action)navigate(action);
      releaseSurface();
      Object.assign(state,{pairs:[],parts:[],views:[],pin:null,focus:null,issues});
      for(const v of state.visible){
        v.series=[];v.context=[];v.block.hidden=true;v.tip.hidden=true;
        delete v.frame;delete v.backdrop;
      }
      $("busy").hidden=$("match").hidden=$("pages").hidden=$("empty").hidden=true;
      $("inspect").replaceChildren();$("export").disabled=true;
      clearFields();AnalyzerView.inspect(null,null);
      $("foot").textContent=AnalyzerSliceSession.caption(state.plane)+" · 0 of "+wanted.length+" intersected";
      notices();
      alert($("message"),issues.length?issues.join(" · "):"No intersection. Move the slice or select another part.",!!issues.length);
      markSelected();slices.sync();save();return;
    }
    if(!pairs.length){
      if(state.pairs.length){
        state.selected=state.pairs.map(p=>p.region);
        state.highlight=null;store.retain(state.selected);
        markSelected();configure();
        $("busy").hidden=true;$("export").disabled=false;
        alert($("message"),issues.join(" · "),true);
      }else blank(issues.join(" · "),true);
      return;
    }
    if(!state.plane&&pairs.length!==wanted.length){
      state.selected=pairs.map(p=>p.region);
      if(!state.selected.some(r=>r.id===state.highlight))state.highlight=null;
      configure();
    }
    const failures=issues.slice();
    for(const pair of pairs){
      if(compare()&&pair.reason&&!pair.delta)issues.push(pair.region.label+" · "+pair.reason);
      if(compare()&&pair.conditions?.length&&!pair.warnings?.length)issues.push("Exploratory comparison. See Compatibility.");
      for(const note of pair.warnings||[])issues.push(note);
    }
    if(action)navigate(action);
    state.pairs=pairs;
    if(state.pin&&!pairs.some(p=>p.region.id===state.pin.region)){state.pin=null;clearFields();}
    store.selection=state.selected.slice();
    state.issues=[...new Set(issues)];
    AnalyzerProgress.clear();
    $("busy").hidden=$("empty").hidden=true;$("export").disabled=false;
    $("deform-label").hidden=!pairs.some(p=>p.a.displacement||p.b?.displacement);
    $("vectors").hidden=!pairs.some(p=>p.a.vectors||p.b?.vectors||p.a.extras?.glyph_MPa);
    $("match").hidden=!compare();
    const incompatible=compare()&&pairs.some(pair=>pair.reason&&!pair.delta);
    if(!state.views.length||incompatible)$("match").open=incompatible;
    alert($("message"),failures.join(" · "),!!failures.length);
    notices(state.issues.filter(item=>!failures.includes(item)));
    $("export").disabled=pairs.some(p=>p.layerPending);
    rebuild();slices.sync();save();
    if(pairs.some(p=>p.layerPending)){
      // Independent range summaries can overlap the requested tensor layer.
      globalRange(store);
      try{
        for(const pair of pairs){
          await AnalyzerCache.loadAxes(api,pair,store.signal);
          if(token!==generation||store!==cache||store.signal.aborted)return;
        }
      }catch(err){
        if(token!==generation||store!==cache||store.signal.aborted)return;
        if(err instanceof AnalyzerCache.Changed){invalidate(err.message);return;}
        alert($("message"),"Overlay unavailable · "+err.message+" · Reselect the overlay to retry.",true);
        $("foot").textContent="Scalar field only · Overlay unavailable";
        return;
      }
      $("vectors").hidden=false;
      $("export").disabled=false;
      rebuild();slices.sync();
    }
    globalRange(store);
  }
  function rebuild(){
    if(!state.pairs.length||!cache)return;
    const aggregate=(canCombine()||!!state.plane)&&(state.layout==="one"||compare());
    const prepare=()=>AnalyzerView.prepare(state.pairs,state.mode,aggregate,
      {colours,anchor:slices.context?null:state.anchor,global:state.range==="global",summary:cache.summary});
    let next=prepare();
    // A v5 deep link may still frame a tiny part with the eye inside
    // the assembly. Repair it once, retaining the original orientation.
    if(state.anchor&&!state.anchor.eyeRadius&&next.views[0]?.aggregate&&
       next.views[0].box.eyeRadius>AnalyzerPlot.eyeDistance(state.anchor)){
      fit();next=prepare();
    }
    if(slices.context)session.contextViews(next.views,state.selected,state.anchor);
    state.views=AnalyzerView.reconcile(state.visible,next.views);
    state.parts=next.parts;
    colourEditor.sync();
    if(state.views[0]?.aggregate)state.anchor=state.views[0].box;
    const layout=compare()?"comparison":state.layout;
    $("layouts").hidden=compare();
    press("layouts","layout",layout);
    renderPage();
  }
  function capacity(){
    if(narrow.matches)return 1;
    if(compare())return state.mode==="difference"?3:2;
    return {one:1,two:2,grid:4}[state.layout];
  }
  function renderPage(){
    if(!state.views.length)return;
    const count=capacity(),pages=Math.ceil(state.views.length/count);
    state.page=Math.max(0,Math.min(state.page,pages-1));
    const start=state.page*count;
    state.visible=state.views.slice(start,start+count);
    const holder=$("plots");
    const columns=state.visible.length===4||(!compare()&&state.visible.length===3)?2:state.visible.length;
    holder.style.setProperty("--cols",columns);
    const nodes=new Set(state.visible.map(v=>v.block));
    for(const child of Array.from(holder.children))if(!nodes.has(child))child.remove();
    for(const view of state.views)if(!state.visible.includes(view)){
      for(const k of ["frame","layers","backdrop","block","canvas","tip","head","ramp","labels","distribution","distributionSummary"])delete view[k];
    }
    for(const [i,view] of state.visible.entries()){
      const fresh=!view.block;
      AnalyzerView.pane(view,state.tool,colourEditor.open);
      view.block.hidden=false;
      if(fresh)AnalyzerView.controls(view,{camera,draw,finishMotion,getTool:()=>state.tool,select,save,clearPin,
        onOrbit:slices.onOrbit,hidden:()=>$("opacity").value==="0"});
      if(holder.children[i]!==view.block)holder.insertBefore(view.block,holder.children[i]||null);
    }
    $("pages").hidden=pages===1;
    $("page").textContent=(state.page+1)+" / "+pages;
    $("prev").disabled=state.page===0;
    $("next").disabled=state.page===pages-1;
    const choices=state.parts.map((item,i)=>[i,key(item.role)+" · "+item.region.label]);
    options($("inspect"),choices,0);
    const previous=state.visible.flatMap(v=>v.series).find(p=>p.region.id===state.focus?.region.id&&p.role===state.focus?.role);
    const target=state.visible.flatMap(v=>v.series).find(p=>p.region.id===state.highlight&&p.role===state.focus?.role);
    select(target||previous||state.visible[0].series[0],undefined,true);
    draw();save();
  }
  function clearFields(){
    for(const id of ["px","py","pz","sample"])$(id).value="";
  }
  function clearPin(){
    probeSequence++;
    state.pin=null;
    clearFields();
    select(state.focus);
  }
  function revealProbe(){
    $("probe-section").open=true;
    ui.show("right",true);
    $("inspector").scrollTop=0;
  }
  function footer(){
    const item=state.focus;
    if(!item)return;
    const checks=compare()?[item.pair.match,item.pair.delta?"B − A available":"No difference"]:[AnalyzerSources.status(state.a)];
    const hint=slices.picking?"Pick a sample for the slice · Esc to cancel":$("opacity").value==="0"?"Model hidden":state.tool!=="probe"?"":state.pin?
      "Probe · Click empty space to clear":"Probe · Click the front surface to pin a sample";
    const note=state.pairs.some(p=>p.layerPending)?"Scalar field ready · Loading principal stress overlay…":state.range==="global"?(rangePending?"Loading global range…":rangeNote):"";
    $("foot").title=[note,timing.first&&"First draw "+timing.first+" ms",
      timing.full&&"Full view "+timing.full+" ms",timing.last].filter(Boolean).join(" · ");
    $("foot").textContent=[hint,note,...checks,$("extrema").checked?"* Hidden sample":"",state.plane?"Slice · "+AnalyzerSliceSession.caption(state.plane):"",item.plot.location].filter(Boolean).join(" · ");
  }
  function tool(value){
    state.tool=value;
    press("tools","tool",value);
    $("analyzer").toggleAttribute("data-probing",value==="probe");
    for(const v of state.visible){
      v.canvas.dataset.tool=value;
      v.tip.hidden=true;
    }
    if(value==="probe"&&state.focus){
      $("probe-section").open=true;
      if(!ui.small.matches)revealProbe();
    }else if(!state.pin)$("probe-section").open=false;
    footer();
  }
  async function queryProbe(item,target){
    const seq=++probeSequence,store=cache,pair=item.pair,since=performance.now();
    const current=()=>seq===probeSequence&&store===cache&&!store.signal.aborted&&state.pairs.includes(pair);
    try{
      const body={selection:pair.request,token:pair.skin.token,role:item.role,...target};
      const detail=await api("/probe",{body,signal:store.signal});
      if(!current())return;
      if(detail.token!==pair.skin.token||!detail[item.role]||!Number.isInteger(detail.index)
         ||detail.index< -1||detail.index>=item.plot.values.length)throw new AnalyzerCache.Changed();
      const active=state.parts.find(v=>v.pair===pair&&v.role===item.role);
      if(active){
        Object.assign(timing,{action:"Probe",since});
        select(active,detail.index,false,detail);
      }
    }catch(err){
      if(!current())return;
      if(err instanceof AnalyzerCache.Changed){invalidate(err.message);return;}
      $("sample-message").textContent=err.message;
      $("sample-message").hidden=false;
    }
  }
  function select(item,index,passive=false,detail=null){
    if(!item)return;
    if(!passive)probeSequence++;
    if(item.pair.skin&&!detail&&index!==undefined){
      if(typeof index==="object")return queryProbe(item,index);
      if(Number.isInteger(index)&&index>=0&&index<item.plot.ids.length&&!slices.picking)
        return queryProbe(item,{sample:item.plot.ids[index]});
    }
    if(!passive)state.highlight=item.region.id;
    state.focus=item;
    if(!state.visible.some(v=>v.series.includes(item))){
      const pos=state.views.findIndex(v=>v.series.includes(item));
      if(pos>=0){state.page=Math.floor(pos/capacity());renderPage();}
    }
    $("inspect").value=String(state.parts.indexOf(item));
    $("inspect").title=$("inspect").selectedOptions[0]?.textContent||"";
    for(const view of state.visible)view.block.toggleAttribute("data-active",view.series.includes(item));
    const picked=!!detail||Number.isInteger(index)&&index>=0&&index<item.plot.values.length;
    if(picked&&slices.picking){slices.finishPick(detail?.[item.role].xyz[0]||item.plot.xyz[index]);return;}
    if(picked){
      state.pin={index,detail,role:item.role,linked:Boolean(item.pair.delta),region:item.region.id};
      const tree=$("tree"),row=tree.querySelector("[data-picked]");
      const selected=Array.from(tree.children).find(r=>r.dataset.region===item.region.id);
      if(selected&&selected!==row&&!$("selection").hidden){
        const a=tree.getBoundingClientRect(),b=selected.getBoundingClientRect();
        if(b.top<a.top||b.bottom>a.bottom)tree.scrollTop+=b.top-a.top-(a.height-b.height)/2;
      }
    }else if(state.pin&&(state.pin.region!==item.region.id||(!state.pin.linked&&state.pin.role!==item.role))){
      state.pin=null;
      clearFields();
    }
    if(state.pin)["px","py","pz"].forEach((id,i)=>{$(id).value=String((state.pin.detail?.[item.role].xyz[0]||item.plot.xyz[state.pin.index])[i]);});
    markSelected();
    AnalyzerView.inspect(item,state.pin,select);
    AnalyzerView.compatibility(item.pair);
    if(picked)revealProbe();
    footer();
    draw();
  }
  function display(){
    const style=getComputedStyle(document.documentElement);
    return {
      slice:slices.settings(),
      edges:$("edges").checked,extrema:$("extrema").checked,opacity:Number($("opacity").value)/100,
      keepArrows:$("live-arrows").checked,
      overlay:$("overlay").value,tensor:state.tensorOverlay,overlayColour:$("overlay-colour").value,
      overlayLabel:AnalyzerOverlay.labels[$("overlay").value],
      arrows:!$("vectors").hidden&&$("arrows").checked,density:$("density").value,
      multiplier:Number($("scale").value),vectorScale:state.field==="T_flux"?72:42,
      deform:$("deform-label").hidden?0:Math.min(10000,Math.max(0,Number($("deform").value)||0)),
      ink:style.getPropertyValue("--ink").trim(),surface:style.getPropertyValue("--surface").trim(),
      pin:state.pin,highlight:state.highlight,range:state.range,
      rangeStatus:state.range==="global"?(rangePending?"Loading":rangeNote||"Complete"):"Visible",
      layerBudget:Math.floor((80<<20)/Math.max(1,state.visible.length)),
      pressure:Object.fromEntries(Array.from($("records").querySelectorAll("[data-pressure]"),node=>[node.dataset.role,JSON.parse(node.dataset.pressure)])),
    };
  }
  let settle,warmup;
  function renderingStatus(text,reason=""){
    const output=$("render-status");
    if(output.textContent!==text)output.textContent=text;
    output.title=reason||"Navigation only. Final rendering and export use the CPU.";
  }
  function releaseSurface(){
    clearTimeout(warmup);clearTimeout(settle);settle=null;
    accelerator?.clear();
    renderingStatus("");
  }
  function paint(dragging){
    if(!state.pairs.length)return;
    const cfg=display(),original=state.visible;
    const views=dragging?AnalyzerNavigation.scene(original,cfg):original;
    $("live-arrows").disabled=!cfg.arrows;
    const reason=$("renderer").value==="cpu"?"CPU selected":
      accelerator?AnalyzerWebGL.unsupported(views,cfg):"WebGL module unavailable";
    clearTimeout(warmup);
    if(reason){
      accelerator?.clear();
      renderingStatus("CPU",reason);
    }else if(dragging){
      if(accelerator.prepare(views,cfg))cfg.accelerator=accelerator;
    }else{
      // Compile and upload off the initial paint. Every camera change reuses
      // the same surface buffers until the selection, field or fit changes.
      warmup=setTimeout(()=>{
        if(views!==state.visible||!state.pairs.length)return;
        if(!accelerator.prepare(AnalyzerNavigation.scene(views,cfg),cfg))renderingStatus("CPU",accelerator.reason);
        else if($("render-status").textContent!=="WebGL 2")renderingStatus("WebGL 2 ready");
      },80);
    }
    for(const [index,view] of views.entries()){
      view.tip.hidden=true;
      AnalyzerPlot.draw(view,camera,{...cfg,dragging});
      if(dragging)original[index].frame=view.frame;
    }
    if(!dragging)distribution.update(original,{...cfg,mode:state.mode});
    if(!dragging&&(!timing.full||timing.action))trackFrame();
    if(dragging&&!reason){
      const success=views.length&&views.every(v=>v.frame?.navigationOnly);
      renderingStatus(success?"WebGL 2":"CPU",accelerator.reason);
    }
  }
  function finishMotion(){
    if(!settle&&!state.visible.some(v=>v.frame?.moving))return;
    clearTimeout(settle);settle=null;
    cancelAnimationFrame(animation);
    paint(false);
  }
  function draw(dragging=false){
    clearTimeout(settle);
    settle=dragging?setTimeout(finishMotion,160):null;
    cancelAnimationFrame(animation);
    animation=requestAnimationFrame(()=>paint(dragging));
  }
  function setMode(mode){
    const since=performance.now();
    // Both comparison layouts already hold the aligned pair and its exact delta.
    const reuse=compare()&&mode!=="single"&&state.b&&cache&&!cache.signal.aborted&&
      state.pairs.length&&$("busy").hidden&&$("empty").hidden;
    state.mode=mode;
    sources();
    if(reuse){
      Object.assign(timing,{action:mode==="compare"?"Compare":"Difference",since});
      state.page=0;
      configure();rebuild();slices.sync();persist();
      return;
    }
    update();
    if(!state.a)browser.open("a");
    else if(compare()&&!state.b)browser.open("b");
  }
  function bind(){
    for(const which of ["a","b"]){
      $("source-"+which).onclick=()=>browser.open(which);
      $("parent-"+which).onclick=()=>browser.parent(which,state[which]);
    }
    $("choose").onclick=()=>browser.open(compare()&&state.a?"b":"a");
    $("swap").onclick=()=>{
      [state.a,state.b]=[state.b,state.a];
      state.previous=null;
      sources();setup();
    };
    $("cancel").onclick=()=>{
      if(cache&&state.plane&&session&&state.visible.length&&!state.pairs.length){
        slices.off();return;
      }
      if(cache&&!state.pairs.length&&state.visible.length){hideAll();return;}
      if(!cache||!state.pairs.length){loadTask?.abort();blank("Loading cancelled.");return;}
      generation++;
      state.selected=cache.selection||state.pairs.map(p=>p.region);
      state.highlight=null;
      cache.retain(state.selected);
      markSelected();configure();
      $("busy").hidden=true;$("export").disabled=state.pairs.some(p=>p.layerPending);
      if($("export").disabled)refreshSelection(cache);
      slices.sync();save();
    };
    $("retry").onclick=async()=>{
      if(cache||!state.a){sources();setup();return;}
      const signal=start();
      try{
        for(const role of active()){
          const current=state[role];
          const data=await api("/source/"+AnalyzerSources.key(current.id),{signal});
          if(signal.aborted)return;
          if(data.id!==current.id||!Array.isArray(data.regions))throw Error("Source unavailable. Select a result.");
          state[role]=data;
        }
        sources();setup();
      }catch(error){if(!signal.aborted)invalidate(error.message);}
    };
    for(const button of $("mode").querySelectorAll("button"))button.onclick=()=>setMode(button.dataset.mode);
    for(const button of $("views").querySelectorAll("[data-view]"))button.onclick=()=>setCamera(button.dataset.view);
    $("view-menu").onchange=e=>{setCamera(e.target.value);e.target.value="";};
    for(const button of $("projection").querySelectorAll("button"))button.onclick=()=>{
      if(button.dataset.projection==="perspective")slices.onOrbit();
      projection(button.dataset.projection);
      draw();persist();
    };
    $("opacity").oninput=()=>{
      opacity($("opacity").valueAsNumber);
      footer();draw(true);save();
    };
    $("opacity").onchange=()=>{draw();persist();};
    for(const button of $("layouts").querySelectorAll("button"))button.onclick=()=>{
      if(button.dataset.layout!==state.layout)fit();
      state.layout=button.dataset.layout;
      state.page=0;rebuild();
    };
    for(const button of $("tools").querySelectorAll("button"))button.onclick=()=>tool(button.dataset.tool);
    $("slice-arrows").addEventListener("change",explain);
    $("scope").onchange=()=>setScope($("scope").value);
    $("renderer").onchange=()=>{releaseSurface();draw();save();};
    window.addEventListener("pagehide",()=>{releaseSurface();accelerator?.dispose();});
    window.addEventListener("pageshow",e=>{if(e.persisted)draw();});
    $("overlay").onchange=()=>{
      const mode=$("overlay").value;
      if(mode==="flux")state.field="T_flux";
      else if(state.field==="T_flux")state.field="T";
      state.overlay=mode==="flux"?"native":mode;
      if(state.plane&&mode==="traction")slices.fullVector();
      $("arrows").checked=true;
      update();
    };
    $("heat-flux").onchange=()=>{
      if(state.field==="T_flux"&&state.pairs.length){
        $("arrows").checked=$("heat-flux").checked;
        explain();slices.sync();draw();save();return;
      }
      state.field=$("heat-flux").checked?"T_flux":"T";
      $("arrows").checked=true;
      update();
    };
    $("field").onchange=()=>{
      const field=$("field").value;
      if(scoped(field)||scoped(state.field)){
        state.selected=AnalyzerData.patchSelection(regions(),state.selected,field,state.field);
        fit();
      }
      state.field=field;
      if(field==="slice_traction"&&state.overlay==="native")slices.fullVector();
      update();
    };
    $("side").onchange=()=>{state.side=Number($("side").value);update();};
    $("filter").oninput=geometry;
    for(const button of $("ranges").querySelectorAll("button"))button.onclick=()=>{
      colours.automatic(state.field);
      setRange(button.dataset.range);
      rebuild();
      if(cache)globalRange(cache);
      save();
    };
    $("isolate").onclick=()=>isolate(regions().find(r=>r.id===state.highlight)||state.focus?.region);
    $("restore").onclick=()=>{
      if(state.previous)changeRegions(state.previous.items,{kind:"restore",previous:state.previous});
    };
    $("all").onclick=()=>{
      const items=regions().filter(eligible);
      if(items.length)changeRegions(items,{kind:"all"});
    };
    $("reset").onclick=()=>{
      for(const id of ["edges","extrema","live-arrows"])$(id).checked=false;
      $("renderer").value="auto";
      state.overlay="native";state.arrowColour=state.stressColour="auto";
      $("arrows").checked=true;$("deform").value="0";$("density").value="auto";
      $("scale").value="1";$("scale-value").textContent="1×";
      colours.reset();setRange("global");projection("orthographic");opacity(100);tool("orbit");
      state.layout="grid";setScope("");
    };
    document.addEventListener("keydown",e=>{
      if(e.key==="Escape"&&slices.picking&&!document.querySelector("dialog[open]")){e.preventDefault();slices.finishPick();}
    });
    for(const id of ["edges","extrema","arrows","live-arrows","overlay-colour","density","deform","scale","theme"]){
      $(id).addEventListener(id==="theme"?"click":"input",()=>{
        $("scale-value").textContent=$("scale").value+"×";
        if(id==="overlay-colour"){
          state[state.tensorOverlay?"stressColour":"arrowColour"]=$("overlay-colour").value;
          for(const option of $("overlay").options)
            option.setAttribute("aria-description",AnalyzerHelp.overlay(option.value,state));
        }
        if(id==="arrows"||id==="overlay-colour")explain();
        if(id==="arrows"){
          if(state.field==="T_flux")$("heat-flux").checked=$("arrows").checked;
          slices.sync();
        }
        if(id==="extrema"&&state.focus)select(state.focus);
        else draw();
        save();
      });
    }
    $("inspect").onchange=()=>select(state.parts[Number($("inspect").value)]);
    $("probe-form").onsubmit=e=>{
      e.preventDefault();
      if(!state.focus)return;
      const pos=["px","py","pz"].map(id=>Number($(id).value));
      if(state.focus.pair.skin)return queryProbe(state.focus,{position:pos});
      select(state.focus,AnalyzerPlot.nearest(state.focus.plot,pos));
    };
    $("sample-form").onsubmit=e=>{
      e.preventDefault();
      if(!state.focus)return;
      if(state.focus.pair.skin)return queryProbe(state.focus,{sample:$("sample").valueAsNumber});
      const sample=AnalyzerData.sample(state.focus.plot,$("sample").valueAsNumber);
      if(sample.error){
        $("sample-message").textContent=sample.error;
        $("sample-message").hidden=false;
        return;
      }
      select(state.focus,sample.index);
    };
    $("unpin").onclick=clearPin;
    $("prev").onclick=()=>{state.page--;renderPage();};
    $("next").onclick=()=>{state.page++;renderPage();};
    $("clear-cache").onclick=async()=>{
      $("clear-cache").disabled=true;
      try{
        await api("/cache",{method:"DELETE"});
        AnalyzerWire.clear();AnalyzerPlot.clearFrames();
        session?.clear();
        for(const v of state.views)delete v.layers;
        $("cache-result").textContent="Memory cache cleared. Manage disk cache in Storage → Settings.";
      }catch(error){$("cache-result").textContent=error.message;}
      finally{$("clear-cache").disabled=false;}
    };
    narrow.addEventListener("change",renderPage);
    // Recheck dependencies on returning to a tab. A visibility toggle itself
    // never calls the server when the decoded fields are resident.
    document.addEventListener("visibilitychange",async()=>{
      if(document.hidden)return;
      const store=cache;
      try{
        if([state.a,state.b].some(AnalyzerSources.temporary))await browser.refresh();
        if(!store||store!==cache)return;
        for(const role of active()){
          const item=state[role];
          const data=await api("/source/"+AnalyzerSources.key(item.id),{signal:store.signal});
          if(store!==cache)return;
          if(item.revision!==data.revision)throw new AnalyzerCache.Changed();
        }
      }catch(error){
        if(store&&store===cache&&!store.signal.aborted)invalidate(error.message);
        else if(!store)alert($("message"),error.message,true);
      }
    });
    new ResizeObserver(()=>draw()).observe($("plots"));
    addEventListener("pagehide",()=>{loadTask?.abort();clearTimeout(saveTimer);cancelAnimationFrame(animation);});
    addEventListener("pageshow",e=>{if(e.persisted&&!$("busy").hidden)blank("Loading cancelled.");});
    $("export").addEventListener("click",finishMotion);
    AnalyzerExport.bind(state,camera,display);
  }
  async function boot(){
    bind();
    const signal=start();
    try{
      const rows=await browser.refresh();
      if(signal.aborted)return;
      const expected=saved.get("source");
      const matches=rows.filter(row=>expected?row.id===expected:["case","stage","path"].every(k=>!saved.has(k)||row[k]===saved.get(k)));
      if(matches.length!==1){
        const msg=matches.length>1?"Multiple saved results. Select a source.":rows.length?"Source unavailable. Select a saved result.":"No saved results. Import a result package.";
        blank(msg);
        if(matches.length>1)browser.open("a",matches.length===rows.length?null:matches);
        return;
      }
      state.mode=["compare","difference"].includes(saved.get("mode"))?saved.get("mode"):"single";
      if(!compare()&&matches[0].solver==="OpenFOAM"&&saved.get("visible")!=="none")
        await AnalyzerProgress.show(matches[0].id,signal,saved.get("scope"),saved.getAll("region"),saved.get("field"),saved.has("plane"),saved.get("overlay"));
      if(signal.aborted)return;
      const getSource=id=>api("/source/"+AnalyzerSources.key(id),{signal});
      const [reference,second]=await Promise.all([
        getSource(matches[0].id),
        compare()&&saved.has("b")?getSource(saved.get("b")).then(data=>({data}),error=>({error})):null
      ]);
      if(signal.aborted)return;
      if(reference.id!==matches[0].id||!Array.isArray(reference.regions))throw Error("Reference source unavailable. Select a result again.");
      state.a=reference;
      if(compare()&&saved.has("b")){
        sources();
        if(second.error)throw second.error;
        const candidate=second.data;
        if(signal.aborted)return;
        if(candidate.id!==saved.get("b")||!Array.isArray(candidate.regions))throw Error("Candidate unavailable. Select B again.");
        state.b=candidate;
      }
      state.layout=["one","two"].includes(saved.get("layout"))?saved.get("layout"):"grid";
      $("renderer").value=saved.get("renderer")==="cpu"?"cpu":"auto";
      $("live-arrows").checked=saved.get("liveArrows")==="1";
      setRange(saved.get("range"));
      projection(saved.get("projection"));
      const alpha=saved.get("opacity");
      opacity(/^\d{1,3}$/.test(alpha)?Number(alpha):100);
      state.page=Math.max(0,parseInt(saved.get("page"),10)||0);
      state.scope=saved.get("scope")||"";
      state.field=saved.get("field")||"";
      state.overlay=saved.get("overlay")||"native";
      if(["dark","blue","white"].includes(saved.get("arrowColour")))state.arrowColour=saved.get("arrowColour");
      if(saved.get("stressColour")==="alternate")state.stressColour="alternate";
      state.side=saved.get("side")==="1"?1:0;
      state.selected=saved.getAll("region").map(id=>({id}));
      state.plane=arrayParam("plane",4);slices.read(saved);
      if(saved.has("show")){
        const flags=saved.get("show").split(",");
        for(const id of ["edges","extrema","arrows"])$(id).checked=flags.includes(id);
      }
      if(["sparse","auto","all"].includes(saved.get("density")))$("density").value=saved.get("density");
      if(saved.has("scale"))$("scale").value=saved.get("scale");
      $("scale-value").textContent=$("scale").value+"×";
      const deform=Number(saved.get("deform"));
      if(deform>=0&&deform<=10000)$("deform").value=String(deform);
      sources();setup(true,true);
    }catch(error){if(!signal.aborted)blank(error.message,true);}
    finally{booting=false;}
  }
  boot();
})();

