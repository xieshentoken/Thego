"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function tutorial() {
  const saved = new Map([["cw-lessons-done", '["welcome"]']]);
  const context = vm.createContext({
    window: {}, document: {addEventListener() {}},
    localStorage: {getItem: k => saved.get(k), setItem: (k, v) => saved.set(k, v)},
    setTimeout: fn => fn(), fmt: (value, digits) => value.toFixed(digits),
  });
  for (const file of ["tutorial_detail.js", "tutorial_rx.js", "tutorial.js"]) {
    const script = fs.readFileSync(path.join(__dirname, "../gui/static", file), "utf8");
    assert.doesNotMatch(script, /\p{Script=Han}/u, file);
    vm.runInContext(script, context);
  }
  return vm.runInContext("({tracks: LEARN_TRACKS, guide: ThegoGuide, learn: Learn, doneSet, coach: Coach, api: window.Tutorial, begin() {guided = true;} })", context);
}

test("Learn retains quick links and every theory lesson illustrates a calculation", () => {
  const {tracks} = tutorial();
  const all = Object.values(tracks).flat();
  const ids = new Set(all.map(l => l.id));
  assert.equal(ids.size, all.length);
  for (const chapter of all) {
    const html = chapter.html();
    assert.doesNotMatch(html, /undefined|NaN|[0-9]{12}%/);
    for (const [,id] of html.matchAll(/(?:data-act="lesson:|data-lesson=")([^"]+)"/g)) assert.ok(ids.has(id), id);
  }
  assert.ok(tracks.quick.find(l => l.id === "glossary").html().includes("gl-search"));
  assert.ok(tracks.quick.find(l => l.id === "first").html().includes("quickstart"));
  assert.equal(tracks.detail.length, 18);
  for (const chapter of tracks.detail.slice(0, -1)) {
    const html = chapter.html();
    for (const marker of ['role="img" aria-label=', "<figcaption>", "tg-math", "tg-action", "Worked example"]) {
      assert.ok(html.includes(marker), chapter.id + " missing " + marker);
    }
    assert.doesNotMatch(html, /(?:https?:|data-act="quickstart|<script)/);
  }
});

test("a completed chapter advances in its own track and retains earlier progress", () => {
  const {tracks, learn, doneSet} = tutorial();
  const seen = [];
  learn.show = id => seen.push(id);
  learn.track = "detail";
  learn.act("complete:detail-project");
  assert.ok(doneSet().has("welcome"));
  assert.ok(doneSet().has("detail-project"));
  assert.deepEqual(seen, [tracks.detail[1].id]);
  learn.act("complete:first");
  assert.ok(!doneSet().has("first"));
  learn.act("complete:" + tracks.detail.at(-1).id);
  assert.equal(seen.at(-1), tracks.detail.at(-1).id);
});

test("the example applies the reduction to temperature rise", () => {
  const {guide, tracks} = tutorial();
  assert.equal(guide.reduction, 1);
  const limits = tracks.detail.find(l => l.id === "detail-limits").html();
  assert.match(limits, /id="learn-reduction"[^>]*value="1"/);
  assert.match(limits, /1%\s*→\s*Target 64\.6 °C/);
  assert.match(tracks.quick.find(l => l.id === "problems").html(), /1% sets a 64\.6 °C limit/);
  assert.match(guide.riseExample(0).text, /65\.0 °C/);
  assert.match(guide.riseExample(5).text, /63\.0 °C/);
  assert.match(guide.riseDiagram(5), /width="361"/);
  assert.match(guide.riseDiagram(6), /Target 62\.6 °C/);
  assert.match(guide.riseExample(20).text, /57\.0 °C/);
});

test("guided results report verified Tmax, do not mark a failed run as completed", () => {
  const {api, begin, coach, doneSet} = tutorial();
  let message;
  coach.start = steps => { message = steps[0].body; };
  begin();
  api.onRunFinished({status: "error"});
  assert.equal(message, undefined);
  assert.ok(!doneSet().has("first"));
  begin();
  api.onRunFinished({status: "done", pre: {T_max_Cu: 338.15, T_KS_Cu: 340},
    summary: {verified_final: {T_max: 336.15, T_KS: 337.25, V_dia_mm3: 92.8}}});
  assert.match(message, /63\.00 °C/);
  assert.match(message, /-2\.00 K/);
  assert.ok(doneSet().has("first"));
});

test("the English N001-RX walkthrough explains the precheck, the recipe comparison and its scope", () => {
  const {tracks} = tutorial();
  const rx = tracks.detail.at(-1);
  assert.equal(rx.id, "detail-rx");
  for (const track of [tracks.quick, tracks.detail]) assert.match(track[0].html(), /data-lesson="detail-rx"/);
  const html = rx.html();
  assert.doesNotMatch(html, /https?:|data-act=|<script/);
  const pages = [...html.matchAll(/<section aria-label="([^"]+)"[^>]*>([\s\S]*?)<\/section>/g)];
  assert.equal(pages.length, 10);
  for (const [,title,body] of pages) {
    assert.ok(html.includes(" · " + title + "</option>"));
    assert.match(body, /<figcaption>[^<]+<\/figcaption>/);
    assert.match(body, /data-rx-zoom/);
  }
  const images = [...html.matchAll(/src="\/static\/n001-rx\/([\w-]+\.png)" alt="[^"]+"/g)];
  assert.equal(new Set(images.map(m => m[1])).size, 13);
  for (const [,file] of images) {
    const bytes = fs.readFileSync(path.join(__dirname, "../gui/static/n001-rx", file));
    assert.equal(bytes.subarray(0, 8).toString("hex"), "89504e470d0a1a0a");
    assert.ok(bytes.readUInt32BE(16) >= 300 && bytes.readUInt32BE(20) >= 200);
  }
  assert.match(pages[3][2], /Enter <b>1<\/b> in <b>Reduction of copper temperature rise/);
  assert.match(pages[3][2], /<details[^>]*>[\s\S]*archived 5% target[\s\S]*targets\.png[\s\S]*<\/details>/);
  assert.match(pages[4][2], /0\.99 × \(84\.16869 − 25\) ≈ 83\.577/);
  assert.match(pages[5][2], /Problem 1<\/b> and enter[\s\S]*Problem 2<\/b> and enter the same five values/);
  assert.match(pages[6][2], /75%\?[\s\S]*full 80% composite limit/);
  assert.match(pages[5][2], /83\.577 − 83\.515 ≈ 0\.062 K of headroom/);
  assert.match(pages[5][2], /83\.538 °C, leaving 0\.039 K/);
  assert.match(pages[5][2], /Reuse keeps the saved constraint/);
  assert.match(pages[9][2], /P1 · 1% precheck<\/th><td>83\.515<\/td><td>—<\/td><td>Pass · 0\.062 K left/);
  assert.match(html, /83\.604<\/td><td>92\.41055<\/td><td>Pass/);
  assert.match(html, /83\.600<\/td><td>92\.60394<\/td><td>Pass/);
  assert.match(html, /83\.825 °C in coupled OpenFOAM[\s\S]*three-grade layout only/);
});

test("the N001-RX practice screen distinguishes pass, trivial and the archived failed target", () => {
  const {learn, tracks} = tutorial();
  const rx = tracks.detail.at(-1);
  assert.match(tracks.quick.find(l => l.id === "problems").html(), /data-act="rx-practice"/);
  learn.show = id => assert.equal(id, rx.id);
  learn.act("rx-practice");
  assert.equal(learn.reading[rx.id].step, 3);
  assert.match(rx.html(), /id="rx-reduction"[^>]*value="1"/);
  assert.match(rx.html(), /1% → 83\.577 °C · Pass/);
  const output = {};
  let input;
  const root = {
    querySelector: s => s === "#rx-verdict" ? output : {},
    querySelectorAll: s => s === "section" ? [{}] : [{}, {}],
    addEventListener: (event, cb) => { if (event === "input") input = cb; },
  };
  rx.mount({querySelector: () => root}, {});
  for (const [percent, expected] of [[0, /84\.169 °C · Copper already meets/],
    [5, /81\.210 °C · Stop/], [1.2, /Stop/], [1.1, /Pass/], [1, /83\.577 °C · Pass/]]) {
    input({target: {id: "rx-reduction", valueAsNumber: percent}});
    assert.match(output.textContent, expected);
  }
  assert.match(rx.html(), /P1 · 1% precheck/);
});

test("case navigation stays in Learn and restores the last step without a solver", () => {
  const rx = tutorial().tracks.detail.at(-1);
  const menu = {focus() {}}, buttons = [{}, {}], reader = {};
  const pages = Array.from({length: 10}, () => ({}));
  let click;
  const root = {
    querySelector: s => s === "#rx-step" ? menu : null,
    querySelectorAll: s => s === "section" ? pages : buttons,
    addEventListener: (event, cb) => { if (event === "click") click = cb; },
  };
  const body = {querySelector: () => root};
  rx.mount(body, reader);
  assert.ok(buttons[0].disabled && !buttons[1].disabled);
  click({target: {closest: () => ({dataset: {rxMove: "1"}})}});
  assert.equal(menu.selectedIndex, 1);
  menu.selectedIndex = 9;
  menu.onchange();
  assert.ok(!buttons[0].disabled && buttons[1].disabled);
  menu.selectedIndex = 0;
  rx.mount(body, reader);
  assert.equal(menu.selectedIndex, 9);
  assert.deepEqual(pages.filter(p => !p.hidden), [pages[9]]);
});

test("Results Analyzer guide links both N001-RX paths and distinguishes the physical quantities", () => {
  const {tracks} = tutorial();
  const overview = tracks.quick.find(l => l.id === "analyzer").html();
  const rx = tracks.detail.at(-1).html();
  for (const id of ["detail-analyzer-flow", "detail-analyzer-stress"]) {
    assert.ok(overview.includes('data-lesson="' + id + '"'));
    assert.ok(rx.includes('data-lesson="' + id + '"'));
  }
  const flow = tracks.detail.find(l => l.id === "detail-analyzer-flow").html();
  const stress = tracks.detail.find(l => l.id === "detail-analyzer-stress").html();
  for (const term of ["177", "137", "B − A", "0.34372", "0.28590", "p_rgh", "exploratory"]) assert.ok(flow.includes(term), term);
  for (const term of ["TIM1_A", "843e3b8e", "16.73", "−20 MPa", "Observation side", "contact pressure", "Open read-only"]) assert.ok(stress.includes(term), term);
});
