const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const runtime = vm.createContext({});
for (const file of ["cad_views.js", "preview3d.js", "cad_setup_table.js", "cad_cases.js", "transient_trace.js"]) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../gui/static", file), "utf8"), runtime);
}
const cad = vm.runInContext("CadViews", runtime);
const preview = vm.runInContext("Preview3D", runtime);
const table = vm.runInContext("CadSetupTable", runtime);

test("STEP part search matches names, role labels and material-card text", () => {
  const query = table.searchTerms(" SiC  chip  Carbide ");
  assert.equal(table.matchesPart(query, "U_SiC_Die_12", "chip", "4H Carbide — datasheet"), true);
  assert.equal(table.matchesPart(query, "U_SiC_Die_12", "fixed", "4H Carbide — datasheet"), false);
  assert.equal(table.matchesPart(table.searchTerms("unassigned"), "Solid 2", null, ""), true);
  assert.equal(table.matchesPart(table.searchTerms("   "), "Solid 2", null, ""), true);
});
const parts = { 1: { role: "heatsink" }, 2: { role: "fixed" } };
const mesh = {
  points: [[0,0,0], [1,0,0], [0,1,0], [0,0,1], [0,0,-1], [0,0,100], [1,0,100], [0,1,100]],
  cells: [[0,1,2,3], [0,2,1,4]],
  zone: [3,3],
  faces: [[0,1,3], [0,1,4], [5,6,7]],
  entity: [1,1,2],
  face_cells: [0,1,2],
};

test("STEP threshold exposes internal tetrahedral interfaces and drops shared filled faces", () => {
  const exposed = cad.surface(mesh, parts, { vd_phys: [0.5, 0] }, 0.15, 0.5, new Set([2]), "hidden");
  assert.equal(exposed.cellCount, 1);
  assert.equal(exposed.faces.length, 4);
  assert.ok(exposed.faces.some(face => face.p.every(point => point[2] === 0)));
  assert.ok(exposed.faces.every(face => face.t === 1));
  const inclusive = cad.surface(mesh, parts, { vd_phys: [0.5, 0.25] }, 0.15, 0.5, new Set([2]), "hidden");
  assert.equal(inclusive.cellCount, 2);
  assert.equal(inclusive.faces.length, 6);
  assert.ok(inclusive.faces.every(face => !face.p.every(point => point[2] === 0)));
});

test("a named fixed cover can be removed, ghosted, or shown without changing the design", () => {
  const ids = cad.covers([{ id: 1, name: "Pin plate" }, { id: 2, name: "S02_Al_Manifold_Cover" }], parts);
  assert.ok(ids.has(2));
  const fields = { vd_phys: [0.5, 0] };
  const hidden = cad.surface(mesh, parts, fields, 0.15, 0.5, ids, "hidden");
  const translucent = cad.surface(mesh, parts, fields, 0.15, 0.5, ids, "translucent");
  const solid = cad.surface(mesh, parts, fields, 0.15, 0.5, ids, "solid");
  assert.equal(hidden.faces.length, 4);
  assert.equal(translucent.faces.find(face => face.entity === 2).alpha, 0.22);
  assert.equal(solid.faces.find(face => face.entity === 2).alpha, 1);
  assert.equal(hidden.faces[0], translucent.faces[0]);
});

test("the default section crosses the filled copper even when the assembly extends far above it", () => {
  const slice = cad.defaultTopSection(mesh, [0.5, 0]);
  const cut = cad.section(mesh, [0, 1, 2], slice.position, slice.coordinate);
  assert.ok(cut.value > 0 && cut.value < 1);
  assert.ok(cut.polygons.some(polygon => polygon.cell === 0));

  const thinMesh = { ...mesh, points: mesh.points.map((p, i) => i < 5 ? [p[0], p[1], p[2] * 0.01] : p) };
  const thin = cad.defaultTopSection(thinMesh, [0.5, 0]);
  assert.ok(thin.coordinate > 0 && thin.coordinate < 0.01);
  assert.ok(cad.section(thinMesh, [0, 1, 2], thin.position, thin.coordinate).polygons.some(p => p.cell === 0));
});

