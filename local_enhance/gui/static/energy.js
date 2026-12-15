/* Energy totals are measured on two separate control surfaces. Positive values leave the surface. */
const ThermalEnergy = (() => {
  const labels = {
    "natural-convection": "Natural convection", "forced-air": "Forced air convection",
    "mixed-convection": "Mixed convection", convection: "Convection", liquid: "Liquid cooling",
    radiation: "Net radiation", "liquid-enthalpy": "Coolant enthalpy rise", "air-enthalpy": "Air enthalpy rise",
    enthalpy: "Net enthalpy flow", "duct-wall": "Duct walls", "port-radiation": "Radiation through openings",
    "outer-convection": "Outer wall convection", "outer-radiation": "Outer wall radiation",
    diffusion: "Inlet diffusion", effective: "Equivalent wall transfer", conduction: "External conduction",
    fixed: "Fixed temperature", net: "Net heat", total: "Total heat removed", storage: "Thermal storage"
  };
  const stages = {baseline: "Baseline", "verify-problem1": "Problem 1", "verify-problem2": "Problem 2"};
  const verdicts = {accepted: "Audit passed", unverified: "Not verified", test: "Test only", reference: "Reference only",
    model: "Model result", partial: "Partial data"};
  const valid = Number.isFinite;
  const label = key => Object.hasOwn(labels, key) ? labels[key] : key;
  const number = (value, digits = 3) => !valid(value) ? "N/A" :
    value && Math.abs(value) < 0.5 * 10 ** -digits ? value.toExponential(2) : value.toFixed(digits);
  const unit = (value, symbol = "W", digits) => valid(value) ? number(value, digits) + " " + symbol : "N/A";
  const ratio = (value, power) => valid(value) && valid(power) && power > 0 ? 100 * value / power : null;
  function balance(row) {
    const system = valid(row.boundary_W);
    const out = system ? row.boundary_W : row.solid_W;
    const gap = valid(out) && valid(row.input_W) && (!row.transient || valid(row.storage_W) && !row.derived) ?
      row.input_W - out - (row.transient ? row.storage_W : 0) : null;
    return {system, out, gap, error: ratio(Math.abs(gap ?? NaN), row.input_W)};
  }
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  const note = text => node("p", text, "caption");
  function details(title) {
    const d = node("details");
    d.append(node("summary", title));
    return d;
  }
  function table(title, headers, rows) {
    const d = details(title), view = node("div", null, "energy-table"), grid = node("table");
    grid.setAttribute("aria-label", title);
    const head = grid.createTHead().insertRow();
    for (const name of headers) {
      const cell = node("th", name);
      cell.scope = "col";
      head.append(cell);
    }
    const body = grid.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      for (const value of row) tr.insertCell().textContent = value;
    }
    view.tabIndex = 0;
    view.append(grid);
    d.append(view);
    return d;
  }
  function metric(name, value) {
    const item = node("div");
    item.append(node("dt", name), node("dd", value));
    return item;
  }
  function bar(name, value, input) {
    const percent = ratio(value, input), item = node("div", null, "energy-bar");
    const track = node("span", null, "energy-track"), fill = node("span");
    if (valid(percent)) fill.style.width = Math.min(Math.abs(percent), 100) + "%";
    track.setAttribute("aria-hidden", "true");
    track.append(fill);
    item.dataset.kind = name;
    if (value < 0) item.dataset.reverse = "true";
    item.append(node("span", label(name)), track, node("b", unit(value)), node("span", unit(percent, "%", 2)));
    return item;
  }
  function overview(row) {
    const content = node("div");
    const {out, gap, error, system} = balance(row);
    const main = node("dl", null, "energy-metrics");
    main.append(metric("Heat generated", unit(row.input_W)), metric(system ? "System heat out" : "Heat leaving solids", unit(out)));
    if (row.transient) main.append(metric(row.derived ? "Storage by difference" : "Heat storage", unit(row.storage_W)));
    main.append(metric("Balance gap", unit(gap)), metric("Relative error", unit(error, "%", 3)));
    content.append(main);
    const bars = node("div", null, "energy-bars");
    const heading = node("div", null, "energy-head");
    heading.append(node("h4", row.transient ? "Heat transfer and storage" : "Heat leaving solids"),
      node("span", "Power · % of input", "caption"));
    bars.append(heading);
    for (const [key, value] of Object.entries(row.terms_W)) bars.append(bar(key, value, row.input_W));
    if (!Object.keys(row.terms_W).length) bars.append(note("No separate wall heat rates were saved."));
    if (row.transient) bars.append(bar("storage", row.storage_W, row.input_W));
    if (Object.values(row.terms_W).some(v => v < 0)) bars.append(note("Negative heat rates indicate heat entering the solid."));
    if (row.input_W <= 0 || !valid(row.input_W)) bars.append(note("Shares require a positive heat input."));
    if (row.origin === "frozen") bars.append(note("The frozen wall combines heat transfer mechanisms. See the separate OpenFOAM verification for a breakdown."));
    if (valid(row.outlet_K) && valid(row.inlet_K)) bars.append(note(
      "Inlet " + unit(row.inlet_K - 273.15, "°C", 2) + " · Outlet " + unit(row.outlet_K - 273.15, "°C", 2) +
      " · ΔT " + unit(row.outlet_K - row.inlet_K, "K") + (valid(row.flow_L_min) ? " · " + unit(row.flow_L_min, "L/min", 2) : "")));
    content.append(bars);
    return content;
  }
  function comparison(rows) {
    const [base, ...designs] = rows;
    const headers = ["Metric", "Baseline"];
    for (const item of designs) headers.push(stages[item.stage], "Δ vs base");
    function line(name, pick, symbol = "W") {
      const start = pick(base);
      const cells = [name, unit(start, symbol, 5)];
      for (const item of designs) {
        const v = pick(item);
        const delta = valid(v) && valid(start) ? v - start : null;
        cells.push(unit(v, symbol, 5), (delta > 0 ? "+" : "") + unit(delta, symbol, 5));
      }
      return cells;
    }
    const keys = new Set(rows.flatMap(r => Object.keys(r.terms_W)));
    const panel = table("Compare verified designs", headers, [
      ...Array.from(keys, k => line(label(k), r => r.terms_W[k])),
      line("Heat leaving solids", r => r.solid_W), line("System heat out", r => r.boundary_W),
      line("Peak temperature", r => r.peak_K, "K")
    ]);
    panel.append(note("Δ = design − baseline. " + rows.map(r => stages[r.stage] + " · step " + r.iteration).join(" / ")));
    return panel;
  }
  function inspection(row) {
    const content = node("div", null, "energy-details");
    if (row.comparison?.length > 1) content.append(comparison(row.comparison));
    const sources = Object.entries(row.sources_W);
    if (sources.length) content.append(table("Heat sources (" + sources.length + ")", ["Part", "Power", "% of input"],
      sources.map(([name, v]) => [name, unit(v), unit(ratio(v, row.input_W), "%", 2)])));
    const regions = Object.entries(row.regions_W);
    if (regions.length) {
      const keys = Object.keys(regions[0][1]);
      content.append(table("Heat by region (" + regions.length + ")", ["Region", ...keys.map(label)],
        regions.map(([name, values]) => [name, ...keys.map(k => unit(values[k]))])));
    }
    if (row.origin === "cht" || valid(row.boundary_W)) {
      const rows = Object.entries(row.boundaries_W).map(([k, v]) => [label(k), unit(v, "W", 5)]);
      const d = table("System boundary", ["Path", "Net heat out"], [...rows, ["System total", unit(row.boundary_W, "W", 5)]]);
      d.append(note("This measures the same heat at the system boundary. Do not add it to the solid heat rate."));
      content.append(d);
    }
    const audit = details("Balance details");
    if (!sources.length) audit.append(note("No verified source breakdown is available for this result."));
    if (!regions.length) audit.append(note("No verified regional breakdown is available for this result."));
    if (row.origin === "cht") {
      audit.append(note("Heat leaving solids " + unit(row.solid_W, "W", 6) + " · System heat out " + unit(row.boundary_W, "W", 6)));
      audit.append(note("Solver window error " + unit(valid(row.window_error) ? 100 * row.window_error : null, "%", 4) +
        " · Tolerance " + unit(valid(row.tolerance) ? 100 * row.tolerance : null, "%", 3) +
        " · Heat check " + (row.heat_check === true ? "passed" : row.heat_check === false ? "failed" : "N/A")));
    }
    audit.append(note(row.transient ? "Balance gap = input − heat out − storage. The input is averaged over each step." :
      "Balance gap = input − " + (balance(row).system ? "system heat out." : "heat leaving solids.") +
      " Relative error uses the absolute gap divided by input power."));
    if (row.derived) audit.append(note("Storage is inferred from the power difference. An independent balance check is unavailable."));
    content.append(audit);
    return content;
  }
  function step(row, index) {
    const t = row.trace;
    return {input_W: t.input_W[index], solid_W: t.solid_W[index], storage_W: t.storage_W[index],
      transient: true, derived: row.derived, terms_W: Object.fromEntries(
        Object.entries(t.terms_W).map(([k, values]) => [k, values[index]]))};
  }
  function history(row) {
    const d = details("Power over time");
    const t = row.trace, end = t.t_s.at(-1);
    const chart = node("div", null, "energy-trace");
    const canvas = node("canvas");
    canvas.setAttribute("aria-hidden", "true");
    const slider = node("input"), value = node("output"), reading = node("div");
    slider.type = "range";
    slider.min = 0;
    slider.max = t.t_s.length - 1;
    slider.value = slider.max;
    slider.setAttribute("aria-label", "Time step");
    const series = [["Input", t.input_W, "--accent"], ["Heat out", t.solid_W, "--s1"], ["Storage", t.storage_W, "--s2"]];
    const legend = node("div", null, "energy-legend");
    let min = 0, max = 0;
    for (const [name, values, color] of series) {
      const key = node("span", name);
      key.style.setProperty("--series", "var(" + color + ")");
      legend.append(key);
      for (const w of values) { min = Math.min(min, w); max = Math.max(max, w); }
    }
    function render() {
      const i = Number(slider.value);
      const interval = number(i ? t.t_s[i - 1] : 0, 5) + " – " + unit(t.t_s[i], "s", 5);
      value.textContent = "Step " + (i + 1) + " / " + t.t_s.length + " · " + interval;
      slider.setAttribute("aria-valuetext", interval);
      reading.replaceChildren(overview(step(row, i)));
      const width = canvas.clientWidth, height = canvas.clientHeight;
      if (!width) return;
      const scale = window.devicePixelRatio || 1, style = getComputedStyle(canvas);
      canvas.width = width * scale; canvas.height = height * scale;
      const ctx = canvas.getContext("2d");
      ctx.scale(scale, scale);
      const x = v => 56 + v * (width - 68) / end;
      const y = v => 14 + (max - v) * (height - 42) / (max - min || 1);
      ctx.font = "11px " + style.getPropertyValue("--font-mono");
      ctx.fillStyle = style.getPropertyValue("--ink-2");
      ctx.textAlign = "right";
      for (const w of new Set([max, 0, min])) {
        ctx.strokeStyle = style.getPropertyValue("--line");
        ctx.beginPath(); ctx.moveTo(x(0), y(w)); ctx.lineTo(x(end), y(w)); ctx.stroke();
        if (w !== 0 || Math.min(Math.abs(y(0)-y(min)), Math.abs(y(0)-y(max))) > 14 || min === 0 || max === 0)
          ctx.fillText(Number(w.toPrecision(3)) + " W", 50, y(w) + 4, 48);
      }
      ctx.fillText("0 s", x(0) + 8, height - 6);
      ctx.fillText(Number(end.toPrecision(6)) + " s", x(end), height - 6);
      series.forEach(([, data, color], n) => {
        ctx.strokeStyle = style.getPropertyValue(color);
        ctx.lineWidth = 2; ctx.setLineDash(n ? (n === 1 ? [6, 3] : [2, 3]) : []);
        ctx.beginPath(); ctx.moveTo(x(0), y(data[0]));
        for (let j = 0; j < data.length; j++) {
          if (j) ctx.lineTo(x(t.t_s[j - 1]), y(data[j]));
          ctx.lineTo(x(t.t_s[j]), y(data[j]));
        }
        ctx.stroke();
      });
      ctx.setLineDash([]); ctx.strokeStyle = style.getPropertyValue("--ink"); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x(t.t_s[i]), 8); ctx.lineTo(x(t.t_s[i]), height - 24); ctx.stroke();
    }
    slider.oninput = render;
    const resize = new ResizeObserver(() => { if (d.open && d.isConnected) render(); });
    d.ontoggle = () => {
      if (d.open && d.isConnected) { resize.observe(canvas); render(); }
      else resize.disconnect();
    };
    chart.append(legend, canvas, slider, value, reading);
    d.append(chart);
    return {element: d, dispose: () => resize.disconnect()};
  }
  function csv(row) {
    const rows = [["case", "run", "study", "stage", "iteration", "status", "source", "group", "item",
      "time_s", "value", "unit", "share_of_input_pct"]];
    function add(group, item, v, symbol = "W", t = null, record = row, input = row.input_W) {
      rows.push([row.case, row.run, row.study, record.stage || row.name, record.iteration, row.status,
        row.source, group, item, t, valid(v) ? v : null, symbol, symbol === "W" ? ratio(v, input) : null]);
    }
    add("balance", "input", row.input_W);
    add("balance", "solid_out", row.solid_W);
    add("balance", "system_out", row.boundary_W);
    add("balance", "gap", balance(row).gap);
    add("balance", "relative_error", balance(row).error, "%");
    if (row.transient) add("balance", row.derived ? "storage_by_difference" : "storage", row.storage_W);
    for (const [name, dict] of [["source", row.sources_W], ["wall", row.terms_W], ["boundary", row.boundaries_W]]) {
      for (const [key, w] of Object.entries(dict)) add(name, key, w);
    }
    for (const [name, dict] of Object.entries(row.regions_W))
      for (const [key, w] of Object.entries(dict)) add("region " + name, key, w);
    for (const r of row.comparison || []) {
      for (const [key, w] of Object.entries(r.terms_W)) add("comparison", key, w, "W", null, r);
      add("comparison", "solid_out", r.solid_W, "W", null, r);
      add("comparison", "system_out", r.boundary_W, "W", null, r);
      add("comparison", "peak", r.peak_K, "K", null, r);
    }
    for (const [key, value] of Object.entries(row.energy_J || {})) add("integral", key, value, "J");
    row.trace?.t_s.forEach((t, i) => {
      const r = step(row, i);
      const values = {input: r.input_W, solid_out: r.solid_W, storage: r.storage_W, ...r.terms_W};
      for (const [key, w] of Object.entries(values)) add("trace", key, w, "W", t, row, r.input_W);
    });
    function field(x) {
      if (x == null) return "";
      if (valid(x)) return String(x);
      const text = String(x);
      return '"' + (/^\s*[=+@-]/.test(text) ? "'" : "") + text.replaceAll('"', '""') + '"';
    }
    return rows.map(r => r.map(field).join(",")).join("\r\n") + "\r\n";
  }
  function download(row) {
    const url = URL.createObjectURL(new Blob(["\uFEFF", csv(row)], {type: "text/csv;charset=utf-8"}));
    const link = node("a");
    link.download = ["thermal-energy", row.study || row.run, row.stage].filter(Boolean).join("-") + ".csv";
    link.href = url;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function draw(host, data) {
    const toggle = node("div", null, "energy-switch");
    let track;
    function show(row) {
      track?.dispose();
      const buttons = [...toggle.children];
      buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(row === (i ? data.verification : data))));
      const content = node("div");
      host.replaceChildren(toggle, content);
      renderReport(content, row);
      if (row.trace) {
        track = history(row);
        content.querySelector(".energy-details").prepend(track.element);
      }
    }
    if (data.verification) {
      for (const [name, row] of [["Frozen wall", data], ["OpenFOAM verification", data.verification]]) {
        const button = node("button", name, "act sm");
        button.type = "button";
        button.onclick = () => show(row);
        toggle.append(button);
      }
    }
    show(data.verification || data);
    return () => track?.dispose();
  }
  function renderReport(host, row) {
    const heading = node("div", null, "energy-head");
    const badge = node("span", verdicts[row.status] || "Not verified", "energy-status");
    badge.dataset.status = row.status;
    const save = node("button", "Export CSV", "act sm");
    save.type = "button";
    save.onclick = () => download(row);
    heading.append(node("h3", "Thermal energy balance"), badge, save);
    const source = [row.source, row.name, row.study ? "Study " + row.study : row.run,
      row.iteration && "Step " + row.iteration].filter(Boolean).join(" · ");
    host.replaceChildren(heading, note(source));
    if (row.transient) {
      const energy = row.energy_J;
      host.append(note("Time averages · Input " + unit(energy.input, "J") + " · Heat out " + unit(energy.solid, "J") +
        " · Stored " + unit(energy.storage, "J")));
      if (!row.trace) host.append(note("No verified per-step power data for this saved result."));
    }
    if (row.status === "unverified" || row.status === "test") {
      host.append(note("Diagnostic values only. The full convergence audit has not passed."));
    }
    if (row.status === "partial" && !valid(row.solid_W)) {
      host.append(note("This result has no recorded wall heat rate. Input power alone cannot establish heat loss."));
    }
    host.append(overview(row), inspection(row));
  }
  function mount(host, api) {
    let active, request, dispose;
    async function update(checkpoint, job, standalone = false) {
      const params = checkpoint && new URLSearchParams({path: checkpoint.path, iteration: checkpoint.iteration});
      if (valid(checkpoint?.mtime)) params.set("mtime", checkpoint.mtime);
      const url = checkpoint ? "/api/runs/energy?" + params :
        job ? "/api/jobs/" + encodeURIComponent(job) + "/energy" : standalone ? "unlinked" : null;
      if (active === url) return;
      active = url;
      dispose?.();
      request?.abort();
      host.hidden = !url;
      host.replaceChildren();
      if (!url) return;
      if (standalone) {
        host.append(note("Thermal energy balance unavailable. This field has no linked checkpoint audit."));
        return;
      }
      const controller = request = new AbortController();
      host.append(note("Loading thermal energy balance…"));
      try {
        const row = await api(url, {signal: controller.signal});
        if (controller.signal.aborted) return;
        if (row?.version !== 1) throw Error("No supported energy data for this result.");
        dispose = draw(host, row);
      } catch (e) {
        if (controller.signal.aborted) return;
        host.replaceChildren(note("Thermal energy balance unavailable. " + e.message));
        const retry = node("button", "Retry", "act sm");
        retry.type = "button";
        retry.onclick = () => { active = null; update(checkpoint, job, standalone); };
        host.append(retry);
      }
    }
    return { update };
  }
  return {mount, ratio, balance, csv, step};
})();

