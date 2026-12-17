/* One tooltip per Analyzer. No plot, selection or data callbacks on preview. */
"use strict";
const AnalyzerHints=(()=>{
  function position(box,anchor){
    const a=anchor.getBoundingClientRect(),w=box.offsetWidth,h=box.offsetHeight;
    const clamp=(n,max)=>Math.max(8,Math.min(n,max-8));
    const right=a.right+8+w<=innerWidth,left=a.left-8>=w+8;
    const x=right?a.right+8:left?a.left-w-8:a.left;
    const y=right||left?a.top:a.bottom+8+h<=innerHeight-8?a.bottom+8:a.top-h-8;
    box.style.left=clamp(x,innerWidth-w)+"px";
    box.style.top=clamp(y,innerHeight-h)+"px";
  }

  // System pickers can swallow option hover/focus. Offer the same preview
  // before committing a value on WebKit builds without customisable selects.
  function fallback(select,title,el){
    let panel;
    function open(event){
      if(select.disabled||!select.options.length||panel)return;
      event.preventDefault();
      panel=el("div","ra-help-picker");
      panel.popover="auto";
      const list=el("div","ra-help-list"),hint=el("div","ra-option-hint");
      list.setAttribute("role","listbox");
      list.setAttribute("aria-label",title);
      const rows=[];
      function preview(row){
        for(const other of rows)other.classList.toggle("current",row===other);
        hint.textContent=row.getAttribute("aria-description");
      }
      for(const option of select.options){
        if(option.disabled||option.hidden)continue;
        const row=el("button","",option.textContent);
        row.type="button";
        row.tabIndex=-1;
        row.setAttribute("role","option");
        row.setAttribute("aria-selected",String(option.selected));
        row.setAttribute("aria-description",option.getAttribute("aria-description")||option.textContent);
        row.onpointerenter=row.onfocus=()=>preview(row);
        row.onclick=()=>{
          panel.hidePopover();
          select.focus({preventScroll:true});
          if(option.selected||!select.contains(option))return;
          select.value=option.value;
          for(const type of ["input","change"])select.dispatchEvent(new Event(type,{bubbles:true}));
        };
        rows.push(row);
        list.append(row);
      }
      panel.append(list,hint);
      (select.closest(".ra-with-help")||select.parentElement).append(panel);
      panel.onbeforetoggle=e=>{
        if(e.newState==="closed"){
          const old=panel;
          panel=null;
          queueMicrotask(()=>old.remove());
        }
      };
      panel.onkeydown=e=>{
        const i=rows.indexOf(document.activeElement);
        const index={ArrowUp:i-1,ArrowDown:i+1,Home:0,End:rows.length-1}[e.key];
        if(index!==undefined){
          e.preventDefault();
          rows[Math.max(0,Math.min(index,rows.length-1))]?.focus();
        }else if(e.key==="Escape"||e.key==="Tab"){
          e.stopPropagation();
          if(e.key==="Escape")e.preventDefault();
          panel.hidePopover();
          select.focus({preventScroll:true});
        }
      };
      panel.showPopover();
      position(panel,select);
      (rows.find(row=>row.getAttribute("aria-selected")==="true")||rows[0])?.focus();
    }
    select.addEventListener("mousedown",e=>{if(e.button===0)e.preventDefault();});
    select.addEventListener("click",open);
    select.addEventListener("keydown",e=>{
      if([" ","Enter","ArrowDown","ArrowUp"].includes(e.key))open(e);
    });
  }

  function bind($,el,options){
    const tip=el("div","tooltip help ra-help"),head=el("div","t-head"),body=el("div","t-help");
    tip.id="ra-help";
    tip.setAttribute("role","tooltip");
    tip.hidden=true;
    tip.append(head,body);
    document.body.append(tip);
    let timer,owner,pinned=false;
    function hide(){
      clearTimeout(timer);
      pinned=false;
      owner?.setAttribute("aria-expanded","false");
      owner?.removeAttribute("aria-description");
      owner=null;
      tip.classList.remove("show");
      tip.hidden=true;
    }
    for(const [id,descriptions] of Object.entries(AnalyzerHelp.menus)){
      const select=$(id);
      options(select,Array.from(select.options,o=>[o.value,o.text,false,descriptions[o.value]]),select.value);
    }
    if(!SelectLabel.markup){
      fallback($("plane"),"Plane",el);
      fallback($("slice-vector-mode"),"Slice vector display",el);
    }
    for(const [id,[title,description]] of Object.entries(AnalyzerHelp.controls)){
      const control=$(id),label=control.closest("label")||control.parentElement;
      const wrap=el("div","ra-with-help"),button=el("button","info ra-help-button","i");
      button.type="button";
      button.setAttribute("aria-label","Help · "+title);
      button.setAttribute("aria-expanded","false");
      button.setAttribute("aria-controls",tip.id);
      label.before(wrap);
      wrap.append(label,button);
      label.removeAttribute("title");
      control.removeAttribute("title");
      if(id==="ranges")for(const item of control.children)item.removeAttribute("title");
      const content=()=>control.selectedOptions?.[0]?.getAttribute("aria-description")||description;
      control.setAttribute("aria-description",description);
      function show(pin=false){
        hide();
        if(!wrap.getClientRects().length||wrap.querySelector(".ra-help-picker"))return;
        if(CSS.supports("selector(select:open)")&&wrap.querySelector("select:open"))return;
        owner=button;
        pinned=pin;
        const heading=id==="arrows"?label.textContent.trim():title;
        const item=control.selectedOptions?.[0]?.textContent;
        head.textContent=item?heading+" · "+item:heading;
        body.textContent=content();
        button.setAttribute("aria-expanded","true");
        button.setAttribute("aria-description",body.textContent);
        tip.hidden=false;
        position(tip,wrap);
        tip.classList.add("show");
      }
      wrap.addEventListener("pointerenter",e=>{
        if(!pinned&&e.pointerType!=="touch"&&!e.buttons)timer=setTimeout(()=>show(),300);
      });
      wrap.addEventListener("pointerleave",()=>{if(!pinned)hide();});
      wrap.addEventListener("focusin",e=>{
        if(e.target.matches("button:focus-visible,input:focus-visible,select:focus-visible")){
          clearTimeout(timer);
          timer=setTimeout(()=>show(),0);
        }
      });
      wrap.addEventListener("focusout",e=>{if(!wrap.contains(e.relatedTarget))hide();});
      button.onclick=()=>pinned&&owner===button?hide():show(true);
      if(control.tagName==="SELECT"){
        if(!SelectLabel.markup)fallback(control,title,el);
        control.addEventListener("beforetoggle",hide);
      }
    }
    document.addEventListener("pointerdown",e=>{if(!e.target.closest(".ra-help-button"))hide();},true);
    document.addEventListener("keydown",e=>{
      if(e.target===owner&&pinned&&["Enter"," "].includes(e.key))return;
      if(e.key==="Escape"&&owner){e.preventDefault();e.stopPropagation();}
      hide();
    },true);
    document.addEventListener("input",hide,true);
    document.addEventListener("scroll",()=>{
      if(!owner)return;
      if(!pinned){hide();return;}
      const a=owner.getBoundingClientRect();
      if(a.bottom<0||a.top>innerHeight)hide();
      else position(tip,owner.parentElement);
    },true);
    window.addEventListener("blur",hide);
    window.addEventListener("resize",hide);
    return hide;
  }
  return {bind};
})();
