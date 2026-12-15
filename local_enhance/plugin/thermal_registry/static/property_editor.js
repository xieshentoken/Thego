/* Material functions are validated and evaluated by the same backend used for assignment. */
const MaterialEditor=(()=>{
  const base="/api/plugins/thermal_registry";
  const post=body=>({method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  async function open(api,card,inspect=false){
    const {dialog,definitions,el,button,select}=MaterialMatrix;
    const units=await api(base+"/properties");
    const d=dialog(inspect?"Inspect properties":"Property editor","property-editor");
    const area=el("div","","prop-editor"),foot=el("footer"),output=el("div","","prop-report");
    output.setAttribute("role","status");
    const laws=card?definitions(card):{};
    delete laws.plastic;delete units.plastic;
    const groups={Thermal:["k","rho","cp","kx","ky","kz","emissivity","R_contact","thickness_mm"],
      Fluid:["mu","nu_kin","beta","boiling","freezing","psat"],Mechanical:["E","nu","cte","yield","strength","G","bulk","tensile"]};
    groups.Composite=Object.keys(units).filter(k=>!Object.values(groups).flat().includes(k));
    function row(...nodes){const r=el("div","","lib-row");r.append(...nodes);area.append(r);return r;}
    function input(label,value="",tag="input"){
      const ctl=el(tag,"","input");ctl.setAttribute("aria-label",label);ctl.placeholder=label;
      ctl.value=value??"";return ctl;
    }
    const name=input("Material name",card?.name),source=input("Source",card?.evidence);
    const phase=select("Phase",[["solid","Solid"],["fluid","Fluid"]]);phase.value=card?.kind||"solid";
    row(el("strong","General"),name,phase,el("strong","Sources"),source);
    const key=select("Property",[]);
    for(const [group,props] of Object.entries(groups)){
      const g=el("optgroup");g.label=group;
      for(const k of props)g.append(new Option(k+" · "+units[k],k));
      key.append(g);
    }
    key.value=Object.keys(laws)[0]||"k";
    const kind=select("Model",["constant","table","polynomial","power","exponential","grid","expression"].map(x=>[x,x]));
    const axis=select("Grid axis",[["fraction","Filler fraction"],["mass_fraction","Mass fraction"],["volume_fraction","Volume fraction"]]);
    const basis=select("CTE basis",[["","Choose CTE basis"],["instantaneous","Instantaneous"],["secant","Secant"]]);
    const zero=input("CTE reference K"),ref=input("Tref K"),min=input("Min K"),max=input("Max K");
    const txt=input("Values","","textarea"), hint=el("small"), temp=input("Read at K"),frac=input("Fraction");
    const graph=el("canvas");graph.width=1120;graph.height=190;
    const legend=el("p"),summary=el("p");
    row(key,kind,axis,basis,zero);row(ref,min,max);area.append(hint,txt);
    const tools=row(temp,frac);area.append(graph,legend,summary);
    const actions=el("div","","lib-row");foot.append(output,actions);d.append(area,foot);
    const tips={expression:"Use T and Tref in K · + − * / ** exp log sqrt · output in the selected unit",constant:"One value",table:"One row per point · T_K, value",grid:"One row per point · T_K, fraction, value",
      polynomial:"a0, a1, a2, a3 · powers of (T − Tref)",power:"a0, a1 · a0 (T/Tref)^a1",exponential:"a0, a1 · a0 exp(a1/T)"};
    function layout(){
      const k=kind.value, formula=["power","polynomial","exponential","expression"].includes(k);
      hint.textContent=tips[k];zero.hidden=basis.hidden=key.value!=="cte";ref.hidden=!formula||k==="exponential";
      min.hidden=max.hidden=!formula;axis.hidden=frac.hidden=k!=="grid";temp.hidden=k==="constant";
      graph.hidden=true;legend.textContent="";
    }
    let dirty=false,activeKey;
    function read(){
      sequence++;dirty=false;activeKey=key.value;
      const l=laws[key.value];axis.value=l?.axis||"fraction";kind.value=l?.kind||"constant";basis.value=l?.basis||"";
      zero.value=l?.zero_K??"";ref.value=l?.reference_K??"";min.value=l?.range_K?.[0]??"";max.value=l?.range_K?.[1]??"";
      txt.value=l?.expression??l?.value??(l?.points?.length?l.points.join("\n"):l?.grid?.length?l.grid.join("\n"):l?.coefficients?.join(",")||"");
      temp.value="";frac.value=l?.grid?.[0]?.[1]??"";
      summary.textContent="On card · "+Object.entries(laws).map(([k,m])=>k+" "+(m.value??m.kind)).join(" · ");
      layout();output.textContent=l?.source||"";
      if(l)preview(false);
    }
    function parse(){
      if(!dirty && laws[key.value])return laws[key.value];
      const n=s=>{if(!String(s).trim()||!Number.isFinite(+s))throw Error("Enter valid numbers.");return +s;};
      const model=kind.value,l={kind:model};
      if(model==="constant")l.value=n(txt.value);
      else if(["table","grid"].includes(model)) l[model==="grid"?"grid":"points"]=txt.value.trim().split(/\r?\n/).map(s=>s.trim().split(/\s*[,;\t]\s*| +/).map(n));
      else{
        if(model==="expression")l.expression=txt.value.trim();
        else l.coefficients=txt.value.trim().split(/\s*[,;\t]\s*| +/).map(n);l.range_K=[n(min.value),n(max.value)];
        if(model!=="exponential")l.reference_K=n(ref.value);
      }
      if(model==="grid")l.axis=axis.value;
      const previous=laws[key.value];
      if(previous?.composite_max!=null)l.composite_max=previous.composite_max;
      if(previous?.only_fraction!=null)l.only_fraction=previous.only_fraction;
      if(model==="polynomial" && previous?.measured?.length)l.measured=previous.measured;
      if(key.value==="cte"){
        if(!basis.value)throw Error("Choose CTE basis.");
        l.basis=basis.value;if(l.basis==="secant")l.zero_K=n(zero.value);
      }
      return l;
    }
    let sequence=0;
    async function preview(commit){
      const seq=++sequence,k=key.value;
      try{
        const law=parse(),query=new URLSearchParams();
        if(temp.value&&!temp.hidden)query.set("temperature",temp.value);
        if(!frac.hidden)query.set("fraction",frac.value);
        const data=await api(base+"/properties/"+k+"?"+query,post(law));
        if(seq!==sequence)return;
        if(commit){dirty=false;laws[k]=law;summary.textContent="On card · "+Object.keys(laws).join(", ");}
        output.textContent=(commit?"Updated "+k+" in draft. ":"")+(data.value!=null?k+" = "+data.value+" "+units[k]:"")+(law.only_fraction!=null?" · Vd = "+law.only_fraction+" only":"")+(law.source?" · "+law.source:"");
        graph.hidden=!data.points.length;
        if(data.points.length){
          const p=data.points,ys=p.map(r=>r[1]),lo=Math.min(...ys),hi=Math.max(...ys),ctx=graph.getContext("2d");
          ctx.clearRect(0,0,1120,190);ctx.beginPath();ctx.strokeStyle=getComputedStyle(key).color;ctx.lineWidth=3;
          ys.forEach((y,i)=>ctx.lineTo(8+1104*i/(p.length-1),178-160*(y-lo)/(hi-lo||1)));ctx.stroke();
          legend.textContent=p[0][0]+"–"+p.at(-1)[0]+" K · "+lo.toPrecision(6)+"–"+hi.toPrecision(6)+" "+units[k];
        }
      }catch(e){if(seq===sequence)output.textContent=e.message;}
    }
    button(tools,"Preview",()=>preview(false));
    for(const field of [kind,txt,ref,min,max,basis,zero,axis])field.oninput=()=>{
      sequence++;dirty=true;graph.hidden=true;legend.textContent="";
      output.textContent="Unsaved property. Add or update before switching.";
    };
    kind.onchange=layout;
    key.onchange=()=>{
      if(dirty&&!window.confirm("Discard the edits to "+activeKey+" and switch properties?")){key.value=activeKey;return;}
      read();
    };
    if(inspect)for(const c of [name,source,phase,kind,txt,ref,min,max,basis,zero,axis])c.disabled=true;
    else{
      const degree=select("Fit degree",[[1,"Linear"],[2,"Quadratic"],[3,"Cubic"]]);
      tools.append(degree);
      button(tools,"Fit table",async()=>{
        const k=key.value;
        try{
          const raw=parse();
          if(raw.kind!=="table")throw Error("Enter or select a temperature table first.");
          const data=await api(base+"/fit/"+k+"?degree="+degree.value,post(raw));
          const result="Maximum relative error "+(100*data.report.max_relative).toPrecision(4)+"% · RMS "+data.report.rms.toPrecision(5);
          if(k!==key.value||!window.confirm(result+". Keep the measured points and apply the fitted polynomial?"))return;
          laws[k]={...data.law,basis:raw.basis,zero_K:raw.zero_K};read();summary.textContent+=" · "+result;
        }catch(e){output.textContent=e.message;}
      });
      const viscosity=button(tools,"Derive μ",async()=>{
        try{
          if(dirty || !laws.rho || !laws.nu_kin)throw Error("Add or update rho and nu_kin on this fluid card first.");
          const seq=++sequence;
          const data=await api(base+"/derive-mu",post({rho:laws.rho,nu_kin:laws.nu_kin}));
          if(seq!==sequence)return;
          const result=data.law.kind==="constant"?data.law.value+" Pa·s":data.law.points.length+" points · max sampled error "+(100*data.max_relative).toPrecision(3)+"%";
          if(!window.confirm("Use μ = ρ × nu_kin at the same temperature? "+result+". This replaces μ in this draft."))return;
          laws.mu=data.law;key.value="mu";read();
        }catch(e){output.textContent=e.message;}
      });
      phase.onchange=()=>{viscosity.hidden=phase.value!=="fluid";};phase.onchange();
      button(tools,"Add / update property",()=>preview(true));
      button(tools,"Remove",()=>{delete laws[key.value];read();});
      button(actions,"Save material",async()=>{
        try{
          const draft={name:name.value,evidence:source.value,kind:phase.value,laws,
            category:card?.category||"",description:card?.description||"",based_on:card?.id||null,
            plastic:card?.plastic||[],recipe:card?.recipe||{}};
          if(dirty)draft.laws[key.value]=parse();
          d.inert=true;
          const result=await api(base+"/profiles",post(draft));
          d.close();document.dispatchEvent(new CustomEvent("material-saved",{detail:result}));
        }catch(e){output.textContent=e.message;}finally{d.inert=false;}
      }).classList.add("primary");
    }
    read();
  }
  return {open};
})();
