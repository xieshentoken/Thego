const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = file => fs.readFileSync(path.join(__dirname, "../gui/static", file), "utf8");
const fraction = source("local_fraction.js");
const LocalFraction = vm.runInNewContext(fraction + "\nLocalFraction");
const plain = obj => JSON.parse(JSON.stringify(obj));
const original = { v_min: 0, v_max: 0.72, v_min_mode: "filled", problem2: { levels: [0, 0.36, 0.72] } };
const range = (v_min, v_max, v_min_mode = "filled") => ({ v_min, v_max, v_min_mode });

const domain = (min = 0, max = 0.8, pure = false, mode = "filled") =>
  ({ ...range(min, pure ? 1 : max, mode), composite_v_max: max, allow_pure_diamond: pure });

test("composite limits stay below 100% and the separate insert controls the effective maximum", () => {
  const parse = (min, max, pure = false) => plain(LocalFraction.parse({ min, max, pure, mode: "all" }));
  assert.deepEqual(parse("0", "0"), domain(0, 0, false, "all"));
  assert.deepEqual(parse("72", "72"), domain(0.72, 0.72, false, "all"));
  assert.deepEqual(parse("7.2", "80"), domain(0.072, 0.8, false, "all"));
  assert.deepEqual(parse("81", "95", true), domain(0.81, 0.95, true, "all"));
  assert.deepEqual(parse("0", "0", true), domain(0, 0, true, "all"));
  for (const invalid of ["", "-1", "100", "100.01"]) {
    assert.match(parse("0", invalid, true).error, /below 100%/);
    assert.match(parse(invalid, "90").error, /below 100%/);
  }
  assert.match(parse("80", "72").error, /at or below/);
});

test("new defaults and custom level sets keep a separate opt-in for 100%", () => {
  const off = domain(), on = domain(0, 0.8, true);
  const custom = { ...off, problem2: { levels: [0, .15, .6, .8] } };
  assert.deepEqual(plain(LocalFraction.defaultLevels(off)), [0, .4, .8]);
  assert.deepEqual(plain(LocalFraction.defaultLevels(on)), [0, .4, .8, 1]);
  assert.deepEqual(plain(LocalFraction.readLevels("100", on)), { levels: [1] });
  assert.ok(LocalFraction.readLevels("100", off).error);
  const fixed = { ...on, problem2: { levels: [1] } };
  assert.deepEqual(plain(LocalFraction.adjustLevels(fixed, domain(.4, .7, true))).levels, [1]);
  assert.equal(LocalFraction.describe(fixed, [1]), "100%");
  assert.deepEqual(plain(LocalFraction.defaultLevels(domain(0, 0, true))), [0, 1]);
  assert.deepEqual(plain(LocalFraction.adjustLevels(custom, on)).levels, [0, .15, .6, .8, 1]);
  const omitted = { ...on, problem2: { levels: [0, .15, .6, 1] } };
  assert.deepEqual(plain(LocalFraction.adjustLevels(omitted, off)).levels, [0, .15, .6, .8]);
  assert.deepEqual(plain(LocalFraction.adjustLevels(omitted, on)).levels, [0, .15, .6, 1]);
  assert.deepEqual(plain(LocalFraction.adjustLevels(omitted, domain(0, 0, true))).levels, [0, 1]);
  assert.deepEqual(plain(LocalFraction.readLevels("0, 40, 100", on)).levels, [0, .4, 1]);
  assert.match(LocalFraction.readLevels("0, 40, 80, 100", off).error, /Enable pure diamond/);
  assert.match(LocalFraction.readLevels("0, 90, 100", on).error, /0%–80% or 100%/);
  assert.deepEqual(plain(LocalFraction.readLevels("0, 40, 80", on).levels), [0, .4, .8]);
  assert.deepEqual(plain(LocalFraction.readLevels("0, 60, 65, 70, 75", off).levels), [0, .6, .65, .7, .75]);
  assert.equal(LocalFraction.allowed(.8000000000000002, on), false);
  assert.match(LocalFraction.readLevels("0, 80.00000000000001, 100", on).error, /within the local range/);
  assert.equal(LocalFraction.allowed(1, on), true);
  assert.equal(LocalFraction.allowed(1, off), false);
});

