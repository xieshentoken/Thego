/* Inspect projects without switching the active case or changing the open result. */
(() => {
  const dlg = document.createElement("dialog");
  dlg.id = "storage-dialog";
  dlg.className = "case-dialog";
  dlg.setAttribute("aria-labelledby", "st-title");
  const tabs = ["Projects", "Files", "Unused", "Settings"];
  dlg.innerHTML = `
    <header>
      <div class="st-row"><h2 id="st-title">Storage</h2>
        <button class="icon-btn" id="st-close" aria-label="Close storage" autofocus>✕</button>
      </div>
      <nav role="tablist" aria-label="Storage sections">${tabs.map(name =>
        `<button role="tab" id="st-tab-${name}" aria-controls="st-${name}">${name === "Unused" ? "Unused files" : name}</button>`).join("")}</nav>
    </header>
    <div class="st-body">
      <section id="st-Projects" role="tabpanel" aria-labelledby="st-tab-Projects">
        <div class="st-grid st-head"><span>Project</span><span>Mode</span>
          <span title="Indexed file size, including shared blocks">File size</span><span>Runs</span><span></span></div>
        <div id="st-projects"></div>
      </section>
      <section id="st-Files" role="tabpanel" aria-labelledby="st-tab-Files" hidden>
        <div class="st-row st-filters">
          <select class="select" aria-label="Inspect project" id="st-project"></select>
          <select class="select" aria-label="Record category" id="st-filter"></select>
          <button class="act" id="st-refresh" title="Rebuild the selected project index">Refresh</button>
        </div>
        <div id="st-list" role="region" aria-label="Project records"></div>
      </section>
      <section id="st-Unused" role="tabpanel" aria-labelledby="st-tab-Unused" hidden>
        <div class="st-row"><h3>Unused files</h3><button class="act sm" id="st-rescan">Refresh</button></div>
        <p class="caption">Legacy trash and completed Colab caches without a case. To restore a deleted item, use Put Back in Finder, then refresh here.</p>
        <div id="st-unused-list"></div>
      </section>
      <section id="st-Settings" role="tabpanel" aria-labelledby="st-tab-Settings" hidden>
        <h3>Data location</h3>
        <p id="st-location"></p>
        <label for="st-destination">New data folder</label>
        <div class="st-row">
          <input class="input" id="st-destination" placeholder="Absolute path to a new folder" spellcheck="false" autocomplete="off">
          <button class="act" id="st-choose">Choose folder…</button>
        </div>
        <p class="caption" id="st-copy-info"></p>
        <div class="st-row">
          <button class="act" id="st-check">Check migration</button>
          <button class="act primary" id="st-start" disabled>Restart &amp; migrate…</button>
          <button class="act" id="st-cancel-copy" hidden>Cancel copy</button>
        </div>
        <div id="st-report" hidden>
          <p id="st-summary" role="status"></p>
          <progress id="st-progress" aria-label="Migration progress" hidden></progress>
          <div id="st-review" hidden>
            <p id="st-confirm-text"></p>
            <div class="st-row">
              <button class="act" id="st-back">Cancel</button>
              <button class="act primary" id="st-confirm">Confirm restart &amp; migration</button>
            </div>
          </div>
          <button id="st-reload" class="act" hidden>Reload workbench</button>
        </div>
        <details id="st-later"><summary>On next launch</summary>
          <button class="act" id="st-copy" disabled>Schedule verified copy…</button>
        </details>
        <h3>Analyzer cache · All projects</h3>
        <p class="caption" id="st-cache-size" role="status"></p>
        <div class="st-row">
          <label for="st-cache-limit">Limit (MiB)</label>
          <input type="number" class="input" id="st-cache-limit" required min="0" max="16384" step="1">
          <button class="act" id="st-cache-apply">Apply limit</button>
          <button class="act" id="st-cache-clear">Clear cache</button>
        </div>
        <p class="caption">0 disables disk caching. Clearing derived data preserves projects and results.</p>
        <h3>Retention · All projects</h3>
        <label><input type="checkbox" id="st-auto"> Automatically prepare completed runs</label>
        <label><input type="checkbox" id="st-keep"> Keep full workspaces for future restarts</label>
        <p class="caption">Applies to future checkpoints. Retired restart files cannot be recovered here.</p>
        <button class="act primary" id="st-save">Save settings</button>
      </section>
    </div>
    <footer class="st-row">
      <span class="caption" id="st-free"></span>
      <span id="st-message" role="status" aria-live="polite"></span>
      <button class="act" id="st-import">Import archive…</button>
      <input type="file" hidden id="st-file" accept=".zip">
    </footer>`;
  document.body.append(dlg);
  const find = name => dlg.querySelector("#st-" + name);
  const project = find("project"), filter = find("filter"), message = find("message");
  const body = dlg.querySelector(".st-body");
  const cache = new Map(), refreshed = new Set();
  const element = (tag, text, className="") => Object.assign(document.createElement(tag), {textContent:text, className});
  const size = n => n >= 2**30 ? (n/2**30).toFixed(2)+" GiB" : n >= 2**20 ? (n/2**20).toFixed(1)+" MiB" : (n/1024).toFixed(1)+" KiB";
  let working = false, generation = 0, activeTab;

  async function api(route, opts) {
    const response = await fetch("/api/storage"+route, opts);
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.detail || "Operation failed."), {http:response.status});
    return data;
  }

  function status(text="", error=false) {
    message.textContent = text;
    message.classList.toggle("st-error", error);
  }
  async function run(task, text="Checking project files…") {
    if (working) return;
    working = true;
    body.inert = find("import").disabled = true;
    status(text);
    try { status(await task()); }
    catch (err) { status(err.message, true); }
    finally { body.inert = find("import").disabled = working = false; }
  }

  function unused() {
    run(() => TrashActions.inventory(find("unused-list"), run), "Checking unused files…");
  }
  find("rescan").onclick = unused;
  function show(name) {
    activeTab = name;
    for (const k of tabs) {
      const selected = k === name;
      const tab = find("tab-"+k);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      find(k).hidden = !selected;
    }
    find("import").hidden = name !== "Projects";
    body.scrollTop = 0;
    if (!working) status();
    if (name === "Files") renderFiles();
    if (name === "Unused") unused();
  }
  tabs.forEach((name,i) => {
    const tab = find("tab-"+name);
    tab.onclick = () => show(name);
    tab.onkeydown = e => {
      const pos = {ArrowLeft:i-1, ArrowRight:i+1, Home:0, End:tabs.length-1}[e.key];
      if (pos == null) return;
      e.preventDefault();
      const next = tabs[(pos+tabs.length)%tabs.length];
      show(next);
      find("tab-"+next).focus();
    };
  });

  function projectRow(info, index) {
    const row = find("projects").children[index];
    const name = element("button", info.name, "st-link");
    name.title = "Inspect files · " + info.name;
    name.onclick = () => {
      project.value = info.id;
      show("Files");
      inspect();
    };
    const archived = Boolean(info.archive);
    const more = element("button", "•••", "st-more");
    more.setAttribute("aria-label", "Actions for " + info.name);
    more.setAttribute("aria-expanded", "false");
    const actions = element("div", "", "st-row st-actions");
    actions.hidden = true;
    more.onclick = () => {
      actions.hidden = !actions.hidden;
      more.setAttribute("aria-expanded", String(!actions.hidden));
    };
    const state = element("span", archived ? "Archived" : "Reanalysis", "st-mode");
    actions.append(element("span", archived ? "Snapshot · "+size(info.archive.bytes) : "Reanalysis · " +
      info.runs.filter(r => r.transfer === "Packaged").length+" thermal packages", "caption"));
    if (archived) {
      const link = element("a","Download snapshot","act sm");
      link.href = "/api/storage/"+info.id+"/archive";
      actions.append(link);
    }
    for (const action of (archived ? ["restore"] : ["prepare","archive"])) {
      const label = {prepare:"Prepare Reanalysis", archive:"Archive project", restore:"Restore project"}[action];
      const button = element("button",label,"act sm");
      button.onclick = () => manage(info, index, action);
      actions.append(button);
    }
    if (!archived) {
      const remove = element("button", "Delete project…", "act sm case-danger");
      remove.onclick = () => TrashActions.review("project", info.id, () => window.location.reload());
      actions.append(remove);
    }
    row.replaceChildren(name, state, element("span",size(info.bytes)), element("span",info.runs.length), more, actions);
  }

  async function readProject(item, index, force=false) {
    const version = generation;
    const info = await api("/"+item.id+(force ? "?refresh=true" : ""));
    if (version !== generation || !dlg.open || (!force && refreshed.has(item.id))) return;
    if (info.id !== item.id) throw Error("Project changed. Reopen Storage.");
    if (force) refreshed.add(info.id);
    cache.set(info.id, info);
    projectRow(info, index);
    if (activeTab === "Files" && project.value === item.id) renderFiles();
  }

  const confirmText = {
    prepare:"Verify thermal transfers and remove redundant mesh copies, processor folders and earlier iterations? This can remove restart capability.",
    archive:"Create a verified snapshot and lock thermal edits? Large projects need extra space and may take several minutes.",
    restore:"Reopen this project for thermal edits? The existing snapshot will be kept."
  };
  function manage(info, index, action) {
    if (!confirm(info.name+"\n\n"+confirmText[action])) return;
    run(async () => {
      const result = await api("/"+info.id+"/"+action,{method:"POST"});
      await readProject(info,index,true);
      await updateFree();
      return action === "prepare" ? result.transfers+" checked · "+result.deferred.length+" deferred. "+
        result.deferred.map(v=>v.error).join(" ") : "Project updated.";
    },"Verifying data. Keep Thego running.");
  }

  function record(title, summary, path) {
    const d = element("details","");
    const head = element("summary","");
    head.append(element("span",title),element("small",summary));
    d.append(head,element("p",path,"st-path"));
    find("list").append(d);
    return d;
  }
  function renderList() {
    const list = find("list");
    list.replaceChildren();
    const item = cache.get(project.value);
    if (!item) return;
    if (filter.value === "History") {
      for (const run of item.runs) {
        const stage = run.stage?.replace(/problem([12])/gi,"Problem $1").replace(/^verify-/,"Verification · ");
        const title = [run.tool,stage].filter(Boolean).join(" · ");
        const summary = [run.transfer, run.accepted === false ? "Unaccepted" : null,
          Number.isFinite(run.peak) ? (run.peak-273.15).toFixed(3)+" °C" : null].filter(Boolean).join(" · ");
        const d = record(title,summary,run.source);
        d.append(element("p",[run.case,run.location,"Version "+run.version].join(" · "),"caption"));
      }
    } else {
      for (const file of item.artifacts.filter(a => a.category === filter.value)) {
        const d = record(file.path.split("/").at(-1),size(file.bytes),file.path);
        d.append(element("p","SHA-256 "+file.sha256,"st-path"));
        const url = "/api/storage/"+item.id+"/download?"+new URLSearchParams({path:file.path});
        const link = element("a","Download","act sm");
        link.href = url;
        d.append(link);
        if (file.path.endsWith(".json") && file.bytes < 2**20) {
          const view = element("button","View JSON","act sm");
          view.onclick = async () => {
            const pre = d.querySelector("pre");
            if (pre) { pre.remove(); view.textContent = "View JSON"; return; }
            view.disabled = true;
            try {
              const res = await fetch(url);
              const data = await res.json();
              if (!res.ok) throw Error(data.detail || "Preview failed.");
              d.append(element("pre", JSON.stringify(data,null,2)));
              view.textContent = "Hide JSON";
            } catch (e) { status(e.message, true); }
            finally { view.disabled = false; }
          };
          d.append(view);
        }
      }
    }
    if (!list.childElementCount) list.append(element("p","No records yet.","caption"));
  }
  function renderFiles() {
    const item = cache.get(project.value);
    const type = filter.value;
    filter.disabled = !item;
    find("refresh").disabled = !project.value;
    if (!item) {
      filter.replaceChildren();
      find("list").textContent = project.value ? "Waiting for project records…" : "No projects yet.";
      return;
    }
    const categories = ["History",...new Set(item.artifacts.map(a=>a.category))];
    filter.replaceChildren(...categories.map(v=>new Option(v,v)));
    SelectLabel.fit(filter);
    if (categories.includes(type)) filter.value = type;
    renderList();
  }
  // Other projects use the catalog for the overview. Refresh their files on first inspection.
  async function inspect() {
    const id = project.value, index = project.selectedIndex, version = generation;
    if (!refreshed.has(id)) {
      cache.delete(id);
      renderFiles();
      await run(() => readProject({id}, index, true));
      if (version !== generation || !dlg.open) return;
      if (!cache.has(id)) find("list").textContent = "Unable to load records. Select Refresh to retry.";
    } else renderFiles();
    project.focus();
  }
  project.onchange = inspect;
  filter.onchange = renderList;
  find("refresh").onclick = () => run(() => readProject({id:project.value},project.selectedIndex,true));

  function available(info) {
    find("free").textContent = size(info.available)+" available";
  }
  async function analyzerCache(opts){
    const info=await api("/analyzer/cache",opts);
    find("cache-limit").value=info.limit;
    find("cache-size").textContent=(info.bytes/1048576).toFixed(1)+" MiB used · "+(info.limit?info.limit+" MiB limit":"Disabled");
  }
  find("cache-apply").onclick=()=>{
    const input=find("cache-limit");
    if(!input.reportValidity())return;
    const limit=input.valueAsNumber;
    run(async()=>{
      await analyzerCache({method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({limit})});
      await updateFree();return "Analyzer cache limit saved.";
    },"Updating cache…");
  };
  find("cache-clear").onclick=()=>run(async()=>{
    await analyzerCache({method:"DELETE"});
    await updateFree();return "Analyzer disk cache cleared.";
  },"Clearing derived data…");
  async function updateFree() { available(await api("")); }
  async function populate(list, version) {
    for (const [i,item] of list.entries()) {
      if (version !== generation || !dlg.open) return;
      if (refreshed.has(item.id)) continue;
      try { await readProject(item, i, i === 0); }
      catch (err) {
        if (generation !== version) return;
        const retry = element("button", "Retry", "act sm");
        retry.onclick = () => run(() => readProject(item,i,true));
        const row = find("projects").children[i];
        row.replaceChildren(element("span",item.name),element("small", err.message,"st-load-error"),retry);
        if (project.value === item.id) find("list").textContent = err.message;
      }
    }
  }
  async function open() {
    const version = ++generation;
    cache.clear();
    refreshed.clear();
    project.replaceChildren();
    find("projects").replaceChildren();
    find("list").replaceChildren();
    filter.replaceChildren();
    find("Settings").inert = true;
    show("Projects");
    const info = await api("");
    if (version !== generation || !dlg.open) return;
    available(info);
    await move.reset(info);
    await analyzerCache().catch(err=>{find("cache-size").textContent=err.message;});
    if (version !== generation || !dlg.open) return;
    find("auto").checked = info.settings.automatic;
    find("keep").checked = info.settings.keep_workspace;
    find("Settings").inert = false;
    const active = document.getElementById("project-select").value;
    const projects = [...info.projects].sort((a,b) => Number(b.id === active)-Number(a.id === active));
    for (const item of projects) {
      project.add(new Option(item.name,item.id));
      const row = element("div","","st-grid");
      row.append(element("span",item.name),element("span","Loading…","caption"));
      find("projects").append(row);
    }
    SelectLabel.fit(project);
    if (!projects.length) find("projects").textContent = "No projects yet.";
    if (activeTab === "Files") renderFiles();
    populate(projects,version);
  }
  document.getElementById("storage-open").onclick = () => {
    if (working) return;
    dlg.showModal();
    run(open);
  };
  find("close").onclick = () => dlg.close();
  dlg.onclose = () => { ++generation; };

  find("save").onclick=()=>run(async()=>{
    await api("/settings",{method:"PUT",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({automatic:find("auto").checked,keep_workspace:find("keep").checked})});
    return "Settings saved.";
  });
  const move = StorageMove.create({dlg,find,api,run,status,size,show});
  function schedule(path) {
    run(async()=>{
      await api("/location",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({path})});
      await move.reset(await api(""));
      return path ? "Scheduled for next launch." : "Scheduled copy cancelled.";
    });
  }
  find("copy").onclick=()=>{
    const path=find("destination").value.trim();
    if (!path) { find("destination").focus(); status("Enter a new data location.", true); return; }
    if(confirm("Copy all projects and private connection settings to "+path+" and switch to the verified copy on the next launch? Use a trusted disk.")) schedule(path);
  };
  find("cancel-copy").onclick=()=>schedule("");
  find("import").onclick=()=>find("file").click();
  find("file").onchange=()=>{
    const file=find("file").files[0];
    find("file").value="";
    if(!file || !confirm("Import this trusted Thego archive into an unused project name and reload the workbench? Save any pending edits first.")) return;
    run(async()=>{
      const body=new FormData();
      body.append("file",file);
      await api("/import",{method:"POST",body});
      window.location.reload();
    },"Restoring and verifying the archive…");
  };
})();
