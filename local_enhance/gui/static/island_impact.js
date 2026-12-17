/* Compare physical layouts on the saved STEP run. The two maps project manufacturing voxel centres. */
"use strict";
window.IslandImpact = { mount({ api, post, color, exportDesign }) {
  const el = name => document.getElementById("island-" + name);
  const dialog = el("dialog"), open = el("open"), threshold = el("threshold"), region = el("region");
  const action = el("action"), level = el("level"), fraction = el("fraction"), equal = el("equal");
  const evaluate = el("evaluate"), status = el("status"), rows = el("rows"), edge = el("edge");
  const exportButton = el("export");
  let job = null, version = 0, data = null, preview = null, hits = [];
  let verified = null;
  const comparisonStore = "thego.island-comparisons.v1";
  let library = new Map();
  try { library = new Map(JSON.parse(sessionStorage.getItem(comparisonStore) || "[]")); }
  catch { /* Session storage can be disabled. Comparisons still work in this tab. */ }

  function showReports() {
    rows.replaceChildren();
    for (const item of library.get(data?.source) || []) {
      const row = document.createElement("tr");
      for (const value of item.cells) row.insertCell().textContent = value;
      row.lastElementChild.toggleAttribute("data-over", item.over);
      rows.append(row);
    }
    el("results").hidden = !rows.childElementCount;
  }
  function record(source, item) {
    const prior = library.get(source) || [];
    library.delete(source);
    library.set(source, [item, ...prior.filter(row => row.key !== item.key)].slice(0, 48));
    if (library.size > 8) library.delete(library.keys().next().value);
    try { sessionStorage.setItem(comparisonStore, JSON.stringify([...library])); }
    catch { /* The in-memory record is available for the current page. */ }
    showReports();
  }
  const path = suffix => "/api/jobs/" + encodeURIComponent(job) + "/islands" + suffix;
  const signed = (x, digits) => {
    const n = Number(x.toFixed(digits));
    return (n > 0 ? "+" : "") + n.toFixed(digits);
  };
  const percent = x => Number(LocalFraction.entry(x));
  const valid = stamp => dialog.open && stamp === version;

  function message(text, error = false) {
    status.textContent = text;
    status.toggleAttribute("data-error", error);
  }
  function setVerified(next = null) {
    verified = next;
    if (exportButton) exportButton.disabled = !next;
  }
  function setJob(next, canExport = false) {
    open.hidden = !next;
    if (exportButton) exportButton.hidden = !canExport;
    if (job === next) return;
    version++;
    if (dialog.open) dialog.close();
    setVerified();
    job = next; data = preview = null; hits = [];
    rows.replaceChildren(); el("results").hidden = true;
  }
  function payload() {
    return { source: data.source, threshold: data.threshold, region_id: Number(region.value),
      action: action.value, edge: edge.value, equal_mass: equal.checked,
      fraction: ["set", "grow"].includes(action.value)
        ? (data.levels.length ? Number(level.value) : LocalFraction.fraction(fraction.valueAsNumber)) : null };
  }
  function describeChange(body) {
    const op = { remove: "Remove", set: "Set to " + percent(body.fraction || 0) + "%",
      grow: "Grow at " + percent(body.fraction || 0) + "%", trim: "Trim " + body.edge.toUpperCase() };
    return region.selectedOptions[0].text.split(" · ")[0] + " · " + op[body.action]
      + " · ≥" + percent(body.threshold) + "%" + (body.equal_mass ? " · equal mass" : "");
  }
  function showFields() {
    el("fraction-field").hidden = !["set", "grow"].includes(action.value);
    el("edge-field").hidden = action.value !== "trim";
    level.hidden = !data?.levels.length; fraction.hidden = !level.hidden;
    const transfer = { remove: "Island → adjacent outer layer", grow: "Island → new outer layer",
      trim: "Trimmed edge → retained island", set: "Selected region ↔ adjacent outer layer" };
    el("transfer").textContent = equal.checked ? transfer[action.value] : "";
  }
  function controls(enabled) {
    for (const node of [region, action, level, fraction, edge, equal]) node.disabled = !enabled;
  }
  async function load(t) {
    const stamp = ++version;
    setVerified();
    preview = null; evaluate.disabled = true; controls(false);
    region.replaceChildren(); el("plot").hidden = true; hits = [];
    message("Verifying the saved mesh, diamond distribution and peak temperature…");
    try {
      const next = await api(path(t === undefined ? "" : "?threshold=" + encodeURIComponent(t)));
      if (!valid(stamp)) return;
      data = next; showReports();
      threshold.max = percent(data.v_max); threshold.value = percent(data.threshold);
      const constraint = data.mode === "problem1" ? "Temperature limit " + data.limit.toFixed(6) + " K"
        : "Volume budget " + data.limit.toFixed(2) + " mm³";
      el("baseline").textContent = "Original peak " + data.baseline.T_max_K.toFixed(6) + " K · "
        + data.baseline.mass_g.toFixed(4) + " g diamond · " + constraint;
      el("baseline").title = data.thermal_load_fingerprinted
        ? "Peak, KS temperature, material totals and saved thermal loads verified."
        : "Legacy run. Peak, KS temperature and material totals reproduced with the available boundary.";
      el("margin").textContent = data.mode === "problem1" ? "Margin (K)" : "Budget left (mm³)";
      const options = data.regions.map((g, i) => new Option(
        (i === 0 ? "Main region" : "Island " + i) + " · " + g.voxels.length + " voxels", g.id));
      region.replaceChildren(...options);
      region.selectedIndex = options.length > 1 ? 1 : 0;
      level.replaceChildren(...data.levels.map(v => new Option(percent(v) + "%", v)));
      const recipes = data.levels.length ? data.levels.map(LocalFraction.percent).join(", ") : LocalFraction.describe(data);
      el("limits").textContent = `Available recipes · ${recipes}. The threshold only selects voxels.`;
      const lowest = Math.max(data.threshold, data.v_min ?? 0);
      const target = data.levels.find(v => v >= data.threshold) ?? (lowest > LocalFraction.cap(data) ? data.v_max : lowest);
      level.value = String(target); fraction.value = percent(target); fraction.max = percent(data.v_max);
      showFields();
      if (!options.length) { message("No voxels meet this threshold. Lower it to select a region."); return; }
      controls(true); el("plot").hidden = false;
      await update();
    } catch (err) {
      if (valid(stamp)) { data = null; showReports(); message(err.message, true); el("baseline").textContent = ""; }
    }
  }
  function draw() {
    if (!data || !dialog.open || el("plot").hidden) return;
    const planes = { xy: [0, 1], xz: [0, 2], yz: [1, 2] };
    const plane = el("plane").value, [a, b] = planes[plane];
    const styles = getComputedStyle(dialog), css = k => styles.getPropertyValue(k).trim();
    const vox = data.voxels, owner = new Map(), selected = Number(region.value);
    for (const g of data.regions) for (const i of g.voxels) owner.set(i, g.id);
    let xmin = Infinity, ymin = Infinity, xmax = -Infinity, ymax = -Infinity;
    for (const pos of vox) {
      xmin = Math.min(xmin, pos[a]); xmax = Math.max(xmax, pos[a]);
      ymin = Math.min(ymin, pos[b]); ymax = Math.max(ymax, pos[b]);
    }
    const edits = new Map((preview?.changes || []).map(([i, , after]) => [i, after]));
    const order = vox.map((_, i) => i).sort((i, j) =>
      Number(owner.get(i) === selected) - Number(owner.get(j) === selected)
      || Number(edits.has(i)) - Number(edits.has(j)) || vox[i][3] - vox[j][3]);
    hits = [];
    for (const name of ["before", "after"]) {
      const cv = el(name), w = cv.clientWidth, h = cv.clientHeight;
      if (!w || !h) continue;
      const dpi = window.devicePixelRatio || 1;
      cv.width = Math.round(w * dpi); cv.height = Math.round(h * dpi);
      const ctx = cv.getContext("2d"); ctx.setTransform(dpi, 0, 0, dpi, 0, 0);
      const sx = (w - 16) / (xmax - xmin + data.pitch_mm[a]);
      const sy = (h - 24) / (ymax - ymin + data.pitch_mm[b]);
      const scale = Math.min(sx, sy);
      const radius = Math.max(1.2, .36 * scale * Math.min(data.pitch_mm[a], data.pitch_mm[b]));
      const cx = (xmin + xmax) / 2, cy = (ymin + ymax) / 2;
      for (const i of order) {
        const pos = vox[i], x = w / 2 + (pos[a] - cx) * scale, y = (h - 16) / 2 - (pos[b] - cy) * scale;
        const changed = name === "after" && edits.has(i), v = changed ? edits.get(i) : pos[3];
        ctx.beginPath(); ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fillStyle = color(v / (data.v_max || 1)); ctx.fill();
        if (owner.get(i) === selected || changed) {
          ctx.strokeStyle = changed ? css("--warn") : css("--accent");
          ctx.lineWidth = changed ? 2 : 1.5; ctx.setLineDash(changed ? [3, 2] : []); ctx.stroke();
        }
        if (name === "before" && owner.has(i)) hits.push({ x: x / w, y: y / h, radius, id: owner.get(i) });
      }
      ctx.setLineDash([]); ctx.fillStyle = css("--ink-3"); ctx.font = "10px monospace";
      ctx.fillText(plane[0].toUpperCase() + " " + xmin.toFixed(0) + "–" + xmax.toFixed(0)
        + "  ·  " + plane[1].toUpperCase() + " " + ymin.toFixed(0) + "–" + ymax.toFixed(0) + " mm", 4, h - 3);
    }
  }
  async function update() {
    const stamp = ++version;
    setVerified();
    preview = null; evaluate.disabled = true; el("footprint").textContent = "";
    showFields(); draw();
    if (!data || !region.selectedOptions.length) return;
    const body = payload();
    if (["set", "grow"].includes(body.action) && !Number.isFinite(body.fraction)) {
      message("Enter a valid diamond fraction.", true); return;
    }
    if (body.fraction !== null && !LocalFraction.allowed(body.fraction, data)) {
      message(`Choose a diamond fraction within ${LocalFraction.describe(data)}.`, true); return;
    }
    message("Checking affected voxels…");
    try {
      const next = await post(path("/preview"), body);
      if (!valid(stamp)) return;
      preview = next;
      el("footprint").textContent = next.before_count + " → " + next.after_count + " voxels at threshold";
      message(signed(next.delta_mass_g, 4) + " g diamond · " + next.changes.length + " changed voxels");
      evaluate.disabled = false; draw();
    } catch (err) { if (valid(stamp)) message(err.message, true); }
  }
  async function calculate() {
    if (evaluate.disabled || !preview || !data) return;
    const stamp = ++version, body = payload(), label = describeChange(body);
    setVerified();
    evaluate.disabled = true; message("Solving the steady temperature field…");
    try {
      const ans = await post(path("/evaluate"), body);
      if (!valid(stamp)) return;
      const r = ans.result, p1 = data.mode === "problem1";
      const key = [body.threshold, body.region_id, body.action, body.fraction,
        body.action === "trim" ? body.edge : "", body.equal_mass].join("/");
      const cells = [label, ans.before_count + " → " + ans.after_count, r.T_max_K.toFixed(6),
        signed(r.delta_T_max_mK, 3), signed(ans.delta_mass_g, 4), signed(r.margin, p1 ? 6 : 3),
        r.satisfied ? (p1 && r.margin < 0 ? "Within tolerance" : "Within limit") : (p1 ? "Over temperature" : "Over budget")];
      record(data.source, { key, cells, over: !r.satisfied });
      setVerified({ change: body, label: label + " · " + r.T_max_K.toFixed(6) + " K" });
      message("Peak change " + signed(r.delta_T_max_mK, 3) + " mK · " + cells.at(-1));
    } catch (err) { if (valid(stamp)) message(err.message, true); }
    finally { if (valid(stamp)) evaluate.disabled = false; }
  }
  open.onclick = () => {
    if (!job) return;
    dialog.showModal(); el("baseline").textContent = ""; action.value = "remove"; equal.checked = false;
    threshold.disabled = true;
    load().finally(() => { threshold.disabled = false; });
  };
  el("close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => { version++; preview = null; setVerified(); });
  threshold.onchange = () => {
    setVerified();
    const value = LocalFraction.fraction(threshold.valueAsNumber);
    if (Number.isFinite(value) && value > 0 && value <= LocalFraction.fraction(Number(threshold.max))) return load(value);
    version++; preview = null; evaluate.disabled = true; controls(false); el("plot").hidden = true;
    message("Enter a positive threshold up to " + threshold.max + "%.", true);
  };
  for (const node of [region, action, level, fraction, edge, equal]) node.onchange = update;
  threshold.oninput = fraction.oninput = () => { version++; setVerified(); };
  if (exportButton) exportButton.onclick = () => {
    if (verified && JSON.stringify(verified.change) === JSON.stringify(payload())) {
      exportDesign?.(verified.change, verified.label);
    }
  };
  evaluate.onclick = calculate; el("plane").onchange = draw;
  for (const name of ["before", "after"]) el(name).onclick = event => {
    const box = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - box.left, y = event.clientY - box.top;
    let best, distance = Infinity;
    for (const hit of hits) {
      const d = Math.hypot(hit.x * box.width - x, hit.y * box.height - y);
      if (d <= hit.radius + 3 && d <= distance) { best = hit.id; distance = d; }
    }
    if (best !== undefined && region.value !== String(best)) { region.value = String(best); update(); }
  };
  new ResizeObserver(draw).observe(el("plot"));
  return { setJob };
} };
