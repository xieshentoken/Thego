/* An explicit foreground queue. Every row is already prepared and accepted separately. */
const CfdSeries = (() => {
  function mount({api,context,refresh,savedSetup,fmt}) {
    const dialog=document.createElement("dialog");
    dialog.className="case-dialog cfd-series";
    dialog.setAttribute("aria-labelledby","series-title");
    dialog.innerHTML=`<h2 id="series-title">Standalone studies</h2>
    <p class="caption">Open a study to review its mesh. Changes are relative to the next coarser accepted mesh with the same materials, conditions and monitors. ΔT % uses absolute temperature in kelvin.</p>
    <div class="cht-table" tabindex="0"><table><thead><tr>
      <th>Run</th><th>Study</th><th>Status</th><th>Mode</th><th>W</th><th>°C</th><th>Flow</th><th>Cells</th>
      <th>Step</th><th>Heat error</th><th>Peak °C</th><th>Δp Pa</th><th>y⁺ min / median / max</th>
      <th>Coarser study</th><th>ΔT K</th><th>ΔT %</th><th>Δp %</th></tr></thead><tbody></tbody></table></div>
    <p class="caption">Only unrun, accepted meshes are eligible. Each run uses the study defaults and monitors all powered solids. Keep this window open. The queue stops at the first failed or unverified run.</p>
    <p class="caption" role="status"></p>
    <div class="case-dialog-actions"><button class="act" data-close>Close</button>
    <button class="act" data-stop hidden>Stop queue</button>
    <button class="act primary" data-start disabled>Run selected</button></div>`;
    document.body.append(dialog);
    const el=s=>dialog.querySelector(s), body=el("tbody"), start=el("[data-start]"), stop=el("[data-stop]"), close=el("[data-close]");
    const status=el("[role=status]");
    let base, rows, running=false, cancelled=false, current, inFlight;
    const post=(path,obj)=>api(base+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(obj)});
    const selected=()=>rows.filter(r=>r.checkbox?.checked);
    const message=(s,error=false)=>{status.textContent=s;status.dataset.error=String(error);};
    function lock(value) {
      running=value;
      stop.hidden=!running;close.disabled=running;
      body.inert=running;
      start.disabled=running||!selected().length;
    }
    async function activate(target) {
      if(target!==current) await post("/setup/select",{target,current});
      current=target;
      await refresh();
    }
    async function list() {
      rows=(await api(base+"/setup/series")).rows;
      body.replaceChildren();
      for(const item of rows) {
        const row=body.insertRow(), check=row.insertCell(), id=row.insertCell();
        if(item.status==="ready" && item.compatible) {
          const checkbox=document.createElement("input");
          checkbox.type="checkbox";
          checkbox.setAttribute("aria-label","Run "+item.id);
          checkbox.onchange=()=>{start.disabled=!selected().length;};
          check.append(checkbox);item.checkbox=checkbox;
        }
        const link=document.createElement("button");
        link.textContent=item.id;
        link.className="act sm";
        link.disabled=item.status==="incomplete"||item.status==="running";
        link.onclick=async()=>{
          try {body.inert=true;await activate(item.id);dialog.close();}
          catch(e){message(e.message,true);}
          finally{body.inert=false;}
        };
        id.append(link);
        for(const value of [item.status,item.mode,fmt(item.watts,4),fmt(item.temperature_K-273.15),
          item.flow?item.flow+(item.mode==="liquid"?" L/min":" m/s"):"—",fmt(item.cells,0),item.iteration,
          item.energy==null?"—":fmt(item.energy*100,3)+"%",fmt(item.peak_K-273.15,3),fmt(item.pressure_Pa),
          item.y_plus?["min","median","max"].map(k=>fmt(item.y_plus[k],1)).join(" / "):"—",
          item.compared_to,fmt(item.delta_K,4),fmt(item.delta_percent,4),fmt(item.pressure_percent,3)]) row.insertCell().textContent=value??"—";
      }
      if(!rows.length) message("No standalone grids yet. Prepare a mesh in CFD Setup.");
      lock(false);
    }
    document.getElementById("cfd-series").onclick=async()=>{
      const {selected,state}=context();
      current=state?.id;
      base="/api/cht-workflow/"+encodeURIComponent(selected);
      message("Loading studies…");dialog.showModal();body.replaceChildren();start.disabled=true;
      try { await list(); if(rows.length)message(rows.length+" studies · current "+current); }
      catch(e){message(e.message,true);}
    };
    start.onclick=async()=>{
      const queue=selected();
      if(!savedSetup())return message("Save STEP inputs first.",true);
      cancelled=false;lock(true);
      try {
        let n=0;
        for(const row of queue) {
          if(cancelled)break;
          message("Study "+(++n)+" / "+queue.length+" · "+row.id);
          await activate(row.id);
          const s=await api(base);
          if(s.id!==row.id||s.busy||!s.mesh_accepted||s.stages.baseline||s.binding.study_type!=="standalone")
            throw Error("Study changed. Refresh the list.");
          if(cancelled)break;
          await post("/start/baseline?expected="+row.id,{...s.defaults,design:[],monitors:row.monitors,study_id:row.id});
          inFlight=row.id;
          if(cancelled)await post("/cancel?expected="+inFlight,null);
          while(true) {
            await new Promise(resolve=>setTimeout(resolve,2200));
            const info=await api(base);
            if(info.id!==row.id)throw Error("Study changed. Queue stopped.");
            if(info.busy)continue;
            inFlight=null;
            if(!cancelled) {
              const completed=(await api(base+"/setup/series")).rows.find(r=>r.id===row.id);
              if(completed?.status!=="done"||!completed.group)throw Error("Stopped at "+row.id+" · "+(completed?.status||"missing result"));
            }
            break;
          }
        }
        message(cancelled?"Queue stopped.":"Completed "+queue.length+(queue.length===1?" study.":" studies."));
      }catch(e){message(e.message,true);}
      finally {
        inFlight=null;
        try {await refresh();await list();}catch(e){message(e.message,true);}
        lock(false);
      }
    };
    close.onclick=()=>dialog.close();
    dialog.addEventListener("cancel",event=>{if(running)event.preventDefault();});
    stop.onclick=async()=>{
      cancelled=true;
      message("Stopping the queue…");
      try {if(inFlight)await post("/cancel?expected="+inFlight,null);}
      catch(e){message(e.message,true);}
    };
  }
  return {mount};
})();
