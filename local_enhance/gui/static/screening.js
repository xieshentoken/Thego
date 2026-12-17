/* A screening session holds only local inputs. Re-read the STEP draft on each open. */
const MaterialScreening = (() => {
  const layers = ["source","tim","boss"];
  const axis = "XYZ";
  const fields = {x:"Boss kX", y:"Boss kY", z:"Boss kZ", k:"TIM k", t:"TIM · mm",
    rc:"Contact · m²K/W", extra:"Extra · K/W"};
  const dimensions = {L:"Boss L · mm",W:"Boss W · mm",H:"Depth · mm",a:"Contact a · mm",
    b:"Contact b · mm",Q:"Path power · W",budget:"Budget · K"};
  const fmt = n => n && Math.abs(n)<0.005 ? n.toPrecision(3) : n.toFixed(2);
  const label = c => c.name + (c.matrix ? " · matrix" : "") + (c.varying ? " · k(T)" : "");
  const text = (tag, value) => {
    const el = document.createElement(tag);
    el.textContent = value;
    return el;
  };

  function mount({api}) {
    const dialog = document.getElementById("screening"), el = key => document.getElementById("ms-"+key);
    let item, stack, worker, timer, session = 0, cards = [], excluded = [], result, ref;
    const selects = (id, options, value) => {
      const box = el(id);
      box.replaceChildren(...options.map(([name,key])=>new Option(name,key)));
      if (value !== undefined) box.value = value;
      SelectLabel.fit(box);
    };
    function number(id,name) {
      const input = document.createElement("input");
      input.className = "input"; input.id = "ms-"+id; input.type = "number"; input.step = "any";
      input.setAttribute("aria-label",name);
      input.oninput = () => {
        const [which,key] = id.split("-");
        if (key && "xyzk".includes(key)) el(which+"-"+(key==="k"?"tim":"boss")).value = "";
        update();
      };
      return input;
    }
    for (const [key,name] of Object.entries(dimensions)) {
      const field = text("label",name);
      field.append(number(key,name));
      if (key==="budget") field.lastChild.placeholder = "Optional";
      el("geometry").append(field);
    }
    function material(which,mode,card) {
      el(which+"-"+mode).value = card.id;
      if (mode==="boss") ["x","y","z"].forEach((key,i)=>el(which+"-"+key).value=card.xyz[i]);
      else el(which+"-k").value=card.xyz[stack.n];
      update();
    }
    for (const mode of ["boss","tim"]) {
      el("properties").append(text("span",mode==="boss"?"Boss card":"TIM card"));
      for (const which of ["A","B"]) {
        const box = document.createElement("select");
        box.id = "ms-"+which+"-"+mode; box.className = "select";
        box.setAttribute("aria-label",which+" "+mode+" conductivity card");
        box.onchange = () => {
          const card = cards.find(c=>c.id===box.value);
          if (card) material(which,mode,card);
          else update();
        };
        el("properties").append(box);
      }
    }
    for (const [key,name] of Object.entries(fields)) {
      el("properties").append(text("span",name),number("A-"+key,"A "+name),number("B-"+key,"B "+name));
    }

    function populate() {
      const options = [["STEP / custom",""],...cards.map(c=>[label(c),c.id])];
      for (const which of ["A","B"]) for (const mode of ["boss","tim"]) selects(which+"-"+mode,options,"");
      selects("category",[["All categories",""],...[...new Set(cards.map(c=>c.category).filter(Boolean))].sort().map(x=>[x,x])]);
    }
    function clear() {
      clearTimeout(timer);
      worker?.terminate(); worker = null;
      result = null;
      el("results").hidden = true;
      el("export").disabled = true;
      for (const key of ["drop-a","drop-b","saved"]) el(key).textContent = "—";
      el("rank").replaceChildren();
      el("exclusions").hidden = true;
    }
    function read() {
      clear();
      stack = null; el("study").hidden = true;
      for (const key of [...layers,"axis"]) el(key).nextElementSibling.textContent = "";
      el("issue").textContent = "";
      try {
        stack = ScreeningPath.read(item,layers.map(key=>Number(el(key).value)),el("axis").value);
      } catch (err) { el("issue").textContent = err.message; return; }
      const {solids,parts,path,base,n,notes,sign} = stack;
      layers.forEach((key,i)=>{
        const p = parts[i], solid = solids[i], k = ScreeningPath.conductivity(p.material);
        const link = item.cfg.plugins?.thermal_registry?.profiles?.[solid.id];
        const info = ScreeningPath.size(solid).join(" × ")+" mm · "+
          (p.role==="heatsink"?"matrix ":"")+"k "+[...new Set(k)].map(v=>v??"?").join("/")+
          (i===0 && p.power_W ? " · "+p.power_W+" W" : "")+(link ? " · "+link.name : "");
        const caption = el(key).nextElementSibling;
        caption.textContent = caption.title = info;
      });
      el("axis").nextElementSibling.textContent = (sign>0?"+":"−")+axis[n];
      const [u,v] = ScreeningPath.order(n);
      el("plane").textContent = "L, a → "+axis[u]+" · W, b → "+axis[v]+" · depth → "+axis[n];
      for (const [key,value] of Object.entries(path)) el(key).value = value??"";
      el("budget").value = "";
      for (const which of ["A","B"]) {
        for (const [key,value] of Object.entries(base)) el(which+"-"+key).value = value??"";
        for (const mode of ["boss","tim"]) el(which+"-"+mode).value = "";
      }
      el("confirm").checked = false;
      el("notes").textContent = notes.join(" ")+" Use this approximation.";
      el("review").hidden = !notes.length;
      el("study").hidden = false;
      update();
    }

    function padOptions() {
      const host = el("pad-info");
      host.replaceChildren();
      for (const which of ["A","B"]) {
        const card = cards.find(c=>c.id===el(which+"-tim").value);
        const {thickness_mm:t,R_contact:rc} = card?.tim ?? {};
        const changes = [];
        if (t>0 && t!==el(which+"-t").valueAsNumber) changes.push(t+" mm");
        if (rc!=null && rc!==el(which+"-rc").valueAsNumber) changes.push(rc+" m²K/W");
        if (!changes.length) continue;
        const btn = text("button","Use "+which+" TIM card values · "+changes.join(" and "));
        btn.className="act sm";
        btn.onclick=()=>{
          if (t>0) el(which+"-t").value=t;
          if (rc!=null) el(which+"-rc").value=rc;
          update();
        };
        host.append(btn);
      }
    }
    function status(msg,error=false) {
      el("status").dataset.error = String(error);
      el("status").textContent = msg;
    }
    function update() {
      clear();
      if (!stack || !dialog.open) return;
      padOptions();
      if (stack.notes.length && !el("confirm").checked) return status("Review the STEP approximation to calculate.");
      const budget = el("budget");
      if (budget.validity.badInput || (budget.value && !(budget.valueAsNumber>0))) return status("Enter a positive budget or leave it empty.",true);
      const values = (keys,prefix="")=>Object.fromEntries(Object.keys(keys).map(k=>[k,el(prefix+k).valueAsNumber]));
      const path = values(stack.path), A = values(fields,"A-"), B = values(fields,"B-");
      if (!path.Q) return status("Enter the steady power through this path in W.",true);
      const axes = ScreeningPath.order(stack.n), mode = el("mode").value;
      status("Calculating…");
      timer = setTimeout(()=>{
        const job = worker = new Worker("/static/screening_worker.js?v=1");
        job.onerror = () => {
          if (worker!==job) return;
          clear(); status("Could not run the screening worker. Reopen screening.",true);
        };
        job.onmessage = ({data}) => {
          if (worker!==job) return;
          job.terminate(); worker = null;
          if (data.error) return status(data.error,true);
          result = {...data,path,A,B,mode};
          display();
        };
        job.postMessage({path,A,B,axes,cards,mode});
      },100);
    }
    function display() {
      const {a,b,path,B,skipped} = result;
      const budget = el("budget").valueAsNumber;
      for (const [key,value] of [["drop-a",a.drop],["drop-b",b.drop],["saved",a.drop-b.drop]])
        el(key).textContent = fmt(value)+" K";
      const report = budget>0 ? "B is "+fmt(Math.abs(budget-b.drop))+" K "+(budget>=b.drop?"within":"over")+" budget. " : "";
      status(report+"Half-order change ≤ "+(100*Math.max(a.error,b.error)).toPrecision(3)+"%.");
      el("breakdown").replaceChildren();
      for (const [key,name] of [["boss","Boss · K"],["tim","TIM · K"],["contact","Contact + extra · K"],["R","Total · K/W"]]) {
        const scale = key==="R"?1:path.Q;
        const row = document.createElement("tr");
        row.append(text("td",name),...[a[key],b[key],a[key]-b[key]].map(v=>text("td",fmt(v*scale))));
        el("breakdown").append(row);
      }
      const floor = (b.boss+b.contact)*path.Q;
      el("limit").textContent = "B with ideal TIM conductivity → "+fmt(floor)+" K."+
        (budget>0 ? budget>floor ? " Required TIM k ≥ "+fmt(1000*path.Q*B.t/(path.a*path.b*(budget-floor)))+" W/(m·K)." :
          " Increasing TIM k alone cannot meet the budget." : "");
      el("results").hidden = false;
      const blocked = [...excluded,...skipped.map(s=>({...cards.find(c=>c.id===s.id),reason:s.reason}))];
      el("exclusions").hidden = !blocked.length;
      el("exclusions").querySelector("summary").textContent = blocked.length+" solids excluded";
      el("exclusions").querySelector("div").replaceChildren(...blocked.map(c=>text("p",c.name+" · "+c.reason)));
      rank();
      el("export").disabled = false;
    }
    function rank() {
      if (!result) return;
      const {mode,rows,a} = result;
      const category = el("category").value, query = el("find").value.toLowerCase().trim();
      const byId = new Map(cards.map(c=>[c.id,c]));
      const list = el("rank");
      list.replaceChildren();
      for (const {id,drop} of rows) {
        const card = byId.get(id);
        if ((category && category!==card.category) || !label(card).toLowerCase().includes(query)) continue;
        const row = document.createElement("tr"), cell = document.createElement("td");
        const k = mode==="boss" ? (new Set(card.xyz).size===1 ? card.xyz[0] : card.xyz.join("/")) : card.xyz[stack.n];
        const btn = text("button",label(card)+" · "+k);
        btn.onclick = () => material("B",mode,card);
        row.dataset.active = String(el("B-"+mode).value === id);
        cell.append(btn);
        row.append(cell,text("td",fmt(drop)+" K"),text("td",fmt(a.drop-drop)+" K"));
        list.append(row);
      }
      if (!list.children.length) {
        const cell = text("td","No matching solids."); cell.colSpan=3;
        list.insertRow().append(cell);
      }
    }

    function download() {
      if (!result) return;
      const {path,A,B,a,b,rows,mode} = result;
      const data = [
        ["Model","Steady centered uniform flux, insulated sides, isothermal base. Local mean drop only."],
        ["STEP",item.metadata.filename,item.metadata.sha256,item.caseName],
        ["Direction",el("axis").nextElementSibling.textContent,"Library reference K",ref],
        ["Review",...stack.notes],
        ...layers.map((key,i)=>[key,stack.solids[i].id,stack.solids[i].name,el(key).nextElementSibling.textContent]),
        ...Object.entries(path).map(([key,value])=>[dimensions[key],value]),
        ["Budget K",el("budget").value],["Property","A","B"],
        ...Object.entries(fields).map(([key,name])=>[name,A[key],B[key]]),
        ...["boss","tim"].map(key=>[key+" conductivity card",...["A","B"].map(which=>{
          const box = el(which+"-"+key);
          return box.selectedOptions[0].text+" "+box.value;
        })]),
        ["Case","Boss K/W","TIM K/W","Contact + extra K/W","Total K/W","Mean drop K","Saved K","Half-order change"],
        ...[a,b].map((r,i)=>[i?"B":"A",r.boss,r.tim,r.contact,r.R,r.drop,a.drop-r.drop,r.error]),
        ["All ranked solids",mode+" conductivity only","kx","ky","kz","Mean drop K","Saved K"],
        ...rows.map(r=>{const card = cards.find(c=>c.id===r.id);return [r.id,label(card),...card.xyz,r.drop,a.drop-r.drop];})
      ];
      function quote(v) {
        const safe = typeof v==="string" && /^[\s]*[=+@-]/.test(v) ? "'"+v : String(v);
        return '"'+safe.replaceAll('"','""')+'"';
      }
      const url = URL.createObjectURL(new Blob(["\ufeff",data.map(row=>row.map(quote).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
      const link = document.createElement("a");
      link.href=url; link.download="thego-screening.csv"; link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    }

    async function open(current, selected) {
      const token = ++session;
      item = current;
      ref = item.cfg.materials?.T_ref ?? 298.15;
      el("file").textContent = item.metadata.filename+" · Draft snapshot · No setup changes";
      el("axis").value = "auto"; el("mode").value = "boss"; el("find").value = "";
      const parts = item.cfg.cad.parts;
      const solids = item.metadata.solids.filter(s=>parts[s.id]?.role!=="fluid");
      const options = [["Select a part",""],...solids.map(s=>["#"+s.id+" · "+s.name,s.id])];
      ["chip","tim1","heatsink"].forEach((role,i)=>{
        const matches = solids.filter(s=>parts[s.id]?.role===role);
        const pick = matches.find(s=>s.id===selected) ?? (matches.length===1 ? matches[0] : null);
        selects(layers[i],options,pick?.id??"");
      });
      cards=[]; excluded=[]; populate();
      el("catalog").textContent="Loading local solids…";
      dialog.showModal(); dialog.scrollTop=0;
      read();
      try {
        const library = await api("/api/plugins/thermal_registry/library/screening?reference_K="+encodeURIComponent(ref));
        if (token!==session) return;
        cards = library.cards; excluded = library.skipped;
        populate();
        el("catalog").textContent = cards.length+" solids at "+ref+" K · "+excluded.length+" unavailable";
        update();
      } catch (err) {
        if (token===session) el("catalog").textContent = "Library unavailable. Use manual values. "+err.message;
      }
    }
    function close() {
      ++session; clear(); item=null; stack=null;
      if (dialog.open) dialog.close();
    }
    dialog.oncancel = e=>{e.preventDefault();close();};
    el("close").onclick = close;
    el("reset").onclick = read;
    el("export").onclick = download;
    el("copy").onclick = () => {
      for (const key of [...Object.keys(fields),"boss","tim"]) el("B-"+key).value=el("A-"+key).value;
      update();
    };
    for (const key of [...layers,"axis"]) el(key).onchange=read;
    el("mode").onchange=el("confirm").onchange=update;
    el("find").oninput=el("category").onchange=rank;
    return {open,close};
  }
  return {mount};
})();
