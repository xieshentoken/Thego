const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const staticDir = path.join(__dirname, "../gui/static");
const comparisonScript = fs.readFileSync(path.join(staticDir, "uniform_comparison.js"), "utf8");
const appScript = fs.readFileSync(path.join(staticDir, "app.js"), "utf8");

function fixture(width = 560) {
  class Element {
    constructor() { this.children = new Map(); this.props = {}; this.listeners = {}; this.clientWidth = width; }
    querySelector(selector) {
      if (!this.children.has(selector)) this.children.set(selector, new Element());
      return this.children.get(selector);
    }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    setAttribute(key, val) { this.props[key] = String(val); }
    getBoundingClientRect() { return { left: 0, top: 0, width, height: 174 }; }
  }
  const root = new Element();
  const globals = vm.createContext({
    root, window: {}, matchMedia: () => ({ matches: false }), document: { addEventListener() {} },
    ResizeObserver: class { observe() {} },
  });
  vm.runInContext(comparisonScript + "\n" + appScript, globals);
  const card = vm.runInContext("UniformComparison.mount(root, niceTicks)", globals);
  return { card, root, get: name => root.querySelector("#uniform-comparison-" + name) };
}

function record() {
  return {
    mode: "problem2", baseline_transfer: { baseline_iteration: 230 },
    uniform_comparison: { version: 1, status: "complete", eligible_volume_mm3: 1000, source: "Thego FEM · frozen wet wall",
      uniform: [{ fraction: .5, T_max_K: 359.31568 }, { fraction: 0, T_max_K: 359.77808 },
        { fraction: .2, T_max_K: 359.580438 }],
      designs: [
        { mode: "problem1", fraction: .20445114, V_dia_mm3: 204.45114, T_max_K: 359.319572,
          uniform_T_max_K: 359.576246, constraint_satisfied: true },
        { mode: "problem2", fraction: .12495360, V_dia_mm3: 124.95360, T_max_K: 359.336757,
          uniform_T_max_K: 359.652425, constraint_satisfied: true },
      ],
    },
  };
}

test("both verified designs use the exact equal-volume peak in K, with temperatures in Celsius", () => {
  const { card, get } = fixture();
  card.update(record());
  assert.equal(get("source").textContent, "Thego FEM · frozen wet wall · OpenFOAM baseline step 230");
  assert.match(get("gains").innerHTML, /data-design="problem1"[\s\S]*?\+0\.257/);
  assert.match(get("gains").innerHTML, /data-design="problem2"[\s\S]*?\+0\.316/);
  assert.match(get("gains").innerHTML, /Uniform 86\.502 °C<\/span><span>Optimised 86\.187 °C/);
  assert.match(get("gains").innerHTML, /12\.4954 vol%/);
  assert.match(get("plot").innerHTML, /<polyline/);
  const links = [...get("plot").innerHTML.matchAll(/class="uniform-link problem[12]" x1="([^"]+)" x2="([^"]+)"/g)];
  assert.equal(links.length, 2);
  links.forEach(match => assert.equal(match[1], match[2]));
  assert.equal((get("rows").innerHTML.match(/<tr>/g) || []).length, 7);
  assert.equal(get("reading").textContent, "Problem 2 · 12.4954 vol% · 86.187 °C");
});

test("each dashed gap names its signed gain and shows the calculation from the two same-loading peaks", () => {
  const { card, get } = fixture();
  card.update(record());
  const plot = get("plot");
  const equations = get("equations").innerHTML.replace(/<[^>]*>/g, "").replace(/\s+/g, " ");
  assert.equal(get("derivation").hidden, false);
  assert.match(equations, /Problem 1 · 20\.4451 vol% 86\.4262 °C − 86\.1696 °C ≈ \+0\.257 K/);
  assert.match(equations, /Problem 2 · 12\.4954 vol% 86\.5024 °C − 86\.1868 °C ≈ \+0\.316 K/);
  assert.match(plot.innerHTML, /class="uniform-gap-label problem1"[^>]*>\+0\.257 K<\/text>/);
  assert.match(plot.innerHTML, /class="uniform-gap-label problem2"[^>]*>\+0\.316 K<\/text>/);
  assert.match(plot.props["aria-describedby"], /uniform-comparison-gain-key/);
  const target = { closest: () => ({ dataset: { gainMode: "problem1" } }) };
  plot.listeners.pointerdown({ target, pointerType: "touch", clientX: 0, clientY: 0 });
  assert.match(plot.props["aria-valuetext"], /Problem 1 · 20\.4451 vol%.*Layout gain \+0\.257 K/);
});

