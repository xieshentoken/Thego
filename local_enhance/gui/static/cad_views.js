/* Surface and section geometry for imported STEP cases. */
const CadViews = (() => {
  const surfaceCache = new WeakMap();
  const designCache = new WeakMap();
  const sectionCache = new WeakMap();
  const tetraEdges = [[0, 1], [0, 2], [0, 3], [1, 2], [1, 3], [2, 3]];
  const tetraFaces = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]];
  const designZone = 3;
  const sectionSteps = 100;

  function bounds(points) {
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (const point of points) {
      for (let axis = 0; axis < 3; axis++) {
        lo[axis] = Math.min(lo[axis], point[axis]);
        hi[axis] = Math.max(hi[axis], point[axis]);
      }
    }
    return { lo, hi };
  }

  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

  function crossAt(p, q, r) {
    const a = q.map((v, axis) => v - p[axis]), b = r.map((v, axis) => v - p[axis]);
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  }

  function normal([p, q, r]) {
    const cross = crossAt(p, q, r);
    const length = Math.hypot(...cross) || 1;
    return cross.map(value => value / length);
  }

  function geometry(mesh) {
    if (surfaceCache.has(mesh)) return surfaceCache.get(mesh);
    const { points } = mesh;
    const edges = new Map();
    const faces = mesh.faces.map(([a, b, c], i) => {
      const p = [points[a], points[b], points[c]], n = normal(p);
      const entity = mesh.entity[mesh.face_cells?.[i] ?? i];
      for (const [i, j] of [[a, b], [b, c], [c, a]]) {
        const key = `${entity}:${Math.min(i, j)}:${Math.max(i, j)}`;
        const old = edges.get(key);
        if (old) {
          old.count++;
          old.crease ||= Math.abs(dot(n, old.n)) < 0.93;
        } else {
          edges.set(key, { entity, points: [points[i], points[j]], n, count: 1, crease: false });
        }
      }
      return { p, n, entity };
    });
    const result = { bbox: bounds(points), faces,
      edges: [...edges.values()].filter(edge => edge.count === 1 || edge.crease) };
    surfaceCache.set(mesh, result);
    return result;
  }

  function designSurface(mesh, values, threshold, vmax, visible) {
    const previous = designCache.get(mesh);
    const selection = visible && [...visible].sort().join();
    if (previous?.values === values && previous.threshold === threshold && previous.vmax === vmax
      && previous.selection === selection) return previous;
    const pending = new Map();
    const base = mesh.points.length;
    const numericKeys = base ** 3 <= Number.MAX_SAFE_INTEGER;
    let cellCount = 0;
    mesh.cells.forEach((cell, owner) => {
      if (mesh.zone[owner] !== designZone || !(values[owner] >= threshold)
        || (visible && !visible.has(mesh.entity[owner]))) return;
      cellCount++;
      tetraFaces.forEach(([a, b, c], localFace) => {
        const i = cell[a], j = cell[b], k = cell[c];
        const first = Math.min(i, j, k), last = Math.max(i, j, k);
        const middle = i + j + k - first - last;
        const key = numericKeys ? (first * base + middle) * base + last : `${first}:${middle}:${last}`;
        // A face shared by two selected cells is inside the selected volume.
        if (!pending.delete(key)) pending.set(key, owner * 4 + localFace);
      });
    });
    const faces = [...pending.values()].map(encoded => {
      const owner = Math.floor(encoded / 4), localFace = encoded % 4;
      const cell = mesh.cells[owner];
      const p = tetraFaces[localFace].map(index => mesh.points[cell[index]]);
      let n = normal(p);
      if (dot(n, mesh.points[cell[localFace]].map((value, axis) => value - p[0][axis])) > 0) {
        [p[1], p[2]] = [p[2], p[1]];
        n = n.map(value => -value);
      }
      return { p, n, t: Math.min(1, values[owner] / (vmax || 1)) };
    });
    const result = { values, threshold, vmax, faces, cellCount, selection };
    designCache.set(mesh, result);
    return result;
  }

  function covers(solids, parts) {
    return new Set((solids || []).filter(solid => parts[solid.id]?.role === "fixed" &&
      /\b(?:cover|lid|housing|manifold)\b|盖|殼|壳/i.test(solid.name.replaceAll("_", " "))).map(solid => solid.id));
  }

  function surface(mesh, parts, fields, threshold, vmax, coverIds = new Set(), coverMode = "solid", visible, opacity) {
    const source = geometry(mesh);
    const colors = { chip: "chip", tim1: "tim", fixed: "fixed", fluid: "fluid", heatsink: "sink" };
    const values = mesh.cells && fields?.vd_phys;
    const design = values ? designSurface(mesh, values, threshold, vmax, visible) : null;
    const faces = design ? [...design.faces] : [];
    for (const face of source.faces) {
      const role = parts?.[face.entity]?.role;
      const cover = coverIds.has(face.entity);
      if ((visible && !visible.has(face.entity)) || (design && role === "heatsink") || (cover && coverMode === "hidden")) continue;
      const alpha = cover ? (coverMode === "translucent" ? 0.22 : 1)
        : role === "fluid" ? 0.30 : design && role === "fixed" ? 0.19 : 1;
      faces.push({ ...face, color: colors[role] || "sink", alpha: Math.min(alpha, opacity?.(face.entity) ?? 1) });
    }
    const edges = source.edges.filter(({ entity }) => (!visible || visible.has(entity)) &&
      (design ? parts?.[entity]?.role === "heatsink" : coverMode !== "hidden" || !coverIds.has(entity))).map(edge => edge.points);
    return { faces, bbox: source.bbox, edges, cellCount: design?.cellCount };
  }

  function scalarSurface(mesh, visible, values, opacity) {
    const source = geometry(mesh);
    const faces = [];
    for (const [index, face] of source.faces.entries()) {
      if (visible.has(face.entity)) {
        faces.push({ ...face, value: values[mesh.face_cells[index]], alpha: opacity(face.entity) });
      }
    }
    for (const [a, b, c, first, second] of mesh.interfaces || []) {
      const ea = mesh.entity[first], eb = mesh.entity[second];
      const aa = visible.has(ea) ? opacity(ea) : 0, ab = visible.has(eb) ? opacity(eb) : 0;
      if (aa === ab) continue;
      const owner = aa > ab ? first : second;
      const p = [mesh.points[a], mesh.points[b], mesh.points[c]];
      faces.push({ p, n: normal(p), entity: mesh.entity[owner], value: values[owner], alpha: Math.max(aa, ab) });
    }
    return { faces, bbox: source.bbox, edges: source.edges.filter(e => visible.has(e.entity)).map(e => e.points) };
  }

  function baselineFaces(mesh, field, alpha) {
    return mesh.triangles.map(indices => {
      const p = indices.map(i => mesh.points[i]);
      const value = indices.reduce((sum, i) => sum + mesh.fields[field][i], 0) / 3;
      return { p, n: normal(p), value, alpha };
    });
  }

  function configurationSurface(mesh, parts, { selected, roleFilter, opacity }) {
    const source = geometry(mesh);
    const role = entity => parts[entity]?.role || "";
    const visible = entity => roleFilter === "all" || role(entity) === roleFilter;
    const hasSelection = selected != null && visible(selected);
    const faces = source.faces.filter(({ entity }) => visible(entity)).map(face => {
      const partRole = role(face.entity);
      const highlighted = face.entity === selected;
      const alpha = highlighted ? Math.max(opacity, 0.8)
        : opacity * (hasSelection ? 0.12 : partRole === "fluid" ? 0.3 : 1);
      return { ...face, highlighted, color: highlighted ? "selected" : partRole, alpha };
    });
    const edges = source.edges.filter(({ entity }) => visible(entity) && (!hasSelection || selected === entity))
      .map(edge => edge.points);
    return { faces, edges, bbox: source.bbox };
  }

  function defaultTopSection(mesh, values) {
    const { lo, hi } = geometry(mesh).bbox;
    const step = (hi[2] - lo[2]) / (sectionSteps + 1);
    const scores = new Float64Array(sectionSteps + 2);
    let strongest = 0, fallback;
    mesh.cells.forEach((cell, i) => {
      if (mesh.zone[i] !== designZone) return;
      const p = cell.map(node => mesh.points[node]);
      const z = p.map(point => point[2]), min = Math.min(...z), max = Math.max(...z);
      if (max <= min) return;
      const volume6 = Math.abs(dot(crossAt(p[0], p[1], p[2]), p[3].map((v, a) => v - p[0][a])));
      const weight = volume6 * Math.max(values[i], 0) / (max - min);
      if (weight > strongest || fallback === undefined) {
        strongest = weight;
        fallback = z.reduce((sum, v) => sum + v, 0) / 4;
      }
      const from = Math.max(0, Math.floor((min - lo[2]) / step - 0.5) + 1);
      const to = Math.min(sectionSteps, Math.ceil((max - lo[2]) / step - 0.5) - 1);
      if (from > to) return;
      scores[from] += weight;
      scores[to + 1] -= weight;
    });
    let position = 50, score = 0, peak = 0;
    for (let i = 0; i <= sectionSteps; i++) {
      score += scores[i];
      if (score > peak) { peak = score; position = i; }
    }
    if (!peak && fallback !== undefined) {
      position = Math.max(0, Math.min(sectionSteps, Math.floor((fallback - lo[2]) / step)));
      return { position, coordinate: fallback };
    }
    return { position };
  }

  function section(mesh, axes, position, coordinate) {
    const key = `${axes.join()}:${position}:${coordinate ?? ""}`;
    const previous = sectionCache.get(mesh);
    if (previous?.key === key) return previous;
    const [ha, va, fa] = axes;
    const { lo, hi } = geometry(mesh).bbox;
    const value = coordinate ?? lo[fa] + (hi[fa] - lo[fa]) * (position + 0.5) / (sectionSteps + 1);
    const polygons = [];
    mesh.cells.forEach((cell, i) => {
      const vertices = cell.map(index => mesh.points[index]);
      const distances = vertices.map(point => point[fa] - value);
      if (distances.every(d => d < 0) || distances.every(d => d >= 0)) return;
      const crossings = [];
      for (const [a, b] of tetraEdges) {
        if ((distances[a] < 0) === (distances[b] < 0)) continue;
        const pa = vertices[a], pb = vertices[b];
        const t = distances[a] / (distances[a] - distances[b]);
        const coordinates = [ha, va].map(axis => pa[axis] + t * (pb[axis] - pa[axis]));
        if (!crossings.some(([x, y]) => Math.hypot(x - coordinates[0], y - coordinates[1]) < 1e-9)) crossings.push(coordinates);
      }
      if (crossings.length < 3) return;
      const [cx, cy] = crossings.reduce(([x, y], p) => [x + p[0] / crossings.length, y + p[1] / crossings.length], [0, 0]);
      crossings.sort((a, b) => Math.atan2(a[1] - cy, a[0] - cx) - Math.atan2(b[1] - cy, b[0] - cx));
      polygons.push({ cell: i, points: crossings });
    });
    const result = { key, value, lo, hi, polygons };
    sectionCache.set(mesh, result);
    return result;
  }

  function hit(polygons, x, y) {
    return polygons.find(({ points }) => {
      let inside = false;
      for (let a = 0, b = points.length - 1; a < points.length; b = a++) {
        const [ax, ay] = points[a], [bx, by] = points[b];
        if ((ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax) inside = !inside;
      }
      return inside;
    })?.cell;
  }

  return { covers, defaultTopSection, surface, scalarSurface, baselineFaces, configurationSurface, section, sectionSteps, hit };
})();