test("vertical rotation passes upside down and completes a full revolution", () => {
  const camera = new preview.Camera();
  const initial = camera.matrix();
  camera.orbit(0, 200, 400);
  const flipped = camera.matrix();
  for (const i of [1,2,4,5,7,8]) assert.ok(Math.abs(initial[i] + flipped[i]) < 1e-10);
  camera.orbit(0, 200, 400);
  assert.ok(camera.matrix().every((value, i) => Math.abs(value - initial[i]) < 1e-10));
  camera.orbit(100, 0, 400, true);
  assert.ok(Math.abs(camera.matrix()[1] - initial[1]) > 0.1);
  const identity = [1,0,0, 0,1,0, 0,0,1];
  const scene = { center: [0,0,0], radius: 1 };
  const near = preview.project([0.5,0,0.5], scene, identity, 300, 400, 300);
  const far = preview.project([0.5,0,-0.5], scene, identity, 300, 400, 300);
  assert.ok(near[0] > far[0] && near[2] < far[2]);
});

test("STEP setup highlights a solid through its neighbors and filters the visible roles", () => {
  const assembly = { ...mesh, faces: [[0,1,3], [5,6,7]], entity: [1,2], face_cells: undefined };
  const selected = cad.configurationSurface(assembly, parts, { selected: 1, roleFilter: "all", opacity: 0.5 });
  assert.equal(selected.faces[0].color, "selected");
  assert.equal(selected.faces[0].highlighted, true);
  assert.equal(selected.faces[1].highlighted, false);
  assert.ok(selected.faces[0].alpha > selected.faces[1].alpha);
  assert.equal(selected.edges.length, 3);
  const filtered = cad.configurationSurface(assembly, parts, { selected: 1, roleFilter: "fixed", opacity: 0.5 });
  assert.equal(filtered.faces.length, 1);
  assert.equal(filtered.faces[0].entity, 2);
  assert.equal(filtered.faces[0].alpha, 0.5);
  assert.deepEqual(selected.bbox, filtered.bbox);
});

test("the setup camera pans and shows matching orthographic coordinates at different depths", () => {
  const camera = new preview.Camera();
  const scene = { center: [0, 0, 0], radius: 1 };
  const at = point => preview.project(point, scene, camera.matrix(), 300, 400, 300, camera);
  camera.setView("top");
  const before = at([0.5, 0, 0.5]);
  assert.equal(before[0], at([0.5, 0, -0.5])[0]);
  camera.pan(20, -15);
  assert.equal(at([0.5, 0, 0.5])[0], before[0] + 20);
  assert.equal(at([0.5, 0, 0.5])[1], before[1] - 15);
  camera.setView("front");
  assert.ok(at([0, 0, 0.5])[1] < at([0, 0, -0.5])[1]);
  camera.setView("side");
  assert.ok(at([0.5, 0, 0])[2] < at([-0.5, 0, 0])[2]);
  camera.reset();
  assert.equal(camera.orthographic, false);
  assert.equal(camera.panOffset.join(), "0,0");
});

test("switching the setup projection keeps the camera pose and zoom", () => {
  const camera = new preview.Camera();
  camera.setView("front");
  camera.pan(27, -14);
  camera.zoom = 1.25;
  const orientation = camera.matrix();
  const scene = { center: [0, 0, 0], radius: 1 };
  const xAt = y => preview.project([0.5, y, 0], scene, camera.matrix(), 300 * camera.zoom, 400, 300, camera)[0];
  assert.equal(xAt(-0.5), xAt(0.5));
  camera.setProjection("perspective");
  assert.ok(xAt(-0.5) > xAt(0.5));
  assert.deepEqual(camera.matrix(), orientation);
  assert.equal(camera.panOffset.join(), "27,-14");
  assert.equal(camera.zoom, 1.25);
  camera.setProjection("orthographic");
  assert.equal(xAt(-0.5), xAt(0.5));
});

