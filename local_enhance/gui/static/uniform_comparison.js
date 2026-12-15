/* Verified chip peaks at equal diamond loading. All fractions enter in [0, 1]. */
const UniformComparison = (() => {
  const labels = { uniform: "Uniform", problem1: "Problem 1", problem2: "Problem 2" };
  const validFraction = value => Number.isFinite(value) && value >= 0 && value <= 1;
  const validPeak = value => Number.isFinite(value) && value > 0;
  const celsius = point => point.T_max_K - 273.15;
  function percent(fraction) {
    const text = (fraction * 100).toLocaleString("en-US", { maximumFractionDigits: 4 });
    return fraction < 1 && text === "100" ? "<100" : text;
  }
  const volume = value => value.toLocaleString("en-US", { maximumFractionDigits: 2 });

  function gain(point) {
    if (!validPeak(point.uniform_T_max_K)) return null;
    return point.uniform_T_max_K - point.T_max_K;
  }

  function signed(value) {
    const magnitude = Math.abs(value);
    const digits = magnitude && magnitude < 0.0005 ? magnitude.toExponential(1) : magnitude.toFixed(3);
    return (value > 0 ? "+" : value < 0 ? "−" : "") + digits;
  }

  function series(comparison) {
    if (comparison?.version !== 1 || !Number.isFinite(comparison.eligible_volume_mm3) ||
        comparison.eligible_volume_mm3 <= 0) return null;
    const byFraction = new Map(), designs = [];
    function addUniform(fraction, peak) {
      if (validFraction(fraction) && validPeak(peak) && !byFraction.has(fraction)) {
        byFraction.set(fraction, { mode: "uniform", fraction, T_max_K: peak,
          V_dia_mm3: fraction * comparison.eligible_volume_mm3 });
      }
    }
    for (const point of Array.isArray(comparison.uniform) ? comparison.uniform : []) {
      if (point) addUniform(point.fraction, point.T_max_K);
    }
    for (const point of Array.isArray(comparison.designs) ? comparison.designs : []) {
      if (!point || !["problem1", "problem2"].includes(point.mode) || !validFraction(point.fraction) ||
          !validPeak(point.T_max_K) || !Number.isFinite(point.V_dia_mm3) || point.V_dia_mm3 < 0) continue;
      designs.push(point);
      // This is an actual equal-loading reference, including when it falls between sweep samples.
      const recorded = byFraction.has(point.fraction) || (point.fraction < 1 && [...byFraction.keys()].some(fraction =>
        fraction < 1 && Math.abs(fraction - point.fraction) <= Math.max(2e-15, 2e-14 * Math.max(fraction, point.fraction))));
      if (!recorded) addUniform(point.fraction, point.uniform_T_max_K);
    }
    const uniform = [...byFraction.values()].sort((a, b) => a.fraction - b.fraction);
    designs.sort((a, b) => a.mode.localeCompare(b.mode));
    const points = [...uniform, ...designs].sort((a, b) => a.fraction - b.fraction);
    return points.length ? { uniform, designs, points, matched: designs.filter(p => gain(p) !== null) } : null;
  }

  function sourceLabel(summary) {
    const source = summary.uniform_comparison?.source;
    const step = summary.baseline_transfer?.CFD_iteration ?? summary.baseline_transfer?.baseline_iteration;
    const label = typeof source === "string" ? source : "";
    const baseline = /OpenFOAM/i.test(label) ? "baseline" : "OpenFOAM baseline";
    return [label, Number.isFinite(step) ? `${baseline} step ${step}` : ""]
      .filter(Boolean).join(" · ");
  }

  const swatch = mode => `<i class="uniform-symbol ${mode}" aria-hidden="true"></i>`;

  function gainEquation(p) {
    const delta = gain(p);
    // Show a guard digit for the subtraction while keeping the signed result at card precision.
    const digits = delta === 0 ? 4 : Math.min(15, Math.max(4, 1 - Math.floor(Math.log10(Math.abs(delta)))));
    const uniform = (p.uniform_T_max_K - 273.15).toFixed(digits);
    const optimised = celsius(p).toFixed(digits);
    return `<li data-design="${p.mode}"><span class="uniform-equation-name">${swatch(p.mode)}${labels[p.mode]} · ${percent(p.fraction)} vol%</span>
      <span class="uniform-equation-values"><span>${uniform} °C</span> − <span>${optimised} °C</span> ${delta === 0 ? "=" : "≈"} <b>${signed(delta)} K</b></span></li>`;
  }

  function gainRows(designs) {
    if (!designs.length) return "";
    const rows = designs.map(d => {
      const delta = gain(d);
      const reading = delta === null ? "—" : `${signed(delta)} <small>K</small>`;
      const temperatures = delta === null ? "Equal-loading uniform peak unavailable"
        : `<span>Uniform ${(d.uniform_T_max_K - 273.15).toFixed(3)} °C</span><span>Optimised ${celsius(d).toFixed(3)} °C</span>`;
      return `<section class="uniform-gain" data-design="${d.mode}">
        <div class="uniform-gain-head"><b>${swatch(d.mode)}${labels[d.mode]}</b><span>${percent(d.fraction)} vol%</span></div>
        <strong class="uniform-delta" data-direction="${delta > 0 ? "cooler" : delta < 0 ? "hotter" : "neutral"}">${reading}</strong>
        <p class="caption uniform-peaks">${temperatures}</p>
        ${d.constraint_satisfied === false ? '<p class="uniform-constraint">Design constraint exceeded</p>' : ""}
      </section>`;
    }).join("");
    return `<h4>Layout gain</h4><p class="caption">Uniform peak − optimised peak</p>${rows}`;
  }

  function dataRows(points) {
    return points.map(p => {
      const delta = gain(p);
      return `<tr><th scope="row">${labels[p.mode]}</th><td>${percent(p.fraction)}</td><td>${volume(p.V_dia_mm3)}</td>
        <td>${celsius(p).toFixed(3)}</td><td>${delta === null ? "—" : signed(delta)}</td></tr>`;
    }).join("");
  }

  function gapLabels(gaps, positions, left, right, top, bottom) {
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    const occupied = positions.map(p => ({ ...p, halfWidth: 7, halfHeight: 7, weight: 1 }));
    for (const gap of gaps) {
      occupied.push({ x: gap.x, y: (gap.y1 + gap.y2) / 2,
        halfWidth: 2, halfHeight: Math.abs(gap.y2 - gap.y1) / 2, weight: 1 });
    }
    return gaps.map(({ point, x, y1, y2 }, i) => {
      const text = `${signed(gain(point))} K`, halfWidth = text.length * 3.6;
      const middle = (y1 + y2) / 2;
      const leftFirst = gaps.length === 1 ? x > (left + right) / 2 : i === 0;
      let best, bestCost = Infinity;
      // Prefer the midpoint of the gap. Move away from marks and the other label near an edge.
      for (const dy of [0, -18, 18, -36, 36, -54, 54]) {
        for (const side of (leftFirst ? [-1, 1] : [1, -1])) {
          const desiredX = x + side * (halfWidth + 10);
          const cx = clamp(desiredX, left + halfWidth, right - halfWidth);
          const cy = clamp(middle + dy, top + 8, bottom - 8);
          let cost = cx === desiredX ? 0 : 0.5;
          for (const box of occupied) {
            const overlaps = Math.abs(box.x - cx) < halfWidth + box.halfWidth + 2 &&
              Math.abs(box.y - cy) < 8 + box.halfHeight + 2;
            if (overlaps) cost += box.weight;
          }
          if (cost < bestCost) { best = { x: cx, y: cy }; bestCost = cost; }
        }
        if (bestCost === 0) break;
      }
      occupied.push({ ...best, halfWidth, halfHeight: 8, weight: occupied.length + 1 });
      const edge = clamp(x, best.x - halfWidth, best.x + halfWidth);
      return `<g data-gain-mode="${point.mode}"><line class="uniform-gap-guide ${point.mode}" x1="${x}" y1="${middle}" x2="${edge}" y2="${best.y}"/>
        <text class="uniform-gap-label ${point.mode}" x="${best.x}" y="${best.y}" text-anchor="middle" dominant-baseline="central">${text}</text></g>`;
    }).join("");
  }

  function chart(model, width, niceTicks) {
    const height = 174, left = 52, right = width - 20, top = 10, bottom = height - 25;
    const maxPercent = model.points.at(-1).fraction * 100 || 1;
    let min = Infinity, max = -Infinity;
    for (const p of model.points) {
      const temperature = celsius(p);
      min = Math.min(min, temperature);
      max = Math.max(max, temperature);
    }
    const pad = (max - min || 1) * 0.10;
    const X = p => left + (p.fraction * 100 / maxPercent) * (right - left);
    const Y = temp => top + (max + pad - temp) / (max - min + 2 * pad) * (bottom - top);
    const yTicks = niceTicks(min - pad, max + pad, 4);
    const decimals = Math.max(0, Math.min(6, -Math.floor(Math.log10(yTicks.step))));
    const grid = yTicks.ticks.map(t => `<line class="uniform-gridline" x1="${left}" x2="${right}" y1="${Y(t)}" y2="${Y(t)}"/>
      <text class="uniform-tick" x="${left - 8}" y="${Y(t) + 4}" text-anchor="end">${t.toFixed(decimals)}</text>`).join("");
    const xTicks = niceTicks(0, maxPercent, Math.min(8, Math.max(2, Math.floor((right - left) / 60)))).ticks;
    const axis = xTicks.map(t => `<text class="uniform-tick" x="${X({ fraction: t / 100 })}" y="${bottom + 18}" text-anchor="middle">${t}</text>`).join("");
    const gaps = model.matched.map(point => ({ point, x: X(point), y1: Y(point.uniform_T_max_K - 273.15), y2: Y(celsius(point)) }))
      .sort((a, b) => a.x - b.x);
    const links = gaps.map(({ point, x, y1, y2 }) =>
      `<line class="uniform-link ${point.mode}" x1="${x}" x2="${x}" y1="${y1}" y2="${y2}"/>`).join("");
    // Copper can be a separate reference below the minimum. Never interpolate across either gap.
    const composite = model.uniform.filter(p => p.fraction < 1 && p.fraction >= model.minimum && p.fraction <= model.cap);
    const curve = composite.length >= 3 ? `<polyline class="uniform-line" points="${composite.map(
      p => `${X(p)},${Y(celsius(p))}`).join(" ")}"/>` : "";
    const positions = model.points.map(p => ({ x: X(p), y: Y(celsius(p)) }));
    const marks = model.points.map((p, index) => {
      const { x, y } = positions[index];
      if (p.mode === "uniform") return `<circle class="uniform-dot" cx="${x}" cy="${y}" r="3.5"/>`;
      const shape = p.mode === "problem1" ? "M0 -6 L6 5 H-6 Z" : "M0 -6 L6 0 L0 6 L-6 0 Z";
      return `<path class="uniform-end ${p.mode}" transform="translate(${x} ${y})" d="${shape}"/>`;
    }).join("");
    const svg = `<svg aria-hidden="true" viewBox="0 0 ${width} ${height}">
      ${grid}<line class="uniform-axisline" x1="${left}" x2="${right}" y1="${bottom}" y2="${bottom}"/>${axis}${curve}${links}${marks}
      ${gapLabels(gaps, positions, left, right, top, bottom)}
      <circle class="uniform-cursor" r="9"/></svg>`;
    return { svg, positions };
  }

  function mount(root, niceTicks) {
    const el = name => root.querySelector(`#uniform-comparison-${name}`);
    const plot = el("plot"), reading = el("reading"), status = el("status"), content = el("content");
    let current, model, positions = [], selected = 0;
    function inspect(index) {
      if (!model || !positions.length) return;
      selected = Math.max(0, Math.min(model.points.length - 1, index));
      const p = model.points[selected], loc = positions[selected];
      const cursor = plot.querySelector(".uniform-cursor");
      cursor.setAttribute("cx", loc.x);
      cursor.setAttribute("cy", loc.y);
      const description = `${labels[p.mode]} · ${percent(p.fraction)} vol% · ${celsius(p).toFixed(3)} °C`;
      reading.textContent = description;
      plot.setAttribute("aria-valuenow", selected + 1);
      const delta = gain(p);
      plot.setAttribute("aria-valuetext", delta === null ? description : `${description}. Layout gain ${signed(delta)} K.`);
    }
    function draw() {
      if (!model || !plot.clientWidth) return;
      const rendered = chart(model, plot.clientWidth, niceTicks);
      plot.innerHTML = rendered.svg;
      positions = rendered.positions;
      inspect(selected);
    }
    function nearest(event) {
      if (!positions.length) return;
      const label = event.target?.closest?.("[data-gain-mode]");
      if (label) { inspect(model.points.findIndex(p => p.mode === label.dataset.gainMode)); return; }
      const box = plot.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
      let closest = 0, distance = Infinity;
      positions.forEach((loc, i) => {
        const d = (x - loc.x) ** 2 + (y - loc.y) ** 2;
        if (d < distance) { closest = i; distance = d; }
      });
      inspect(closest);
    }
    plot.addEventListener("keydown", event => {
      if (!model) return;
      const indices = { ArrowLeft: selected - 1, ArrowDown: selected - 1, ArrowRight: selected + 1,
        ArrowUp: selected + 1, Home: 0, End: model.points.length - 1 };
      if (Object.hasOwn(indices, event.key)) { event.preventDefault(); inspect(indices[event.key]); }
    });
    plot.addEventListener("pointerdown", nearest);
    plot.addEventListener("pointermove", event => { if (event.pointerType === "mouse") nearest(event); });
    new ResizeObserver(draw).observe(plot);

    function update(summary) {
      if (summary === current) return;
      current = summary;
      root.hidden = !summary;
      model = series(summary?.uniform_comparison);
      if (model) {
        const local = summary.verified_final?.local_fraction;
        model.minimum = local?.allowed_min ?? 0;
        model.cap = local?.composite_v_max ?? 1;
      }
      positions = [];
      plot.innerHTML = "";
      reading.textContent = "";
      el("rows").innerHTML = el("gains").innerHTML = el("legend").innerHTML = "";
      const matched = model?.matched || [];
      el("derivation").hidden = !matched.length;
      el("equations").innerHTML = matched.map(gainEquation).join("");
      plot.setAttribute("aria-describedby", matched.length ? "uniform-comparison-keys uniform-comparison-gain-key" : "uniform-comparison-keys");
      el("source").textContent = summary ? sourceLabel(summary) : "";
      root.querySelector("details").open = false;
      content.hidden = !model;
      const comparison = summary?.uniform_comparison;
      let message = "";
      if (summary && !model) message = "This run has no saved uniform comparison.";
      else if (comparison?.status === "partial") message = "Only the available comparison points are shown.";
      if (message && typeof comparison?.reason === "string" && comparison.reason) message = comparison.reason;
      status.textContent = message;
      status.hidden = !message;
      if (!model) return;
      const modes = [...new Set(model.points.map(p => p.mode))];
      el("legend").innerHTML = ["uniform", "problem1", "problem2"].filter(mode => modes.includes(mode))
        .map(mode => `<span>${swatch(mode)}${mode === "uniform" ? "Uniform loading" : labels[mode]}</span>`).join("");
      const gains = el("gains");
      gains.hidden = !model.designs.length;
      gains.innerHTML = gainRows(model.designs);
      el("rows").innerHTML = dataRows(model.points);
      selected = Math.max(0, model.points.findIndex(p => p.mode === summary.mode));
      plot.setAttribute("aria-valuemin", 1);
      plot.setAttribute("aria-valuemax", model.points.length);
      draw();
    }
    return { update };
  }
  return { mount };
})();
