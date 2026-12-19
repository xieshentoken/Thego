/* Conductivity Workbench GUI — vanilla JS, no dependencies.
   Sections: utilities · colour ramps · form · preview · run/poll · KPIs · charts · slice · 3D · tabs · runs */
"use strict";

// =================================================================== utilities
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const fmt = (v, d = 2) => (isNum(v) ? v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (_) { /* keep */ }
    const e = new Error(msg); e.status = r.status; throw e;
  }
  return r.json();
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("show"), 3800);
}
// 06 · viewport flip (8px anchor gap, 8px safety margin) + 13 · origin-aware scaling
const tip = {
  el: null,
  get node() { return this.el || (this.el = $("#tooltip")); },
  show(html, x, y) {                       // cursor-anchored (charts, slices)
    const t = this.node; t.innerHTML = html;
    const w = t.offsetWidth, h = t.offsetHeight, m = 8;
    let left = x + 14, top = y + 14, ox = 0, oy = 0;
    if (left + w > innerWidth - m) { left = x - w - 14; ox = w; }
    if (top + h > innerHeight - m) { top = y - h - 14; oy = h; }
    t.style.left = clamp(left, m, innerWidth - w - m) + "px"; t.style.top = clamp(top, m, innerHeight - h - m) + "px";
    t.style.transformOrigin = `${ox}px ${oy}px`; t.classList.add("show");
  },
  showAt(html, r, prefer = "bottom") {     // element-anchored (help icons)
    const t = this.node; t.innerHTML = html;
    const w = t.offsetWidth, h = t.offsetHeight, gap = 8, m = 8;
    let place = prefer;
    if (place === "bottom" && r.bottom + gap + h > innerHeight - m) place = "top";
    else if (place === "top" && r.top - gap - h < m) place = "bottom";
    const left = clamp(r.left + r.width / 2 - w / 2, m, innerWidth - w - m);
    const top = place === "bottom" ? r.bottom + gap : r.top - gap - h;
    t.style.left = left + "px"; t.style.top = clamp(top, m, innerHeight - h - m) + "px";
    t.style.transformOrigin = `${clamp(r.left + r.width / 2 - left, 0, w)}px ${place === "bottom" ? 0 : h}px`;
    t.dataset.place = place; t.classList.add("show");
  },
  hide() { this.node.classList.remove("show"); },
};

