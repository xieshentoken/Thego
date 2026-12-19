"use strict";
window.ThegoMechanics = (() => {
  // During an in-place update an older process may serve these static files.
  const curves = document.currentScript?.dataset.curves === "1";
  const version = document.currentScript?.dataset.review;
  let extended = false, iterative = false;
  async function loadCards() {
    const [list, support] = await Promise.all([
      api(root + "/cards"), MechanicalReview.capabilities(version, api)
    ]);
    extended = support.review;
    iterative = support.iterative;
    return list;
  }
  const open = document.getElementById("mechanics-open");
  const dialog = document.createElement("dialog");
  dialog.id = "tm";
  dialog.className = "case-dialog";
  dialog.setAttribute("aria-labelledby", "tm-title");
  dialog.innerHTML = `<header><div><h2 id="tm-title">Thermal stress</h2><p id="tm-sub"></p></div>
    <button class="act" id="tm-close">Close</button></header>
    <div class="body"><section class="viewport"><div id="tm-tools" class="bar"></div>
      <div class="scene"><canvas aria-label="Structural mesh"></canvas></div>
      <div class="stack"><small class="bar" id="tm-legend"></small>
      <div class="bar"><button class="act" id="tm-reset">Isometric</button><button class="act" id="tm-top">Top</button>
      <small>Drag to rotate · Scroll to zoom</small></div></div></section>
      <section class="panel"><nav class="bar"></nav><div class="stack" id="tm-panel"></div></section></div>
    <footer><output role="status"></output><div id="tm-buttons" class="bar"></div></footer>`;
  document.body.append(dialog);
  const el = (id) => dialog.querySelector("#tm-" + id),
    nav = dialog.querySelector("nav"),
    panel = el("panel");
  const root = "/api/mechanics",
    path = (r) => root + "/" + encodeURIComponent(r.case) + "/" + r.id;
  const view = mechanicalView(dialog.querySelector("canvas"), el("legend"), (face) => {
    if (data?.U || !cfg || !el("Supports")) return;
    selected = face;
    tab("Supports");
    render();
  });
  el("close").onclick = () => dialog.close();
  el("reset").onclick = () => view.reset();
  el("top").onclick = () => view.reset(true);
  let job,
    cfg,
    data,
    selected,
    solid,
    sources,
    timer,
    revision = 0,
    currentTab;
  dialog.onclose = () => {
    clearTimeout(timer);
    ++revision;
  };
  function message(text = "", error = false) {
    const out = dialog.querySelector("output");
    out.textContent = text;
    out.classList.toggle("error", error);
  }
  const guard =
    (fn) =>
    async (...args) => {
      try {
        await fn(...args);
      } catch (err) {
        message(err.message, true);
      }
    };
  const button = (id, label, primary = false) =>
    `<button id="tm-${id}" class="act${primary ? " primary" : ""}">${label}</button>`;
  function input(label, obj, key, type = "number", id = key) {
    const value = obj[key] ?? "";
    return `<label>${label}<input class="input" type="${type}" step="any" value="${esc(value)}" id="tm-${id}"></label>`;
  }
  function select(label, id, options, value) {
    return `<label>${label}<select id="tm-${id}" class="select">${SelectLabel.markup}${Object.entries(options)
      .map(([v, t]) => `<option value="${esc(v)}" ${String(value) === v ? "selected" : ""}>${esc(t)}</option>`)
      .join("")}</select></label>`;
  }
  function bind(obj, keys, update) {
    for (const key of keys.split(" ")) {
      const node = el(key);
      if (!node) continue;
      node.oninput = () => {
        obj[key] = node.type === "number" ? (node.value === "" ? null : +node.value) : node.value;
      };
      if (update)
        node.onchange = () => {
          node.oninput();
          update();
        };
    }
  }
  const choices = (arr) => Object.fromEntries(arr.map((f) => [f, f]));
  const solids = () =>
    Object.fromEntries(Object.entries(cfg.settings.materials).map(([k, m]) => [k, k + " · " + (data?.materials?.[k]?.name || m.name)]));
  const pair = (...items) => '<div class="pair">' + items.join("") + "</div>";
  function start(title) {
    ++revision;
    clearTimeout(timer);
    dialog.classList.remove("cards");
    data = cfg = null;
    sourceMode = "custom";
    selectedCard = "";
    if (!dialog.open) dialog.showModal();
    el("title").textContent = title;
    el("sub").textContent =
      el("tools").textContent =
      el("buttons").textContent =
      nav.textContent =
      panel.textContent =
      el("legend").textContent =
        "";
    dialog.querySelector("canvas").hidden = true;
    view.reset();
    message("Loading…");
    return revision;
  }
  const layers = {
    vm: "von Mises · MPa",
    principal: "Max principal · MPa",
    minimum: "Min principal · MPa",
    strain: "Equivalent strain",
    U: "Displacement · µm",
    T: "Temperature · K",
    vd: "Diamond · fraction",
    warp: "Warpage · µm",
  };
  function render() {
    if (!data) return;
    const field = el("layer")?.value,
      part = el("part")?.value;
    const markers = data.markers?.[field] || [];
    view.scene(data, { field, part, scale: +el("scale")?.value || 0, face: selected, markers });
  }
  function tools() {
    el("tools").innerHTML =
      select("Visible parts", "part", { "": "All solids", ...solids() }, "") +
      (data.U ? select("Field", "layer", layers, "vm") + input("Deformation ×", { scale: 0 }, "scale") : "");
    for (const k of ["part", "layer", "scale"])
      if (el(k))
        el(k).onchange = () => {
          if (k === "layer" && el(k).value === "warp") el("part").value = "";
          render();
        };
    render();
  }
  async function setup(id, previous) {
    const rev = start("Thermal stress");
    let p;
    if (previous)
      p = {
        path: previous.path,
        iteration: previous.iteration,
        sources: [{ value: previous.source, label: previous.source }],
      };
    else if (typeof id === "string") p = await api(root + "/parent/" + encodeURIComponent(id));
    else
      p = {
        path: id.path,
        iteration: id.iteration,
        sources: [
          { value: id.stage === "baseline" ? "baseline" : "verification", label: id.name + " · Step " + id.iteration },
        ],
      };
    const base = { path: p.path, iteration: p.iteration, source: p.sources[0].value };
    const [payload, list] = await Promise.all([post(root + "/setup", base), loadCards()]);
    if (rev !== revision) return;
    cards = list;
    data = payload;
    sources = p.sources;
    const faces = Object.keys(data.patches);
    const lid =
      faces
        .filter((f) => data.design.includes(+f.split(":")[0]) && f.includes(":Z+:"))
        .sort((a, b) => data.patches[b].length - data.patches[a].length)[0] || faces[0];
    cfg = previous || {
      ...base,
      execution: "local",
      session: "",
      cores: 2,
      settings: {
        mesh: data.mesh,
        basis: "demo",
        reference_K: 293.15,
        materials: structuredClone(data.materials),
        lid_face: lid,
        supports: [],
        steps: [1],
        contact: null,
      },
      search: {
        kind: "saved",
        symmetry: "none",
        pitch_mm: 1,
        percent: 40,
        plane: [0, 1, 0, 0],
        iterations: 3,
        limit_K: 357,
        max_vm: 300,
        max_principal: 300,
        max_warp: 25,
        verify: false,
        cfd_steps: 150,
      },
    };
    if (cfg.settings.mesh !== data.mesh) throw Error("Mesh changed. Reselect the parent and its faces.");
    selected = cfg.settings.supports[0]?.face || null;
    solid = Object.keys(cfg.settings.materials)[0];
    el("sub").textContent =
      data.case +
      " · " +
      data.points.length.toLocaleString() +
      " nodes · " +
      (data.version ? "Local CalculiX " + data.version : "No local ccx");
    tools();
    tab("Study");
    controls();
    const jobs = await api(root + "/jobs");
    if (rev !== revision) return;
    const pending = jobs.find((j) => j.case === data.case && ["running", "waiting"].includes(j.status));
    if (pending) watch(pending);
  }
  const identity = () => ({path: cfg.path, source: cfg.source, iteration: cfg.iteration ?? null});
  const pinned = () => extended ? {...cfg.settings, parent: identity()} : cfg.settings;
  async function confirmEngineering(run) {
    const before = JSON.stringify(cfg);
    const rev = revision;
    message("Checking saved load, contact, restraints and material ranges…");
    const result = await post(root + "/engineering-review", {...cfg, settings:pinned()});
    if (rev !== revision || before !== JSON.stringify(cfg)) throw Error("Inputs changed. Review again.");
    const warning = result.no_strength.length ? result.no_strength.length + " solids without strength data." :
      "Check that each failure criterion applies to this material.";
    if (!run) {
      message("Saved load, mounting and material checks passed. " + warning);
      return;
    }
    if (window.confirm("Confirm material sources, reference temperature, contact and mounting for this run. " + warning))
      return result.stamp;
  }
  function controls() {
    message(
      cfg.settings.basis === "demo"
        ? "Demo only · Illustrative data. Empty supports use 3-2-1 restraints."
        : "Engineering inputs · Check material sources and mounting.",
    );
    el("buttons").innerHTML =
      button("load", "Load setup") + button("save", "Save setup") + button("run", "Run analysis", true);
    el("save").onclick = guard(async () => {
      const saved = await post(root + "/" + data.case + "/library", pinned());
      message(saved.revision ? "Mechanical setup saved · " + saved.revision.slice(0,8) : "Mechanical setup saved.");
    });
    el("load").onclick = guard(async () => {
      const saved = await api(root + "/" + data.case + "/library");
      if (saved.linear_solver === "iterative_cholesky" && (cfg.execution!=="local" || cfg.search.kind!=="saved"))
        throw Error("Select local CPU and Saved thermal field to load this iterative setup.");
      if (saved.mesh !== data.mesh) throw Error("The saved faces belong to another mesh.");
      if (saved.parent && Object.entries(identity()).some(([k,v])=>saved.parent[k]!==v))
        throw Error("This setup belongs to another thermal parent. Use matching history.");
      if (extended && !saved.parent && !window.confirm("Legacy setup has no thermal parent. Review before using these inputs?")) return;
      cfg.settings = saved;
      sourceMode = "custom";
      selectedCard = "";
      selected = saved.supports[0]?.face || null;
      tools();
      tab(currentTab);
      controls();
    });
    el("run").onclick = guard(async () => {
      el("run").disabled = true;
      const rev = revision;
      try {
        const review_stamp = extended && cfg.settings.basis === "engineering" ? await confirmEngineering(true) : undefined;
        if (extended && cfg.settings.basis === "engineering" && !review_stamp) { el("run").disabled=false; return; }
        const job = await post(root + "/jobs", {...cfg, settings:pinned(), review_stamp});
        if (rev === revision) watch(job);
      } catch (e) {
        if (el("run")) el("run").disabled = false;
        throw e;
      }
    });
  }
  function tab(name) {
    currentTab = name;
    const sections = { Study: study, Materials: materials, Supports: supports };
    nav.innerHTML = Object.keys(sections)
      .map((n) => button(n, n, n === name))
      .join("");
    for (const n of Object.keys(sections)) el(n).onclick = () => tab(n);
    sections[name]();
    panel.parentElement.scrollTop = 0;
  }
  function study() {
    const s = cfg.search,
      local = cfg.execution === "local",
      saved = s.kind === "saved",
      search = s.kind.startsWith("problem"),
      joint = s.kind === "problem3";
    const kinds = {
      saved: "Saved thermal field",
      copper: "Pure copper",
      uniform: "Uniform composite",
      problem1: "Problem 1 · Minimise diamond",
      problem2: "Problem 2 · Minimise temperature",
      problem3: "Problem 3 · Thermal & mechanical",
    };
    panel.innerHTML =
      select(
        "Parent temperature",
        "source",
        Object.fromEntries(sources.filter((s) => !s.reason).map((s) => [s.value, s.label])),
        cfg.source,
      ) +
      sources
        .filter((s) => s.reason)
        .map((s) => `<p>${esc(s.label)} · ${esc(s.reason)}</p>`)
        .join("") +
      (cfg.source === "final" && local ? select("Design study", "kind", kinds, s.kind) : "") +
      (joint
        ? '<p class="note">Minimise peak chip temperature within the diamond budget and all three mechanical limits. Discrete local search uses the full thermal model.</p>'
        : "") +
      (!saved && s.kind !== "copper"
        ? pair(
            input(s.kind === "uniform" ? "Local diamond (%)" : "Budget (% design volume)", s, "percent"),
            joint || s.kind === "problem1" ? input("Chip limit (K)", s, "limit_K") : "",
          )
        : "") +
      (search
        ? pair(
            select(
              "Mirror plane",
              "symmetry",
              { none: "Free", x: "X centre", y: "Y centre", xy: "X and Y", plane: "Custom plane" },
              s.symmetry,
            ),
            input("Gradient steps", s, "iterations"),
          ) +
          (s.symmetry !== "none"
            ? pair(
                input("Group pitch (mm)", s, "pitch_mm"),
                s.symmetry === "plane" ? input("nx, ny, nz, offset (mm)", s, "plane", "text") : "",
              )
            : "")
        : "") +
      (joint
        ? pair(
            input("Lid von Mises (MPa)", s, "max_vm"),
            input("Chip tensile (MPa)", s, "max_principal"),
            input("Warpage (µm)", s, "max_warp"),
            select("Independent recheck", "verify", { false: "Prediction only", true: "OpenFOAM + ccx" }, s.verify),
          ) + (s.verify ? input("OpenFOAM iterations", s, "cfd_steps") : "")
        : "") +
      pair(
        select(
          "Material basis",
          "basis",
          { demo: "Demonstration", engineering: "Engineering inputs" },
          cfg.settings.basis,
        ),
        input("Stress-free T (K)", cfg.settings, "reference_K"),
      ) +
      pair(
        select(
          "Execution",
          "execution",
          saved ? { local: "Local CPU", colab: "Colab CPU" } : { local: "Local CPU" },
          cfg.execution,
        ),
        input("CPU threads", cfg, "cores"),
      ) +
      (iterative && local && saved ? select("Linear solver", "linear_solver",
        {default:"CalculiX default",iterative_cholesky:"Iterative Cholesky · linear only · 90 min limit"},
        cfg.settings.linear_solver || "default") +
        (cfg.settings.linear_solver==="iterative_cholesky" ?
          '<p class="caution">Up to 10,000 nodes the direct result is retained for accuracy. Larger meshes use iterative sensitivity analysis only.</p>' : "") : "") +
      (!local
        ? input("Named Colab session", cfg, "session", "text") +
          '<p class="caution">Use a signed-in CPU session with ccx installed. The generated input deck includes mesh, materials and loads.</p>'
        : "");
    if (el("linear_solver")) bind(cfg.settings, "linear_solver", study);
    bind(cfg, "source execution", () => {
      if (cfg.execution !== "local") delete cfg.settings.linear_solver;
      s.kind = "saved";
      s.verify = false;
      study();
    });
    bind(cfg, "cores session");
    bind(cfg.settings, "basis", controls);
    bind(cfg.settings, "reference_K", () => {
      if (Object.values(cfg.settings.materials).some(m => m.converted_reference_K != null && m.converted_reference_K !== cfg.settings.reference_K))
        message("Stress-free temperature changed. Reload STEP materials and choose how to handle frozen CTE.");
    });
    bind(s, "kind", () => {
      if (s.kind !== "saved") delete cfg.settings.linear_solver;
      s.verify = false;
      study();
    });
    bind(s, "symmetry", study);
    bind(s, "iterations percent limit_K pitch_mm max_vm max_principal max_warp cfd_steps");
    if (el("plane"))
      el("plane").oninput = () => {
        s.plane = el("plane").value.split(",").map(Number);
      };
    if (el("verify"))
      el("verify").onchange = () => {
        s.verify = el("verify").value === "true";
        study();
      };
  }
  let cards = {}, sourceMode = "custom", selectedCard = "";
  document.getElementById("lib-mechanical").onclick = guard(async () => {
    const rev = start("Mechanical cards");
    dialog.classList.add("cards");
    const list = await loadCards();
    if (rev !== revision) return;
    cards = list;
    solid = "1";
    cfg = { settings: { materials: { 1: { name: "", source: "", rows: [{ fraction: 0, K: 293.15 }], plastic: [] } } } };
    el("sub").textContent = "Local library · Save a new revision to keep earlier analyses unchanged.";
    message("Assign a saved revision from Thermal stress → Materials.");
    materials();
  });
  async function reviewParts(exact) {
    const rev = revision, before = JSON.stringify(cfg);
    const current = () => rev === revision && JSON.stringify(cfg) === before;
    if (exact && cfg.search.kind !== "saved") throw Error("Choose Saved thermal field for an exact load check.");
    const button = el(exact ? "range" : "check");
    button.disabled = true;
    message(exact ? "Reading the saved thermal field and checking each solid…" : "Reading materials and history…");
    try {
      const report = await post(root + "/material-review", {...identity(),mesh:data.mesh,
        materials:cfg.settings.materials,reference_K:cfg.settings.reference_K,exact,
        frozen_cte:el("freeze-cte").value});
      if (!current()) return;
      message("Review the selected thermal parent before saving.");
      MechanicalReview.show({report,cards,cfg,current,exact,apply(settings) {
        if (settings.linear_solver==="iterative_cholesky") cfg.execution="local";
        cfg.settings = settings;
        selectedCard = "";
        selected = settings.supports[0]?.face || null;
        sourceMode = "custom";
        tools();tab("Materials");controls();
        message("Draft updated · "+settings.reference_K+" K. Save setup to keep this revision.");
      }});
    } finally { button.disabled=false; }
  }
  function materials() {
    const m = cfg.settings.materials[solid];
    const advanced=m.norton?"norton":m.orthotropic?"orthotropic":"standard";
    const extras=advanced==="orthotropic"?["E2_GPa","E3_GPa","nu13","nu23","G12_GPa","G13_GPa","G23_GPa",...(extended ? ["cte2_ppm","cte3_ppm"] : [])]:advanced==="norton"?["A","n"]:[];
    const cols = MechanicalMaterials.columns;
    const mode = data ? sourceMode : "library";
    const modesAtT = ["E_GPa","nu","cte_ppm"].filter(key => {
      const values = new Map();
      return m.rows.some(row => {
        if (values.has(row.fraction)) return row[key] !== values.get(row.fraction);
        values.set(row.fraction, row[key]);
        return false;
      });
    });
    if (curves && m.orthotropic_T) {
      for (const k of MechanicalCurves.directional)
        if (new Set(m.orthotropic_T.map(r=>r[k])).size>1) modesAtT.push(k);
    }
    const showPlastic = m.plastic.length || m.hardening_T?.length;
    panel.innerHTML =
      (data ? '<div class="tm-part">' + select("Part", "solid", solids(), solid)
        + (cfg.settings.basis === "demo" ? '<span class="badge">Demo</span>' : "") + "</div>" : "") +
      (extended && data ? '<div class="bar">'+button("check","Check completeness")+button("range","Validate load")+
        (cfg.settings.basis==="engineering"?button("validate","Engineering review"):"")+'</div>' : "") +
      (m.quality==="estimate" ? '<p class="caution">Estimate · for sensitivity studies only.</p>' : "") +
      MechanicalMaterials.source({inStudy: !!data, cards, select, button, selected: selectedCard, mode}) +
      (curves ? '<div class="stack" id="tm-curves"></div>' : "") +
      '<h3 class="tm-property-heading">Mechanical properties</h3>' +
      select("Constitutive model","constitutive",{standard:"Isotropic · optional plasticity",orthotropic:"Orthotropic · material axes",norton:"Norton · 1 s hold"},advanced) +
      (advanced==="orthotropic"?"<p>Rows specify E1 and ν12. Enter the remaining properties below. α2 and α3 (ppm/K) follow the material axes. Leave both blank for isotropic CTE.</p>":
       advanced==="norton"?"<p>A in MPa⁻ⁿ s⁻¹, n ≥ 1. One 1 s hold, no contact or plasticity. Local saved design only.</p>":"")+
      (extras.length ? '<div class="pair">' + extras.map(k=>input(k,m[advanced],k)).join("") + "</div>" : "") +
      (m.cte_conversion ? '<p class="caption">'+esc(m.cte_conversion)+'</p>' : "") +
      (extended && data && modesAtT.length && new Set(m.rows.map(r=>r.K)).size>1 ?
        '<div class="bar tm-freeze"><small>Vary with T</small>'+
        modesAtT.map(k=>'<label><input type="checkbox" checked id="tm-vary-'+k+'">'+(cols[k]||k)+'</label>').join("")+
        input("Freeze others at K",{at:cfg.settings.reference_K},"at")+button("freeze","Apply modes")+'</div>' : "") +
      MechanicalMaterials.table(m.rows, esc) +
      '<div class="bar">' + button("add", "Add property row") +
      '<span tabindex="0" title="One row per fraction and temperature. A single elastic row is constant within its evidence range." aria-label="A single elastic row is constant within its evidence range.">ⓘ</span></div>' +
      '<details class="tm-section" id="tm-advanced"' + (showPlastic || m.strength_MPa != null ? " open" : "") +
      '><summary>Advanced properties</summary><div class="stack">' +
      input("Legacy von Mises reference (MPa, diagnostic only)", m, "strength_MPa") +
      '<div id="tm-limits" class="stack"></div>' +
      (advanced==="norton" && !showPlastic ? "" :
      "<strong>Plastic hardening</strong>" +
      (m.hardening_T?.length ? "<p>" + m.hardening_T.length + " temperature-dependent hardening points</p>" : "") +
      m.plastic
        .map(
          (r, i) =>
            `<div class="bar">${input("Yield (MPa)", r, 0, "number", "yield" + i)}${input("Plastic strain", r, 1, "number", "strain" + i)}${button("drop" + i, "−")}</div>`,
        )
        .join("") +
      button("plastic", "Add yield point")) +
      '</div></details><details class="tm-section" id="tm-revision"' + (!data ? " open" : "") + '>' +
      '<summary>Source &amp; revision</summary><div class="stack">' + input("Material", m, "name", "text") +
      input("Source / revision", m, "source", "text") +
      (m.revision ? "<small>Based on "+esc(m.revision)+"</small>" : "")+
      (m.property_sources ? "<pre>"+esc(JSON.stringify(m.property_sources,null,2))+"</pre>" : "")+ '</div></details>' +
      '<div class="bar">' + button("save-card", "Save as revision") +
        (data && extended ? button("new-card","New custom material") : "") + "</div>";

    if (extended) MechanicalReview.limits(el("limits"),m,curves);
    if (curves) {
      const rev=revision;
      MechanicalCurves.mount(el("curves"),{card:m, cards, library:!data, guard,
        async refresh(count) {
          const list=await api(root+"/cards");
          if (rev!==revision || cfg.settings.materials[solid]!==m) return;
          cards=list;materials();message(count+" new revisions · "+Object.keys(cards).length+" available.");
        },
        replace(next) {
          cfg.settings.materials[solid]=next; selectedCard="";materials();
          message("Review the equivalent stack, then save a new revision.");
        }
      });
    }
    if (extended && data) {
      el("new-card").onclick = () => {
        if (!window.confirm("Clear this solid’s material in the draft and enter new sourced values?")) return;
        cfg.settings.materials[solid]={name:"",source:"",rows:[{fraction:0,K:cfg.settings.reference_K}],plastic:[]};
        sourceMode="custom";selectedCard="";materials();el("revision").open=true;el("name").focus();
      };
      el("check").onclick = guard(()=>reviewParts(false));
      el("range").onclick = guard(()=>reviewParts(true));
      if (el("validate")) el("validate").onclick = guard(()=>confirmEngineering(false));
      if (el("freeze")) el("freeze").onclick = guard(async()=>{
        const varying = modesAtT.filter(k=>el("vary-"+k).checked);
        const before=JSON.stringify(cfg), rev=revision, tag=solid;
        const next=await post(root+"/select-properties",{material:m,varying,at_K:el("at").valueAsNumber,
          reference_K:cfg.settings.reference_K});
        if (rev!==revision || tag!==solid || before!==JSON.stringify(cfg)) return;
        cfg.settings.materials[tag]=next;
        materials();message("Updated this solid only. Reassign the original card to restore frozen columns.");
      });
    }
    const modes = panel.querySelectorAll("[data-source]");
    for (const control of modes) {
      control.onclick = () => {
        sourceMode = control.dataset.source;
        for (const btn of modes) btn.setAttribute("aria-pressed", String(btn === control));
        el("from-library").hidden = sourceMode !== "library";
        el("from-step").hidden = sourceMode !== "step";
        if (sourceMode === "custom") el("revision").open = true;
      };
    }
    el("card").onchange = () => {
      selectedCard = el("card").value;
      el("apply-card").disabled = !selectedCard;
    };
    el("card").onchange();
    const policy = () => "&frozen_cte=" + encodeURIComponent(el("freeze-cte").value);
    if (data) {
      el("from-step").insertAdjacentHTML("beforeend",
        select("Frozen CTE on next STEP import", "freeze-cte", {
          rebase:"Rebase to stress-free T, then freeze", keep:"Keep original value · constant approximation"
        }, "rebase") + button("step-all","Review all parts"));

      el("step-all").onclick=guard(async()=>{
        const rev=revision, ref=cfg.settings.reference_K, original=JSON.stringify(cfg.settings.materials);
        const current=()=>rev===revision && cfg?.settings.reference_K===ref &&
          original===JSON.stringify(cfg.settings.materials) && dialog.open;
        const result=await api(root+"/"+encodeURIComponent(data.case)+"/step-materials?reference_K="+encodeURIComponent(ref)+policy());
        if(!current())return;
        const review=MaterialMatrix.dialog("Saved STEP properties · "+ref+" K","tm-batch");
        const list=MaterialMatrix.el("div","","lib-scroll"),table=document.createElement("table");
        list.append(table);
        const heading=table.createTHead().insertRow();
        for(const label of ["Use","Part","Current","Replacement or reason to skip"])
          heading.append(MaterialMatrix.el("th",label));
        const body=table.createTBody(),choices=[];
        for(const [id,old] of Object.entries(cfg.settings.materials)){
          const next=result.materials[id],name=data.materials[id]?.name||id;
          const line=body.insertRow(-1),cell=line.insertCell();
          if(next){
            const box=document.createElement("input");
            box.type="checkbox";box.checked=old.source.startsWith("Demo");
            box.setAttribute("aria-label","Replace "+name);
            cell.append(box);choices.push({box,id,next});
          }
          line.insertCell().textContent=name;
          line.insertCell().textContent=old.name+" · "+old.source.slice(0,30);
          const planned=line.insertCell();
          if(next){
            planned.textContent=next.name+" · "+next.rows.length+" rows"+(next.composite_max!=null?" · Estimate":"");
            if (next.cte_conversion) planned.textContent += " · "+next.cte_conversion;
            planned.title=next.source;
          }else planned.textContent=(result.skipped[id]||"Unavailable").replace("Select STEP properties: ","Needs ");
        }
        const bar=MaterialMatrix.el("footer"),status=MaterialMatrix.el("span");
        review.append(list,bar);bar.append(status);
        MaterialMatrix.button(bar,"Select available",()=>{for(const c of choices)c.box.checked=true;count();});
        const apply=MaterialMatrix.button(bar,"Apply selected",()=>{
          if(!current()){status.textContent="Setup changed. Close and review again.";apply.disabled=true;return;}
          for(const {box,id,next} of choices)if(box.checked)cfg.settings.materials[id]=next;
          selectedCard="";review.close();materials();tools();message("Updated this draft. Review sources and save setup to keep changes.");
        });
        function count(){
          const n=choices.filter(c=>c.box.checked).length;
          status.textContent=n+(n===1?" replacement · ":" replacements · ")+(table.rows.length-1-n)+" unchanged";
          apply.disabled=!n;
        }
        table.onchange=count;count();
      });
    }
    if (data) el("step-card").onclick = guard(async()=>{
      const rev=revision, id=solid, ref=cfg.settings.reference_K;
      const card=await api(root+"/"+encodeURIComponent(data.case)+"/step-material/"+id+"?reference_K="+encodeURIComponent(ref)+policy());
      if(rev!==revision || solid!==id || ref!==cfg.settings.reference_K) return;
      if(!window.confirm("Replace mechanical values on solid "+id+" with "+card.name+" from the saved STEP setup? "+
        card.rows.length+" rows · secant CTE at "+ref+" K. "+(card.cte_conversion || "")))return;
      cfg.settings.materials[id]=card;
      selectedCard = "";
      materials();tools();
      message("Using saved STEP material. Review the table and mounting before solving.");
    });
    el("apply-card").onclick = () => {
      const card = cards[el("card").value];
      if (!card) return message("Choose a card first.", true);
      cfg.settings.materials[solid] = extended ? {...structuredClone(card),revision:el("card").value} : structuredClone(card);
      materials();
      if (data) tools();
      message(
        data
          ? "Assigned to this study. Save setup to reuse the assignment."
          : "Edit the values and save a new revision.",
      );
    };
    el("save-card").onclick = guard(async () => {
      const rev = revision;
      const { id } = await post(root + "/cards", m);
      const list = await api(root + "/cards");
      if (rev !== revision || !el("card")) return;
      cards = list;
      materials();
      el("card").value = id;
      el("card").onchange();
      message("Saved mechanical revision " + id.slice(0, 8));
    });
    if (data)
      el("solid").onchange = (e) => {
        solid = e.target.value;
        selectedCard = "";
        materials();
        el("part").value = solid;
        render();
      };
    el("constitutive").onchange=e=>{
      const next=e.target.value;
      delete m.orthotropic;delete m.orthotropic_T;delete m.orientation;delete m.norton;
      if(next!=="standard")m[next]={};
      materials();
    };
    if(extras.length)bind(m[advanced],extras.join(" "));
    bind(m, "name source strength_MPa");
    m.rows.forEach((r, i) => {
      for (const k of Object.keys(cols))
        el(k + i).oninput = (e) => {
          r[k] = e.target.valueAsNumber;
        };
      el("remove" + i).disabled = m.rows.length === 1;
      el("remove" + i).onclick = () => {
        m.rows.splice(i, 1);
        materials();
      };
    });
    el("add").onclick = () => {
      m.rows.push({ ...m.rows.at(-1) });
      materials();
      el("fraction" + (m.rows.length - 1)).focus();
    };
    m.plastic.forEach((r, i) => {
      ["yield", "strain"].forEach((k, j) => {
        el(k + i).oninput = (e) => {
          r[j] = e.target.valueAsNumber;
        };
      });
      el("drop" + i).onclick = () => {
        m.plastic.splice(i, 1);
        materials();
      };
    });
    if (el("plastic")) el("plastic").onclick = () => {
      m.plastic.push([0, 0]);
      materials();
      el("yield" + (m.plastic.length - 1)).focus();
    };
  }
  function supports() {
    const s = cfg.settings,
      patches = Object.keys(data.patches),
      outside = choices(patches.filter((k) => k.includes(":outer:")));
    const types = {
      fixed: "Fixed",
      normal: "Normal",
      symmetry: "Symmetry",
      displacement: "Displacement",
      pressure: "Pressure",
      preload: "Bearing preload",
    };
    panel.innerHTML =
      select("Lid measurement face", "lid_face", choices(patches), s.lid_face) +
      button("measure", "Use selected face for warpage") +
      "<p>Click the 3D mesh or choose an exterior patch. Each planar patch includes all coplanar facets on that solid with the same normal.</p>" +
      select("Exterior face", "face", outside, selected) +
      pair(
        select("Boundary", "type", types, "fixed"),
        select("Displacement axis", "axis", { 0: "X", 1: "Y", 2: "Z" }, 2),
      ) +
      input("Displacement (mm), pressure (MPa) or preload (N)", { value: 0 }, "value") +
      select("Opposite bearing face for preload", "opposite", outside, "") +
      button("attach", "Add boundary") +
      s.supports
        .map(
          (r, i) => `<div class="bar">${button("pick" + i, esc(types[r.type] + " · " + r.face))}
      <small>${r.type === "displacement" ? "XYZ"[r.axis] : ""} ${r.value} ${esc(r.opposite || "")}</small>${button("del" + i, "Remove")}</div>`,
        )
        .join("") +
      input("Load factors, ending at 1", s, "steps", "text") +
      select(
        "Interfaces",
        "contact",
        { bond: "Fully bonded", pair: "Release one contact pair" },
        s.contact ? "pair" : "bond",
      ) +
      (s.contact
        ? pair(
            select("Slave", "slave", solids(), s.contact.slave),
            select("Master", "master", solids(), s.contact.master),
            input("Friction coefficient", s.contact, "friction"),
            input("Normal stiffness (N/mm³)", s.contact, "stiffness"),
            input("Stick slope (N/mm³)", s.contact, "stick"),
          ) + "<p>Two-body interfaces only. Use zero friction for sliding. Restrain each body against rigid motion.</p>"
        : "");
    bind(s, "lid_face", () => {
      selected = s.lid_face;
      render();
    });
    el("measure").disabled = !selected;
    el("measure").onclick = () => {
      el("lid_face").value = s.lid_face = selected;
    };
    el("face").onchange = (e) => {
      selected = e.target.value;
      el("measure").disabled = false;
      render();
    };
    if (selected?.includes(":bond:")) {
      el("face").value = "";
      el("attach").disabled = true;
      message("Interface selected. Use it for warpage or choose an exterior face for a boundary.");
    }
    el("face").addEventListener("change", () => {
      el("attach").disabled = false;
      message();
    });
    el("attach").onclick = () => {
      const type = el("type").value,
        face = el("face").value;
      selected = face;
      s.supports.push({
        face,
        type,
        axis: +el("axis").value,
        value: el("value").valueAsNumber,
        opposite: type === "preload" ? el("opposite").value : null,
      });
      supports();
      render();
    };
    s.supports.forEach((r, i) => {
      el("del" + i).onclick = () => {
        s.supports.splice(i, 1);
        supports();
      };
      el("pick" + i).onclick = () => {
        selected = r.face;
        el("face").value = selected;
        el("part").value = r.face.split(":")[0];
        render();
      };
    });
    el("steps").oninput = (e) => {
      s.steps = e.target.value.split(",").map(Number);
    };
    el("contact").onchange = (e) => {
      s.contact = e.target.value === "bond" ? null : { slave: 1, master: 2, stiffness: 1e5, friction: 0, stick: 1e4 };
      supports();
    };
    if (s.contact) bind(s.contact, "slave master stiffness friction stick");
  }
  function watch(row) {
    const rev = revision;
    nav.innerHTML = "";
    panel.innerHTML = "<h3>Solver activity</h3><pre></pre>";
    const poll = guard(async () => {
      const j = (await api(root + "/jobs")).find((t) => t.id === row.id);
      if (rev !== revision) return;
      if (!j || j.status === "done") return review(row);
      panel.querySelector("pre").textContent = j.log.join("\n");
      message(j.error || j.status, !!j.error);
      if (j.status === "running") {
        el("buttons").innerHTML = button("cancel", "Cancel job");
        el("cancel").onclick = guard(async () => {
          await post(path(j) + "/cancel", {});
          message("Cancellation requested.");
        });
        timer = setTimeout(poll, 1300);
      } else if (j.status === "waiting") {
        el("buttons").innerHTML = button("resume", "Reconnect", true);
        el("resume").onclick = guard(async () => {
          await post(path(j) + "/resume", {});
          poll();
        });
      } else {
        el("buttons").innerHTML = button("edit", "Edit inputs");
        el("edit").onclick = () => {
          tab("Study");
          controls();
        };
      }
    });
    el("buttons").textContent = "";
    poll();
  }
  const metrics = {
    peak_K: "Chip peak · K",
    chip_delta_K: "Chip spread · K",
    fraction_percent: "Diamond · %",
    diamond_mm3: "Diamond · mm³",
    vm_MPa: "Lid von Mises · MPa",
    principal_MPa: "Chip principal · MPa",
    max_um: "Max displacement · µm",
    warpage_um: "Warpage · µm",
    p99_MPa: "P99 away from supports · MPa",
  };
  const table = (head, rows) =>
    `<table><thead><tr>${head.map((s) => "<th>" + esc(s) + "</th>").join("")}</tr></thead><tbody>${rows
      .map((row) => "<tr>" + row.map((v) => "<td>" + esc(v) + "</td>").join("") + "</tr>")
      .join("")}</tbody></table>`;
  const checks = (items) =>
    Object.entries(items || {})
      .map(([k, v]) => k.replaceAll("_", " ") + " " + (v ? "✓" : "✗"))
      .join(" · ");
  const review = guard(async (row) => {
    const rev = start("Structural result");
    const [r, all] = await Promise.all([api(path(row)), api(root)]);
    if (rev !== revision) return;
    cfg = r.request;
    selected = null;
    const v = r.verification,
      m = r.prediction,
      demo = cfg.settings.basis === "demo";
    el("title").textContent = r.label + " · " + r.verdict;
    el("sub").textContent = cfg.execution + " · CalculiX " + r.engine.version + " · " + r.id.slice(0, 8);
    const comparable = all.filter((t) => t.comparison === r.comparison && t.case === r.case);
    const different = all.filter((t) => t.comparison !== r.comparison && t.case === r.case);
    const target = {case:r.case, path:"cases/"+r.case+"/mechanics/"+r.id};
    const analyzer = globalThis.ThegoAnalyzer?.link(target, "result");
    const fields = guard(async (recheck) => {
      if (analyzer) analyzer.href = ThegoAnalyzer.url(target,recheck ? "recheck" : "result");
      const local = ++revision;
      message("Loading fields…");
      dialog.querySelector("canvas").hidden = true;
      el("compare").classList.remove("primary");
      const payload = await api(path(row) + "?field=true&recheck=" + recheck);
      if (local !== revision) return;
      data = payload;
      tools();
      for (const [k, on] of [
        ["predict", !recheck],
        ["recheck", recheck],
      ])
        el(k)?.classList.toggle("primary", on);
      message(
        "Surface colours show facet averages. Peaks use full element or nodal data. Pink crosses locate extrema, including hidden points.",
      );
    });
    const analysis = () => {
      panel.innerHTML =
        (demo ? '<p class="caution">Demonstration only · Illustrative properties or mounting.</p>' : "") +
        (v
          ? `<p class="note">OpenFOAM · Step ${v.iteration} · ${v.accepted ? "Accepted" : "Not accepted"}<br>${esc(checks(v.checks))}<br>Balance error ${fmt(Math.max(...Object.values(v.energy_error)) * 100, 2)}% · Raw chip peak ${fmt(v.peak_K, 3)} K<br>Recheck · ${esc(checks(v.constraints))}</p>`
          : "") +
        (r.checks ? `<p>Prediction · ${esc(checks(r.checks))}</p>` : "") +
        table(
          v ? ["Metric", "Predicted", "Remapped"] : ["Metric", "Result"],
          Object.entries(metrics).map(([k, l]) => [l, fmt(m[k], 3), ...(v ? [fmt(v.metrics[k], 3)] : [])]),
        ) +
        `<p>Prediction · Lid element ${m.vm_element} · Chip element ${m.principal_element} · Warpage nodes ${m.warp_nodes.join(" / ")}</p>
        ${v ? `<p>Recheck · Lid element ${v.metrics.vm_element} · Chip element ${v.metrics.principal_element} · Warpage nodes ${v.metrics.warp_nodes.join(" / ")}</p>` : ""}
        <p>${esc(cfg.settings.lid_face)} · ${m.near_support_elements} elements touch restraints. Only P99 excludes them.</p>
        <p>Parent · ${esc(cfg.path)}<br>Structural mesh · ${esc(cfg.settings.mesh.slice(0, 16))}</p>` +
        (r.search.history
          ? `<p>${r.search.variables} variables · ${esc(r.search.parameterization)} · Maximum group residual ${Math.max(r.search.final_mirror_residual || 0, ...r.search.history.map((h) => h.mirror_residual)).toExponential(2)}</p>`
          : "") +
        (r.search.coupled
          ? table(
              ["Trial", "K", "Lid MPa", "Chip MPa", "Warp µm", "Limits"],
              r.search.coupled.map(({ metrics: t, checks: c }, i) => [
                (i === r.search.winner ? "✓ " : "") + (i + 1),
                fmt(t.peak_K, 3),
                fmt(t.vm_MPa),
                fmt(t.principal_MPa),
                fmt(t.warpage_um),
                Object.keys(c)
                  .filter((k) => !c[k])
                  .join(", ") || "OK",
              ]),
            )
          : "") +
        (r.engine?.qualification ? '<p class="caution">'+esc(r.engine.qualification)+'</p>' : "") +
        (curves ? MechanicalCurves.assessment(m,cfg.settings,"Strength · prediction",table)+
           (v ? MechanicalCurves.assessment(v.metrics,cfg.settings,"Strength · recheck",table) : "") :
           '<p class="caution">Stress alone does not establish a safety margin.</p>') +
        (Object.keys(m.strength_checks||{}).length ? '<details><summary>Strength details · final load</summary><pre>'+
          esc(JSON.stringify(m.strength_checks,null,2))+'</pre></details>' : "") +
        `<details><summary>Inputs, checks and search history</summary><pre>${esc(JSON.stringify({ settings: cfg.settings, study: cfg.search, search: r.search, ratios: m.strength_ratios }, null, 2))}</pre></details>`;
    };
    const compare = () => {
      panel.innerHTML =
        "<h3>Matched analyses</h3><p>Same mesh, study, load, properties, supports, reference temperature, recipes and temperature method. Values are from the primary solve.</p>" +
        table(
          ["Design", "Dia. %", "K", "ΔK", "Lid MPa", "Chip MPa", "U µm", "PV µm"],
          comparable.map((t) => [
            t.name + " · " + t.execution + " " + t.id.slice(0, 5),
            ...["fraction_percent", "peak_K", "chip_delta_K", "vm_MPa", "principal_MPa", "max_um", "warpage_um"].map(
              (k) => fmt(t.metrics[k]),
            ),
          ]),
        ) +
        `<p>${different.length} excluded for different settings, mesh or source.</p>` +
        comparable
          .map((t) => button(t.id, esc(t.name + " · " + t.execution + " " + t.id.slice(0, 5)), t.id === r.id))
          .join("");
      for (const t of comparable) el(t.id).onclick = () => review(t);
    };
    nav.innerHTML =
      button("predict", v ? "Prediction" : "Result", true) +
      (v ? button("recheck", "Recheck") : "") +
      button("compare", "Compare");
    el("predict").onclick = () => {
      analysis();
      fields(false);
    };
    if (v)
      el("recheck").onclick = () => {
        analysis();
        fields(true);
      };
    el("compare").onclick = () => {
      compare();
      for (const id of ["predict", "recheck", "compare"]) el(id)?.classList.toggle("primary", id === "compare");
    };
    el("buttons").innerHTML =
      `<a class="act" href="${path(row)}/deck" download>Download deck</a>` + button("reuse", "Reuse inputs");
    if (analyzer) el("buttons").prepend(analyzer);
    el("reuse").onclick = guard(() => setup(null, cfg));
    analysis();
    await fields(false);
  });
  open.onclick = guard(() => setup(job));
  return {
    review,
    setJob(id) {
      job = id;
      open.hidden = !id;
    },
    switching(flag) {
      open.disabled = flag;
    },
  };
})();
