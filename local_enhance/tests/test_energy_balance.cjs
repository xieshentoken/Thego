const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../gui/static/energy.js"), "utf8");
const heat = vm.runInNewContext(source + "\nThermalEnergy", {
  URLSearchParams, AbortController, document: {createElement: () => ({})}
});

test("signed rates use input as denominator, including incomplete or unbalanced runs", () => {
  assert.equal(heat.ratio(-1, 8), -12.5);
  assert.equal(heat.ratio(10, 8), 125);
  assert.equal(heat.ratio(1, 0), null);
  assert.equal(heat.ratio(null, 3), null);
  assert.equal(heat.balance({input_W: 3}).error, null);
});

test("balance uses the outer boundary only once and distinguishes storage", () => {
  const r = {input_W: 24, solid_W: 24.003, boundary_W: 23.5};
  assert.equal(heat.balance(r).gap, 0.5);
  assert.equal(heat.balance({...r, transient: true, storage_W: 0.5}).gap, 0);
  assert.equal(heat.balance({...r, transient: true, derived: true, storage_W: 0.5}).gap, null);
  assert.equal(heat.balance({input_W: 0, solid_W: 1}).error, null);
});

test("clearing a selection aborts loading and late responses cannot repopulate the panel", async () => {
  let finish, signal;
  const host = {append() {}, replaceChildren(...items) { this.items = items; }};
  const panel = heat.mount(host, (_, options) => new Promise(resolve => {finish = resolve; signal = options.signal;}));
  const request = panel.update({path: "cases/step", iteration: 1});
  await panel.update(null);
  assert.ok(signal.aborted);
  finish({version:1});
  await request;
  assert.equal(host.hidden, true);
  assert.deepEqual(host.items, []);
});

test("CSV quotes part labels, retains signed values and exports trace separately", () => {
  const r = {input_W: 6, solid_W: 6, sources_W: {'=unsafe,"': 6}, terms_W: {convection: 7, radiation: -1},
    boundaries_W: {}, regions_W: {}, status: "model", transient: true, storage_W: 0,
    trace: {t_s:[1],input_W:[6],solid_W:[6],storage_W:[0],terms_W:{convection:[7],radiation:[-1]}}};
  const data = heat.csv(r);
  assert.ok(data.includes(`"'=unsafe,"""`));
  assert.ok(data.includes('"wall","radiation",,-1,"W",-16.'));
  assert.ok(data.includes('"trace","input",1,6,"W",100'));
  assert.equal(heat.step(r,0).terms_W.radiation,-1);
});
