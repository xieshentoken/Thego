/* Only stable server references are kept in analyzer URLs. Selecting a source never
   changes the active project, case or job in the workbench tab. */
"use strict";
const AnalyzerSources = (() => {
  const $ = id=>document.getElementById(id);
  const base = "/api/analyzer";
  const key = id=>encodeURIComponent(id);
  async function api(path, options={}) {
    const {body, signal, method, binary} = options;
    const wire=path==="/view"||path==="/axes"?AnalyzerWire.request(body,path==="/axes"):null;
    const upload=body instanceof Blob;
    const response = await fetch((path.startsWith("/trash/")?"/api":base)+path, {
      method:method || (body?"POST":"GET"), signal,
      headers:body ? {...wire?.headers,"Content-Type":upload?"application/zip":"application/json"} : {},
      body:body ? upload ? body : JSON.stringify(body) : undefined,
      cache:"no-store",
    });
    if (!response.ok) {
      const failure=await response.json().catch(()=>({}));
      throw Error(typeof failure.detail==="string" ? failure.detail : "Cannot read result ("+response.status+").");
    }
    if(binary) return response.blob();
    if(wire&&[wire.media,"application/vnd.thego.skin-v1"].includes(response.headers.get("content-type")?.split(";")[0]))
      return wire.receive(response);
    return response.status===204 ? null : response.json();
  }
  function el(tag,cls,content) {
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    if(content!==undefined)node.textContent=content;
    return node;
  }
  function options(select,entries,current){
    const nodes=entries.map(([code,title,disabled,hint])=>{
      const option=new Option(title, String(code));
      if(hint){
        option.setAttribute("aria-description",hint);
      }
      option.disabled=Boolean(disabled);return option;
    });
    select.replaceChildren(...nodes);
    if(nodes.some(node=>node.value===String(current)&&!node.disabled))select.value=String(current);
    select.disabled=!nodes.length;
    select.title=select.selectedOptions[0]?.textContent||"";
    SelectLabel.fit(select);
    const described=entries.some(row=>row[3]);
    select.toggleAttribute("data-described",described);
    if(!described)return;
    select.removeAttribute("title");
    if(SelectLabel.markup){
      // Keep a stable footer inside the native picker. Changing row height on
      // hover moves the next option under the pointer in long field menus.
      const hint=el("div","ra-option-hint");
      hint.setAttribute("aria-hidden","true");
      const describe=node=>{
        if(node?.tagName==="OPTION")hint.textContent=node.getAttribute("aria-description");
      };
      describe(select.selectedOptions[0]);
      select.onbeforetoggle=()=>describe(select.selectedOptions[0]);
      for(const option of nodes){
        option.addEventListener("pointerenter",()=>describe(option));
        option.addEventListener("focus",()=>describe(option));
      }
      select.append(hint);
    }
  }
  function alert(node,value,error=false){
    node.removeAttribute?.("data-study-notice");
    node.textContent=value;
    node.hidden=!value;
    node.title=value;
    node.toggleAttribute("data-error",error);
  }
  const readableDate = value =>{
    if(!value) return "";
    const date=new Date(typeof value==="number"&&value<1e11 ? value*1000 : value);
    return Number.isNaN(date.valueOf())?String(value):date.toLocaleString("en-GB",{hour12:false});
  };
  const status = row=>[row.demo&&!/demo/i.test(row.status)?"Demo":null,
    row.status?.replace(/\banalysis$/,"Completed")].filter(Boolean).join(" · ");
  const shortName=row=>[row.design,row.alias||row.result_kind||row.label,row.analysis?.slice(0,8)].filter(Boolean).join(" · ");
  const title = row=>[row.project,row.case_name,shortName(row),row.alias?row.result_kind:null,row.solver,row.step!=null?"Step "+row.step:null,status(row)].filter(Boolean).join(" · ");
  const detail = row=>[row.case, row.stage, row.id.slice(0,8), readableDate(row.date)].filter(Boolean).join(" · ");
  const icons = {
    remove:"M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7",
    theme:"M12 3a9 9 0 1 0 9 9A8 8 0 0 1 12 3Z",
    save:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    upload:"M12 15V3m-5 5 5-5 5 5M4 15v5h16v-5",
    orbit:"M4 11a8 8 0 0 1 14-5l2 3m0-5v5h-5M20 13a8 8 0 0 1-14 5l-2-3m0 5v-5h5",
    pan:"M12 3v18m-3-3 3 3 3-3M9 6l3-3 3 3M3 12h18m-3-3 3 3-3 3M6 9l-3 3 3 3",
    probe:"M12 2v5m0 10v5M2 12h5m10 0h5M5 12a7 7 0 1 0 14 0 7 7 0 1 0-14 0M11 12h2",
    left:"M3 4h18v16H3zM9 4v16",right:"M3 4h18v16H3zM15 4v16",
    swap:"M3 7h17l-4-4M21 17H4l4 4",down:"m6 9 6 6 6-6",
    parent:"M5 14V6h8M5 6l14 14",reset:"M4 11a8 8 0 1 1 2 7M4 5v6h6",
    fit:"M4 9V4h5M15 4h5v5m0 6v5h-5M9 20H4v-5M9 9h6v6H9z",
    one:"M3 4h18v16H3z",two:"M3 4h18v16H3zM12 4v16",grid:"M3 4h18v16H3zM12 4v16M3 12h18",
    gallery:"M2 6v12M22 6v12M6 4h12v16H6z",
    x:"m5 5 14 14M5 19 19 5",prev:"m15 6-6 6 6 6",next:"m9 6 6 6-6 6",
  };
  function paintIcon(holder){
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    const path=document.createElementNS(svg.namespaceURI,"path");
    path.setAttribute("d",icons[holder.dataset.icon]);svg.append(path);
    for(const [n,v] of Object.entries({viewBox:"0 0 24 24",fill:"none",stroke:"currentColor","stroke-width":1.7,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":true}))svg.setAttribute(n,v);
    holder.prepend(svg);
  }
  function chrome(){
    const root=document.documentElement;
    try {root.dataset.theme=localStorage.getItem("cw-theme")==="dark"?"dark":"light";} catch{}
    $("theme").onclick=()=>{root.dataset.theme=root.dataset.theme==="dark"?"light":"dark";};
    for(const holder of document.querySelectorAll("[data-icon]"))paintIcon(holder);
    for(const item of document.querySelectorAll("[data-close]")) item.onclick=()=>item.closest("dialog").close();
    for(const select of document.querySelectorAll("select"))SelectLabel.fit(select);
    const small=matchMedia("(max-width:1080px)");
    const panels={left:$("selection"),right:$("inspector")};
    const desktop={left:true,right:true};
    const background=[document.querySelector(".ra-header"),$("sources"),$("workspace")];
    const scrim=$("scrim");
    scrim.tabIndex=-1;
    let drawer=null,returnTo=null;
    function sync(){
      for(const [side,panel] of Object.entries(panels)){
        const active=side===drawer;
        panel.hidden=small.matches?!active:!desktop[side];
        $(side+"-toggle").setAttribute("aria-expanded",String(!panel.hidden));
        if(active){
          panel.setAttribute("role","dialog");
          panel.setAttribute("aria-modal","true");
        }else{
          panel.removeAttribute("role");
          panel.removeAttribute("aria-modal");
        }
      }
      scrim.hidden=!drawer;
      for(const node of background)node.inert=Boolean(drawer);
    }
    function close(){
      const previous=drawer||Object.keys(panels).find(k=>panels[k].contains(document.activeElement));
      drawer=null;
      sync();
      if(previous&&!document.querySelector("dialog[open]")){
        const target=returnTo?.isConnected&&returnTo.getClientRects().length?returnTo:$(previous+"-toggle");
        target.focus({preventScroll:true});
      }
      returnTo=null;
    }
    function show(side,open){
      if(!small.matches){
        desktop[side]=open;
        sync();
        return;
      }
      if(!open){if(drawer===side)close();return;}
      // Re-probing from inside the inspector must not replace the original opener.
      if(drawer!==side){
        const active=document.activeElement;
        returnTo=active.matches("canvas")?active:$(side+"-toggle");
        drawer=side;
        sync();
      }
      const panel=panels[side];
      if(!panel.contains(document.activeElement))panel.focus({preventScroll:true});
    }
    sync();
    small.addEventListener("change",close);
    for(const k of Object.keys(panels)){
      const b=$(k+"-toggle");
      b.onclick=()=>show(k,panels[k].hidden);
    }
    for(const b of document.querySelectorAll("[data-dismiss-panel]"))b.onclick=close;
    scrim.onclick=close;
    document.addEventListener("keydown",e=>{
      if(!drawer||e.defaultPrevented||!["Escape","Tab"].includes(e.key)||document.querySelector("dialog[open]"))return;
      const panel=panels[drawer];
      if(CSS.supports("selector(select:open)")&&panel.querySelector("select:open"))return;
      if(e.key==="Escape"){e.preventDefault();close();return;}
      const stops=Array.from(panel.querySelectorAll("button,input,select,summary,a[href],[tabindex]"))
        .filter(el=>el.tabIndex>=0&&!el.matches(":disabled,select *")&&el.getClientRects().length);
      const index=stops.indexOf(document.activeElement);
      if(index<0||index===(e.shiftKey?0:stops.length-1)){
        e.preventDefault();
        (stops[e.shiftKey?stops.length-1:0]||panel).focus();
      }
    });
    return {show,small};
  }
  // Session attachment IDs are 24 random bytes. Project IDs are SHA-256.
  // Enforce the complete attachment identity again when the action is used.
  const temporary=row=>row?.imported===true && /^[a-f0-9]{48}$/.test(row.id) && row.path==="import/"+row.id;
  async function removeImport(row,send=api){
    if(!temporary(row))throw Error("Only temporary imports can be removed.");
    const result=await send("/import/"+key(row.id),{method:"DELETE"});
    if(result?.removed!==true)throw Error("Removal was not confirmed. Refresh the source list.");
  }
  function picker(selectSource,currentIds,onMissing,context=()=>null,changed=()=>{}){
    const gallery=AnalyzerGallery.create({el,options,update(){
      if(subset){
        subset=null;
        $("chooser-title").textContent="From project · "+choice.toUpperCase();
        $("reload").textContent="Refresh";
      }
      list();
    }});
    const studies=AnalyzerStudies.create({el,api,refresh,notify(text,error){
      alert(message,text,error);
      message.setAttribute("data-study-notice","");
    }});
    const view=AnalyzerPicker.create({api,el,gallery,temporary,remove,context,studies,
      button(icon,label,text){
        const b=el("button","act ghost sm ra-square",text);
        b.type="button";b.dataset.icon=icon;b.title=label;b.setAttribute("aria-label",label);
        paintIcon(b);return b;
      },
      choose(row){dialog.close();selectSource(choice,row.id);},
      saved(id,alias){
        const row=records.find(item=>item.id===id);
        if(!row)return;
        row.alias=alias;
        const label=$("choices").querySelector('[data-alias-for="'+id+'"]');
        if(label){
          label.textContent=alias;
          label.hidden=!alias;
          const pick=label.closest("button");
          pick.title=[title(row),AnalyzerPicker.metrics(row)[0]?.join(" "),detail(row)].filter(Boolean).join(" · ");
          pick.setAttribute("aria-label",pick.title);
        }
        changed(row);
      }
    });
    let records=[],choice="a",subset=null,token,uploadController,sequence=0,revision=0,removing=false;
    const dialog=$("chooser"), message=$("import-message");
    async function refresh(){
      const version=++revision;
      const rows=await api("/sources");
      if(version!==revision)return records;
      const old=records;
      records=rows;
      for(const row of old)if((temporary(row)||row.studyKey)&&!rows.some(r=>r.id===row.id))missing(row);
      if(dialog.open){view.stop();list();}
      return records;
    }
    function missing(row){
      const target=onMissing(row.id);
      if(target&&dialog.open){
        choice=target;
        subset=null;$("search").value="";$("reload").textContent="Refresh";
        $("chooser-title").textContent="Relink · "+choice.toUpperCase();
      }
      return target;
    }
    async function remove(row){
      if(removing||$("import").disabled||!records.includes(row))return;
      removing=true;
      $("reload").disabled=$("import").disabled=true;
      $("choices").inert=true;
      alert(message,"Removing temporary import…");
      const session=sequence;
      try{
        await removeImport(row);
        revision++;
        records=records.filter(r=>r.id!==row.id);
        const target=missing(row);
        if(dialog.open){
          list();
          $("search").focus();
          if(session===sequence)alert(message,target?"Select a new source for "+target.toUpperCase()+".":"Temporary import removed.");
        }
      }catch(error){
        if(dialog.open&&session===sequence)alert(message,error.message,true);
      }finally{
        removing=false;
        $("choices").inert=false;
        $("reload").disabled=$("import").disabled=false;
      }
    }
    function list(){
      view.render(records,currentIds(),choice,subset);
      gallery.show();
    }
    function open(target,filter=null,heading="From project") {
      choice=target; subset=filter ? new Set(filter.map(r=>r.id)) : null;
      $("chooser-title").textContent=heading+" · "+choice.toUpperCase();
      view.stop();
      const ids=currentIds();
      const anchor=records.find(r=>r.id===(choice==="b"?ids.a:ids[choice]));
      gallery.reset(anchor,filter);
      $("search").value="";alert(message,"");
      $("reload").textContent=subset?"All results":"Refresh";
      dialog.showModal();list();
      $("search").focus();
    }
    function related(src){
      return records.filter(r=>r.id===src?.parent || r.parent===src?.id);
    }
    function parent(which,src){
      const rows=related(src);
      if(rows.length===1)selectSource(which,rows[0].id);
      else open(which,rows,"Linked analyses");
    }
    $("search").oninput=list;
    $("choose-solver").onchange=list;
    $("choose-status").onchange=list;
    $("reload").onclick=async()=>{
      try {
        await refresh();
        if(subset){subset=null;gallery.reset(null,null,true);}
        $("search").value="";
        $("reload").textContent="Refresh";$("chooser-title").textContent="From project · "+choice.toUpperCase();list();
      }catch(err){alert(message,err.message,true);}
    };
    async function discard(){
      sequence++;
      uploadController?.abort();
      const pending=token; token=null;
      $("import").disabled=removing; $("file").value="";
      if(pending)await api("/import/"+key(pending),{method:"DELETE"}).catch(()=>{});
    }
    dialog.addEventListener("close",()=>{view.stop();discard();});
    $("import").onclick=()=>$("file").click();
    $("file").onchange=async()=>{
      const file=$("file").files[0];
      if(!file)return;
      const seq=++sequence;
      $("import").disabled=true;
      uploadController=new AbortController();
      alert(message,"Checking package…");
      try {
        const preview=await api("/import",{body:file,signal:uploadController.signal});
        if(seq!==sequence)return;
        token=preview.token;
        const attach=el("button","act sm","Open read-only");
        const cancel=el("button","act ghost sm","Cancel");
        const actions=el("div","ra-stack");
        const controls=el("div","ra-row");controls.append(attach,cancel);
        actions.append(el("span","",title(preview.source)),el("span","caption",detail(preview.source)),controls);
        message.replaceChildren(actions);
        cancel.onclick=()=>{discard();alert(message,"");};
        attach.onclick=async()=>{
          attach.disabled=cancel.disabled=true;
          try{
            const row=await api("/import/"+key(token),{method:"POST",signal:uploadController.signal});
            if(seq!==sequence)return;
            revision++;token=null; records=[row,...records.filter(r=>r.id!==row.id)];
            dialog.close();selectSource(choice,row.id);
          }catch(e){if(seq===sequence){discard();alert(message,e.message,true);}}
        };
      }catch(e){if(seq===sequence){discard();alert(message,e.message,true);}}
    };
    return {refresh,open,parent,related};
  }
  return {api,chrome,picker,el,options,alert,title,shortName,detail,readableDate,status,key,temporary,removeImport};
})();
