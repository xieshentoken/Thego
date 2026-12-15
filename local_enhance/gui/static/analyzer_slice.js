/* The controls own a draft plane. Only Apply, a released slider, or an
   explicit placement action changes the section being sampled. */
"use strict";
const AnalyzerSlice=(()=>{
  const $=id=>document.getElementById(id);
  const clamp=(v,lo,hi)=>Math.min(hi,Math.max(lo,v));
  const tidy=v=>Number(v.toPrecision(14));

  function bind(actions){
    const trigger=$("cut"),panel=$("slice-panel"),axis=$("plane"),offset=$("offset"),range=$("slice-range");
    const components=[$("nx"),$("ny"),$("nz")];
    const modes=$("slice-modes").querySelectorAll("button[data-slice-mode]");
    let current={},previewing=false,dirty=false;

    function normal(){
      const v=axis.value==="custom"?components.map(input=>input.valueAsNumber)
        :Array.from("xyz",c=>Number(c===axis.value));
      const normalized=AnalyzerSliceSession.normalize([...v,0]);
      components[0].setCustomValidity(!normalized&&v.every(Number.isFinite)?"Use a nonzero normal.":"");
      return normalized?.slice(0,3);
    }
    function travel(n){
      if(!n||!current.box)return null;
      const [lo,hi]=AnalyzerSliceSession.extent(current.box,n);
      if(!(hi>lo))return null;
      const step=10**Math.floor(Math.log10((hi-lo)/100));
      return {lo,hi,mid:tidy((lo+hi)/2),step};
    }
    function draft(){
      const n=normal();
      const d=offset.value===""?travel(n)?.mid:offset.valueAsNumber;
      return n&&Number.isFinite(d)&&!offset.validity.badInput?[...n,d]:null;
    }
    function updateRange(centre=false){
      const t=travel(normal());
      if(centre)offset.value=t?.mid??"";
      const pos=offset.value===""?t?.mid:offset.valueAsNumber;
      range.disabled=$("slice-centre").disabled=!t;
      $("slice-minus").disabled=!t||pos<=t.lo;
      $("slice-plus").disabled=!t||pos>=t.hi;
      if(!t)return;
      range.min=t.lo;range.max=t.hi;
      if(Number.isFinite(pos))range.value=clamp(pos,t.lo,t.hi);
      range.setAttribute("aria-valuetext",range.value+" mm");
      range.title=tidy(t.lo)+" to "+tidy(t.hi)+" mm · Drag to preview · Release to apply";
      $("slice-minus").title="Step backward "+t.step+" mm";
      $("slice-plus").title="Step forward "+t.step+" mm";
    }
    function chooseAxis(){
      const custom=axis.value==="custom";
      $("custom-normal").hidden=!custom;
      for(const input of components)input.disabled=!custom;
      $("cut-label").textContent=(custom?"Offset":axis.value.toUpperCase())+" · mm";
    }
    function resetDraft(plane){
      dirty=false;
      const n=plane?.slice(0,3)||[0,0,1];
      const k=n.indexOf(1);
      axis.value=k<0?"custom":"xyz"[k];
      components.forEach((input,i)=>{input.value=n[i];});
      chooseAxis();
      offset.value=plane?.[3]??"";
      updateRange(!plane);
    }
    function preview(plane){
      const needed=previewing||!!plane;
      previewing=!!plane;
      if(needed)actions.preview(plane);
    }
    function edit(centre=false){
      dirty=true;
      updateRange(centre);
      preview(draft());
    }
    function commit(){
      const plane=draft();
      if(!plane){$("slice-form").reportValidity();return;}
      dirty=false;
      preview(null);
      actions.apply(plane);
    }
    function step(direction){
      const t=travel(normal());
      if(!t)return;
      const value=Number.isFinite(offset.valueAsNumber)?offset.valueAsNumber:t.mid;
      offset.value=clamp(tidy(value+direction*t.step),t.lo,t.hi);
      updateRange();commit();
    }

    // Keep the floating surface inside the viewport as optional controls
    // appear and the toolbar wraps. The drawer always takes precedence.
    function position(){
      if(panel.hidden)return;
      const top=trigger.getBoundingClientRect().bottom+8;
      const limit=window.innerHeight-panel.offsetHeight-8;
      panel.style.top=Math.max(8,window.innerWidth<=780?limit:Math.min(top,limit))+"px";
    }
    function close(focus=true){
      if(panel.hidden)return;
      panel.hidden=true;
      trigger.setAttribute("aria-expanded","false");
      preview(null);
      if(focus&&!trigger.hidden)trigger.focus({preventScroll:true});
    }
    trigger.onclick=()=>{
      if(!panel.hidden){close();return;}
      resetDraft(current.plane);
      panel.hidden=false;
      trigger.setAttribute("aria-expanded","true");
      position();
      axis.focus({preventScroll:true});
    };
    $("slice-close").onclick=()=>close();
    document.addEventListener("keydown",e=>{
      if(panel.hidden||e.key!=="Escape"||e.defaultPrevented||document.querySelector("dialog[open]"))return;
      if(CSS.supports("selector(select:open)")&&panel.querySelector("select:open"))return;
      e.preventDefault();close();
    });
    document.addEventListener("focusin",e=>{
      if(!panel.hidden&&e.target.closest("#inspector, [aria-modal=true], dialog"))close(false);
    });
    window.addEventListener("resize",position);
    const observer=new ResizeObserver(position);
    observer.observe(panel);observer.observe(trigger.closest(".ra-toolbar"));

    axis.onchange=()=>{chooseAxis();edit(true);};
    for(const input of components)input.oninput=()=>edit(true);
    offset.oninput=()=>edit();
    offset.onkeydown=e=>{
      if(e.key==="ArrowUp"||e.key==="ArrowDown"){
        e.preventDefault();step(e.key==="ArrowUp"?1:-1);
      }
    };
    range.oninput=()=>{offset.value=tidy(range.valueAsNumber);edit();};
    range.onchange=()=>{offset.value=tidy(range.valueAsNumber);commit();};
    range.onpointercancel=()=>{resetDraft(current.plane);preview(null);};
    $("slice-form").onsubmit=e=>{e.preventDefault();commit();};
    $("slice-minus").onclick=()=>step(-1);
    $("slice-plus").onclick=()=>step(1);
    $("slice-centre").onclick=()=>{updateRange(true);commit();};
    $("slice-reset").onclick=()=>{resetDraft(null);commit();};
    $("slice-off").onclick=()=>{preview(null);dirty=false;actions.apply(null);};
    $("slice-pick").onclick=()=>{
      const n=normal();
      if(!n){$("slice-form").reportValidity();return;}
      close();actions.pick(n);
    };
    $("slice-flip").onclick=()=>actions.flip();
    for(const button of modes)button.onclick=()=>actions.mode(button.dataset.sliceMode);
    $("slice-arrows").onchange=()=>actions.arrows($("slice-arrows").checked);
    $("slice-vector-mode").onchange=()=>actions.vectorMode($("slice-vector-mode").value);
    function showOpacity(percent){
      $("slice-opacity").setAttribute("aria-valuetext",percent+"%");
      $("slice-opacity-value").textContent=percent+"%";
    }
    $("slice-opacity").oninput=()=>{
      const percent=$("slice-opacity").valueAsNumber;
      showOpacity(percent);
      actions.opacity(percent/100);
    };

    function sync(next){
      const changed=JSON.stringify(next.plane)!==JSON.stringify(current.plane);
      current=next;
      trigger.hidden=!next.available;
      if(trigger.hidden)close(false);
      trigger.toggleAttribute("data-active",!!next.plane||next.picking);
      trigger.title=next.plane?"Slice · "+AnalyzerSliceSession.caption(next.plane):"Slice · Inspect a cross-section";
      panel.setAttribute("aria-busy",String(!!next.busy));
      if(changed)preview(null);
      if(changed||!dirty)resetDraft(next.plane);
      else updateRange();
      $("slice").disabled=!next.box||!!next.busy;
      $("slice-reset").disabled=!next.box;
      $("slice-pick").disabled=!next.box;
      $("slice-pick").setAttribute("aria-pressed",String(!!next.picking));
      $("slice-off").disabled=$("slice-flip").disabled=!next.plane;
      $("slice-flip").setAttribute("aria-pressed",String(!!next.flipped));
      for(const button of modes){
        button.disabled=!next.plane;
        button.setAttribute("aria-pressed",String(button.dataset.sliceMode===next.mode));
      }
      $("slice-background").hidden=!next.plane||next.mode!=="context";
      const opacity=Math.round(next.opacity*100);
      $("slice-opacity").value=opacity;
      showOpacity(opacity);
      $("slice-vectors").hidden=!next.plane||!next.vectors;
      $("slice-arrows").checked=next.arrows;
      $("slice-vector-mode").value=next.vectorMode;
      $("slice-vector-mode").disabled=!next.arrows;
    }
    return {sync,close};
  }
  return {bind};
})();