// 10 · stagger (20–50ms per item, total ≤ 300ms) and 08 · directional motion helpers
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)");
function stagger(nodes, step = 35) {
  [...nodes].forEach((n, i) => { n.classList.remove("stagger-in"); void n.offsetWidth; n.style.animationDelay = `${Math.min(i * step, 300)}ms`; n.classList.add("stagger-in"); });
}
function enterFrom(el, dir) {
  if (!el) return;
  el.classList.remove("enter-left", "enter-right"); void el.offsetWidth;
  el.classList.add(dir > 0 ? "enter-right" : "enter-left");
}
// 09 · spring (critically-damped "snappy": k 400, c 30, m 1) driven by rAF
function spring(from, to, onStep, { k = 400, c = 30, m = 1 } = {}) {
  if (REDUCED.matches) { onStep(to); return; }
  let x = from.slice(), v = from.map(() => 0), last = performance.now();
  const tick = (now) => {
    const dt = Math.min(0.032, (now - last) / 1000); last = now;
    let moving = false;
    for (let i = 0; i < x.length; i++) {
      const a = (-k * (x[i] - to[i]) - c * v[i]) / m;
      v[i] += a * dt; x[i] += v[i] * dt;
      if (Math.abs(v[i]) > 1e-3 || Math.abs(x[i] - to[i]) > 1e-3) moving = true;
    }
    onStep(moving ? x : to);
    if (moving) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

// =================================================================== colour ramps
// Sequential, single hue, light→dark on the light surface and dark→light on the dark surface.
const RAMPS = {
  p: { light: ["#e3ecf4", "#bacfdf", "#90b4cb", "#6496b5", "#42779e", "#2f5076", "#1d304d"],
       dark: ["#1d304d", "#2f5076", "#42779e", "#6496b5", "#90b4cb", "#bacfdf", "#e3ecf4"] },
  speed: { light: ["#c0e6ee", "#7dc6d7", "#37a3c1", "#187ca9", "#1b5e9a", "#2d3f84", "#45216f"],
           dark: ["#3a3a8b", "#3b5cab", "#387dbf", "#36a0c6", "#61becb", "#94dbdd", "#d3f2e6"] },
  vd: { light: ["#eef3fc", "#d3e1f7", "#a9c5ee", "#78a2e0", "#4a7bcf", "#2b59b0", "#173a80"],
        dark:  ["#1a2232", "#1d3253", "#22497d", "#2a63ab", "#4784d6", "#7eaaee", "#bcd3f8"] },
  T:  { light: ["#fbf2e7", "#f5dbbd", "#eebd8d", "#e3975c", "#cf7035", "#ab4f1f", "#7a3313"],
        dark:  ["#281c15", "#472917", "#6b391a", "#934f20", "#bc6a2d", "#df8e4f", "#f4bd8b"] },
  kappa: { light: ["#eef7f2", "#cde9dc", "#9fd3bd", "#6db79a", "#3f9878", "#1f775c", "#0d5241"],
           dark:  ["#14211d", "#173528", "#1b4b38", "#20654b", "#2f8564", "#5aa98a", "#9bd1b8"] },
};
const hex2rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const theme = () => document.documentElement.getAttribute("data-theme");
function ramp(name, t) {
  const stops = RAMPS[name][theme()];
  t = clamp(isNum(t) ? t : 0, 0, 1) * (stops.length - 1);
  const i = Math.min(Math.floor(t), stops.length - 2), f = t - i;
  const a = hex2rgb(stops[i]), b = hex2rgb(stops[i + 1]);
  return [0, 1, 2].map((k) => Math.round(a[k] + (b[k] - a[k]) * f));
}
const rgb = (c, a = 1) => (a === 1 ? `rgb(${c[0]},${c[1]},${c[2]})` : `rgba(${c[0]},${c[1]},${c[2]},${a})`);
const rampCSS = (name, t0 = 0, t1 = 1) => {
  const n = 12, parts = [];
  for (let i = 0; i <= n; i++) parts.push(`${rgb(ramp(name, t0 + (t1 - t0) * i / n))} ${(100 * i / n).toFixed(1)}%`);
  return `linear-gradient(90deg, ${parts.join(",")})`;
};

// =================================================================== state
const S = {
  cases: [], caseName: null, cfg: null, mode: "problem1", preview: null, previewOk: false,
  localDraft: null, levelDraft: null, levelSource: null, omittedLevels: [], p1LevelDraft: null, p1Edited: false, referenceDraft: null,
  projects: [], projectId: null,
  cadSurface: null, cadMetadata: null, runConfig: null, problem1Diagnostic: null,
  job: null, st: null, logs: [], history: [], logCursor: 0, histCursor: 0,
  grid: null, lookup: null, fields: null, fieldsVersion: -1, lastFieldFetch: 0, polling: false,
  field: "vd_phys", plane: "xy", hoverIter: null,
};
const TERMINAL = new Set(["done", "error", "cancelled"]);
const LAST_CASE_KEY = "cw-last-case";
const LAST_PROJECT_KEY = "cw-last-project";
const displayedConfig = () => S.runConfig || S.cfg;
let cadControls, caseActions, runsMenu, resultLayers, islandImpact, engineeringExport, chtWorkflow, colab, caseRequest = 0, selectingCase = 0, previewRequest = 0;
let uniformComparison, thermalEnergy, recipeStudies, projectControls, problem1Diagnostics;

// =================================================================== config form
const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
function setPath(o, p, v) {
  const ks = p.split("."); let a = o;
  ks.slice(0, -1).forEach((k, i) => { if (a[k] == null) a[k] = /^\d+$/.test(ks[i + 1]) ? [] : {}; a = a[k]; });
  a[ks.at(-1)] = v;
}

const ICONS = {
  geometry: '<path d="M8 1.5l5.5 3v7L8 14.5l-5.5-3v-7z M8 1.5v13 M2.5 4.5L8 7.5l5.5-3" fill="none" stroke="currentColor" stroke-width="1.3"/>',
  mesh: '<path d="M2 2h12v12H2z M2 6h12 M2 10h12 M6 2v12 M10 2v12" fill="none" stroke="currentColor" stroke-width="1.2"/>',
  power: '<path d="M9 1.5L3.5 9H8l-1 5.5L12.5 7H8z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/>',
  materials: '<path d="M4 2.5h8l2.5 3.5L8 14 1.5 6z M1.5 6h13 M6 2.5L5 6l3 8 3-8-1-3.5" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/>',
  exterior: '<path d="M1.5 5.5h8a2 2 0 1 0-2-2 M1.5 8.5h11a2 2 0 1 1-2 2 M1.5 11.5h5" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>',
  analysis: '<path d="M1.5 12.5h3l2-9 2.5 9 2-5h3.5" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round" stroke-linecap="round"/>',
  manufacturing: '<path d="M2 2h5v5H2z M9 2h5v5H9z M2 9h5v5H2z M9 9h5v5H9z" fill="none" stroke="currentColor" stroke-width="1.2"/>',
  optimiser: '<path d="M2 4h7 M12 4h2 M2 8h2 M7 8h7 M2 12h9 M14 12h0" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/><circle cx="10.5" cy="4" r="1.6" fill="none" stroke="currentColor" stroke-width="1.3"/><circle cx="5.5" cy="8" r="1.6" fill="none" stroke="currentColor" stroke-width="1.3"/><circle cx="12.5" cy="12" r="1.6" fill="none" stroke="currentColor" stroke-width="1.3"/>',
};

const IS_TRANSIENT = (c) => c.analysis?.type === "transient";
const IS_PULSED = (c) => IS_TRANSIENT(c) && ["pulse", "periodic_pulse"].includes(c.power.waveform?.type);
const USES_FIXED_DT = (c) => IS_TRANSIENT(c) && !c.analysis.time_steps;
const CAD_COMPOSITE_SETTINGS = new Set(["sample_model", "porosity_reference_fraction", "porosity_exponent", "cp_Cu", "cp_d",
  "cte_Cu_ppm", "cte_d_ppm", "K_Cu_GPa", "K_d_GPa", "T_ref", "kd_T_exponent", "kCu_T_coeff"]);

const SECTIONS = [
  { id: "geometry", title: "Geometry", hint: "mm", open: false, fields: [
    { p: "geometry.base.size.0", l: "Base width", u: "mm" }, { p: "geometry.base.size.1", l: "Base depth", u: "mm" },
    { p: "geometry.base.thickness", l: "Base thickness", u: "mm" }, { p: "geometry.fins.count", l: "Fin count", t: "int" },
    { p: "geometry.fins.thickness", l: "Fin thickness", u: "mm" }, { p: "geometry.fins.height", l: "Fin height", u: "mm" },
    { p: "geometry.chip.size.0", l: "Chip x", u: "mm" }, { p: "geometry.chip.size.1", l: "Chip y", u: "mm" },
    { p: "geometry.chip.thickness", l: "Chip thickness", u: "mm" }, { p: "geometry.tim1.thickness", l: "TIM1 thickness", u: "mm" },
    { p: "geometry.chip.offset.0", l: "Chip offset x", u: "mm" }, { p: "geometry.chip.offset.1", l: "Chip offset y", u: "mm" },
  ] },
  { id: "mesh", title: "Mesh", hint: "", open: false, fields: [
    { p: "mesh.cell_size", l: "Lateral cell size", u: "mm", w: true },
    { p: "mesh.cells_z.chip", l: "Layers · chip", t: "int" }, { p: "mesh.cells_z.tim1", l: "Layers · TIM1", t: "int" },
    { p: "mesh.cells_z.base", l: "Layers · base", t: "int" }, { p: "mesh.cells_z.fins", l: "Layers · fins", t: "int" },
  ] },
  { id: "power", title: "Heat load", hint: "", open: true, fields: [
    { p: "power.Q_chip", l: "Chip power", u: "W", w: true }, { custom: "hotspots" },
  ] },
  { id: "materials", title: "Materials", hint: "SI", open: false, fields: [
    { p: "materials.k_Cu", l: "k Cu", u: "W/mK" }, { p: "materials.k_d", l: "k diamond", u: "W/mK" },
    { p: "materials.d_um", l: "Particle d", u: "µm" }, { p: "materials.R_dc", l: "R dia/Cu", u: "m²K/W" },
    { p: "materials.k_chip", l: "k chip", u: "W/mK" }, { p: "materials.tim1.k", l: "k TIM1", u: "W/mK" },
    { p: "materials.tim1.R_contact", l: "R contact TIM1", u: "m²K/W", w: true },
    { p: "materials.composite_model", l: "Composite model", t: "select", o: ["hj", "dem", "sample", "lfa_table"], w: true },
    { p: "materials.sample_model", l: "Fit with", t: "select", o: ["hj", "dem"], show: (c) => c.cad
      ? Object.values(c.cad.parts).some(part => part.composite_model === "sample") : c.materials.composite_model === "sample" },
    { p: "materials.k_sample", l: "Measured k", u: "W/mK", t: "onum", show: (c) => c.materials.composite_model === "sample" },
    { p: "materials.v_sample", l: "at fraction v", u: "", t: "onum", show: (c) => c.materials.composite_model === "sample" },
    { p: "materials.lfa_table", l: "LFA table (v:k, …)", t: "pairs", w: true, show: (c) => c.materials.composite_model === "lfa_table" },
    { p: "materials.porosity_max", l: "Ref. porosity", u: "" }, { p: "materials.porosity_exponent", l: "Porosity exponent", u: "" },
    { p: "materials.porosity_reference_fraction", l: "Diamond fraction at reference porosity", u: "%", t: "reference", w: true },
    { p: "materials.rho_Cu", l: "ρ Cu", u: "kg/m³" }, { p: "materials.rho_d", l: "ρ diamond", u: "kg/m³" },
    { p: "materials.cp_Cu", l: "c_p Cu (a, b, c)", u: "J/kgK", t: "nlist" }, { p: "materials.cp_d", l: "c_p diamond (a, b, c)", u: "J/kgK", t: "nlist" },
    { p: "materials.cte_Cu_ppm", l: "CTE Cu", u: "ppm/K" }, { p: "materials.cte_d_ppm", l: "CTE diamond", u: "ppm/K" },
    { p: "materials.K_Cu_GPa", l: "Cu bulk modulus", u: "GPa" }, { p: "materials.K_d_GPa", l: "Diamond bulk modulus", u: "GPa" },
    { p: "materials.T_ref", l: "Material reference temperature", u: "K" },
    { p: "materials.kd_T_exponent", l: "k_d(T) exponent", u: "" }, { p: "materials.kCu_T_coeff", l: "k_Cu(T) slope", u: "1/K" },
    { p: "materials.rho_chip", l: "ρ chip", u: "kg/m³" }, { p: "materials.cp_chip", l: "c_p chip", u: "J/kgK" },
  ] },
  { id: "exterior", title: "Air side", hint: "frozen", open: false, fields: [
    { p: "exterior.model", l: "Exterior model", t: "select", o: ["correlation", "uniform", "csv"], w: true },
    { p: "exterior.U_air", l: "Air speed", u: "m/s", show: (c) => c.exterior.model === "correlation" },
    { p: "exterior.flow_axis", l: "Flow axis", t: "select", o: ["y", "x"], show: (c) => c.exterior.model === "correlation" },
    { p: "exterior.h_uniform", l: "h uniform", u: "W/m²K", show: (c) => c.exterior.model === "uniform" },
    { p: "exterior.csv", l: "CSV file (x,y,z,h,Tref)", t: "text", w: true, show: (c) => c.exterior.model === "csv" },
    { p: "exterior.T_in", l: "Air inlet T", u: "K" }, { p: "exterior.T_amb", l: "Ambient T", u: "K" },
    { p: "exterior.h_bottom", l: "h underside", u: "W/m²K" }, { p: "exterior.h_chip_bottom", l: "h chip bottom", u: "W/m²K" },
    { p: "exterior.emissivity", l: "Emissivity ε", u: "" }, { p: "exterior.radiation", l: "Radiation", t: "bool" },
    { p: "exterior.radiation_view_factor", l: "Radiation view factor", t: "select", o: ["channel", "one"], w: true },
  ] },
  { id: "analysis", title: "Analysis", hint: "", open: false, fields: [
    { p: "analysis.type", l: "Analysis", t: "select", o: ["steady", "transient"], w: true },
    { p: "analysis.t_end", l: "End time", u: "s", show: USES_FIXED_DT }, { p: "analysis.dt", l: "Time step", u: "s", show: USES_FIXED_DT },
    { p: "analysis.time_steps", l: "Explicit step end times", u: "s", t: "olist", w: true, show: IS_TRANSIENT },
    { p: "analysis.initial_condition", l: "Start from", t: "select", o: ["uniform", "steady"], show: IS_TRANSIENT },
    { p: "analysis.baseline_power_scale", l: "Baseline power", u: "× Q", show: (c) => IS_TRANSIENT(c) && c.analysis.initial_condition === "steady" },
    { p: "analysis.T_init", l: "Start temperature", u: "K", t: "onum", show: (c) => IS_TRANSIENT(c) && c.analysis.initial_condition !== "steady" },
    { p: "analysis.ks_time_scale", l: "KS time scale τ", u: "s", t: "onum", show: IS_TRANSIENT },
    { p: "analysis.ks_window_start", l: "Peak window from", u: "s", show: IS_TRANSIENT },
    { p: "power.waveform.type", l: "Power waveform", t: "select", o: ["constant", "pulse", "periodic_pulse", "piecewise_linear"], w: true, show: IS_TRANSIENT },
    { p: "power.waveform.t_on", l: "Pulse on", u: "s", show: IS_PULSED }, { p: "power.waveform.t_off", l: "Pulse off", u: "s", show: IS_PULSED },
    { p: "power.waveform.period", l: "Period", u: "s", t: "onum", show: (c) => IS_TRANSIENT(c) && c.power.waveform?.type === "periodic_pulse" },
    { p: "power.waveform.peak_scale", l: "Peak", u: "× Q", show: (c) => IS_TRANSIENT(c) && c.power.waveform?.type !== "piecewise_linear" },
    { p: "power.waveform.base_scale", l: "Between pulses", u: "× Q", show: IS_PULSED },
    { p: "power.waveform.points", l: "Waveform points (time:scale)", t: "pairs", w: true,
      show: (c) => IS_TRANSIENT(c) && c.power.waveform?.type === "piecewise_linear" },
  ] },
  { id: "manufacturing", title: "Manufacturing", hint: "voxels", open: false, fields: [
    { p: "manufacturing.design_voxel_size_mm", l: "Design voxel size (one or three values)", u: "mm", t: "olist", w: true },
    { p: "manufacturing.voxel_origin_mm", l: "Voxel origin (x, y, z)", u: "mm", t: "olist", w: true },
    { p: "manufacturing.min_voxel_fill", l: "Merge voxels below", u: "× full" },
    { p: "manufacturing.voxel_filter", l: "Voxel filter", t: "select", o: ["voxel", "none"] },
    { p: "manufacturing.min_rve_diameter_ratio", l: "RVE size ≥", u: "× d" },
    { p: "manufacturing.rve_policy", l: "RVE check", t: "select", o: ["warn", "error", "off"] },
    { p: "manufacturing.min_mesh_size_mm", l: "Min mesh size (STEP)", u: "mm", t: "onum", show: (c) => !!c.cad },
  ] },
  { id: "optimiser", title: "Optimiser", hint: "", open: true, fields: [
    { custom: "local-fraction" }, { p: "optimization.filter_radius", l: "Filter radius r", u: "mm" },
    { p: "optimization.ks_beta", l: "KS β", u: "1/K" }, { p: "optimization.ks_beta_max", l: "KS β cap", u: "1/K", t: "onum" },
    { p: "optimization.mma.move", l: "MMA move limit", u: "" },
    { p: "backend", l: "Solver backend", t: "select", o: ["python", "openfoam"], w: true },
  ] },
];

// contextual help icon (content lives in tutorial.js → window.HELP)
const helpIcon = (k) => (window.HELP && window.HELP[k]
  ? `<span class="info" tabindex="0" role="button" data-help="${k}" aria-label="What is this?">i</span>` : "");

function inputHTML(f, val) {
  const id = "f-" + f.p.replace(/\./g, "-");
  const cls = `field${f.w ? " wide" : ""}`;
  if (f.t === "reference") {
    const value = S.referenceDraft ?? LocalFraction.entry(LocalFraction.porosityReference(S.cfg));
    return `<div class="${cls}"><label for="${id}"><span class="lt">${f.l}</span>${helpIcon(f.p)}</label>
      <div class="with-unit"><input id="${id}" type="number" min="0" max="100" step="any" class="input num${S.referenceDraft !== null ? " invalid" : ""}" data-p="${f.p}" data-t="reference" value="${esc(value)}" aria-invalid="${S.referenceDraft !== null}"><span class="unit">%</span></div></div>`;
  }
  if (f.t === "bool")
    return `<div class="${cls}"><label>&nbsp;</label><label class="toggle"><input type="checkbox" data-p="${f.p}" data-t="bool" ${val ? "checked" : ""}>${f.l}${helpIcon(f.p)}</label></div>`;
  if (f.t === "select")
    return `<div class="${cls}"><label for="${id}"><span class="lt">${f.l}</span>${helpIcon(f.p)}</label><select class="select" id="${id}" data-p="${f.p}" data-t="select">${
      f.o.map((o) => `<option ${o === val ? "selected" : ""}>${o}</option>`).join("")}</select></div>`;
  const shown = f.t === "text" ? (val ?? "")
    : f.t === "pairs" ? (Array.isArray(val) ? val.map((r) => r.join(":")).join(", ") : "")
    : ["nlist", "olist"].includes(f.t) ? (Array.isArray(val) ? val.join(", ") : isNum(val) ? String(val) : "")
    : (isNum(val) ? String(val) : "");
  return `<div class="${cls}"><label for="${id}"><span class="lt">${f.l}</span>${helpIcon(f.p)}</label><div class="with-unit"><input class="input num" id="${id}" data-p="${f.p}" data-t="${f.t || "num"}" value="${esc(shown)}" inputmode="decimal" spellcheck="false">${f.u ? `<span class="unit">${f.u}</span>` : ""}</div></div>`;
}

function renderSections() {
  const host = $("#sections");
  const openState = Object.fromEntries($$("details.sec", host).map((d) => [d.dataset.id, d.open]));
  const cad = !!S.cfg.cad;
  const sections = cad ? SECTIONS.filter(s => !["geometry", "mesh"].includes(s.id)) : SECTIONS;
  host.innerHTML = sections.map((s, si) => {
    const visibleFields = cad && s.id === "materials" ? s.fields.filter(f => CAD_COMPOSITE_SETTINGS.has(f.p.split(".")[1])) : s.fields;
    const fields = visibleFields.filter(f => !cad || !["backend", "exterior.h_bottom", "exterior.h_chip_bottom"].includes(f.p))
      .filter(f => !f.show || f.show(S.cfg)).map(f => {
        if (f.custom === "hotspots") return hotspotsHTML();
        if (f.custom === "local-fraction") return localFractionHTML();
        const field = cad && f.p === "exterior.model" ? { ...f, o: ["uniform", "csv"] } : f;
        return inputHTML(field, getPath(S.cfg, f.p));
      }).join("");
    const open = openState[s.id] ?? s.open;
    const title = cad ? ({ exterior: "Cooling boundary", materials: "Composite settings" }[s.id] || s.title) : s.title;
    return `<details class="sec" data-id="${s.id}" ${open ? "open" : ""}><summary><span class="secno">${String(si + 1).padStart(2, "0")}</span><span class="glyph" aria-hidden="true"><svg viewBox="0 0 16 16">${ICONS[s.id]}</svg></span>${title}<span class="hint">${s.hint}</span><span class="chev" aria-hidden="true">›</span></summary><div class="fields">${fields}</div></details>`;
  }).join("");
}

function hotspotsHTML() {
  const hs = S.cfg.power.hotspots || [];
  const rows = hs.map((h, i) => `<div class="hs-row">${[["center", 0], ["center", 1], ["size", 0], ["size", 1]].map(([k, j]) =>
    `<input class="input num" data-hs="${i}" data-k="${k}" data-j="${j}" value="${h[k][j]}">`).join("")
    }<input class="input num" data-hs="${i}" data-k="fraction" value="${h.fraction}"><button class="x-btn" data-hs-del="${i}" title="Remove">×</button></div>`).join("");
  return `<div class="hotspots"><label style="font-size:11px;color:var(--ink-3)">Hotspots — share of the chip power${helpIcon("power.hotspots")}</label>${hs.length ? `<div class="hs-row hs-head"><span>x mm</span><span>y mm</span><span>w mm</span><span>h mm</span><span>fraction</span><span></span></div>` : ""}${rows}<button class="link-btn" data-hs-add>+ Add hotspot</button></div>`;
}

function gradientControls(p2) {
  const g = p2.xy_gradient, soft = g?.mode === "soft";
  return `<div class="field wide"><label for="xy-mode">Material gradient · XY</label>
    <select class="select" id="xy-mode" data-mode-k="xy-mode">
      <option value="off">Off</option>
      <option value="hard" ${g?.mode==="hard" ? "selected" : ""}>Hard limit</option>
      <option value="soft" ${soft ? "selected" : ""}>Soft penalty</option>
    </select></div>` + (!g ? "" : `
    <div class="field"><label for="xy-jump">${soft ? "Flag above" : "Max jump"} (pp)</label>
      <input class="input num" id="xy-jump" type="number" min="0" max="100" step="any" data-mode-k="jump_pp" value="${esc(String(g.jump_pp))}"></div>
    <div class="field"><label for="xy-weight">Weight (K)</label>
      <input class="input num" id="xy-weight" type="number" min="0" max="10000" step="any" data-mode-k="weight_K" value="${esc(String(g.weight_K ?? 1))}"></div>
    <p class="caption wide">Shared faces in each design layer only. ${soft ?
       "Penalises every jump. The threshold only flags large changes." :
       "Weight guides the search. Final recipes must satisfy the limit in percentage points."} Fixed copper is excluded.</p>`);
}

function renderModeFields() {
  const o = S.cfg.optimization;
  $$("#mode-seg button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === S.mode)));
  let html;
  if (S.mode === "problem1") {
    $("#mode-desc").innerHTML = "Minimise the diamond volume <b>V<sub>dia</sub></b> while keeping the peak junction temperature <b>T<sub>max</sub> ≤ K<sub>j</sub></b>. The Optimiser sets the composite range and whether pure diamond inserts are available.";
    const kj = o.problem1.K_j, rel = typeof kj === "object";
    html = `<div class="field"><label><span class="lt">Limit K<sub>j</sub> as</span>${helpIcon("p1.kj_kind")}</label><select class="select" data-mode-k="kj-kind"><option value="rel" ${rel ? "selected" : ""}>Relative</option><option value="abs" ${rel ? "" : "selected"}>Absolute</option></select></div>
      <div class="field"><label><span class="lt">${rel ? "Relative position" : "K<sub>j</sub>"}</span>${helpIcon("p1.kj")}</label><div class="with-unit"><input class="input num" data-mode-k="kj" value="${rel ? kj.between_bounds : kj}"><span class="unit">${rel ? "" : "K"}</span></div></div>
      <div class="field"><label><span class="lt">Max iterations</span>${helpIcon("optimization.problem1.max_iter")}</label><div class="with-unit"><input class="input num" data-p="optimization.problem1.max_iter" data-t="int" value="${o.problem1.max_iter}"></div></div>
      <div class="field wide"><label for="problem1-levels"><span class="lt">Default recipe levels (%)</span>${helpIcon("p1.levels")}</label>
        <input class="input num" id="problem1-levels" data-mode-k="p1-levels" value="${esc(p1LevelText())}" placeholder="0, 40, 80" aria-describedby="problem1-levels-hint">
        <p class="caption fraction-hint" id="problem1-levels-hint" aria-live="polite"></p></div>`;
  } else {
    $("#mode-desc").innerHTML = "Minimise <b>T<sub>KS</sub></b> with a diamond budget <b>V<sub>dia</sub> ≤ V<sub>budget</sub></b>. The budget covers all Design parts. Composite max limits each voxel. The final design uses only the discrete levels below.";
    html = `<div class="field wide"><label for="problem2-budget"><span class="lt">Diamond budget of Design parts</span>${helpIcon("p2.vb")}</label><div class="with-unit"><input id="problem2-budget" class="input num" type="number" min="0" max="100" step="any" inputmode="decimal" data-mode-k="vb" aria-describedby="problem2-budget-range"><span class="unit">%</span></div></div>
      <p class="caption budget-range" id="problem2-budget-range" aria-live="polite"></p>
      <div class="field wide"><label for="problem2-levels"><span class="lt">Default recipe levels (%)</span>${helpIcon("p2.levels")}</label><input class="input num" id="problem2-levels" data-mode-k="levels" value="${esc(S.levelDraft ?? LocalFraction.levelsEntry(o.problem2.levels))}" aria-describedby="problem2-levels-hint"><p class="caption fraction-hint" id="problem2-levels-hint" aria-live="polite"></p></div>
      <div class="field"><label><span class="lt">β schedule</span>${helpIcon("p2.betas")}</label><input class="input num" data-mode-k="betas" value="${o.problem2.beta_schedule.join(", ")}"></div>
      <div class="field"><label><span class="lt">Continuous iterations</span>${helpIcon("optimization.problem2.continuous_iter")}</label><input class="input num" data-p="optimization.problem2.continuous_iter" data-t="int" value="${o.problem2.continuous_iter}"></div>
      <div class="field"><label><span class="lt">Iterations per β</span>${helpIcon("optimization.problem2.iter_per_beta")}</label><input class="input num" data-p="optimization.problem2.iter_per_beta" data-t="int" value="${o.problem2.iter_per_beta}"></div>`;
  }
  if (S.mode === "problem2") html += gradientControls(o.problem2);
  $("#mode-fields").innerHTML = html;
  renderLevelStatus();
  updateBudgetHint();
}

function localOptimization() {
  if (!S.cfg) return null;
  const snapshot = LocalFraction.snapshot(S.cfg.optimization);
  if (S.p1Edited) snapshot.quantize_levels = S.cfg.output?.quantize_levels?.slice() ?? null;
  return snapshot;
}

function studyDomain() {
  return S.cfg && {...localOptimization(), quantize_levels:S.cfg.output?.quantize_levels?.slice() ?? null};
}

function localFractionHTML() {
  const current = localOptimization();
  if (LocalFraction.fixedPure(current)) {
    return `<div class="field wide"><span class="caption">Legacy fixed recipe · ${current.v_min_mode === "filled" ? "pure copper (0%) or " : ""}100% pure diamond</span>
      <button type="button" class="link-btn" id="edit-legacy-pure">Use 0–80% composite plus 100% inserts</button>
      <p class="caption fraction-hint" id="local-fraction-hint">This case keeps its saved recipes until you change them.</p></div>`;
  }
  const draft = S.localDraft ?? LocalFraction.draft(current);
  const state = LocalFraction.parse(draft);
  const input = (key, label, invalid) => `<div class="field"><label for="f-optimization-v-${key}"><span class="lt">${label}</span>${helpIcon("optimization.v_" + key)}</label><div class="with-unit"><input id="f-optimization-v-${key}" class="input num${invalid ? " invalid" : ""}" type="number" min="0" max="${LocalFraction.upperPercent}" step="any" inputmode="decimal" data-local-fraction="${key}" value="${esc(draft[key])}" aria-invalid="${Boolean(invalid)}" aria-describedby="local-fraction-hint"><span class="unit">%</span></div></div>`;
  const options = Object.entries(LocalFraction.scopes).map(([value, label]) => `<option value="${value}"${draft.mode === value ? " selected" : ""}>${label}</option>`).join("");
  return `${input("min", "Local minimum", state.minInvalid)}${input("max", "Composite max", state.maxInvalid)}
    <div class="field wide"><label for="f-optimization-v-min-mode">Apply minimum to</label><select class="select" id="f-optimization-v-min-mode" data-local-fraction="mode" aria-describedby="local-fraction-hint">${options}</select></div>
    <div class="field wide"><label class="toggle"><input id="f-optimization-allow-pure-diamond" type="checkbox" data-local-fraction="pure" ${draft.pure ? "checked" : ""} aria-describedby="local-fraction-hint">Allow 100% pure diamond inserts${helpIcon("optimization.allow_pure_diamond")}</label></div>
    <p class="caption fraction-hint wide" id="local-fraction-hint" data-error="${Boolean(state.error)}" aria-live="polite">${esc(state.error ?? LocalFraction.hint(current))}</p>`;
}

function p1LevelText() {
  return S.p1LevelDraft ?? LocalFraction.levelsEntry(S.cfg.output?.quantize_levels ?? LocalFraction.defaultLevels(localOptimization()));
}

function editProblem1Levels(text) {
  const { levels, error } = LocalFraction.readLevels(text, localOptimization(), { optional: true });
  S.p1LevelDraft = error || !levels?.length ? text : null;
  if (!error && levels?.length) {
    (S.cfg.output ??= {}).quantize_levels = levels;
    S.p1Edited = true;
  }
}

function p1LevelError() {
  const parsed = LocalFraction.readLevels(p1LevelText(), localOptimization(), { optional: true });
  return parsed.error || (!parsed.levels?.length ? "Enter the default recipe levels before running." : "");
}

function localFractionError() {
  if (!S.cfg) return "";
  if (S.referenceDraft !== null) return "Enter a diamond fraction above 0% and up to 100% for the reference porosity.";
  if (S.localDraft) {
    const { error } = LocalFraction.parse(S.localDraft);
    if (error) return error;
  }
  const grad = S.cfg.optimization?.problem2?.xy_gradient;
  if (grad && S.mode === "problem2") {
    if (!S.cfg.manufacturing?.design_voxel_size_mm)
      return "XY control requires a design voxel size. Set it under Manufacturing.";
    if (S.cfg.optimization.problem2.levels.includes(1))
      return "Remove the 100% insert recipe before applying XY gradient control.";
    if (!(grad.jump_pp > 0 && grad.jump_pp <= 100 && grad.weight_K > 0 && grad.weight_K <= 10000))
      return "Enter a jump above 0 and up to 100 pp, and a positive weight up to 10,000 K.";
  }
  const p1Error = p1LevelError();
  if (p1Error) return `Problem 1 default levels · ${p1Error}`;
  const p2Error = S.levelDraft === null ? "" : LocalFraction.readLevels(S.levelDraft, localOptimization()).error;
  return p2Error ? `Problem 2 levels · ${p2Error}` : "";
}

function renderLevelStatus() {
  const p1 = $("#problem1-levels");
  if (p1) {
    const error = p1LevelError(), hint = $("#problem1-levels-hint");
    p1.setAttribute("aria-invalid", String(Boolean(error)));
    p1.classList.toggle("invalid", Boolean(error));
    hint.dataset.error = String(Boolean(error));
    const domain = localOptimization();
    const fixed = domain.allow_pure_diamond ? " Enter 100 alone for pure diamond throughout." : "";
    hint.textContent = error || `Local limits · ${LocalFraction.describe(domain)}. You can analyse additional recipes after the run.${fixed}`;
    return;
  }
  const input = $("#problem2-levels"), hint = $("#problem2-levels-hint");
  if (!input) return;
  const error = S.levelDraft === null ? "" : LocalFraction.readLevels(S.levelDraft, localOptimization()).error;
  input.setAttribute("aria-invalid", String(Boolean(error)));
  input.classList.toggle("invalid", Boolean(error));
  hint.dataset.error = String(Boolean(error));
  const omitted = S.omittedLevels.map(LocalFraction.percent).join(", ");
  const domain = localOptimization();
  const fixed = domain.allow_pure_diamond ? " Enter 100 alone for pure diamond throughout." : "";
  hint.textContent = error || (omitted ? `Outside the local range and omitted\u00a0· ${omitted}`
    : `Local limits · ${LocalFraction.describe(domain)}. Manufacturing grades stay within this range.${fixed}`);
}

function keepDiamondBudget(bounds) {
  const o = S.cfg.optimization, p2 = o.problem2;
  if (o.v_max === bounds.v_max || !Number.isFinite(p2.V_budget?.fraction_of_max) || S.budgetNeedsInput) return;
  const share = BudgetRange.independentShare(p2.V_budget, o.v_max, budgetGeometry(S.cfg, S.preview));
  if (share !== null) p2.V_budget = {design_percent:share};
  else S.budgetNeedsInput = true;
}

function editLocalFraction(key, value) {
  const current = localOptimization();
  S.localDraft ??= LocalFraction.draft(current);
  S.localDraft[key] = value;
  const bounds = LocalFraction.parse(S.localDraft);
  const hint = $("#local-fraction-hint");
  hint.dataset.error = String(Boolean(bounds.error));
  hint.textContent = bounds.error ?? LocalFraction.hint(bounds);
  for (const [side, invalid] of [["min", bounds.minInvalid], ["max", bounds.maxInvalid]]) {
    const input = $(`#f-optimization-v-${side}`);
    input.setAttribute("aria-invalid", String(Boolean(invalid)));
    input.classList.toggle("invalid", Boolean(invalid));
  }
  if (!bounds.error) {
    S.levelSource ??= current;
    const oldDefaults = LocalFraction.defaultLevels(current);
    const followDomain = S.p1LevelDraft === null && S.cfg.output?.quantize_levels?.length === oldDefaults.length &&
      oldDefaults.every((value, index) => S.cfg.output.quantize_levels[index] === value);
    const { levels, removed } = LocalFraction.adjustLevels(S.levelSource, bounds);
    const optimization = S.cfg.optimization;
    keepDiamondBudget(bounds);
    LocalFraction.applyDomain(S.cfg, bounds);
    optimization.problem2.levels = levels;
    if (followDomain) {
      S.cfg.output.quantize_levels = LocalFraction.defaultLevels(bounds);
      S.p1Edited = true;
      const field = $("#problem1-levels");
      if (field) field.value = p1LevelText();
    }
    S.omittedLevels = removed;
    if (S.p1LevelDraft !== null) editProblem1Levels(S.p1LevelDraft);
    if (S.levelDraft !== null) {
      const explicit = LocalFraction.readLevels(S.levelDraft, bounds);
      if (explicit.levels) {
        optimization.problem2.levels = explicit.levels;
        S.levelSource = localOptimization();
        S.levelDraft = null;
        S.omittedLevels = [];
      }
    }
    const input = $("#problem2-levels");
    if (input && S.levelDraft === null) input.value = LocalFraction.levelsEntry(optimization.problem2.levels);
  }
  renderLevelStatus();
  updateBudgetHint();
  changed();
}

function budgetGeometry(cfg, preview) {
  const cad = cfg.cad;
  const reference = BudgetRange.designVolume(preview?.blocks, cad?.parts, S.cadMetadata?.solids);
  if (!cad) return { reference, eligible: reference };
  const meshSettings = ({ cad, manufacturing }) => JSON.stringify([
    cad.mesh_size_mm, cad.min_mesh_size_mm ?? manufacturing?.min_mesh_size_mm ?? null,
    Object.entries(cad.parts).sort().map(([id, part]) => [id, part.role, part.design_z_max_mm ?? null]),
  ]);
  if (S.runConfig?.cad && !S.st?.summary?.baseline_transfer && meshSettings(S.runConfig) === meshSettings(cfg) &&
      Number.isFinite(S.st?.pre?.V_hs_mm3)) {
    return { reference, eligible: S.st.pre.V_hs_mm3, savedMesh: S.st.status === "done" };
  }
  const clipped = Object.values(cad.parts).some(part => part.role === "heatsink" && part.design_z_max_mm != null);
  return { reference, eligible: clipped ? null : reference, estimated: !clipped };
}

function invalidBudget() {
  const input = $("#problem2-budget");
  return S.mode === "problem2" && (input?.getAttribute?.("aria-invalid") === "true" || input?.dataset.insufficient === "true");
}

function updateBudgetHint(preview = S.preview) {
  if (S.mode !== "problem2" || !S.cfg) return;
  const hint = $("#problem2-budget-range"), input = $("#problem2-budget");
  if (!hint || !input) return;
  input.dataset.insufficient = "false";
  hint.dataset.error = "false";
  if (S.budgetNeedsInput && input.dataset.invalidValue !== "true") {
    hint.dataset.error = "true";
    hint.textContent = "Legacy capacity unknown. Enter a fixed budget (% of all Design parts) before running.";
    input.value = "";
    input.setAttribute("aria-invalid","true");
    return;
  }
  if (input.dataset.invalidValue === "true") {
    hint.textContent = "Enter a percentage above 0 and at most 100.";
    hint.dataset.error = "true";
    return;
  }
  const { problem2, v_max: vMax, v_min: vMin, v_min_mode: minMode } = S.cfg.optimization;
  const geometry = budgetGeometry(S.cfg, preview);
  const spec = problem2.V_budget;
  let budget, share, unresolved;
  if (Number.isFinite(spec?.design_percent)) {
    share = spec.design_percent;
    budget = BudgetRange.volumeAtPercent(share, geometry.reference);
  } else {
    if (Number.isFinite(spec)) budget = spec * BudgetRange.mm3PerUnit(S.cfg.geometry?.length_unit);
    if (Number.isFinite(spec?.fraction_of_max)) {
      if (geometry.eligible > 0) budget = spec.fraction_of_max * vMax * geometry.eligible;
      else unresolved = "Saved full-loading fraction applies until a percentage is entered";
    }
    share = BudgetRange.percent(budget, geometry.reference);
  }
  if (document.activeElement !== input) input.value = BudgetRange.entry(share);
  input.placeholder = unresolved ? "Saved budget" : "";
  const estimateBudget = Number.isFinite(spec?.fraction_of_max) && geometry.estimated;
  const loading = BudgetRange.minimumLoading({ ...geometry, budget, lowest: problem2.levels?.[0],
    vMax, fractionOfMax: spec?.fraction_of_max });
  input.dataset.insufficient = String(Boolean(loading.insufficient));
  input.setAttribute?.("aria-invalid", input.dataset.insufficient);
  input.classList?.toggle("invalid", Boolean(loading.insufficient));
  hint.dataset.error = input.dataset.insufficient;
  const volumes = BudgetRange.hint({ ...geometry, vMax, vMin, minMode, budget, estimateBudget, unresolved });
  hint.textContent = loading.message ? `${volumes} · ${loading.message}` : volumes;
}

function parseList(s) {
  const v = s.split(/[,\s]+/).filter(Boolean).map(Number);
  return v.length && v.every(Number.isFinite) ? v : null;
}

function onFormInput(e) {
  const el = e.target;
  if (el.dataset.localFraction) {
    if (e.type === "input") editLocalFraction(el.dataset.localFraction, el.type === "checkbox" ? el.checked : el.value);
    return;
  }
  const ok = (good) => { el.classList.toggle("invalid", !good); if (good) changed(); };
  if (el.dataset.p) {
    const t = el.dataset.t; let v;
    if (t === "reference") {
      if (e.type === "change") return;
      const value = el.valueAsNumber;
      const valid = Number.isFinite(value) && value > 0 && value <= 100;
      S.referenceDraft = valid ? null : el.value;
      el.setAttribute("aria-invalid", String(!valid));
      el.classList.toggle("invalid", !valid);
      if (valid) setPath(S.cfg, el.dataset.p, LocalFraction.fraction(value));
      return changed();
    }
    if (t === "bool") v = el.checked;
    else if (t === "select" || t === "text") v = el.value || null;
    else if (t === "onum" && el.value.trim() === "") v = null;  // optional number: empty = default
    else if (t === "nlist" || t === "olist") {
      v = parseList(el.value);
      if (!v && (t === "nlist" || el.value.trim())) return ok(false);
      if (v?.length === 1 && !["analysis.time_steps", "manufacturing.voxel_origin_mm"].includes(el.dataset.p)) v = v[0];
    }
    else if (t === "pairs") {
      if (el.value.trim() === "") v = null;
      else {
        const rows = el.value.split(/[,;\s]+/).filter(Boolean).map(s => s.split(":"));
        if (!rows.every(r => r.length === 2 && r.every(x => x && Number.isFinite(Number(x))))) return ok(false);
        v = rows.map(r => r.map(Number));
      }
    }
    else { v = Number(el.value); if (el.value.trim() === "" || !Number.isFinite(v)) return ok(false); if (t === "int") v = Math.round(v); }
    const prevTimeSteps = S.cfg.analysis?.time_steps;
    setPath(S.cfg, el.dataset.p, v);
    if (t === "select" ||
        (el.dataset.p === "analysis.time_steps" && Boolean(v) !== Boolean(prevTimeSteps))) renderSections();
    return ok(true);
  }
  if (el.dataset.hs !== undefined) {
    const h = S.cfg.power.hotspots[+el.dataset.hs], v = Number(el.value);
    if (!Number.isFinite(v) || el.value.trim() === "") return ok(false);
    if (el.dataset.k === "fraction") h.fraction = v; else h[el.dataset.k][+el.dataset.j] = v;
    return ok(true);
  }
  const k = el.dataset.modeK, o = S.cfg.optimization;
  if (!k) return;
  if (k === "xy-mode") {
    if (e.type !== "change") return;
    o.problem2.xy_gradient = el.value === "off" ? null :
      {jump_pp:40, weight_K:1, ...o.problem2.xy_gradient, mode:el.value};
    renderModeFields();
    return changed();
  }
  if (k === "jump_pp" || k === "weight_K") {
    const valid = el.valueAsNumber > 0 && el.valueAsNumber <= Number(el.max);
    o.problem2.xy_gradient[k] = valid ? el.valueAsNumber : null;
    el.setAttribute("aria-invalid", String(!valid));
    el.classList.toggle("invalid", !valid);
    return changed();
  }
  if (k === "kj-kind") { o.problem1.K_j = el.value === "rel" ? { between_bounds: 0.5 } : 360.0; renderModeFields(); return changed(); }
  if (k === "vb") {
    // The input event has already updated the value. Re-rendering on blur can
    // replace the Run button's label while the pointer is clicking it.
    if (e.type === "change") return;
    const percent = Number(el.value), valid = Number.isFinite(percent) && percent > 0 && percent <= 100;
    el.dataset.invalidValue = String(!valid);
    el.setAttribute("aria-invalid", String(!valid));
    el.classList.toggle("invalid", !valid);
    S.editedBudget = valid ? percent : "";
    recipeStudies?.setBudget?.(S.editedBudget);
    chtWorkflow?.setBudget?.(S.editedBudget);
    if (valid && (S.budgetNeedsInput || o.problem2.V_budget?.design_percent !== percent)) {
      S.budgetNeedsInput = false;
      o.problem2.V_budget = { design_percent: percent };
      updateBudgetHint();
      changed();
    } else {
      updateBudgetHint();
      updateRunButton();
    }
    return;
  }
  if (k === "kj") {
    const v = Number(el.value); if (!Number.isFinite(v) || el.value.trim() === "") return ok(false);
    o.problem1.K_j = typeof o.problem1.K_j === "object" ? { between_bounds: v } : v;
    return ok(true);
  }
  if (k === "p1-levels") {
    if (e.type === "change") return;
    editProblem1Levels(el.value);
    renderLevelStatus();
    return changed();
  }
  if (k === "levels") {
    if (e.type === "change") return;
    const { levels, error } = LocalFraction.readLevels(el.value, localOptimization());
    S.levelDraft = error ? el.value : null;
    S.omittedLevels = [];
    if (levels) {
      o.problem2.levels = levels;
      S.levelSource = localOptimization();
    }
    renderLevelStatus();
    updateBudgetHint();
    return changed();
  }
  if (k === "betas") {
    const v = parseList(el.value); if (!v) return ok(false);
    o.problem2.beta_schedule = v;
    return ok(true);
  }
}

function onFormClick(e) {
  if (e.target.closest("#edit-legacy-pure")) {
    const domain = LocalFraction.parse({ min: "0", max: "80", mode: S.cfg.optimization.v_min_mode, pure: true });
    keepDiamondBudget(domain);
    LocalFraction.applyDomain(S.cfg, domain);
    const optimization = S.cfg.optimization;
    optimization.problem2.levels = LocalFraction.defaultLevels(domain);
    Object.assign(S, { localDraft: null, levelSource: null, levelDraft: null, omittedLevels: [] });
    renderSections(); renderModeFields(); changed();
    $("#f-optimization-v-max").focus();
    return;
  }
  const add = e.target.closest("[data-hs-add]"), del = e.target.closest("[data-hs-del]");
  if (add) { (S.cfg.power.hotspots ||= []).push({ center: [0, 0], size: [2, 2], fraction: 0.2 }); renderSections(); changed(); }
  if (del) { S.cfg.power.hotspots.splice(+del.dataset.hsDel, 1); renderSections(); changed(); }
}

const delayedPreview = debounce(() => refreshPreview(), 260);
function changed() {
  previewRequest++;
  S.previewOk = false;
  cadControls?.syncSaveStatus();
  chtWorkflow?.syncSetup();
  recipeStudies?.sync?.();
  updateRunButton();
  delayedPreview();
}

// =================================================================== preview (no solve)
async function refreshPreview() {
  if (!S.cfg) return;
  const localError = localFractionError();
  if (localError) {
    $("#form-error").textContent = localError;
    $("#form-error").hidden = false;
    return;
  }
  const request = ++previewRequest;
  try {
    if (S.cfg.cad && cadControls.invalid()) throw new Error("Check the STEP mesh and material inputs.");
    const preview = await post("/api/preview", { config: S.cfg, case: S.caseName, mode: S.mode });
    if (request !== previewRequest) return;
    S.preview = { ...preview, v_max: S.cfg.optimization?.v_max, localFraction: localOptimization() };
    S.previewOk = !preview.cad || preview.ready;
    updateBudgetHint(preview);
    $("#form-error").hidden = true;
    const warns = preview.warnings || [];
    $("#form-warn").textContent = warns.join(" ");
    $("#form-warn").hidden = !warns.length;
  } catch (e) {
    if (request !== previewRequest) return;
    S.previewOk = false;
    updateBudgetHint(null);
    $("#form-error").textContent = e.message; $("#form-error").hidden = false;
  }
  renderMaterialCard(); renderFootMeta(); updateRunButton();
  if (!S.grid) view3d.setScene();
  renderHero(); renderKPIs();
}

function renderMaterialCard() {
  const p = S.preview, el = $("#material-card");
  if (!p) { el.innerHTML = ""; return; }
  if (p.cad) return CadCases.materialCard(el, p);
  const m = p.material;
  const particles = m.d_crit_um != null;
  const MODEL = { hj: "Hasselman–Johnson", particles: "Hasselman–Johnson", dem: "DEM", lfa_table: "LFA table" };
  const badge = !m.ok ? `<span class="badge bad">✕ ${particles ? "d &lt; d<sub>crit</sub>" : "check"}</span>`
    : `<span class="badge ok">✓ ${particles ? "d &gt; d<sub>crit</sub>" : "fitted"}</span>`;
  const W = 300, H = 64, pad = 4, xs = m.curve.map((c) => c[0]), ys = m.curve.map((c) => c[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const X = (v) => pad + (v - x0) / (x1 - x0 || 1) * (W - 2 * pad), Y = (v) => H - pad - (v - y0) / (y1 - y0 || 1) * (H - 2 * pad - 10);
  const vmax = p.v_max;
  // The pure phase is a separate point, even when the composite curve reaches its left limit.
  const min = p.localFraction?.v_min ?? 0;
  const composite = m.curve.filter(([value]) => value < 1 && value >= min);
  const isolated = m.curve.filter(([value]) => value < min || (value < 1 && composite.length === 1));
  const path = composite.map((c, i) => `${i ? "L" : "M"}${X(c[0]).toFixed(1)},${Y(c[1]).toFixed(1)}`).join("");
  el.innerHTML = `<div class="head">Diamond/Cu ${helpIcon("card.material")} ${badge}</div>
    <div class="matgrid">
      <div><span>k<sub>d,eff</sub></span><b>${m.kd_eff == null ? "table" : fmt(m.kd_eff, 0) + " W/mK"}</b></div><div><span>${particles ? "d<sub>crit</sub>" : "model"}</span><b>${particles ? fmt(m.d_crit_um, 1) + " µm" : MODEL[m.model] || m.model}</b></div>
      <div><span>${vmax === 1 ? "Pure diamond k" : "κ(v<sub>max</sub>)"}</span><b>${fmt(m.kappa_vmax, 0)} W/mK</b></div><div><span>ratio k̃</span><b>${fmt(m.ratio, 2)}</b></div>
    </div>
    ${m.porosity_vmax > 0 || S.cfg.analysis?.type === "transient" ? `<div class="matgrid">
      <div><span>porosity(v<sub>max</sub>)</span><b>${fmt(100 * m.porosity_vmax, 1)} %</b></div><div><span>ρc<sub>p</sub> v<sub>max</sub>/Cu</span><b>${fmt(m.rho_cp_vmax / m.rho_cp_cu, 2)}</b></div>
    </div>` : ""}
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-label="${MODEL[m.model] || m.model} conductivity versus diamond fraction">
      <line x1="${X(vmax)}" x2="${X(vmax)}" y1="6" y2="${H - pad}" stroke="var(--ink-3)" stroke-dasharray="2 3" vector-effect="non-scaling-stroke"/>
      <path d="${path}" fill="none" stroke="var(--s1)" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linecap="round"/>
      ${isolated.filter(([v]) => v !== vmax).map(([v, k]) => `<circle cx="${X(v)}" cy="${Y(k)}" r="3" fill="var(--s1)"/>`).join("")}
      <circle cx="${X(vmax)}" cy="${Y(m.kappa_vmax)}" r="3.5" fill="var(--s1)" stroke="var(--surface)" stroke-width="2"/>
    </svg>
    <div class="note">${m.ok && vmax === 1 ? `${esc(LocalFraction.describe(p.localFraction))}. The 100% point uses intrinsic diamond conductivity and zero porosity.` : m.ok ? (m.ratio < 5
      ? `${MODEL[m.model] || m.model} κ(v<sub>d</sub>). Low ratio k̃ → expect a compact spreading core above the hotspot, not dendrites (Zhang &amp; Liu 2008).`
      : "High ratio k̃ → branched conducting paths are possible.")
      : esc(m.message.split("\n").slice(0, 3).join(" "))}</div>`;
}

function renderFootMeta() {
  const p = S.preview;
  if (p?.cad) {
    const hasGrid = S.grid?.kind === "tetra";
    const runVoxels = hasGrid ? S.st?.pre?.n_voxels : null;
    const steps = p.analysis?.steps || 0;
    const voxelConfigured = p.manufacturing?.voxel_size_mm != null;
    const solids = `${p.solid_count} STEP ${p.solid_count === 1 ? "solid" : "solids"}`;
    $("#mesh-meta").textContent = hasGrid
      ? `${S.grid.cells.length.toLocaleString()} tetrahedra${runVoxels ? ` · ${runVoxels.toLocaleString()} run voxels` : ""}`
      : solids;
    $("#mesh-meta").title = runVoxels ? "Voxel count from the displayed run"
      : voxelConfigured ? "Exact voxel count is available after meshing and Stage 0" : "";
    $("#flux-meta").textContent = steps ? `${steps.toLocaleString()} time steps` : "";
    return;
  }
  const nv = p?.manufacturing?.n_voxels;
  $("#mesh-meta").textContent = p ? `${p.cells.toLocaleString()} cells${nv ? ` · ${nv.toLocaleString()} voxels` : ""}` : "—";
  $("#mesh-meta").title = p ? `${p.design_cells.toLocaleString()} design cells${nv ? `, grouped into ${nv.toLocaleString()} manufacturing voxels` : ""}${p.analysis?.steps ? ` · ${p.analysis.steps} time steps` : ""}` : "";
  $("#flux-meta").textContent = p ? `${fmt(p.heat_flux_W_cm2, 0)} W/cm² die flux` : "";
}

// =================================================================== cases
const caseItem = id => S.cases.find(c => c.case === id);
const caseProject = item => item?.project_id ?? null;
const projectCases = (id = S.projectId) => S.cases.filter(item => caseProject(item) === id);
const projectItem = id => S.projects.find(project => project.id === id);
const caseStorageKey = id => id === null ? LAST_CASE_KEY : `${LAST_CASE_KEY}:${id}`;

function renderCaseOptions() {
  const select = $("#case-select");
  const cases = projectCases();
  const duplicates = new Map();
  for (const { name } of cases) duplicates.set(name, (duplicates.get(name) || 0) + 1);
  const options = cases.map(c => {
    const title = c.name || c.case;
    return new Option(duplicates.get(c.name) > 1 ? `${title} · ${c.case}` : title, c.case);
  });
  select.replaceChildren(...(options.length ? options : [new Option("No cases", "")]));
  if (S.caseName) select.value = S.caseName;
}

function setActiveProject(id) {
  S.projectId = id;
  localStorage.setItem(LAST_PROJECT_KEY, id ?? "");
  renderCaseOptions();
}

function updateCaseState(name, cfg, meta = null, surface = null) {
  const prefill = Boolean(cfg?.optimization && !cfg.output?.quantize_levels?.length);
  if (prefill) (cfg.output ??= {}).quantize_levels = LocalFraction.defaultLevels(cfg.optimization);
  Object.assign(S, { caseName: name, cfg, budgetNeedsInput: false, editedBudget:null, cadSurface: surface, cadMetadata: meta, preview: null, previewOk: false,
    localDraft: null, levelDraft: null, levelSource: null, omittedLevels: [], p1LevelDraft: null, p1Edited: prefill, referenceDraft: null,
    job: null, st: null, grid: null, fields: null, lookup: null, logs: [], history: [], finishedAt: 0, runConfig: null,
    problem1Diagnostic: null });
  cadControls.render(name, cfg, meta, surface);
  chtWorkflow?.setCase(cfg?.cad ? name : null);
  colab?.caseChanged();
  resultLayers?.clearCheckpoint();
  resultLayers?.setCase(name, cfg, meta);
  globalThis.ThegoAnalyzer?.refresh(name,null,true);
  $("#case-parameters").hidden = !cfg;
  $("#results-page").hidden = !cfg;
  $("#case-empty").hidden = Boolean(cfg);
  $("#form-error").hidden = $("#form-warn").hidden = true;
  if (cfg) {
    $("#case-select").value = name;
    localStorage.setItem(caseStorageKey(S.projectId), name);
    return;
  }
  localStorage.removeItem(caseStorageKey(S.projectId));
  const unassigned = S.projectId === null;
  $("#case-empty-title").textContent = unassigned ? "No unassigned cases" : "No cases in this project";
  $("#case-empty-description").textContent = unassigned ? "Select or create a project to import files."
    : "Import a STEP model or a result ZIP to add a case to this project.";
  $("#crumb-case").textContent = "—";
  $("#crumb-mode").textContent = "";
  renderFootMeta();
  renderStatus();
  renderRunbar();
  updateRunButton();
}

function applyCaseRename(item) {
  S.cases = S.cases.map(c => c.case === item.case ? { ...c, name: item.name } : c);
  if (S.caseName === item.case) S.cfg.name = item.name;
  renderCaseOptions();
  renderHero();
  updateRunButton();
}

async function applyCaseDeletion(id) {
  S.cases = S.cases.filter(c => c.case !== id);
  renderCaseOptions();
  if (S.caseName !== id) return;
  caseRequest++;
  previewRequest++;
  updateCaseState(null, null);
  const [first] = projectCases();
  if (first) await selectCaseWithResults(first.case);
}

function initialProject() {
  const saved = localStorage.getItem(LAST_PROJECT_KEY);
  if (saved === "" || projectItem(saved)) return saved || null;
  const previousCase = caseItem(localStorage.getItem(LAST_CASE_KEY));
  if (previousCase) return caseProject(previousCase);
  return S.projects.find(project => projectCases(project.id).length)?.id ?? S.projects[0]?.id ?? null;
}

function selectProjectCase(id, preferred) {
  const cases = projectCases(id);
  const remembered = localStorage.getItem(caseStorageKey(id)) || localStorage.getItem(LAST_CASE_KEY);
  const pick = cases.find(item => item.case === preferred) || cases.find(item => item.case === remembered) || cases[0];
  return selectCaseWithResults(pick?.case, id);
}

async function loadCases(preferred, { restoreProject = false, targetProject = S.projectId, keepCase = false } = {}) {
  const [cases, projects] = await Promise.all([api("/api/cases"), restoreProject ? api("/api/projects") : S.projects]);
  S.cases = cases;
  S.projects = projects;
  renderCaseOptions();
  updateRunButton();
  if (isRunning() || selectingCase || targetProject !== S.projectId || (keepCase && caseItem(S.caseName))) return;
  await selectProjectCase(restoreProject ? initialProject() : S.projectId, preferred);
}

async function applyProjectSave(project, mode) {
  S.projects = [...S.projects.filter(item => item.id !== project.id), project]
    .sort((a, b) => a.name.localeCompare(b.name));
  updateRunButton();
  toast(mode === "create" ? "Project created." : "Project renamed.");
  if (mode === "create") await selectProjectCase(project.id);
}

function applyProjectAssignment({ case: id, project_id: projectId }) {
  S.cases = S.cases.map(item => item.case === id ? { ...item, project_id: projectId } : item);
  if (S.caseName === id) {
    localStorage.removeItem(caseStorageKey(S.projectId));
    setActiveProject(projectId);
    localStorage.setItem(caseStorageKey(projectId), id);
    $("#project-select").focus({ preventScroll: true });
  }
  updateRunButton();
  toast(`Case assigned to ${projectItem(projectId)?.name || "the project"}.`);
}

async function selectCase(name, projectId) {
  const item = caseItem(name);
  const scope = projectId === undefined ? (item ? caseProject(item) : S.projectId) : projectId;
  const picker = $("#case-select");
  if (S.caseName) picker.value = S.caseName;
  const request = ++caseRequest;
  selectingCase = request;
  updateRunButton();
  try {
    const saved = name ? await api(`/api/cases/${encodeURIComponent(name)}`) : null;
    const { project_id: owner = scope, ...config } = saved || {};
    const cfg = saved ? config : null;
    const base = `/api/cad/${encodeURIComponent(name)}`;
    const [meta, surface] = cfg?.cad ? await Promise.all([api(`${base}/metadata`), api(`${base}/surface`)]) : [null, null];
    if (request !== caseRequest || isRunning()) return false;
    if (S.caseName && !await cadControls.confirmLeave()) return false;
    if (request !== caseRequest || isRunning()) return false;
    previewRequest++;
    setActiveProject(owner);
    updateCaseState(name ?? null, cfg, meta, surface);
    if (!cfg) return true;
    renderModeFields(); renderSections(); renderAll(); view3d.setScene(); slice.draw();
    await refreshPreview();
    if (request !== caseRequest) return false;
    stagger($$("#sections details.sec"), 30);
    return true;
  } finally {
    if (selectingCase === request) {
      selectingCase = 0;
      updateRunButton();
    }
  }
}

async function selectCaseWithResults(name, projectId) {
  const selection = selectCase(name, projectId);
  const request = caseRequest;
  if (!await selection || !S.cfg?.cad) return;
  const canRestore = () => request === caseRequest && !S.job && !TRANSIENT.has($("#run-btn").dataset.state);
  try {
    const runs = await api("/api/runs");
    if (request === caseRequest) resultLayers?.setRuns(runs);
    const latest = runs.find(run => run.case === name && run.kind !== "checkpoint" && run.kind !== "problem1-diagnostic");
    if (!latest || !canRestore()) return;
    const run = await post("/api/runs/open", { path: latest.path });
    if (canRestore()) attachJob(run.job, run.config);
  } catch (e) {
    if (canRestore()) toast(`Could not load the latest result: ${e.message}`);
  }
}

// =================================================================== run / poll
function isRunning() { return S.st && (S.st.status === "running" || S.st.status === "queued"); }
// 15 · loading button: idle → loading (width-locked spinner, aria-busy) → success / error (1.2 s) → running (Stop)
const PLAY = `<svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 1.8v10.4L12 7z" fill="currentColor"/></svg>`;
const STOP = `<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><rect x="1.5" y="1.5" width="9" height="9" rx="1.5" fill="currentColor"/></svg>`;
const TRANSIENT = new Set(["loading", "success", "error"]);
function updateRunButton() {
  const b = $("#run-btn"), lab = $(".rb-label", b);
  const busy = isRunning() || TRANSIENT.has(b.dataset.state);
  $("#case-select").disabled = busy || !projectCases().length;
  projectControls?.update(S.projects, S.projectId, caseItem(S.caseName), projectCases(null).length > 0,
    busy || Boolean(selectingCase));
  cadControls?.setProject?.(S.projectId);
  runsMenu?.setImportTarget?.(projectItem(S.projectId));
  cadControls?.lock(busy);
  caseActions?.update(caseItem(S.caseName), busy || Boolean(selectingCase));
  colab?.sync();
  if (TRANSIENT.has(b.dataset.state)) return;
  if (isRunning()) {
    b.dataset.state = "running"; b.disabled = false;
    lab.innerHTML = `${STOP}<span>Stop after this iteration</span>`;
  } else {
    const workflowBusy = chtWorkflow?.isBusy(), cloudBusy = colab?.isBusy();
    b.dataset.state = "idle"; b.disabled = !S.previewOk || invalidBudget() || Boolean(localFractionError() || selectingCase || workflowBusy || cloudBusy);
    lab.innerHTML = workflowBusy ? "<span>Workflow job running</span>" : cloudBusy ? "<span>Colab job active</span>"
      : `${PLAY}<span>Run ${S.mode === "problem1" ? "Problem 1" : "Problem 2"}</span>`;
  }
}
function setRunBusy(busy) {
  const b = $("#run-btn");
  if (busy) { b.dataset.state = "loading"; b.disabled = true; b.setAttribute("aria-busy", "true"); }
  else { b.disabled = false; b.removeAttribute("aria-busy"); }
  if (busy) updateRunButton();
}
function flashRunButton(state, html) {
  const b = $("#run-btn");
  b.dataset.state = state; $(".rb-label", b).innerHTML = html;
  clearTimeout(flashRunButton._t);
  flashRunButton._t = setTimeout(() => { b.dataset.state = "idle"; updateRunButton(); }, 1200);
}

async function onRun() {
  if (TRANSIENT.has($("#run-btn").dataset.state)) return;     // blocks duplicate submissions
  if (isRunning()) return stopRun();
  if (chtWorkflow?.isBusy() || colab?.isBusy()) return;
  if (!S.cfg || !S.previewOk || invalidBudget() || localFractionError()) return;
  const submittedConfig = structuredClone(S.cfg);
  setRunBusy(true);
  try {
    const r = await post("/api/run", { config: submittedConfig, case: S.caseName, mode: S.mode, backend: submittedConfig.backend || "python" });
    setRunBusy(false);
    flashRunButton("success", `<span>✓ Started</span>`);
    attachJob(r.job, submittedConfig);
    cadControls.showResults();
    if (window.Tutorial) Tutorial.onRunStarted();
  } catch (e) {
    setRunBusy(false);
    flashRunButton("error", `<span>Failed · Retry</span>`);
    toast(e.message);
  }
}
async function stopRun() {
  if (!isRunning()) return;
  setRunBusy(true);
  try { await post(`/api/jobs/${S.job}/cancel`, {}); toast("Stopping after the current iteration…"); }
  catch (e) { toast(e.message); }
  finally { setRunBusy(false); $("#run-btn").dataset.state = "idle"; updateRunButton(); }
}

function attachJob(id, runConfig = S.cfg, problem1Diagnostic = null) {
  Object.assign(S, { job: id, st: null, logs: [], history: [], logCursor: 0, histCursor: 0, grid: null, lookup: null,
    fields: null, fieldsVersion: -1, lastFieldFetch: 0, finishedAt: 0, runConfig: structuredClone(runConfig), problem1Diagnostic });
  resultLayers?.clearCheckpoint();
  resultLayers?.setCase(S.caseName, S.runConfig, S.cadMetadata);
  renderAll();
  stagger($("#kpis").children);
  if (!S.polling) poll();
}

async function poll() {
  if (!S.job) { S.polling = false; return; }
  S.polling = true;
  const job = S.job;
  try {
    const st = await api(`/api/jobs/${job}/state?log_since=${S.logCursor}&hist_since=${S.histCursor}`);
    if (job !== S.job) { S.polling = false; return poll(); }
    S.logs.push(...st.logs); S.logCursor = st.log_cursor;
    S.history.push(...st.history); S.histCursor = st.hist_cursor;
    S.st = st;
    if (st.mode !== S.mode) { S.mode = st.mode; renderModeFields(); changed(); }
    const terminal = TERMINAL.has(st.status);
    if (!S.grid && st.grid_ready) {
      const grid = await api(`/api/jobs/${job}/grid`);
      if (job !== S.job) { S.polling = false; return poll(); }
      setGrid(grid);
    }
    if (S.grid && st.fields_version !== S.fieldsVersion && (terminal || performance.now() - S.lastFieldFetch > 1200)) {
      S.lastFieldFetch = performance.now();
      const f = await api(`/api/jobs/${job}/fields?version=${S.fieldsVersion}`);
      if (job !== S.job) { S.polling = false; return poll(); }
      if (!f.unchanged) {
        const firstFields = !S.fields?.vd_phys && f.fields?.vd_phys;
        S.fields = f.fields;
        S.fieldsVersion = f.version;
        if (firstFields) slice.showDesignSection();
        view3d.setScene(); slice.draw();
      }
    }
    renderAll();
    if (terminal) {
      S.polling = false;
      if (st.summary?.diagnostic_view) {
        toast("Diagnostic field loaded.");
        return;
      }
      if (st.stage !== "Loaded from disk") { S.finishedAt = performance.now(); renderRunbar(); setTimeout(renderRunbar, 6100); }
      if (window.Tutorial && st.stage !== "Loaded from disk") Tutorial.onRunFinished(st);
      if (st.status === "done") toast(st.stage === "Loaded from disk" ? "Run loaded." : "Optimisation finished — design verified.");
      if (st.status === "error") toast("Run failed — see the log.");
      return;
    }
  } catch (e) { toast(e.message); }
  setTimeout(poll, 650);
}

function setGrid(g) {
  S.grid = g;
  if (g.kind === "tetra") {
    S.lookup = null;
  } else {
    const [nx, ny, nz] = g.shape;
    S.lookup = new Int32Array(nx * ny * nz).fill(-1);
    g.cells.forEach((f, c) => { S.lookup[f] = c; });
  }
  slice.resetPosition();
  renderFootMeta();
}

// =================================================================== hero, status, KPIs
const prettyName = (s) => (s || "").replace(/_/g, " ").replace(/\b3d\b/i, "3D").replace(/^\w/, (c) => c.toUpperCase());

function activeProblem1Diagnostic(checkpoint = resultLayers?.currentCheckpoint()) {
  const diagnostic = S.problem1Diagnostic;
  if (!diagnostic) return null;
  const { view } = diagnostic;
  return (view.kind === "checkpoint" ? checkpoint?.path === view.path : !resultLayers?.baseline()) ? diagnostic : null;
}

function renderStatus() {
  const st = S.st, pill = $("#status-pill");
  if (activeProblem1Diagnostic()) {
    pill.dataset.status = "diagnostic";
    $("#status-icon").textContent = "";
    $("#status-text").textContent = "Problem 1 diagnosis";
    return;
  }
  const status = st ? st.status : "idle";
  pill.dataset.status = status;
  const icon = { done: "✓", error: "✕", cancelled: "‖" }[status] || "";
  $("#status-icon").textContent = icon;
  const word = { running: "Running", queued: "Queued", done: "Finished", error: "Failed", cancelled: "Cancelled" }[status];
  $("#status-text").textContent = !st ? "Ready" : (st.stage && st.stage !== word ? `${word} · ${st.stage}` : word);
}

function renderHero() {
  const checkpoint = resultLayers?.currentCheckpoint();
  const diagnostic = activeProblem1Diagnostic(checkpoint);
  $("#diagnostic-result-link").hidden = !diagnostic;
  $("#results-page").classList.toggle("checkpoint-fields", Boolean(checkpoint));
  $("#results-page").toggleAttribute("data-liquid-checkpoint", Boolean(checkpoint && resultLayers.markers().length));
  $("#result-audit").hidden = !checkpoint;
  globalThis.ThegoAnalyzer?.refresh(S.caseName,checkpoint);
  const finalDesign = !diagnostic && !checkpoint && !resultLayers?.baseline();
  thermalEnergy?.update(checkpoint, finalDesign && S.st?.status === "done" ? S.st.id : null,
    !checkpoint && resultLayers?.baseline());
  recipeStudies?.update(finalDesign && S.st?.status === "done" ? S.st : null, S.runConfig);
  uniformComparison?.update(finalDesign && S.st?.status === "done" ? S.st.summary : null);
  const exportFormats = finalDesign ? S.st?.engineering_export_formats : [];
  const transferable = !diagnostic && checkpoint?.accepted && !checkpoint.reference_only &&
    ["baseline", "verify-problem1", "verify-problem2"].includes(checkpoint.stage) &&
    checkpoint.path?.endsWith("/" + checkpoint.stage + "/audit.json");
  engineeringExport?.setJob(transferable ? checkpoint : exportFormats?.length ? S.job : null,
    transferable ? ["calculix"] : exportFormats);
  islandImpact?.setJob(S.st?.island_impact_available && finalDesign ? S.job : null, Boolean(exportFormats?.length));

  if (!S.cfg) return;
  const mode = S.st ? S.st.mode : S.mode;
  $("#crumb-case").textContent = S.cfg.name || S.caseName;
  $("#crumb-case").title = S.cfg.name || S.caseName;
  $("#crumb-mode").textContent = mode === "problem1" ? "Problem 1 · min diamond" : "Problem 2 · min junction T";
  $("#hero-over").textContent = `Case · ${S.caseName || S.cfg.name}`;
  $("#hero-title").textContent = S.cfg.name === S.caseName ? prettyName(S.cfg.name) : S.cfg.name;
  const pre = S.st && S.st.pre;
  const baselineSelected = resultLayers?.baseline();
  const runLabel = baselineSelected && S.st ? (S.st.mode === "problem1" ? "Problem 1 · " : "Problem 2 · ") : "";
  $("#meta-overview").textContent = pre ? `${runLabel}Stage 0 bounds · ${fmt(pre.T_KS_Cu, 2)} → ${fmt(pre.T_KS_best ?? pre.T_KS_vmax, 2)} K` : "Stage 0 · not run yet";
  $("#meta-conv").textContent = S.history.length ? `${S.history.length} iterations` : "—";
  const cells = baselineSelected ? resultLayers.cellCount() : S.grid ? S.grid.cells.length : S.preview ? S.preview.cells : null;
  $("#meta-design").textContent = isNum(cells) ? `${cells.toLocaleString()} ${baselineSelected ? "CHT cells" : "cells"}` : "";
  $("#meta-record").textContent = S.st && S.st.out_dir ? S.st.out_dir.split("/").slice(-3).join("/") : "";
  if (diagnostic) {
    const { record, view } = diagnostic;
    $("#crumb-mode").textContent = "Problem 1 · Diagnosis";
    $("#hero-sub").textContent = [view.label, Problem1Diagnostics.fieldProvenance(view, fmt)].filter(Boolean).join(" · ");
    $("#hero-stage").textContent = `Study ${record.study} · ${Problem1Diagnostics.statusLabel(record.status)}`;
    return;
  }
  const c = S.cfg, g = c.geometry;
  if (checkpoint) {
    $("#crumb-mode").textContent = checkpoint.name;
    $("#hero-sub").textContent = `${checkpoint.name} · Step ${checkpoint.iteration}`;
    $("#hero-stage").textContent = checkpoint.source;
    return;
  }
  const sub = `${g.chip.size[0]}×${g.chip.size[1]} mm die · ${c.power.Q_chip} W · ${g.base.size[0]}×${g.base.size[1]}×${g.base.thickness} mm base · ${g.fins.count} fins · ${
    c.exterior.model === "correlation" ? `${c.exterior.U_air} m/s air` : c.exterior.model + " exterior"}${c.exterior.radiation ? " + radiation" : ""}`;
  $("#hero-sub").textContent = c.cad
    ? `Imported STEP · ${Object.keys(c.cad.parts).length} regions · tetrahedral conduction`
    : sub;
  const st = S.st;
  const model = st?.summary?.baseline_transfer ? "Thego · OpenFOAM wall data" : esc(st?.backend) + " backend";
  $("#hero-stage").innerHTML = st ? `${st.mode === "problem1" ? "Problem 1" : "Problem 2"} · ${model}<br>${fmtTime(st.elapsed)} elapsed` : "";
}
const fmtTime = (s) => (s < 60 ? `${s.toFixed(0)} s` : `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")} s`);

const setHTML = (el, h) => { if (el._h !== h) { el.innerHTML = h; el._h = h; } };
function paintGauge(host, g) {
  if (!g) { host._g = false; return setHTML(host, ""); }
  if (g.html !== undefined) { host._g = false; return setHTML(host, `<div class="gauge"><div class="ends" style="margin-top:0"><span>${g.html}</span></div></div>`); }
  if (!host._g) {
    host.innerHTML = `<div class="gauge"><div class="track"><div class="fill"></div><div class="mark"></div><div class="mark ref"></div></div><div class="ends"><span></span><span></span></div></div>`;
    host._g = true; host._h = null;
  }
  const f = isNum(g.frac) ? clamp(g.frac, 0, 1) : null;
  const fill = $(".fill", host), mark = $(".mark:not(.ref)", host), ref = $(".mark.ref", host), ends = $$(".ends span", host);
  fill.style.width = f === null ? "0%" : `${(100 * f).toFixed(2)}%`;
  mark.style.display = f === null ? "none" : ""; mark.style.left = `${(100 * (f || 0)).toFixed(2)}%`;
  ref.style.display = isNum(g.ref) ? "" : "none"; if (isNum(g.ref)) ref.style.left = `${(100 * clamp(g.ref, 0, 1)).toFixed(2)}%`;
  setHTML(ends[0], g.ends[0]); setHTML(ends[1], g.ends[1]);
}
function paintKPIs(tiles) {
  const host = $("#kpis");
  if (host.children.length !== tiles.length) {
    host.innerHTML = tiles.map(() => `<div class="card kpi"><div class="kpi-label"></div><div class="kpi-value"></div><div class="kpi-sub"></div><div class="kpi-g" style="margin-top:auto"></div></div>`).join("");
    stagger(host.children);
  }
  tiles.forEach((t, i) => {
    const el = host.children[i];
    setHTML($(".kpi-label", el), t.label); setHTML($(".kpi-value", el), t.value); setHTML($(".kpi-sub", el), t.sub);
    paintGauge($(".kpi-g", el), t.gauge);
  });
}
function plannedIters(mode) {
  const { problem1, problem2 } = displayedConfig().optimization;
  return mode === "problem1" ? problem1.max_iter : problem2.continuous_iter + problem2.beta_schedule.length * problem2.iter_per_beta;
}

function phaseLabel(record, projection = `β ${record.beta_proj}`) {
  if (record.phase === "cont") return "continuous";
  if (record.phase === "endpoint") return "pure-material search";
  return projection;
}

function temperatureConstraint(vf) {
  // Older summaries verified T_KS. Peak-temperature summaries record the peak margin.
  const legacy = isNum(vf?.K_j) && !isNum(vf.T_max_margin_K) && !isNum(vf.constraint_tolerance_K);
  return { legacy, tolerance: vf?.constraint_tolerance_K ?? (legacy ? 1e-6 : 0.01) };
}

// best uniform design of Stage 0 (v_max when steady; a transient sweep may pick less diamond)
function bestLabel(pre, plain = false) {
  const vb = pre.v_best, vmax = displayedConfig().optimization.v_max;
  if (!isNum(vb) || vb === vmax || (vmax < 1 && Math.abs(vb - vmax) < 1e-9)) return plain ? "full v_max" : "v<sub>max</sub>";
  return plain ? `best uniform v_d=${LocalFraction.percent(vb)}` : `v<sub>d</sub>=${LocalFraction.percent(vb)}`;
}

function resultDesignVolume(pre) {
  const cad = displayedConfig()?.cad;
  return pre?.V_design_parts_mm3 ??
    (cad ? BudgetRange.designVolume(null, cad.parts, S.cadMetadata?.solids) : pre?.V_hs_mm3);
}

function renderKPIs() {
  if (!S.cfg) return;
  const diagnosis = activeProblem1Diagnostic();
  if (diagnosis?.view.kind === "fem") {
    const { view, record } = diagnosis;
    const over = view.peak_K - record.temperature_limit_K;
    paintKPIs([
      { label: "Peak junction temperature", value: `${fmt(view.peak_K - 273.15, 2)}<small>°C</small>`, sub: esc(view.label) },
      { label: "Temperature limit", value: `${fmt(record.temperature_limit_K - 273.15, 2)}<small>°C</small>`, sub: "Problem 1 target" },
      { label: over >= 0 ? "Above limit" : "Below limit", value: `${fmt(Math.abs(over), 2)}<small>K</small>`, sub: esc(view.source) },
    ]);
    return;
  }
  const st = S.st, pre = st && st.pre, last = S.history.at(-1), sum = st && st.summary;
  const vf = sum && sum.verified_final;
  const T = vf ? vf.T_KS : last && last.T_KS, Tmax = vf ? vf.T_max : last && last.T_max;
  const V = vf ? vf.V_dia_mm3 : last && last.V_dia_mm3;
  const mode = st ? st.mode : S.mode;
  const tiles = [];

  // 1 — junction temperature
  const t1 = { label: `Junction temperature${helpIcon("kpi.T")}`, value: `${isNum(Tmax) ? fmt(Tmax, 2) : "—"}<small>K · T<sub>max</sub></small>`,
    sub: isNum(T) ? `T<sub>KS</sub> ${fmt(T, 2)} K (smooth bound)` : "Peak die temperature", gauge: { frac: null, ends: ["pure Cu", "full v<sub>max</sub>"] } };
  if (pre) {
    const best = pre.T_max_best ?? pre.T_max_vmax, span = pre.T_max_Cu - best;
    t1.gauge = { frac: isNum(Tmax) && span !== 0 ? (pre.T_max_Cu - Tmax) / span : null, ends: [`Cu ${fmt(pre.T_max_Cu, 2)}`, `${bestLabel(pre)} ${fmt(best, 2)}`],
      ref: isNum(pre.K_j) && span !== 0 ? (pre.T_max_Cu - pre.K_j) / span : null };
    if (isNum(Tmax)) t1.sub += ` · <span class="good">−${fmt(pre.T_max_Cu - Tmax, 2)} K</span> vs Cu`;
  }
  tiles.push(t1);

  // 2 — diamond
  const t2 = { label: `Diamond volume${helpIcon("kpi.V")}`, value: `${isNum(V) ? fmt(V, 0) : "—"}<small>mm³</small>`,
    sub: "Σ V<sub>i</sub> v<sub>d,i</sub> over the heat sink", gauge: { frac: null, ends: ["0", "full v<sub>max</sub>"] } };
  if (pre) {
    const cfg = displayedConfig(), Vmax = pre.V_hs_mm3 * cfg.optimization.v_max;
    const mass = sum?.bom?.diamond_mass_g ?? cfg.materials.rho_d * V * 1e-6;
    const share = BudgetRange.percent(V, resultDesignVolume(pre));
    if (isNum(V)) t2.sub = share === null ? `${fmt(mass, 2)} g`
      : `${fmt(share)} vol% of Design parts · ${fmt(mass, 2)} g`;
    t2.gauge = { frac: isNum(V) && Vmax > 0 ? V / Vmax : null, ends: ["0", `v<sub>max</sub> ${fmt(Vmax, 0)} mm³`], ref: isNum(pre.V_budget_mm3) && Vmax > 0 ? pre.V_budget_mm3 / Vmax : null };
  }
  tiles.push(t2);

  // 3 — constraint
  const t3 = { label: `Constraint${helpIcon("kpi.C")}`, value: "—", sub: mode === "problem1" ? "T<sub>max</sub> ≤ K<sub>j</sub>" : "V<sub>dia</sub> ≤ V<sub>budget</sub>", gauge: null };
  if (pre && isNum(T)) {
    if (mode === "problem1" && isNum(pre.K_j)) {
      const { legacy, tolerance } = temperatureConstraint(vf);
      const m = (legacy ? T : Tmax) - pre.K_j, sign = Math.abs(m) < 5e-4 ? "" : m > 0 ? "+" : "−";
      const ok = vf?.constraint_satisfied ?? (m <= tolerance);
      t3.value = `${ok ? "✓" : "✕"} ${sign}${fmt(Math.abs(m), 3)}<small>K</small>`;
      t3.sub = `T<sub>${legacy ? "KS" : "max"}</sub> − K<sub>j</sub> · K<sub>j</sub> = ${fmt(pre.K_j, 2)} K${m > -0.05 && ok ? " · active" : ""}`;
    } else if (isNum(pre.V_budget_mm3) && isNum(V)) {
      const budget = pre.V_budget_mm3;
      const ok = vf?.constraint_satisfied ?? V <= 1.002 * budget;
      t3.value = budget > 0 ? `${ok ? "✓" : "✕"} ${fmt(100 * V / budget, 1)}<small>%</small>`
        : `${ok ? "✓" : "✕"} ${fmt(V, 0)}<small>mm³</small>`;
      t3.sub = budget > 0 ? `of the ${fmt(budget, 0)} mm³ budget used` : "used of the 0 mm³ budget";
    }
    const availableGain = pre.T_KS_Cu - (pre.T_KS_best ?? pre.T_KS_vmax);
    if (availableGain > 1e-9) t3.gauge = { html: `${fmt(100 * (pre.T_KS_Cu - T) / availableGain, 0)} % of achievable gain` };
  }
  if (sum && vf) t3.sub += vf.constraint_satisfied ? " · verified" : ` · <span style="color:var(--critical)">violated after snapping</span>`;
  tiles.push(t3);

  // 4 — progress
  const planned = plannedIters(mode), it = last ? last.iter : null;
  const phase = last ? phaseLabel(last, `projection β = ${last.beta_proj}`) : (st ? st.stage : "Not started");
  tiles.push({ label: `Progress${helpIcon("kpi.P")}`, value: `${isNum(it) ? it : "—"}<small>${isNum(it) ? `/ ≤ ${planned} it` : ""}</small>`,
    sub: `${phase}${last ? ` · grey ${fmt(last.grayness, 2)}` : ""}`,
    gauge: { frac: isNum(it) ? (TERMINAL.has(st && st.status) ? 1 : it / planned) : null, ends: [st ? fmtTime(st.elapsed) : "", st && TERMINAL.has(st.status) ? st.status : ""] } });
  paintKPIs(tiles);
}

// =================================================================== 02 · floating bar (live run, contextual)
const ringSVG = (f) => `<svg class="ring" viewBox="0 0 22 22" aria-hidden="true"><circle cx="11" cy="11" r="9" fill="none" stroke="currentColor" stroke-opacity=".2" stroke-width="2.5"/><circle cx="11" cy="11" r="9" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" pathLength="100" stroke-dasharray="${(100 * clamp(f, 0, 1)).toFixed(1)} 100" transform="rotate(-90 11 11)"/></svg>`;
function renderRunbar() {
  const bar = $("#runbar"), st = S.st;
  const running = isRunning();
  const justDone = !running && st && TERMINAL.has(st.status) && S.finishedAt && performance.now() - S.finishedAt < 6000;
  if (!running && !justDone) {
    if (!bar.hidden && !bar.classList.contains("out")) { bar.classList.add("out"); setTimeout(() => { bar.hidden = true; bar.classList.remove("out"); bar.dataset.mode = ""; }, 180); }
    return;
  }
  const last = S.history.at(-1), mode = running ? "run" : "done";
  if (bar.dataset.mode !== mode) {
    bar.dataset.mode = mode;
    bar.innerHTML = running
      ? `<span data-v="ring"></span><span class="rb-stat"><small>Iteration</small><b data-v="it"></b></span><span class="rb-sep"></span><span class="rb-stat"><small>T<sub>KS</sub></small><b data-v="T"></b></span><span class="rb-sep"></span><span class="rb-stat"><small>Diamond</small><b data-v="V"></b></span>
         <button class="rb-ghost" data-rb="log">Log</button><button class="rb-stop" data-rb="stop">Stop</button>`
      : `<span class="rb-ok" data-v="icon"></span><span class="rb-stat"><small data-v="word"></small><b data-v="T"></b></span><span class="rb-sep"></span><span class="rb-stat"><small>Diamond</small><b data-v="V"></b></span>
         <button class="rb-ghost" data-rb="summary">View summary</button><button class="rb-ghost" data-rb="close" aria-label="Dismiss">✕</button>`;
  }
  const set = (k, h) => { const e = $(`[data-v="${k}"]`, bar); if (e) setHTML(e, h); };
  if (running) {
    const planned = plannedIters(st.mode);
    set("ring", ringSVG(last ? last.iter / planned : 0));
    set("it", last ? `${last.iter} / ${planned}` : "—");
    set("T", last ? `${fmt(last.T_KS, 2)} K` : "—");
    set("V", BudgetRange.describe(last?.V_dia_mm3, resultDesignVolume(st.pre)));
  } else {
    const vf = st.summary && st.summary.verified_final, ok = st.status === "done";
    set("icon", ok ? "✓" : "✕"); bar.querySelector('[data-v="icon"]').style.color = ok ? "var(--good)" : "var(--critical)";
    set("word", ok ? "Finished · verified" : st.status === "cancelled" ? "Cancelled" : "Failed");
    set("T", vf ? `${fmt(vf.T_KS, 2)} K` : last ? `${fmt(last.T_KS, 2)} K` : "—");
    set("V", BudgetRange.describe(vf?.V_dia_mm3, vf?.V_design_parts_mm3 ?? resultDesignVolume(st.pre)));
  }
  if (bar.hidden) { bar.classList.remove("out"); bar.hidden = false; }
}

// =================================================================== line charts
function niceTicks(lo, hi, n = 5) {
  if (!(hi > lo)) { hi = lo + 1; }
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), r = raw / mag;
  const step = (r < 1.5 ? 1 : r < 3 ? 2 : r < 7 ? 5 : 10) * mag;
  const t0 = Math.ceil(lo / step - 1e-9) * step, out = [];
  for (let t = t0; t <= hi + 1e-9 * step; t += step) out.push(+t.toFixed(10));
  return { ticks: out, step };
}

class LineChart {
  constructor(el, build) {
    this.el = el; this.build = build;
    new ResizeObserver(() => this.render()).observe(el);
    el.addEventListener("mousemove", (e) => this.onMove(e));
    el.addEventListener("mouseleave", () => { setHover(null); tip.hide(); });
  }
  render() {
    const d = this.build();
    this.d = d;
    const W = this.el.clientWidth, H = this.el.clientHeight;
    if (!d || !d.series.some((s) => s.vals.length)) {
      this.el.innerHTML = `<div class="empty"><div><b>${d && d.emptyTitle || "No data yet"}</b>${d && d.emptyText || ""}</div></div>`;
      this.sc = null; return;
    }
    const m = { l: 50, r: 92, t: 18, b: 28 };
    const xs = d.series.flatMap((s) => s.vals.map((v) => v[0]));
    const ys = d.series.flatMap((s) => s.vals.map((v) => v[1])).concat(d.refs.map((r) => r.y));
    const xMax = Math.max(10, Math.ceil(Math.max(...xs) * 1.04));
    let y0 = Math.min(...ys), y1 = Math.max(...ys);
    if (d.zeroBased) y0 = Math.min(0, y0);
    const pad = (y1 - y0 || 1) * 0.08; y0 -= d.zeroBased ? 0 : pad; y1 += pad;
    const yt = niceTicks(y0, y1, 5); y0 = Math.min(y0, yt.ticks[0]); y1 = Math.max(y1, yt.ticks.at(-1));
    const X = (v) => m.l + (v / xMax) * (W - m.l - m.r), Y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
    this.sc = { X, Y, m, W, H, xMax };
    const xt = niceTicks(0, xMax, Math.max(3, Math.floor((W - m.l - m.r) / 70)));
    let s = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(d.label)}">`;
    // stage bands
    (d.bands || []).forEach((b, i) => {
      const xa = X(b.x0 - 0.5 < 0 ? 0 : b.x0 - 0.5), xb = X(Math.min(b.x1 + 0.5, xMax));
      if (i % 2) s += `<rect x="${xa}" y="${m.t}" width="${Math.max(0, xb - xa)}" height="${Math.max(0, H - m.t - m.b)}" fill="var(--band)"/>`;
      if (xb - xa > 26) s += `<text x="${xa + 5}" y="${m.t + 11}" font-size="10" fill="var(--ink-3)">${b.label}</text>`;
    });
    yt.ticks.forEach((t) => { s += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--grid)"/><text x="${m.l - 8}" y="${Y(t) + 3.5}" font-size="11" text-anchor="end" fill="var(--ink-3)">${d.yfmt(t, yt.step)}</text>`; });
    xt.ticks.forEach((t) => { s += `<text x="${X(t)}" y="${H - 8}" font-size="11" text-anchor="middle" fill="var(--ink-3)">${t}</text>`; });
    s += `<line x1="${m.l}" x2="${W - m.r}" y1="${H - m.b}" y2="${H - m.b}" stroke="var(--line-strong)"/>`;
    s += `<text x="${W - m.r}" y="${H - 8}" font-size="10.5" text-anchor="end" fill="var(--ink-3)" dx="14">it</text>`;
    // reference lines
    d.refs.forEach((r) => {
      s += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(r.y)}" y2="${Y(r.y)}" stroke="var(--ink-3)" stroke-width="1" stroke-dasharray="${r.dash || "4 4"}" opacity=".9"/>`;
      s += `<text x="${W - m.r - 4}" y="${Y(r.y) + (r.below ? 13 : -5)}" font-size="10.5" text-anchor="end" fill="var(--ink-2)" paint-order="stroke" stroke="var(--surface)" stroke-width="3">${r.label}</text>`;
    });
    // series
    const ends = [];
    d.series.forEach((se) => {
      if (!se.vals.length) return;
      const p = se.vals.map((v, i) => `${i ? "L" : "M"}${X(v[0]).toFixed(1)},${Y(v[1]).toFixed(1)}`).join("");
      s += `<path d="${p}" fill="none" stroke="${se.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
      const lv = se.vals.at(-1); ends.push({ x: X(lv[0]), y: Y(lv[1]), se, v: lv[1] });
    });
    // direct labels at the line ends, de-collided
    ends.sort((a, b) => a.y - b.y);
    const ly = ends.map((e) => e.y);
    for (let i = 1; i < ly.length; i++) if (ly[i] - ly[i - 1] < 15) ly[i] = ly[i - 1] + 15;
    ends.forEach((e, i) => {
      s += `<circle cx="${e.x}" cy="${e.y}" r="4.5" fill="${e.se.color}" stroke="var(--surface)" stroke-width="2"/>`;
      s += `<text x="${W - m.r + 10}" y="${ly[i] + 4}" font-size="11" fill="var(--ink-2)"><tspan font-weight="600" fill="var(--ink)">${d.yfmt(e.v, 0.01)}</tspan> ${e.se.short}</text>`;
    });
    s += `<g class="hover"></g></svg>`;
    this.el.innerHTML = s;
    this.hoverG = this.el.querySelector("g.hover");
    this.drawHover();
  }
  onMove(e) {
    if (!this.sc || !S.history.length) return;
    const r = this.el.getBoundingClientRect(), x = e.clientX - r.left;
    const it = (x - this.sc.m.l) / (this.sc.W - this.sc.m.l - this.sc.m.r) * this.sc.xMax;
    let best = 0, bd = Infinity;
    S.history.forEach((h, i) => { const dd = Math.abs(h.iter - it); if (dd < bd) { bd = dd; best = i; } });
    setHover(best);
    const h = S.history[best];
    tip.show(`<div class="t-head">Iteration ${h.iter} · ${phaseLabel(h)}</div>
      <div class="t-row"><span class="sw" style="background:var(--s1)"></span><span>T<sub>KS</sub></span><span>${fmt(h.T_KS, 3)} K</span></div>
      <div class="t-row"><span class="sw" style="background:var(--s2)"></span><span>T<sub>max</sub></span><span>${fmt(h.T_max, 3)} K</span></div>
      <div class="t-row"><span class="sw" style="background:var(--ink-3)"></span><span>V<sub>dia</sub></span><span>${BudgetRange.describe(h.V_dia_mm3, resultDesignVolume(S.st?.pre))}</span></div>
      <div class="t-row"><span></span><span>greyness</span><span>${fmt(h.grayness, 3)}</span></div>`, e.clientX, e.clientY);
  }
  drawHover() {
    if (!this.hoverG || !this.sc) return;
    const i = S.hoverIter, h = isNum(i) ? S.history[i] : null;
    if (!h) { this.hoverG.innerHTML = ""; return; }
    const { X, Y, m, H } = this.sc, x = X(h.iter);
    let g = `<line x1="${x}" x2="${x}" y1="${m.t}" y2="${H - m.b}" stroke="var(--ink-3)" stroke-width="1"/>`;
    this.d.series.forEach((se) => { const v = se.vals.find((p) => p[0] === h.iter); if (v) g += `<circle cx="${x}" cy="${Y(v[1])}" r="4.5" fill="${se.color}" stroke="var(--surface)" stroke-width="2"/>`; });
    this.hoverG.innerHTML = g;
  }
}
function setHover(i) { S.hoverIter = i; charts.forEach((c) => c.drawHover()); }

function stageBands() {
  const b = [];
  S.history.forEach((h) => {
    const key = phaseLabel(h);
    if (!b.length || b.at(-1).label !== key) b.push({ label: key, x0: h.iter, x1: h.iter }); else b.at(-1).x1 = h.iter;
  });
  return b.length > 1 ? b : [];
}

const tempChart = () => {
  const pre = S.st && S.st.pre;
  const refs = [];
  if (pre) {
    refs.push({ y: pre.T_KS_Cu, label: "pure Cu", dash: "1 3" },
      { y: pre.T_KS_best ?? pre.T_KS_vmax, label: bestLabel(pre, true), dash: "1 3", below: true });
    if (isNum(pre.K_j)) refs.push({ y: pre.K_j, label: `K_j ${fmt(pre.K_j, 2)} K`, dash: "5 4", below: true });
  }
  return {
    label: "Junction temperature by iteration", yfmt: (v, st) => v.toFixed(st < 0.1 ? 2 : st < 1 ? 1 : 0), refs, bands: stageBands(),
    emptyTitle: "Junction temperature", emptyText: "T<sub>KS</sub> and T<sub>max</sub> appear here, one point per iteration.",
    series: [
      { name: "T_KS (smooth max)", short: "T_KS", color: "var(--s1)", vals: S.history.map((h) => [h.iter, h.T_KS]) },
      { name: "T_max", short: "T_max", color: "var(--s2)", vals: S.history.map((h) => [h.iter, h.T_max]) },
    ],
  };
};
const volChart = () => {
  const pre = S.st && S.st.pre, refs = [];
  const reference = resultDesignVolume(pre);
  const unit = reference > 0 ? "%" : " mm³";
  const scale = reference > 0 ? 100 / reference : 1;
  if (isNum(pre?.V_budget_mm3)) refs.push({ y: pre.V_budget_mm3 * scale, label: "budget", dash: "5 4" });
  return {
    label: reference > 0 ? "Diamond percentage of Design parts by iteration" : "Diamond volume by iteration",
    zeroBased: true, yfmt: (v, st) => v.toFixed(st < 1 ? 1 : 0) + unit, refs, bands: stageBands(),
    emptyTitle: "Diamond volume", emptyText: "Diamond use by iteration.",
    series: [{ name: "V_dia", short: "V_dia", color: "var(--s1)", vals: S.history.map((h) => [h.iter, h.V_dia_mm3 * scale]) }],
  };
};
let charts = [];

function renderLegends() {
  $("#volume-chart-unit").textContent = resultDesignVolume(S.st?.pre) > 0 ? "% of Design parts" : "mm³";
  $("#legend-temp").innerHTML = `<span><i style="background:var(--s1)"></i>T<sub>KS</sub></span><span><i style="background:var(--s2)"></i>T<sub>max</sub></span><span><i class="dash"></i>K<sub>j</sub> / bounds</span>`;
  $("#legend-vol").innerHTML = `<span><i style="background:var(--s1)"></i>V<sub>dia</sub></span>${(S.st ? S.st.mode : S.mode) === "problem2" ? `<span><i class="dash"></i>budget</span>` : ""}`;
}

// =================================================================== field slice (canvas)
const FIELD_META = {
  vd_phys: { name: "Diamond fraction v_d", unit: "", ramp: "vd", digits: 3 },
  T: { name: "Temperature", unit: "K", ramp: "T", digits: 2 },
  kappa: { name: "Conductivity κ", unit: "W/mK", ramp: "kappa", digits: 0 },
  speed: { name: "Flow speed", unit: "m/s", ramp: "speed", digits: 2 },
  p: { name: "Static pressure", unit: "Pa", ramp: "p", digits: 2 },
};
const ZNAME = { 1: "chip", 2: "TIM1", 3: "heat sink", 4: "fixed solid" };
const AX = { xy: [0, 1, 2], xz: [0, 2, 1], yz: [1, 2, 0] };  // [horizontal, vertical, fixed]
const AXN = ["x", "y", "z"];

function fieldRange(values) {
  let lo = Infinity, hi = -Infinity;
  for (const value of values) { if (value < lo) lo = value; if (value > hi) hi = value; }
  return hi > lo ? [lo, hi] : [lo, lo + 1];
}

function fieldLegend(field, range, title = "", midpoint = false) {
  if (field === "vd_phys") return diamondLegend(range);
  const meta = FIELD_META[field];
  const ticks = midpoint ? [range[0], (range[0] + range[1]) / 2, range[1]] : range;
  return `<div class="title">${title || meta.name}${meta.unit ? " · " + meta.unit : ""}</div><div class="bar" style="background:${rampCSS(meta.ramp)}"></div><div class="ticks">${ticks.map(value => `<span>${fmt(value, meta.digits)}</span>`).join("")}</div>`;
}

function fieldReading(field, value) {
  if (field === "vd_phys") return value === 1 ? "100% · pure diamond" : `${LocalFraction.entry(value)}%`;
  const meta = FIELD_META[field];
  return `${fmt(value, meta.digits)} ${meta.unit}`;
}

function diamondLegend([low, high], start = 0) {
  const value = LocalFraction.percent;
  const o = displayedConfig()?.optimization;
  if (high === 1 && o?.allow_pure_diamond && Number.isFinite(o.composite_v_max)) {
    const cap = o.composite_v_max;
    const pure = `<div class="insert-key"><i style="background:${rgb(ramp("vd", 1))}"></i>100% pure diamond</div>`;
    if (low > cap) return pure;
    const end = start + (1 - start) * (cap - low) / (1 - low);
    const color = cap > low ? rampCSS("vd", start, end) : rgb(ramp("vd", start));
    const last = cap > low ? `<span>${esc(value(cap))}</span>` : "";
    return `<div class="title">Diamond fraction scale</div><div class="bar" style="background:${color}"></div>
      <div class="ticks"><span>${esc(value(low))}</span>${last}</div>${pure}`;
  }
  const background = high > low ? rampCSS("vd", start) : rgb(ramp("vd", start));
  const ticks = high > low ? `<span>${value(low)}</span><span>${value(high)}</span>` : `<span>${value(low)}</span>`;
  return `<div class="title">Diamond fraction scale</div><div class="bar" style="background:${background}"></div><div class="ticks">${ticks}</div>`;
}

class SliceView {
  constructor(el) {
    this.el = el; this.cv = $("canvas", el); this.pos = { xy: 0, xz: 0, yz: 0 };
    this.baselinePos = { xy: 500, xz: 500, yz: 500 };
    new ResizeObserver(() => this.draw()).observe(el);
    this.cv.addEventListener("mousemove", (e) => this.onMove(e));
    this.cv.addEventListener("mouseleave", () => tip.hide());
    $("#slice-pos").addEventListener("input", (e) => {
      if (resultLayers?.baseline()) {
        this.baselinePos[S.plane] = +e.target.value;
        this.draw();
        return;
      }
      this.pos[S.plane] = +e.target.value;
      if (S.plane === "xy") this.topCoordinate = undefined;
      this.draw();
    });
  }
  resetPosition() {
    const g = S.grid; if (!g) return;
    this.topCoordinate = undefined;
    if (g.kind === "tetra") {
      this.pos = { xy: 50, xz: 50, yz: 50 };
      return;
    }
    const z = g.nodes[2], zc = z.slice(0, -1).map((v, i) => (v + z[i + 1]) / 2);
    // first heat-sink layer above the die: where the diamond core starts
    const ck = Math.floor(g.shape[0] / 2) * g.shape[1] * g.shape[2] + Math.floor(g.shape[1] / 2) * g.shape[2];
    let k = 0; for (; k < g.shape[2]; k++) { const c = S.lookup[ck + k]; if (c >= 0 && g.zone[c] === 3) break; }
    this.pos.xy = clamp(k + 1, 0, zc.length - 1);
    this.pos.xz = Math.floor(g.shape[1] / 2); this.pos.yz = Math.floor(g.shape[0] / 2);
  }
  showDesignSection() {
    if (S.grid?.kind !== "tetra") return;
    const { position, coordinate } = CadViews.defaultTopSection(S.grid, S.fields.vd_phys);
    this.pos.xy = position;
    this.topCoordinate = coordinate;
    S.plane = "xy";
    $$("#plane-seg button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.plane === "xy")));
  }
  domain() {
    const f = S.fields && S.fields[S.field]; if (!f) return [0, 1];
    if (S.field === "vd_phys") return [0, displayedConfig().optimization.v_max];
    let lo = Infinity, hi = -Infinity;
    f.forEach((v, c) => { if (S.field === "kappa" && S.grid.zone[c] !== 3) return; if (v < lo) lo = v; if (v > hi) hi = v; });
    return hi > lo ? [lo, hi] : [lo, lo + 1];
  }
  draw() {
    const cv = this.cv, dpr = devicePixelRatio || 1, W = this.el.clientWidth, H = this.el.clientHeight;
    if (!W || !H) return;
    cv.width = W * dpr; cv.height = H * dpr;
    const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
    const g = S.grid, f = S.fields && S.fields[S.field];
    const [ha, va, fa] = AX[S.plane];
    const slider = $("#slice-pos");
    if (resultLayers?.baseline()) return this.drawBaseline(ctx, W, H, [ha, va, fa]);
    if (!g || !f) {
      ctx.fillStyle = css("--ink-3"); ctx.font = `12.5px ${css("--font")}`; ctx.textAlign = "center";
      ctx.fillText("Fields appear once the first iteration has been solved.", W / 2, H / 2);
      $("#slice-cbar").innerHTML = ""; $("#slice-val").textContent = "—"; this.geo = null; return;
    }
    if (g.kind === "tetra") return this.drawCad(ctx, W, H, [ha, va, fa]);
    const nf = g.shape[fa]; slider.max = nf - 1; this.pos[S.plane] = clamp(this.pos[S.plane], 0, nf - 1); slider.value = this.pos[S.plane];
    const p = this.pos[S.plane], fn = g.nodes[fa];
    $("#slice-axis").textContent = AXN[fa];
    $("#slice-val").textContent = `${AXN[fa]} = ${fmt((fn[p] + fn[p + 1]) / 2, 2)} mm`;
    const hn = g.nodes[ha], vn = g.nodes[va];
    const padL = 18, padR = 18, padT = 18, padB = 56;
    const sx = (W - padL - padR) / (hn.at(-1) - hn[0]), sy = (H - padT - padB) / (vn.at(-1) - vn[0]);
    const s = Math.min(sx, sy);
    const ox = padL + (W - padL - padR - s * (hn.at(-1) - hn[0])) / 2, oy = padT + (H - padT - padB - s * (vn.at(-1) - vn[0])) / 2;
    const PX = (v) => ox + (v - hn[0]) * s, PY = (v) => oy + (vn.at(-1) - v) * s;
    this.geo = { ha, va, fa, p, PX, PY, s, hn, vn };
    const [d0, d1] = this.domain(), meta = FIELD_META[S.field];
    const nonDesign = css("--nondesign");
    const [nx, ny, nz] = g.shape, idx = [0, 0, 0];
    idx[fa] = p;
    for (let i = 0; i < hn.length - 1; i++) {
      idx[ha] = i;
      for (let j = 0; j < vn.length - 1; j++) {
        idx[va] = j;
        const c = S.lookup[(idx[0] * ny + idx[1]) * nz + idx[2]];
        if (c < 0) continue;
        const z = g.zone[c];
        ctx.fillStyle = (S.field !== "T" && z !== 3) ? nonDesign : rgb(ramp(meta.ramp, (f[c] - d0) / (d1 - d0 || 1)));
        const x0 = PX(hn[i]), x1 = PX(hn[i + 1]), y0 = PY(vn[j + 1]), y1 = PY(vn[j]);
        ctx.fillRect(x0, y0, x1 - x0 + 0.6, y1 - y0 + 0.6);
      }
    }
    // hairline outline of the solid (edges between meshed and empty cells)
    ctx.strokeStyle = css("--line-strong"); ctx.lineWidth = 1; ctx.beginPath();
    const at = (i, j) => { if (i < 0 || j < 0 || i >= hn.length - 1 || j >= vn.length - 1) return -1; idx[ha] = i; idx[va] = j; return S.lookup[(idx[0] * ny + idx[1]) * nz + idx[2]]; };
    for (let i = 0; i < hn.length - 1; i++) for (let j = 0; j < vn.length - 1; j++) {
      if (at(i, j) < 0) continue;
      const x0 = PX(hn[i]), x1 = PX(hn[i + 1]), y0 = PY(vn[j + 1]), y1 = PY(vn[j]);
      if (at(i - 1, j) < 0) { ctx.moveTo(x0, y0); ctx.lineTo(x0, y1); }
      if (at(i + 1, j) < 0) { ctx.moveTo(x1, y0); ctx.lineTo(x1, y1); }
      if (at(i, j - 1) < 0) { ctx.moveTo(x0, y1); ctx.lineTo(x1, y1); }
      if (at(i, j + 1) < 0) { ctx.moveTo(x0, y0); ctx.lineTo(x1, y0); }
    }
    ctx.stroke();
    // chip footprint in the top view, for orientation
    if (S.plane === "xy" && g.chip) {
      const [cw, chh] = g.chip.size, [ox2, oy2] = g.chip.offset;
      ctx.setLineDash([4, 4]); ctx.strokeStyle = css("--ink"); ctx.globalAlpha = 0.55; ctx.lineWidth = 1;
      ctx.strokeRect(PX(ox2 - cw / 2), PY(oy2 + chh / 2), cw * s, chh * s);
      ctx.setLineDash([]); ctx.globalAlpha = 1;
    }
    // airflow arrow along the flow axis (y)
    const flowAxis = displayedConfig().exterior.flow_axis === "x" ? 0 : 1;
    ctx.strokeStyle = css("--ink-3"); ctx.fillStyle = css("--ink-3"); ctx.font = `10.5px ${css("--font")}`; ctx.lineWidth = 1.2;
    if (ha === flowAxis || va === flowAxis) {
      const horiz = ha === flowAxis;
      const ax = horiz ? PX(hn[0]) : ox - 9, ay = horiz ? PY(vn[0]) + 14 : PY(vn[0]);
      const bx = horiz ? PX(hn.at(-1)) : ax, by = horiz ? ay : PY(vn.at(-1));
      ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
      ctx.beginPath();
      if (horiz) { ctx.moveTo(bx, by); ctx.lineTo(bx - 6, by - 3.5); ctx.lineTo(bx - 6, by + 3.5); }
      else { ctx.moveTo(bx, by); ctx.lineTo(bx - 3.5, by + 6); ctx.lineTo(bx + 3.5, by + 6); }
      ctx.fill();
      ctx.textAlign = horiz ? "left" : "center";
      if (horiz) ctx.fillText("airflow", ax, ay + 13); else { ctx.save(); ctx.translate(ax - 6, (ay + by) / 2); ctx.rotate(-Math.PI / 2); ctx.fillText("airflow", 0, 0); ctx.restore(); }
    }
    $("#slice-hint").textContent = `${{ xy: "Top view", xz: "Front section", yz: "Side section" }[S.plane]} · ${fmt(hn.at(-1) - hn[0], 0)} × ${fmt(vn.at(-1) - vn[0], 1)} mm`;
    $("#slice-cbar").innerHTML = fieldLegend(S.field, [d0, d1], "", true) + (S.field !== "T"
      ? `<div class="swatches"><span><i style="background:var(--nondesign)"></i>chip / TIM1 (fixed)</span></div>` : "");
  }
  drawCad(ctx, width, height, axes) {
    const [ha, va, fa] = axes, position = this.pos[S.plane];
    const cut = CadViews.section(S.grid, axes, position, S.plane === "xy" ? this.topCoordinate : undefined);
    const visible = resultLayers?.visible();
    const polygons = visible ? cut.polygons.filter(p => visible.has(S.grid.entity[p.cell])) : cut.polygons;
    this.paintCut(ctx, width, height, axes, cut, polygons, this.domain(), false);
    const slider = $("#slice-pos"); slider.max = CadViews.sectionSteps; slider.value = position;
    $("#slice-axis").textContent = AXN[fa];
    $("#slice-val").textContent = `${AXN[fa]} = ${fmt(cut.value, 2)} mm`;
    $("#slice-hint").textContent = "STEP mesh section";
  }
  drawBaseline(ctx, width, height, axes) {
    const bounds = resultLayers.bounds();
    if (this.baselineBounds !== bounds) {
      this.baselineBounds = bounds;
      this.baselinePos = { xy: resultLayers.topPosition(), xz: 500, yz: 500 };
    }
    const [, , fa] = axes, position = this.baselinePos[S.plane];
    const coordinate = bounds.lo[fa] + (bounds.hi[fa] - bounds.lo[fa]) * (position + 0.5) / 1001;
    const slider = $("#slice-pos"); slider.max = 1000; slider.value = position;
    $("#slice-axis").textContent = AXN[fa];
    $("#slice-val").textContent = `${AXN[fa]} = ${fmt(coordinate, 3)} mm`;
    $("#slice-hint").textContent = resultLayers.currentCheckpoint() ? "OpenFOAM section" : "Baseline CHT section";
    const cut = resultLayers.section(S.plane, position, S.field);
    if (!cut?.parts?.length) {
      this.geo = null;
      $("#slice-cbar").innerHTML = "";
      ctx.fillStyle = css("--ink-3"); ctx.font = `12.5px ${css("--font")}`; ctx.textAlign = "center";
      ctx.fillText(cut?.error || (cut ? "No selected region at this section." : "Loading CHT section…"), width / 2, height / 2);
      return;
    }
    const polygons = [];
    for (const part of cut.parts) {
      part.triangles.forEach((triangle, index) => {
        polygons.push({ cell: polygons.length, points: triangle.map(i => part.points[i]),
          entity: part.entity, value: part.values[index] });
      });
    }
    this.paintCut(ctx, width, height, axes, resultLayers.renderBounds(), polygons, resultLayers.range(S.field), true);
  }
  paintCut(ctx, width, height, axes, bounds, polygons, range, baseline) {
    const [ha, va] = axes;
    const frame = { w: bounds.hi[ha] - bounds.lo[ha], h: bounds.hi[va] - bounds.lo[va] };
    const scale = Math.min((width - 32) / frame.w, (height - 67) / frame.h);
    if (!(scale > 0)) return;
    const x = (width - frame.w * scale) / 2, y = (height - 34 - frame.h * scale) / 2;
    const px = value => x + (value - bounds.lo[ha]) * scale;
    const py = value => y + (bounds.hi[va] - value) * scale;
    this.geo = { cad: polygons, baseline, toX: pixel => bounds.lo[ha] + (pixel - x) / scale,
      toY: pixel => bounds.hi[va] - (pixel - y) / scale };
    const [lo, hi] = range, meta = FIELD_META[S.field];
    for (const { cell, points, value } of polygons) {
      ctx.beginPath();
      points.forEach(([a, b], i) => i ? ctx.lineTo(px(a), py(b)) : ctx.moveTo(px(a), py(b)));
      ctx.closePath();
      const color = !baseline && S.field === "vd_phys" && S.grid.zone[cell] !== 3 ? css("--nondesign")
        : rgb(ramp(meta.ramp, ((baseline ? value : S.fields[S.field][cell]) - lo) / (hi - lo || 1)));
      ctx.fillStyle = ctx.strokeStyle = color; ctx.lineWidth = 0.5; ctx.fill(); ctx.stroke();
    }
    $("#slice-cbar").innerHTML = fieldLegend(S.field, range);
  }
  onMove(e) {
    const G = this.geo; if (!G || (!G.baseline && !S.fields)) return tip.hide();
    const r = this.cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    if (G.cad) {
      const cell = CadViews.hit(G.cad, G.toX(mx), G.toY(my));
      if (cell === undefined) return tip.hide();
      const meta = FIELD_META[S.field];
      if (G.baseline) {
        const sample = G.cad[cell];
        const name = S.cadMetadata?.solids.find(part => part.id === sample.entity)?.name || `Region ${sample.entity}`;
        return tip.show(`<div class="t-head">${esc(name)}</div><div class="t-row"><span>${meta.name}</span><span>${fmt(sample.value, meta.digits)} ${meta.unit}</span></div>`, e.clientX, e.clientY);
      }
      return tip.show(`<div class="t-head">Solid ${S.grid.entity[cell]} · ${ZNAME[S.grid.zone[cell]]}</div><div class="t-row"><span></span><span>${meta.name}</span><span>${fieldReading(S.field, S.fields[S.field][cell])}</span></div>`, e.clientX, e.clientY);
    }
    const hv = G.hn[0] + (mx - G.PX(G.hn[0])) / G.s, vv = G.vn.at(-1) - (my - G.PY(G.vn.at(-1))) / G.s;
    const bs = (arr, v) => { if (v < arr[0] || v > arr.at(-1)) return -1; let lo = 0, hi = arr.length - 1; while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (arr[mid] <= v) lo = mid; else hi = mid; } return lo; };
    const i = bs(G.hn, hv), j = bs(G.vn, vv); if (i < 0 || j < 0) return tip.hide();
    const g = S.grid, idx = [0, 0, 0]; idx[G.ha] = i; idx[G.va] = j; idx[G.fa] = G.p;
    const c = S.lookup[(idx[0] * g.shape[1] + idx[1]) * g.shape[2] + idx[2]]; if (c < 0) return tip.hide();
    const ctr = [0, 1, 2].map((a) => (g.nodes[a][idx[a]] + g.nodes[a][idx[a] + 1]) / 2);
    const row = (k, lab) => `<div class="t-row"><span></span><span>${lab}</span><span>${fieldReading(k, S.fields[k][c])}</span></div>`;
    tip.show(`<div class="t-head">${ZNAME[g.zone[c]]}</div><div class="t-row"><span></span><span>x, y, z</span><span>${ctr.map((v) => fmt(v, 2)).join(", ")} mm</span></div>${
      g.zone[c] === 3 ? row("vd_phys", "v<sub>d</sub>") : ""}${row("T", "T")}${row("kappa", "κ")}`, e.clientX, e.clientY);
  }
}

// =================================================================== 3D design view
class View3D {
  constructor(el) {
    this.el = el; this.cv = $("#v3d-model", el); this.axes = $("#v3d-axes", el);
    this.ports = $("#v3d-ports", el);
    this.camera = new Preview3D.Camera();
    this.renderer = new Preview3D.Renderer(this.cv);
    this.cover = $("#v3d-cover");
    new ResizeObserver(() => this.draw()).observe(el);
    let drag = null;
    this.cv.addEventListener("pointerdown", (e) => {
      if (drag || e.button !== 0) return;
      drag = { x: e.clientX, y: e.clientY, pointer: e.pointerId };
      this.cv.setPointerCapture(e.pointerId);
      el.classList.add("drag");
    });
    this.cv.addEventListener("pointermove", (e) => {
      if (drag?.pointer !== e.pointerId) return;
      this.orbit(e.clientX - drag.x, e.clientY - drag.y, e.shiftKey);
      drag.x = e.clientX; drag.y = e.clientY;
    });
    this.cv.addEventListener("lostpointercapture", () => { drag = null; el.classList.remove("drag"); });
    this.cv.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.camera.zoom = clamp(this.camera.zoom * Math.exp(-e.deltaY * 0.0012), 0.5, 4);
      this.request();
    }, { passive: false });
    this.cv.addEventListener("dblclick", () => this.resetCamera());
    this.cv.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] }[e.key];
      if (!step && e.key !== "Home") return;
      e.preventDefault();
      if (step) this.orbit(e.shiftKey ? step[0] || step[1] : step[0], step[1], e.shiftKey);
      else this.resetCamera();
    });
    $("#v3d-thr").addEventListener("input", () => this.refreshScene());
    this.cover.addEventListener("change", () => this.setScene());
    $("#v3d-edges").addEventListener("change", () => this.request());
  }
  orbit(dx, dy, roll) {
    this.camera.orbit(dx, dy, Math.min(this.el.clientWidth, this.el.clientHeight), roll);
    this.request();
  }
  resetCamera() { this.camera.reset(); this.request(); }
  request() { if (!this.raf) this.raf = requestAnimationFrame(() => { this.raf = 0; this.draw(); }); }
  refreshScene() {
    if (!this.sceneFrame) this.sceneFrame = requestAnimationFrame(() => { this.sceneFrame = 0; this.setScene(); });
  }
  setGeometry(faces, edges, bounds, field = "vd_phys", range = [0, 1], flow = []) {
    if (!Number.isFinite(bounds.lo[0])) return;
    const solid = { chip: css("--chip3d"), tim: css("--tim3d"), sink: css("--nondesign"),
      fixed: css("--line-strong"), fluid: css("--s1") };
    const colors = Object.fromEntries(Object.entries(solid).map(([name, value]) => [name, hex2rgb(value).map(v => v / 255)]));
    const [r, g, b, a] = css("--edge3d").match(/[\d.]+/g).map(Number);
    const [lo, hi] = range;
    const color = face => {
      if (face.color) return colors[face.color];
      const t = face.value === undefined ? face.t : (face.value - lo) / (hi - lo || 1);
      return ramp(FIELD_META[field].ramp, t).map(v => v / 255);
    };
    this.renderer.setScene(faces, edges, bounds, face => [...color(face), face.alpha ?? 1],
      [r / 255, g / 255, b / 255, a ?? 1], flow);
    this.request();
  }
  draw() {
    const width = this.el.clientWidth, height = this.el.clientHeight;
    this.renderer.draw(this.camera, width, height, $("#v3d-edges").checked);
    Preview3D.drawAxes(this.axes, this.camera.matrix(), css("--ink-3"));
    ResultLayers.drawPorts(this.ports, this.portMarkers || [], this.renderer, this.camera, width, height, css("--sunken"));
  }

  setSubtitle(text) {
    const subtitle = $("#v3d-sub");
    subtitle.textContent = text;
    subtitle.title = text;
  }

  setScene() {
    const cfg = displayedConfig();
    renderDistributionFraction();
    const slider = $("#v3d-thr"), vmax = cfg?.optimization.v_max ?? 0.6;
    slider.min = Math.min(0.02, vmax);
    slider.max = vmax;
    const threshold = +slider.value;
    $("#v3d-thr-val").textContent = LocalFraction.percent(threshold);
    const field = S.field;
    const isStep = Boolean(cfg?.cad);
    const baseline = isStep && resultLayers?.baseline();
    const checkpoint = resultLayers?.currentCheckpoint();
    const flowInfo = isStep ? resultLayers?.getFlow() : null;
    const flow = flowInfo ? ResultLayers.flowSegments(flowInfo.lines, value => {
      const [lo, hi] = flowInfo.range;
      return [...ramp("speed", (value - lo) / (hi - lo || 1)).map(v => v / 255), 1];
    }) : [];
    const flowLegend = flowInfo && field !== "speed"
      ? `<div class="flow-legend">${fieldLegend("speed", flowInfo.range, resultLayers.streamlinesLabel())}</div>` : "";
    this.portMarkers = isStep && (field === "T" || flow.length) ? resultLayers?.markers() : [];
    const showThreshold = !isStep || (!baseline && field === "vd_phys");
    $("#v3d-thr-label").hidden = slider.hidden = $("#v3d-thr-val").hidden = !showThreshold;
    if (baseline) {
      const scene = resultLayers.scene(field);
      const range = resultLayers.range(field);
      $("#v3d-cover-row").hidden = true;
      $("#v3d-title").textContent = FIELD_META[field].name;
      this.setSubtitle(checkpoint ? `OpenFOAM · Step ${checkpoint.iteration}` : "Baseline CHT");
      $("#v3d-cbar").innerHTML = fieldLegend(field, range) + flowLegend;
      this.setGeometry(scene.faces, scene.edges, scene.bbox, field, range, flow);
      return;
    }
    const cad = S.grid?.kind === "tetra" ? S.grid : !S.grid && S.cadSurface;
    const hasResults = Boolean(cad?.cells && S.fields?.vd_phys);
    if (this.hasResults !== hasResults) this.cover.value = hasResults ? "hidden" : "solid";
    this.hasResults = hasResults;
    const covers = cad ? CadViews.covers(S.cadMetadata?.solids, cfg.cad.parts) : new Set();
    $("#v3d-cover-row").hidden = !covers.size || Boolean(hasResults && resultLayers);
    $("#v3d-title").textContent = hasResults && field !== "vd_phys" ? FIELD_META[field].name : "Diamond distribution";
    if (cad) {
      const visible = hasResults ? resultLayers?.visible() : undefined;
      const opacity = resultLayers?.opacity || (() => 1);
      if (visible && field !== "vd_phys" && S.fields[field]) {
        const scene = CadViews.scalarSurface(cad, visible, S.fields[field], opacity);
        const range = fieldRange(S.fields[field]);
        this.setSubtitle("Optimisation · solid cells");
        $("#v3d-cbar").innerHTML = fieldLegend(field, range) + flowLegend;
        this.setGeometry(scene.faces, scene.edges, scene.bbox, field, range, flow);
        return;
      }
      const scene = CadViews.surface(cad, cfg.cad.parts, S.fields, threshold, vmax, covers,
        visible ? "solid" : this.cover.value, visible, opacity);
      this.setSubtitle(hasResults
        ? `${scene.cellCount.toLocaleString()} tetrahedra at or above threshold` : "STEP geometry · drag to rotate");
      const coolant = !hasResults && Object.values(cfg.cad.parts).some(part => part.role === "fluid");
      $("#v3d-cbar").innerHTML = (hasResults
        ? diamondLegend([threshold, vmax], threshold / (vmax || 1))
        : `<div class="swatches"><span><i style="background:var(--chip3d)"></i>Chip</span><span><i style="background:var(--tim3d)"></i>TIM1</span><span><i style="background:var(--nondesign)"></i>Solid</span>${coolant ? `<span><i style="background:var(--s1)"></i>Coolant</span>` : ""}</div>`) + flowLegend;
      this.setGeometry(scene.faces, scene.edges, scene.bbox, "vd_phys", [0, 1], flow);
      return;
    }
    const blocks = S.grid ? S.grid.blocks : (S.preview && S.preview.blocks) || [];
    const faces = [], edgeSet = new Map();
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    const box = (a, b, color) => {
      const [x0, y0, z0] = a, [x1, y1, z1] = b;
      const P = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]];
      [[[0, 3, 2, 1], [0, 0, -1]], [[4, 5, 6, 7], [0, 0, 1]], [[0, 1, 5, 4], [0, -1, 0]], [[2, 3, 7, 6], [0, 1, 0]], [[1, 2, 6, 5], [1, 0, 0]], [[3, 0, 4, 7], [-1, 0, 0]]]
        .forEach(([q, n]) => faces.push({ p: q.map((i) => P[i]), n, color }));
    };
    // outline = crease edges of the union of blocks: exterior faces only, and only edges where
    // two exterior faces with different normals meet (drops internal block subdivisions)
    const faceCount = new Map(), extFaces = [];
    const blockFaces = (b) => [0, 1, 2].flatMap((a) => {
      const [u, v] = [0, 1, 2].filter((x) => x !== a);
      return [[b.min[a], -1], [b.max[a], 1]].map(([cc, sg]) => ({ a, u, v, c: cc, sg, u0: b.min[u], u1: b.max[u], v0: b.min[v], v1: b.max[v] }));
    });
    const fkey = (f) => [f.a, f.c, f.u0, f.u1, f.v0, f.v1].map((x) => (typeof x === "number" ? x.toFixed(4) : x)).join("|");
    blocks.forEach((b) => {
      for (let a = 0; a < 3; a++) { lo[a] = Math.min(lo[a], b.min[a]); hi[a] = Math.max(hi[a], b.max[a]); }
      if (b.zone === "chip" || b.zone === "tim1") box(b.min, b.max, b.zone === "chip" ? "chip" : "tim");
      blockFaces(b).forEach((f) => { const k = fkey(f); faceCount.set(k, (faceCount.get(k) || 0) + 1); extFaces.push([k, f]); });
    });
    const pt = (f, uu, vv) => { const P = [0, 0, 0]; P[f.a] = f.c; P[f.u] = uu; P[f.v] = vv; return P; };
    extFaces.forEach(([k, f]) => {
      if (faceCount.get(k) !== 1) return;
      const q = [pt(f, f.u0, f.v0), pt(f, f.u1, f.v0), pt(f, f.u1, f.v1), pt(f, f.u0, f.v1)];
      for (let i = 0; i < 4; i++) {
        const A = q[i], B = q[(i + 1) % 4];
        const ek = [A, B].map((p) => p.map((x) => x.toFixed(4)).join(",")).sort().join("|");
        const e = edgeSet.get(ek) || { pts: [A, B], normals: new Set() };
        e.normals.add(`${f.a}${f.sg}`); edgeSet.set(ek, e);
      }
    });
    const edges = [...edgeSet.values()].filter((e) => e.normals.size >= 2).map((e) => e.pts);
    let nVox = 0;
    const f = S.fields && S.fields.vd_phys;
    if (S.grid && f) {
      const g = S.grid, [nx, ny, nz] = g.shape, thr = threshold;
      const vox = new Uint8Array(nx * ny * nz);
      g.cells.forEach((fl, c) => { if (g.zone[c] === 3 && f[c] >= thr) { vox[fl] = 1; nVox++; } });
      const N = g.nodes;
      const dirs = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];
      g.cells.forEach((fl, c) => {
        if (!vox[fl]) return;
        const k = fl % nz, j = ((fl - k) / nz) % ny, i = Math.floor(fl / (ny * nz));
        const x0 = N[0][i], x1 = N[0][i + 1], y0 = N[1][j], y1 = N[1][j + 1], z0 = N[2][k], z1 = N[2][k + 1];
        const t = 0.18 + 0.82 * clamp(f[c] / (vmax || 1), 0, 1);
        dirs.forEach((d) => {
          const ii = i + d[0], jj = j + d[1], kk = k + d[2];
          if (ii >= 0 && jj >= 0 && kk >= 0 && ii < nx && jj < ny && kk < nz && vox[(ii * ny + jj) * nz + kk]) return;
          let p;
          if (d[0]) { const x = d[0] > 0 ? x1 : x0; p = [[x, y0, z0], [x, y1, z0], [x, y1, z1], [x, y0, z1]]; }
          else if (d[1]) { const y = d[1] > 0 ? y1 : y0; p = [[x0, y, z0], [x1, y, z0], [x1, y, z1], [x0, y, z1]]; }
          else { const z = d[2] > 0 ? z1 : z0; p = [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]]; }
          faces.push({ p, n: d, t });
        });
      });
      this.setSubtitle(`${nVox.toLocaleString()} cells with v_d ≥ ${LocalFraction.percent(thr)} · drag to orbit`);
    } else {
      this.setSubtitle(S.grid ? "waiting for the first design…" : "geometry preview · drag to orbit");
    }
    $("#v3d-cbar").innerHTML = (f ? diamondLegend([threshold, vmax], 0.18 + 0.82 * threshold / (vmax || 1)) : "") + `<div class="swatches"><span><i style="background:var(--chip3d)"></i>chip</span><span><i style="background:var(--tim3d)"></i>TIM1</span><span><i style="border:1px solid var(--edge3d)"></i>Cu outline</span></div>`;
    this.setGeometry(faces, edges, { lo, hi });
  }


}

// =================================================================== bottom tabs
function renderLog() {
  const el = $("#log");
  if (!S.logs.length) { el.innerHTML = `<span style="color:var(--ink-3)">${S.job ? "Starting…" : "No run yet."}</span>`; return; }
  const atBottom = el.parentElement.scrollTop + el.parentElement.clientHeight >= el.parentElement.scrollHeight - 30;
  el.innerHTML = S.logs.slice(-600).map((l) => { const lv = / ERROR /.test(l) ? "ERROR" : / WARNING /.test(l) ? "WARNING" : ""; return `<div class="${lv}">${esc(l)}</div>`; }).join("");
  if (atBottom) el.parentElement.scrollTop = el.parentElement.scrollHeight;
}
function renderTable() {
  const h = S.history;
  if (!h.length) { $("#tab-table").innerHTML = `<span style="color:var(--ink-3)">The iteration history appears here as a table.</span>`; return; }
  const prev = $("#tab-table .table-wrap"), sl = prev ? prev.scrollLeft : 0, stp = prev ? prev.scrollTop : 0;
  const reference = resultDesignVolume(S.st?.pre);
  $("#tab-table").innerHTML = `<div class="table-wrap"><table class="data"><thead><tr><th>it</th><th>phase</th><th>β</th><th>T<sub>max</sub> K</th><th>T<sub>KS</sub> K</th><th>V<sub>dia</sub> mm³</th><th>% of Design parts</th><th>objective</th><th>constraint</th><th>Δx</th><th>grey</th></tr></thead><tbody>${
    h.map((r) => `<tr><td>${r.iter}</td><td style="text-align:left">${phaseLabel(r, "projection")}</td><td>${r.beta_proj ? r.beta_proj : "—"}</td><td>${fmt(r.T_max, 3)}</td><td>${fmt(r.T_KS, 3)}</td><td>${fmt(r.V_dia_mm3, 1)}</td><td>${fmt(BudgetRange.percent(r.V_dia_mm3, reference), 2)}</td><td>${fmt(r.objective, 5)}</td><td>${fmt(r.constraint, 4)}</td><td>${fmt(r.change, 4)}</td><td>${fmt(r.grayness, 3)}</td></tr>`).join("")}</tbody></table></div>`;
  const wrap = $("#tab-table .table-wrap");
  wrap.scrollLeft = sl; wrap.scrollTop = stp;
  const edge = () => wrap.classList.toggle("scrolled", wrap.scrollLeft > 2);
  wrap.addEventListener("scroll", edge, { passive: true }); edge();
}
function renderDistributionFraction() {
  const bar = $("#distribution-fraction");
  const verified = S.st?.summary?.verified_final, stats = verified?.local_fraction;
  bar.hidden = !stats || S.field !== "vd_phys" || Boolean(resultLayers?.baseline());
  if (bar.hidden) return;
  const { maximum, mean } = stats;
  const facts = [
    `Allowed ${LocalFraction.describe(stats, verified.quantized_to)}`,
    `Actual max ${LocalFraction.percent(maximum)}`,
    `Actual mean ${LocalFraction.percent(mean)}`,
  ];
  $("#distribution-fraction-facts").textContent = facts.join(" · ");
}

function renderFinalLocalFraction(stats, dl, levels) {
  const heading = `<section id="local-fraction-summary" tabindex="-1"><h4>Local diamond fraction</h4>`;
  if (!stats) return `${heading}<p class="caption">Local fraction statistics are unavailable for this run.</p></section>`;
  const { minimum, maximum, minimum_positive, mean, has_zero, within_bounds, min_mode } = stats;
  const value = LocalFraction.percent;
  return heading + dl([
    ["Actual minimum", value(minimum)], ["Actual maximum", maximum === 1 ? "100% (pure diamond)" : value(maximum)],
    ["Smallest positive fraction", value(minimum_positive)], ["Volume-weighted mean", value(mean)],
    ["Pure copper cells", typeof has_zero === "boolean" ? (has_zero ? "Present" : "None") : undefined],
    ["Allowed range", esc(LocalFraction.describe(stats, levels))],
    ["Pure diamond inserts", typeof stats.allow_pure_diamond === "boolean" ? (stats.allow_pure_diamond ? "Allowed at 100%" : "Off") : undefined],
    ["Minimum applies to", min_mode === "filled" ? "Diamond-filled cells" : LocalFraction.scopes[min_mode]],
    ["Range check", within_bounds === true ? `<span style="color:var(--good)">✓ Within limits</span>` :
      within_bounds === false ? `<span style="color:var(--critical)">✕ Outside limits</span>` : undefined],
  ]) + "</section>";
}

function recipeLabel(key) {
  const fraction = Number(key);
  if (fraction === 0) return "Pure copper · 0%";
  if (fraction === 1) return "Pure diamond · 100%";
  return `Composite · ${esc(LocalFraction.percent(fraction))}`;
}

function renderSummary() {
  const st = S.st, s = st && st.summary;
  renderDistributionFraction();
  const download = $("#manufacturing-download");
  const canDownload = Boolean(st?.status === "done" && s?.files?.manufacturing_csv);
  $("#summary-actions").hidden = !canDownload;
  if (canDownload) download.href = `/api/jobs/${encodeURIComponent(st.id)}/manufacturing`;
  else download.removeAttribute("href");
  if (s?.problem1_diagnostic && !s.verified_final) {
    const recorded = s.problem1_diagnostic;
    $("#summary-content").innerHTML = `<h4>${esc(Problem1Diagnostics.statusLabel(recorded.status))}</h4>
      <p>${esc(recorded.reason || "")}</p><dl>${Problem1Diagnostics.statistics(recorded, fmt)
        .map(([label, value]) => `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>`;
    return;
  }
  if (!s) {
    $("#summary-content").innerHTML = st && st.error ? `<div class="form-error" style="white-space:pre-wrap">${esc(st.error)}</div>` : `<span style="color:var(--ink-3)">Results appear here after a run finishes.</span>`;
    return;
  }
  const vf = s.verified_final, b = s.bom, p = s.stage0 || {};
  const reference = vf.V_design_parts_mm3 ?? resultDesignVolume(p);
  const dl = (rows) => `<dl>${rows.filter((r) => r[1] !== undefined && r[1] !== null).map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
  const levels = b.composite_volume_per_level_mm3 || b.volume_per_level_mm3;
  const trace = s.transient?.t_s?.length ? s.transient : null;
  const transfer = s.baseline_transfer;
  $("#summary-content").innerHTML = `<div class="kv">
    <section><h4>Verified design</h4>${dl([["T<sub>KS</sub>", `${fmt(vf.T_KS, 3)} K`], ["T<sub>max</sub>", `${fmt(vf.T_max, 3)} K`],
      ["Diamond", BudgetRange.describe(vf.V_dia_mm3, reference)], ["Design parts volume", reference > 0 ? `${fmt(reference)} mm³` : undefined],
      ["K<sub>j</sub>", isNum(vf.K_j) ? `${fmt(vf.K_j, 3)} K` : undefined], ["Diamond budget", isNum(vf.V_budget_mm3) ? BudgetRange.describe(vf.V_budget_mm3, reference) : undefined],
      ["Constraint", vf.constraint_satisfied ? `<span style="color:var(--good)">✓ satisfied</span>` : `<span style="color:var(--critical)">✕ violated</span>`],
      ...(vf.xy_gradient ? [
        ["XY gradient", vf.xy_gradient.mode === "hard" ? "Hard limit" : "Soft penalty"],
        ["Max jump / threshold", `${fmt(vf.xy_gradient.max_jump_pp,2)} / ${fmt(vf.xy_gradient.limit_pp,2)} pp`],
        ["Above threshold", `${fmt(vf.xy_gradient.violations,0)} of ${fmt(vf.xy_gradient.pairs,0)} neighbouring pairs`],
        ["Area above threshold", `${fmt(vf.xy_gradient.over_area_mm2,2)} mm²`]
      ] : []),
      ["Final recipes", vf.quantized_to ? vf.quantized_to.map(v => esc(LocalFraction.percent(v))).join(" / ") :
        vf.local_fraction?.allow_pure_diamond ? (vf.local_fraction.composite_v_max === 0 ? "Copper or pure diamond" : "Composite range or 100% insert") : "Continuous"], ["Iterations", s.iterations], ["Wall time", isNum(s.wall_time_s) ? fmtTime(s.wall_time_s) : undefined]])}</section>
    <section><h4>Stage 0 bounds</h4>${dl([["k<sub>d,eff</sub>", `${fmt(p.kd_eff, 1)} W/mK`], ["d<sub>crit</sub>", `${fmt(p.d_crit_um, 2)} µm`], ["ratio k̃", fmt(p.k_ratio_vmax, 2)],
      ["T<sub>KS</sub> pure Cu", `${fmt(p.T_KS_Cu, 3)} K`], ["T<sub>KS</sub> full v<sub>max</sub>", `${fmt(p.T_KS_vmax, 3)} K`],
      ["T<sub>max</sub> best uniform", isNum(p.T_max_best) ? `${fmt(p.T_max_best, 3)} K at ${LocalFraction.percent(p.v_best)}` : undefined],
      ["T<sub>max</sub> at minimum loading", isNum(p.T_max_low) ? `${fmt(p.T_max_low, 3)} K at ${LocalFraction.percent(p.v_low)}` : undefined],
      ["KS β used", isNum(p.ks_beta_effective) ? `${fmt(p.ks_beta_effective, 2)} 1/K${p.ks_shift ? " · damped shift" : ""}` : undefined],
      ["Cells / design", `${(p.n_cells || 0).toLocaleString()} / ${(p.n_design || 0).toLocaleString()}`],
      ["Design voxels", isNum(p.n_voxels) ? p.n_voxels.toLocaleString() : undefined]])}</section>
    <section><h4>Bill of materials</h4>${dl([["Eligible design volume", `${fmt(b.heat_sink_volume_mm3, 0)} mm³`], ["Diamond", `${fmt(b.diamond_volume_mm3, 1)} mm³ · ${fmt(b.diamond_mass_g, 2)} g`],
      ["Copper", `${fmt(b.copper_volume_mm3, 0)} mm³ · ${fmt(b.copper_mass_g, 1)} g`], ["Mean v<sub>d</sub> in eligible region", LocalFraction.percent(vf.local_fraction?.mean ?? b.mean_diamond_fraction)],
      ["Pure diamond inserts", isNum(b.pure_diamond_volume_mm3) ? `${fmt(b.pure_diamond_volume_mm3, 2)} mm³${isNum(b.pure_diamond_mass_g) ? ` · ${fmt(b.pure_diamond_mass_g, 3)} g` : ""}` : undefined],
      ...(levels ? Object.entries(levels).filter(([k]) => Number(k) !== 1 || !isNum(b.pure_diamond_volume_mm3))
        .sort(([a], [b]) => Number(a) - Number(b)).map(([k, v]) => [recipeLabel(k), `${fmt(v, 2)} mm³`]) : [])])}</section>
    ${renderFinalLocalFraction(vf.local_fraction, dl, vf.quantized_to)}
    ${transfer ? `<section><h4>OpenFOAM wall data</h4>${dl([
      ["Study", transfer.study_id ? esc(transfer.study_id) : undefined],
      ["Reused baseline", transfer.baseline_study_id ? esc(transfer.baseline_study_id) : undefined],
      ["CFD baseline iteration", isNum(transfer.CFD_iteration) ? fmt(transfer.CFD_iteration, 0) : undefined],
      ["CFD pure-copper peak", `${fmt(transfer.CFD_peak_K, 3)} K`],
      ["Thego pure-copper replay peak", `${fmt(transfer.FEM_pure_Cu_K, 3)} K`],
      ["Replay difference", `${fmt(transfer.replay_difference_K, 3)} K`],
    ])}</section>` : ""}
  </div>${trace ? TransientTrace.render(trace, vf, fmt, helpIcon) : ""}<div class="path">${esc(st.out_dir)}</div>`;
  if (trace) TransientTrace.bind($("#tab-summary"), trace, fmt, tip);
}

async function openRun(path) {
  runsMenu.close();
  if (isRunning()) return toast("Stop the current run before opening a previous result.");
  let request = ++caseRequest;
  const finishExportSwitch = engineeringExport?.beginSwitch?.();
  try {
    const r = await post("/api/runs/open", { path });
    if (request !== caseRequest || isRunning()) return;
    if (r.case !== S.caseName) {
      const selection = selectCase(r.case, r.project_id);
      request = caseRequest;
      if (!await selection || request !== caseRequest) return;
    }
    cadControls.showResults();
    attachJob(r.job, r.config);
    return true;
  } catch (e) { if (request === caseRequest) toast(e.message); }
  finally { finishExportSwitch?.(); }
}

async function openCheckpointFields(run, problem1Diagnostic = null) {
  runsMenu.close();
  if (isRunning()) {
    const message = "Stop the current run before opening a previous result.";
    if (problem1Diagnostic) throw new Error(message);
    return toast(message);
  }
  let request = ++caseRequest;
  const finishExportSwitch = engineeringExport?.beginSwitch?.();
  try {
    const info = await api(`/api/cht/${encodeURIComponent(run.case)}/manifest?checkpoint=${encodeURIComponent(run.path)}`);
    if (request !== caseRequest || isRunning()) return;
    if (run.case !== S.caseName) {
      const selection = selectCase(run.case, run.project_id);
      request = caseRequest;
      if (!await selection || request !== caseRequest) return;
    }
    cadControls.showResults();
    view3d.camera.reset();
    S.problem1Diagnostic = problem1Diagnostic;
    resultLayers.showCheckpoint(run, info);
    $("#h-design").scrollIntoView({ block: "start" });
    return true;
  } catch (error) {
    if (request === caseRequest) {
      if (problem1Diagnostic) throw error;
      toast(error.message);
    }
  } finally { finishExportSwitch?.(); }
}

async function openProblem1DiagnosticView(record, view) {
  if (isRunning()) throw new Error("Stop the current run before opening a diagnostic field.");
  const diagnosis = { record, view };
  if (view.kind === "checkpoint") {
    const request = caseRequest;
    const run = await api("/api/runs/checkpoint?path=" + encodeURIComponent(view.path));
    if (request !== caseRequest) return false;
    return openCheckpointFields(run, diagnosis);
  }
  let request = ++caseRequest;
  const finishExportSwitch = engineeringExport?.beginSwitch?.();
  try {
    const result = await post(Problem1Diagnostics.route(record.case, record.study) + "/open", { variant: view.key });
    if (request !== caseRequest || isRunning()) return false;
    if (result.case !== S.caseName) {
      const selection = selectCase(result.case, result.project_id);
      request = caseRequest;
      if (!await selection || request !== caseRequest) return false;
    }
    cadControls.showResults();
    attachJob(result.job, result.config, diagnosis);
    selectResultField("T");
    $("#h-design").scrollIntoView({ block: "start" });
    return true;
  } finally { finishExportSwitch?.(); }
}

async function openChtWorkflow(caseId) {
  if (!caseId || isRunning()) return;
  try {
    if (S.caseName !== caseId && !await selectCase(caseId)) return;
    cadControls.showSetup();
    chtWorkflow.reveal();
  } catch (error) {
    toast(error.message);
  }
}

// =================================================================== tabs (08 · directional motion)
const TAB_ORDER = ["log", "table", "summary"];
function selectTab(name, scroll = false) {
  const cur = $(".tabs [aria-selected='true']").dataset.tab;
  $$(".tabs button").forEach((x) => x.setAttribute("aria-selected", String(x.dataset.tab === name)));
  $$(".tabpane").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "table") renderTable();
  if (cur !== name) enterFrom($("#tab-" + name), TAB_ORDER.indexOf(name) - TAB_ORDER.indexOf(cur));
  if (scroll) {
    cadControls.showResults();
    $(".record").scrollIntoView({ behavior: REDUCED.matches ? "auto" : "smooth", block: "center" });
  }
}

// =================================================================== 12 · shared element: expand a panel (FLIP bounds morph)
let expanded = null;
function expandPanel(id) {
  if (expanded) return collapsePanel();
  const card = document.getElementById(id); if (!card) return;
  const first = card.getBoundingClientRect();
  const ph = document.createElement("div");
  ph.className = "panel-ph"; ph.style.height = `${first.height}px`;
  card.after(ph);
  $("#scrim").hidden = false; $("#scrim").classList.remove("out");
  card.classList.add("expanded");
  const last = card.getBoundingClientRect();
  expanded = { card, ph };
  setExpandIcon(card, true);
  if (!REDUCED.matches) card.animate([
    { top: `${first.top}px`, left: `${first.left}px`, width: `${first.width}px`, height: `${first.height}px` },
    { top: `${last.top}px`, left: `${last.left}px`, width: `${last.width}px`, height: `${last.height}px` }],
    { duration: 320, easing: "cubic-bezier(0.16, 1, 0.3, 1)" });
  $(".expand-btn", card).focus({ preventScroll: true });
}
function collapsePanel() {
  if (!expanded) return;
  const { card, ph } = expanded; expanded = null;
  const from = card.getBoundingClientRect(), to = ph.getBoundingClientRect();
  const done = () => { card.classList.remove("expanded"); ph.remove(); $("#scrim").hidden = true; $("#scrim").classList.remove("out"); setExpandIcon(card, false); };
  $("#scrim").classList.add("out");
  if (REDUCED.matches) return done();
  card.animate([
    { top: `${from.top}px`, left: `${from.left}px`, width: `${from.width}px`, height: `${from.height}px` },
    { top: `${to.top}px`, left: `${to.left}px`, width: `${to.width}px`, height: `${to.height}px` }],
    { duration: 280, easing: "cubic-bezier(0.16, 1, 0.3, 1)" }).finished.then(done, done);
}
function setExpandIcon(card, on) {
  const b = $(".expand-btn", card); if (!b) return;
  b.setAttribute("aria-label", on ? "Collapse" : "Expand"); b.title = on ? "Collapse (Esc)" : "Expand";
  b.innerHTML = on ? `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M13.5 6.5h-4v-4M2.5 9.5h4v4M9.5 6.5L14 2M6.5 9.5L2 14"/></svg>`
    : `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5L9 7M2.5 13.5L7 9"/></svg>`;
}

// =================================================================== wiring
let slice, view3d;
function selectResultField(field) {
  S.field = field;
  $$("#field-seg button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.field === field)));
  resultLayers?.onField(field);
}

function renderAll() {
  updateBudgetHint();
  renderStatus(); renderHero(); renderKPIs(); renderLegends(); updateRunButton(); renderRunbar(); renderFootMeta();
  const diagnosticView = S.problem1Diagnostic?.view;
  resultLayers?.setMode(S.st?.mode || null, diagnosticView?.kind === "fem" ? diagnosticView.label : null);
  charts.forEach((c) => c.render());
  const active = $(".tabs [aria-selected='true']").dataset.tab;
  renderLog(); if (active === "table") renderTable(); renderSummary();
}

function init() {
  recipeStudies = RecipeStudies.mount($("#recipe-studies"), {
    api, post, openRun, attachJob, followCloud: value => colab.follow(value),
    globalDomain:studyDomain, domainError:localFractionError, editedBudget:()=>S.editedBudget,
    derive:(...args)=>chtWorkflow.derive(...args),
  });
  uniformComparison = UniformComparison.mount($("#uniform-comparison"), niceTicks);
  thermalEnergy = ThermalEnergy.mount($("#thermal-energy"), api);
  slice = new SliceView($("#slice"));
  view3d = new View3D($("#v3d"));
  charts = [new LineChart($("#chart-temp"), tempChart), new LineChart($("#chart-vol"), volChart)];
  projectControls = ProjectControls.mount({ api, select: id => id !== S.projectId && selectProjectCase(id),
    onSave: applyProjectSave, onAssign: applyProjectAssignment, report: toast });
  cadControls = CadCases.mount({ api, onImport: (item, targetProject) => loadCases(item.case, { targetProject }),
    change: changed, report: toast,
    localFractionError:()=> S.budgetNeedsInput ? "Enter a Problem 2 budget before saving." : localFractionError(),
    onSaved: () => chtWorkflow?.refresh(),
    busy: () => isRunning() || TRANSIENT.has($("#run-btn").dataset.state) });
  caseActions = CaseActions.mount({ api, onRename: applyCaseRename, onDelete: applyCaseDeletion, report: toast });
  problem1Diagnostics = Problem1Diagnostics.mount($("#problem1-diagnostic-dialog"), {
    api, fmt, esc, caseName: id => caseItem(id)?.name || id, openView: openProblem1DiagnosticView, openRun,
  });
  chtWorkflow = ChtWorkflow.mount({
    api, openRun, openCheckpoint: async path => {
      try { await openCheckpointFields(await api("/api/runs/checkpoint?path=" + encodeURIComponent(path))); }
      catch (error) { toast(error.message); }
    }, openDiagnostic: problem1Diagnostics.show, fmt, openWorkflow: openChtWorkflow, cases: () => S.cases,
    onActivityChange: updateRunButton, onBinding: cadControls.setChtBinding, savedSetup: cadControls.isSaved,
    localOptimization:studyDomain, localFractionError, editedBudget:()=>S.editedBudget,
    onFinished:()=>{ recipeStudies.refresh(); runsMenu?.refresh(); },
  });
  runsMenu = RunHistory.mount({ api, esc, fmt, openRun, openFields: openCheckpointFields, report: toast,
    openDiagnostic: problem1Diagnostics.show,
    caseName: id => caseItem(id)?.name || id,
    catalog: () => ({ projects: S.projects, currentProject: S.projectId, currentCase: S.caseName }),
    onList: runs => resultLayers?.setRuns(runs),
    onImport: (result, targetProject) => loadCases(result.case, { targetProject, keepCase: true }),
    onDelete: async ({ jobs }) => { if (jobs.includes(S.job)) await selectCaseWithResults(S.caseName); },
  });
  engineeringExport = EngineeringExport.mount({ api });
  islandImpact = IslandImpact.mount({ api, post, color: v => rgb(ramp("vd", v)), exportDesign: engineeringExport.show });
  resultLayers = ResultLayers.mount({ api, openRun, getField: () => S.field, selectField: selectResultField,
    redraw: () => { renderStatus(); renderHero(); view3d.setScene(); slice.draw(); }, redrawSlice: () => slice.draw() });
  colab = ColabJobs.mount({ api, onBusy: updateRunButton, report: toast, openFields: openCheckpointFields, openRun,
    caseName: id => caseItem(id)?.name || id, onResults: () => { runsMenu.refresh(); chtWorkflow.refresh(); recipeStudies.refresh(); },
    current: () => ({ case: S.caseName, cad: Boolean(S.cfg?.cad), config: S.cfg, mode: S.mode,
      frozenInputs: () => ({study: chtWorkflow.studyId(), optimization: {...localOptimization(), quantize_levels: S.cfg.output.quantize_levels}}),
      sharedLiquid: chtWorkflow.sharedLiquid, canVerify: chtWorkflow.canVerify,
      recipesReady: Boolean(chtWorkflow.studyId()) && !localFractionError(),
      previewOk: S.previewOk && !invalidBudget() && !localFractionError(), study: chtWorkflow.studyId(), cloudInputs: chtWorkflow.cloudInputs, sharedBaseline: chtWorkflow.sharedBaseline,
      localBusy: Boolean(selectingCase) || isRunning() || TRANSIENT.has($("#run-btn").dataset.state) || chtWorkflow.isBusy() }),
  });
  $("#result-audit").addEventListener("click", event => {
    const audit = resultLayers.currentCheckpoint();
    if (audit) runsMenu.openCheckpoint(audit.path, event.currentTarget);
  });
  $("#diagnostic-result-link").addEventListener("click", event => {
    const diagnosis = activeProblem1Diagnostic();
    if (diagnosis) problem1Diagnostics.show(diagnosis.record.case, diagnosis.record.study, event.currentTarget);
  });
  $("#distribution-fraction-details").addEventListener("click", () => {
    if (expanded) collapsePanel();
    selectTab("summary");
    const summary = $("#local-fraction-summary");
    summary.focus({ preventScroll: true });
    summary.scrollIntoView({ behavior: REDUCED.matches ? "auto" : "smooth", block: "center" });
  });

  $("#sections").addEventListener("input", onFormInput);
  $("#sections").addEventListener("change", onFormInput);
  $("#sections").addEventListener("click", onFormClick);
  $("#mode-fields").addEventListener("input", onFormInput);
  $("#mode-fields").addEventListener("change", onFormInput);
  $("#mode-seg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b || isRunning()) return;
    if (b.dataset.mode === S.mode) return;
    S.mode = b.dataset.mode; renderModeFields(); renderLegends(); renderKPIs(); changed();
  });
  $("#case-select").addEventListener("change", e => selectCaseWithResults(e.target.value).catch(error => toast(error.message)));
  $("#run-btn").addEventListener("click", onRun);
  $("#field-seg").addEventListener("click", e => {
    const button = e.target.closest("button");
    if (!button) return;
    selectResultField(button.dataset.field);
    renderHero();
    view3d.setScene();
    slice.draw();
  });
  $("#plane-seg").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.plane = b.dataset.plane; $$("#plane-seg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); slice.draw(); });
  $$(".tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
  // 01 · sticky header: flat at rest → frosted + hairline, 64 → 48px past 12px of scroll
  const topbar = $("#topbar");
  const resultsPane = $(".main-col");
  const onScroll = () => topbar.classList.toggle("scrolled", resultsPane.scrollTop > 12 || window.scrollY > 12);
  resultsPane.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();
  // 02 · floating bar actions
  $("#runbar").addEventListener("click", (e) => {
    const a = e.target.closest("[data-rb]"); if (!a) return;
    if (a.dataset.rb === "stop") stopRun();
    if (a.dataset.rb === "log") selectTab("log", true);
    if (a.dataset.rb === "summary") selectTab("summary", true);
    if (a.dataset.rb === "close") { S.finishedAt = 0; renderRunbar(); }
  });
  // 12 · expand panels
  document.addEventListener("click", (e) => { const b = e.target.closest("[data-expand]"); if (b) expandPanel(b.dataset.expand); });
  $("#scrim").addEventListener("click", collapsePanel);
  // Escape closes the open picker before the surrounding Runs menu or expanded panel.
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && CSS.supports("selector(select:open)") && document.querySelector("select:open")) {
      event.stopPropagation();
    }
  });

  addEventListener("keydown", (e) => { if (e.key === "Escape" && expanded) collapsePanel(); });
  $("#theme-btn").addEventListener("click", () => {
    const t = theme() === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", t); localStorage.setItem("cw-theme", t);
    cadControls.redraw();
    view3d.setScene(); slice.draw(); renderMaterialCard(); charts.forEach((c) => c.render());
  });

  loadCases(undefined, { restoreProject: true }).then(() => { renderAll(); slice.draw(); }).catch((e) => toast(e.message));
}
document.addEventListener("DOMContentLoaded", init);
