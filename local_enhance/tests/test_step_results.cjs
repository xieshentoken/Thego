const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const app = fs.readFileSync(path.join(__dirname, "../gui/static/app.js"), "utf8");
const localFraction = fs.readFileSync(path.join(__dirname, "../gui/static/local_fraction.js"), "utf8");
const budget = fs.readFileSync(path.join(__dirname, "../gui/static/budget_range.js"), "utf8");
const cadCase = "step_test";
const anotherCase = "step_new";
const latestRun = "cases/step_test/results/cht-problem2/summary_problem2.json";

function config(vmax) {
  return {
    cad: { parts: {} },
    materials: { rho_d: 3500 },
    optimization: { v_max: vmax, problem1: { max_iter: 80 },
      problem2: { levels: [0, vmax], continuous_iter: 30, beta_schedule: [2, 4], iter_per_beta: 15 } },
  };
}

function workbench({ remembered, currentProject, projectRecords = [], caseRecords, resume, preview } = {}) {
  const requests = [], controls = new Map(), storage = new Map();
  if (remembered) storage.set("cw-last-case", remembered);
  if (currentProject) storage.set("cw-last-project", currentProject);
  const runtime = vm.createContext({
    structuredClone,
    window: {},
    matchMedia: () => ({ matches: true }),
    localStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    Option: function (label, value) { this.label = label; this.value = value; },
    document: {
      addEventListener() {},
      querySelector(selector) {
        if (!controls.has(selector)) controls.set(selector, { children: [], dataset: { state: "idle" },
          replaceChildren(...children) { this.children = children; } });
        return controls.get(selector);
      },
      querySelectorAll: () => [],
    },
    async fetch(url, options) {
      requests.push([url, options?.body]);
      let data;
      if (url === "/api/projects") data = projectRecords;
      else if (url === "/api/cases") data = caseRecords || [
        { case: "demo" }, { case: cadCase, name: "Test STEP" }, { case: anotherCase, name: "New STEP" },
      ];
      else if (url.startsWith("/api/cases/")) {
        const item = caseRecords?.find(record => record.case === url.split("/").at(-1));
        data = item ? { ...config(0.45), project_id: item.project_id } : config(0.45);
      }
      else if (url.startsWith("/api/cad/")) data = {};
      else if (url === "/api/preview" && preview) data = preview;
      else if (url === "/api/runs") data = [
        { case: "demo", path: "unrelated" },
        { case: cadCase, kind: "problem1-diagnostic", path: "diagnostic-record" },
        { case: cadCase, path: latestRun },
        { case: cadCase, path: "older" },
      ];
      else if (url === "/api/runs/open") data = resume ? await resume
        : { job: "loaded-job", case: cadCase, config: config(0.5) };
      else throw new Error(`Unexpected request ${url}`);
      return { ok: true, json: async () => data };
    },
  });
  vm.runInContext(localFraction + "\n" + budget + "\n" + app, runtime);
  vm.runInContext(`
    cadControls = { render() {}, showResults() {}, invalid: () => false, confirmLeave: async () => true };
    runsMenu = { close() {} };
    renderModeFields = renderSections = renderAll = renderRunbar = updateRunButton = stagger = () => {};
    poll = () => {};
    view3d = { setScene() {} };
    slice = { draw() {} };
  `, runtime);
  vm.runInContext(preview ? "renderMaterialCard = renderHero = renderKPIs = () => {};"
    : "refreshPreview = async () => {};", runtime);
  return { run: source => vm.runInContext(source, runtime), requests, storage };
}

