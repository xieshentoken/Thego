/* Time trace for the verified transient design. */
const TransientTrace = (() => {
  // One y-axis per panel: temperatures (K) on top, the power waveform as its own strip below (shared time axis).
  const TR = { W: 640, H: 190, P: 54, m: { l: 52, r: 74, t: 10, b: 22 } };
  const stepPower = (tr) => tr.step_power_scale || tr.power_scale;  // mean power of each Backward-Euler step
  function transientScales(tr) {
    const { W, H, P, m } = TR, t = tr.t_s, t0 = 0, t1 = t.at(-1);
    const all = tr.T_max_K.concat(tr.T_KS_K);
    let lo = Math.min(...all), hi = Math.max(...all); const pad = 0.06 * (hi - lo || 1); lo -= pad; hi += pad;
    const pmax = Math.max(...stepPower(tr), 1e-9);
    const X = (v) => m.l + (v - t0) / (t1 - t0 || 1) * (W - m.l - m.r);
    const Y = (v) => m.t + (hi - v) / (hi - lo) * (H - m.t - m.b);
    const PY = (v) => H + 8 + (1 - v / (pmax * 1.1)) * (P - 14);
    return { X, Y, PY, lo, hi, pmax, t1 };
  }
  function render(tr, verified, fmt, helpIcon) {
    const { W, H, P, m } = TR, { X, Y, PY, lo, hi, pmax, t1 } = transientScales(tr), t = tr.t_s;
    const fmtSec = time => formatTime(time, fmt);
    const line = (vals) => vals.map((v, i) => `${i ? "L" : "M"}${X(t[i]).toFixed(1)},${Y(v).toFixed(1)}`).join("");
    // Backward Euler: the step power is constant on (t_{n-1}, t_n]
    let pw = `M${X(0).toFixed(1)},${PY(0).toFixed(1)}`;
    t.forEach((ti, i) => { const x0 = X(i ? t[i - 1] : 0), x1 = X(ti), y = PY(stepPower(tr)[i]).toFixed(1); pw += `L${x0.toFixed(1)},${y}L${x1.toFixed(1)},${y}`; });
    pw += `L${X(t1).toFixed(1)},${PY(0).toFixed(1)}Z`;
    const ticks = [lo + 0.06 / 1.12 * (hi - lo), (lo + hi) / 2, hi - 0.06 / 1.12 * (hi - lo)];
    const grid = ticks.map((v) => `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)" stroke-width="1"/><text x="${m.l - 6}" y="${Y(v) + 3.5}" text-anchor="end" class="tr-ax">${fmt(v, 1)}</text>`).join("");
    const xt = [0, t1 / 2, t1].map((v) => `<text x="${X(v)}" y="${H + P + 12}" text-anchor="middle" class="tr-ax">${fmtSec(v)}</text>`).join("");
    const verifiedPeak = t.indexOf(verified.t_peak_s);
    const iPk = verifiedPeak >= 0 ? verifiedPeak : tr.T_max_K.indexOf(Math.max(...tr.T_max_K));
    const lastKS = tr.T_KS_K.at(-1), lastMax = tr.T_max_K.at(-1);
    // end labels: keep >= 15 units apart (T_KS sits at or above T_max, so it takes the upper slot)
    const gap = Y(lastMax) - Y(lastKS), push = Math.max(0, (15 - gap) / 2), sep = [-push, push];
    const rows = t.map((ti, i) => `<tr><td>${fmtSec(ti)}</td><td>${fmt(stepPower(tr)[i], 2)}</td><td>${fmt(tr.T_max_K[i], 3)}</td><td>${fmt(tr.T_KS_K[i], 3)}</td></tr>`).join("");
    return `<section class="tr-card"><h4>Transient · final design${helpIcon("chart.transient")}</h4>
      <div class="tr-legend"><span><i style="background:var(--s2)"></i>T<sub>max</sub> (chip peak)</span><span><i style="background:var(--s1)"></i>T<sub>KS</sub> per step</span><span><i style="background:var(--ink-3)"></i>power × Q</span>
        <span class="tr-note">verified peak ${fmt(tr.T_max_K[iPk], 2)} K at t = ${fmtSec(t[iPk])} · energy in ${fmt(tr.energy_in_J, 2)} J, stored ${fmt(tr.energy_stored_J, 2)} J</span></div>
      <svg id="tr-svg" viewBox="0 0 ${W} ${H + P + 16}" role="img" aria-label="Chip temperature and power versus time for the final design">
        ${grid}
        <text x="${m.l - 6}" y="${m.t - 1}" text-anchor="end" class="tr-ax">K</text>
        <path d="${pw}" fill="var(--ink-3)" fill-opacity="0.18" stroke="var(--ink-3)" stroke-width="1.5" stroke-linejoin="round"/>
        <text x="${m.l - 6}" y="${PY(pmax) + 3.5}" text-anchor="end" class="tr-ax">${fmt(pmax, 1)}×</text>
        <line x1="${m.l}" x2="${W - m.r}" y1="${PY(0)}" y2="${PY(0)}" stroke="var(--line)"/>
        <path d="${line(tr.T_KS_K)}" fill="none" stroke="var(--s1)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
        <path d="${line(tr.T_max_K)}" fill="none" stroke="var(--s2)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
        <circle cx="${X(t[iPk])}" cy="${Y(tr.T_max_K[iPk])}" r="4" fill="var(--s2)" stroke="var(--surface)" stroke-width="2"/>
        <text x="${W - m.r + 6}" y="${Y(lastKS) + 3.5 + sep[0]}" class="tr-lbl">T<tspan baseline-shift="sub" font-size="8">KS</tspan></text>
        <text x="${W - m.r + 6}" y="${Y(lastMax) + 3.5 + sep[1]}" class="tr-lbl">T<tspan baseline-shift="sub" font-size="8">max</tspan></text>
        ${xt}
        <g id="tr-hover" pointer-events="none"></g>
        <rect id="tr-hit" x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H + P}" fill="transparent"/>
      </svg>
      <details class="tr-table"><summary>Table (${t.length} steps)</summary><table><thead><tr><th>t</th><th>power × Q</th><th>T<sub>max</sub> K</th><th>T<sub>KS</sub> K</th></tr></thead><tbody>${rows}</tbody></table></details>
    </section>`;
  }
  const formatTime = (s, fmt) => (s === 0 ? "0 s" : s < 1e-3 ? `${fmt(s * 1e6, 0)} µs` : s < 1 ? `${fmt(s * 1e3, s < 0.01 ? 1 : 0)} ms` : `${fmt(s, s < 10 ? 2 : 1)} s`);
  function bind(root, tr, fmt, tip) {
    const svg = root.querySelector("#tr-svg"), hit = root.querySelector("#tr-hit"), g = root.querySelector("#tr-hover");
    if (!svg || !hit) return;
    const { X, Y, PY } = transientScales(tr), t = tr.t_s, { H, P, m } = TR;
    hit.addEventListener("mousemove", (e) => {
      const r = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal, sx = (e.clientX - r.left) * vb.width / r.width;
      let i = 0, best = Infinity;
      t.forEach((ti, k) => { const d = Math.abs(X(ti) - sx); if (d < best) { best = d; i = k; } });
      const x = X(t[i]);
      g.innerHTML = `<line x1="${x}" x2="${x}" y1="${m.t}" y2="${H + P - 6}" stroke="var(--ink-3)" stroke-width="1"/>
        <circle cx="${x}" cy="${Y(tr.T_KS_K[i])}" r="4.5" fill="var(--s1)" stroke="var(--surface)" stroke-width="2"/>
        <circle cx="${x}" cy="${Y(tr.T_max_K[i])}" r="4.5" fill="var(--s2)" stroke="var(--surface)" stroke-width="2"/>
        <circle cx="${x}" cy="${PY(stepPower(tr)[i])}" r="3.5" fill="var(--ink-3)" stroke="var(--surface)" stroke-width="2"/>`;
      tip.show(`<b>t = ${formatTime(t[i], fmt)}</b><br>T<sub>max</sub> ${fmt(tr.T_max_K[i], 3)} K<br>T<sub>KS</sub> ${fmt(tr.T_KS_K[i], 3)} K<br>power ${fmt(stepPower(tr)[i], 2)} × Q (step mean)`, e.clientX, e.clientY);
    });
    hit.addEventListener("mouseleave", () => { g.innerHTML = ""; tip.hide(); });
  }

  return { render, bind };
})();
