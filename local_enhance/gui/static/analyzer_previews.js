/* Static frames are shared by STEP digest. Keep only visible canvases and
   at most one rotation in flight. Closing releases both meshes and frames. */
"use strict";
const AnalyzerPreviews=(()=>{
  const home=.48;
  function create(){
    const visible=new Map(),frames=new Map();
    let observer,worker,active,hover,anim;
    function draw(node,image){
      const canvas=node.querySelector("canvas");
      if(canvas.width!==image.width||canvas.height!==image.height){
        canvas.width=image.width;canvas.height=image.height;
      }
      canvas.getContext("2d").putImageData(image,0,0);
      node.dataset.ready="true";
      node.querySelector("span").hidden=true;
    }
    function restore(node){
      const image=frames.get(node.dataset.key);
      if(image)draw(node,image);
    }
    function leave(node){
      if(hover?.node!==node)return;
      draw(node,hover.home);hover=null;cancelAnimationFrame(anim);
    }
    function enter(node){
      if(!visible.has(node)||!frames.has(node.dataset.key)||
        matchMedia("(prefers-reduced-motion:reduce)").matches)return;
      if(hover)leave(hover.node);
      hover={node,start:performance.now(),home:frames.get(node.dataset.key)};
      animate();
    }
    function animate(){
      if(!hover)return;
      if(active){anim=requestAnimationFrame(animate);return;}
      const t=Math.min(1,(performance.now()-hover.start)/620);
      request(hover.node,home+.34*t*t*(3-2*t),hover);
      if(t<1)anim=requestAnimationFrame(animate);
    }
    function request(node,angle,rotation){
      active={key:node.dataset.key,rotation};
      worker.postMessage({key:active.key,id:node.dataset.source,angle});
    }
    function next(){
      if(active||!worker)return;
      for(const [node,ready] of visible){
        if(ready)continue;
        if(frames.has(node.dataset.key)){restore(node);visible.set(node,true);}
        else {request(node,home,null);break;}
      }
    }
    function receive({data}){
      const {key,rotation}=active;
      active=null;
      if(data.error){
        if(rotation&&hover===rotation)leave(rotation.node);
        for(const node of visible.keys())if(node.dataset.key===key){
          node.querySelector("span").textContent="Preview unavailable";node.title=data.error;
          visible.set(node,true);
        }
      }else{
        const image=new ImageData(data.pixels,data.width,data.height);
        if(rotation){
          if(hover===rotation)draw(rotation.node,image);
        }else{
          if(frames.size>=16)frames.delete(frames.keys().next().value);
          frames.set(key,image);
          for(const node of visible.keys())if(node.dataset.key===key){
            draw(node,image);visible.set(node,true);
            if(node.matches(":hover")&&matchMedia("(any-hover:hover)").matches)enter(node);
          }
        }
      }
      next();
    }
    function reset(){
      observer?.disconnect();visible.clear();hover=null;
      if(anim)cancelAnimationFrame(anim);
    }
    function stop(){
      reset();worker?.terminate();worker=null;active=null;frames.clear();
    }
    function watch(root){
      reset();
      const nodes=root.querySelectorAll(".ra-model[data-key]");
      if(!nodes.length)return;
      function unavailable(){
        stop();
        for(const n of root.querySelectorAll(".ra-model[data-key]"))n.querySelector("span").textContent="Preview unavailable";
      }
      try{
        if(!worker){
          worker=new Worker("/static/analyzer_surface_worker.js?v=10");
          worker.onmessage=receive;worker.onerror=unavailable;
        }
        observer=new IntersectionObserver(entries=>{
          for(const {target:node,isIntersecting} of entries){
            if(isIntersecting)visible.set(node,false);
            else{
              leave(node);visible.delete(node);
              node.querySelector("canvas").width=0;
              node.dataset.ready="false";
            }
          }
          next();
        },{root});
        for(const node of nodes){
          observer.observe(node);
          node.onpointerenter=e=>{if(e.pointerType!=="touch")enter(node);};
          node.onpointerleave=()=>leave(node);
        }
      }catch{unavailable();}
    }
    return {stop,watch};
  }
  return {create};
})();