test("STEP preview uses the selected problem and shows time steps before meshing", async () => {
  const preview = {
    cad: true, ready: true, solid_count: 2, analysis: { type: "transient", steps: 50 },
    manufacturing: { mesh_required: true, n_voxels: null, voxel_size_mm: [2, 3, 4] },
    warnings: ["RVE check: voxel pitch below required scale"],
  };
  const w = workbench({ preview });
  await w.run(`S.caseName = "${cadCase}"; S.mode = "problem1"; S.cfg = ${JSON.stringify(config(0.8))}; refreshPreview();`);
  const posted = w.requests.find(([url]) => url === "/api/preview");
  assert.equal(JSON.parse(posted[1]).mode, "problem1");
  assert.equal(w.run('$("#mesh-meta").textContent'), "2 STEP solids");
  assert.equal(w.run('$("#flux-meta").textContent'), "50 time steps");
  assert.match(w.run('$("#form-warn").textContent'), /voxel pitch/);
  w.run(`S.grid = { kind: "tetra", cells: Array(21) }; S.st = { pre: { n_voxels: 8 } }; renderFootMeta();`);
  assert.equal(w.run('$("#mesh-meta").textContent'), "21 tetrahedra · 8 run voxels");
});

test("Problem 2 converts percentages on the whole part and reports the eligible region separately", () => {
  const w = workbench();
  w.run(`S.mode = "problem2"; S.cfg = { geometry: { length_unit: "mm" }, optimization: {
    v_max: 0.5, problem2: { V_budget: { design_percent: 10 } },
  }, cad: { parts: { 1: { role: "heatsink", design_z_max_mm: 4 }, 2: { role: "chip" } } } };
  S.cadMetadata = { solids: [{ id: 1, volume_mm3: 160 }, { id: 2, volume_mm3: 12 }] };
  updateBudgetHint();`);
  const hint = () => w.run('$("#problem2-budget-range").textContent');
  const input = () => w.run('$("#problem2-budget").value');
  assert.equal(input(), "10");
  assert.match(hint(), /Design parts 160 mm³ · Budget 16 mm³ · Capacity available after meshing/);
  w.run(`S.runConfig = structuredClone(S.cfg); S.st = { pre: { V_hs_mm3: 80 }, status: "done" }; updateBudgetHint();`);
  assert.match(hint(), /20 vol% in eligible region · Capacity on last mesh 25 vol%/);
  w.run('S.cfg.optimization.problem2.V_budget = { design_percent: 30 }; updateBudgetHint();');
  assert.match(hint(), /Budget 48 mm³.*Budget does not constrain loading/);
  w.run('S.cfg.optimization.problem2.V_budget = { fraction_of_max: 0.25 }; updateBudgetHint();');
  assert.equal(input(), "6.25");
  assert.match(hint(), /Budget 10 mm³/);
  assert.equal(w.run("S.cfg.optimization.problem2.V_budget.fraction_of_max"), 0.25);
  w.run('S.cfg.optimization.problem2.V_budget = 32; updateBudgetHint();');
  assert.equal(input(), "20");
  assert.equal(w.run("S.cfg.optimization.problem2.V_budget"), 32);
});

test("selecting an imported case opens its latest result and preserves the editable setup", async () => {
  const w = workbench();
  await w.run(`selectCaseWithResults("${cadCase}")`);
  assert.equal(w.run("S.job"), "loaded-job");
  assert.equal(w.run("S.cfg.optimization.v_max"), 0.45);
  assert.equal(w.run("displayedConfig().optimization.v_max"), 0.5);
  assert.equal(w.storage.get("cw-last-case"), cadCase);
  assert.deepEqual(w.requests.filter(([url]) => url === "/api/runs/open"),
    [["/api/runs/open", JSON.stringify({ path: latestRun })]]);
  assert.ok(!w.requests.some(([url]) => url === "/api/run"));
});

test("blurring the percentage field does not re-render Run during a click", () => {
  const w = workbench();
  const events = w.run(`S.mode = "problem2"; S.cfg = { optimization: { problem2: { V_budget: 40 } } };
    const budget = { value: "10", dataset: { modeK: "vb" }, setAttribute() {}, classList: { toggle() {} } };
    let renders = 0;
    changed = updateRunButton = () => { renders++; };
    onFormInput({ target: budget, type: "input" });
    onFormInput({ target: budget, type: "change" });
    [renders, S.cfg.optimization.problem2.V_budget.design_percent];`);
  assert.deepEqual(Array.from(events), [1, 10]);
});

