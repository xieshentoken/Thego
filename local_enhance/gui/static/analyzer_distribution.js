/* One statistical population per pane. Orbiting a selection only filters its
   signed global components. A local oblique section needs a fresh projection. */
"use strict";
const AnalyzerDistribution=(()=>{
  function orientation(m,flat){
    const n=[m[2],m[5],m[8]];
    const normal=n.findIndex((v,i)=>Math.abs(v)>.999999 && n.every((x,j)=>i===j||Math.abs(x)<1e-7));
    if(normal>=0)return {names:[..."XYZ"].filter((_,i)=>i!==normal)};
    if(flat)return {names:["U","V"],basis:[[m[0],m[3],m[6]],[m[1],m[4],m[7]]]};
    return {names:[..."XYZ"]};
  }
  function num(x){
    if(!x)return "0";
    if(Math.abs(x)<.001||Math.abs(x)>=1e5)return x.toExponential(2);
    return String(Number(x.toPrecision(4)));
  }
  function lines(summary){
    const {colour:c,unit,field,role,axes,quantity,axisUnit}=summary;
    const signed=x=>(role==="delta"&&x>0?"+":"")+num(x);
    const moment=d=>signed(d.mean)+" ± "+num(d.radius);
    const values=[["Colour",moment(c)+" "+unit,c]];
    if(role==="delta"){
      values.push(["Min / Max",signed(c.min)+" / "+signed(c.max)]);
      values.push(["Increase / decrease",c.positive.toFixed(1)+"% / "+c.negative.toFixed(1)+"%"]);
    }else if(field==="minimum")values.push(["P01 / Min",num(c.p01)+" / "+num(c.min)]);
    else if(field==="warp")values.push(["Peak to valley",num(c.max-c.min)+" "+unit]);
    else if(c.min<0||/^(S|E|gamma_|U[xyz]|normal|slice_normal)/.test(field))
      values.push(["Min / Max",num(c.min)+" / "+num(c.max)]);
    else values.push(["P99 / Max",num(c.p99)+" / "+num(c.max)]);
    if(summary.difference&&role!=="delta")values.push(["Within ±3σ",c.coverage.toFixed(1)+"%"]);
    if(quantity){
      values.push([(role==="delta"?"Δ ":"")+quantity,axisUnit]);
      for(const [key,stats] of Object.entries(axes))values.push([key+":",moment(stats),stats]);
    }
    return values;
  }
  function scope(s){
    return s.eye?"Visible area ≈":s.section?"Slice area":s.weight==="mm³"?"Volume":s.weight==="mm²"?"Area":"Equal weights";
  }
  function hint(s,d,key){
    const info=[scope(s)+" · "+s.count.toLocaleString("en")+" samples"+
      (s.weight==="Unavailable"?" · no physical weights":" · "+num(s.total)+" "+s.weight)];
    if(s.eye)info.push("Estimated from three depth tests per triangle and reference area. B − A uses A visibility.");
    if(d){
      const unit=key==="Colour"?s.unit:s.axisUnit;
      info.push("Population mean ± 3 standard deviations · "+unit,
        "Unclipped band ["+num(d.lower)+", "+num(d.upper)+"] · "+d.coverage.toFixed(2)+"% inside.",
        "Descriptive spread only. Physical extrema can lie outside this band.");
      if(key!=="Colour"){
        const i="UV".indexOf(key[0]);
        info.push(i>=0?"Local "+key+" ["+s.basis[i].map(num).join(", ")+"]": "Signed model component along +"+key[0]+".");
        if(s.quantity.startsWith("Normal"))info.push("Normal tensor component along this direction (dᵀ T d).");
      }
    }
    if(s.role==="delta")info.push("B − A at matched samples. Percentages use the full measure, including unchanged samples.");
    return info.join("\n");
  }
  function exported(s){
    return ["Mean ± 3σ · "+scope(s),...lines(s).map(([name,value])=>name+"  "+value)];
  }
  function create(api,el,draw){
    const cache=new Map(),pending=new Map();
    let surface=false,collapsed=false;
    function attach(view){
      if(view.distribution)return view.distribution;
      const root=el("section","ra-distribution"),head=el("div","ra-dist-head"),
        toggle=el("button","","Mean ± 3σ"),scopeButton=el("button"),rows=el("div","ra-dist-body");
      toggle.type=scopeButton.type="button";
      toggle.title="Show or hide statistics in all panes";
      toggle.onclick=()=>{collapsed=!collapsed;draw();};
      scopeButton.onclick=()=>{surface=!surface;draw();};
      new ResizeObserver(()=>{if(root.isConnected)draw();}).observe(root);
      head.append(toggle,scopeButton);root.append(head,rows);view.block.append(root);
      return view.distribution={root,toggle,scopeButton,rows};
    }
    function show(view,id,axes,body,data,error,difference){
      const ui=attach(view),{root,toggle,scopeButton,rows}=ui;
      if(ui.id===id && ui.data===data && ui.error===error && ui.fold===collapsed)return;
      Object.assign(ui,{id,data,error,fold:collapsed});
      toggle.setAttribute("aria-expanded",String(!collapsed));
      scopeButton.disabled=!!body.selection.plane;
      scopeButton.textContent=body.selection.plane?"Slice area":body.eye?"Visible area ≈":"Selection";
      scopeButton.title=body.selection.plane?"Weighted by cut area":body.eye?
        "Estimated visible area · switch all panes to selected regions":
        "All selected samples · switch all panes to estimated visible surface area";
      scopeButton.setAttribute("aria-pressed",String(!!body.eye));
      rows.hidden=collapsed;
      rows.replaceChildren();
      view.distributionSummary=null;
      root.dataset.status=error?"error":data?"ready":"loading";
      if(!data){
        const status=el("span","ra-dist-status",error?"Unavailable":"Calculating…");
        status.title=error||"Reading all samples in the selection";
        rows.append(status);return;
      }
      const summary=view.distributionSummary={...data,difference,field:body.selection.field,role:view.role,
        regions:body.regions,eye:body.eye,section:!!body.selection.plane,basis:body.basis,
        axes:Object.fromEntries(axes.filter(k=>data.axes[k]).map(k=>[k,data.axes[k]]))};
      const weight=scope(summary);
      if(!body.eye&&!body.selection.plane)scopeButton.textContent=weight==="Equal weights"?weight:"Selected "+weight.toLowerCase();
      for(const [label,value,d] of lines(summary)){
        const row=el("div","ra-dist-row");
        if(label.endsWith(":"))row.classList.add("ra-dist-axis");
        if(summary.quantity&&label.endsWith(summary.quantity))row.classList.add("ra-dist-quantity");
        row.append(el("span","",label),el("span","",value));
        row.title=hint(summary,d,label);
        rows.append(row);
      }
    }
    function update(views,cfg){
      const active=new Set();
      for(const view of views){
        const first=view.series[0],proj=view.frame?.proj;
        if(!first||!proj)continue;
        const {names,basis}=orientation(proj.m,!!first.request.plane&&cfg.slice?.mode==="2d");
        const eye=surface&&!first.request.plane?{matrix:Array.from(proj.m),center:proj.center,
          distance:proj.perspective?proj.distance:null,deform:cfg.deform}:undefined;
        const body={selection:first.request,revision:first.pair.revision,regions:view.series.map(p=>p.region.id),basis,eye};
        const key=JSON.stringify(body),difference=cfg.mode==="difference",id=key+names.join("")+difference;
        active.add(key);
        const record=cache.get(key);
        show(view,id,names,body,record?.data?.[view.role],record?.error||(record&&!record.data?.[view.role]?"No matched samples":null),difference);
        if(record||pending.has(key))continue;
        const controller=new AbortController();
        const timer=setTimeout(async()=>{
          try{
            const data=await api("/distribution",{body,signal:controller.signal});
            if(!controller.signal.aborted)cache.set(key,{data});
          }catch(e){
            if(!controller.signal.aborted)cache.set(key,{error:e.message});
          }finally{
            if(!controller.signal.aborted){
              pending.delete(key);
              if(cache.size>48)cache.delete(cache.keys().next().value);
              draw();
            }
          }
        },eye?250:35);
        pending.set(key,()=>{clearTimeout(timer);controller.abort();});
      }
      for(const [key,cancel] of pending)if(!active.has(key)){cancel();pending.delete(key);}
      for(const [key,record] of cache)if(record.error&&!active.has(key))cache.delete(key);
    }
    return {update,clear(){update([],{});cache.clear();}};
  }
  return {create,orientation,lines,exported};
})();