test("optional Problem 1 final levels allow any legal subset and clearing", () => {
  const read = (value, bounds = domain(0, .8, true)) =>
    plain(LocalFraction.readLevels(value, bounds, { optional: true }));
  assert.deepEqual(read(""), { levels: null });
  assert.deepEqual(read("40"), { levels: [.4] });
  assert.deepEqual(read("20, 60, 100"), { levels: [.2, .6, 1] });
  assert.match(read("0, 81").error, /within the local range/);
  assert.match(read("100", domain()).error, /Enable pure diamond/);
  assert.match(read("0, 40", domain(.2, .8, true, "all")).error, /within the local range/);
});

test("legacy domains round-trip unchanged and retain their porosity reference on an explicit edit", () => {
  for (const old of [original, { ...range(0,1), problem2: { levels: [0,.9,1] } },
    { ...range(1,1,"all"), problem2: { levels: [1] } }]) {
    const cfg = { materials: {}, optimization: structuredClone(old) };
    assert.deepEqual(plain(LocalFraction.snapshot(cfg.optimization)), old);
    assert.equal(LocalFraction.fixedPure(cfg.optimization), old.v_min === 1);
    LocalFraction.applyDomain(cfg, domain(0, .8, true));
    assert.equal(cfg.materials.porosity_reference_fraction, old.v_max);
    LocalFraction.applyDomain(cfg, domain(0, .4, false));
    assert.equal(cfg.materials.porosity_reference_fraction, old.v_max);
  }
  assert.equal(LocalFraction.porosityReference({ optimization: range(0,0) }), .8);
  assert.equal(LocalFraction.porosityReference({ optimization: domain(0,.63) }), .8);
  assert.equal(LocalFraction.porosityReference({ optimization: domain(), materials: {porosity_reference_fraction:.5} }), .5);
});

test("editing a limit keeps interior levels that fit and shows when a custom level falls outside the range", () => {
  const adjust = bounds => plain(LocalFraction.adjustLevels(original, bounds));
  assert.deepEqual(adjust(range(0.2, 0.65)), { levels: [0, 0.2, 0.36, 0.65], removed: [] });
  assert.deepEqual(adjust(range(0.2, 0.65, "all")), { levels: [0.2, 0.36, 0.65], removed: [] });
  assert.deepEqual(adjust(range(0.4, 0.65)), { levels: [0, 0.4, 0.65], removed: [0.36] });
  assert.deepEqual(adjust(range(0.36, 0.65)), { levels: [0, 0.36, 0.65], removed: [] });
  assert.deepEqual(adjust(range(0, 0)), { levels: [0], removed: [0.36] });
  assert.deepEqual(adjust(range(0.5, 0.5)), { levels: [0, 0.5], removed: [0.36] });
  assert.deepEqual(adjust(range(0.5, 0.5, "all")), { levels: [0.5], removed: [0.36] });
  assert.deepEqual(adjust(range(1, 1)), { levels: [0, 1], removed: [0.36] });
  assert.deepEqual(adjust(range(1, 1, "all")), { levels: [1], removed: [0.36] });
  const explicit = { ...range(0.2, 0.72), problem2: { levels: [0, 0.36, 0.72] } };
  assert.deepEqual(plain(LocalFraction.adjustLevels(explicit, range(0.36, 0.8))), { levels: [0, 0.36, 0.8], removed: [] });
});

test("discrete levels use percentages in the form and fractions in the payload", () => {
  const read = (value, bounds) => plain(LocalFraction.readLevels(value, bounds));
  assert.equal(LocalFraction.levelsEntry([0, 0.072, 0.8]), "0, 7.2, 80");
  assert.deepEqual(read("0, 36, 72", range(0.2, 0.72)), { levels: [0, 0.36, 0.72] });
  assert.deepEqual(read("20 36 72", range(0.2, 0.72, "all")), { levels: [0.2, 0.36, 0.72] });
  assert.deepEqual(read("0", range(0, 0)), { levels: [0] });
  assert.deepEqual(read("0, 81, 100", range(0.81, 1)), { levels: [0, 0.81, 1] });
  assert.match(read("0, 100.01", range(0, 1)).error, /0 to 100%/);
  assert.match(read("0, 36, 72", range(0.2, 0.72, "all")).error, /local minimum/);
  assert.match(read("20, 20, 72", range(0.2, 0.72, "all")).error, /once each/);
  assert.match(read("0, 15, 72", range(0.2, 0.72)).error, /within the local range/);
  assert.match(read("0, 36, 61", range(0.2, 0.72)).error, /local maximum/);
});