test("opening same-case history keeps the editing draft and uses the run snapshot for display", async () => {
  const w = workbench();
  await w.run(`selectCaseWithResults("${cadCase}")`);
  w.run("S.cfg.optimization.v_max = 0.4; cadControls.confirmLeave = async () => { throw new Error('Unexpected case switch'); };");
  await w.run(`openRun("${latestRun}")`);
  assert.equal(w.run("S.cfg.optimization.v_max"), 0.4);
  assert.equal(w.run("displayedConfig().optimization.v_max"), 0.5);
  assert.equal(w.requests.filter(([url]) => url === "/api/runs/open").length, 2);
});

test("cross-case history respects a cancelled switch and loads the destination's saved setup after confirmation", async () => {
  const w = workbench();
  await w.run(`selectCaseWithResults("${anotherCase}")`);
  w.run("S.cfg.optimization.v_max = 0.4; cadControls.confirmLeave = async () => false;");
  await w.run(`openRun("${latestRun}")`);
  assert.equal(w.run("S.caseName"), anotherCase);
  assert.equal(w.run('$("#case-select").value'), anotherCase);
  assert.equal(w.run("S.cfg.optimization.v_max"), 0.4);
  assert.equal(w.run("S.job"), null);
  w.run("cadControls.confirmLeave = async () => true;");
  await w.run(`openRun("${latestRun}")`);
  assert.equal(w.run("S.caseName"), cadCase);
  assert.equal(w.run("S.cfg.optimization.v_max"), 0.45);
  assert.equal(w.run("displayedConfig().optimization.v_max"), 0.5);
});

test("reload restores the selected STEP while a newly imported case waits for its first result", async () => {
  const w = workbench({ remembered: cadCase });
  await w.run("loadCases()");
  assert.equal(w.run("S.caseName"), cadCase);
  assert.equal(w.run("S.job"), "loaded-job");
  await w.run(`loadCases("${anotherCase}")`);
  assert.equal(w.run("S.caseName"), anotherCase);
  assert.equal(w.run("S.job"), null);
  assert.equal(w.requests.filter(([url]) => url === "/api/runs/open").length, 1);
});

test("a slow result response cannot replace the case selected while it was loading", async () => {
  let release;
  const resume = new Promise(resolve => { release = resolve; });
  const w = workbench({ resume });
  const previous = w.run(`selectCaseWithResults("${cadCase}")`);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(w.requests.some(([url]) => url === "/api/runs/open"));
  await w.run(`selectCaseWithResults("${anotherCase}")`);
  release({ job: "stale", case: cadCase, config: config(0.5) });
  await previous;
  assert.equal(w.run("S.caseName"), anotherCase);
  assert.equal(w.run("S.job"), null);
});

test("project restore filters cases and cross-project history changes scope only after confirmation", async () => {
  const w = workbench({
    currentProject: "beta",
    projectRecords: [{ id: "alpha", name: "Alpha" }, { id: "beta", name: "Beta" }, { id: "empty", name: "Empty" }],
    caseRecords: [
      { case: cadCase, name: "Same STEP", project_id: "alpha" },
      { case: anotherCase, name: "Same STEP", project_id: "beta" },
      { case: "legacy", name: "Legacy", project_id: null },
    ],
  });
  await w.run("loadCases(undefined, { restoreProject: true })");
  assert.equal(w.run("S.projectId"), "beta");
  assert.equal(w.run("S.caseName"), anotherCase);
  assert.equal(w.run('$("#case-select").children.length'), 1);
  assert.equal(w.run('$("#case-select").children[0].value'), anotherCase);
  assert.equal(w.run("Object.hasOwn(S.cfg, 'project_id')"), false);
  w.run("cadControls.confirmLeave = async () => false;");
  await w.run(`openRun("${latestRun}")`);
  assert.equal(w.run("S.projectId"), "beta");
  assert.equal(w.run("S.caseName"), anotherCase);
  w.run("cadControls.confirmLeave = async () => true;");
  await w.run(`openRun("${latestRun}")`);
  assert.equal(w.run("S.projectId"), "alpha");
  assert.equal(w.run("S.caseName"), cadCase);
  assert.equal(w.run("S.job"), "loaded-job");
  assert.equal(w.storage.get("cw-last-project"), "alpha");
  assert.equal(w.storage.get("cw-last-case:beta"), anotherCase);
  await w.run('selectProjectCase("empty")');
  assert.equal(w.run("S.caseName"), null);
  assert.equal(w.run('$("#case-select").children[0].label'), "No cases");
  assert.equal(w.run('$("#case-empty").hidden'), false);
  assert.equal(w.storage.get("cw-last-project"), "empty");
  await w.run('selectProjectCase(null)');
  assert.equal(w.run("S.caseName"), "legacy");
  assert.equal(w.storage.get("cw-last-project"), "");
});

