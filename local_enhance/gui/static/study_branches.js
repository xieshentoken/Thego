"use strict";
const StudyBranches = (() => {
  const pct = value => LocalFraction.percent(value);
  function warning(domain, sample) {
    return Number.isFinite(sample) && LocalFraction.cap(domain) > sample
      ? "Material model extrapolated above " + pct(sample) + " diamond." : "";
  }
  function mount({api, getCase, current, domain, error, refresh, editedBudget, busy, changed}) {
    const $ = id => document.getElementById("branch-" + id);
    const box = document.getElementById("study-branches");
    const select = $("source"), budget = $("budget"), form = $("form"), message = $("message");
    let key, pending = false, options = [], locked;
    const chosen = () => options.find(item => item.id === select.value);
    function report(text, failed = false) {
      message.textContent = text;
      message.dataset.error = String(failed);
    }
    function preview() {
      const row = chosen(), local = domain();
      if (!row || !local) return;
      const note = warning(local, row.sample);
      $("domain").dataset.warning = String(!!note);
      $("domain").textContent = error() || [
        "Baseline " + row.baseline + " · step " + row.iteration,
        "Saved cap " + pct(row.cap) + " → Optimiser " + LocalFraction.describe(local),
        "P1 " + (local.quantize_levels?.map(pct).join(" / ") || "continuous"),
        "P2 " + local.problem2.levels.map(pct).join(" / "), note
      ].filter(Boolean).join(" · ");
      const share = budget.valueAsNumber, volume = BudgetRange.volumeAtPercent(share,row.reference_mm3);
      const valid = share > 0 && share <= 100 && volume > 0;
      $("volume").textContent = !row.ready ? "Frozen baseline files unavailable." : !valid
        ? "Enter a budget above 0% and at most 100% of Design parts."
        : "Total budget " + BudgetRange.describe(volume,row.reference_mm3) + ". Create first, then start either optimisation.";
      form.querySelector("button").disabled = locked || pending || !row.ready || !valid || !!error();
      $("select").disabled = locked || pending || row.id === current()?.id;
    }
    function reset() {
      budget.value = editedBudget?.() ?? chosen()?.budget_percent ?? "";
      report(""); preview();
    }
    function render(state, disabled) {
      options = state?.studies || [];
      locked = disabled;
      box.hidden = !options.length;
      if (!options.length) { key = null; return; }
      const next = JSON.stringify([getCase(),state.id,options]);
      if (key !== next) {
        key = next;
        select.replaceChildren(...options.map(r=>new Option(
          [r.id===state.id?"Active":null,r.id===r.baseline?"Copper":"Derived",r.id,
            "Step "+r.iteration,pct(r.cap)+" cap",Number.isFinite(r.budget_percent)?BudgetRange.entry(r.budget_percent)+"% budget":null]
            .filter(Boolean).join(" · "),r.id)));
        if (options.some(r=>r.id===state.id)) select.value = state.id;
        reset();
      }
      $("current").textContent = "Active study " + (state.id || "—") +
        (state.derived ? " · Reused baseline " + state.derived.baseline + " · Step " + state.derived.iteration +
          (state.derived.can_verify ? "" : " · Verification fields unavailable") : "");
      select.disabled = budget.disabled = pending || locked;
      preview();
    }
    async function change(source, body, mode) {
      if (pending || busy()) throw Error("Wait for the current job to finish.");
      const id = getCase(), url = "/api/cht-workflow/" + encodeURIComponent(id);
      const request = {current:current()?.id || null, source, ...body};
      const send = (path,data) => api(url+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
      pending = true;
      preview();
      let result;
      try {
        result = await send(body?"/derive":"/select",request);
        if (getCase() !== id) throw Error("Case changed. Reopen the study before starting a solve.");
        if (mode) {
          try { await send("/start/"+mode+"?expected="+result.id,null); }
          catch (e) { throw Error("Created study "+result.id+". Optimisation did not start. "+e.message); }
        }
      } finally {
        pending = false;
        if (getCase() === id) { await refresh(); changed(); }
      }
      return result;
    }
    function create(source, share, optimization, mode) {
      if (error()) throw Error(error());
      return change(source,{budget_percent:share,optimization},mode);
    }
    select.onchange = reset;
    budget.oninput = preview;
    $("select").onclick = async () => {
      try { await change(select.value,null); }
      catch(e) { $("options").open=true; report(e.message,true); }
    };
    form.onsubmit = async e => {
      e.preventDefault();
      report("Checking the original mesh and wall transfer…");
      try {
        const result = await create(chosen().baseline,budget.valueAsNumber,domain());
        report("Study "+result.id+" created. Choose Optimise Problem 1 or 2 below.");
      } catch (err) { report(err.message,true); }
    };
    return {render,preview,create,setBudget(value){ budget.value=value; preview(); }};
  }
  return {mount,warning};
})();
