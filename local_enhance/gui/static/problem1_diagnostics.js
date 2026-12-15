/* Explore the saved fields behind an unmet Problem 1 target. */
const Problem1Diagnostics = (() => {
  const statuses = {
    precheck_unmet: "Target missed in precheck",
    ks_margin: "KS smoothing margin",
    final_unmet: "Target not met",
  };
  const statusLabel = value => statuses[value] || "Problem 1 diagnosis";
  const route = (caseId, study) => `/api/cht-diagnostics/${encodeURIComponent(caseId)}/${encodeURIComponent(study)}`;
  const canOpen = view => view.available !== false && (view.kind === "fem" || (view.kind === "checkpoint" && view.path));
  const fieldProvenance = (view, fmt) => [view.source,
    Number.isFinite(view.iteration) && `${view.kind === "fem" ? "Iteration" : "Step"} ${fmt(view.iteration, 0)}`,
    (view.test_only || view.accepted_for_test) && "Accepted for test"].filter(Boolean).join(" · ");

  function appliesToStage(diagnosis, stage) {
    if (!diagnosis) return false;
    if (diagnosis.historical) return !stage || stage.status === "error";
    if (diagnosis.status === "final_unmet") {
      return ["done", "unverified"].includes(stage?.status) && stage.result?.constraint_satisfied === false;
    }
    return stage?.status === "error" && stage.error?.split("\n", 1)[0] === `InfeasibleProblem: ${diagnosis.reason}`;
  }

  function statistics(diagnosis, fmt) {
    const temperature = value => Number.isFinite(value) ? `${fmt(value - 273.15, 2)} °C` : "—";
    return [
      ["Temperature limit", temperature(diagnosis.temperature_limit_K)],
      ["Peak used for diagnosis", temperature(diagnosis.peak_K)],
      ["Above limit", Number.isFinite(diagnosis.over_limit_K) ? `${fmt(diagnosis.over_limit_K, 2)} K` : "—"],
    ];
  }

  function mount(dialog, { api, fmt, esc, caseName, openView, openRun }) {
    const find = id => dialog.querySelector("#problem1-diagnostic-" + id);
    const description = find("description"), reason = find("reason"), metrics = find("metrics");
    const fields = find("fields"), peakSource = find("peak-source"), fieldNote = find("field-note");
    const error = find("error"), close = find("close");
    const final = find("final");
    let request = 0, opener, diagnosis, active;

    function render() {
      reason.textContent = diagnosis.reason || "";
      reason.hidden = !reason.textContent;
      peakSource.textContent = diagnosis.peak_source ? `Diagnosis peak source · ${diagnosis.peak_source}` : "";
      peakSource.hidden = !peakSource.textContent;
      fieldNote.textContent = diagnosis.field_note || "";
      fieldNote.hidden = !fieldNote.textContent;
      final.hidden = !diagnosis.original_run;
      description.textContent = [caseName(diagnosis.case), `Study ${diagnosis.study}`,
        Number.isFinite(diagnosis.baseline_iteration) && `Baseline step ${fmt(diagnosis.baseline_iteration, 0)}`,
        statusLabel(diagnosis.status), diagnosis.workflow_test && "Workflow test"].filter(Boolean).join(" · ");
      metrics.hidden = false;
      metrics.innerHTML = statistics(diagnosis, fmt)
        .map(([label, value]) => `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join("");
      const views = diagnosis.views || [];
      fields.innerHTML = views.length ? views.map((view, index) => {
        const excess = view.key === "candidate" ? view.peak_K - diagnosis.temperature_limit_K : NaN;
        const meta = [fieldProvenance(view, fmt),
          Number.isFinite(view.peak_K) && `${fmt(view.peak_K - 273.15, 2)} °C peak`,
          excess > 0 && `${fmt(excess, 2)} K above limit`,
          Number.isFinite(view.fraction) && LocalFraction.percent(view.fraction)].filter(Boolean).join(" · ");
        const button = canOpen(view)
          ? `<button class="act sm" type="button" data-diagnostic-view="${index}" aria-label="View ${esc(view.label)} temperature field">View field</button>`
          : '<span class="caption">Field unavailable</span>';
        return `<li><div><strong>${esc(view.label)}</strong><p class="caption">${esc(meta)}</p></div>${button}</li>`;
      }).join("") : '<li class="caption">No saved temperature fields for this diagnosis.</li>';
    }

    async function show(caseId, study, button) {
      if (!caseId || !study) return;
      const current = ++request;
      if (!dialog.open) opener = button;
      diagnosis = active = null;
      fields.replaceChildren();
      metrics.hidden = peakSource.hidden = reason.hidden = fieldNote.hidden = error.hidden = final.hidden = true;
      description.textContent = "Loading diagnosis…";
      dialog.setAttribute("aria-busy", "true");
      dialog.returnValue = "dismiss";
      if (!dialog.open) dialog.showModal();
      try {
        const received = await api(route(caseId, study));
        if (current !== request || !dialog.open) return;
        diagnosis = received;
        render();
      } catch (failure) {
        if (current !== request || !dialog.open) return;
        description.textContent = "Diagnosis unavailable";
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        if (current === request) dialog.removeAttribute("aria-busy");
      }
    }

    async function open(control, action, closeLabel) {
      if (active) return;
      const current = ++request;
      active = control;
      close.disabled = true;
      const buttons = [final, ...fields.querySelectorAll("button")];
      buttons.forEach(button => { button.disabled = true; });
      dialog.setAttribute("aria-busy", "true");
      error.hidden = true;
      try {
        const ready = await action();
        if (ready && current === request && dialog.open) dialog.close(closeLabel);
      } catch (failure) {
        if (current !== request || !dialog.open) return;
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        dialog.removeAttribute("aria-busy");
        if (current === request) {
          active = null;
          close.disabled = false;
          buttons.forEach(button => { button.disabled = false; });
          if (dialog.open) control.focus({ preventScroll: true });
        }
      }
    }
    fields.addEventListener("click", event => {
      const control = event.target.closest("[data-diagnostic-view]");
      const view = diagnosis?.views?.[Number(control?.dataset.diagnosticView)];
      if (view && canOpen(view)) void open(control, () => openView(diagnosis, view), "field");
    });
    final.addEventListener("click", () => {
      if (diagnosis?.original_run) void open(final, () => openRun(diagnosis.original_run), "run");
    });
    close.addEventListener("click", () => { if (!active) dialog.close("dismiss"); });
    dialog.addEventListener("cancel", event => { if (active) event.preventDefault(); });
    dialog.addEventListener("close", () => {
      request++;
      diagnosis = active = null;
      close.disabled = false;
      dialog.removeAttribute("aria-busy");
      const destination = dialog.returnValue === "field" ? document.getElementById("diagnostic-result-link")
        : dialog.returnValue === "run" ? document.getElementById("h-design") : opener;
      if (destination?.isConnected) destination.focus({ preventScroll: true });
    });
    return { show };
  }

  return { mount, route, statistics, statusLabel, fieldProvenance, appliesToStage };
})();