test("a completed import in another project refreshes the catalog without changing the active case", async () => {
  const w = workbench({
    currentProject: "beta",
    projectRecords: [{ id: "alpha", name: "Alpha" }, { id: "beta", name: "Beta" }],
    caseRecords: [
      { case: cadCase, name: "Imported into Alpha", project_id: "alpha" },
      { case: anotherCase, name: "Active in Beta", project_id: "beta" },
    ],
  });
  await w.run("loadCases(undefined, { restoreProject: true })");
  await w.run(`loadCases("${cadCase}", { targetProject: "alpha" })`);
  assert.equal(w.run("S.caseName"), anotherCase);
  assert.equal(w.run("S.projectId"), "beta");
  assert.ok(!w.requests.some(([url]) => url === "/api/cases/" + cadCase));
});

test("historical and current Problem 1 runs display their respective verified constraints", () => {
  const w = workbench();
  w.run(`
    let tiles;
    paintKPIs = value => { tiles = value; };
    S.cfg = { materials: { rho_d: 3500 }, optimization: { v_max: 0.5, problem1: { max_iter: 80 } } };
    S.st = { status: "done", mode: "problem1", summary: { verified_final: {
      K_j: 358.435, T_KS: 358.434999, T_max: 359.196, V_dia_mm3: 3493.79, constraint_satisfied: true
    }}, pre: { K_j: 358.435, T_KS_Cu: 358.67, T_KS_vmax: 358.19,
      T_max_Cu: 359.47, T_max_vmax: 358.99, V_hs_mm3: 87891.96 }};
    renderKPIs();
  `);
  assert.match(w.run("tiles[2].value"), /✓/);
  assert.match(w.run("tiles[2].sub"), /T<sub>KS<\/sub>/);
  w.run(`Object.assign(S.st.summary.verified_final, {
    T_max_margin_K: -0.761, constraint_tolerance_K: 0.01, constraint_satisfied: false
  });
  renderKPIs();`);
  assert.match(w.run("tiles[2].value"), /✕/);
  assert.match(w.run("tiles[2].sub"), /T<sub>max<\/sub>/);
});

test("editing a local cap keeps the old budget on Design volume, including clipped grids",()=>{
  const w=workbench();
  w.run(`S.cfg={optimization:{v_max:0.5,problem2:{V_budget:{fraction_of_max:0.25}}},
    cad:{parts:{1:{role:"heatsink",design_z_max_mm:4}}}};
    S.cadMetadata={solids:[{id:1,volume_mm3:160}]};S.runConfig=structuredClone(S.cfg);
    S.st={pre:{V_hs_mm3:80},status:"done"};keepDiamondBudget({v_max:0.8});`);
  assert.equal(w.run("S.cfg.optimization.problem2.V_budget.design_percent"),6.25);
  w.run("S.runConfig=null;S.cfg.optimization.problem2.V_budget={fraction_of_max:0.25};keepDiamondBudget({v_max:0.8})");
  assert.equal(w.run("S.budgetNeedsInput"),true);
});
