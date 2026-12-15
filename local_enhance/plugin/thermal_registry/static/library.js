/* One catalogue for global management and STEP assignments. External cards are
   pinned locally only by an explicit import. No connection is needed to reopen. */
const MaterialLibrary = (() => {
  const base = "/api/plugins/thermal_registry";
  const json = body => ({method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
  const title = value => value?.en || value?.zh;
  const element = (tag, text) => Object.assign(document.createElement(tag), {textContent:text});
  const main = ["k", "rho", "cp"];
  const value = curve => curve?.value ?? curve?.kind ?? "—";
  // Display the certificate and revision. The exact ref and hash travel with every request.
  function revisionLabel(ref) {
    const leaf = ref.split("/").at(-1);
    const split = leaf.lastIndexOf("@");
    if (split < 0) return leaf;
    const certificate = leaf.slice(0, split).replace(/^coa-/i, "COA ").replace(/-(\d{4}-\d{2}-\d{2})$/, " · $1");
    return "Rev. " + leaf.slice(split + 1) + " · " + certificate;
  }
  function mountTableScroll(viewport, controls, left, right) {
    const table = viewport.querySelector("table");
    function update() {
      const limit = viewport.scrollWidth - viewport.clientWidth;
      controls.hidden = limit <= 1;
      left.disabled = viewport.scrollLeft <= 1;
      right.disabled = viewport.scrollLeft >= limit - 1;
      viewport.toggleAttribute("data-scrolled", viewport.scrollLeft > 2);
    }
    function pan(direction) {
      const visible = viewport.clientWidth - table.rows[0].cells[0].offsetWidth;
      viewport.scrollBy({left: direction * Math.max(1, visible - 24)});
    }
    left.onclick = () => pan(-1);
    right.onclick = () => pan(1);
    viewport.addEventListener("scroll", update, {passive:true});
    const observer = new ResizeObserver(update);
    observer.observe(viewport);
    observer.observe(table);
  }
  function mount({api, registry}) {
    const lib = document.getElementById("material-library");
    const find = id => document.getElementById("lib-" + id);
    const details = find("details"), rows = find("rows"), search = find("search");
    const source = find("source"), category = find("category"), status = find("message");
    mountTableScroll(find("scroll"), find("pan"), find("left"), find("right"));
    const call = (path, opts) => api(base + "/library" + path, opts);
    let local = [], remote = [], archive = new Set(), selected, picker, units, generation = 0, busy = false;
    const views=find("views"),task=find("task"),coverage=find("status"),mc=MaterialCoverage;
    let group="Overview";
    function switchGroup(next) {
      group=next;
      for(const tab of views.children)tab.setAttribute("aria-pressed",String(tab.textContent===group));
      mc.headers(rows.parentElement.tHead.rows[0],group);
      find("scroll").scrollLeft=0;
    }
    for(const name of Object.keys(mc.groups)){
      const tab=element("button",name);tab.type="button";tab.className="act";views.append(tab);
      tab.onclick=()=>{switchGroup(name);render(null,true);};
    }
    for(const [k,[name]] of Object.entries(mc.tasks))task.add(new Option(name,k));
    task.onchange=()=>{coverage.hidden=!task.value;coverage.value="";render();};
    coverage.onchange=()=>render();
    find("supplements").onclick=()=>run(()=>MaterialSupplements.open(api,local.filter(c=>!archive.has(c.id)),selected));
    function message(text, error = false) {
      status.textContent = text;
      status.dataset.error = error;
    }
    async function run(action) {
      if (busy) return;
      busy = true;
      search.disabled = source.disabled = category.disabled = true;
      lib.inert = true;
      try { await action(); }
      catch (error) { message(error.message, true); }
      finally {
        lib.inert = false;
        search.disabled = source.disabled = category.disabled = false;
        busy = false;
      }
    }
    lib.oncancel = e => { if (busy) e.preventDefault(); };
    function button(text, action, primary = false) {
      const control = element("button", text);
      control.className = primary ? "act primary" : "act";
      control.onclick = () => run(() => action(control));
      details.append(control);
      return control;
    }
    function note(text) { details.append(element("p", text)); }
    function link(card) {
      const download = element("a", "Export JSON");
      download.className = "link-btn";
      download.href = base + "/profiles/" + card.id + "/export";
      details.append(download);
    }
    function choose(card) {
      selected = card;
      details.scrollTop = 0;
      for (const tr of rows.children) tr.ariaSelected = String(tr.dataset.key === card.key);
      details.replaceChildren(element("h3", card.name));
      note([card.kind,card.category].filter(Boolean).join(" · "));
      if(card.description){
        const about=element("details","");
        about.append(element("summary","Description"),element("p",card.description));details.append(about);
      }
    }
    function provenance(supplier) {
      const panel = element("details", "");
      panel.className = "lib-provenance";
      panel.append(element("summary", "Source details"));
      for (const value of [supplier.title, supplier.registry, supplier.ref, supplier.hash]) {
        if (value) panel.append(element("p", value));
      }
      details.append(panel);
    }
    function properties(card, showSource = true) {
      const info = main.map((key,i) => key + "  " + value(card.laws?.[key] || card.properties[key]) + " " + ["W/mK","kg/m³","J/kgK"][i]);
      for (const [key,n] of Object.entries(card.extra)) info.push(key + "  " + n + " " + units[key]);
      note(info.join("\n"));
      for (const [key,curve] of Object.entries(card.properties)) {
        if (curve.kind === "table") note(key+" · "+curve.points.length+" points · "+curve.points[0][0]+"–"+curve.points.at(-1)[0]+" K");
        if (curve.kind === "polynomial") note(key+" · "+curve.range_K.join("–")+" K · reference "+curve.reference_K+" K");
      }
      for(const [key,law] of Object.entries(card.laws||{})){
        const ps=law.points?.length?law.points:law.grid;
        const range=law.range_K||(ps?.length?[Math.min(...ps.map(p=>p[0])),Math.max(...ps.map(p=>p[0]))]:null);
        note(key+" · "+(law.value??law.kind)+(range?" · "+range.join("–")+" K":"")+(law.basis?" · "+law.basis+(law.zero_K?" at "+law.zero_K+" K":""):""));
      }
      const missing = main.filter(key => !card.properties[key] && !card.laws?.[key]);
      if (missing.length) note("Missing on card · " + missing.join(", "));
      if (card.evidence !== card.supplier?.ref) note(card.evidence);
      if (card.supplier && showSource) provenance(card.supplier);
    }
    async function revisions(id) {
      return api(base + "/materials/" + encodeURIComponent(id));
    }
    async function showRemote(card, exact) {
      choose(card);
      const data = await revisions(card.id);
      if (card.registry !== data.registry) throw Error("Connection changed. Refresh Thereg.");
      const list = data.revisions.filter(r => !exact || r.ref.split("@")[0] === exact.split("@")[0])
        .sort((a,b) => Number(b.ref.split("@")[1])-Number(a.ref.split("@")[1]));
      if (!list.length) return note("No approved revisions.");
      const select = document.createElement("select");
      select.className = "select";
      select.setAttribute("aria-label", "Approved revision");
      for (const item of list) {
        const option = new Option(revisionLabel(item.ref), item.ref);
        option.title = item.ref;
        select.add(option);
      }
      SelectLabel.fit(select);
      details.append(element("small","Approved revision"));
      details.append(select);
      async function view() {
        while (select.nextSibling) select.nextSibling.remove();
        const {ref,hash} = list[select.selectedIndex], request = {registry:data.registry,ref,hash};
        if (exact) {
          if (ref === exact && hash !== card.supplier.hash) throw Error("Saved revision hash mismatch. Check Thereg.");
          note(ref === exact ? "Matches saved version" : "Saved version · " + exact);
        }
        const supplier = {...request, name: card.name, title: title(list[select.selectedIndex].title) || ref};
        select.title = ref;
        provenance(supplier);
        if (card.kind !== "fluid") {
          const existing = StepThermalProfiles.localSupplement(local.filter(c => !archive.has(c.id)), supplier);
          button(existing ? "Edit thermal properties" : "Add thermal properties",
            control => existing?.schema_version === 3 ? MaterialEditor.open(api, existing) : registry.profiles.supplement(supplier, control));
        }
        const preview = await call("/thereg", json(request));
        if (preview.unavailable) return note(preview.unavailable);
        note(preview.name + " · " + preview.description);
        properties(preview, false);
        button(picker ? "Import & review" : "Import to library", async () => {
          const saved = await call("/thereg?save=true", json(request));
          await refresh(saved.id);
          if (picker) await review(saved);
          else message("Saved locally · " + saved.name);
        }, true);
      }
      select.onchange = () => run(view);
      await view();
    }
    function review(card, cards=[card]) {
      MaterialMatrix.open(picker,cards,lib);
    }
    async function linkMechanical(card){
      const revisions=await api("/api/mechanics/cards"),entries=Object.entries(revisions);
      if(!entries.length)throw Error("Save a revision in Mechanical cards first.");
      const ui=MaterialMatrix, dialog=ui.dialog("Link mechanical revision","mechanical-link");
      const area=ui.el("div","","prop-editor"),row=ui.el("div","","lib-row"),note=ui.el("p"),status=ui.el("p");
      const list=ui.select("Mechanical revision",entries.map(([id,m])=>[id,m.name+" · "+id.slice(0,10)]));
      const zero=ui.el("input","","input");zero.type="number";zero.min="0";zero.step="any";
      zero.placeholder="Secant CTE reference K";zero.setAttribute("aria-label",zero.placeholder);
      const show=()=>{
        const m=revisions[list.value],fractions=[...new Set(m.rows.map(r=>r.fraction))].sort((a,b)=>a-b);
        zero.value=m.converted_reference_K??"";zero.disabled=m.converted_reference_K!=null;
        note.textContent=m.source+" · "+m.rows.length+" rows · Vd "+(fractions.length===1?fractions[0]+" only":fractions[0]+"–"+fractions.at(-1));
        status.textContent="";
      };
      list.onchange=show;show();
      area.append(ui.el("p","Review the secant CTE reference. The new version of "+card.name+" will use this revision’s E, ν and CTE. Supplied strength and plastic data replace the corresponding properties."),row,note,status);
      row.append(list,zero);
      const footer=ui.el("footer");dialog.append(area,footer);
      ui.button(footer,"Preview new version",async()=>{
        try{
          if(!(zero.valueAsNumber>0))throw Error("Enter a valid secant reference temperature in K.");
          dialog.inert=true;
          const response=await api("/api/mechanics/cards/"+list.value+"/properties?reference_K="+zero.valueAsNumber);
          const updated={...card,laws:{...card.laws,...response.laws},plastic:response.plastic.length?response.plastic:card.plastic};
          dialog.close();await MaterialEditor.open(api,updated);
        }catch(e){status.textContent=e.message;message(e.message,true);}finally{dialog.inert=false;}
      }).classList.add("primary");
    }
    function showLocal(card) {
      choose(card);
      const props=MaterialMatrix.definitions(card);
      const versions=mc.family(local,card);
      if(versions.length>1){
        const history=MaterialMatrix.select("Revision history",versions.map(c=>[c.id,
          c.created_at.slice(0,16).replace("T"," ")+" · "+c.id.slice(0,8)+(archive.has(c.id)?" · Archived":"")+" · "+c.name]));
        history.value=card.id;
        history.onchange=()=>{const v=versions.find(c=>c.id===history.value);
          search.value=category.value=task.value=coverage.value="";coverage.hidden=true;
          source.value=archive.has(v.id)?"Archived":"All sources";render(v.id);};
        details.append(history);
      }
      const sourcePanel=element("details","");
      sourcePanel.append(element("summary",card.origin+" · "+card.id.slice(0,8)+" · Source & history"),
        element("p",new Date(card.created_at).toLocaleString()+" · "+card.id),element("p",card.evidence));
      const origins=new Map();
      for(const [k,l] of Object.entries(props))if(l.source && l.source!==card.evidence)
        origins.set(l.source,[...origins.get(l.source)||[],k]);
      for(const [text,keys] of origins)sourcePanel.append(element("p",keys.join(", ")+" · "+text));
      details.append(sourcePanel);
      if(card.supplier)provenance(card.supplier);
      if(props.E?.composite_max!=null)note("Estimate · 0–"+(100*props.E.composite_max)+"% + separate 100% insert · check calibration");
      const hidden = archive.has(card.id);
      if (picker && !hidden) button("Review assignment", () => review(card), true);
      if(card.recipe?.matrix_id){
        const phases=[card.recipe.matrix_id,card.recipe.filler_id].map(id=>local.find(c=>c.id===id));
        note("Model · "+card.recipe.model+"\nMatrix · "+(phases[0]?.name||"Missing")+"\nFiller · "+(phases[1]?.name||"Missing"));
        if(picker && !hidden && phases.every(c=>c&&!archive.has(c.id)))button("Review constituents",()=>{
          const model={hj:"particles",dem:"dem"}[card.recipe.model];
          if(picker.items.some(i=>i.part.role!=="heatsink" || model && i.part.composite_model!==model))
            throw Error("Select design solids with the matching composite model first.");
          MaterialMatrix.open(picker,[...phases,card],lib,true);
        });
      }
      button("Inspect properties", () => MaterialEditor.open(api,card,true));
      if(!hidden && card.kind==="solid")button("Link mechanical card",()=>linkMechanical(card));
      mc.details(details,card,props);
      if (!hidden && card.schema_version===3) {
        button("Edit as new version", () => MaterialEditor.open(api,card));
        button("Duplicate", () => MaterialEditor.open(api,{...card,id:null,name:card.name+" copy"}));
      } else if (!hidden) button("Edit as new version", el => registry.profiles.edit(card, el));
      if (card.schema_version!==3) button("Duplicate", el => registry.profiles.edit({...card,id:null,supplier:null,name:card.name+" copy"}, el));
      button(hidden ? "Restore" : "Archive", async () => {
        await call("/"+card.id+"/archive?archived="+!hidden,{method:"PUT"});
        await refresh();
      });
      link(card);
      if (card.supplier) button("Check Thereg updates", () => showRemote({
        ...card, id:card.supplier.ref.split("/")[0], registry:card.supplier.registry
      },card.supplier.ref));
      if(card.supplier){
        for(const item of local.filter(c=>c.supplier?.registry===card.supplier.registry &&
            c.supplier.ref.split("@")[0]===card.supplier.ref.split("@")[0]&&!versions.includes(c)))
          button("Supplier · "+item.id.slice(0,8),()=>showLocal(item));
      }
    }
    function render(id, preserve = false) {
      const filter = source.value, query = search.value.trim().toLowerCase();
      function matches(c) {
        if(!task.value)return true;
        if(c.remote)return false;
        const state=mc.check(c.kind,MaterialMatrix.definitions(c),task.value).status;
        return state!=="N/A"&&(!coverage.value||coverage.value===state);
      }
      const visible = [...local,...remote].filter(c => matches(c) &&
        (c.remote || archive.has(c.id) === (filter === "Archived")) &&
        (filter === "All sources" || filter === c.origin || (filter === "Archived" && !c.remote) ||
          (filter === "Recent" && !c.remote && c.recent)) &&
        (!category.value || category.value === c.category || category.value === ":"+c.kind) &&
        [c.name,c.description,c.category,c.supplier?.ref,c.alias].join(" ").toLowerCase().includes(query));
      rows.replaceChildren();
      find("count").textContent=visible.length+" shown · "+local.length+" local";
      find("empty").textContent = visible.length ? "" : "No matching materials. Create a card, import CSV or connect Thereg.";
      for (const c of visible) {
        const tr = rows.insertRow();
        tr.dataset.key = c.key;
        const label = element("button", c.name);
        tr.insertCell().append(label,element("small", c.remote ? "Browse revisions" :
          [c.category || c.kind, c.created_at.slice(0,16).replace("T"," "), c.id.slice(0,6)].join(" · ")));
        if(!c.remote)tr.cells[0].lastChild.prepend(c.origin+" · ");
        mc.cells(tr,c,group,MaterialMatrix.definitions(c));
        tr.onclick = () => run(() => {
          message("");
          return c.remote ? showRemote(c) : showLocal(c);
        });
      }
      if (preserve) {
        for (const tr of rows.children) tr.ariaSelected = String(tr.dataset.key === selected?.key);
        return;
      }
      const current = visible.find(c => c.id === (id || selected?.id) && !c.remote) || visible.find(c => !c.remote);
      selected = null;
      details.replaceChildren();
      if (current) showLocal(current);
      else note("Select a material to inspect its properties and revision.");
    }
    async function refresh(id) {
      const data = await call("");
      units = data.units;
      archive = new Set(data.archived);
      local = data.cards.map((c,i) => ({...c,key:c.id,recent:i<10}));
      message("");
      const previous = category.value;
      category.replaceChildren(new Option("All categories",""),new Option("Solids",":solid"),new Option("Fluids",":fluid"));
      for (const key of new Set(local.map(c => c.category).filter(Boolean))) category.add(new Option(key,key));
      SelectLabel.fit(category);
      category.value = previous;
      if (id) {
        task.value=coverage.value="";coverage.hidden=true;
        search.value = category.value = "";
        source.selectedIndex = 0;
      }
      render(id);
      await registry.profiles.list();
    }
    async function load() {
      const request = ++generation;
      clearTimeout(queryTimer);
      ++queryId;
      remote = [];
      message("Loading materials…");
      await refresh();
      message("");
      if (picker?.initial) {
        const card=local.find(c=>c.id===picker.initial && !archive.has(c.id));
        picker.initial=null;
        if (card) review(card);
      }
      if (request === generation) loadRemote();
    }
    // Remote lookups are isolated from the local card list and ignore stale responses.
    let queryTimer, queryId = 0;
    async function loadRemote() {
      const id = ++queryId;
      const q = search.value.trim().slice(0, 200);
      if (!["Thereg", "All sources"].includes(source.value)) return;
      try {
        if (!(await api(base + "/settings")).token_set) {
          if (id === queryId && source.value === "Thereg") message("Set up the Thereg connection to browse materials.");
          return;
        }
        if (id !== queryId || !lib.open) return;
        const data = await call("/thereg?" + new URLSearchParams({q}));
        if (id !== queryId || !lib.open) return;
        remote = data.materials.map(m => ({...m,remote:true,key:"remote/"+m.id,registry:data.registry,
          origin:"Thereg",alias:m.name?.zh,name:title(m.name) || m.id}));
        render(null, Boolean(selected));
        message(remote.length+" Thereg materials");
      } catch (error) {
        if (id === queryId && lib.open) message("Thereg · " + error.message, true);
      }
    }
    lib.addEventListener("close", () => {
      ++generation;
      ++queryId;
      clearTimeout(queryTimer);
    });
    function open(context = null) {
      picker = context;
      task.value=coverage.value="";coverage.hidden=true;switchGroup("Overview");
      find("target").textContent = picker?.target || "";
      find("title").textContent = picker ? "Choose material" : "Material library";
      search.value = category.value = "";
      source.selectedIndex = 0;
      selected = null;
      rows.replaceChildren();
      details.replaceChildren();
      lib.showModal();
      find("scroll").scrollTo(0, 0);
      run(load).then(() => { if (lib.open) search.focus(); });
    }
    document.getElementById("library-open").onclick = () => open();
    find("close").onclick = () => lib.close();
    find("new").onclick = e => registry.profiles.edit(null, e.currentTarget);
    find("advanced").onclick = () => MaterialEditor.open(api,null);
    find("connect").onclick = e => registry.connect(e.currentTarget);
    document.getElementById("thereg-connection-dialog").addEventListener("close", () => {
      if (lib.open) run(load);
    });
    find("refresh").onclick = () => run(load);
    find("csv").onclick = MaterialCSV.mount(body => call(body.files || body.archive ? "/tables" : "/csv",json(body)), async (ids,assign) => {
      await refresh(ids[0]);
      message(ids.length+" materials imported");
      if (picker && assign && ids.length) review(null,ids.map(id=>local.find(c=>c.id===id)));
    },()=>local.filter(c=>!archive.has(c.id)),()=>Boolean(picker),draft=>MaterialEditor.open(api,draft,true));
    document.addEventListener("material-saved", event => {
      if (lib.open) run(() => refresh(event.detail.id));
    });
    search.oninput = source.onchange = () => {
      ++queryId;
      clearTimeout(queryTimer);
      render();
      queryTimer = setTimeout(loadRemote, 320);
    };
    category.onchange = () => render();
    return {open};
  }
  return {mount, revisionLabel};
})();
