/* Controls for a bound strict-grid CHT study. */
const ChtWorkflow = (() => {
  const stages = [
    ["baseline", "Pure copper · OpenFOAM"],
    ["problem1", "Problem 1 · Thego"],
    ["problem2", "Problem 2 · Thego"],
    ["verify-problem1", "Problem 1 · OpenFOAM"],
    ["verify-problem2", "Problem 2 · OpenFOAM"],
  ];
  const labels = {
    pending: "Pending", running: "Running", done: "Complete", cancelled: "Stopped",
    failed: "Failed", error: "Failed", unverified: "Unverified",
  };
  const taskNames = {
    bind: "Mesh binding", baseline: "Baseline", problem1: "Problem 1 optimisation",
    problem2: "Problem 2 optimisation", "verify-problem1": "Problem 1 verification",
    "verify-problem2": "Problem 2 verification",
  };

  function latestIteration(text) {
    const steps = Array.from(text.matchAll(/^Time = (\d+)[ \t]*\r?$/gm));
    return steps.length ? Number(steps.at(-1)[1]) : null;
  }

  function mount({ api, openRun, openCheckpoint, openDiagnostic, fmt, openWorkflow, cases, onActivityChange, onBinding, savedSetup,
    localOptimization, localFractionError, editedBudget, onFinished }) {
    const find = id => document.getElementById(id);
    const panel = find("cht-workflow"), bind = find("cht-bind-form");
    const conditions = find("cht-conditions"), controls = find("cht-actions");
    const operating = find("cht-operating-form"), preview = find("cht-operating-preview");
    const prepare = find("cht-operating-prepare");
    let review;
    const status = find("cht-status"), output = find("cht-results"), log = find("cht-log");
    const cancel = find("cht-cancel"), logChoice = find("cht-log-stage");
    const summaryState = find("cht-summary-state"), meshFiles = find("cht-mesh-files");
    const results = find("cht-results-section"), design = conditions.elements.design;
    const budgetInput = conditions.elements.budget;
    const studyResults = find("cht-result-study"), studyTable = find("cht-result-table");
    const globalStatus = find("cht-global-status"), globalLabel = find("cht-global-label");
    const baselineButton = conditions.querySelector('button[type="submit"]');
    let selected, state, active, populated, pending, timer, logStage, request = 0, resultsKey;
    let legacyBudgetMm3 = null;

    const route = (caseId, path = "") => "/api/cht-workflow/" + encodeURIComponent(caseId) + path;
    CfdSeries.mount({api,refresh,savedSetup,fmt,context:()=>({selected,state})});
    const setup = CfdSetup.mount({api, refresh, savedSetup, context:()=>({selected,state})});
    const sharedGrid = () => ["shared-tet","standalone-block"].includes(state?.binding?.mesh_kind);
    const standalone = () => state?.binding?.study_type === "standalone";
    const button = stage => controls.querySelector('[data-cht-stage="' + stage + '"]');
    const done = stage => state?.stages?.[stage]?.status === "done" || (stage === "baseline" && state?.manual_drift);
    const prerequisite = stage => stage.startsWith("verify-") ? stage.slice(7) : "baseline";
    const runningStage = status => Object.keys(status.stages ?? {}).find(key => status.stages[key].status === "running");
    const formatTask = ({ stage, iteration }) => {
      const engine = stage === "problem1" || stage === "problem2" ? "Thego" : "OpenFOAM";
      return `${engine} · ${taskNames[stage]}${iteration == null ? " running" : ` · Iteration ${fmt(iteration, 0)}`}`;
    };

    const branches = StudyBranches.mount({
      api, getCase:()=>selected, current:()=>state, domain:localOptimization, error:localFractionError,
      refresh, editedBudget, busy:()=>pending || active || state?.busy,
      changed:()=>{ onActivityChange(); }
    });

    function renderActivity() {
      globalStatus.hidden = !active;
      if (!active) return;
      const label = formatTask(active);
      const name = cases().find(item => item.case === active.caseId)?.name || active.caseId;
      globalStatus.dataset.status = "running";
      globalStatus.title = `${name} · ${label} · Open workflow`;
      globalStatus.setAttribute("aria-label", globalStatus.title);
      if (globalLabel.textContent !== label) globalLabel.textContent = label;
    }

    function report(text, severity = "") {
      if (status.textContent !== text) status.textContent = text;
      status.dataset.state = severity;
    }

    function syncSetup() {
      branches.preview();
      const dirty = (state?.binding?.requires_review || !sharedGrid()) && !savedSetup() && Boolean(state?.bound) && !done("baseline");
      find("cht-setup-dirty").hidden = !dirty;
      const fraction = find("cht-local-fraction");
      const frozen = done("baseline") || state?.stages?.baseline?.status === "running";
      const error = frozen || standalone() ? "" : localFractionError();
      baselineButton.disabled = dirty || Boolean(error) || Boolean(state?.binding?.requires_review && !state.mesh_accepted);
      if (standalone()) return;
      if (!state?.bound) return;
      const local = studyOptimization();
      const { v_max, v_min_mode } = local;
      const scope = v_min_mode === "all" ? LocalFraction.scopes.all : "Diamond-filled cells";
      fraction.dataset.error = String(Boolean(error));
      if (error) fraction.textContent = error;
      else {
        const source = frozen ? "Study snapshot" : "From Optimiser";
        const endpoint = v_max === 1 ? " · 100% pure diamond" : "";
        const levels = local.problem2?.levels ?? local.levels;
        const p1 = Object.hasOwn(local, "quantize_levels") ? local.quantize_levels : state?.quantize_levels;
        const final = p1?.length ? ` · P1 levels ${p1.map(LocalFraction.percent).join(", ")}` : "";
        const recipes = levels?.length ? ` · P2 levels ${levels.map(LocalFraction.percent).join(", ")}` : "";
        const g = local.problem2?.xy_gradient ?? local.xy_gradient;
        const xy = !g ? "" : g.mode === "hard" ? ` · XY ≤ ${g.jump_pp} pp` : ` · XY penalty ${g.weight_K} K`;
        fraction.textContent = `Local diamond fraction · ${LocalFraction.describe(local)} · ${scope} · ${source}${endpoint}${final}${recipes}${xy}`;
      }
      renderBudgetRange();
    }

    function studyOptimization() {
      return done("baseline") || state?.stages?.baseline?.status === "running"
        ? state : localOptimization() ?? state;
    }

    function renderTarget() {
      const fields = conditions.elements;
      const relative = fields.limit_mode.value === "copper-rise";
      find("cht-absolute-limit").hidden = relative;
      find("cht-rise-limit").hidden = !relative;
      fields.limit.disabled = relative;
      fields.limit.required = !relative && !sharedGrid();
      fields.rise_reduction.disabled = !relative;
      fields.rise_reduction.required = relative;
      const detail = find("cht-target-detail");
      detail.hidden = !relative;
      if (!relative) return;
      const baseline = state?.stages?.baseline?.result;
      const ambient = fields.ambient.valueAsNumber;
      const percent = fields.rise_reduction.valueAsNumber;
      const peak = baseline?.peak_K - 273.15;
      detail.textContent = baseline?.accepted && peak > ambient && Number.isFinite(percent)
        ? `Pure copper ${fmt(peak, 2)} °C · Target ${fmt(ambient + (peak - ambient) * (1 - percent / 100), 2)} °C`
        : "The accepted OpenFOAM baseline sets the limit using the peak junction temperature rise above ambient.";
    }

    function renderBudgetRange() {
      const selection = Array.from(design.selectedOptions, option => option.value);
      const reference = BudgetRange.selectedVolume(state?.design_parts_volumes_mm3, selection);
      const eligible = BudgetRange.selectedVolume(state?.eligible_volumes_mm3, selection);
      budgetInput.max = legacyBudgetMm3 === null ? "100" : "";
      if (legacyBudgetMm3 !== null) budgetInput.value = BudgetRange.entry(BudgetRange.percent(legacyBudgetMm3, reference));
      const share = budgetInput.value ? Number(budgetInput.value) : null;
      const valid = share === null || (share > 0 && share <= 100);
      budgetInput.setCustomValidity(valid || legacyBudgetMm3 !== null ? "" : "Enter a percentage above 0 and at most 100.");
      const automaticBudget = share === null ? state?.stages?.problem2?.result?.V_budget_mm3 : null;
      const budget = legacyBudgetMm3 ?? (valid ? BudgetRange.volumeAtPercent(share, reference) : null) ?? automaticBudget ?? null;
      const unresolved = budget === null && sharedGrid()
        ? "Default budget · 20% of Design parts" : "";
      const { v_min: vMin, v_max: vMax, v_min_mode: minMode } = studyOptimization();
      find("cht-budget-range").textContent = BudgetRange.hint({ reference, eligible, vMax, vMin, minMode, budget, unresolved });
    }

    function renderResults() {
      const key = JSON.stringify([state.id, state.stages, state.problem1_diagnostic]);
      if (resultsKey === key) return;
      resultsKey = key;
      const table = document.createElement("table");
      const titles = ["Stage", "Status", "Peak (°C)", "Hotspot", "Cooling (K)", "Diamond / Design parts",
        sharedGrid() && state.binding.has_ports !== false ? "Outlet heat (W)" : "Far field (W)", "Max heat error (%)", "Constraint", "CFD iterations"];
      const head = table.createTHead().insertRow();
      for (const [index, title] of titles.entries()) {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = title;
        if ([2, 4, 5, 6, 7, 9].includes(index)) th.className = "cht-value";
        head.append(th);
      }
      const body = table.createTBody();
      const reference = state.conditions?.design_parts_mm3 ??
        BudgetRange.selectedVolume(state.design_parts_volumes_mm3, state.conditions?.design || []);
      const rows = standalone() ? [["baseline", "Standalone CFD · OpenFOAM"]] : stages;
      for (const [stage, name] of rows) {
        const row = body.insertRow(), detail = state.stages[stage], result = detail?.result;
        const problemDiagnosis = stage === "problem1" && Problem1Diagnostics.appliesToStage(state.problem1_diagnostic, detail)
          ? state.problem1_diagnostic : null;
        const title = document.createElement("th");
        title.scope = "row";
        row.append(title);
        if (result?.summary || result?.checkpoint) {
          const link = document.createElement("button");
          link.className = "act ghost cht-run-link";
          link.type = "button";
          link.textContent = name;
          const kind = result.summary ? "chtRun" : "chtCheckpoint";
          link.dataset[kind] = "cases/" + selected + "/" + (result.summary || result.checkpoint);
          title.append(link);
          if (kind === "chtCheckpoint" && globalThis.ThegoAnalyzer) {
            title.append(ThegoAnalyzer.link({case:selected,path:link.dataset[kind]}));
          }
        } else title.textContent = result?.reference_only ? "Problem 1 · Maximum-loading reference" : name;
        if (problemDiagnosis) {
          const review = document.createElement("button");
          review.className = "act sm cht-diagnostic-link";
          review.type = "button";
          review.textContent = "View diagnosis";
          review.setAttribute("aria-haspopup", "dialog");
          review.setAttribute("aria-controls", "problem1-diagnostic-dialog");
          review.dataset.chtDiagnosis = state.id;
          title.append(review);
        }
        const stageState = detail?.status || "pending";
        const pill = document.createElement("span");
        pill.className = "cht-pill";
        pill.dataset.state = problemDiagnosis ? "unverified" : stageState;
        pill.textContent = problemDiagnosis ? Problem1Diagnostics.statusLabel(problemDiagnosis.status)
          : result?.accepted_for_test && !result?.accepted ? "Accepted for test"
          : result?.stop_reason === "threshold_stop" && stageState === "done" ? "Converged" : labels[stageState] ?? stageState;
        row.insertCell().append(pill);
        const heatErrors = [...Object.values(result?.energy_error ?? {}), result?.window_energy_error].filter(Number.isFinite);
        const peak = result?.peak_K ?? problemDiagnosis?.peak_K;
        const values = [peak == null ? "—" : fmt(peak - 273.15), result?.peak_region || "—",
          fmt(result?.cooling_from_baseline_K), BudgetRange.describe(
            result?.strict_diamond_mm3 ?? result?.V_dia_mm3, result?.V_design_parts_mm3 ?? reference),
          fmt(result?.farfield_out_W, 3), heatErrors.length ? fmt(100 * Math.max(...heatErrors), 3) : "—",
          result?.constraint_satisfied == null ? (problemDiagnosis?.over_limit_K > 0 ? "Over limit" : "—")
            : result.constraint_satisfied ? "Pass" : "Over limit",
          result?.iteration_limit ? `${fmt(result.iteration, 0)} / ${fmt(result.iteration_limit, 0)}` : fmt(result?.iteration, 0)];
        for (const [index, value] of values.entries()) {
          const cell = row.insertCell();
          cell.textContent = value;
          if (index !== 1 && index !== 6) cell.className = "cht-value";
        }
        const auditIssues = [];
        if (stageState === "unverified" && result?.stop_reason === "iteration_limit") auditIssues.push("Reached the iteration limit.");
        if (result?.checks?.steady_peaks === false) auditIssues.push("Peak temperature drift exceeds tolerance.");
        if (result?.checks?.energy_balance === false) auditIssues.push("Heat balance error exceeds tolerance.");
        if (result?.checks?.residuals === false) auditIssues.push("Residuals exceed tolerance or the solver history is incomplete.");
        if (result?.checks?.steady_pressure === false) auditIssues.push("Pressure drop has not settled.");
        if (result?.checks?.mass_balance === false) auditIssues.push("Port mass flow is outside tolerance.");
        if (result?.checks?.duct_flow === false) auditIssues.push("Check inlet speed, port flow direction and mass balance.");
        if (result?.fields_error) auditIssues.push("Fields could not be archived. " + result.fields_error);
        const diagnosis = (problemDiagnosis ? "" : detail?.error) || auditIssues.join(" ");
        if (diagnosis) {
          const reason = body.insertRow().insertCell();
          reason.colSpan = titles.length;
          reason.className = "caption cht-stage-error";
          reason.textContent = diagnosis;
        }
      }
      studyTable.replaceChildren(table.cloneNode(true));
      output.replaceChildren(table);
      for (const scroller of [output, studyTable]) {
        scroller.toggleAttribute("data-scrolled", scroller.scrollLeft > 2);
      }
    }

    function render() {
      const bound = !!state?.bound, busy = !!pending || !!state?.busy || !!active;
      setup.sync(state,busy);
      branches.render(state, busy);
      onBinding(state);
      syncSetup();
      bind.querySelectorAll("button, input").forEach(item => { item.disabled = busy; });
      operating.querySelectorAll("button, input").forEach(item => { item.disabled = busy; });
      find("cht-warm-open").hidden = !bound || !!state.derived || sharedGrid() || Boolean(state.binding.flow_ports);
      const prep = state?.preparation;
      panel.toggleAttribute("data-shared-mesh", sharedGrid());
      if (prep?.status === "running" && !pending) report(prep.message || "Preparing shared mesh…");
      if (prep?.status === "error" && !pending) report(prep.error || "Mesh preparation failed.", "error");
      conditions.hidden = controls.hidden = results.hidden = !bound;
      studyResults.hidden = !bound || !Object.keys(state.stages).length;
      controls.hidden = !bound && !state?.busy;
      controls.querySelector("header").hidden = controls.querySelector(".cht-action-grid").hidden = !bound || standalone();
      conditions.querySelector("fieldset").disabled = busy || done("baseline");
      cancel.disabled = pending || !state?.busy;
      cancel.hidden = !state?.busy;
      summaryState.hidden = !state;
      const baseline = state?.stages?.baseline?.status;
      find("cht-review-drift").hidden = !state?.reviewable || state.manual_drift || busy;
      const allDone = bound && stages.every(([stage]) => done(stage));
      summaryState.textContent = state?.busy ? "Running" : allDone ? "Complete" :
        state?.manual_drift ? "Baseline manually accepted · drift above limit" :
        baseline === "done" ? "Baseline accepted" : baseline ? "Baseline " + (labels[baseline] || baseline).toLowerCase() :
          bound ? "Meshes bound" : "Mesh files required";
      summaryState.dataset.state = state?.busy ? "running" : allDone ? "done" : baseline || "";
      find("cht-mesh-label").textContent = bound ? "Bind a new mesh bundle" : "Bind mesh files";
      if (!bound) {
        find("cht-binding").textContent = "";
        log.hidden = true;
        return;
      }
      const binding = state.binding;
      const shared = sharedGrid();
      const duct = Boolean(binding.flow_ports);
      find("cht-inlet-field").hidden = !duct;
      conditions.elements.inlet_velocity.disabled = !duct;
      conditions.elements.inlet_velocity.required = duct;
      find("cht-ambient-label").textContent = (duct || (shared && binding.has_ports !== false)) ? "Inlet temperature (°C)" : "Ambient temperature (°C)";
      find("cht-input-source").textContent = shared
        ? state.operating_source.filename + " · blank limits use the FEM temperature bounds and a fixed 20% budget."
        : duct ? "Air enters at inlet and leaves through the pressure outlet. The duct walls and radiation surroundings use the inlet temperature."
        : "Uses the materials and part power saved in STEP parts. The far field is isothermal and no-slip.";
      for (const field of ["ambient", "gx", "gy", "gz"]) conditions.elements[field].readOnly = shared;
      conditions.elements.radiation.disabled = shared;
      const adaptive = Boolean(state.convergence_window);
      find("cht-iterations-label").textContent = adaptive ? "Maximum OpenFOAM iterations" : "OpenFOAM iteration target";
      find("cht-residual-field").hidden = !adaptive;
      conditions.elements.residual.disabled = !adaptive;
      const liquid = binding.mesh_kind === "shared-tet" && binding.cooling_mode === "liquid" && !standalone();
      find("cht-source-relaxation").hidden = !liquid;
      conditions.elements.source_h.disabled = !liquid;
      find("cht-relaxed-sources").hidden = !liquid;
      conditions.elements.relaxed_sources.disabled = !liquid;
      conditions.elements.iterations.step = adaptive ? "1" : "5";
      find("cht-convergence-help").textContent = adaptive ?
        `OpenFOAM stops when the checks pass over the last ${state.convergence_window} iterations, or at the iteration limit. Residual checks use initial and final h, plus final pressure and velocity residuals.` :
        "The running server uses a fixed iteration target. The convergence-based controls take effect after a server restart.";
      const roleKey = state.conditions ? "" : JSON.stringify([state.design_regions, state.monitor_regions]);
      const setupKey = state.id + roleKey;
      if (setupKey !== populated) {
        if (shared) find("cht-shared-files").open = false;
        populated = setupKey;
        meshFiles.open = false;
        const monitors = conditions.elements.monitors;
        const values = state.conditions ?? state.defaults;
        conditions.elements.source_h.value = values?.source_h_relaxation ?? 1;
        conditions.elements.limit_mode.value = values?.copper_rise_reduction_percent != null ? "copper-rise" : "absolute";
        conditions.elements.rise_reduction.value = values?.copper_rise_reduction_percent ?? 5;
        legacyBudgetMm3 = values?.budget_percent == null ? values?.budget_mm3 ?? null : null;
        budgetInput.value = (!state.conditions ? editedBudget?.() : null) ?? BudgetRange.entry(values?.budget_percent);
        budgetInput.placeholder = shared ? "20" : legacyBudgetMm3 === null ? "" : "Saved budget";
        if (adaptive) conditions.elements.residual.value = values?.residual_tolerance ?? state.default_residual_tolerance;
        const designNames = values?.design ?? state.design_regions;
        const monitorNames = values?.monitors ?? state.monitor_regions;
        const display = n => binding.names?.[n]?.name || n;
        const sources = state.monitor_regions ?? [];
        conditions.elements.relaxed_sources.replaceChildren(
          new Option("All heat sources", "all", false, !values?.relaxed_sources),
          ...sources.map(n => new Option(display(n), n, false, values?.relaxed_sources?.includes(n) ?? false)));
        const ordered = chosen => shared ? [...binding.solids].sort((a, b) => Number(chosen.includes(b)) - Number(chosen.includes(a))) : binding.solids;
        design.replaceChildren(...ordered(designNames ?? []).map(n => new Option(display(n), n, false,
          designNames?.includes(n) ?? /^(RX|TX)_Lid$/i.test(n))));
        monitors.replaceChildren(...ordered(monitorNames ?? []).map(n => new Option(display(n), n, false,
          monitorNames?.includes(n) ?? ((binding.materials?.[n]?.power_W || 0) > 0 && n !== "Aux_Control"))));
        if (values) {
          const data = {ambient: values.ambient_K - 273.15, limit: values.temperature_limit_K == null ? "" : values.temperature_limit_K - 273.15,
            iterations: values.iterations, runtime: values.runtime_limit_h ?? 48,
            gx: values.gravity[0], gy: values.gravity[1],
            gz: values.gravity[2], replay: values.replay_tolerance_K, peak: values.peak_tolerance_K,
            energy: values.energy_tolerance * 100};
          for (const [key, value] of Object.entries(data)) conditions.elements[key].value = value;
          conditions.elements.radiation.checked = values.radiation;
          if (duct) conditions.elements.inlet_velocity.value = values.inlet_velocity_m_s ?? "";
        }
      }
      budgetInput.required = !shared && legacyBudgetMm3 === null;
      renderTarget();
      renderBudgetRange();
      for(const el of [conditions.elements.limit_mode, conditions.elements.limit, conditions.elements.rise_reduction,
                       conditions.elements.budget, design, conditions.elements.replay]) {
        el.closest("label").classList.toggle("cfd-optional", standalone());
        if(standalone()) el.closest("label").hidden=true;
        else if(!["limit","rise_reduction"].includes(el.name)) el.closest("label").hidden=false;
      }
      design.disabled=standalone();
      design.required=!standalone();
      for(const id of ["cht-local-fraction","cht-budget-range"]) find(id).hidden=standalone();
      if(standalone()) {
        find("cht-target-detail").hidden=true;
        find("cht-input-source").textContent="Standalone CFD · saved study materials and heat sources";
      }
      const nativeCells = Object.values(binding.cell_counts ?? binding.hex_counts).reduce((a, b) => a + b, 0);
      const tet = binding.solids.reduce((a, key) => a + binding.mother_counts[key], 0);
      const power = state.stages.baseline?.result?.input_power_W ?? state.total_power_W ??
        binding.solids.reduce((a, key) => a + (binding.materials?.[key]?.power_W || 0), 0);
      find("cht-binding").textContent = `Study ${state.id} · ${binding.solids.length + 1} regions · ${fmt(nativeCells, 0)} ${shared ? "shared tetrahedra" : "strict hex cells"} · ${fmt(tet, 0)} solid tetrahedra · ${fmt(power, 3)} W`;
      if(binding.mesh_kind==="standalone-block")
        find("cht-binding").textContent="Study "+state.id+" · "+Object.keys(binding.tags).length+" regions · "+fmt(nativeCells,0)+" "+binding.family+" cells · "+fmt(power,3)+" W";
      for(const [key,loop] of Object.entries(state.stages.baseline?.result?.circuits||{})) {
        find("cht-binding").textContent+=" · "+(binding.names[key]?.name||key)+" · "+fmt(loop.mass_flow_kg_s.outlet*1e3,4)+" g/s · "+
          fmt(loop.pressure_drop_Pa,3)+" Pa · "+fmt(loop.outlet_K-273.15,3)+" °C · "+fmt(loop.boundary_heat_W,4)+" W";
      }
      const wall=state.stages.baseline?.result?.wall_y_plus;
      if(wall) find("cht-binding").textContent+=" · Wall y⁺ min / median / max "+[wall.min,wall.median,wall.max].map(x=>fmt(x,2)).join(" / ");
      for (const [stage] of stages.slice(1)) button(stage).disabled = busy || !done(prerequisite(stage)) || done(stage) ||
        (stage.startsWith("verify-") && state.derived?.can_verify === false);
      const running = runningStage(state);
      if (running && !pending) {
        report(stageMessage(state, running));
      } else if (active && active.caseId !== selected && status.dataset.state !== "error") {
        report(formatTask(active) + " in another case.");
      } else if (!pending && status.dataset.state !== "error" && prep?.status !== "running") {
        report("");
      }
      find("cht-next-stage").textContent = allDone ? "All stages have finished. Review the verification checks below." :
        Problem1Diagnostics.appliesToStage(state.problem1_diagnostic, state.stages.problem1)
          ? "Open the Problem 1 diagnosis in Stage comparison to inspect the saved fields and temperature limit." :
        done("problem1") && done("problem2") ? "Verify each completed design on the same OpenFOAM mesh." :
          state.manual_drift ? "Peak drift accepted manually. The original CFD audit remains unverified." :
          done("baseline") ? "Baseline accepted. Start either Thego optimisation here. Open completed designs in Stage comparison." :
            baseline === "unverified" ? "Review the baseline checks and solver log before retrying." :
              "Run and validate the pure copper baseline first.";
      const logs = (standalone() ? [["baseline","Standalone CFD"]] : stages).filter(([key]) => state.stages[key] && (key === "baseline" || key.startsWith("verify-")));
      if (!logs.some(([key]) => key === logStage)) logStage = logs.at(-1)?.[0];
      if (logs.some(([key]) => key === running) && !log.open) logStage = running;
      log.hidden = !logs.length;
      if (Array.from(logChoice.options, option => option.value).join() !== logs.map(([key]) => key).join()) {
        logChoice.replaceChildren(...logs.map(([key, name]) => new Option(name, key)));
      }
      if (logStage && logChoice.value !== logStage) logChoice.value = logStage;
      renderResults();
    }

    function stageMessage(status, stage) {
      const message = status.stages[stage].message || taskNames[stage];
      const limit = status.conditions?.iterations;
      if (active?.caseId !== selected || active?.iteration == null) return message;
      const suffix = limit ? ` of ${fmt(limit, 0)} ${status.convergence_window ? "max" : "configured"}` : "";
      return `${message} · Iteration ${fmt(active.iteration, 0)}${suffix}`;
    }

    async function refresh() {
      clearTimeout(timer);
      const stamp = ++request;
      const known = cases().map(item => item.case).filter(id => id.startsWith("step_"));
      const knownActive = active && known.includes(active.caseId) ? active.caseId : null;
      const targets = new Set([selected, ...(knownActive ? [knownActive] : known)].filter(Boolean));
      try {
        const responses = await Promise.all(Array.from(targets, async caseId => {
          try { return { caseId, value: await api(route(caseId)) }; }
          catch (error) { return { caseId, error }; }
        }));
        if (stamp !== request) return;
        const current = responses.find(item => item.caseId === selected);
        if (current?.value) state = current.value;
        const running = responses.find(item => item.value?.busy);
        const wasBusy = !!active;
        if (running) {
          const stage = runningStage(running.value) || "bind";
          const sameTask = active?.caseId === running.caseId && active.stage === stage;
          const solverRunning = running.value.stages?.[stage]?.message === "OpenFOAM v2512 running";
          active = { caseId: running.caseId, stage, solverRunning, iteration: solverRunning && sameTask ? active.iteration : null };
        } else if (!responses.some(item => item.caseId === knownActive && item.error)) {
          active = null;
        }
        renderActivity();
        if (wasBusy !== !!active) onActivityChange();
        if (wasBusy && !active) onFinished?.();
        render();
        if (current?.error && panel.open) report(current.error.message, "offline");
        const openLog = selected && panel.open && log.open && !log.hidden ? route(selected, "/log/" + logStage) : "";
        const progressLog = active?.solverRunning ? route(active.caseId, "/log/" + active.stage) : "";
        const logs = await Promise.all(Array.from(new Set([openLog, progressLog].filter(Boolean)), async path => {
          try { return { path, text: (await api(path)).text }; }
          catch (error) { return { path, error }; }
        }));
        if (stamp !== request) return;
        for (const { path, text, error } of logs) {
          if (path === openLog) {
            const pre = log.querySelector("pre");
            const value = error?.message ?? text;
            if (pre.textContent !== value) pre.textContent = value;
          }
          if (path === progressLog && !error) {
            active.iteration = latestIteration(text) ?? active.iteration;
            renderActivity();
            if (active.caseId === selected && state?.stages?.[active.stage]?.status === "running" && !pending) {
              report(stageMessage(state, active.stage));
            }
          }
        }
      } catch (error) {
        if (stamp === request) report(error.message, "error");
      } finally {
        if (stamp === request) timer = setTimeout(refresh, active || pending ? 3000 : 10000);
      }
    }

    find("cht-warm-open").addEventListener("click", () => window.ThegoCheckpoints.open(selected, state?.id, refresh));
    async function submit(path, body, waiting) {
      if (pending || !selected) return;
      const caseId = selected;
      pending = true;
      report(waiting);
      render();
      try {
        const json = body && !(body instanceof FormData);
        await api(route(caseId, path), { method: "POST", body: json ? JSON.stringify(body) : body,
          headers: json ? { "Content-Type": "application/json" } : undefined });
        if (caseId === selected) report("");
      } catch (error) {
        if (caseId === selected) report(error.message, "error");
      } finally {
        pending = false;
        await refresh();
      }
    }

    operating.elements.file.addEventListener("change", () => {
      review = null;
      preview.hidden = prepare.hidden = true;
      preview.replaceChildren();
    });
    operating.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending || active || !selected) return;
      const data = new FormData(operating), caseId = selected;
      pending = true;
      review = null;
      prepare.hidden = true;
      render();
      try {
        const received = await api(route(caseId, "/operating/preview"), {method: "POST", body: data});
        if (caseId !== selected) return;
        review = received;
        const spec = review.operating;
        const total = Object.values(spec.solids).reduce((sum, item) => sum + item.power_W, 0);
        const summary = document.createElement("p");
        const modes = {liquid: "Single-phase liquid", "forced-air": "Forced air",
          "natural-convection": "Natural convection", radiation: "Natural convection + radiation"};
        const temp = (spec.inlet_K ?? spec.ambient_K) - 273.15;
        const flow = spec.mode === "liquid" ? fmt(spec.flow_L_min) + " L/min"
          : spec.mode === "forced-air" ? fmt(spec.inlet_velocity_m_s) + " m/s" : "closed air enclosure";
        summary.textContent = review.filename + " · " + modes[spec.mode] + " · " + fmt(temp) +
          " °C · " + flow + " · " + fmt(total, 3) + " W";
        const ports = document.createElement("p");
        if (spec.inlet && spec.outlet) {
          ports.textContent = "Inlet (" + spec.inlet.center_mm.join(", ") + ") · outlet (" + spec.outlet.center_mm.join(", ") + ") mm";
        } else {
          ports.textContent = "Gravity (" + spec.gravity.join(", ") + ") m/s² · isothermal enclosure";
        }
        const details = document.createElement("details");
        details.className = "cht-fold";
        const title = document.createElement("summary");
        title.textContent = "Materials and assumptions";
        details.append(title);
        const thermal = document.createElement("p");
        thermal.textContent = spec.mode === "liquid"
          ? spec.fluid_label + " · μ " + spec.viscosity_Pa_s + " Pa·s · ρ " + fmt(spec.density_kg_m3) + " kg/m³ · Cp " + fmt(spec.cp_J_kgK) +
            " J/(kg·K) · k " + fmt(spec.k_W_mK, 4) + " W/(m·K) · outlet " + fmt(spec.outlet_gauge_Pa) + " Pa gauge"
          : spec.enclosure ? "Generated air enclosure · " + spec.enclosure.lo_mm.join(", ") + " to " +
            spec.enclosure.hi_mm.join(", ") + " mm" : "STEP air body · " + spec.fluid_body;
        details.append(thermal);
        for (const text of spec.notes) {
          const note = document.createElement("p");
          note.textContent = text;
          details.append(note);
        }
        const materials = document.createElement("ul");
        for (const [body, material] of Object.entries(spec.solids)) {
          const row = document.createElement("li");
          row.textContent = body + " · " + fmt(material.k) + " W/(m·K) · " + fmt(material.power_W, 3) + " W" +
            (spec.mode === "radiation" ? " · ε " + fmt(material.emissivity) : "");
          materials.append(row);
        }
        details.append(materials);
        preview.replaceChildren(summary, ports, details);
        preview.hidden = prepare.hidden = false;
        report("");
      } catch (error) {
        if (caseId === selected) report(error.message, "error");
      } finally {
        pending = false;
        render();
      }
    });
    prepare.addEventListener("click", () => {
      if (!review) return;
      const data = new FormData(operating);
      data.set("expected", review.confirmation || review.sha256);
      submit("/operating/prepare", data, "Preparing shared mesh…");
    });
    bind.addEventListener("submit", event => {
      event.preventDefault();
      submit("/bind", new FormData(bind), "Validating and binding the mesh files…");
    });
    function readConditions() {
      const f = new FormData(conditions);
      const number = key => Number(f.get(key));
      const cfg = {ambient_K: number("ambient") + 273.15, radiation: state?.defaults?.radiation ?? f.has("radiation"),
        gravity: ["gx", "gy", "gz"].map(number), design: f.getAll("design"), monitors: f.getAll("monitors"),
        iterations: number("iterations"), temperature_limit_K: f.get("limit") ? number("limit") + 273.15 : null,
        runtime_limit_h: number("runtime"),
        budget_mm3: legacyBudgetMm3, budget_percent: legacyBudgetMm3 === null && f.get("budget") ? number("budget") : null,
        replay_tolerance_K: number("replay"),
        peak_tolerance_K: number("peak"), energy_tolerance: number("energy") / 100, optimization: localOptimization()};
      if (state?.binding?.requires_review) cfg.study_id=state.id;
      if (f.has("source_h")) cfg.source_h_relaxation = number("source_h");
      const relaxed = f.getAll("relaxed_sources");
      if (cfg.source_h_relaxation < 1 && relaxed.length && !relaxed.includes("all"))
        cfg.relaxed_sources = relaxed;
      if (standalone()) return {...cfg, design:[], temperature_limit_K:null, budget_percent:null,
        budget_mm3:null, optimization:null, residual_tolerance:number("residual")};
      if (state?.binding?.flow_ports) cfg.inlet_velocity_m_s = number("inlet_velocity");
      if (state?.convergence_window) cfg.residual_tolerance = number("residual");
      if (f.get("limit_mode") === "copper-rise") cfg.copper_rise_reduction_percent = number("rise_reduction");
      return cfg;
    }

    conditions.addEventListener("submit", event => {
      event.preventDefault();
      const error = standalone() ? "" : localFractionError();
      if (error) { report(error, "error"); return; }
      if (!sharedGrid() && !savedSetup()) return;
      submit("/start/baseline", readConditions(), "Starting the OpenFOAM baseline…");
    });
    conditions.addEventListener("invalid", event => {
      const fold = event.target.closest("details");
      if (fold && fold !== panel) fold.open = true;
    }, true);
    design.addEventListener("change", renderBudgetRange);
    conditions.elements.limit_mode.addEventListener("change", renderTarget);
    conditions.elements.rise_reduction.addEventListener("input", renderTarget);
    budgetInput.addEventListener("input", () => {
      legacyBudgetMm3 = null;
      budgetInput.required = !sharedGrid();
      renderBudgetRange();
    });
    find("cht-review-drift").addEventListener("click", () => {
      const drift = Math.max(...Object.values(state.stages.baseline.result.peak_drift_K));
      if (window.confirm(`Accept ${drift.toFixed(4)} K peak drift for optimisation in study ${state.id}? The original audit stays unverified. FEM replay and verification checks still apply.`))
        submit("/accept-drift?expected=" + state.id, null, "Recording manual acceptance…");
    });
    controls.addEventListener("click", event => {
      const stage = event.target.closest("[data-cht-stage]")?.dataset.chtStage;
      if (stage) submit("/start/" + stage + "?expected=" + state.id, null, "Starting " + stage + "…");
    });
    cancel.addEventListener("click", () => submit("/cancel", null, "Stopping workflow job…"));
    panel.addEventListener("toggle", refresh);
    log.addEventListener("toggle", () => { if (log.open) refresh(); });
    logChoice.addEventListener("change", () => { logStage = logChoice.value; refresh(); });
    for (const scroller of [output, studyTable]) {
      scroller.addEventListener("scroll", () => scroller.toggleAttribute("data-scrolled", scroller.scrollLeft > 2), { passive: true });
      scroller.addEventListener("click", event => {
        const diagnosis = event.target.closest("[data-cht-diagnosis]");
        if (diagnosis) return openDiagnostic(selected, diagnosis.dataset.chtDiagnosis, diagnosis);
        const path = event.target.closest("[data-cht-run]")?.dataset.chtRun;
        if (path) openRun(path);
        const checkpoint = event.target.closest("[data-cht-checkpoint]")?.dataset.chtCheckpoint;
        if (checkpoint) openCheckpoint(checkpoint);
      });
    }
    globalStatus.addEventListener("click", () => openWorkflow(active?.caseId));
    find("cht-open-workflow").addEventListener("click", () => openWorkflow(selected));

    return { isBusy: () => Boolean(active), syncSetup, refresh,
      studyId: () => state?.id,
      derive:branches.create,
      setBudget(value) {
        branches.setBudget(value);
        if (state?.bound && !state.stages?.baseline && legacyBudgetMm3 === null) {
          budgetInput.value = value;
          renderBudgetRange();
        }
      },
      sharedBaseline: () => state?.bound && state.binding.mesh_kind === "shared-tet" && !standalone() && !done("baseline"),
      sharedLiquid: () => state?.bound && state.binding.mesh_kind === "shared-tet" &&
        state.binding.cooling_mode === "liquid" && !standalone(),
      canVerify: mode => done("baseline") && done(mode) && !state?.stages?.["verify-" + mode],
      cloudInputs(baselineOnly=false) {
        if (baselineOnly) {
          if (!state?.bound || state.binding.mesh_kind !== "shared-tet" || standalone() || done("baseline"))
            throw new Error("Generate a shared STEP grid and select an unfinished baseline.");
          if (!conditions.reportValidity()) throw new Error("Review the study conditions in Configure STEP.");
          return {study:state.id, conditions:readConditions()};
        }
        if (!state?.bound) throw new Error("Bind the strict and mother meshes in Configure STEP first.");
        if (sharedGrid()) throw new Error("Choose OpenFOAM baseline only for a shared STEP mesh.");
        if (done("baseline")) return { study: state.id };
        const error = localFractionError();
        if (error) throw new Error(error);
        if (!savedSetup()) throw new Error("Save the STEP parts before submitting the OpenFOAM study.");
        if (!conditions.checkValidity()) {
          openWorkflow(selected).then(() => conditions.reportValidity());
          throw new Error("Complete the conditions in OpenFOAM verification workflow.");
        }
        return { study: state.id, conditions: readConditions() };
      },
      reveal() {
        panel.open = true;
        panel.scrollIntoView({ block: "start" });
        panel.querySelector("summary").focus({ preventScroll: true });
      },
      setCase(caseId) {
        if (caseId === selected) return;
        selected = caseId;
        request++;
        conditions.reset();
        populated = state = logStage = null;
        resultsKey = null;
        report("");
        bind.reset();
        conditions.reset();
        meshFiles.open = true;
        log.open = false;
        log.querySelector("pre").textContent = "";
        output.scrollLeft = 0;
        studyTable.scrollLeft = 0;
        render();
        refresh();
      },
    };
  }
  return { mount, latestIteration };
})();
