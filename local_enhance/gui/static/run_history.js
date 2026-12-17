/* Manage the saved results shown in Runs. */
const RunHistory = (() => {
  const STAGES = ["baseline", "problem1", "verify-problem1", "problem2", "verify-problem2"];
  const byTime = (a, b) => b.run.mtime - a.run.mtime;
  const recordCount = length => `${length} ${length === 1 ? "result" : "results"}`;

  function checkpointStatus(run) {
    if (run.accepted) return "Audit verified";
    return run.accepted_for_test ? "Accepted for test" : "Audit unverified";
  }

  function constraintStatus(value) {
    if (value === true) return "Constraint met";
    if (value === false) return "Constraint not met";
    return "Constraint not assessed";
  }

  function entryLabels(run) {
    const savedName = run.name || run.run;
    if (run.kind === "checkpoint") return { title: savedName, method: run.source || "OpenFOAM" };
    const mode = run.mode === "problem1" ? "Problem 1" : "Problem 2";
    const stage = `${mode} · Thego optimisation`;
    const title = run.study && savedName === run.run ? stage : savedName;
    return { title, method: title === stage ? "" : stage };
  }

  function groupEntries(entries, keyOf) {
    const groups = new Map();
    for (const entry of entries) {
      const key = keyOf(entry.run);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(entry);
    }
    return groups;
  }

  function stageOrder(run) {
    const index = STAGES.indexOf(run.stage || run.mode);
    return index === -1 ? STAGES.length : index;
  }

  function groupRuns(runs) {
    const byProject = groupEntries(runs.map((run, index) => ({ run, index })).sort(byTime), run => run.project_id ?? null);
    return [...byProject].map(([projectId, projectEntries]) => ({
      id: projectId, count: projectEntries.length,
      cases: [...groupEntries(projectEntries, run => run.case)].map(([caseId, caseEntries]) => ({
        id: caseId, count: caseEntries.length,
        studies: [...groupEntries(caseEntries, run => run.study_group || run.study || null)].map(([studyId, studyEntries]) => ({
          id: studyId, updated: studyEntries[0].run.mtime,
          entries: studyId ? studyEntries.sort((a, b) => stageOrder(a.run) - stageOrder(b.run) || byTime(a, b)) : studyEntries,
        })),
      })),
    }));
  }

  function mount({ api, esc, fmt, caseName, catalog, openRun, openFields, openDiagnostic, onList, onImport, onDelete, report }) {
    const find = selector => document.querySelector(selector);
    const button = find("#runs-btn"), pop = find("#runs-pop"), list = find("#runs-list"), count = find("#runs-count");
    const dialog = find("#run-dialog"), form = find("#run-dialog-form"), title = find("#run-dialog-title");
    const nameField = find("#run-name-field"), input = find("#run-name");
    const archiveField = find("#run-archive-field"), archive = find("#run-archive");
    const cancel = find("#run-dialog-cancel"), submit = find("#run-dialog-submit"), error = find("#run-dialog-error");
    const checkpointDialog = find("#checkpoint-dialog");
    const heat = ThermalEnergy.mount(find("#audit-energy"), api);
    checkpointDialog.addEventListener("close", () => heat.update(null));
    const importButton = find("#runs-import"), projectFilter = find("#runs-project");
    const expanded = new Map();
    let frame = 0, listRequest = 0, auditRequest = 0, entries = [], groups = [];
    let action, target, pending = false, auditOpener, importTarget, importProject;

    function place() {
      if (!pop.classList.contains("open")) return;
      const anchor = button.getBoundingClientRect(), margin = 8;
      const viewport = window.visualViewport;
      const left = viewport?.offsetLeft ?? 0, top = viewport?.offsetTop ?? 0;
      const right = left + (viewport?.width ?? document.documentElement.clientWidth);
      const bottom = top + (viewport?.height ?? document.documentElement.clientHeight);
      if (anchor.bottom <= top || anchor.top >= bottom) return close();

      const width = Math.min(640, right - left - 2 * margin);
      const below = bottom - anchor.bottom - 2 * margin, above = anchor.top - top - 2 * margin;
      pop.style.width = `${width}px`;
      pop.style.left = `${Math.min(Math.max(left + margin, anchor.right - width), right - width - margin)}px`;
      const flip = below < Math.min(320, pop.scrollHeight) && above > below;
      pop.style.maxHeight = `${Math.max(0, Math.min(680, flip ? above : below))}px`;
      pop.style.top = `${flip ? anchor.top - margin - pop.offsetHeight : anchor.bottom + margin}px`;
    }

    function schedulePlace(event) {
      if (!pop.classList.contains("open") || frame || pop.contains(event.target instanceof Node ? event.target : null)) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        place();
      });
    }

    function close(restoreFocus = false) {
      if (!pop.classList.contains("open")) return;
      pop.classList.remove("open");
      button.setAttribute("aria-expanded", "false");
      if (restoreFocus) button.focus({ preventScroll: true });
    }

    function withUnit(value, unit, digits = 2) {
      return Number.isFinite(value) ? `${fmt(value, digits)} ${unit}` : "—";
    }

    const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
    const timestamp = seconds => Number.isFinite(seconds) ? date.format(seconds * 1000) : "";
    const peak = run => Number.isFinite(run.T_max) ? withUnit(run.T_max - 273.15, "°C") : "—";

    async function openCheckpoint(path, opener = button) {
      if (opener !== button) close();
      const selected = ++auditRequest;
      try {
        const run = await api(`/api/runs/checkpoint?path=${encodeURIComponent(path)}`);
        if (selected !== auditRequest) return;
        const check = value => value == null || run.window_status ? "Not assessed" : value ? "Pass" : "Fail";
        const rows = [
          ["Audit acceptance", checkpointStatus(run)], ["CFD iteration", fmt(run.iteration, 0)],
          ["Peak temperature", peak(run)], ["Hotspot", run.peak_region || "—"],
          ["Input power", withUnit(run.input_power_W, "W", 3)], ["Heat leaving solids", withUnit(run.solid_out_W, "W", 3)],
          [run.checks.duct_flow == null ? "Heat leaving far field" : "Total heat leaving duct", withUnit(run.farfield_out_W, "W", 3)],
          [run.window_status ? "Terminal heat error" : "Maximum heat error", run.max_energy_error == null ? "—" : withUnit(100 * run.max_energy_error, "%", 3)],
          ["Heat balance check", check(run.checks.energy_balance)], ["Residual check", check(run.checks.residuals)],
          ["Maximum recorded residual", run.max_residual == null ? "—" : run.max_residual.toExponential(3)],
          ["Peak drift check", check(run.checks.steady_peaks)], ["Maximum peak drift", withUnit(run.max_peak_drift_K, "K", 3)],
        ];
        if (run.checks.duct_flow != null) rows.push(
          ["Duct flow check", check(run.checks.duct_flow)],
          ["Mean inlet speed", withUnit(run.mean_inlet_velocity_m_s, "m/s", 3)],
          ["Inlet/outlet mass imbalance", withUnit(run.port_mass_error == null ? null : 100 * run.port_mass_error, "%", 4)],
          ["Heat carried by airflow", withUnit(run.port_enthalpy_W, "W", 3)],
          ["Inlet diffusive heat", withUnit(run.port_diffusion_W, "W", 6)],
          ["Radiation through openings", withUnit(run.port_radiation_W, "W", 4)],
          ["Heat leaving duct walls", withUnit(run.duct_wall_out_W, "W", 3)],
        );
        if (run.window_status) rows.push(["Convergence window", run.window_status]);
        if (run.V_dia_mm3 != null) rows.push(["Diamond on CFD mesh", BudgetRange.describe(run.V_dia_mm3, run.V_design_parts_mm3)]);
        if (run.V_budget_mm3 != null) rows.push(["Diamond budget", BudgetRange.describe(run.V_budget_mm3, run.V_design_parts_mm3)]);
        if (run.V_design_parts_mm3 != null) rows.push(["Design parts volume", withUnit(run.V_design_parts_mm3, "mm³")]);
        if (run.uniform_volume_fraction != null) rows.push(["Uniform diamond fraction", LocalFraction.percent(run.uniform_volume_fraction)]);
        if (run.stage !== "baseline") rows.push(["Optimisation constraint", constraintStatus(run.constraint_satisfied)]);
        if (run.radiation_audit) {
          const radiation = run.radiation_audit;
          rows.push(["Radiation field checks", check(radiation.passed)],
            ["Last radiation update", fmt(radiation.last_update,0)],
            ["Radiation directions",fmt(radiation.ray_count,0)]);
          if (Number.isFinite(radiation.maximum_final_residual))
            rows.push(["Maximum ray residual", radiation.maximum_final_residual.toExponential(3)]);
          if (radiation.singular_update_steps?.length)
            rows.push(["Singular radiation solves at steps", radiation.singular_update_steps.join(", ")]);
        }
        if (run.parent_study) {
          rows.push(["Initial fields", run.parent_study + " · step " + run.source_iteration],
            ["Segment / cumulative iterations", run.iteration + " / " + run.cumulative_iteration],
            ["Wet-wall convection / radiation", fmt(run.convection_W, 3) + " / " + fmt(run.radiation_W, 3) + " W"],
            ["Far-field convection / radiation", fmt(run.outer_convection_W, 3) + " / " + fmt(run.outer_radiation_W, 3) + " W"]);
        }
        find("#checkpoint-title").textContent = run.name;
        find("#checkpoint-case").textContent = `${caseName(run.case)} · Study ${run.study}`;
        find("#checkpoint-source").textContent = run.source;
        heat.update(run);
        find("#checkpoint-metrics").innerHTML = rows.map(([label, value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("");
        const warmButton = find("#audit-warm-open");
        warmButton.hidden = !run.can_continue;
        warmButton.onclick = () => window.ThegoCheckpoints.open(run.case,run.study,null,run.path.split("/").at(-2));
        auditOpener = opener;
        close(true);
        checkpointDialog.showModal();
      } catch (failure) {
        if (selected === auditRequest) report(failure.message);
      }
    }

    function renderEntry({ run, index }) {
      if (run.kind === "problem1-diagnostic") {
        const status = Problem1Diagnostics.statusLabel(run.diagnostic_status);
        return `<div class="run-item" data-run-index="${index}" data-run-path="${esc(run.path)}">
          <div><div class="t">${esc(run.name)}</div><div class="m">${esc(timestamp(run.mtime))}</div>
            <div class="run-statuses"><span class="run-warn">${esc(status)}</span></div></div>
          <div class="v">${peak(run)}</div>
          <div class="row-acts"><button type="button" data-run-action="open" aria-haspopup="dialog"
            aria-controls="problem1-diagnostic-dialog">View diagnosis</button></div>
        </div>`;
      }
      if (run.kind === "mechanics") {
        return `<div class="run-item" data-run-index="${index}" data-run-path="${esc(run.path)}">
          <div><div class="t">Thermal stress · ${esc(run.name)}</div>
            <div class="m">${esc(run.execution)} · ${timestamp(run.mtime)}</div>
            <div class="run-statuses"><span class="run-warn">${run.demo ? "Demo · " : ""}${esc(run.verdict)}</span></div></div>
          <div class="v">${fmt(run.metrics.vm_MPa,1)} MPa<br>${fmt(run.metrics.warpage_um,2)} µm</div>
          <div class="row-acts"><button data-run-action="open">Open</button><button data-run-action="parent">Parent</button><button data-run-action="provenance" aria-haspopup="dialog">Provenance</button>${globalThis.ThegoAnalyzer?.link(run,"result").outerHTML || ""}</div></div>`;
      }
      const checkpoint = run.kind === "checkpoint";
      const { title, method } = entryLabels(run);
      const isCloud = run.execution === "colab" || run.source?.includes("Colab");
      const origin = run.method === "radiation" ? "Radiation baseline from step " + fmt(run.source_iteration, 0)
        : run.method === "continue" ? "Continued from step " + fmt(run.source_iteration, 0) : "";
      const baseline = run.baseline_study_id && "Reused baseline " + run.baseline_study_id + " · Step " + fmt(run.baseline_step,0);
      const detail = [method, origin, baseline, run.workflow_test && "Workflow test", isCloud && !run.source?.includes("Colab") && "Colab",
        timestamp(run.mtime)].filter(Boolean).join(" · ");
      const constraint = checkpoint ? run.constraint_satisfied : run.ok;
      const assessed = !checkpoint || run.stage !== "baseline" || constraint != null;
      const status = `${checkpoint ? `<span class="${run.accepted ? "run-pass" : "run-warn"}">${checkpointStatus(run)}</span>` : ""}
        ${assessed ? `<span class="${constraint === true ? "run-pass" : constraint === false ? "run-fail" : ""}">${constraintStatus(constraint)}</span>` : ""}`;
      const stepLabel = run.method === "continue" && Number.isFinite(run.cumulative_iteration)
        ? "Cumulative step " + fmt(run.cumulative_iteration, 0) : "Step " + fmt(run.iteration, 0);
      const metrics = checkpoint ? `${peak(run)}<br>${stepLabel}`
        : `${peak(run)}<br>${withUnit(run.V_dia_mm3, "mm³", 1)}`;
      const primary = checkpoint
        ? `${run.has_fields ? '<button type="button" data-run-action="open">Open fields</button>'
          : run.parent_study && run.path.endsWith("/baseline/audit.json") && !run.source?.includes("Colab") ? '<button type="button" data-run-action="fields">Prepare fields</button>' : ""}
          <button type="button" data-run-action="audit" aria-haspopup="dialog">Audit</button>`
        : '<button type="button" data-run-action="open">Open</button>';
      const copy = '<button type="button" data-run-action="provenance" aria-haspopup="dialog">Provenance</button><button type="button" data-run-action="copy">Copy path</button>';
      const more = checkpoint ? copy : `
        <a data-run-action="export" href="/api/runs/export?path=${encodeURIComponent(run.path)}" download>Export ZIP</a>
        ${copy}
        <button type="button" data-run-action="rename" aria-haspopup="dialog">Rename</button>
        <button type="button" data-run-action="delete" aria-haspopup="dialog">Delete</button>`;
      return `<div class="run-item" data-run-index="${index}" data-run-path="${esc(run.path)}">
        <div><div class="t">${esc(title)}</div><div class="m">${esc(detail)}</div>
          <div class="run-statuses">${status}</div></div>
        <div class="v">${metrics}</div>
        <div class="row-acts">${primary}${checkpoint ? globalThis.ThegoAnalyzer?.link(run).outerHTML || "" : ""}
          <details class="run-more"><summary>More</summary><div class="run-more-actions">${more}</div></details>
        </div>
      </div>`;
    }

    function rememberDisclosure() {
      for (const group of list.querySelectorAll("[data-run-group]")) expanded.set(group.dataset.runGroup, group.open);
    }

    function disclosure(key, fallback) {
      return `data-run-group="${esc(key)}"${(expanded.get(key) ?? fallback) ? " open" : ""}`;
    }

    function renderStudy(study, caseId, newest) {
      const records = study.entries.map(renderEntry).join("");
      if (!study.id) {
        return `<div class="run-standalone"><p class="run-standalone-label">Standalone results</p>${records}</div>`;
      }
      const baseline = study.entries.find(({ run }) => run.stage === "baseline");
      const power = baseline?.run.input_power_W;
      const heading = Number.isFinite(power) ? `OpenFOAM CHT study · ${fmt(power, 1)} W` : "OpenFOAM CHT study";
      return `<details class="run-study" ${disclosure(`study:${caseId}:${study.id}`, newest)}>
        <summary><span><strong>${heading}</strong><span class="run-group-meta">${timestamp(study.updated)} · Study ${esc(study.id)}</span></span>
          <span class="run-group-count">${recordCount(study.entries.length)}</span></summary>
        <div class="run-study-entries">${records}</div>
      </details>`;
    }

    function renderGroups() {
      rememberDisclosure();
      const scrollTop = list.scrollTop;
      const active = document.activeElement;
      const focusedGroup = active?.closest("summary")?.parentElement?.dataset.runGroup;
      const focusedPath = active?.closest("[data-run-path]")?.dataset.runPath;
      const focusedAction = active?.dataset.runAction;
      const { projects, currentCase } = catalog();
      const selected = projectFilter.value;
      const visible = selected === "all" ? groups : groups.filter(project => (project.id ?? "") === selected);
      const total = visible.reduce((sum, project) => sum + project.count, 0);
      count.textContent = recordCount(total);
      list.innerHTML = total ? visible.map(project => {
        const name = projects.find(item => item.id === project.id)?.name || project.id || "Unassigned";
        const first = project.cases.find(item => item.id === currentCase) || project.cases[0];
        const cases = project.cases.map(item => `<details class="run-case" ${disclosure(`case:${item.id}`, item === first)}>
          <summary><strong>${esc(caseName(item.id))}</strong><span class="run-group-count">${recordCount(item.count)}</span></summary>
          <div class="run-case-entries">${item.studies.map((study, index) => renderStudy(study, item.id, index === 0)).join("")}</div>
        </details>`);
        return `<section class="run-project"><h3>${esc(name)}</h3>${cases.join("")}</section>`;
      }).join("") : `<p class="run-message">${selected === "all" ? "No saved results yet." : "No saved results in this project."}</p>`;
      const group = focusedGroup && [...list.querySelectorAll("[data-run-group]")].find(node => node.dataset.runGroup === focusedGroup);
      const row = focusedPath && [...list.querySelectorAll("[data-run-path]")].find(node => node.dataset.runPath === focusedPath);
      if (row && active?.closest(".run-more")?.open) row.querySelector(".run-more").open = true;
      if (focusedGroup || focusedPath) {
        (group?.querySelector("summary") || row?.querySelector(focusedAction ? `[data-run-action="${focusedAction}"]` : ".run-more summary") ||
          projectFilter).focus({ preventScroll: true });
      }
      place();
      list.scrollTop = scrollTop;
    }

    function renderFilter(selected) {
      const { projects, currentProject } = catalog();
      const names = new Map(projects.map(({ id, name }) => [id, name]));
      for (const { id } of groups) if (id !== null && !names.has(id)) names.set(id, id);
      const options = [["all", "All projects"], ...names];
      if (currentProject === null || groups.some(project => project.id === null)) options.push(["", "Unassigned"]);
      // Preserve option nodes while a results refresh arrives during keyboard navigation.
      const existing = new Map(Array.from(projectFilter.options, option => [option.value, option]));
      options.forEach(([id, name], index) => {
        const option = existing.get(id) || new Option(name, id);
        existing.delete(id);
        if (option.text !== name) option.text = name;
        if (projectFilter.options[index] !== option) projectFilter.add(option, index);
      });
      for (const obsolete of existing.values()) obsolete.remove();
      const value = options.some(([id]) => id === selected) ? selected : "all";
      if (projectFilter.value !== value) projectFilter.value = value;
    }

    async function refresh() {
      const selected = ++listRequest;
      try {
        const runs = await api("/api/runs");
        if (selected !== listRequest) return;
        const children = globalThis.ThegoMechanics ? await api("/api/mechanics").catch(error => {
          report("Could not load structural runs. " + error.message);
          return [];
        }) : [];
        if (selected !== listRequest) return;
        entries = runs.concat(children);
        onList(runs);
        groups = groupRuns(entries);
        if (pop.classList.contains("open")) {
          renderFilter(projectFilter.value);
          renderGroups();
        }
      } catch (failure) {
        if (selected !== listRequest) return;
        count.textContent = "Could not load results";
        list.textContent = failure.message;
      }
    }

    function edit(mode, run) {
      if (mode === "delete") {
        TrashActions.review("run", run.path, async result => {
          try { await onDelete(result); await refresh(); }
          catch (e) { report(e.message); }
        });
        return;
      }
      action = mode;
      target = run;
      importProject = mode === "import" ? importTarget : null;
      if (mode === "import" && !importProject) return;
      const renaming = action === "rename";
      title.textContent = renaming ? "Rename run" : "Import results";
      nameField.hidden = input.disabled = !renaming;
      archiveField.hidden = archive.disabled = action !== "import";
      find("#run-import-project").textContent = importProject?.name || "";
      input.value = run?.name || run?.run || "";
      archive.value = "";
      submit.textContent = renaming ? "Save name" : "Import results";
      submit.className = "act primary";
      error.hidden = true;
      dialog.showModal();
      if (renaming) { input.focus(); input.select(); }
      else archive.focus();
    }

    button.addEventListener("click", () => {
      if (pop.classList.contains("open")) return close(true);
      auditRequest++;
      pop.classList.add("open");
      button.setAttribute("aria-expanded", "true");
      expanded.clear();
      list.replaceChildren();
      count.textContent = "Loading results…";
      renderFilter(catalog().currentProject ?? "");
      place();
      projectFilter.focus({ preventScroll: true });
      refresh();
    });
    addEventListener("resize", schedulePlace);
    addEventListener("scroll", schedulePlace, { capture: true, passive: true });
    window.visualViewport?.addEventListener("resize", schedulePlace);
    window.visualViewport?.addEventListener("scroll", schedulePlace);
    document.addEventListener("focusin", event => {
      if (!dialog.open && !pop.contains(event.target) && event.target !== button) close();
    });
    document.addEventListener("click", event => {
      if (!dialog.open && !event.target.closest("#runs-pop, #runs-btn, #run-dialog")) close();
    });
    addEventListener("keydown", event => {
      if (event.key === "Escape" && !dialog.open && pop.classList.contains("open")) {
        event.preventDefault();
        close(true);
      }
    });
    importButton.addEventListener("click", () => edit("import"));
    projectFilter.addEventListener("change", () => { list.scrollTop = 0; renderGroups(); });
    list.addEventListener("toggle", event => {
      if (event.target.matches(".run-more[open]")) {
        for (const details of list.querySelectorAll(".run-more[open]")) {
          if (details !== event.target) details.open = false;
        }
      }
      place();
    }, true);
    list.addEventListener("click", async event => {
      const row = event.target.closest("[data-run-index]");
      if (!row) return;
      const run = entries[Number(row.dataset.runIndex)];
      const mode = event.target.closest("[data-run-action]")?.dataset.runAction;
      if (mode === "provenance") {
        const modal = find("#run-provenance");
        try {
          const record = await api("/api/runs/provenance?path=" + encodeURIComponent(run.path));
          const manifest = record["run_manifest.json"], meta = manifest?.submission;
          const tools = record["tools.json"];
          modal.querySelector("p").textContent = meta ? "Recorded at submission · " + timestamp(meta.submitted)
            : "Legacy result · Missing information is unknown.";
          const values = [
            ["Thego", meta?.version ? "v" + meta.version : tools?.thego_version],
            ["Execution", meta?.location || tools?.location],
            ["Solver", manifest?.solver || tools?.tool],
            ["Stage", manifest?.stage || run.stage],
            ["Status", manifest?.status || tools?.status],
            ["CFD audit", manifest?.metrics?.accepted == null ? "—" : manifest.metrics.accepted ? "Verified" : "Unverified"],
            ["Python", manifest?.runtime?.Python || tools?.libraries?.Python],
            ["Build SHA-256", meta?.build_sha256 || tools?.thego_build_sha256]
          ];
          const list = modal.querySelector("dl");
          list.replaceChildren();
          for (const [key, value] of values) {
            const term = document.createElement("dt"), desc = document.createElement("dd");
            term.textContent = key;
            desc.textContent = value ?? "Unknown";
            list.append(term, desc);
          }
          modal.querySelector("details").open = false;
          modal.querySelector("details").hidden = !Object.keys(record).length;
          modal.querySelector("pre").textContent = JSON.stringify(record, null, 2);
          modal.showModal();
        } catch (e) { report(e.message); }
        return;
      }
      if (mode === "analyze" || (!mode && event.target.closest(".row-acts"))) return;
      if (run.kind === "problem1-diagnostic") {
        close(true);
        return openDiagnostic(run.case, run.study, button);
      }
      if (run.kind === "mechanics") {
        close();
        if (mode !== "parent") return globalThis.ThegoMechanics.review(run);
        const parent = entries.find(item => item.path === run.parent);
        if (!parent) return report("The parent result is no longer available.");
        return parent.kind === "checkpoint" ? openCheckpoint(parent.path) : openRun(parent.path);
      }
      if (mode === "export") return;
      if (mode === "audit") return openCheckpoint(run.path);
      if (mode === "fields") {
        const control=event.target.closest("button");
        control.disabled=true;control.textContent="Preparing…";
        try {
          const ready = await api("/api/cht-checkpoints/"+encodeURIComponent(run.case)+"/"+encodeURIComponent(run.study)+"/fields",{method:"POST"});
          run.has_fields=ready.has_fields;
          if (run.has_fields) {
            control.dataset.runAction="open";control.textContent="Open fields";
            await openFields(ready);
          }
        } catch(error) {report(error.message);}
        finally {control.disabled=false;if(!run.has_fields)control.textContent="Prepare fields";}
        return;
      }
      if (!mode || mode === "open") {
        if (run.kind !== "checkpoint") return openRun(run.path);
        return run.has_fields ? openFields(run) : openCheckpoint(run.path);
      }
      if (mode === "copy") {
        try { await navigator.clipboard.writeText(run.path); report("Path copied."); }
        catch (_) { report(run.path); }
        return;
      }
      edit(mode, run);
    });
    checkpointDialog.addEventListener("close", () => (auditOpener?.offsetParent ? auditOpener : button).focus());
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => { if (pending) event.preventDefault(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (pending) return;
      pending = submit.disabled = cancel.disabled = true;
      form.setAttribute("aria-busy", "true");
      error.hidden = true;
      const mode = action, previousLabel = submit.textContent, destination = importProject;
      submit.textContent = mode === "import" ? "Importing…" : "Saving…";
      const data = mode === "import" ? new FormData(form) : null;
      if (data) data.append("project_id", destination.id);
      input.disabled = archive.disabled = true;
      let result;
      try {
        result = mode === "import" ? await api("/api/runs/import", { method: "POST", body: data })
          : await api("/api/runs", { method: "PATCH",
            headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: target.path, name: input.value }) });
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        pending = submit.disabled = cancel.disabled = false;
        input.disabled = mode !== "rename";
        archive.disabled = mode !== "import";
        form.removeAttribute("aria-busy");
        submit.textContent = previousLabel;
      }
      if (!result) return;
      dialog.close();
      try {
        if (mode === "import") await onImport(result, destination.id);
        report(mode === "import" ? `Imported ${recordCount(result.runs.length)} into ${destination.name}.`
          : "Run renamed.");
      } catch (failure) { report(failure.message); }
      await refresh();
      if (pop.classList.contains("open") && document.activeElement === document.body) projectFilter.focus();
    });
    return { close: () => close(pop.contains(document.activeElement)), openCheckpoint, refresh,
      setImportTarget(project) {
        importTarget = project;
        importButton.disabled = !project;
        importButton.title = project ? `Import into ${project.name}` : "Select or create a workbench project to import results";
      },
    };
  }
  return { mount, groupRuns, checkpointStatus, constraintStatus, entryLabels };
})();
