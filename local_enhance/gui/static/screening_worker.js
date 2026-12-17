/* Centred, uniform flux. Orthotropic axes follow STEP. All lengths enter in mm. */
"use strict";
function modes(width, length, ratio) {
  const r = width / length;
  if (!(r >= 0.025 && r <= 1)) throw Error("Each footprint side must cover 2.5–100% of its boss side.");
  const count = r === 1 ? 0 : Math.max(200, Math.ceil(32/r));
  const weights = new Float64Array(count+1), frequencies = new Float64Array(count+1);
  weights[0] = 1;
  for (let i=1; i<=count; ++i) {
    const angle = Math.PI*i*r;
    weights[i] = 2*(Math.sin(angle)/angle)**2;
    frequencies[i] = (2*Math.PI*i/length)**2 * ratio;
  }
  return {weights,frequencies,count};
}

function spreading({L,W,H,a,b}, [ku,kv,kn], cache) {
  const key = [ku/kn,kv/kn].join("/");
  if (!cache.has(key)) {
    const u = modes(a,L,ku/kn), v = modes(b,W,kv/kn);
    let full = 0, half = 0;
    for (let i=0; i<=u.count; ++i) {
      for (let j=0; j<=v.count; ++j) {
        const g = Math.sqrt(u.frequencies[i]+v.frequencies[j]);
        const term = u.weights[i]*v.weights[j]*(g ? Math.tanh(g*H)/g : H);
        full += term;
        if (2*i <= u.count && 2*j <= v.count) half += term;
      }
    }
    cache.set(key,{scaled:1000*full/(L*W),error:Math.abs(full-half)/full});
  }
  const {scaled,error} = cache.get(key);
  if (!(error <= 0.001)) throw Error("Series change exceeds 0.1%. Check dimensions or use CHT.");
  return {boss:scaled/kn,error};
}

function compare({path, A, B, axes, cards, mode}) {
  const cache = new Map();
  function solve(p) {
    for (const key of ["L","W","H","a","b","Q","x","y","z","t","k","rc","extra"]) {
      const value = ["L","W","H","a","b","Q"].includes(key) ? path[key] : p[key];
      if (!Number.isFinite(value) || value > 1e6 || (["rc","extra"].includes(key) ? value < 0 : value <= 0))
        throw Error("Check " + key + ". Enter positive values. Contact and extra R can be zero.");
    }
    const {boss,error} = spreading(path,axes.map(i=>[p.x,p.y,p.z][i]),cache);
    const area = path.a*path.b;
    const tim = 1000*p.t/(p.k*area), contact = 1e6*p.rc/area+p.extra;
    const R = boss+tim+contact, drop = R*path.Q;
    if (!(drop>0 && Number.isFinite(drop))) throw Error("Check resistance and dimensions.");
    return {boss,tim,contact,error,R,drop};
  }
  const a = solve(A), b = solve(B);
  const rows = [], skipped = [];
  for (const {id,xyz} of cards) {
    const [x,y,z] = xyz;
    try {
      const result = solve(mode==="boss" ? {...B,x,y,z} : {...B,k:xyz[axes[2]]});
      rows.push({id,...result});
    } catch (e) { skipped.push({id,reason:e.message}); }
  }
  return {a,b,rows:rows.sort((p,q)=>p.drop-q.drop),skipped};
}

if (typeof module !== "undefined") module.exports = {compare};
else self.onmessage = ({data}) => {
  try { self.postMessage(compare(data)); }
  catch (e) { self.postMessage({error:e.message}); }
};
