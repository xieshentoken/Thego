/* Download independently generated engineering artifacts from a finished STEP result. */
"use strict";
window.EngineeringExport = { mount({ api }) {
  const el = name => document.getElementById("engineering-export-" + name);
  const dialog = el("dialog"), open = el("open"), form = el("form"), mode = el("mode"), editor = el("json");
  const options = [...form.querySelectorAll("input[name=format]")];
  const field = el("field"), info = el("info"), voxelInfo = info.textContent;
  const tetra = () => formats.length === 1 && formats[0] === "calculix";
  let job = null, formats = [], selection = null, pending = null, template = null, generation = 0;

  function message(text, error = false) {
    el("status").textContent = text;
    el("status").toggleAttribute("data-error", error);
  }
  function path(id, suffix = "") {
    if (typeof id === "string") return "/api/jobs/" + encodeURIComponent(id) + "/engineering-export" + suffix;
    const query = new URLSearchParams({ path: id.path, iteration: id.iteration });
    return "/api/thermal-export" + suffix + "?" + query;
  }
  const selected = () => options.filter(node => node.checked && !node.disabled).map(node => node.value);

  function render() {
    const choices = options.filter(node => node.checked && !node.hidden).map(node => node.value);
    const ccx = choices.includes("calculix");
    el("step-note").hidden = !choices.includes("step");
    el("mechanics").hidden = !ccx;
    el("demo").hidden = mode.value !== "demo";
    el("custom").hidden = mode.value !== "custom";
    for (const node of options) node.disabled = !!pending || node.hidden;
    field.disabled = !!pending || !field.value;
    mode.disabled = editor.disabled = !!pending || (tetra() && !field.value);
    el("download").disabled = !!pending || !choices.length || (tetra() && !field.value)
      || (ccx && (mode.value === "" || (mode.value === "demo" && !template)));
  }

  async function loadSources(current) {
    try {
      const run = current.job;
      const sources = typeof run === "string" ? await api(path(run, "/temperature-sources")) : [{
        value: run.stage === "baseline" ? "baseline" : "verification",
        label: run.name + " · Step " + run.iteration,
      }];
      if (current !== selection || !dialog.open) return;
      for (const item of sources) {
        const option = new Option(item.label, item.value);
        option.disabled = !!item.reason;
        field.add(option);
      }
      el("hint").textContent = sources.filter(item => item.reason)
        .map(item => item.reason).join(" ");
      render();
    } catch (error) {
      if (current === selection && dialog.open) message(error.message, true);
    }
  }

  function show(change = null, label = "") {
    if (!job || !formats.length) return;
    generation++;
    selection = { job, change };
    template = null;
    mode.value = "";
    editor.value = "";
    for (const node of options) {
      node.hidden = !formats.includes(node.value);
      node.closest("label").hidden = node.hidden;
      node.checked = node.value === (formats.includes("step") ? "step" : formats[0]);
    }
    field.replaceChildren();
    el("hint").textContent = "";
    el("transfer").hidden = !tetra();
    info.textContent = tetra()
      ? "Includes the STEP, element fractions, nodal temperatures, mapping report and CalculiX input. No stress solve is run."
      : voxelInfo;
    el("source").textContent = tetra() ? "Thermal stress · Bonded solids" : change ? label : "Original design";
    message("");
    render();
    dialog.showModal();
    if (tetra()) loadSources(selection);
  }

  function setJob(next, available) {
    open.hidden = !next || !available?.length;
    if (next !== job && dialog.open) dialog.close();
    job = next;
    formats = available || [];
    window.ThegoMechanics?.setJob(tetra() ? next : null);
    open.textContent = tetra() ? "Export deck" : "Export original design";
  }

  async function setMode() {
    const stamp = ++generation;
    message("");
    render();
    if (mode.value !== "demo" || template || !selection) return;
    message("Loading demonstration inputs…");
    try {
      const sample = await api(path(selection.job, "/mechanics-template"));
      if (!dialog.open || stamp !== generation) return;
      template = sample;
      message("");
    } catch (error) {
      if (dialog.open && stamp === generation) message(error.message, true);
    } finally {
      if (dialog.open && stamp === generation) render();
    }
  }

  function save(blob, response) {
    const disposition = response.headers.get("Content-Disposition") || "";
    const encoded = disposition.match(/filename\*=utf-8''([^;]+)/i);
    const plain = disposition.match(/filename="([^"]+)"/i);
    const link = document.createElement("a");
    link.download = encoded ? decodeURIComponent(encoded[1]) : (plain?.[1] || "thego-engineering.zip");
    const url = URL.createObjectURL(blob);
    link.href = url;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  }

  async function download(event) {
    event.preventDefault();
    if (!selection || el("download").disabled) return;
    const body = { formats: selected() };
    if (tetra()) body.temperature_source = field.value;
    if (selection.change) body.change = selection.change;
    if (body.formats.includes("calculix")) {
      try {
        body.mechanics = mode.value === "demo" ? template : JSON.parse(editor.value);
        if (!body.mechanics || typeof body.mechanics !== "object" || Array.isArray(body.mechanics)) {
          throw new Error("Enter a JSON object for the CalculiX inputs.");
        }
      } catch (error) {
        message(error instanceof SyntaxError ? "Enter valid mechanics JSON." : error.message, true);
        editor.focus();
        return;
      }
    }
    const request = new AbortController();
    pending = request;
    render();
    message(tetra() ? "Checking the mesh and transferring temperatures…" : "Replaying temperatures and preparing the ZIP…");
    try {
      const response = await fetch(path(selection.job), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body), signal: request.signal,
      });
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))).detail;
        throw new Error(typeof detail === "string" ? detail : (detail?.[0]?.msg || "The ZIP could not be prepared."));
      }
      const blob = await response.blob();
      if (pending !== request) return;
      save(blob, response);
      const report = response.headers.get("X-Thego-Transfer");
      if (report) {
        const { nodes, peak, worst, interface: spread, loadCheck } = JSON.parse(report);
        const error = worst == null ? "" : " · Max. mapping error " + worst.toFixed(3) +
          " K · Interface spread " + spread.toFixed(3) + " K";
        message("ZIP ready · " + nodes.toLocaleString("en-US") + " nodes · 100% coverage · Peak "
          + peak.toFixed(3) + " K" + error
          + (loadCheck === "colab_stage_and_full_cell_replay"
            ? " · Load hash differs. Archived inputs and full field checked." : ""));
      } else message("ZIP download started.");
    } catch (error) {
      if (pending === request && !request.signal.aborted) message(error.message, true);
    } finally {
      if (pending === request) {
        pending = null;
        render();
      }
    }
  }

  open.onclick = () => show();
  el("close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    generation++;
    pending?.abort();
    selection = pending = null;
  });
  for (const node of options) node.onchange = () => { message(""); render(); };
  field.onchange = () => { message(""); render(); };
  mode.onchange = setMode;
  form.onsubmit = download;
  // Runs may already display a previously loaded job while the next one is fetched.
  let switchId = 0;
  function beginSwitch() {
    const id = ++switchId;
    window.ThegoMechanics?.switching(true);
    open.disabled = true;
    return () => { if (id === switchId) { open.disabled = false; window.ThegoMechanics?.switching(false); } };
  }
  return { setJob, show, beginSwitch };
} };
