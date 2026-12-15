const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

test("recipe panel submits the edited grades from a saved run and handles legacy results", async () => {
  const elements = {levels: {}, location: {}}, button = {}, table = {}, note = {};
  const rows = [];
  const body = {
    replaceChildren() { rows.length = 0; },
    insertRow() {
      const cells = [];
      rows.push(cells);
      return {insertCell() { const cell = {append(link) { this.link = link; }}; cells.push(cell); return cell; }};
    }
  };
  let submit, sent, followed;
  const form = {elements, querySelector: () => button, addEventListener: (_, handler) => { submit = handler; }};
  const root = {querySelector: s => ({form, tbody: body, table, "[role=status]": note})[s]};
  const ctx = vm.createContext({window: {}, document: {createElement: () => ({})}});
  for (const file of ["local_fraction.js", "recipe_studies.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../gui/static", file), "utf8"), ctx);
  }
  const levels = [0, .4, .8];
  const config = {optimization: {v_min: 0, v_max: .8, v_min_mode: "filled", problem2: {levels}}};
  const saved = {id: "source", mode: "problem2", summary: {
    execution: {location: "colab"}, continuous_design: {}, verified_final: {quantized_to: levels}}};
  const comparison = {continuous: {T_max: 310, V_dia_mm3: 4},
    schemes: [{default: true, levels, T_max: 311, V_dia_mm3: 3.8, passed: true, path: "saved"}]};
  const panel = ctx.window.RecipeStudies.mount(root, {
    api: async () => comparison,
    post: async (url, data) => { sent = [url, JSON.parse(JSON.stringify(data))]; return {cloud: "cloud-job"}; },
    followCloud: job => { followed = job; },
  });
  panel.update(saved, config);
  await panel.refresh();
  assert.equal(elements.levels.value, "0, 40, 80");
  assert.equal(elements.location.value, "colab");
  assert.equal(rows[0][1].textContent, "36.850");
  assert.equal(rows[1][3].textContent, "Pass");
  elements.levels.value = "0, 90";
  await submit({preventDefault() {}});
  assert.equal(sent, undefined);
  elements.levels.value = "0, 20, 40, 60, 80";
  await submit({preventDefault() {}});
  assert.deepEqual(sent, ["/api/jobs/source/recipes", {levels: [0, .2, .4, .6, .8], location: "colab"}]);
  assert.equal(followed, "cloud-job");
  panel.update({id: "legacy", summary: {}}, config);
  assert.equal(form.hidden, true);
  assert.match(note.textContent, /no saved continuous field/);
});

test("recipe generation follows the local cap, independent of the volume budget", () => {
  const ctx = vm.createContext({window: {}});
  for (const file of ["local_fraction", "study_branches", "recipe_studies"])
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../gui/static", file+".js"), "utf8"), ctx);
  const domain = {v_min: 0, v_max: .8, composite_v_max: .8, problem2: {V_budget: {design_percent:12.5}}};
  const generate = ctx.window.RecipeStudies.generate;
  assert.equal(generate(domain,20),"0, 20, 40, 60, 80");
  assert.equal(generate({...domain, composite_v_max:.65},20),"0, 20, 40, 60, 65");
  assert.equal(generate({...domain, allow_pure_diamond:true, v_max:1},40),"0, 40, 80, 100");
  assert.throws(()=>generate(domain,.0001), /256/);
  assert.match(vm.runInContext("StudyBranches.warning({v_max:.8}, .5)",ctx),/above 50%/);
  assert.equal(vm.runInContext("StudyBranches.warning({v_max:.5}, .5)",ctx),"");
});
