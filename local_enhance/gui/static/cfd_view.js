/* Reuse the STEP camera and depth picking for OCC surfaces and mesh cross sections. */
const CfdView = (() => {
  function normal([a,b,c]) {
    const u=b.map((v,i)=>v-a[i]), v=c.map((x,i)=>x-a[i]);
    const n=[u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0]];
    const length=Math.hypot(...n)||1;
    return n.map(x=>x/length);
  }
  function mount(canvas, onPick) {
    const camera = new Preview3D.Camera(), renderer = new Preview3D.Renderer(canvas);
    let faces=[], drag, pending=0, source, outline;
    const size=()=>canvas.getBoundingClientRect();
    function draw() {
      if (pending) return;
      pending=requestAnimationFrame(()=>{
        pending=0;
        const {width,height}=size();
        if (width && height && faces.length) renderer.draw(camera,width,height,true);
      });
    }
    function reset(){ camera.reset(); draw(); }
    function paint(bounds, wire) {
      const edges=wire ? faces.flatMap(({p,mask})=>[[p[0],p[1]],[p[1],p[2]],[p[2],p[0]]].filter((_,i)=>mask&(1<<i))) : [];
      const lines=[];
      if(outline) {
        const corners=Array.from({length:8},(_,i)=>[0,1,2].map(j=>outline[(i>>j)&1][j]));
        for(let i=0;i<8;i++) for(let j=0;j<3;j++) if(!(i&(1<<j)))
          lines.push([corners[i],corners[i|(1<<j)],[.98,.47,.05,1]]);
      }
      renderer.setScene(faces,edges,bounds,f=>f.tint,[.11,.19,.27,.64],lines);
      draw();
    }
    function geometry(model,fluid,inlet,outlet,box,ports) {
      if(source!==model) reset();
      source=model;
      outline=box;
      faces=[];
      for(const s of model.surfaces) {
        const open=s.owners.length===1 && s.owners[0]===fluid;
        const inner=s.owners.includes(fluid) && !open;
        const tint=s.id===inlet ? [.08,.6,.47,1] : s.id===outlet ? [.85,.34,.14,1] :
          open ? [.22,.48,.68,ports?.53:.13] : inner ? [.45,.57,.64,1] : [.68,.74,.79,.82];
        for(let i=s.start;i<s.start+s.count;i++) {
          const p=model.triangles[i].map(ix=>model.points[ix]);
          faces.push({p,n:normal(p),entity:open?s.id:null,tint});
        }
      }
      paint(model.bounds,false);
    }
    function mesh(model, color) {
      if(source!==model) reset();
      outline=null;
      source=model;
      faces=model.faces.map((p,i)=>{
        const q=model.quality[i], t=model.entity[i]%5;
        return {p,n:normal(p),entity:null,mask:model.wire[i],tint:model.flagged?[.9,.26,.09,1]:color ? [.93-.75*q,.26+.42*q,.12+.59*q,1] :
          [.36+t*.067,.57+t*.046,.75-t*.051,1]};
      });
      paint(model.bounds,true);
    }
    canvas.addEventListener("pointerdown",e=>{
      drag={x:e.clientX,y:e.clientY,total:0};canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener("pointermove",e=>{
      if(!drag) return;
      const x=e.clientX-drag.x,y=e.clientY-drag.y;
      drag={x:e.clientX,y:e.clientY,total:drag.total+Math.hypot(x,y)};
      if(e.shiftKey) camera.pan(x,y);
      else camera.orbit(x,y,Math.max(300,size().height));
      draw();
    });
    canvas.addEventListener("pointerup",e=>{
      if(drag && drag.total<5 && faces.length && source?.surfaces) {
        const r=size();
        const id=renderer.pick(faces.filter(f=>f.entity!=null),camera,r.width,r.height,e.clientX-r.left,e.clientY-r.top);
        if(id!=null) onPick(id);
      }
      drag=null;
    });
    canvas.addEventListener("lostpointercapture",()=>{drag=null;});
    canvas.addEventListener("wheel",e=>{
      e.preventDefault();camera.zoom=Math.min(50,Math.max(.1,camera.zoom*Math.exp(-e.deltaY*.002)));draw();
    },{passive:false});
    canvas.addEventListener("dblclick",reset);
    new ResizeObserver(draw).observe(canvas);
    return {geometry,mesh,reset,clear(){
      source=null;faces=[];outline=null;
      if(renderer.gl) renderer.gl.clear(renderer.gl.COLOR_BUFFER_BIT|renderer.gl.DEPTH_BUFFER_BIT);
      else canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
    }};
  }
  return {mount};
})();