test("coincident design gaps at either axis limit have separate labels inside a narrow plot", () => {
  const { card, get } = fixture(235);
  for (const fraction of [0, .8]) {
    const summary = record(), data = summary.uniform_comparison;
    data.uniform = [{ fraction: 0, T_max_K: 359 }, { fraction: .8, T_max_K: 359 }];
    data.designs = data.designs.map(p => ({ ...p, fraction, V_dia_mm3: fraction * 1000, T_max_K: 359, uniform_T_max_K: 359 }));
    card.update(summary);
    const labels = [...get("plot").innerHTML.matchAll(/class="uniform-gap-label problem[12]" x="([^"]+)" y="([^"]+)"[^>]*>0\.000 K/g)];
    assert.equal(labels.length, 2);
    const [[x1, y1], [x2, y2]] = labels.map(match => match.slice(1).map(Number));
    for (const x of [x1, x2]) assert.ok(x >= 52 + 22 && x <= 235 - 20 - 22);
    assert.ok(Math.abs(y1 - y2) >= 16 || Math.abs(x1 - x2) >= 52);
  }
});

test("a sparse historical record shows saved points without inventing a matched reference", () => {
  const { card, get } = fixture();
  const summary = record(), data = summary.uniform_comparison;
  data.uniform = data.uniform.slice(0, 2);
  data.designs = [{ ...data.designs[0], uniform_T_max_K: null, constraint_satisfied: null }];
  data.status = "partial";
  data.reason = "Only the two Stage 0 endpoints were saved.";
  summary.baseline_transfer = { CFD_iteration: 42 };
  card.update(summary);
  assert.match(get("source").textContent, /step 42/);
  assert.equal(get("status").textContent, data.reason);
  assert.match(get("gains").innerHTML, /Equal-loading uniform peak unavailable/);
  assert.doesNotMatch(get("plot").innerHTML, /uniform-link|uniform-gap-label|<polyline/);
  assert.ok(get("derivation").hidden);
  assert.equal(get("equations").innerHTML, "");
  assert.doesNotMatch(get("gains").innerHTML, /0\.000 K|Constraint exceeded/);
  assert.equal((get("rows").innerHTML.match(/<tr>/g) || []).length, 3);
});

test("a tiny measured gain keeps distinct operands when the other design has no uniform reference", () => {
  const { card, get } = fixture(), summary = record();
  const [p1, p2] = summary.uniform_comparison.designs;
  p1.T_max_K = 350.5;
  p1.uniform_T_max_K = 350.500012;
  p2.uniform_T_max_K = null;
  card.update(summary);
  const equations = get("equations").innerHTML;
  assert.match(equations, /77\.350012 °C/);
  assert.match(equations, /77\.350000 °C/);
  assert.match(equations, /\+1\.2e-5 K/);
  assert.doesNotMatch(equations, /Problem 2/);
  assert.doesNotMatch(get("plot").innerHTML, /uniform-gap-label problem2/);
});

test("a hotter or tied design keeps its signed gain and its own constraint verdict", () => {
  const { card, get } = fixture();
  const s = record(), [p1, p2] = s.uniform_comparison.designs;
  p1.uniform_T_max_K = p1.T_max_K - .125;
  p1.constraint_satisfied = false;
  p2.uniform_T_max_K = p2.T_max_K;
  card.update(s);
  assert.match(get("gains").innerHTML, /data-direction="hotter">−0\.125/);
  assert.match(get("gains").innerHTML, /Design constraint exceeded/);
  assert.match(get("gains").innerHTML, /data-direction="neutral">0\.000/);
  assert.match(get("plot").innerHTML, /class="uniform-gap-label problem1"[^>]*>−0\.125 K/);
  assert.match(get("equations").innerHTML, /<\/span> = <b>0\.000 K<\/b>/);
});

test("volume summation roundoff at full loading reuses the saved uniform sample", () => {
  const { card, get } = fixture(), summary = record();
  summary.uniform_comparison.uniform = [{ fraction: .5, T_max_K: 350 }];
  summary.uniform_comparison.designs = [{ mode: "problem1", fraction: .5 - Number.EPSILON, V_dia_mm3: 500,
    T_max_K: 350, uniform_T_max_K: 350, constraint_satisfied: true }];
  card.update(summary);
  assert.equal((get("rows").innerHTML.match(/<tr>/g) || []).length, 2);
  assert.equal((get("plot").innerHTML.match(/class="uniform-dot"/g) || []).length, 1);
});

