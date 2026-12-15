const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

function moduleFrom(file, name) {
  const code = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  return vm.runInNewContext(code + "\n" + name);
}

const materials = moduleFrom("gui/static/mechanical_materials.js", "MechanicalMaterials");
const library = moduleFrom("plugin/thermal_registry/static/library.js", "MaterialLibrary");

test("a revision label distinguishes both certificate and revision without the supplier path", () => {
  const path = "a-long-supplier-name/coa-47121-2026-07-07";
  assert.equal(library.revisionLabel(path+"@13"), "Rev. 13 · COA 47121 · 2026-07-07");
  assert.notEqual(library.revisionLabel(path+"@1"), library.revisionLabel(path+"@2"));
  assert.equal(library.revisionLabel("legacy/document"),"document");
});

test("material property table preserves zero, row identity and one header per property", () => {
  const rows = [{fraction:0,K:293.15,E_GPa:110,nu:0.34,cte_ppm:16.5}, {fraction:1,K:300}];
  const table = materials.table(rows,String);
  assert.equal((table.match(/<th scope="col">/g) || []).length, 5);
  assert.equal((table.match(/<input /g) || []).length, 10);
  assert.match(table, /value="0" id="tm-fraction0"/);
  assert.match(table, /value="300" id="tm-K1"/);
  assert.match(table, /value="" id="tm-E_GPa1"/);
  assert.match(table, /aria-label="Remove property row 2"/);
});

test("the source switch only reveals controls for the chosen action", () => {
  const props = {cards:{},button:id=>id,select:()=>"",inStudy:true};
  for(const mode of ["library","custom","step"]) {
    const html=materials.source({...props,mode});
    assert.equal((html.match(/aria-pressed="true"/g)||[]).length,1);
    assert.equal(/id="tm-from-library"[^>]* hidden/.test(html),mode!=="library");
    assert.equal(/id="tm-from-step" hidden/.test(html),mode!=="step");
  }
  const cards=materials.source({...props,mode:"library",inStudy:false});
  assert.ok(cards.includes("apply-card") && !cards.includes("step-card"));
});
