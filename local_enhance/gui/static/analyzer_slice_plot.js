/* Overlays for an exact, already-sampled slice. The body silhouette and
   moving plane are visual guides only. Neither enters field/probe buffers. */
"use strict";
const AnalyzerSlicePlot=(()=>{
  const dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
  const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];

  // Point the eye along the physical normal and keep Z up on vertical
  // cuts. Flip about the screen's vertical axis, even for the -Z pole.
  function orient(camera,normal,flip=false){
    const length=Math.hypot(...normal);
    if(!Number.isFinite(length)||!length)return;
    const sign=normal[2]<0?-1:1;
    const [x,y,z]=normal.map(v=>sign*v/length);
    const k=Math.sqrt(2*(1+z));
    let q=camera.orientation=[y/k,-x/k,0,k/2];
    if(z<.96){
      const m=camera.matrix(),angle=Math.atan2(m[6],m[7])/2;
      const c=Math.cos(angle),s=Math.sin(angle);
      q=[c*q[0]-s*q[1],s*q[0]+c*q[1],s*q[3],c*q[3]];
    }
    camera.orientation=(sign<0)!==flip?[q[2],q[3],-q[0],-q[1]]:q;
  }

  // Decompose vectors in model coordinates before applying the projection.
  // A dot is toward the viewer. The side of a plane in perspective depends
  // on the actual eye position, not just the camera's optical axis.
  function projector(proj,slice,k){
    const n=slice.normal, m=proj.m, axis=[m[2],m[5],m[8]];
    const side=proj.perspective
      ?dot(n,proj.center)-slice.offset+proj.distance*dot(n,axis)
      :dot(n,axis);
    return (v,at)=>{
      const vn=dot(n,v);
      if(slice.vectorMode==="normal"){
        return [k*Math.abs(vn),0,Math.sign(side*vn)];
      }
      if(slice.vectorMode==="plane"){
        return proj.vector([v[0]-vn*n[0],v[1]-vn*n[1],v[2]-vn*n[2]],k,at);
      }
      const arrow=proj.vector(v,k,at);
      // An exactly end-on vector has no projected shaft. Retain its sign
      // and length with the same diameter convention as the normal view.
      if(Math.hypot(...arrow)<1e-7)return [k*Math.hypot(...v),0,Math.sign(dot(axis,v))];
      return arrow;
    };
  }
  function symbol(ctx,x,y,diameter,side){
    const r=diameter/2;
    if(!(r>0)||!side)return;
    ctx.save();
    ctx.lineWidth=Math.min(ctx.lineWidth,r*.45);
    ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);ctx.stroke();
    ctx.beginPath();
    if(side>0){
      ctx.arc(x,y,r*.32,0,2*Math.PI);ctx.fill();
    }else{
      const d=r*.44;
      ctx.moveTo(x-d,y-d);ctx.lineTo(x+d,y+d);
      ctx.moveTo(x+d,y-d);ctx.lineTo(x-d,y+d);ctx.stroke();
    }
    ctx.restore();
  }

  // Intersect the original volume bounds with a moving plane. This is a
  // constant-cost preview, including when the plane coincides with a face.
  function polygon({lo,hi},plane){
    const n=plane.slice(0,3),offset=plane[3],points=[];
    const corners=Array.from({length:8},(_,mask)=>lo.map((x,i)=>mask&(1<<i)?hi[i]:x));
    const epsilon=32*Number.EPSILON*Math.max(1,Math.abs(offset),...lo.map(Math.abs),...hi.map(Math.abs));
    const d=corners.map(p=>dot(n,p)-offset).map(x=>Math.abs(x)<epsilon?0:x);
    for(const [i,p] of corners.entries()){
      if(!d[i])points.push(p);
      for(const bit of [1,2,4]){
        const j=i|bit;
        if(d[i]*d[j]>=0)continue;
        const t=d[i]/(d[i]-d[j]);
        points.push(p.map((x,a)=>x+t*(corners[j][a]-x)));
      }
    }
    if(points.length<3)return points;
    const center=points.reduce((a,p)=>a.map((x,i)=>x+p[i]/points.length),[0,0,0]);
    const u=cross(n,Math.abs(n[0])<.9?[1,0,0]:[0,1,0]),v=cross(n,u);
    function angle(p){
      const r=p.map((x,i)=>x-center[i]);
      return Math.atan2(dot(v,r),dot(u,r));
    }
    return points.sort((a,b)=>angle(a)-angle(b));
  }
  function preview(ctx,view,options,annotation){
    const {slice,ink,surface}=options;
    const {proj,w,h,dpr}=view.frame;
    const plane=slice.preview, box=slice.box||view.box;
    const points=polygon(box,plane).map(proj.point);
    ctx.save();
    ctx.scale(dpr,dpr);
    ctx.lineWidth=1.5;
    if(points.length>=2&&points.every(p=>p[2]<=proj.near)){
      ctx.beginPath();
      for(const [i,p] of points.entries())ctx[i?"lineTo":"moveTo"](p[0]/dpr,p[1]/dpr);
      ctx.closePath();
      ctx.fillStyle=ink;ctx.globalAlpha=.12;ctx.fill();
      ctx.globalAlpha=.95;ctx.strokeStyle=surface;ctx.lineWidth=3;ctx.stroke();
      ctx.setLineDash([6,4]);ctx.strokeStyle=ink;ctx.lineWidth=1.5;ctx.stroke();
      ctx.setLineDash([]);
    }
    // The outline can remain stationary in orthographic 2D. A compact
    // position bar makes it explicit that the displayed field is pending.
    const n=plane.slice(0,3),axis=n.findIndex(x=>Math.abs(x)===1);
    const label=axis<0?"d":"XYZ"[axis];
    const offset=axis<0?plane[3]:plane[3]*n[axis];
    const lo=dot(n,n.map((x,i)=>x<0?box.hi[i]:box.lo[i]));
    const hi=dot(n,n.map((x,i)=>x<0?box.lo[i]:box.hi[i]));
    const span=Math.min(144,Math.max(1,w/dpr-24)),at=Math.max(0,Math.min(1,(plane[3]-lo)/(hi-lo||1)));
    ctx.textAlign="left";
    const y=Math.max(18,h/dpr-74);
    annotation(ctx,12,y,"Preview · "+label+" "+Number(offset.toPrecision(7))+" mm",ink,span,surface);
    ctx.strokeStyle=surface;ctx.lineWidth=4;
    ctx.beginPath();ctx.moveTo(12,y+9);ctx.lineTo(12+span,y+9);ctx.stroke();
    ctx.strokeStyle=ink;ctx.lineWidth=1;ctx.stroke();
    ctx.beginPath();ctx.arc(12+at*span,y+9,3,0,2*Math.PI);ctx.fillStyle=ink;ctx.fill();
    ctx.restore();
  }

  // Depth gradients provide neutral lighting without reading the original
  // field values. One byte per pixel survives camera motion until invalidated.
  function silhouette(frame,depth){
    const {w,proj}=frame,mask=new Uint8Array(depth.length);
    for(let i=0;i<depth.length;i++){
      const z=depth[i];
      if(!Number.isFinite(z))continue;
      const right=depth[i+1],below=depth[i+w];
      if((i+1)%w===0||!Number.isFinite(right)||!Number.isFinite(below)){mask[i]=38;continue;}
      const x=(right-z)*proj.scale,y=(below-z)*proj.scale;
      const light=(.43*x+.53*y+.73)/Math.hypot(x,y,1);
      mask[i]=Math.round(92+55*light);
    }
    return mask;
  }
  function background(view,key,opacity,depth){
    const {frame,context}=view;
    const {pixels}=frame;
    if(!context?.length){delete view.backdrop;return pixels;}
    let layer=view.backdrop;
    if(!layer||key!==layer.key||context.length!==layer.count||
       context.some(({plot},i)=>layer.indices.get(plot)!==i)){
      if(!opacity){delete view.backdrop;return pixels;}
      layer=view.backdrop={key,count:context.length,indices:new WeakMap(context.map(({plot},i)=>[plot,i])),
        mask:silhouette(frame,depth())};
    }
    if(!opacity)return pixels;
    if(layer.source===pixels&&layer.opacity===opacity)return layer.composed;
    const result=pixels.slice();
    for(let i=0;i<layer.mask.length;i++){
      const v=layer.mask[i],j=i*4;
      if(!v||pixels[j+3]===255)continue;
      const front=pixels[j+3]/255,back=(1-front)*opacity,alpha=front+back;
      result[j]=(front*pixels[j]+back*v)/alpha;
      result[j+1]=(front*pixels[j+1]+back*(v+18))/alpha;
      result[j+2]=(front*pixels[j+2]+back*(v+38))/alpha;
      result[j+3]=255*alpha;
    }
    layer.source=pixels;layer.opacity=opacity;layer.composed=result;
    return result;
  }
  return {orient,projector,symbol,polygon,preview,background};
})();
