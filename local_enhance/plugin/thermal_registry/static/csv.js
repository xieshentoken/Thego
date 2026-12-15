const MaterialCSV = (() => {
  function mount(call, saved, library=()=>[], isPicker=()=>false, inspect) {
    const field = key => document.getElementById("csv-" + key);
    const dialog = document.getElementById("lib-import"), columns = field("columns");
    const save = field("save"), report = field("report"), status = field("status");
    const option=document.createElement("label"), assign=document.createElement("input");
    option.className="csv-review";assign.type="checkbox";
    option.append(assign," Review for selected parts after import");
    save.before(option);
    let text, bundle, confirm, pending = false;
    function reset() {
      confirm = null;
      save.disabled = true;
      report.replaceChildren();
      status.dataset.error="false";status.textContent = "";
    }
    async function run(fn) {
      if (pending) return;
      pending = true;
      for (const input of dialog.querySelectorAll("input,button,select")) input.disabled = true;
      try { await fn(); }
      catch (error) { status.dataset.error="true";status.textContent = error.message; }
      finally {
        pending = false;
        for (const input of dialog.querySelectorAll("input,button,select")) input.disabled = false;
        save.disabled = !confirm;
      }
    }
    dialog.oncancel = event => { if (pending) event.preventDefault(); };
    field("close").onclick = () => dialog.close();
    field("template").onclick = () => {
      const link = document.createElement("a");
      link.href = "data:text/csv;charset=utf-8," + encodeURIComponent("name,category,kind,k_W_mK,rho_kg_m3,cp_J_kgK,source,viscosity_Pa_s\r\n");
      link.download = "thego-materials.csv";
      link.click();
    };
    field("templates").onclick = () => run(async()=>{
      const response=await fetch("/api/plugins/thermal_registry/library/templates");
      if (!response.ok) throw Error("Templates unavailable.");
      const templates=await response.json();
      reset(); text=bundle=null;field("file").value="";columns.replaceChildren();
      for (const [file,header] of Object.entries(templates)){
        const a=document.createElement("a");a.className="link-btn";a.download=a.textContent=file;
        a.href="data:text/csv;charset=utf-8,"+encodeURIComponent(header+"\r\n"); columns.append(a);
      }
    });
    field("file").onchange = () => run(async () => {
      reset();
      columns.replaceChildren();
      const files=[...field("file").files], file=files[0];
      text=null;bundle=null;
      if (files.length>6 || files.some(f=>f.size>1048576)) throw Error("Choose up to 6 files, 1 MiB each.");
      if(files.length===1 && /\.zip$/i.test(file.name)){
        const archive=await new Promise((resolve,reject)=>{
          const reader=new FileReader(); reader.onerror=()=>reject(reader.error);
          reader.onload=()=>resolve(reader.result.split(",")[1]);reader.readAsDataURL(file);
        });
        bundle={archive};columns.textContent=file.name;return;
      }
      const header=file?(await file.slice(0,4096).text()).split(/\r?\n/)[0].split(",").map(x=>x.trim().replaceAll('"',"")):[];
      const supplement=/^(properties|correlations|sources|plasticity|composites)\.csv$/;
      if(files.length>1 || file && supplement.test(file.name)
        || header.some(h=>["material_id","E_GPa","nu","cte_ppm_K","cte_ppm","yield_MPa","strength_MPa","tensile_MPa","G_GPa","bulk_GPa"].includes(h))){
        bundle={files:{}};
        for(const f of files){
          const name=files.length===1&&!supplement.test(f.name)?"materials.csv":f.name;
          if(Object.hasOwn(bundle.files,name))throw Error("Duplicate file "+name);
          bundle.files[name]=new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer());
        }
        columns.textContent=files.map(f=>f.name).join(" · ");return;
      }
      if (!file || file.size > 1048576) throw Error("Choose a UTF-8 CSV up to 1 MiB.");
      text = new TextDecoder("utf-8", { fatal:true }).decode(await file.arrayBuffer());
      const {headers, fields, units} = await call({ text });
      for (const header of headers) {
        const label = document.createElement("label"), select = document.createElement("select");
        select.className = "select";
        select.dataset.header = header;
        select.add(new Option("Map this column", "")); select.add(new Option("Ignore column", "-"));
        for (const field of Object.keys(fields)) select.add(new Option(field + (units[field] ? " · " + units[field] : ""), field));
        select.value = Object.hasOwn(fields, header) ? header : "";
        label.append(header, select);
        columns.append(label);
      }
    });
    columns.onchange = field("duplicates").onchange = reset;
    const payload = () => bundle ? {...bundle, duplicates:field("duplicates").value} : ({ text, duplicates:field("duplicates").value,
      ignored:[...columns.querySelectorAll("select")].filter(x=>x.value==="-").map(x=>x.dataset.header),
      mapping:Object.fromEntries([...columns.querySelectorAll("select")].filter(x => x.value && x.value!=="-").map(x => [x.dataset.header, x.value])) });
    field("preview").onclick = () => run(async () => {
      reset();
      if (!bundle && (!text || !columns.querySelector("select"))) throw Error("Choose a CSV first.");
      if(bundle?.targets && [...columns.querySelectorAll("select")].some(s=>!s.value)) throw Error("Choose an existing version for every material ID.");
      const data = await call(payload());
      if(data.needs_targets){
        columns.replaceChildren();
        const active=library();
        if(!active.length)throw Error("Include materials.csv to create materials, or add a card first.");
        bundle.targets=Object.create(null);
        for(const mid of data.needs_targets){
          const label=document.createElement("label"), select=document.createElement("select");
          select.className="select";select.add(new Option("Choose source version",""));
          for(const card of active)select.add(new Option(card.name+" · "+card.id.slice(0,8),card.id));
          select.onchange=()=>{bundle.targets[mid]=select.value;};
          label.append(mid,select);columns.append(label);
        }
        status.textContent="Select versions and preview again. Each import creates a new version replacing the listed properties. Original versions stay unchanged.";
        return;
      }
      const table = document.createElement("table");
      table.innerHTML = "<thead><tr><th>Line</th><th>Name</th><th>Properties and units</th><th>Action</th></tr></thead>";
      const body=table.createTBody();
      for (const row of data.rows) {
        const tr = body.insertRow();
        if (row.error) tr.dataset.error = "";
        const values = row.draft ? Object.entries({...row.draft.properties,...row.draft.extra,...row.draft.laws})
          .map(([key,v]) => {
            const p=v.points?.length?v.points:v.grid;
            const range=v.range_K||(p?.length?[Math.min(...p.map(r=>r[0])),Math.max(...p.map(r=>r[0]))]:null);
            const label=v.value??(v.kind?v.kind+(range?" "+range.join("–")+" K":""):v);
            return (row.changed?.includes(key)?"Update ":"")+key+" "+label+" "+(data.units?.[key]||"");
          }).join(" · ")+(row.draft.plastic?.length?" · "+row.draft.plastic.length+" plastic points":"") : "—";
        for (const text of [row.line, row.name, values, row.error || row.action]) tr.insertCell().textContent = text;
        if(row.draft && inspect){
          const show=document.createElement("button");show.className="link-btn";show.textContent="Inspect properties";
          show.onclick=()=>run(()=>inspect(row.draft));
          tr.cells[1].append(document.createElement("br"),show);
        }
        if(row.inputs?.length){
          const details=document.createElement("details"),label=document.createElement("summary");
          label.textContent="Source rows · "+row.inputs.length;details.append(label);
          for(const s of row.inputs){
            const line=document.createElement("div");line.textContent=s;details.append(line);
          }
          tr.cells[2].append(details);
        }
      }
      report.append(table);
      confirm = data.confirm;
      status.textContent = confirm ? data.count + " to import" : "No changes. Check errors or skipped rows.";
    });
    save.onclick = () => run(async () => {
      if (!confirm) return;
      const data = await call({...payload(), confirm});
      reset();
      dialog.close();
      await saved(data.created, !option.hidden && assign.checked);
    });
    return () => {
      reset();
      text=bundle=null;
      field("file").value = "";
      field("duplicates").value = "skip";
      columns.replaceChildren();
      option.hidden=!isPicker();assign.checked=!option.hidden;
      dialog.showModal();
    };
  }
  return {mount};
})();
