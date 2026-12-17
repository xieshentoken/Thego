/* STEP coordinates and the display triangulation use mm. No edits to the draft. */
const ScreeningPath = (() => {
  const axes = [0, 1, 2], eps = 0.00001;
  const round = x => Math.round(x * 1e6) / 1e6;
  const size = solid => axes.map(i => round(solid.bounds_mm[i+3] - solid.bounds_mm[i]));
  const order = n => [...axes.filter(i => i !== n), n];

  function conductivity(material) {
    const keys = ["kx", "ky", "kz"];
    if (keys.some(k => k in material)) return keys.map(k => material[k]);
    return axes.map(() => material.k ?? material.k_Cu);
  }

  // Intersect a line normal to the contact plane with each triangle of the boss.
  // Return the first exit from the solid entered at the far TIM face.
  function depth(mesh, id, [u,v,n], x, y, start, sign) {
    if (!mesh) return null;
    let entry = false, exit = Infinity;
    for (let i=0; i<mesh.faces.length; ++i) {
      if (mesh.entity[mesh.face_cells?.[i] ?? i] !== id) continue;
      const face = mesh.faces[i], a = mesh.points[face[0]], b = mesh.points[face[1]], c = mesh.points[face[2]];
      const dx = b[u]-a[u], dy = b[v]-a[v], ex = c[u]-a[u], ey = c[v]-a[v];
      const det = dx*ey-dy*ex;
      if (Math.abs(det) < 1e-14) continue;
      const s = ((x-a[u])*ey-(y-a[v])*ex)/det, t = (dx*(y-a[v])-dy*(x-a[u]))/det;
      if (s < -1e-9 || t < -1e-9 || s+t > 1+1e-9) continue;
      const d = sign*(a[n]+s*(b[n]-a[n])+t*(c[n]-a[n])-start);
      if (Math.abs(d) <= eps) entry = true;
      if (d > eps) exit = Math.min(d, exit);
    }
    return entry && Number.isFinite(exit) ? round(exit) : null;
  }

  function read(item, ids, axis) {
    const {metadata, cfg, surface} = item;
    if (ids.some(id=>!id)) throw Error("Choose the heat source, TIM and boss to read their dimensions.");
    if (new Set(ids).size !== 3) throw Error("Select three different parts.");
    const solids = ids.map(id => metadata.solids.find(s => s.id === id));
    const parts = ids.map(id => cfg.cad.parts[id]);
    if (solids.some(s => !s) || parts.some(p => !p || p.role === "fluid"))
      throw Error("Select a solid for each layer.");
    const [source,tim,boss] = solids, [chip,pad,block] = parts;
    const dims = size(tim);
    const n = axis === "auto" ? dims.indexOf(Math.min(...dims)) : Number(axis);
    const [u,v] = order(n), notes = [];
    const span = i => {
      const lo = Math.max(...solids.map(s => s.bounds_mm[i]));
      const hi = Math.min(...solids.map(s => s.bounds_mm[i+3]));
      if (hi-lo <= eps) throw Error("No common footprint. Check the parts and flow axis.");
      return [round(hi-lo), (hi+lo)/2];
    };
    const [a,x] = span(u), [b,y] = span(v);
    const [L,W] = [size(boss)[u],size(boss)[v]];
    const low = tim.bounds_mm[n], high = tim.bounds_mm[n+3];
    const sign = Math.abs(source.bounds_mm[n+3]-low) < eps ? 1 :
      Math.abs(source.bounds_mm[n]-high) < eps ? -1 : 0;
    if (!sign) throw Error("The source and TIM faces do not meet on this axis.");
    const depths = [[0,0],[1,1],[-1,1],[1,-1],[-1,-1]].map(([i,j]) =>
      depth(surface,boss.id,[u,v,n],x+i*0.44*a,y+j*0.44*b,sign>0?high:low,sign));
    if (!depths[0]) throw Error("No boss contact at the TIM centre. Check the selected stack.");
    if (depths.some(d => !d || Math.abs(d-depths[0]) > eps)) notes.push("Uneven boss or partial contact. Using centre depth.");
    if (solids.some(s => Math.abs(s.volume_mm3 / size(s).reduce((a,b)=>a*b) - 1) > 0.001))
      notes.push("Non-box geometry. Check equivalent dimensions.");
    if ([u,v].some((i,j) => Math.abs((boss.bounds_mm[i]+boss.bounds_mm[i+3])/2-[x,y][j]) > eps))
      notes.push("Offset footprint recentered.");
    if (a+eps < size(source)[u] || b+eps < size(source)[v]) notes.push("Only the common footprint is used.");
    const m = pad.material;
    if (m.thickness_mm && Math.abs(m.thickness_mm-dims[n])>eps)
      notes.push("Using assigned TIM thickness over STEP " + dims[n] + " mm.");
    if (parts.some(p => !p.role)) notes.push("Unassigned parts. Check roles and material values.");
    if (Object.values(cfg.cad.parts).filter(p=>p.power_W>0).length>1)
      notes.push("Other powered parts excluded.");
    const xyz = conductivity(block.material);
    const path = {L,W,H:depths[0],a,b,Q:chip.power_W || null};
    const base = {x:xyz[0],y:xyz[1],z:xyz[2],k:conductivity(m)[n],t:m.thickness_mm || dims[n],
      rc:m.R_contact ?? 0,extra:0};
    return {path,base,n,notes,solids,parts,sign};
  }
  return {read,order,size,conductivity};
})();
if (typeof module !== "undefined") module.exports = ScreeningPath;
