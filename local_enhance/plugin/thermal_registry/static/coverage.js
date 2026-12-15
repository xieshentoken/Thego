/* A card can supply individual properties. Coverage never certifies a solve. */
const MaterialCoverage = (() => {
  const tasks = {
    steady:["Steady", "k"], transient:["Transient","k","rho","cp"],
    fluid:["Flow","k","rho","cp","mu"], radiation:["Radiation","emissivity"],
    elastic:["Elastic","E","nu","cte"], plastic:["Plastic","E","nu","cte","plastic"]
  };
  const groups = {
    Overview:["k","rho","cp","transient","elastic"],
    Thermal:["k","rho","cp","emissivity","kx","ky","kz","R_contact","thickness_mm"],
    Mechanical:["E","nu","cte","yield","strength","G","bulk","tensile","plastic"],
    Fluid:["mu","nu_kin","beta","psat","boiling","freezing"],
    Composite:["k_d","R_dc","d_um","porosity_max","rho_d","cp_d","k_sample","v_sample","E","nu","cte"]
  };
  const labels={rho:"ρ",cp:"Cp",emissivity:"ε",nu:"ν",cte:"CTE",mu:"μ",beta:"β",nu_kin:"ν kin",
    R_contact:"Rc",thickness_mm:"t",d_um:"d",porosity_max:"φ max",R_dc:"Rdc",transient:"Thermal",elastic:"Elastic"};
  const units={k:"W/mK",rho:"kg/m³",cp:"J/kgK",kx:"W/mK",ky:"W/mK",kz:"W/mK",mu:"Pa·s",
    E:"GPa",cte:"ppm/K",yield:"MPa",strength:"MPa",G:"GPa",bulk:"GPa",tensile:"MPa",plastic:"MPa",
    nu_kin:"m²/s",beta:"1/K",psat:"Pa",boiling:"K",freezing:"K",R_contact:"m²K/W",thickness_mm:"mm",
    k_d:"W/mK",rho_d:"kg/m³",cp_d:"J/kgK",R_dc:"m²K/W",d_um:"µm",k_sample:"W/mK"};
  const names={E:"Young’s modulus",nu:"Poisson’s ratio",cte:"Linear thermal expansion",k:"Conductivity",
    rho:"Density",cp:"Specific heat",emissivity:"Emissivity",mu:"Dynamic viscosity",plastic:"Plastic hardening",
    transient:"Transient heat transfer",elastic:"Linear thermal stress"};
  const title=k=>[names[k]||k,units[k]].filter(Boolean).join(" · ");
  function check(kind,props,task) {
    if((task==="fluid"&&kind!=="fluid")||(kind==="fluid"&&["elastic","plastic","radiation"].includes(task)))
      return {status:"N/A",reason:"Different phase"};
    const required=tasks[task].slice(1);
    const missing=required.filter(k=>!props[k]);
    
    if(required.includes("cte") && props.cte && (!props.cte.basis || props.cte.basis==="secant" && !props.cte.zero_K))
      missing.push("CTE basis / reference");
    if(!missing.length){
      const ranges=required.map(k=>props[k]).filter(Boolean).map(l=>{
        const t=(l.grid?.length?l.grid:l.points)?.map(p=>p[0]);
        return l.range_K||(t?.length?[Math.min(...t),Math.max(...t)]:null);
      }).filter(Boolean);
      if(ranges.length && Math.max(...ranges.map(r=>r[0]))>=Math.min(...ranges.map(r=>r[1])))
        return {status:"Partial",reason:"No shared temperature interval"};
      if(required.includes("cte")){
        const laws=[props.E,props.nu,props.cte];
        if(new Set(laws.map(l=>l.composite_max??null)).size>1 ||
            new Set(laws.map(l=>l.only_fraction).filter(v=>v!=null)).size>1)
          return {status:"Partial",reason:"Incompatible filler fractions"};
      }
    }
    return {status:!missing.length?"Ready":missing.length===required.length?"Missing":"Partial",
      reason:missing.length?"Needs "+missing.map(k=>labels[k]||k).join(", "):"Present · "+required.map(k=>labels[k]||k).join(", ")};
  }
  function badge(task,result) {
    const b=document.createElement("span");
    b.className="mc-badge";b.dataset.status=result.status;
    b.textContent=result.status;
    b.title=tasks[task][0]+" · "+result.reason;
    b.setAttribute("aria-label",b.title+" · "+result.status);
    return b;
  }
  function summary(law) {
    if(!law)return "—";
    if(law.value!=null)return typeof law.value==="number"?String(+law.value.toPrecision(6)):law.value;
    if(law.grid?.length)return law.axis==="fraction"?"f(T,Vd)":"f(T,c)";
    return law.kind==="hardening"?"Table":"f(T)";
  }
  function cell(td,k,law) {
    td.textContent=summary(law);
    const pts=law?.grid?.length?law.grid:law?.points;
    const temps=pts?.map(p=>p[0]);
    const range=law?.range_K||(temps?.length?[Math.min(...temps),Math.max(...temps)]:null);
    td.title=[title(k),law?.value??law?.kind??"No data",range?.join("–")&&range.join("–")+" K",law?.basis,
      law?.only_fraction!=null?"Vd "+law.only_fraction+" only":"",law?.source].filter(x=>x!==""&&x!=null).join(" · ");
  }
  function headers(row,group) {
    while(row.cells.length>1)row.deleteCell(1);
    for(const k of groups[group]){
      const h=document.createElement("th"),unit=document.createElement("small");
      h.scope="col";h.title=title(k);h.textContent=labels[k]||k;
      unit.textContent=units[k]||"";h.append(unit);row.append(h);
    }
  }
  function cells(tr,card,group,props) {
    for(const k of groups[group]){
      const td=tr.insertCell();
      if(card.remote){td.textContent="…";td.title="Inspect an approved revision";continue;}
      if(tasks[k]&&group==="Overview")td.append(badge(k,check(card.kind,props,k)));
      else cell(td,k,props[k]);
    }
  }
  function evidence(card) {
    const text=[card.name,card.category,card.description,card.evidence,...Object.values(card.laws||{}).map(l=>l.source)].join(" ");
    if(/估算|近似|参考|示算|estimate|illustrative|reference only|literature|approximation/i.test(text))return "Reference";
    return card.supplier?"Linked source":"Review source";
  }
  function details(container,card,props) {
    const grid=document.createElement("div");grid.className="mc-matrix";
    for(const [id,[name]] of Object.entries(tasks)) {
      const result=check(card.kind,props,id);
      if(result.status==="N/A")continue;
      const line=document.createElement("div");
      line.append(name,badge(id,result));grid.append(line);
    }
    container.append(grid);
    const info=document.createElement("small");
    info.textContent="Property coverage only · "+evidence(card);
    container.append(info);
    const missing=check(card.kind,props,card.kind==="fluid"?"fluid":"elastic");
    if(missing.status!=="Ready"){
      const p=document.createElement("p");
      p.textContent=(card.kind==="fluid"?"Flow":"Elastic")+" · "+missing.reason;
      container.append(p);
    }
    if(props.cte?.basis){
      const p=document.createElement("small");
      p.textContent="CTE · "+props.cte.basis+(props.cte.zero_K?" · "+props.cte.zero_K+" K":"");
      container.append(p);
    }
    if(/grease|TIM[12]|导热膏|导热垫|pad\b/i.test(card.name)){
      const p=document.createElement("p");
      p.textContent="Review the interface model, preload and shear response. Compression data alone cannot define a bonded layer.";
      container.append(p);
    }
    const dl=document.createElement("dl");dl.className="mc-values";
    for(const [k,l] of Object.entries(props)){
      const term=document.createElement("dt"),value=document.createElement("dd");
      term.textContent=labels[k]||k;term.title=title(k);cell(value,k,l);
      value.append(" "+(units[k]||""));dl.append(term,value);
    }
    container.append(dl);
  }
  function family(local,card){
    const index=new Map(local.map(c=>[c.id,c]));
    function root(c){
      const seen=new Set();
      while(c.based_on&&index.has(c.based_on)){
        if(seen.has(c.id))return null;
        seen.add(c.id);c=index.get(c.based_on);
      }
      return c.based_on||c.id;
    }
    const id=root(card);
    return local.filter(c=>c.id===card.id || (id && root(c)===id));
  }
  return {groups,tasks,check,cells,headers,details,family,summary,evidence};
})();
