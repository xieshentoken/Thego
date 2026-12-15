"use strict";
window.RecipeStudies = {
  generate(domain, spacing) {
    const low = domain.v_min ?? 0, high = LocalFraction.cap(domain);
    if (!(spacing > 0 && spacing <= 100)) throw Error("Enter a positive step of at most 100%.");
    const values = new Set(domain.v_min_mode === "filled" ? [0,low] : [low]);
    const start = Number(LocalFraction.entry(low)), end = Number(LocalFraction.entry(high));
    if ((end-start)/spacing > 256) throw Error("Increase the step to use at most 256 levels.");
    for (let i=1; i<256 && start+i*spacing<end; i++) {
      const value = LocalFraction.fraction(Number((start+i*spacing).toPrecision(14)));
      if (value > low && value < high) values.add(value);
    }
    values.add(high);
    if (LocalFraction.pure(domain)) values.add(1);
    if (values.size>256) throw Error("Increase the step to use at most 256 levels.");
    return LocalFraction.levelsEntry([...values]);
  },
  mount(root, { api, post, openRun, attachJob, followCloud, globalDomain, domainError, editedBudget, derive }) {
    const form = root.querySelector("form"), input = form.elements.levels, location = form.elements.location;
    const body = root.querySelector("tbody"), note = root.querySelector("[role=status]");
    let current = null, pending = false, revision = 0;

    const {methodChoice:method,budget,spacing} = form.elements;
    const submit = form.querySelector('[type="submit"]');
    const fresh = () => method?.value === "new";
    const activeDomain = () => fresh() ? globalDomain() : current.domain;
    function sync() {
      if (!method || !current?.summary.continuous_design) return;
      const saved = current.domain, domain = activeDomain(), next = globalDomain();
      const warning = StudyBranches.warning(domain,current.baseline?.sample);
      const hint = root.querySelector("#recipe-limits");
      hint.dataset.warning = String(!!warning);
      hint.textContent = ["Saved · "+LocalFraction.describe(saved),"Optimiser · "+LocalFraction.describe(next),
        fresh()?"New continuous solve using the original wall.":"Using saved limits and budget.",
        !fresh() && current.baseline && LocalFraction.cap(next)>LocalFraction.cap(saved)
          ? "Choose Re-optimise to use the higher limit." : "", warning].filter(Boolean).join("  ·  ");
      const show = fresh();
      root.querySelector("#recipe-budget-field").hidden = !show;
      budget.disabled = !show;
      budget.required = show;
      location.disabled = fresh();
      if (fresh()) location.value = "local";
      submit.textContent = fresh() ? "Create study & run "+(current.mode==="problem1"?"Problem 1":"Problem 2") : "Analyse recipe set";
    }
    if (method) {
      method.onchange = () => {
        sync();
        const domain = activeDomain();
        const levels = fresh() ? (current.mode==="problem1"?domain.quantize_levels:domain.problem2.levels) : current.savedLevels;
        input.value = LocalFraction.levelsEntry(levels?.length?levels:LocalFraction.defaultLevels(domain));
        note.textContent = "";
      };
      root.querySelector("#recipe-generate").onclick = () => {
        try { input.value = window.RecipeStudies.generate(activeDomain(),spacing.valueAsNumber); note.textContent=""; }
        catch(e) { note.textContent=e.message; }
      };
    }

    function addRow(label, peak, volume, status, path, cap, study) {
      const row = body.insertRow();
      const cell = row.insertCell();
      if (path) {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "act sm";
        link.textContent = label;
        link.onclick = () => openRun(path);
        cell.append(link);
      } else cell.textContent = label;
      for (const value of [(peak - 273.15).toFixed(3), volume.toFixed(5), status, LocalFraction.percent(cap),
        (current.summary.verified_final.T_max == null ? "—" : (current.summary.verified_final.T_max - peak).toFixed(4)),
        study?.slice(0,8) || "—"]) row.insertCell().textContent = value;
    }

    async function refresh() {
      if (!current?.summary?.continuous_design) return;
      const previous = current, seq = ++revision;
      try {
        const data = await api("/api/jobs/" + previous.id + "/recipes");
        if (previous !== current || seq !== revision) return;
        body.replaceChildren();
        current.baseline = data.baseline;
        const transfer = current.summary.baseline_transfer;
        if (method) {
          method.querySelector('[value="new"]').disabled = !current.baseline;
          if (!current.baseline) method.value="saved";
          root.querySelector("#recipe-method-field").hidden = !current.baseline;
          const reference = current.summary.verified_final;
          if (!budget.value && current.baseline) budget.value = editedBudget?.() ?? BudgetRange.entry(
            BudgetRange.percent(reference.V_budget_mm3,reference.V_design_parts_mm3) ?? data.baseline.budget_percent ?? null);
          const limit = current.mode==="problem2" ? "Budget "+BudgetRange.describe(reference.V_budget_mm3,reference.V_design_parts_mm3)
            : Number.isFinite(reference.K_j) ? "Limit "+(reference.K_j-273.15).toFixed(3)+" °C" : "";
          root.querySelector("#recipe-reference").textContent = [limit,
            data.baseline ? "Frozen baseline "+data.baseline.id+" · step "+transfer.CFD_iteration : "",
            "Cooling = open final peak − row peak. Positive is cooler."].filter(Boolean).join(" · ");
          sync();
        }
        addRow("Continuous", data.continuous.T_max, data.continuous.V_dia_mm3, "Reference", null,
          LocalFraction.cap(current.domain),transfer?.study_id);
        for (const row of [...data.schemes,...(data.related||[])]) {
          const levels = row.levels?.map(LocalFraction.percent).join(" / ") || "Continuous output";
          const label = data.related?.includes(row) ? "Other study · " : row.default ? "Default · " : "Recipe · ";
          addRow(label + levels, row.T_max, row.V_dia_mm3, row.passed ? "Pass" : "Over limit", row.path,row.cap,row.study);
        }
      } catch (error) {
        if (previous === current && seq === revision) note.textContent = error.message;
      }
    }

    function update(state, config) {
      if (!state?.summary) state = null;
      if (current?.id === state?.id) return;
      current = state ? {...state, domain: config.optimization} : null;
      revision++;
      root.hidden = !state;
      if (!state) return;
      const saved = state.summary.continuous_design;
      body.replaceChildren();
      form.hidden = root.querySelector("table").hidden = !saved;
      note.textContent = saved && state.summary.baseline_transfer ? "Peak temperatures use the original frozen OpenFOAM wall in Thego FEM." : "";
      if (!saved && method) {
        root.querySelector("#recipe-reference").textContent = "";
        root.querySelector("#recipe-limits").textContent = "";
      }
      if (!saved) note.textContent = "This run has no saved continuous field for additional recipe analyses.";
      if (!saved) return;
      const levels = state.summary.verified_final.quantized_to || config.optimization.problem2.levels;
      current.savedLevels = levels;
      if (method) {
        method.value = "saved"; budget.value = "";
        root.querySelector("#recipe-method-field").hidden = true;
        root.querySelector("#recipe-reference").textContent = "";
        sync();
      }
      input.value = LocalFraction.levelsEntry(levels);
      location.value = state.summary.execution?.location === "colab" ? "colab" : "local";
      refresh();
    }

    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending || !current) return;
      const source = current;
      if (fresh() && domainError()) { note.textContent=domainError(); return; }
      const levels = LocalFraction.readLevels(input.value, activeDomain(), {optional: source.mode === "problem1"});
      if (levels.error || !levels.levels?.length) {
        note.textContent = levels.error || "Enter at least one material recipe.";
        return;
      }
      pending = true;
      submit.disabled = true;
      note.textContent = "Submitting recipe analysis…";
      try {
        if (fresh()) {
          const domain = globalDomain();
          if (source.mode==="problem2") domain.problem2.levels=levels.levels;
          else domain.quantize_levels=levels.levels;
          if (!source.baseline || !(budget.valueAsNumber>0 && budget.valueAsNumber<=100))
            throw Error("Open the workflow and choose a baseline with a known budget, or set its budget explicitly.");
          const result = await derive(source.baseline.id,budget.valueAsNumber,domain,source.mode);
          if (current===source) note.textContent = "Started study "+result.id+". Watch OpenFOAM study below. The open result is unchanged.";
          return;
        }
        const result = await post("/api/jobs/" + source.id + "/recipes", {levels: levels.levels, location: location.value});
        if (result.cloud) followCloud(result.cloud);
        if (source !== current) return;
        if (result.job) attachJob(result.job, result.config);
        else note.textContent = "Submitted to Colab. The results will appear in this comparison.";
      } catch (error) {
        if (source === current) note.textContent = error.message;
      } finally {
        pending = false;
        submit.disabled = false;
      }
    });
    return {update, refresh, sync, setBudget(value){ if (budget) budget.value=value; }};
  }
};
