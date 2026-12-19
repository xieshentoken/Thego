/* Read-only parent review. Apply only an explicit, non-stale user selection to the draft. */
"use strict";
const MechanicalReview = (() => {
  // An earlier server can serve new static assets before it is restarted.
  async function capabilities(version, get) {
    if (version === "2") return {review:true, iterative:true};
    let schema;
    try {
      schema = await get("/openapi.json");
    } catch (error) {
      if (error.status !== 404) throw error;
    }
    const models = schema?.components?.schemas;
    const review = !!models?.Submission?.properties?.review_stamp &&
      !!models.Settings?.properties?.parent && !!models.Material?.properties?.allowables &&
      ["material-review","select-properties","engineering-review"].every(
        path => schema.paths?.["/api/mechanics/"+path]?.post);
    return {review, iterative:review && !!models.Settings.properties.linear_solver};
  }
  function show({ report, cards, cfg, current, apply, exact }) {
    const { el, dialog, button, select } = MaterialMatrix;
    const ref = cfg.settings.reference_K;
    const modal = dialog(exact ? "Temperature & fraction checks" : "Material completeness", "tm-review");
    const bar = el("div", "", "lib-row");
    const list = el("div", "", "lib-scroll"), table = document.createElement("table");
    const foot = el("footer"), summary = el("span");
    const details = el("small", "", "review-note");
    modal.append(bar, details, list, foot);
    list.append(table);
    const history = report.history;
    const parts = Object.entries(report.parts);
    const pending = [];
    const count = (predicate) => parts.filter(([,p]) => predicate(p.check)).length;
    const unbound = p => !Object.keys(p.choices).length;
    details.textContent = [
      report.study, cfg.iteration && "Step " + cfg.iteration, ref + " K reference",
      parts.length + " solids", parts.filter(([,p])=>unbound(p)).length + " without parent or STEP mechanics",
      count(c => c.errors.length) + " invalid in draft",
      count(c => c.estimated) + " estimates", count(c => !c.strength) + " without strength",
      exact ? "Saved load checked" : "Load range not checked",
      report.extra.length && "Unexpected solids " + report.extra.join(", ")
    ].filter(Boolean).join(" · ");
    const filter = select("Show solids", [["all","All solids"],["estimates","Estimates"],["errors","Input errors"],
      ["missing","No strength"],["unbound","No parent or STEP mechanics"]]);
    const options = [["","Choose replacements"],["CFD","Reuse CFD materials"],["STEP","Saved STEP"]];
    for (const kind of Object.keys(report.matches))
      options.push(["lib-"+kind, kind === "T" ? "Library · variable T" : "Library · fixed"]);
    for (const item of history)
      options.push(["old-"+item.id,"History · "+item.id.slice(0,8)+" · "+item.settings.reference_K+" K"]);
    const source = select("Replacement source",options);
    bar.append(filter,source);
    const replace = button(bar,"Review candidates", () => {
      for (const p of pending) if (!p.line.hidden) {
        p.pick.value = source.value;
        update(p);
      }
      recount();
    });
    replace.disabled = true;
    source.onchange = () => { replace.disabled = !source.value; };
    const header = table.createTHead().insertRow();
    for (const text of ["Solid","Parent / STEP","Draft elastic & CTE","Load K · fraction","Strength","Current source","Replacement"])
      header.append(el("th",text));
    const body = table.createTBody();
    function update(item) {
      const card = item.choices.get(item.pick.value);
      const mismatch = card?.converted_reference_K != null && card.converted_reference_K !== ref;
      item.use.disabled = !card || mismatch;
      item.use.checked = false;
      item.reason.textContent = mismatch ? "Requires reference " + card.converted_reference_K+" K" :
        card ? card.name+(item.pick.value==="lib-T" && new Set(card.rows.map(r=>r.K)).size===1 ? " · fixed only" : "") : item.pick.value ? item.missing[item.pick.value] || "No matching revision" : "";
      item.reason.title = card?.source || "";
    }
    for (const [id,p] of parts) {
      const line = body.insertRow(), c = p.check, old = cfg.settings.materials[id];
      const use = el("input"); use.type="checkbox"; use.setAttribute("aria-label","Replace "+p.name);
      line.insertCell().append(use,document.createTextNode(" "+id+" · "+p.name));
      const heat = p.thermal;
      const thermal = line.insertCell();
      thermal.textContent = [["k","kx","k_Cu"],["rho","rho_Cu"],["cp","cp_Cu"]]
        .map(keys=>keys.find(k=>heat[k]!=null)||"—").join(" / ");
      thermal.title = JSON.stringify(heat);
      const found = Object.keys(p.choices);
      const missing = p.skipped.CFD || p.skipped.Result || p.skipped.STEP;
      thermal.append(el("small", found.length ? "Mechanics · "+found.join(", ") :
        (missing || "No saved mechanics").replace("Select STEP properties: ", "Missing ")));
      const props = line.insertCell();
      props.textContent = c.errors.length ? c.errors.join(" · ") : c.varying.length ?
        "T · "+c.varying.join(", ") : "Fixed";
      if (c.errors.length) props.className="review-error";
      line.insertCell().textContent = c.load ?
        c.load.map(v=>v.toFixed(2)).join("–")+" · "+c.fractions.map(v=>(100*v).toFixed(1)+"%").join("–") :
        c.range && c.range[0] !== c.range[1] ? "Table "+c.range.join("–") : "Unchecked";
      line.insertCell().textContent = c.uncovered?.length ? "Out of range · "+c.uncovered.join(", ") :
        c.criteria?.length ? c.criteria.join(", ") : c.strength ? "VM limit" : "Not supplied";
      const origin = line.insertCell();
      origin.textContent = (c.estimated ? "Estimate · " : "")+(old?.name || "Missing");
      origin.title = old?.source || "";
      const choices = new Map([["CFD",p.choices.Result || p.choices.CFD],["STEP",p.choices.STEP]]);
      for (const [kind,group] of Object.entries(report.matches)) {
        const revision=group[id];
        if (cards[revision]) choices.set("lib-"+kind,{...cards[revision],revision});
      }
      for (const item of history) {
        if (item.settings.reference_K===ref) choices.set("old-"+item.id,item.settings.materials[id]);
      }
      const pick=select("Candidate for "+p.name,[["","Keep current"],...options.slice(1)]);
      const reason=el("small");
      line.insertCell().append(pick,reason);
      const item={id,line,use,pick,reason,choices,check:c,unbound:unbound(p),missing:{...p.skipped,CFD:p.skipped.CFD||p.skipped.Result}};
      pending.push(item); update(item);
      pick.onchange=()=>{update(item);recount();};
      use.onchange=()=>recount();
    }
    filter.onchange=()=>{
      for (const p of pending) {
        const c=p.check;
        p.line.hidden=!({all:true,estimates:c.estimated,errors:c.errors.length,missing:!c.strength,unbound:p.unbound}[filter.value]);
        if (p.line.hidden) p.use.checked=false;
      }
      recount();
    };
    foot.append(summary);
    button(foot,"Select available",()=>{
      for (const p of pending) p.use.checked=!p.line.hidden && !p.use.disabled;
      recount();
    });
    const restore = button(foot,"Restore setup",()=>{
      const previous=history.find(r=>"old-"+r.id===source.value);
      if (!previous || !current()) return;
      if (!window.confirm("Restore all materials, supports and the "+previous.settings.reference_K+
          " K reference from this saved analysis? This replaces the current draft only.")) return;
      modal.close();apply(structuredClone(previous.settings));
    });
    source.addEventListener("change",()=>{restore.hidden=!source.value.startsWith("old-");});
    restore.hidden=true;
    const commit=button(foot,"Apply selected",()=>{
      if (!current()) {summary.textContent="Draft changed. Reopen this check.";return;}
      const next=structuredClone(cfg.settings);
      for (const p of pending) if (p.use.checked) next.materials[p.id]=structuredClone(p.choices.get(p.pick.value));
      modal.close();apply(next);
    });
    function recount() {
      const n=pending.filter(p=>p.use.checked).length;
      summary.textContent=n+" selected · Changes apply to this draft only";
      commit.disabled=!n;
    }
    recount();
  }
  function limits(host, material, curves) {
    const {el,button} = MaterialMatrix;
    const labels={yield:"Yield · von Mises",tension:"Tension · max principal",compression:"Compression · min principal"};
    if (curves && material.orthotropic) {
      for (const k of ["1","2","3"]) for(const kind of ["tension","compression"])
        labels[kind+k]="Axis "+k+" · "+kind;
      for (const k of ["12","13","23"]) labels["shear"+k]="Shear "+k;
    }
    host.append(el("small",curves ? "Positive magnitudes · K, MPa per line. A single point requires explicit bounds to cover other temperatures." :
      "Optional strength limits · K, MPa per line. One point is constant. Supply positive magnitudes."));
    for (const [key,label] of Object.entries(labels)) {
      const box=el("details"), content=el("div","","stack");
      box.append(el("summary",label+(material.allowables?.[key]?" · supplied":"")),content);
      const field=(name,tag)=>{
        const wrapper=el("label",name), control=el(tag,"","input");
        wrapper.append(control);content.append(wrapper);return control;
      };
      const source=field("Source","input"), points=field("Temperature and strength","textarea");
      const limit=material.allowables?.[key];
      source.value=limit?.source||"";
      points.value=(limit?.points||[]).map(row=>row.join(", ")).join("\n");
      const interval=curves ? field("Single point only · optional minimum K, maximum K","input") : null;
      if (interval) {
        interval.value=limit?.valid_K?.join(", ")||"";
        interval.oninput=update;
      }
      function update(){
        material.allowables ||= {};
        if (!source.value.trim() && !points.value.trim()) {
          delete material.allowables[key];
          if (material.evidence) delete material.evidence[key];
        }
        else material.allowables[key]={source:source.value.trim(),points:points.value.trim().split(/\n/).map(
          line=>line.trim().split(/[,\s]+/).map(Number))};
        if (material.allowables[key] && interval?.value.trim())
          material.allowables[key].valid_K=interval.value.trim().split(/[,\s]+/).map(Number);
        box.firstChild.textContent=label+(material.allowables[key]?" · supplied":"");
      }
      source.oninput=points.oninput=update;
      button(content,"Clear limit",()=>{source.value=points.value="";if(interval)interval.value="";update();});
      host.append(box);
    }
  }
  return {show,limits,capabilities};
})();
