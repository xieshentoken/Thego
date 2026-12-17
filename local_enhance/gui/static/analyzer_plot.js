/* The analysis camera shares the STEP coordinate convention. A shared
   depth + triangle buffer keeps probes and arrows on the visible surface,
   including on machines with no WebGL context or when exporting a frame. */
"use strict";
const AnalyzerPlot = (() => {
  // RGB control points, interpolated identically for the canvas and legend.
  const gradients = {
    viridis: [[68,1,84],[71,45,123],[59,82,139],[44,114,142],[33,145,140],[40,174,128],[94,201,98],[173,220,48],[253,231,37]],
    turbo: [[48,18,59],[70,106,227],[40,188,235],[50,242,152],[164,252,60],[237,208,58],[251,126,33],[209,47,5],[122,4,3]],
    inferno: [[0,0,4],[32,12,74],[87,16,110],[138,34,106],[188,55,84],[227,89,51],[249,142,9],[249,201,50],[252,255,164]],
    jet: [[0,0,128],[0,0,255],[0,128,255],[0,255,255],[128,255,128],[255,255,0],[255,128,0],[255,0,0],[128,0,0]],
    gray: [[0,0,0],[128,128,128],[255,255,255]],
    coolwarm: [[59,76,192],[98,130,234],[141,176,254],[184,208,249],[221,221,221],[245,196,173],[244,154,123],[222,96,77],[180,4,38]],
    bwr: [[0,0,255],[128,128,255],[255,255,255],[255,128,128],[255,0,0]],
    spectrum: [[46, 68, 139], [29, 132, 180], [45, 166, 158], [143, 201, 116], [252, 213, 89], [223, 115, 56], [167, 43, 54]],
    diverging: [[40, 82, 158], [106, 161, 206], [240, 239, 231], [241, 167, 101], [178, 56, 41]],
  };
  const norm = v => Math.hypot(...v);
  const dot = (u, v) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
  const dist = (u, v) => Math.hypot(u[0] - v[0], u[1] - v[1], u[2] - v[2]);
  const lift = (p, u, factor) => u && factor ? p.map((x, i) => x + u[i] * factor) : p;
  function nearest(plot, pos) {
    let error = Infinity, best = -1;
    plot.xyz.forEach((p, i) => {
      const d = dist(p, pos);
      if (d < error) { best = i; error = d; }
    });
    return best;
  }
  const motionBounds=new WeakMap();
  function bounds(series) {
    const lo = [Infinity,Infinity,Infinity], hi = [-Infinity,-Infinity,-Infinity];
    let maxMotion=0;
    for (const {plot} of series) {
      const motion=plot.displacement?.packed;
      if(motion){
        if(!motionBounds.has(motion)){
          let peak=0;
          for(let i=0;i<motion.length;i+=3)peak=Math.max(peak,Math.hypot(motion[i],motion[i+1],motion[i+2]));
          motionBounds.set(motion,peak);
        }
        maxMotion=Math.max(maxMotion,motionBounds.get(motion));
      }else if(plot.displacement)for(const u of plot.displacement)maxMotion=Math.max(maxMotion,norm(u));
      const packed=(plot.points||plot.xyz).packed;
      if(packed){
        for(let j=0;j<packed.length;j+=3)for(let i=0;i<3;i++){
          const n=packed[j+i];
          if(n<lo[i])lo[i]=n;
          if(n>hi[i])hi[i]=n;
        }
        continue;
      }
      for (const p of plot.points || plot.xyz) {
        for (let i = 0; i < 3; i++) {
          lo[i] = Math.min(p[i],lo[i]);
          hi[i] = Math.max(p[i],hi[i]);
        }
      }
    }
    return {lo,hi,maxMotion,center:lo.map((v,i)=>(v+hi[i])/2),radius:dist(lo,hi)/2 || 1};
  }
  function limits(series, symmetric = false) {
    let low = Infinity, high = -Infinity, vector = 0;
    for (const {plot} of series) {
      low = Math.min(low,plot.stats.min);
      high = Math.max(high,plot.stats.max);
      if (plot.stats.maxVector!=null) vector=Math.max(vector,plot.stats.maxVector);
      else if (plot.vectors) for (const v of plot.vectors) vector = Math.max(vector,norm(v));
    }
    if (symmetric || (low<0&&high>0)) {
      high = Math.max(Math.abs(low),Math.abs(high));
      low = -high;
    }
    return colourRange(low,high,vector,symmetric || (low<0&&high>0)?"diverging":"spectrum");
  }
  function colourRange(low,high,vector,palette){
    const colors=gradients[palette];
    const ramp = new Uint8ClampedArray(1024*3);
    for (let i = 0; i < 1024; i++) {
      const t = i * (colors.length - 1) / 1023;
      const u = Math.min(colors.length-2, Math.floor(t));
      for (let c=0;c<3;c++) ramp[3*i+c] = colors[u][c]+(colors[u+1][c]-colors[u][c])*(t-u);
    }
    const css = colors.map(c=>'rgb('+c.join(',')+')');
    const steps = low===high ? [css[(colors.length-1)/2], css[(colors.length-1)/2]] : css;
    return {low, high, vector, ramp, steps, palette};
  }

  // Place the face on the screen without mirroring its coordinates when
  // the user selects the other side of the same interface.
  function orient(camera, vector) {
    const length=norm(vector);
    if (!length) return;
    let [x,y,z]=vector.map(v=>v/length);
    if (z<0) {x=-x; y=-y; z=-z;}
    const k=Math.sqrt(2*(1+z));
    camera.orientation=[y/k,-x/k,0,k/2];
  }
  // Translation, zoom and projection scale do not set the camera clearance.
  // The displacement norm bounds motion along every possible viewing axis.
  function eyeDistance(box,deform=0){
    return 3.2*(Math.max(box.radius,box.eyeRadius||0)+Math.abs(deform)*(box.maxMotion||0));
  }
  function projection(box, camera, w, h, dpr, deform=0) {
    const m=camera.matrix();
    const scale=.43*Math.min(w,h)*camera.zoom/box.radius;
    const tx=w/2+camera.panOffset[0]*dpr, ty=h/2+camera.panOffset[1]*dpr;
    const perspective=camera.orthographic===false;
    const distance=eyeDistance(box,deform);
    function projectInto(x,y,z,out,i) {
      x-=box.center[0];y-=box.center[1];z-=box.center[2];
      let depth=m[2]*x+m[5]*y+m[8]*z;
      // A newly revealed outer housing can intersect the camera after
      // fitting a very small part. Keep projection finite at the eye plane.
      if(perspective&&depth===distance)depth=distance*(1-1e-8);
      const k=perspective?scale*distance/(distance-depth):scale;
      out[i]=tx+k*(m[0]*x+m[3]*y+m[6]*z);
      out[i+1]=ty-k*(m[1]*x+m[4]*y+m[7]*z);
      out[i+2]=depth;
      return out;
    }
    function project(p) {
      return projectInto(p[0],p[1],p[2],[],0);
    }
    function vector(p,k,at) {
      let dx=m[0]*p[0]+m[3]*p[1]+m[6]*p[2],dy=-(m[1]*p[0]+m[4]*p[1]+m[7]*p[2]);
      if(perspective&&at){
        // Direction from the local perspective derivative. Remove the
        // depth magnification so arrows still share one on-screen key.
        const dz=(m[2]*p[0]+m[5]*p[1]+m[8]*p[2])/(scale*distance);
        dx+=(at[0]-tx)*dz; dy+=(at[1]-ty)*dz;
      }
      return [k*dx,k*dy];
    }
    return {point:project,projectInto,vector,scale,m,perspective,distance,center:box.center,near:perspective?distance*.999:Infinity};
  }

  // A face crossing the eye can project outside its three vertex bounds.
  // Clip its extent in homogeneous coordinates, retaining the original
  // vertices for perspective interpolation and unmodified sample IDs.
  function nearBounds(proj,a,b,c){
    const {near,distance}=proj;
    if(a[2]<=near&&b[2]<=near&&c[2]<=near)return null;
    const points=[a,b,c];
    let left=Infinity,right=-Infinity,top=Infinity,bottom=-Infinity;
    function include(x,y){
      left=Math.min(left,x);right=Math.max(right,x);
      top=Math.min(top,y);bottom=Math.max(bottom,y);
    }
    for(let i=0;i<3;i++){
      const p=points[i],q=points[(i+1)%3];
      if(p[2]<=near)include(p[0],p[1]);
      if((p[2]<=near)===(q[2]<=near))continue;
      const t=(near-p[2])/(q[2]-p[2]);
      const u=(1-t)*(distance-p[2])/(distance-near),v=t*(distance-q[2])/(distance-near);
      include(u*p[0]+v*q[0],u*p[1]+v*q[1]);
    }
    return {left,right,top,bottom};
  }

  // Only translucent frames need multiple fragments. Process horizontal
  // bands so temporary depth lists never span the whole viewport. The
  // nearest-sample buffer remains independent of surface opacity.
  function translucent(w,h,ramp,pixels,opacity){
    const rows=Math.max(1,Math.min(h,Math.floor(131072/w)));
    const bands=Array.from({length:Math.ceil(h/rows)},()=>new Map());
    const head=new Int32Array(w*rows);
    let depth=new Float32Array(head.length),next=new Int32Array(head.length),color=new Uint16Array(head.length);
    let count,offset;
    function enqueue(draw,id,lo,hi){
      for(let b=Math.max(0,Math.floor(lo/rows));b<=Math.min(bands.length-1,Math.floor(hi/rows));b++){
        if(!bands[b].has(draw))bands[b].set(draw,[]);
        bands[b].get(draw).push(id);
      }
    }
    function insert(i,z,ci,edge){
      const pos=i-offset;
      let prev=-1,cur=head[pos];
      while(cur>=0&&depth[cur]>z){prev=cur;cur=next[cur];}
      // Shared triangle edges and coincident skins are one depth layer.
      if(cur>=0&&depth[cur]===z)return;
      if(count===depth.length){
        const grow=a=>{const result=new a.constructor(2*count);result.set(a);return result;};
        depth=grow(depth);next=grow(next);color=grow(color);
      }
      depth[count]=z;next[count]=cur;color[count]=ci+(edge?ramp.length:0);
      if(prev<0)head[pos]=count;else next[prev]=count;
      count++;
    }
    function finish(){
      for(const [b,bin] of bands.entries()){
        if(!bin.size)continue;
        const lo=b*rows,hi=Math.min(h,lo+rows);
        head.fill(-1);count=0;offset=lo*w;
        for(const [draw,ids] of bin)for(const id of ids)draw(id,lo,hi-1);
        bin.clear();
        for(let i=0;i<(hi-lo)*w;i++){
          if(head[i]<0)continue;
          let r=0,g=0,b=0,remaining=1;
          for(let j=head[i];j>=0;j=next[j]){
            const c=color[j]%ramp.length;
            const k=remaining*opacity*(color[j]>=ramp.length ? .65 : 1);
            r+=k*ramp[c];g+=k*ramp[c+1];b+=k*ramp[c+2];
            remaining*=1-opacity;
          }
          const idx=4*(offset+i),alpha=1-remaining;
          pixels[idx]=r/alpha;pixels[idx+1]=g/alpha;pixels[idx+2]=b/alpha;pixels[idx+3]=255*alpha;
        }
      }
    }
    return {enqueue,insert,finish};
  }
  // Sparse 32 × 32 tiles keep each part's own nearest sample, even where
  // another part occludes it. Store the interpolated value before mapping
  // to colour so changing the legend does not require projecting the mesh.
  // Opaque layers cannot represent a translucent stack. The latter always
  // uses the full per-fragment path above.
  const tileBytes=32*32*(8+4+4)+1024; // include an allowance for object overhead
  function layerCache(signature,budget) {
    // The LRU holds no plot references. Evicting decoded geometry can free it
    // even while the corresponding sparse pixels are still in this cache.
    const keys=new WeakMap(),entries=new Map(),minimum=new WeakMap();
    let bytes=0,generation=0;
    function reserve(size){
      if(size>budget)return false;
      while(bytes+size>budget){
        const oldest=entries.keys().next().value;
        const item=entries.get(oldest);
        // A zoomed assembly can exceed the budget. Keep this and the last
        // frame hot rather than cycling every visible part through the LRU.
        if(item.used>=generation-1)return false;
        bytes-=item.bytes;
        entries.delete(oldest);
      }
      return true;
    }
    function get(plot){
      const key=keys.get(plot),entry=entries.get(key);
      if(entry){entry.used=generation;entries.delete(key);entries.set(key,entry);}
      return entry;
    }
    function put(plot,entry){
      const key={};
      entry.used=generation;
      keys.set(plot,key);entries.set(key,entry);
      minimum.set(plot,entry.bytes);
      bytes+=entry.bytes;
    }
    return {signature,budget,get bytes(){return bytes;},get,reserve,put,minimum,begin(){generation++;}};
  }
  function captureLayer(cache,w,owners,plot){
    const cols=Math.ceil(w/32),tiles=new Map();
    const entry={tiles,owners,bytes:512+(owners?.byteLength||0)};
    if(!cache.reserve(cache.minimum.get(plot)||entry.bytes))return null;
    function write(i,z,value,sample,edge){
      const y=(i/w)|0,x=i-y*w,key=(y>>5)*cols+(x>>5);
      let tile=tiles.get(key);
      if(!tile){
        if(!cache.reserve(entry.bytes+tileBytes)){
          cache.minimum.set(plot,entry.bytes+tileBytes);
          return false;
        }
        tile={base:(y&~31)*w+(x&~31),depth:new Float32Array(1024).fill(-Infinity),
          samples:new Int32Array(1024),values:new Float64Array(1024)};
        tiles.set(key,tile);
        entry.bytes+=tileBytes;
      }
      const at=(y&31)*32+(x&31);
      if(z>tile.depth[at]){
        tile.depth[at]=z;
        tile.samples[at]=edge?~sample:sample;
        tile.values[at]=value;
      }
      return true;
    }
    return {entry,write};
  }
  function replayLayer(entry,w,depth,encode,piece){
    for(const tile of entry.tiles.values()){
      for(let y=0;y<32;y++){
        const start=tile.base+y*w;
        for(let x=0;x<32;x++){
          const at=y*32+x,i=start+x,z=tile.depth[at];
          if(z>depth[i]){
            const s=tile.samples[at];
            encode(i,z,tile.values[at],piece,s<0?~s:s,s<0);
          }
        }
      }
    }
  }
  // Most scalar views only need the per-pixel hit buffer. Build per-part
  // sample sets on demand for vector arrows, extrema or a pinned probe.
  function indexVisibility(frames,layer,hit){
    let sets;
    for(const [piece,frame] of frames.entries())Object.defineProperty(frame,"visible",{get(){
      if(!sets){
        sets=frames.map(()=>new Set());
        for(let i=0;i<hit.length;i++)if(layer[i]>=0)sets[layer[i]].add(hit[i]);
      }
      return sets[piece];
    }});
  }
  // Keep cached sample projections independent of the raster closure so
  // its depth lists and temporary vertex arrays can be released immediately.
  function sampleProjector(plot,owners,proj,deform){
    return i=>{
      const p=proj.point(owners?.[i]>=0?lift(plot.xyz[i],plot.displacement[owners[i]],deform):plot.xyz[i]);
      return p[2]>proj.near?[-Infinity,-Infinity,p[2]]:p;
    };
  }
  function raster(parts, box, camera, w, h, dpr, range, cfg, cache=null) {
    const proj=projection(box,camera,w,h,dpr,cfg.deform);
    // The slice context uses only the exterior depth buffer. Do not
    // sample it or let it modify the displayed field's hit information.
    const {depthOnly}=cfg;
    const pixels=depthOnly?null:new Uint8ClampedArray(w*h*4);
    const depth=new Float32Array(w*h).fill(-Infinity);
    const hit=depthOnly?null:new Int32Array(w*h).fill(-1);
    const layer=depthOnly?null:new Int32Array(w*h).fill(-1);
    const {low,high,ramp}=range;
    const factor=high===low ? 0 : 1023/(high-low);
    const opacity=Number.isFinite(cfg.opacity)?Math.max(0,Math.min(1,cfg.opacity)):1;
    const blend=!depthOnly&&opacity>0&&opacity<1?translucent(w,h,ramp,pixels,opacity):null;
    if(blend||depthOnly)cache=null;
    cache?.begin();
    let capture=null;
    const encode=(i,z,value,part,sample,edge)=>{
      z=Math.fround(z);
      // Overflow drops this recording only, never the visible result.
      if(capture&&!capture.write(i,z,value,sample,edge))capture=null;
      if(z>depth[i]){depth[i]=z;hit[i]=sample;layer[i]=part;}
      else if(!blend)return;
      if(!opacity)return;
      const ci = 3*(factor ? Math.max(0,Math.min(1023,Math.round((value-low)*factor))) : 511);
      if(blend){blend.insert(i,z,ci,edge);return;}
      const light = edge ? .65 : 1;
      const di=4*i;
      pixels[di]=ramp[ci]*light;
      pixels[di+1]=ramp[ci+1]*light;
      pixels[di+2]=ramp[ci+2]*light;
      pixels[di+3]=255;
    };
    const frames=parts.map(({plot},piece)=>{
      const cached=cache?.get(plot);
      if(cached){
        replayLayer(cached,w,depth,encode,piece);
        return {point:sampleProjector(plot,cached.owners,proj,cfg.deform)};
      }
      const {displacement}=plot;
      const values=depthOnly?null:plot.values,samples=depthOnly?null:plot.samples;
      const triangles=plot.triangles||[];
      const points=plot.points||plot.xyz;
      // A volume mesh may have many more interior vertices than skin vertices.
      // Project only points that are referenced by display triangles.
      const sparse=triangles.length*2 < points.length;
      const seen=sparse?new Uint8Array(points.length):null;
      const vertices=new Float64Array(triangles.length?points.length*3:0);
      // Read packed rows by offset. Creating typed subarrays per corner
      // otherwise allocates millions of short-lived objects per orbit.
      const xyz=points.packed,delta=cfg.deform&&displacement?.packed;
      const faces=triangles.packed,indices=samples?.packed;
      function projectVertex(i){
        const j=3*i;
        if(xyz&&(!cfg.deform||!displacement||delta)){
          let x=xyz[j],y=xyz[j+1],z=xyz[j+2];
          if(delta){
            x+=delta[j]*cfg.deform;y+=delta[j+1]*cfg.deform;z+=delta[j+2]*cfg.deform;
          }
          proj.projectInto(x,y,z,vertices,j);
        }else vertices.set(proj.point(lift(points[i],displacement?.[i],cfg.deform)),j);
        if(seen)seen[i]=1;
      }
      if(!sparse)for(let i=0,n=points.length;i<n;i++)projectVertex(i);
      function clip(a,b,c){
        if(!proj.perspective||Math.max(vertices[a+2],vertices[b+2],vertices[c+2])<=proj.near)return null;
        return nearBounds(proj,vertices.subarray(a,a+3),vertices.subarray(b,b+3),vertices.subarray(c,c+3));
      }
      const owners=!depthOnly&&plot.location==="node"&&cfg.deform&&displacement?new Int32Array(values.length).fill(-1):null;
      if(cache)capture=captureLayer(cache,w,owners,plot);
      // During navigation test only pixels whose centres fall inside the
      // face bounds. Keep the original conservative bounds for final probes.
      const tight=cfg.dragging&&!blend;
      function triangle(f,lo,hi) {
        const offset=f*3,tri=faces||triangles[f],t=faces?offset:0;
        const ai=tri[t],bi=tri[t+1],ci=tri[t+2];
        if(seen){
          if(!seen[ai])projectVertex(ai);
          if(!seen[bi])projectVertex(bi);
          if(!seen[ci])projectVertex(ci);
        }
        const a=ai*3,b=bi*3,c=ci*3;
        const ax=vertices[a],ay=vertices[a+1],az=vertices[a+2];
        const bx=vertices[b],by=vertices[b+1],bz=vertices[b+2];
        const cx=vertices[c],cy=vertices[c+1],cz=vertices[c+2];
        const det=(by-cy)*(ax-cx)+(cx-bx)*(ay-cy);
        if (Math.abs(det)<1e-10) return;
        const clipped=clip(a,b,c);
        const left=clipped?clipped.left:Math.min(ax,bx,cx);
        const right=clipped?clipped.right:Math.max(ax,bx,cx);
        const x0=Math.max(0,tight&&!clipped?Math.ceil(left-.500001):Math.floor(left));
        const x1=Math.min(w-1,tight&&!clipped?Math.floor(right-.499999):Math.ceil(right));
        const top=clipped?clipped.top:Math.min(ay,by,cy);
        const bottom=clipped?clipped.bottom:Math.max(ay,by,cy);
        const y0=Math.max(lo,tight&&!clipped?Math.ceil(top-.500001):Math.floor(top));
        const y1=Math.min(hi,tight&&!clipped?Math.floor(bottom-.499999):Math.ceil(bottom));
        if (x0>x1 || y0>y1) return;
        const pa=1/(proj.distance-az),pb=1/(proj.distance-bz),pc=1/(proj.distance-cz);
        const du=(by-cy)/det, dv=(cy-ay)/det, eu=(cx-bx)/det, ev=(ax-cx)/det;
        const ew=cfg.edges ? Math.min(.12, .45*dpr/Math.sqrt(Math.abs(det))) : 0;
        const ids=indices||samples?.[f],j=indices?offset:0;
        const ia=ids?ids[j]:ai,ib=ids?ids[j+1]:bi,ic=ids?ids[j+2]:ci;
        const va=values?.[ia],vb=values?.[ib],vc=values?.[ic];
        if(owners){owners[ia]=ai;owners[ib]=bi;owners[ic]=ci;}
        for(let y=y0;y<=y1;y++) {
          let u=du*(x0+.5-cx)+eu*(y+.5-cy),v=dv*(x0+.5-cx)+ev*(y+.5-cy);
          for(let x=x0;x<=x1;x++,u+=du,v+=dv) {
            const z=1-u-v;
            if(!clipped&&(u< -1e-8 || v< -1e-8 || z< -1e-8))continue;
            const i=y*w+x;
            // Screen barycentrics are affine only in the orthographic case.
            let l=u,m=v,n=z;
            if(proj.perspective){
              const inv=1/(u*pa+v*pb+z*pc);
              l=u*pa*inv;m=v*pb*inv;n=z*pc*inv;
              if(clipped&&(!Number.isFinite(inv)||inv<proj.distance-proj.near||Math.min(l,m,n)<-1e-8))continue;
            }
            const depthValue=l*az+m*bz+n*cz;
            if(depthOnly){
              if(depthValue>depth[i])depth[i]=depthValue;
              continue;
            }
            const sample=l>=m && l>=n ? ia : m>=n ? ib : ic;
            encode(i,depthValue,l*va+m*vb+n*vc,piece,sample,ew>0 && (clipped?Math.min(l,m,n):Math.min(u,v,z))<ew);
          }
        }
      }
      for(let f=0,n=triangles.length;f<n;f++){
        if(!blend){triangle(f,0,h-1);continue;}
        const tri=triangles[f],a=3*tri[0],b=3*tri[1],c=3*tri[2];
        if(seen)for(const id of tri)if(!seen[id])projectVertex(id);
        const clipped=clip(a,b,c);
        blend.enqueue(triangle,f,clipped?clipped.top:Math.min(vertices[a+1],vertices[b+1],vertices[c+1]),clipped?clipped.bottom:Math.max(vertices[a+1],vertices[b+1],vertices[c+1]));
      }
      if(depthOnly)return;
      const point=sampleProjector(plot,owners,proj,cfg.deform);
      if (!triangles.length) {
        function dot(i,lo,hi){
          const [x,y,z]=point(i);
          for(let yy=Math.max(lo,Math.floor(y-dpr));yy<=Math.min(hi,y+dpr);yy++)
            for(let xx=Math.max(0,Math.floor(x-dpr));xx<=Math.min(w-1,x+dpr);xx++)
              encode(yy*w+xx,z,values[i],piece,i,false);
        }
        plot.xyz.forEach((_,i)=>{
          if(!blend){dot(i,0,h-1);return;}
          const y=point(i)[1];
          blend.enqueue(dot,i,y-dpr,y+dpr);
        });
      }
      if(capture){cache.put(plot,capture.entry);capture=null;}
      return {point};
    });
    if(depthOnly)return depth;
    blend?.finish();
    indexVisibility(frames,layer,hit);
    return {pixels,hit,layer,w,h,dpr,proj,frames};
  }

  function probe(frame,x,y) {
    const {w,h,layer,hit,dpr}=frame;
    const col=Math.floor(dpr*x), row=Math.floor(dpr*y);
    if(col<0 || row<0 || col>=w || row>=h) return null;
    const pos=w*row+col;
    return layer[pos]<0 ? null : {piece:layer[pos],index:hit[pos]};
  }
  function arrows(series, frame, range, k, density, slice=null) {
    const project=slice&&slice.mode!=="preview"?AnalyzerSlicePlot.projector(frame.proj,slice,k):null;
    const result=[],occupied=new Map();
    const spacing=frame.dpr*(density==="sparse"?48:30);
    for(let piece=0;piece<series.length;piece++) {
      const {plot}=series[piece];
      if (!plot.vectors) continue;
      const {point,visible}=frame.frames[piece];
      const candidates=[];
      visible.forEach(i=>{
        const v=plot.vectors[i];
        const at=point(i),[x,y]=at;
        let vector=project?project(v,at):frame.proj.vector(v,k,at);
        if(plot.vectorUnit==="W/m²"&&(!project||slice.vectorMode==="full")){
          // Project direction only. A tilted flux has the same calibrated
          // length as a horizontal one of equal magnitude.
          const mag=k*norm(v),span=Math.hypot(vector[0],vector[1]);
          if(span<mag*1e-6){
            const m=frame.proj.m;
            vector=[mag,0,Math.sign(m[2]*v[0]+m[5]*v[1]+m[8]*v[2])];
          }else if(span>0&&vector.length===2)vector=vector.map(x=>x*mag/span);
        }
        if(Math.hypot(vector[0],vector[1])<1e-7 || x<0 || x>frame.w || y<0 || y>frame.h) return;
        candidates.push([x,y,...vector]);
      });
      if(density==="all"){ for(const arrow of candidates)result.push(arrow); continue; }
      // Keep a peak first, then sample by screen distance, never by value.
      let peak=0;
      for(let i=1;i<candidates.length;i++) {
        const p=candidates[i],q=candidates[peak];
        if (p[2]**2+p[3]**2>q[2]**2+q[3]**2) peak=i;
      }
      if(candidates.length) [candidates[0],candidates[peak]]=[candidates[peak],candidates[0]];
      for(const arrow of candidates) {
        const i=Math.floor(arrow[0]/spacing), j=Math.floor(arrow[1]/spacing);
        let overlap=false;
        for(let a=i-1;a<=i+1&&!overlap;a++) for(let b=j-1;b<=j+1;b++) {
          const other=occupied.get(a+','+b);
          if(other&&Math.hypot(other[0]-arrow[0],other[1]-arrow[1])<spacing){overlap=true;break;}
        }
        if(!overlap) {result.push(arrow); occupied.set(i+','+j,arrow);}
      }
    }
    return result;
  }
  function nice(scale) {
    const exponent=10**Math.floor(Math.log10(scale));
    return [5,2,1].find(v=>v*exponent<=scale)*exponent;
  }
  function drawArrow(ctx,x,y,dx,dy) {
    const length=Math.hypot(dx,dy);
    if(length<1e-7)return;
    const ux=dx/length,uy=dy/length, tip=Math.min(5.5,length*.46);
    const nx=uy*tip*.57, ny=-ux*tip*.57;
    ctx.beginPath();
    ctx.moveTo(x,y);
    ctx.lineTo(x+dx-ux*tip*.65,y+dy-uy*tip*.65);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x+dx,y+dy);
    ctx.lineTo(x+dx-ux*tip+nx,y+dy-uy*tip+ny);
    ctx.lineTo(x+dx-ux*tip-nx,y+dy-uy*tip-ny);
    ctx.closePath();ctx.fill();
  }
  function annotation(ctx,x,y,label,color,maxWidth=1e6,halo="rgba(255,255,255,.94)"){
    ctx.save();
    ctx.fillStyle=color;ctx.strokeStyle=halo;ctx.lineWidth=3;ctx.lineJoin="round";
    ctx.font="600 11px ui-monospace,monospace";
    ctx.strokeText(label,x,y,maxWidth);ctx.fillText(label,x,y,maxWidth);
    ctx.restore();
  }
  // A and B share one range. The much smaller change vector has its own calibrated key.
  function arrowFactor(range,options) {
    return options.arrows && range.vector>0 ? options.vectorScale/range.vector*options.multiplier : 0;
  }
  function markers(ctx,view,frame,options) {
    const {series}=view;
    const {w,h,dpr,proj}=frame;
    const width=w/dpr,height=h/dpr;
    const caption=(x,y,text)=>annotation(ctx,x,y,text,options.ink,Math.max(1,width-24),options.surface);
    ctx.save();ctx.scale(dpr,dpr);
    ctx.strokeStyle=ctx.fillStyle=options.ink;
    ctx.lineWidth=1.1;
    const origin=[31,height-30];
    for (let i=0;i<3;i++) {
      const dx=proj.m[i*3]*18, dy=-proj.m[i*3+1]*18;
      if(Math.hypot(dx,dy)<4)continue;
      ctx.strokeStyle=ctx.fillStyle=options.ink;
      drawArrow(ctx,...origin,dx,dy);
      caption(origin[0]+dx*1.25-3,origin[1]+dy*1.25+3,"XYZ"[i]);
    }
    const span=nice(Math.min(65,width*.22)*dpr/proj.scale);
    const px=span*proj.scale/dpr;
    ctx.beginPath();ctx.moveTo(width-12-px,height-13);ctx.lineTo(width-12,height-13);ctx.stroke();
    ctx.textAlign="right";caption(width-12,height-19,Number(span.toPrecision(3))+" mm"+(proj.perspective?" at centre":""));
    if(frame.navigationOnly){ctx.restore();return;}
    const slice=options.slice?.mode==="preview"?null:options.slice;
    // A normal marker's diameter has its own calibrated scale, keeping
    // nearby samples readable with the same density controls as arrows.
    const normal=!options.tensor&&slice?.vectorMode==="normal";
    const k=arrowFactor(view.range,options)*(normal ? .35 : 1);
    if(options.tensor&&options.arrows){
      if(k>0)AnalyzerOverlay.draw(ctx,view,frame,options,k,caption);
      else caption(width-12,18,"Zero or repeated principal stress");
    }else if(options.arrows&&!k&&options.overlay&&options.overlay!=="native"){
      caption(width-12,18,options.overlayLabel+" · zero");
    }else if(k>0) {
      // The frame fixes geometry, camera, visibility and the ordered plots.
      const keyParts=[k,dpr,options.density,slice?.mode,slice?.offset,slice?.vectorMode,...(slice?.normal||[])].join(",");
      const data=frame.glyphs?.key===keyParts?frame.glyphs.data:
        arrows(series,frame,view.range,k*dpr,options.density,slice);
      if(options.density!=="all")frame.glyphs={key:keyParts,data};
      ctx.fillStyle=ctx.strokeStyle="#142434";ctx.lineWidth=1.25;
      for (const arrow of data) {
        const [x,y,dx,dy]=arrow.map(v=>v/dpr);
        const at=4*(Math.min(h-1,Math.floor(y*dpr))*w+Math.min(w-1,Math.floor(x*dpr)));
        const rgb=frame.pixels;
        const auto=rgb[at+3]<150?options.ink:.299*rgb[at]+.587*rgb[at+1]+.114*rgb[at+2]<121 ? "#ffffff" : "#122132";
        const col=({white:"#fff",dark:"#122132",blue:"#194985"})[options.overlayColour]||auto;
        ctx.fillStyle=ctx.strokeStyle=col;
        if(arrow.length===5)AnalyzerSlicePlot.symbol(ctx,x,y,dx,arrow[4]);
        else drawArrow(ctx,x,y,dx,dy);
      }
      const key=nice((normal?16:42)/k);
      ctx.fillStyle=ctx.strokeStyle=options.ink;
      if(normal){
        AnalyzerSlicePlot.symbol(ctx,width-12-key*k/2,12,key*k,1);
        caption(width-38,16,"⊙ Toward · ⊗ Away");
      }else drawArrow(ctx,width-12-key*k,12,key*k,0);
      const label=slice?(normal?"Normal":slice.vectorMode==="plane"?"In-plane":"3D")+" · ":"";
      const plot=series[0].plot,unit=plot.vectorUnit||plot.unit;
      const name=unit==="W/m²"?(view.role==="delta"?"Δq · ":"q · "):(view.role==="delta"?"Δ ":"");
      const quantity=options.overlay&&options.overlay!=="native"&&options.overlay!=="flux"?options.overlayLabel.split(" · ")[0]+" · ":"";
      caption(width-12,normal?33:28,label+name+quantity+Number(key.toPrecision(4))+" "+unit);
    }
    function mark(x,y,label,color){
      if(!(x>=0&&y>=0&&x<=width&&y<=height))return;
      ctx.lineWidth=3;ctx.strokeStyle="#fff";ctx.beginPath();ctx.arc(x,y,5,0,Math.PI*2);ctx.stroke();
      ctx.lineWidth=1.5;ctx.strokeStyle=color;ctx.stroke();
      ctx.font="600 11px ui-monospace,monospace";
      const size=ctx.measureText(label).width;
      const left=x+size+12>width?x-size-8:x+8;
      const start=Math.max(4,Math.min(width-size-4,left));
      const top=start<x+6&&start+size>x-6?(y>24?y-10:y+20):y+4;
      ctx.textAlign="left";
      const baseline=Math.min(height-6,Math.max(14,top));
      if(label.startsWith("#")&&ctx.roundRect){
        ctx.fillStyle="rgba(255,255,255,.95)";
        ctx.beginPath();ctx.roundRect(start-4,baseline-13,Math.min(width,size+8),18,4);ctx.fill();
      }
      annotation(ctx,start,baseline,label,color,Math.max(1,width-8));
    }
    for(const [i,{plot,region}] of series.entries()){
      const f=frame.frames[i];
      if(options.extrema) for(const [label,key] of [["Min","min"],["Max","max"]]){
        const index=plot.skin?plot.ids.indexOf(plot.stats[key+"Id"]):plot.values.indexOf(plot.stats[key]);
        if(index<0&&plot.skin){
          const [x,y,z]=proj.point(plot.stats[key+"XYZ"]);
          if(z<=proj.near)mark(x/dpr,y/dpr,label+"*","#9c2457");
        }
        if(index!==-1){
          const [x,y]=f.point(index);
          mark(x/dpr,y/dpr,label+(f.visible.has(index)?"":"*"),"#9c2457");
        }
      }
      const pin=options.pin;
      if(pin && pin.region===region.id && (pin.linked||pin.role===view.role)) {
        const index=pin.index;
        if(index===-1&&pin.detail){
          const row=pin.detail[view.role],[x,y,z]=proj.point(row.xyz[0]);
          if(z<=proj.near)mark(x/dpr,y/dpr,"#"+row.ids[0]+" · "+AnalyzerData.num(row.values[0])+" "+plot.unit,"#172636");
        }
        if (index>=0&&index<plot.xyz.length) {
          let [x,y]=f.point(index);
          // A cell centroid can project onto another part or outside its
          // deformed face. Keep the pin on its own visible surface.
          if(plot.location!=="node"&&f.visible.has(index)){
            const hit=probe(frame,x/dpr,y/dpr);
            if(hit?.piece!==i||hit.index!==index){
              let best=Infinity;
              const cx=x,cy=y;
              for(let p=0;p<frame.hit.length;p++)if(frame.hit[p]===index&&frame.layer[p]===i){
                const px=p%w+.5,py=Math.floor(p/w)+.5,d=(px-cx)**2+(py-cy)**2;
                if(d<best){best=d;x=px;y=py;}
              }
            }
          }
          const label="#"+plot.ids[index]+" · "+AnalyzerData.num(plot.values[index])+" "+plot.unit+
            (plot.vectorUnit==="W/m²"&&options.arrows?" · "+AnalyzerData.num(norm(plot.vectors[index]))+" W/m²":"");
          mark(x/dpr,y/dpr,label,"#172636");
        }
      }
    }
    ctx.restore();
  }
  // Trace only the visible silhouette. Contours are an overlay like probe
  // labels, never baked into the field pixels, cached depths or hit indices.
  function outline(ctx,frame,piece,options){
    const {w,h,dpr,layer}=frame;
    ctx.save();
    ctx.lineCap="round";
    let edges=0;
    function stroke(){
      ctx.lineWidth=3*dpr;ctx.strokeStyle=options.surface;ctx.stroke();
      ctx.lineWidth=1.4*dpr;ctx.strokeStyle=options.ink;ctx.stroke();
      edges=0;ctx.beginPath();
    }
    ctx.beginPath();
    for(let y=0;y<h;y++)for(let x=0,i=y*w;x<w;x++,i++){
      if(layer[i]!==piece)continue;
      if(x&&layer[i-1]!==piece){ctx.moveTo(x,y);ctx.lineTo(x,y+1);edges++;}
      if(x+1<w&&layer[i+1]!==piece){ctx.moveTo(x+1,y);ctx.lineTo(x+1,y+1);edges++;}
      if(y&&layer[i-w]!==piece){ctx.moveTo(x,y);ctx.lineTo(x+1,y);edges++;}
      if(y+1<h&&layer[i+w]!==piece){ctx.moveTo(x,y+1);ctx.lineTo(x+1,y+1);edges++;}
      if(edges>=8192)stroke();
    }
    if(edges)stroke();
    ctx.restore();
  }
  // The two comparison layouts have different pixel dimensions. Keep exact
  // colour, hit and layer buffers only for the active one-body comparison.
  const comparisons=new Map();
  function clearFrames(){comparisons.clear();}
  function cacheFrame(plot,frame){
    const bytes=frame.pixels.byteLength+frame.hit.byteLength+frame.layer.byteLength;
    if(bytes>64<<20)return;
    comparisons.set(frame,{plot,bytes});
    let total=0;
    for(const entry of comparisons.values())total+=entry.bytes;
    for(const [key,entry] of comparisons){
      if(total<=(64<<20)&&comparisons.size<=6)break;
      comparisons.delete(key);total-=entry.bytes;
    }
  }
  function draw(view, camera, options) {
    const canvas=view.canvas, ctx=canvas.getContext("2d");
    const dpr=Math.min(options.dragging?1:2,window.devicePixelRatio||1);
    const w=Math.round(canvas.clientWidth*dpr), h=Math.round(canvas.clientHeight*dpr);
    if(w<1 || h<1) return;
    if(canvas.width!==w)canvas.width=w;
    if(canvas.height!==h)canvas.height=h;
    const {box,range,series}=view;
    if(options.dragging&&options.accelerator){
      const proj=projection(box,camera,w,h,dpr,options.deform);
      if(options.accelerator.draw(ctx,view,camera,proj,w,h,dpr)){
        // This transient frame never enters picking, layer replay or export.
        delete view.layers;delete view.backdrop;
        view.frame={w,h,dpr,proj,moving:true,navigationOnly:true};
        markers(ctx,view,view.frame,options);
        return;
      }
    }
    const budget=Number.isFinite(options.layerBudget)?options.layerBudget:32<<20;
    const cacheable=!options.dragging&&!(options.opacity>0&&options.opacity<1)&&budget>=tileBytes;
    const projectionKey=[w,h,dpr,...camera.orientation,...camera.panOffset,camera.zoom,camera.orthographic,
      ...box.center,box.radius,camera.orthographic?0:eyeDistance(box,options.deform),options.edges,options.deform].join(",");
    if(view.layers&&(view.layers.signature!==projectionKey||view.layers.budget!==budget))delete view.layers;
    if(cacheable&&!view.layers)view.layers=layerCache(projectionKey,budget);
    const signature=[projectionKey,options.opacity,range.low,range.high,...range.steps,cacheable,!!options.dragging].join(",");
    // Wrappers and the region order may change while decoded plots remain
    // identical. Only the same ordered plots share the final picking buffer.
    const reusable=cacheable&&series.length===1&&series[0].plot.skin&&series[0].pair?.delta&&!options.slice;
    if(reusable&&view.frame?.signature!==signature){
      for(const [frame,{plot}] of comparisons)if(plot===series[0].plot&&frame.signature===signature){
        comparisons.delete(frame);
        cacheFrame(plot,frame);
        view.frame=frame;
        break;
      }
    }
    const previous=view.frame?.plots;
    if(view.frame?.signature!==signature||previous?.length!==series.length||series.some((s,i)=>s.plot!==previous[i])){
      view.frame=raster(series,box,camera,w,h,dpr,range,options,cacheable?view.layers:null);
      view.frame.signature=signature;
      view.frame.moving=!!options.dragging;
      view.frame.plots=series.map(s=>s.plot);
      if(reusable)cacheFrame(series[0].plot,view.frame);
    }
    let pixels=view.frame.pixels;
    if(options.slice?.mode==="context"){
      const alpha=Math.max(0,Math.min(1,options.slice.opacity??.15));
      pixels=AnalyzerSlicePlot.background(view,projectionKey,alpha,()=>
        raster(view.context,box,camera,w,h,dpr,range,{depthOnly:true,deform:options.deform}));
    }else delete view.backdrop;
    ctx.putImageData(new ImageData(pixels,w,h),0,0);
    // Keep the full depth-tested surface while moving. Rebuild annotations
    // only for the settled camera, including pointer cancellation.
    if(options.dragging)options={...options,arrows:options.keepArrows&&options.arrows,extrema:false,pin:null,highlight:null};
    if(options.highlight!=null&&options.opacity!==0){
      const piece=series.findIndex(s=>s.region.id===options.highlight);
      if(piece>=0)outline(ctx,view.frame,piece,options);
    }
    markers(ctx,view,view.frame,options);
    if(options.slice?.preview)AnalyzerSlicePlot.preview(ctx,view,options,annotation);
  }
  const orientSlice=(camera,normal,flip=false)=>AnalyzerSlicePlot.orient(camera,normal,flip);
  return {draw,clearFrames,raster,probe,orient,orientSlice,limits,colourRange,nearest,projection,eyeDistance,bounds,arrows,arrowFactor,dot,norm,dist};
})();
