/* Study-level actions always use the full identity returned by the server,
   even when the picker is showing only a subset of a study's stages. */
"use strict";
const AnalyzerStudies=(()=>{
  const $=id=>document.getElementById(id);
  const titles={steady_peaks:"Peak stability",steady_pressure:"Pressure stability",
    energy_balance:"Energy balance",mass_balance:"Mass balance",residuals:"Residuals",duct_flow:"Duct flow"};
  const reasons={iteration_limit:"Iteration limit reached",threshold_stop:"Convergence criteria met",
    saved_checkpoint:"Saved checkpoint"};
  function visible(rows,mode){
    return rows.filter(r=>mode==="hidden"?r.studyHidden:
      !r.studyHidden&&(mode!=="accepted"||r.status==="Accepted"&&!r.demo&&!r.prediction));
  }
  function size(n){
    const unit=Math.max(0,Math.min(4,Math.floor(Math.log2(n||1)/10)));
    return (n/1024**unit).toFixed(unit?2:0)+" "+["B","KiB","MiB","GiB","TiB"][unit];
  }
  function create({el,api,refresh,notify}){
    const dialog=$("study-dialog"),body=$("study-body"),cancel=$("study-cancel"),confirm=$("study-confirm");
    let pending,busy=false;
    const line=(name,value,cls="")=>{
      const row=el("div","ra-row");
      row.append(el("span","",name),el("strong",cls,value));return row;
    };
    function report(data){
      const section=el("section","ra-stack ra-diagnostic");
      section.append(line(data.design+(data.stage.includes("-archive-")?" · Previous attempt":""),data.status,
        data.status==="Accepted"?"ra-accepted":"ra-review"));
      const steps="Step "+data.step+(data.limit?" / "+data.limit:"");
      const meta=[steps,reasons[data.stop]||data.stop||"Stop reason unknown"];
      if(Array.isArray(data.window))meta.push("Window "+data.window.join("–"));
      if(Number.isFinite(data.peak))meta.push((data.peak-273.15).toFixed(3)+" °C");
      section.append(el("p","caption",meta.join(" · ")));
      const checks=el("div","ra-study-checks");
      for(const [name,pass] of Object.entries(data.checks)){
        checks.append(line(titles[name]||name.replaceAll("_"," "),pass==null?"Unknown":pass?"Pass":"Failed",
          pass==null?"":pass?"ra-accepted":"ra-review"));
      }
      section.append(checks.children.length?checks:el("p","caption","No checks saved."));
      const metric=(name,value,limit,format)=>{
        if(Number.isFinite(value))section.append(line(name,format(value)+(Number.isFinite(limit)?" / "+format(limit)+" limit":"")));
      };
      metric("Max energy error",data.energy,data.energyLimit,n=>(100*n).toPrecision(4)+"%");
      metric("Max residual",data.residual,data.residualLimit,n=>n.toPrecision(4));
      if(data.drifts.length){
        const threshold=Number.isFinite(data.tolerance);
        section.append(line("Peak drift",threshold?"Limit "+data.tolerance+" K":"Limit unavailable"));
        for(const item of data.drifts){
          const exceeds=threshold&&item.value>data.tolerance;
          if(!exceeds&&item!==data.drifts[0])continue;
          section.append(line(item.label+(item.label===item.part?"":" · "+item.part),
            item.value.toPrecision(5)+" K"+(exceeds?" · Over limit":""),exceeds?"ra-review":""));
        }
      }
      return section;
    }
    function dismiss(event){
      if(busy){event.preventDefault();return;}
      pending?.abort();dialog.close();
    }
    dialog.oncancel=dismiss;
    cancel.onclick=dismiss;
    function lock(value){
      busy=value;confirm.disabled=cancel.disabled=value;
    }
    async function open(row,action){
      pending?.abort();
      const controller=pending=new AbortController(),signal=controller.signal;
      const key=row.studyKey,target="/study/"+key;
      const review={kind:"study",target:key};
      $("study-title").textContent=action==="audit"?"Convergence diagnostics":"Delete study";
      $("study-name").textContent=[row.project,row.case_name||row.case,"Study "+row.study].join(" · ");
      body.replaceChildren(el("p","caption",action==="audit"?"Reading checks…":"Checking dependencies and size…"));
      confirm.hidden=true;confirm.onclick=null;cancel.textContent="Close";
      dialog.showModal();cancel.focus();
      try{
        if(action==="audit"){
          const data=await api(target+"/diagnostics",{signal});
          if(!signal.aborted)body.replaceChildren(...data.reports.map(report));
          return;
        }
        const plan=await api("/trash/preview",{body:review,signal});
        if(signal.aborted)return;
        const files=plan.items.reduce((n,i)=>n+i.files,0);
        const bytes=plan.items.reduce((n,i)=>n+i.bytes,0);
        body.replaceChildren(line("Entire study · "+row.studyCount+(row.studyCount===1?" result":" results")+" · "+files.toLocaleString()+" files",size(bytes)),
          el("p","caption","Includes this study’s mesh, settings and saved fields. The original case and other studies stay in place."));
        for(const item of plan.items)body.append(line(item.item,size(item.bytes)));
        if(plan.items.length>1)body.append(el("p","ra-study-warning",plan.items.some(i=>i.item==="current.json")?
          "This is the current study. Its binding will be cleared. No other study will be activated.":
          "The mesh preparation record for this study will also move to Trash."));
        body.append(el("p","caption","Logical size only. Space may not be reclaimed until Trash is emptied."),
          el("p","caption","To recover, use Put Back in Finder, then Storage → Unused files → Restore."));
        cancel.textContent="Cancel";confirm.hidden=false;
        confirm.onclick=async()=>{
          if(busy||signal.aborted)return;
          lock(true);
          try{
            const result=await api("/trash/move",{body:{...review,token:plan.token}});
            if(!result?.trash)throw Error("Move unconfirmed. Check Trash and refresh the list.");
            dialog.close();
            await reload("Moved study "+row.study.slice(0,6)+" to macOS Trash.");
          }catch(error){
            confirm.hidden=true;cancel.textContent="Close";
            body.replaceChildren(el("p","ra-study-warning",error.message));
          }finally{lock(false);}
        };
      }catch(error){
        if(!signal.aborted)body.replaceChildren(el("p","ra-study-warning",error.message));
      }
    }
    async function reload(message){
      try{
        await refresh();notify(message);
        $("choose-status").focus();
      }catch(error){notify(message+" Refresh failed. "+error.message,true);}
    }
    async function toggle(row){
      if(busy)return;
      lock(true);
      try{
        const hidden=!row.studyHidden;
        await api("/study/"+row.studyKey+"/visibility",{method:"PUT",body:{hidden}});
        await reload(hidden?"Study hidden. Choose Hidden studies to show it again.":"Study restored to visible results.");
      }catch(error){notify(error.message,true);}
      finally{lock(false);}
    }
    function menu(row){
      const root=el("details","ra-study-menu"),trigger=el("summary","act ghost sm ra-square","•••");
      const label="Study actions · "+row.study.slice(0,6);
      trigger.setAttribute("aria-label",label);trigger.title=label;
      const panel=el("div","ra-study-actions");
      function entry(label,fn){
        const b=el("button","act sm ghost",label);
        b.type="button";b.onclick=()=>{root.open=false;trigger.focus();if(!busy)fn();};
        panel.append(b);return b;
      }
      entry("Convergence diagnostics",()=>open(row,"audit"));
      entry(row.studyHidden?"Show study":"Hide study",()=>toggle(row));
      const del=entry("Delete study…",()=>open(row,"delete"));
      del.classList.add("ra-study-danger");
      if(row.studyProtected){
        del.disabled=true;
        panel.append(el("span","caption","Protected · reviewed or linked results"));
      }
      root.onkeydown=e=>{
        if(e.key==="Escape"&&root.open){e.preventDefault();e.stopPropagation();root.open=false;trigger.focus();}
      };
      root.addEventListener("focusout",e=>{if(e.relatedTarget&&!root.contains(e.relatedTarget))root.open=false;});
      root.append(trigger,panel);
      return root;
    }
    $("chooser").addEventListener("pointerdown",event=>{
      for(const menu of $("choices").querySelectorAll(".ra-study-menu[open]"))
        if(!menu.contains(event.target))menu.open=false;
    });
    return {menu};
  }
  return {create,visible};
})();
