(function (root) {
  "use strict";
  const terminal = new Set(["done", "partial", "error", "cancelled", "untracked"]);
  const phases = {
    baseline: "OpenFOAM baseline",
    problem1: "Problem 1",
    problem2: "Problem 2",
    "verify-problem1": "OpenFOAM verification · P1",
    "verify-problem2": "OpenFOAM verification · P2",
  };
  const states = {
    queued: "Queued", preparing: "Checking runtime", uploading: "Uploading", starting: "Starting",
    running: "Running", downloading: "Downloading", validating: "Validating", postprocessing: "Preparing fields",
    reconnecting: "Reconnecting", interrupted: "Connection interrupted", cancelling: "Cancelling", cancelled: "Cancelled",
    done: "Complete", partial: "Completed with issues", error: "Failed", untracked: "Tracking stopped",
  };
  const phaseStates = { done: "Done", running: "Running", unverified: "Unverified", error: "Failed", skipped: "Skipped" };
  const scopeKey = "cw-colab-scope";

  function preferredResult(job) {
    const ready = job.results || {};
    return ["verify-problem2", "verify-problem1", "baseline", "problem2", "problem1"]
      .map(stage => ready[stage]).find(item => item && (item.kind === "design" || item.has_fields));
  }

  function mount({ api, current, caseName, onBusy, onResults, openFields, openRun, report }) {
    const find = key => document.getElementById("colab-" + key);
    const run = find("run"), scope = find("scope"), progress = find("progress"), list = find("stages");
    const reconnect = find("reconnect"), cancel = find("cancel"), stop = find("stop-tracking"), view = find("view");
    const dialog = find("settings"), form = find("settings-form"), settingsStatus = find("settings-status");
    const json = (method, body) => ({ method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body) });
    const path = "/api/colab";
    let jobs = [], settings, waiting = false, ready = false, timer, listKey, selection, scopeCase, failures = 0;
    const activeJob = () => jobs.find(item => !terminal.has(item.state));
    const job = () => activeJob() || jobs.find(item => item.identity.case === current().case);
    const isBusy = () => waiting || Boolean(activeJob());
    const eligible = item => item?.kind === "design" || item?.has_fields;

    function sync() {
      const local = current();
      if (scopeCase !== local.case) {
        scopeCase = local.case;
        const saved = localStorage.getItem(scopeKey + ":" + scopeCase);
        scope.value = ["cht", "frozen"].includes(saved) ? saved : "problem";
      }
      scope.options[1].disabled = !local.cad;
      scope.options[2].disabled = !local.study;
      if (!local.cad) scope.value = "problem";
      scope.disabled = !local.case || isBusy();
      run.disabled = !ready || !local.case || local.localBusy || isBusy() ||
        (scope.value === "problem" && !local.previewOk) || (scope.value === "frozen" && !local.recipesReady);
      run.setAttribute("aria-busy", String(waiting));
    }

    function openResult(item) {
      return item.kind === "checkpoint" ? openFields(item) : openRun(item.path);
    }

    function render() {
      const item = job();
      progress.hidden = !item;
      sync();
      if (!item) return;
      const {identity, stages, stage, state} = item;
      const offline = state === "interrupted";
      const summary = states[state] || state;
      if (progress.dataset.job !== identity.job || (progress.dataset.state !== state && ["done","error","partial","interrupted"].includes(state))) {
        progress.dataset.job = identity.job;
        progress.open = !terminal.has(state) || ["error","partial"].includes(state);
      }
      progress.dataset.state = state;
      find("summary").textContent = "Colab · " + summary;
      find("origin").textContent = caseName(identity.case) +
        (identity.study ? " · Study " + identity.study : " · " + phases[identity.mode]);
      const message = [stage && phases[stage], item.iteration != null && "Iteration " + item.iteration, item.message]
        .filter(Boolean).join(" · ");
      if (find("message").textContent !== message) find("message").textContent = message;
      const transfer = find("transfer");
      transfer.hidden = !item.transfer;
      if (item.transfer) {
        transfer.max = item.transfer[1];
        transfer.value = item.transfer[0];
        transfer.setAttribute("aria-valuetext", transfer.value + " / " + transfer.max + " chunks");
      }
      reconnect.hidden = stop.hidden = !offline;
      cancel.hidden = terminal.has(state) || state === "cancelling";
      view.hidden = !preferredResult(item);
      const key = JSON.stringify([identity, stages, item.results, item.warnings]);
      if (listKey === key) return;
      listKey = key;
      const names = identity.scope === "frozen" ? ["baseline", "problem1", "problem2"] : identity.study ? Object.keys(phases) : [identity.mode];
      list.replaceChildren(...names.map(name => {
        const entry = stages?.[name], result = item.results?.[name];
        const row = document.createElement("li"), label = document.createElement("span"), badge = document.createElement("span");
        label.textContent = phases[name];
        badge.className = "colab-stage-status";
        const missed = result?.constraint_satisfied === false;
        badge.classList.toggle("colab-constraint-missed", missed);
        badge.textContent = missed ? "Constraint not met" :
          entry ? (entry.reused ? "Reused" : phaseStates[entry.status]) : "Pending";
        row.append(label, badge);
        if (eligible(result)) {
          const open = document.createElement("button");
          open.type = "button";
          open.className = "act";
          open.textContent = "Open";
          open.setAttribute("aria-label", "Open " + phases[name]);
          open.addEventListener("click", () => openResult(result));
          row.append(open);
        }
        const notice = entry?.error || item.warnings?.[name];
        if (notice) {
          const details = document.createElement("span");
          details.className = "caption colab-stage-note";
          details.textContent = notice;
          row.append(details);
        }
        return row;
      }));
    }

    function schedule(delay) {
      clearTimeout(timer);
      timer = setTimeout(refresh, delay);
    }

    async function refresh() {
      try {
        const before = activeJob();
        const count = jobs.reduce((sum, item) => sum + Object.keys(item.results).length, 0);
        jobs = await api(path + "/jobs");
        ready = true;
        failures = 0;
        render();
        onBusy();
        if (jobs.reduce((sum, item) => sum + Object.keys(item.results).length, 0) > count) onResults();
        const identity = selection || before?.identity;
        const finished = identity && jobs.find(item => item.identity.job === identity.job && terminal.has(item.state));
        if (finished) {
          selection = null;
          const local = current();
          const candidate = preferredResult(finished);
          if (candidate && local.case === identity.case && !local.localBusy &&
              (!identity.study || local.study === identity.study)) await openResult(candidate);
        }
        if (activeJob() && activeJob().state !== "interrupted") schedule(2000);
      } catch (error) {
        if (++failures === 1) report(error.message);
        schedule(5000);
      }
    }

    function settingsMessage(message, state = "") {
      settingsStatus.hidden = !message;
      settingsStatus.textContent = message;
      settingsStatus.dataset.state = state;
    }

    async function showSettings() {
      try {
        settings = await api(path + "/settings");
        for (const [name, value] of Object.entries(settings)) form.elements[name].value = value ?? "";
        settingsMessage("");
        dialog.showModal();
      } catch (error) {
        report(error.message);
      }
    }

    function formValue() {
      const value = Object.fromEntries(new FormData(form));
      return {...value, session: value.session.trim(), python: value.python.trim() || null,
        foam_bashrc: value.foam_bashrc.trim(), limit_h: Number(value.limit_h)};
    }

    async function settingsAction(button, task) {
      button.disabled = true;
      settingsMessage(button === find("settings-test") ? "Checking the named runtime…" : "Saving settings…");
      try { await task(); }
      catch (error) { settingsMessage(error.message, "error"); }
      finally { button.disabled = false; }
    }

    async function start() {
      if (isBusy() || run.disabled) return;
      const local = current();
      const selectedScope = scope.value;
      const config = selectedScope === "problem" ? structuredClone(local.config) : null;
      waiting = true;
      sync();
      onBusy();
      try {
        settings = await api(path + "/settings");
        if (!settings.session) return showSettings();
        if (current().case !== local.case) return;
        const body = {case: local.case, scope: selectedScope, mode: local.mode,
          ...(selectedScope === "frozen" ? local.frozenInputs() : selectedScope === "cht" ? local.cloudInputs() : {config})};
        const started = await api(path + "/jobs", json("POST", body));
        selection = started.identity;
        jobs = [started, ...jobs];
        render();
        progress.open = true;
        schedule(400);
      } catch (error) {
        report(error.message);
      } finally {
        waiting = false;
        sync();
        onBusy();
      }
    }

    async function action(name) {
      const item = job();
      if (!item) return;
      try {
        const value = await api(path + "/jobs/" + item.identity.job + "/" + name, {method: "POST"});
        jobs = jobs.map(entry => entry.identity.job === value.identity.job ? value : entry);
        render();
        schedule(400);
      } catch (error) {
        report(error.message);
      }
    }

    run.addEventListener("click", start);
    scope.addEventListener("change", () => {
      localStorage.setItem(scopeKey + ":" + current().case, scope.value);
      sync();
    });
    find("settings-btn").addEventListener("click", showSettings);
    find("settings-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => find("settings-btn").focus());
    form.addEventListener("submit", event => {
      event.preventDefault();
      settingsAction(event.submitter, async () => {
        settings = await api(path + "/settings", json("PUT", formValue()));
        dialog.close();
        report("Colab settings saved.");
      });
    });
    find("settings-test").addEventListener("click", event => {
      if (!form.reportValidity()) return;
      settingsAction(event.currentTarget, async () => {
        const result = await api(path + "/test", json("POST", formValue()));
        const missing = Object.keys(result.modules).filter(name => !result.modules[name]);
        settingsMessage(["Connected", result.machine, (result.ram_bytes / 2 ** 30).toFixed(1) + " GiB RAM",
          result.openfoam2512 ? "OpenFOAM v2512 ready" : "OpenFOAM v2512 unavailable",
          missing.length ? "Missing Python modules: " + missing.join(", ") : "Python ready"].join(" · "));
      });
    });
    reconnect.addEventListener("click", () => action("reconnect"));
    cancel.addEventListener("click", () => action("cancel"));
    stop.addEventListener("click", () => {
      if (root.confirm("Stop tracking this job? The Colab runtime may continue until its time limit.")) action("abandon");
    });
    view.addEventListener("click", () => { const item = preferredResult(job()); if (item) openResult(item); });
    refresh();
    return { isBusy, sync, caseChanged: render, follow(item) {
      selection = item.identity;
      jobs = [item, ...jobs.filter(j => j.identity.job !== item.identity.job)];
      render();
      progress.open = true;
      schedule(400);
    } };
  }

  if (typeof module === "object" && module.exports) module.exports = { preferredResult };
  else root.ColabJobs = { mount };
})(typeof window === "object" ? window : globalThis);