test("changing composite mode keeps the common material values and drops inapplicable fields", () => {
  const particles = { k_Cu: 390, k_d: 1800, d_um: 100, R_dc: 1e-8, rho_Cu: 8960, rho_d: 3510 };
  const part = { role: "heatsink", composite_model: "particles", material: { ...particles } };
  part.material.k_d = 1715;
  table.setCompositeModel(part, "sample");
  assert.deepEqual(part.material, { k_Cu: 390, k_d: 1715, rho_Cu: 8960, rho_d: 3510 });
  assert.deepEqual(Object.keys(table.materialFields(part, { heatsink: particles })),
    ["k_Cu", "k_d", "rho_Cu", "rho_d", "k_sample", "v_sample"]);
  part.material.k_sample = 470;
  part.material.v_sample = 0.3;
  table.setCompositeModel(part, "lfa_table");
  assert.deepEqual(Object.keys(table.materialFields(part, { heatsink: particles })),
    ["k_Cu", "k_d", "rho_Cu", "rho_d", "lfa_table"]);
  assert.deepEqual(part.material, { k_Cu: 390, k_d: 1715, rho_Cu: 8960, rho_d: 3510 });
  part.lfa_table = [[0.2, 470]];
  table.setCompositeModel(part, "dem");
  assert.equal(part.lfa_table, undefined);
  assert.equal(part.material.k_d, 1715);
  table.setCompositeModel(part, "particles");
  assert.deepEqual(part.material, { k_Cu: 390, k_d: 1715, rho_Cu: 8960, rho_d: 3510 });
  assert.equal(table.materialFields(part, { heatsink: particles }).k_d, 1800);
});

test("STEP material checks display LFA conductivity without a fitted filler value", () => {
  const rows = [];
  runtime.document = { createElement: () => ({ style: {} }) };
  const view = vm.runInContext("CadCases", runtime);
  view.materialCard({ replaceChildren() {}, append(node) { rows.push(node.textContent); } }, {
    materials: [{ id: 2, ok: true, kd_eff: null, kappa_vmax: 486.7 }], issues: [],
  });
  assert.equal(rows[1], "Solid 2 · LFA table · κ(v_max) 487 W/mK");
  view.materialCard({ replaceChildren() {}, append(node) { rows.push(node.textContent); } }, {
    v_max: 1, materials: [{ id: 2, ok: true, kd_eff: 980, kappa_vmax: 1715 }], issues: [],
  });
  assert.equal(rows.at(-1), "Solid 2 · Pure diamond k 1715 W/mK at 100%");
});

test("transient chart marks the verified time window peak and uses mean step power", () => {
  const view = vm.runInContext("TransientTrace", runtime);
  const chart = view.render({
    t_s: [0.01, 0.02], T_max_K: [420, 400], T_KS_K: [421, 401],
    power_scale: [0, 0], step_power_scale: [3, 0], energy_in_J: 1, energy_stored_J: 0.5,
  }, { t_peak_s: 0.02 }, (value, decimals) => value.toFixed(decimals), () => "");
  assert.match(chart, /verified peak 400.00 K at t = 20 ms/);
  assert.match(chart, /<tr><td>10 ms<\/td><td>3.00<\/td>/);
});

test("a selected cold plate shows the contact temperature face only on the visible side", () => {
  const contactMesh = { ...mesh, entity: [1, 2, 2], interfaces: [[0, 1, 2, 0, 1]] };
  const thermal = cad.scalarSurface(contactMesh, new Set([1]), [350, 360, 370], () => 1);
  assert.equal(thermal.faces.length, 2);
  assert.ok(thermal.faces.every(face => face.entity === 1 && face.value === 350));
  const together = cad.scalarSurface(contactMesh, new Set([1, 2]), [350, 360, 370], () => 1);
  assert.equal(together.faces.length, 3);
});

test("STEP material picking selects the frontmost triangle in both projections", () => {
  const scene = {center:[0,0,0], radius:2};
  const faces = [-1,1].map(z => ({entity:z,p:[[-1,-1,z],[1,-1,z],[0,1,z]]}));
  for (const orthographic of [false,true]) {
    const camera = {zoom:1,orthographic,matrix:()=>[1,0,0,0,1,0,0,0,1],panOffset:[20,10]};
    const hit = (x,y) => preview.Renderer.prototype.pick.call(scene,faces,camera,400,400,x,y);
    assert.equal(hit(220,199),1);
    assert.equal(hit(0,0),undefined);
  }
});
