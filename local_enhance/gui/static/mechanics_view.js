/* Reuse the STEP camera and depth buffer. A selected patch owns whole mesh facets. */
"use strict";
function mechanicalView(canvas, legend, pick) {
  const camera = new Preview3D.Camera(),
    renderer = new Preview3D.Renderer(canvas);
  const tones = [
    [49, 86, 156],
    [64, 159, 190],
    [229, 215, 137],
    [217, 119, 65],
    [162, 37, 56],
  ];
  const rgb = (t) => {
    const x = Math.max(0, Math.min(4, t * 4)),
      i = Math.min(3, Math.floor(x));
    return [...tones[i].map((c, k) => (c + (tones[i + 1][k] - c) * (x - i)) / 255), 1];
  };
  let facets = [],
    drag,
    frame,
    crosses = [];
  const overlay = document.createElement("div");
  overlay.className = "hotspots";
  canvas.parentElement.append(overlay);
  function draw() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (!facets.length || canvas.hidden) return;
      const w = canvas.clientWidth,
        h = canvas.clientHeight;
      renderer.draw(camera, w, h, false);
      overlay.replaceChildren(
        ...crosses.map((p) => {
          const [x, y] = Preview3D.project(
            p,
            renderer,
            camera.matrix(),
            Math.min(w, h - 44) * 1.425 * camera.zoom,
            w,
            h,
            camera,
          );
          const mark = document.createElement("i");
          mark.style.left = x + "px";
          mark.style.top = y + "px";
          return mark;
        }),
      );
    });
  }
  function scene(data, { part, field, scale, face, markers }) {
    const xyz = data.U && scale ? data.points.map((p, i) => p.map((x, j) => x + data.U[i][j] * scale)) : data.points;
    const keys = [],
      tags = data.tags || [];
    for (const [key, ids] of Object.entries(data.patches || {})) {
      for (const i of ids) {
        keys[i] = key;
        tags[i] = Number(key.split(":")[0]);
      }
    }
    const nodal =
      field === "T"
        ? data.T
        : field === "U"
          ? data.U.map((u) => Math.hypot(...u) * 1000)
          : field === "warp"
            ? Object.fromEntries(data.lid.map((n, j) => [n, data.warp[j]]))
            : null;
    const lo = [Infinity, Infinity, Infinity],
      hi = lo.map((v) => -v);
    let min = Infinity,
      max = -Infinity;
    facets = [];
    data.triangles.forEach((ids, i) => {
      if (part && tags[i] !== +part) return;
      const value = nodal ? ids.reduce((a, id) => a + nodal[id] / 3, 0) : data.fields?.[field]?.[i];
      if (field && !Number.isFinite(value)) return;
      if (field) {
        min = Math.min(min, value);
        max = Math.max(max, value);
      }
      const p = ids.map((id) => xyz[id]);
      for (const v of p)
        v.forEach((x, k) => {
          lo[k] = Math.min(lo[k], x);
          hi[k] = Math.max(hi[k], x);
        });
      const [a, b] = p.slice(1).map((v) => v.map((x, k) => x - p[0][k]));
      const normal = [0, 1, 2].map((k) => a[(k + 1) % 3] * b[(k + 2) % 3] - a[(k + 2) % 3] * b[(k + 1) % 3]);
      facets.push({ p, n: normal.map((x) => x / (Math.hypot(...normal) || 1)), key: keys[i], tag: tags[i], value });
    });
    if (!facets.length) {
      canvas.hidden = true;
      legend.textContent = "No matching surface. Choose all solids.";
      return;
    }
    canvas.hidden = false;
    crosses = (markers || [])
      .filter((m) => !part || m.tag === +part)
      .map((m) => m.point.map((x, k) => x + scale * (m.delta?.[k] || 0)));
    renderer.setScene(
      facets,
      [],
      { lo, hi },
      (f) =>
        field
          ? rgb((f.value - min) / (max - min || 1))
          : f.key === face
            ? [1, 0.58, 0.1, 1]
            : [
                [0.37, 0.55, 0.74, 1],
                [0.8, 0.54, 0.32, 1],
                [0.32, 0.64, 0.55, 1],
              ][f.tag % 3],
      [0, 0, 0, 1],
    );
    legend.innerHTML = field
      ? `${min.toPrecision(4)}<span class="scale"></span>${max.toPrecision(4)}`
      : esc(face || "Click a face to select a support. Drag to rotate.");
    draw();
  }
  function select(x, y) {
    const w = canvas.clientWidth,
      h = canvas.clientHeight,
      m = camera.matrix();
    let depth = Infinity,
      hit;
    for (const f of facets) {
      const [[a, b, z], [c, d, u], [e, g, v]] = f.p.map((p) =>
        Preview3D.project(p, renderer, m, Math.min(w, h - 44) * 1.425 * camera.zoom, w, h, camera),
      );
      const det = (c - a) * (g - b) - (e - a) * (d - b);
      if (Math.abs(det) < 1e-8) continue;
      const s = ((x - a) * (g - b) - (y - b) * (e - a)) / det,
        t = ((c - a) * (y - b) - (d - b) * (x - a)) / det;
      const dist = (1 - s - t) * z + s * u + t * v;
      if (s >= 0 && t >= 0 && s + t <= 1 && dist < depth) {
        hit = f;
        depth = dist;
      }
    }
    if (hit?.key) pick(hit.key);
  }
  canvas.onpointerdown = (e) => {
    canvas.setPointerCapture(e.pointerId);
    drag = [e.clientX, e.clientY, 0];
  };
  canvas.onpointermove = (e) => {
    if (!drag) return;
    const x = e.clientX - drag[0],
      y = e.clientY - drag[1];
    camera.orbit(x, y, Math.min(canvas.clientWidth, canvas.clientHeight));
    drag = [e.clientX, e.clientY, drag[2] + Math.hypot(x, y)];
    draw();
  };
  canvas.onpointerup = (e) => {
    if (drag && drag[2] < 4) select(e.offsetX, e.offsetY);
    drag = null;
  };
  canvas.onpointercancel = () => {
    drag = null;
  };
  canvas.onwheel = (e) => {
    e.preventDefault();
    camera.zoom = Math.max(0.35, Math.min(6, camera.zoom * Math.exp(-e.deltaY * 0.002)));
    draw();
  };
  new ResizeObserver(draw).observe(canvas);
  return {
    scene,
    reset(top = false) {
      camera.reset();
      if (top) camera.setView("top");
      camera.zoom = 1.2;
      draw();
    },
  };
}