test("only exactly 100% is pure diamond in forms, cell readings and result percentages", () => {
  const composite = 1 - Number.EPSILON / 2;
  const entry = LocalFraction.entry(composite);
  assert.notEqual(entry, "100");
  assert.equal(LocalFraction.parse({ min: "0", max: entry, mode: "filled" }).v_max, composite);
  assert.deepEqual(plain(LocalFraction.readLevels(`0, ${entry}, 100`, range(0, 1))).levels, [0, composite, 1]);
  assert.match(LocalFraction.readLevels(`0, ${entry}`, range(0, 1)).error, /local maximum/);
  assert.equal(LocalFraction.percent(composite), "<100%");
  assert.equal(LocalFraction.percent(1), "100%");
  const { fieldReading, phaseLabel } = vm.runInNewContext(fraction + "\n" + source("app.js") + "\n({fieldReading, phaseLabel})", {
    document: { addEventListener() {} }, matchMedia: () => ({ matches: true }),
  });
  assert.equal(fieldReading("vd_phys", composite), `${entry}%`);
  assert.equal(fieldReading("vd_phys", 1), "100% · pure diamond");
  assert.equal(phaseLabel({ phase: "endpoint", beta_proj: 0 }), "pure-material search");
});

test("verified actuals and recorded limits use separate rows and missing legacy values stay empty", () => {
  const render = vm.runInNewContext(fraction + "\n" + source("app.js") + "\nrenderFinalLocalFraction", {
    document: { addEventListener() {} }, matchMedia: () => ({ matches: true }),
  });
  const dl = rows => JSON.stringify(rows);
  const stats = { minimum: 0, maximum: 0.51, minimum_positive: 0.2, mean: 0.14, has_zero: true,
    allowed_min: 0.2, allowed_max: 0.65, min_mode: "filled", within_bounds: true };
  const verified = render(stats, dl);
  assert.match(verified, /"Actual minimum","0%"/);
  assert.match(verified, /"Actual maximum","51%"/);
  assert.match(verified, /"Smallest positive fraction","20%"/);
  assert.match(verified, /"Allowed range","0% or 20%–65%"/);
  assert.match(render(stats, dl, [0.2, 0.65]), /"Allowed range","20%–65%"/);
  assert.match(verified, /Within limits/);
  const inserts = { ...stats, allowed_max: 1, composite_v_max: .8, allow_pure_diamond: true };
  assert.match(render(inserts, dl), /0% or 20%–80% or 100%/);
  assert.match(render(inserts, dl, [.2, .4, 1]), /20%–80% or 100%/);
  assert.match(render(inserts, dl), /Allowed at 100%/);
  assert.equal(LocalFraction.describe(domain(0, 0, true)), "0% or 100%");
  assert.equal(LocalFraction.describe(range(1, 1, "all")), "100%");
  assert.match(render(null, dl), /statistics are unavailable/);
  assert.match(render({ minimum: 0, maximum: 0, minimum_positive: null }, dl), /"Smallest positive fraction","—"/);
  assert.match(render({ minimum: 0, maximum: 0 }, dl), /"Allowed range","—"/);
});

test("the minimum available recipe gates an exact budget and advises on estimated capacity", () => {
  const { minimumLoading } = vm.runInNewContext(source("budget_range.js") + "\nBudgetRange");
  const check = values => plain(minimumLoading(values));
  const exact = { eligible: 100, lowest: 0.2, vMax: 0.65, budget: 10 };
  assert.match(check(exact).message, /requires 20 mm³/);
  assert.equal(check(exact).insufficient, true);
  assert.deepEqual(check({ ...exact, budget: 20 }), {});
  assert.deepEqual(check({ ...exact, lowest: 0 }), {});
  const estimate = check({ ...exact, estimated: true });
  assert.match(estimate.message, /estimated minimum/);
  assert.equal(estimate.insufficient, undefined);
  const ratio = check({ eligible: null, lowest: 0.2, vMax: 0.8, fractionOfMax: 0.1 });
  assert.equal(ratio.insufficient, true);
  assert.match(ratio.message, /25% of full loading/);
});

