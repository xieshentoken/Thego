const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const code = fs.readFileSync(path.join(__dirname, "../plugin/thermal_registry/static/profiles.js"), "utf8");
const runtime = vm.createContext({});
vm.runInContext(code, runtime);
const profiles = vm.runInContext("StepThermalProfiles", runtime);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../plugin/thermal_registry/static/registry.js"), "utf8"), runtime);
const registry = vm.runInContext("StepMaterialRegistry", runtime);

test("registry dialogs open from their buttons, guard pending saves and return focus", () => {
  const trigger = new EventTarget();
  const alternate = new EventTarget();
  const dismiss = new EventTarget();
  const dialog = new EventTarget();
  let focused = false, selectedOpener, opened = 0, closed = 0;
  trigger.getClientRects = () => [{}];
  trigger.focus = ({ preventScroll }) => { focused = preventScroll; };
  alternate.getClientRects = () => [{}];
  alternate.focus = () => { focused = alternate; };
  dialog.open = false;
  dialog.querySelectorAll = () => [dismiss];
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => {
    dialog.open = false;
    dialog.dispatchEvent(new Event("close"));
  };
  const modal = registry.bindDialog(dialog, trigger, { onOpen: button => {
    selectedOpener = button;
    opened++;
  }, onClose: () => closed++ });
  trigger.dispatchEvent(new Event("click"));
  assert.equal(dialog.open, true);
  assert.equal(opened, 1);
  modal.setBusy(true);
  assert.equal(dismiss.disabled, true);
  const escape = new Event("cancel", { cancelable: true });
  assert.equal(dialog.dispatchEvent(escape), false);
  modal.setBusy(false);
  assert.equal(dismiss.disabled, false);
  dismiss.dispatchEvent(new Event("click"));
  assert.equal(dialog.open, false);
  assert.equal(closed, 1);
  assert.equal(focused, true);
  modal.open(alternate);
  assert.equal(selectedOpener, alternate);
  dismiss.dispatchEvent(new Event("click"));
  assert.equal(focused, alternate);
});

test("editing a Thereg supplement selects the latest profile for the exact registry revision and hash", () => {
  const source = { registry: "https://registry.example", ref: "test/card@12", hash: "a".repeat(64) };
  const entries = [
    { id: "local" },
    { id: "otherRegistry", supplier: { ...source, registry: "https://another.example" } },
    { id: "otherRevision", supplier: { ...source, ref: "test/card@11" } },
    { id: "otherContent", supplier: { ...source, hash: "b".repeat(64) } },
    { id: "latest", supplier: { ...source } },
    { id: "older", supplier: { ...source } },
  ];
  assert.equal(profiles.localSupplement(entries, source).id, "latest");
  assert.equal(profiles.localSupplement(entries.slice(0, 4), source), undefined);
  assert.equal(profiles.localSupplement(entries, null), undefined);
});

function fixture() {
  const part = { role: "chip", material: { k: 100 } };
  const cfg = { cad: { parts: { 8: part } }, materials: { T_ref: 298.15 }, analysis: { type: "steady" } };
  return { caseName: "step_fixture", partId: 8, part, cfg };
}

test("a material review is scoped to the requested case, solid and card", async () => {
  const item = fixture(), requested = "a".repeat(32);
  const api = async (url, options) => {
    assert.match(url, new RegExp(requested));
    const body = JSON.parse(options.body);
    assert.equal(body.part, item.partId);
    assert.equal(body.case, item.caseName);
    return { part: 9, assignment: { profile_id: requested } };
  };
  await assert.rejects(profiles.review(api, item, requested), /did not match/);
  await assert.rejects(profiles.review(async () => ({ part: 8, assignment: { profile_id: "wrong" } }),
    item, requested), /did not match/);
});

test("applying stores a compact card link and detects edits to case conditions", () => {
  const item = fixture(), id = "a".repeat(32);
  const assignment = { profile_id: id, name: "Local chip", role: "chip", values: { k: 180 }, T_ref_K: 298.15 };
  const reviewed = profiles.signature(item);
  profiles.apply(item, { assignment, profile: { properties: {} } });
  assert.deepEqual(item.cfg.plugins.thermal_registry.profiles[8], assignment);
  item.cfg.materials.T_ref = 330;
  assert.notEqual(profiles.signature(item), reviewed);
  assert.equal(profiles.signature({ ...item, partId: 9 }).includes("step_fixture"), true);
});
