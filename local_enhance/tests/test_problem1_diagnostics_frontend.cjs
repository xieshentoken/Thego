const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = name => fs.readFileSync(path.join(__dirname, "../gui/static", name), "utf8");
const model = {
  case: "step_0011223344ff", study: "0011223344aa",
  status: "precheck_unmet", temperature_limit_K: 373.15, peak_K: 506.997, over_limit_K: 133.847,
  baseline_iteration: 42, reason: "The reference exceeded the limit.", workflow_test: true,
  peak_source: "Thego FEM · frozen OpenFOAM wall",
  field_note: "Stage 0 retained a FEM peak temperature. Available 3D fields are archived OpenFOAM checkpoints.",
  views: [
    { key: "copper", kind: "checkpoint", label: "Pure copper baseline", source: "OpenFOAM", path: "baseline/audit.json",
      iteration: 42, test_only: true, peak_K: 512.3 },
    { key: "uniform", kind: "checkpoint", label: "Uniform 60%", source: "OpenFOAM", path: "verify-problem1/audit.json" },
    { key: "candidate", kind: "fem", label: "Saved candidate", source: "Thego FEM", iteration: 7, peak_K: 376.3 },
    { key: "missing", kind: "checkpoint", label: "Historic field", available: false },
  ],
};

function fixture(diagnosis = model) {
  class Element {
    constructor() { this.hidden = false; this.events = {}; this.isConnected = true; }
    addEventListener(name, listener) { this.events[name] = listener; }
    replaceChildren() { this.innerHTML = ""; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    focus() { this.focused = true; }
    showModal() { this.open = true; }
    close(value) { this.returnValue = value; this.open = false; this.events.close(); }
  }
  const dialog = new Element(), back = new Element(), opener = new Element();
  const ids = ["description", "reason", "metrics", "peak-source", "field-note", "fields", "error", "close", "final"];
  const elements = Object.fromEntries(ids.map(id => [id, new Element()]));
  dialog.querySelector = selector => elements[selector.replace("#problem1-diagnostic-", "")];
  const module = vm.runInNewContext(source("problem1_diagnostics.js") + "\nProblem1Diagnostics", {
    LocalFraction: { percent: value => (value * 100) + "%" }, document: { getElementById: () => back },
  });
  const calls = [];
  const view = module.mount(dialog, {
    api: async url => { calls.push(url); return diagnosis; },
    fmt: (value, digits) => value.toFixed(digits),
    esc: value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    caseName: () => "Demo",
    openView: async (current, field) => { calls.push([current.study, field.key, field.kind]); return true; },
    openRun: async path => { calls.push(path); return true; },
  });
  return { view, dialog, elements, opener, back, calls, module };
}

test("the diagnostic presents the original temperature limit and archived references with their provenance", async () => {
  const { view, dialog, elements, opener, calls } = fixture();
  await view.show(model.case, model.study, opener);
  assert.equal(dialog.open, true);
  assert.equal(calls[0], "/api/cht-diagnostics/step_0011223344ff/0011223344aa");
  assert.match(elements.description.textContent, /Baseline step 42 · Target missed in precheck · Workflow test/);
  assert.match(elements.metrics.innerHTML, /100\.00 °C.*233\.85 °C.*133\.85 K/);
  assert.match(elements["peak-source"].textContent, /Thego FEM · frozen OpenFOAM wall/);
  assert.equal(elements["field-note"].textContent, model.field_note);
  assert.equal(elements.reason.textContent, model.reason);
  assert.match(elements.fields.innerHTML, /Pure copper baseline.*OpenFOAM · Step 42 · Accepted for test · 239\.15 °C peak/);
  assert.match(elements.fields.innerHTML, /Uniform 60%/);
  assert.match(elements.fields.innerHTML, /Thego FEM/);
  assert.match(elements.fields.innerHTML, /Historic field.*Field unavailable/);
  assert.equal((elements.fields.innerHTML.match(/data-diagnostic-view=/g) || []).length, 3);
  assert.equal(elements.final.hidden, true);
  elements.close.events.click();
  assert.equal(opener.focused, true);
});

test("the saved final recipe has its own action and a view opens through the correct diagnostic variant", async () => {
  const { view, dialog, elements, back, opener, calls } = fixture({
    ...model, status: "final_unmet", original_run: "cases/step/results/summary_problem1.json",
  });
  await view.show(model.case, model.study, opener);
  assert.equal(elements.final.hidden, false);
  assert.match(elements.fields.innerHTML, /Saved candidate.*Thego FEM · Iteration 7 · 103\.15 °C peak · 3\.15 K above limit/);
  elements.fields.events.click({ target: { closest: () => ({ dataset: { diagnosticView: "2" } }) } });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls.at(-1), [model.study, "candidate", "fem"]);
  assert.equal(dialog.returnValue, "field");
  assert.equal(back.focused, true);
  await view.show(model.case, model.study, opener);
  elements.final.events.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.at(-1), "cases/step/results/summary_problem1.json");
  assert.equal(dialog.returnValue, "run");
});

test("the Study only uses the diagnostic for the matching stage outcome during a retry", () => {
  const { module } = fixture();
  const { appliesToStage } = module;
  const precheck = { ...model };
  const error = { status: "error", error: "InfeasibleProblem: " + precheck.reason + "\nDetails." };
  assert.equal(appliesToStage(precheck, error), true);
  assert.equal(appliesToStage(precheck, { status: "error", error: "FEM replay failed." }), false);
  assert.equal(appliesToStage(precheck, { status: "running" }), false);
  const final = { ...model, status: "final_unmet" };
  assert.equal(appliesToStage(final, { status: "done", result: { constraint_satisfied: false } }), true);
  assert.equal(appliesToStage(final, { status: "done", result: { constraint_satisfied: true } }), false);
  assert.equal(appliesToStage({ ...model, historical: true }, undefined), true);
});