test("a pure diamond reference is distinct from the composite limit and has no interpolated link", () => {
  const { card, get } = fixture(), summary = record();
  summary.uniform_comparison.uniform.push({ fraction: 1, T_max_K: 330 });
  summary.uniform_comparison.designs = [{ mode: "problem2", fraction: 1 - Number.EPSILON / 2,
    V_dia_mm3: 999.9999999999999, T_max_K: 345, uniform_T_max_K: 347 }];
  card.update(summary);
  const svg = get("plot").innerHTML;
  assert.equal((svg.match(/class="uniform-dot"/g) || []).length, 5);
  const curve = svg.match(/class="uniform-line" points="([^"]+)"/)[1].split(" ");
  assert.equal(curve.length, 4);
  assert.match(get("reading").textContent, /<100 vol%/);
  assert.match(get("rows").innerHTML, /<td>100<\/td>/);
});

test("points can be read with the keyboard and touch at narrow chart widths", () => {
  const { card, get } = fixture(260);
  card.update(record());
  const plot = get("plot");
  const key = k => {
    let handled = false;
    plot.listeners.keydown({ key: k, preventDefault() { handled = true; } });
    return handled;
  };
  assert.equal(key("Home"), true);
  assert.equal(plot.props["aria-valuenow"], "1");
  assert.equal(get("reading").textContent, "Uniform · 0 vol% · 86.628 °C");
  assert.equal(key("ArrowRight"), true);
  assert.equal(plot.props["aria-valuenow"], "2");
  assert.equal(key("End"), true);
  assert.equal(plot.props["aria-valuenow"], plot.props["aria-valuemax"]);
  assert.equal(key("Tab"), false);
  plot.listeners.pointerdown({ pointerType: "touch", clientX: 52, clientY: 10 });
  assert.equal(plot.props["aria-valuenow"], "1");
  assert.equal(plot.props["aria-valuetext"], get("reading").textContent);
});

test("switching records clears previous marks, source and data, and repeated renders preserve the table", () => {
  const { card, root, get } = fixture();
  const summary = record();
  card.update(summary);
  root.querySelector("details").open = true;
  card.update(summary);
  assert.ok(root.querySelector("details").open);
  card.update(null);
  assert.ok(root.hidden);
  assert.equal(get("rows").innerHTML, "");
  assert.equal(get("plot").innerHTML, "");
  assert.ok(get("derivation").hidden);
  assert.equal(get("equations").innerHTML, "");
  assert.equal(get("source").textContent, "");
  card.update({ mode: "problem1" });
  assert.equal(root.hidden, false);
  assert.ok(get("content").hidden);
  assert.match(get("status").textContent, /no saved uniform comparison/);
  const unsafe = record();
  unsafe.uniform_comparison.source = '<svg onload="bad()">';
  unsafe.uniform_comparison.version = 2;
  card.update(unsafe);
  assert.ok(get("content").hidden);
  assert.match(get("source").textContent, /<svg/);
  assert.equal(get("source").innerHTML, undefined);
});

test("the uniform curve starts at the composite minimum and omits the insert gap", () => {
  const { card, get } = fixture(), summary = record();
  summary.verified_final = { local_fraction: { allowed_min: .2, composite_v_max: .8, allow_pure_diamond: true } };
  const data = summary.uniform_comparison;
  data.uniform = [0, .2, .5, .8, 1].map(fraction => ({ fraction, T_max_K: 360 - fraction }));
  data.designs = [{ ...data.designs[1], fraction: .9, V_dia_mm3: 900, uniform_T_max_K: null }];
  data.status = "partial";
  data.reason = "Uniform comparison unavailable for the same-volume loading outside the allowed composite range.";
  card.update(summary);
  const chart = get("plot").innerHTML;
  const line = chart.match(/<polyline class="uniform-line" points="([^"]+)"/)[1];
  assert.equal(line.split(" ").length, 3);
  assert.equal((chart.match(/class="uniform-dot"/g) || []).length, 5);
  assert.doesNotMatch(chart, /uniform-link|uniform-gap-label/);
  assert.equal(get("status").textContent, data.reason);
  assert.match(get("gains").innerHTML, /Equal-loading uniform peak unavailable/);
});