test("a verified zero-budget design reports zero use and omits a zero-denominator gain", () => {
  const script = `
    S.cfg = { materials: { rho_d: 3510 }, optimization: { v_max: 0,
      problem2: { continuous_iter: 1, beta_schedule: [], iter_per_beta: 1 } } };
    S.st = { mode: "problem2", status: "done", pre: { V_hs_mm3: 100, V_budget_mm3: 0,
      T_max_Cu: 360, T_max_vmax: 360, T_KS_Cu: 361, T_KS_vmax: 361 },
      summary: { verified_final: { V_dia_mm3: 0, T_max: 360, T_KS: 361, constraint_satisfied: true } } };
    let tiles;
    paintKPIs = value => { tiles = value; };
    renderKPIs();
    tiles[2];`;
  const result = vm.runInNewContext(source("budget_range.js") + "\n" + source("app.js") + script, {
    window: {}, document: { addEventListener() {} }, matchMedia: () => ({ matches: true }),
  });
  assert.match(result.value, /✓ 0<small>mm³/);
  assert.match(result.sub, /verified/);
  assert.equal(result.gauge, null);
});

test("a pending P1 recipe becomes active in both run and CHT payloads when inserts are enabled", () => {
  const nodes = new Map();
  const context = vm.createContext({ document: {
    addEventListener() {},
    querySelector(key) {
      if (!nodes.has(key)) nodes.set(key, { classList: { toggle() {} }, setAttribute() {}, dataset: {} });
      return nodes.get(key);
    },
  }, matchMedia: () => ({ matches: true }) });
  vm.runInContext(fraction + "\n" + source("app.js") + `
    S.cfg = { optimization: { ...${JSON.stringify(domain())}, problem2: { levels: [0,.4,.8] } }, output: { quantize_levels: [.4] } };
    changed = () => {};`, context);
  const run = script => vm.runInContext(script, context);
  assert.equal(run('Object.hasOwn(localOptimization(), "quantize_levels")'), false);
  run('editProblem1Levels("100")');
  assert.match(run("localFractionError()"), /Problem 1 default levels/);
  assert.deepEqual(plain(run("S.cfg.output.quantize_levels")), [.4]);
  run('editLocalFraction("pure", true)');
  assert.equal(run("localFractionError()"), "");
  assert.deepEqual(plain(run("S.cfg.output.quantize_levels")), [1]);
  assert.deepEqual(plain(run("localOptimization()")), {
    ...domain(0,.8,true), quantize_levels: [1], problem2: { levels: [0,.4,.8,1] },
  });
  run('editLocalFraction("pure", false)');
  assert.match(run("localFractionError()"), /Problem 1 default levels/);
  run('editProblem1Levels("")');
  assert.match(run("localFractionError()"), /Enter the default recipe levels/);
  run('editProblem1Levels("0, 40, 80")');
  assert.equal(run("localFractionError()"), "");
  assert.deepEqual(plain(run("localOptimization().quantize_levels")), [0, .4, .8]);
});

test("result legends and manufacturing labels distinguish pure inserts from the composite scale", () => {
  const evaluate = vm.runInNewContext(fraction + "\n" + source("app.js") + `
    S.cfg = { optimization: { v_max: .6 } };
    S.runConfig = { optimization: { v_max: 1, composite_v_max: .8, allow_pure_diamond: true } };
    ({diamondLegend, recipeLabel})`, {
    document: { addEventListener() {}, documentElement: { getAttribute: () => "light" } },
    matchMedia: () => ({ matches: true }),
  });
  const legend = evaluate.diamondLegend([.15, 1], .15);
  assert.match(legend, /15%.*80%.*100% pure diamond/s);
  assert.doesNotMatch(evaluate.diamondLegend([.95, 1], .95), /linear-gradient/);
  assert.equal(evaluate.recipeLabel("1.0"), "Pure diamond · 100%");
  assert.equal(evaluate.recipeLabel("0"), "Pure copper · 0%");
  assert.equal(evaluate.recipeLabel("0.8"), "Composite · 80%");
});
