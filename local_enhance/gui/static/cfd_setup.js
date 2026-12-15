/* Case-local CFD wizard. The existing workflow owns job polling and solver controls. */
const CfdSetup = (() => {
  const text=(tag,value,cls)=>{
    const node=document.createElement(tag);
    node.textContent=value;
    if(cls) node.className=cls;
    return node;
  };
  const num=(key,label,value="",min="")=>`<label>${label}<input class="input" type="number" step="any" name="${key}" value="${value}" min="${min}" required></label>`;
  const vector=(key,label)=>`<div class="caption">${label}</div><div class="cfd-fields cfd-vector">${["X","Y","Z"].map((v,i)=>num(key+i,v)).join("")}</div>`;
  const markup=`
    <header><h2 id="cfd-heading">CFD Setup</h2><span id="cfd-study" class="caption"></span>
      <div class="cfd-spacer"></div><button id="cfd-close" class="act">Close</button></header>
    <nav aria-label="CFD setup steps">
      <button>1 · Model</button><button>2 · Boundaries</button><button>3 · Mesh</button><button>4 · Check</button>
    </nav>
    <div class="cfd-main">
      <div class="cfd-scene">
        <div class="cfd-line"><span class="caption" id="cfd-view-title">STEP geometry</span>
          <div class="cfd-spacer"></div><button id="cfd-reset" class="act sm">Fit view</button></div>
        <canvas aria-label="3D geometry and mesh"></canvas>
        <p class="caption" id="cfd-hint">Drag to orbit · Shift to pan · Scroll to zoom</p>
      </div>
      <div class="cfd-form">
        <section>
          <h3>Study &amp; heat sources</h3>
          <div class="cfd-fields">
            <label>Study type<select class="select" name="study_type">
              <option value="standalone">Standalone CFD</option><option value="optimization">Optimisation baseline</option></select></label>
            <label>Cooling<select class="select" name="mode">
              <option value="natural-convection">Natural convection</option><option value="radiation">Natural + radiation</option>
              <option value="forced-air">Forced air</option><option value="liquid">Liquid</option></select></label>
          </div>
          <p class="caption" id="cfd-kind"></p>
          <p class="caption">Saved STEP materials · Power and emissivity edits apply to this study only.</p>
          <div class="cfd-scroll"><table><thead><tr><th>Part / source</th><th>k (W/m·K)</th><th>Power (W)</th><th>ε</th></tr></thead>
            <tbody id="cfd-parts"></tbody></table></div>
          <div class="cfd-line"><b id="cfd-power"></b><div class="cfd-spacer"></div><button class="act" id="cfd-geometry">Check geometry</button></div>
          <p id="cfd-model-info" class="caption"></p>
          <div class="cfd-group"><h3>Templates</h3><div class="cfd-line">
            <button class="act" id="cfd-copy">Copy current study</button><button class="act" id="cfd-export">Save JSON</button>
            <button class="act" id="cfd-import">Load JSON</button><input type="file" accept=".json" id="cfd-file" hidden>
          </div><p class="caption">Templates use the current STEP materials. Recheck the domain and ports after loading.</p></div>
        </section>
        <section hidden>
          <h3>Fluid domain</h3>
          <div class="cfd-fields"><label>Volume<select class="select" name="domain"></select></label>
            ${num("temperature_C","Temperature (°C)",25,-273.149)}</div>
          <details id="cfd-box"><summary>Domain bounds · mm</summary>${vector("lo","Lower corner")}${vector("hi","Upper corner")}</details>
          <div id="cfd-channel" hidden>
            <p class="caption">Clip a single sealed duct between its two openings. Confirm the extracted volume and coolant.</p>
            <div class="cfd-fields">${num("k","k (W/m·K)")}${num("rho","Density (kg/m³)")}${num("cp","Cp (J/kg·K)")}${num("viscosity_Pa_s","Viscosity (Pa·s)")}</div>
          </div>
          <button id="cfd-domain" class="act">Preview domain</button>
          <div class="cfd-group" id="cfd-gravity">${vector("g","Gravity (m/s²)")}<p class="caption">Closed, isothermal exterior walls at ambient temperature.</p></div>
          <div class="cfd-group" id="cfd-ports" hidden>
            <h3>Flow boundaries</h3>
            <div class="cfd-fields"><label>Pick on model<select class="select" name="pick"><option value="inlet">Inlet</option><option value="outlet">Outlet</option></select></label></div>
            <label>Inlet · green<select class="select" name="inlet"></select></label>
            <label>Outlet · orange<select class="select" name="outlet"></select></label>
            <p class="caption">Face centre in mm · area in mm²</p>
            <div id="cfd-air" class="cfd-fields">${num("speed","Inlet speed (m/s)",1,0)}</div>
            <div id="cfd-liquid" class="cfd-fields">${num("flow","Flow (L/min)",1,0)}${num("pressure","Outlet gauge (Pa)",0)}
              <label>Flow model<select name="regime" class="select"><option>SST</option><option>kEpsilon</option><option>laminar</option></select></label>
              ${num("intensity","Turbulence (%)",5,0)}</div>
            <div id="cfd-circuits"></div>
          </div>
        </section>
        <section hidden>
          <h3>Mesh sizing · mm</h3>
          <label>Cell family<select class="select" name="family"><option value="tet">Shared tetrahedra</option>
            <option value="hex">Structured hexahedra</option><option value="prism">Layered triangular prisms</option></select></label>
          <div id="cfd-layers" hidden><p class="caption">Standalone axis-aligned rectangular blocks only, below 100,000 cells. Grading concentrates layers at both ends. The finest size applies to matching edges. No FEM transfer or local box.</p>
            <div class="cfd-fields">
              <label>Layer normal<select class="select" name="axis"><option>z</option><option>x</option><option>y</option></select></label>
              ${num("layers","Minimum layers",8,2)}${num("grading","End grading (0.02–1)",.25,.02)}
            </div>
          </div>
          <p class="caption">Presets scale from the saved STEP mesh size. Review thin layers and narrow passages.</p>
          <div class="cfd-fields">
            <label>Preset<select class="select" name="preset"><option>Coarse</option><option selected>Medium</option><option>Fine</option><option>Custom</option></select></label>
            ${num("max_mm","Global maximum","",0)}${num("min_mm","Global minimum","",0)}
            ${num("fluid_mm","Fluid","",0)}${num("thin_mm","Thin layers","",0)}
          </div>
          <label class="cfd-check"><input type="checkbox" name="local"> Local refinement box</label>
          <div id="cfd-refine" hidden>${vector("a","Lower corner")}${vector("b","Upper corner")}${num("gap_mm","Refined size","",0)}</div>
          <div id="cfd-cost" class="caption"></div>
          <button class="act" id="cfd-save-mesh">Save JSON template</button>
          <div id="cfd-confirm" class="cfd-group" hidden></div>
          <label id="cfd-reuse" class="cfd-check" hidden><input type="checkbox" name="reuse"> Reuse accepted mesh in a new study</label>
        </section>
        <section hidden>
          <h3>Mesh inspection</h3>
          <div class="cfd-fields">
            <label>Region<select name="region" class="select"></select></label>
            <label>View<select name="view" class="select"><option value="">Surface</option><option value="x">X section</option>
              <option value="y">Y section</option><option value="z">Z section</option><option value="worst">Lowest quality cells</option><option value="flagged">Non-orthogonal faces (&gt;70°)</option></select></label>
          </div>
          <label id="cfd-cut" hidden>Section position<input name="offset" type="range" min="1" max="99" value="50"></label>
          <label class="cfd-check"><input type="checkbox" name="color"> Tetrahedron mean ratio · red 0 → blue 1</label>
          <p id="cfd-element" class="caption"></p>
          <button class="act" id="cfd-focus" hidden>Refine around this location</button>
          <button class="act" id="cfd-check">Check mesh</button>
          <div id="cfd-quality"></div>
        </section>
      </div>
    </div>
    <footer><div class="caption" role="status"></div><button class="act" id="cfd-back">Back</button>
      <button class="act primary" id="cfd-next">Continue</button></footer>`;

  function mount({api,refresh,context,savedSetup}) {
    const dlg=document.createElement("dialog");
    dlg.id="cfd-setup"; dlg.setAttribute("aria-labelledby","cfd-heading");
    dlg.innerHTML=markup;
    document.body.append(dlg);
    const id=k=>dlg.querySelector("#cfd-"+k), f=k=>dlg.querySelector('[name="'+k+'"]');
    const sections=[...dlg.querySelectorAll("section")], tabs=[...dlg.querySelectorAll("nav button")];
    const msg=dlg.querySelector("[role=status]"), next=id("next");
    let selected, state, saved, geometry, mesh, page=0, ready, checked, lock=false, session=0, domainStamp, target;
    const numbers=k=>[0,1,2].map(i=>number(k+i));
    const number=k=>{
      const el=f(k);
      if(!el.checkValidity() || !Number.isFinite(el.valueAsNumber)) throw Error("Check "+el.parentElement.textContent.trim()+".");
      return el.valueAsNumber;
    };
    const assign=(k,v)=>v.forEach((x,i)=>{f(k+i).value=+x.toPrecision(8);});
    const mode=()=>f("mode").value, liquid=()=>mode()==="liquid", ports=()=>liquid()||mode()==="forced-air";
    const channel=()=>f("domain").value==="channel";
    const domainName=()=>channel()?"Generated channel":f("domain").value==="box"?"Generated air enclosure":
      saved.parts.find(r=>String(r.id)===f("domain").value)?.name;
    const say=(s,error=false)=>{msg.textContent=s;msg.dataset.error=String(error);};
    const url=path=>"/api/cht-workflow/"+encodeURIComponent(selected)+"/setup"+path;
    const post=(path,body)=>api(url(path),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    let viewer;
    const fluids=()=>saved.parts.filter(p=>p.role==="fluid");
    const extras=()=>liquid()?fluids().slice(1):[];
    function portsFor(name,prefix="") {
      const pairs={};
      for(const key of ["inlet","outlet"]) {
        const s=geometry.surfaces.find(s=>s.id===Number(f(prefix+key).value));
        if(!s || s.owners.length!==1 || s.owners[0]!==name) throw Error("Select the "+key+" face for "+name+" in Boundaries.");
        pairs[key]={center_mm:s.center_mm,area_mm2:s.area_mm2};
      }
      if(f(prefix+"inlet").value===f(prefix+"outlet").value) throw Error(name+" needs two distinct port faces.");
      return pairs;
    }
    function fillPorts(name,prefix="") {
      const surfaces=geometry.surfaces.filter(s=>s.owners.length===1 && s.owners[0]===name);
      for(const key of ["inlet","outlet"]) {
        f(prefix+key).replaceChildren(new Option("Select a face",""),...surfaces.map(s=>
          new Option("#"+s.id+" · "+s.center_mm.map(v=>+v.toFixed(4)).join(", ")+" · "+(+s.area_mm2.toPrecision(6))+" mm²",s.id)));
      }
      return surfaces.length;
    }
    function extraFields() {
      const area=id("circuits");
      area.replaceChildren();
      if(!extras().length)return;
      area.append(text("p","Separate laminar loops · constant coolants · fewer than 100,000 cells in total. Choose additional faces by centre and area.","caption"));
      for(const [i,r] of extras().entries()) {
        const p="loop"+i;
        const group=text("div","","cfd-group");
        group.append(text("h3","Circuit "+(i+2)+" · "+r.name));
        group.insertAdjacentHTML("beforeend",`
          <label>Inlet<select class="select" name="${p}inlet"></select></label>
          <label>Outlet<select class="select" name="${p}outlet"></select></label>
          <div class="cfd-fields">${num(p+"temp","Inlet (°C)",25,-273.149)}
            ${num(p+"flow","Flow (L/min)",1,0)}${num(p+"pressure","Outlet gauge (Pa)",0)}</div>`);
        area.append(group);fillPorts(r.name,p);
      }
    }
    function busy(on) {
      lock=on;
      dlg.querySelector(".cfd-main").inert=on;
      dlg.querySelector("nav").inert=on;
      next.disabled=id("back").disabled=on;
    }
    async function run(action) {
      if(lock) return;
      const stamp=session;
      busy(true);
      try { await action(); }
      catch(e) { if(stamp===session) say(e.message,true); }
      finally { if(stamp===session) busy(false); }
    }
    function invalidate() {
      ready=null;id("confirm").hidden=true;
      if(page===2) next.textContent="Review inputs";
    }
    function bounds() {
      const rows=saved.parts;
      return [0,3].map(t=>[0,1,2].map(i=>(t?Math.max:Math.min)(...rows.map(r=>r.bounds_mm[t+i]))));
    }
    function preset() {
      const scale={Coarse:1.6,Medium:1,Fine:.55}[f("preset").value];
      if(!scale) return;
      const h=saved.size*scale;
      for(const [k,v] of Object.entries({max_mm:1,min_mm:.1,fluid_mm:.5,thin_mm:.4,gap_mm:.25})) f(k).value=+(v*h).toPrecision(6);
    }
    function domain() {
      const box=channel()||f("domain").value==="box";
      return {fluid_body:box?null:domainName(),channel:channel(),enclosure:box?{lo_mm:numbers("lo"),hi_mm:numbers("hi")}:null};
    }
    function settings() {
      const current=domain();
      if(domainStamp!==JSON.stringify(current)) throw Error("Preview the fluid domain in Boundaries first.");
      const powers={},emissivities={};
      for(const r of saved.parts) {
        for(const [key,values] of [["p",powers],["e",emissivities]]) {
          const el=f(key+r.id);
          if(el && el.value!=="") Object.defineProperty(values,r.name,{value:number(key+r.id),enumerable:true});
        }
      }
      const sizing={};
      for(const k of ["max_mm","min_mm","fluid_mm","thin_mm"]) sizing[k]=number(k);
      if(f("family").value!=="tet") Object.assign(sizing,{family:f("family").value,layer_axis:f("axis").value,layers:number("layers"),grading:number("grading")});
      if(f("local").checked) Object.assign(sizing,{gap_mm:number("gap_mm"),gap_lo_mm:numbers("a"),gap_hi_mm:numbers("b")});
      const d={...current,powers,emissivities,mesh:sizing,mode:mode(),study_type:f("study_type").value,
        temperature_C:number("temperature_C"),gravity:ports()?[0,0,0]:numbers("g")};
      if(ports()) Object.assign(d,portsFor(domainName()));
      if(extras().length) d.circuits=Object.fromEntries(extras().map((r,i)=>{
        const p="loop"+i;
        return [r.name,{...portsFor(r.name,p),temperature_C:number(p+"temp"),flow_L_min:number(p+"flow"),outlet_gauge_Pa:number(p+"pressure")}];
      }));
      if(liquid()) {
        Object.assign(d,{flow_L_min:number("flow"),outlet_gauge_Pa:number("pressure"),regime:f("regime").value,
          turbulence_intensity:number("intensity")/100});
        if(channel()) d.channel_properties=Object.fromEntries(["k","rho","cp","viscosity_Pa_s"].map(k=>[k,number(k)]));
      } else if(ports()) d.inlet_velocity_m_s=number("speed");
      return d;
    }
    function partTable() {
      const table=id("parts");
      table.replaceChildren();
      for(const r of saved.parts) {
        const tr=table.insertRow(), c=tr.insertCell(), m=r.material;
        c.textContent=r.name;
        c.append(text("small",(r.role||"Unassigned")+" · "+r.source));
        const k=tr.insertCell();k.textContent=m.k??m.k_Cu??"—";
        k.title="ρ "+(m.rho??m.rho_Cu??"—")+" kg/m³ · Cp "+(m.cp??m.cp_Cu??"—")+" J/kg·K";
        for(const [key,v,allowed] of [["p",r.power_W,["chip","fixed"].includes(r.role)],["e",m.emissivity,r.role!=="fluid"]]) {
          const cell=tr.insertCell();
          if(!allowed){cell.textContent="—";continue;}
          const el=document.createElement("input");
          el.type="number";el.min=0;el.step="any";el.name=key+r.id;el.className="input";el.value=v??"";
          el.setAttribute("aria-label",r.name+(key==="p"?" power":" emissivity"));
          if(key==="e") el.max=1;
          cell.append(el);
        }
      }
      total();
    }
    function total() {
      const value=saved.parts.reduce((sum,r)=>sum+Number(f("p"+r.id)?.value||0),0);
      id("power").textContent="Total · "+Number(value.toPrecision(8))+" W";
    }
    function modes() {
      const multi=fluids().length>1;
      if(multi) {
        f("mode").value="liquid";f("study_type").value="standalone";f("regime").value="laminar";
      }
      for(const k of ["mode","study_type","regime","domain"]) f(k).disabled=multi;
      f("intensity").parentElement.hidden=multi;
      id("kind").textContent=f("study_type").value==="standalone"?"Use the assigned materials without optimisation.":"Requires a passive copper design region and a powered chip.";
      const options=saved.parts.filter(r=>r.role==="fluid").map(r=>new Option(r.name,String(r.id)));
      if(!options.length) options.push(liquid()?new Option("Extract channel from solids","channel"):new Option("Generate air enclosure","box"));
      f("domain").replaceChildren(...options);
      id("channel").hidden=!channel();id("box").hidden=!!f("domain").value.match(/^\d+$/);
      id("gravity").hidden=ports();id("ports").hidden=!ports();
      id("liquid").hidden=!liquid();id("air").hidden=liquid();
      f("temperature_C").parentElement.firstChild.textContent=ports()?"Inlet (°C)":"Ambient (°C)";
      if(channel()) id("box").open=true;
    }
    function redraw() {
      if(!geometry || page===3) return;
      let box=null;
      if(page===2&&f("local").checked) {
        try {box=[numbers("a"),numbers("b")];} catch {box=null;}
      }
      viewer.geometry(geometry,domainName(),Number(f("inlet").value),Number(f("outlet").value),box,ports());
    }
    function pick(face) {
      if(page!==1||!ports()) return;
      const key=f("pick").value;
      if(+f(key==="inlet"?"outlet":"inlet").value===face) {say("Inlet and outlet must be distinct.",true);return;}
      f(key).value=face;
      f("pick").value=key==="inlet"?"outlet":"inlet";
      invalidate();redraw();say("Selected "+key+" · face "+face);
    }
    async function inspect(includeDomain) {
      const request=includeDomain?domain():{};
      const stamp=session;
      say("Checking STEP volumes and exterior faces…");
      const model=await post("/geometry",request);
      if(stamp!==session) return;
      geometry=model;invalidate();
      domainStamp=includeDomain?JSON.stringify(request):null;
      const exterior=fillPorts(domainName());
      extraFields();
      f("pick").value="inlet";
      id("model-info").textContent=saved.parts.length+" STEP bodies · "+geometry.surfaces.length+" CAD faces · volumes checked";
      id("view-title").textContent=includeDomain?"Fluid domain · "+domainName():"STEP geometry";
      redraw();
      say(includeDomain?exterior+" exterior faces · "+(ports()?"Select inlet and outlet.":"Closed enclosure."):"Geometry checked.");
    }
    function estimate() {
      const el=id("cost");
      try {
        const h=number("max_mm"), fluid=number("fluid_mm"),thin=number("thin_mm");
        const solids=saved.parts.filter(p=>p.role!=="fluid");
        const volume=solids.reduce((s,p)=>s+p.volume_mm3,0);
        const box=domain().enclosure;
        const flow=box?Math.max(0,box.hi_mm.reduce((v,x,i)=>v*(x-box.lo_mm[i]),1)-volume):fluids().reduce((sum,p)=>sum+p.volume_mm3,0);
        let count=(flow||0)/fluid**3;
        for(const p of solids) count+=p.volume_mm3/(["chip","tim1"].includes(p.role)?thin:h)**3;
        if(f("local").checked) count+=numbers("b").reduce((v,x,i)=>v*Math.max(0,x-numbers("a")[i]),1)/number("gap_mm")**3;
        if(f("family").value!=="tet") {
          const dim="xyz".indexOf(f("axis").value);
          const blocks=saved.parts.reduce((sum,p)=>sum+[0,1,2].reduce((v,i)=>v*Math.max(i===dim?number("layers"):2,
            Math.ceil((p.bounds_mm[i+3]-p.bounds_mm[i]-1e-6)/Math.min(h,fluid,thin))),1),0);
          count=blocks*(f("family").value==="prism"?2:1)/6;
        }
        const n=Math.ceil(count*6);
        el.textContent=Number.isFinite(n)&&n>0?"Rough scale · "+n.toLocaleString()+" cells · "+(n<100000?1:4)+(n<100000?" rank · ":" ranks · ")+
          Math.ceil(n*4000/1e6)+" MB RAM · "+Math.ceil(n*2000/1e6)+" MB disk. Approx. 4/2 kB per cell plus runtime overhead. "+(f("family").value==="tet"?"Assumes 6 tets per cube and counts the local box in full.":"Estimate based on STEP block dimensions.")+" Geometry and iterations may change this substantially.":"";
      } catch {el.textContent="";}
    }
    function family() {
      const block=f("family").value!=="tet";
      id("layers").hidden=!block;
      f("local").disabled=block;
      if(block)f("local").checked=false;
      id("refine").hidden=!f("local").checked;
    }
    function show(step) {
      page=step;
      sections.forEach((s,i)=>{s.hidden=i!==step;tabs[i].setAttribute("aria-pressed",String(i===step));});
      id("back").hidden=step===0;id("refine").hidden=!f("local").checked;
      next.hidden=false;
      next.textContent=["Boundaries","Mesh sizing",ready?"Generate mesh":"Review inputs",state?.mesh_accepted?"Study setup":"Accept mesh"][step];
      id("hint").textContent=step===1&&ports()?"Click a fluid face · drag to orbit · scroll to zoom":"Drag to orbit · Shift to pan · Scroll to zoom";
      dlg.querySelector(".cfd-form").scrollTop=0;
      if(step===2) {family();estimate();}
      if(step!==3) {
        id("view-title").textContent=step===0?"STEP geometry":"Fluid domain · "+domainName();
        if(geometry) redraw(); else viewer.clear();
      }
      else next.hidden=!checked&&!state.mesh_accepted;
    }
    async function to(step) {
      say("");
      if(step===3) {
        show(3);await quality();await meshPreview();
        const warning=id("quality").querySelector(".cfd-info")?.dataset.verdict;
        if(warning && warning!=="PASS")say(warning+" · Review the region checks below.",true);
        return;
      }
      if(!geometry) await inspect(false);
      if(step>=1 && domainStamp!==JSON.stringify(domain())) {
        show(1);await inspect(true);
      }
      if(step===2) settings();
      show(step);
    }
    async function review() {
      const draft=settings();
      const stamp=session;
      const data=await post("/preview",draft);
      if(stamp!==session) return;
      const spec=data.operating;
      const info=id("confirm");info.replaceChildren(text("h3","Confirm inputs"));
      const lines=[f("mode").selectedOptions[0].text+" · "+draft.temperature_C+" °C · "+id("power").textContent];
      if(liquid()) lines.push(spec.fluid_label+" · "+spec.flow_L_min+" L/min · "+spec.regime,
        "ρ "+spec.density_kg_m3+" kg/m³ · Cp "+spec.cp_J_kgK+" J/kg·K · k "+spec.k_W_mK+" W/m·K · μ "+spec.viscosity_Pa_s+" Pa·s");
      if(ports()) lines.push("Inlet "+f("inlet").selectedOptions[0].text,"Outlet "+f("outlet").selectedOptions[0].text);
      for(const [i,loop] of (spec.circuits||[]).entries()) {
        lines.push("Circuit "+(i+2)+" · "+loop.fluid_body+" · "+loop.flow_L_min+" L/min · "+(loop.inlet_K-273.15).toFixed(2)+" °C · "+loop.outlet_gauge_Pa+" Pa",
          loop.fluid_label+" · ρ "+loop.density_kg_m3+" kg/m³ · Cp "+loop.cp_J_kgK+" J/kg·K · k "+loop.k_W_mK+" W/m·K · μ "+loop.viscosity_Pa_s+" Pa·s",
          "Inlet "+f("loop"+i+"inlet").selectedOptions[0].text,"Outlet "+f("loop"+i+"outlet").selectedOptions[0].text);
      }
      for(const line of [...lines,...spec.notes]) info.append(text("p",line,"caption"));
      info.hidden=false;
      ready={draft,expected:data.confirmation};
      next.textContent=f("reuse").checked?"Reuse mesh":"Generate mesh";
      say("Only the mesh will be prepared. Review it before starting CFD.");
      info.scrollIntoView({block:"nearest"});
    }
    async function quality() {
      const study=state.id,stamp=session;
      say("Checking region reports and mesh identity…");
      const q=await api(url("/"+study+"/check"));
      if(stamp!==session||state.id!==study) return;
      const area=id("quality"),summary=text("div",q.verdict+" · "+q.cells.toLocaleString()+" cells · "+q.ranks.length+(q.ranks.length===1?" rank":" ranks"),"cfd-info");
      summary.dataset.verdict=q.verdict;
      summary.append(text("p",q.wet_faces.toLocaleString()+" wet faces · "+(+q.wet_area_mm2.toPrecision(6))+" mm²"));
      for(const [k,v] of Object.entries(q.port_area_m2))summary.append(text("p",k+" · "+(+(v*1e6).toPrecision(6))+" mm²"));
      const wrap=text("div","","cfd-scroll"),table=document.createElement("table"),head=table.createTHead().insertRow();
      for(const title of ["Region","Cells","Max °","Mean °",">70° faces","Skew","Aspect","Min m³","Connected sets"]) head.append(text("th",title));
      const body=table.createTBody();
      for(const [name,r] of Object.entries(q.regions)) {
        const row=body.insertRow(),button=text("button",state.binding.names[name]?.name||name,"act sm");
        button.onclick=()=>run(async()=>{f("region").value=name;f("view").value="worst";await meshPreview();});
        const title=row.insertCell();title.append(button);
        if(r.severe_faces>0) {
          const flagged=text("button","Locate >70°","act sm");
          flagged.onclick=()=>run(async()=>{f("region").value=name;f("view").value="flagged";await meshPreview();});
          title.append(flagged);
        }
        for(const value of [r.cells,r.non_ortho,r.average,r.severe_faces??0,r.skew,r.aspect,r.min_volume_m3,r.components])
          row.insertCell().textContent=value==null?"—":+value.toPrecision(5);
      }
      wrap.append(table);
      area.replaceChildren(summary,wrap,text("p","Angles show non-orthogonality. Select a region to locate its lowest mean-ratio cells.","caption"));
      for(const line of [...q.errors,...q.warnings]) area.append(text("p",line,"caption"));
      checked=q.verdict==="FAIL"?null:{study,fingerprint:q.fingerprint};
      next.hidden=!checked;
      next.textContent=state.mesh_accepted?"Study setup":q.verdict==="WARNING"?"Accept with warnings":"Accept mesh";
      say(q.errors[0]||q.warnings[0]||"Mesh checks passed.",!!q.errors.length);
    }
    async function meshPreview() {
      const axis=f("view").value, params=new URLSearchParams(),stamp=session;
      if(f("region").value) params.set("region",f("region").value);
      const worst=axis==="worst", flagged=axis==="flagged";
      id("cut").hidden=!axis||worst||flagged;
      f("color").disabled=flagged;
      if(worst){params.set("worst","true");f("color").checked=true;}
      else if(flagged)params.set("flagged","true");
      else if(axis){params.set("axis",axis);params.set("fraction",f("offset").value/100);}
      say("Reading native cells…");
      viewer.clear();mesh=null;id("focus").hidden=true;id("element").textContent="";id("view-title").textContent="Mesh inspection";
      const result=await api(url("/"+state.id+"/mesh?"+params));
      if(stamp!==session) return;
      mesh=result;viewer.mesh(mesh,f("color").checked);
      id("view-title").textContent=f("view").selectedOptions[0].text+" · "+mesh.faces.length.toLocaleString()+(mesh.faces.length===1?" triangle":" triangles")+(mesh.sampled?" · sampled":"");
      id("element").textContent=mesh.worst?"Worst element #"+mesh.worst.element+" · "+mesh.worst.quality.toFixed(4)+" at ("+mesh.worst.center.map(v=>v.toFixed(3)).join(", ")+") mm. Showing up to 100 cells.":"";
      if(mesh.flagged) {
        const a=mesh.flagged;
        id("element").textContent=a.count+(a.count===1?" face":" faces")+" flagged by checkMesh · first face #"+a.face+" at ("+a.center.map(v=>v.toFixed(4)).join(", ")+") mm.";
      }
      id("focus").hidden=!(mesh.worst||mesh.flagged)||!saved.previous||saved.changed||(saved.previous.mesh.family||"tet")!=="tet";
      say("Native grid · "+mesh.cells.toLocaleString()+" cells"+(mesh.subdivision?" · quality from the lowest tetrahedral subcell":""));
    }
    async function apply(d) {
      if(!d?.mesh || !["standalone","optimization"].includes(d.study_type) ||
         !Array.from(f("mode").options).some(o=>o.value===d.mode)) throw Error("Choose a CFD Setup template.");
      partTable();
      f("mode").value=d.mode;f("study_type").value=d.study_type;modes();invalidate();
      if(d.fluid_body&&domainName()!==d.fluid_body) throw Error("Fluid body differs. Select a matching template.");
      if(d.enclosure){assign("lo",d.enclosure.lo_mm);assign("hi",d.enclosure.hi_mm);}
      if(d.gravity&&!ports()) assign("g",d.gravity);
      for(const [key,x] of Object.entries({temperature_C:d.temperature_C,speed:d.inlet_velocity_m_s,flow:d.flow_L_min,
        pressure:d.outlet_gauge_Pa,regime:d.regime,intensity:(d.turbulence_intensity??.05)*100,...d.channel_properties}))
        if(x!=null && ["temperature_C","speed","flow","pressure","regime","intensity","rho","cp","k","viscosity_Pa_s"].includes(key)) f(key).value=x;
      for(const k of ["max_mm","min_mm","thin_mm","fluid_mm","gap_mm"]) if(d.mesh[k]!=null)f(k).value=d.mesh[k];
      f("family").value=d.mesh.family||"tet";f("axis").value=d.mesh.layer_axis||"z";
      f("layers").value=d.mesh.layers??8;f("grading").value=d.mesh.grading??.25;
      f("preset").value="Custom";f("local").checked=!!d.mesh.gap_lo_mm;
      if(f("local").checked){assign("a",d.mesh.gap_lo_mm);assign("b",d.mesh.gap_hi_mm);}
      for(const r of saved.parts)for(const [key,values] of [["p",d.powers],["e",d.emissivities]]) {
        if(f(key+r.id)&&values&&Object.hasOwn(values,r.name))f(key+r.id).value=values[r.name];
      }
      total();await inspect(true);
      function restorePorts(name,loop,prefix="") {
        for(const key of ["inlet","outlet"]) {
          const match=geometry.surfaces.filter(s=>s.owners.length===1&&s.owners[0]===name&&
            s.center_mm.every((v,i)=>Math.abs(v-loop[key]?.center_mm?.[i])<1e-5)&&Math.abs(s.area_mm2-loop[key]?.area_mm2)<1e-5);
          if(match.length!==1) throw Error("Reselect the "+key+" face for "+name+".");
          f(prefix+key).value=match[0].id;
        }
      }
      if(ports()) restorePorts(domainName(),d);
      for(const [i,r] of extras().entries()) {
        const p="loop"+i, loop=d.circuits?.[r.name];
        if(!loop) throw Error("Missing circuit for "+r.name+".");
        restorePorts(r.name,loop,p);
        f(p+"flow").value=loop.flow_L_min;f(p+"pressure").value=loop.outlet_gauge_Pa;f(p+"temp").value=loop.temperature_C;
      }
      show(0);say("Template loaded. Check the saved materials, heat sources and boundary faces.");
    }
    async function open(reviewOnly) {
      selected=context().selected;state=context().state;
      if(!selected) return;
      session++;busy(false);ready=checked=geometry=mesh=domainStamp=null;
      id("quality").replaceChildren();id("confirm").hidden=true;
      id("study").textContent=state?.id?"Study "+state.id:"New shared mesh";
      const available=!!state?.binding?.requires_review&&!state.derived;
      tabs[3].disabled=!available;
      id("reuse").hidden=!available||!state.mesh_accepted;
      f("reuse").checked=false;
      id("parts").replaceChildren();id("model-info").textContent="";
      viewer ??= CfdView.mount(dlg.querySelector("canvas"),pick);
      viewer.clear();dlg.showModal();say("Reading saved parts…");
      const stamp=session;
      await run(async()=>{
        const data=await api(url(""));
        if(stamp!==session)return;
        saved=data;
        for(const el of dlg.querySelectorAll("input:not([type=file])")) {
          el.value=el.defaultValue;el.checked=el.defaultChecked;
        }
        for(const el of dlg.querySelectorAll("select"))el.selectedIndex=0;
        f("color").disabled=false;
        const [lo,hi]=bounds(),padding=Math.max(...hi.map((v,i)=>v-lo[i]))*.5;
        assign("lo",lo.map(x=>x-padding));assign("hi",hi.map(x=>x+padding));
        assign("a",lo);assign("b",hi);assign("g",[0,0,-9.81]);
        f("preset").value="Medium";preset();
        id("copy").disabled=!saved.previous;
        f("mode").value=saved.parts.some(r=>r.role==="fluid"&&r.material.viscosity_Pa_s)?"liquid":"natural-convection";
        f("study_type").value=saved.parts.some(r=>r.role==="heatsink")&&saved.parts.some(r=>r.role==="chip")?"optimization":"standalone";
        partTable();modes();id("box").open=channel();
        f("region").replaceChildren(new Option("All regions",""),...Object.entries(state?.binding?.names||{}).map(([k,v])=>new Option(v.name,k)));
        show(reviewOnly?3:0);
        if(reviewOnly) await to(3);
        else {
          await inspect(false);
          if(!savedSetup()||saved.changed) say("Using saved STEP values. Save any changes before generating a mesh.",true);
        }
      });
    }
    next.onclick=()=>run(async()=>{
      if(page<2) return to(page+1);
      if(page===2) {
        if(!savedSetup())throw Error("Save STEP parts before preparing a new mesh.");
        if(!ready) return review();
        const prepared=await post("/prepare",{...ready,reuse:f("reuse").checked?state.id:null});
        target=prepared.id;
        dlg.close();await refresh();return;
      }
      if(!state.mesh_accepted) await post("/accept",checked);
      dlg.close();await refresh();
      document.getElementById("cht-conditions").scrollIntoView({block:"center"});
    });
    tabs.forEach((tab,i)=>{tab.onclick=()=>run(()=>to(i));});
    id("geometry").onclick=()=>run(()=>inspect(false));
    id("domain").onclick=()=>run(()=>inspect(true));
    id("reset").onclick=()=>viewer.reset();
    id("back").onclick=()=>run(()=>to(page-1));
    id("close").onclick=()=>dlg.close();
    id("check").onclick=()=>run(quality);
    id("copy").onclick=()=>run(()=>apply(saved.previous));
    id("focus").onclick=()=>run(async()=>{
      const location=(mesh.flagged||mesh.worst).center;
      await apply(saved.previous);
      const h=Math.min(number("fluid_mm"),number("thin_mm"),number("max_mm"));
      f("local").checked=true;f("reuse").checked=false;
      assign("a",location.map(x=>x-2*h));assign("b",location.map(x=>x+2*h));
      f("gap_mm").value=+Math.max(number("min_mm"),h/2).toPrecision(6);
      invalidate();show(2);
      id("refine").scrollIntoView({block:"nearest"});
      say("New study · adjust the box and size before generating. The original mesh is preserved.");
    });
    id("save-mesh").onclick=id("export").onclick=()=>run(async()=>{
      const data=settings();await post("/preview",data);
      const link=document.createElement("a");link.download="thego-cfd.json";
      link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
      link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
    });
    id("import").onclick=()=>id("file").click();
    id("file").onchange=()=>run(async()=>{
      const file=id("file").files[0];id("file").value="";
      if(!file||file.size>1048576)throw Error("Choose a JSON template up to 1 MiB.");
      const data=JSON.parse(await file.text());await post("/preview",data);await apply(data);
    });
    dlg.addEventListener("close",()=>{session++;viewer.clear();geometry=mesh=null;});
    dlg.addEventListener("input",e=>{
      if(page===3||!saved)return;
      invalidate();say("");
      const k=e.target.name;
      if(k==="mode"||k==="domain"){domainStamp=null;modes();}
      if(k==="study_type")modes();
      if(k==="preset")preset();
      if(k==="family")family();
      if(k?.endsWith("_mm"))f("preset").value="Custom";
      if(page===0)total();
      if(page===2) {id("refine").hidden=!f("local").checked;estimate();}
      if(page===2||k==="inlet"||k==="outlet") redraw();
    });
    for(const k of ["region","view","offset"]) f(k).onchange=()=>run(meshPreview);
    f("color").onchange=()=>{if(mesh)viewer.mesh(mesh,f("color").checked);};
    document.getElementById("cfd-open").onclick=()=>open(false);
    document.getElementById("cfd-inspect").onclick=()=>open(true);
    return {sync(current,busy){
      const entry=document.getElementById("cfd-entry"), inspectButton=document.getElementById("cfd-inspect");
      entry.hidden=!current?.setup_available;
      inspectButton.hidden=!current?.binding?.requires_review||!!current.derived;
      inspectButton.disabled=busy;
      document.getElementById("cfd-open").disabled=busy;
      document.getElementById("cfd-series").disabled=busy||!current?.id;
      document.getElementById("cfd-summary").textContent=busy?current?.preparation?.message||"Workflow busy":
        inspectButton.hidden?"Use saved STEP parts without an operating file.":current.mesh_accepted?"Mesh accepted":"Review required before baseline";
      if(target&&selected===context().selected&&current?.preparation?.id===target&&!busy) {
        const showMesh=current.id===target;target=null;
        if(showMesh&&!dlg.open)open(true);
      }
    }};
  }
  return {mount};
})();
