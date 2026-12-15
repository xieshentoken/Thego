/* Stage the entire selection before committing any edits to the case draft. */
const MaterialAssignment = (() => {
  function mount({find, api, library, table, current, target, assignment, editable, changed, report}) {
    const copy = find("#copy-from"), status = find("#batch-status"), issues = find("#assignment-issues");
    const undo=find("#undo-material");
    let pendingUndo=null;
    function capture(ids){
      const owner=current(), keys=["material","curves","bindings","lfa_table"];
      const before=ids.map(id=>({id,link:structuredClone(assignment(id)),part:structuredClone(target(id).part)}));
      const snapshot=()=>JSON.stringify(ids.map(id=>{
        const {part}=target(id);
        return [part.role,part.composite_model,assignment(id),...keys.map(k=>part[k])];
      }));
      return ()=>{
        const after=snapshot();
        pendingUndo=()=>{
          if(owner!==current() || !editable() || snapshot()!==after)throw Error("Material values have changed. Review the current setup.");
          for(const {id,link,part} of before){
            const next=target(id),profiles=next.cfg.plugins?.thermal_registry?.profiles;
            if(link) profiles[id]=link;else if(profiles) delete profiles[id];
            for(const k of keys) if(part[k]===undefined)delete next.part[k]; else next.part[k]=part[k];
            table.updateMaterial(id,part.material,true);
          }
          table.finishBatch();changed();status.textContent="Assignment undone";
          pendingUndo=null;undo.hidden=true;
        };
        undo.hidden=false;
      };
    }
    undo.onclick=()=>{try{pendingUndo?.();}catch(error){report(error.message);}};
    const checks = () => [...find("#step-parts").querySelectorAll(".part-check input")];
    const checked = () => checks().filter(c => c.checked).map(c => Number(c.value));
    function selection() {
      const ids = checked();
      if (!ids.length && target()?.partId != null && table.visible(target().partId)) ids.push(target().partId);
      if (!ids.length) throw Error("Select a part or check multiple rows.");
      return ids;
    }
    function count() {
      status.textContent = checked().length + " checked";
    }
    function reset() {
      pendingUndo=null;undo.hidden=true;
      issues.hidden = true;
      copy.replaceChildren(new Option("Copy from…",""));
      current()?.names.forEach((name,id) => copy.add(new Option(name,id)));
      SelectLabel.fit(copy);
      count();
    }
    find("#step-parts").addEventListener("change", count);
    find("#check-visible").onclick = () => {
      for (const c of checks()) c.checked = !c.closest("tr").hidden;
      count();
    };
    find("#uncheck-parts").onclick = () => {
      for (const c of checks()) c.checked = false;
      count();
    };
    function pick(ids, initial) {
      const original = current();
      const stamp = () => JSON.stringify(original.cfg);
      const before = stamp();
      const verify = () => {
        if (original !== current() || before !== stamp() || !editable()) throw Error("Setup changed or is busy. Select the parts again.");
      };
      verify();
      const items = ids.map(target);
      if (items.some(item => !item.part.role)) throw Error("Set the role of each selected part first.");
      library.open({
        target: items.length + " selected · " + items.slice(0,4).map(item => item.name).join(", ") + (ids.length > 4 ? " …" : ""),
        items, initial, reference: original.cfg.materials?.T_ref ?? 298.15,
        async preview(changes,confirm) {
          verify();
          const data = await api("/api/plugins/thermal_registry/assignments", {
            method:"POST",headers:{"Content-Type":"application/json"},
            body:JSON.stringify({case:original.caseName,config:original.cfg,changes,confirm})
          });
          verify();
          const expected = [...new Set(changes.map(c=>c.part))];
          if (data.results.length !== expected.length || data.results.some((r,i)=>r.part!==expected[i])) {
            throw Error("Selection changed. Preview the assignment again.");
          }
          if (!confirm) return data;
          const remember=capture(expected);
          for (const row of data.results) {
            const item = target(row.part);
            const prior=assignment(row.part),legacy={};
            for(const k of row.retained){
              if(row.bindings[k] || prior?.values?.[k]!==row.values[k] || row.values[k]==null)continue;
              const old=prior.legacy_sources?.[k];
              if(old)legacy[k]=old;
              else if(prior.profile_id)legacy[k]={profile_id:prior.profile_id,label:prior.name,T_ref_K:prior.T_ref_K};
            }
            const sources = [...new Set([...Object.values(row.bindings),...Object.values(legacy)].map(b=>b.label))];
            const last = Object.values(row.bindings).at(-1);
            StepThermalProfiles.apply(item,{assignment:{
              profile_id:last.profile_id, name:sources.join(" + "), role:item.part.role,
              ...(Object.keys(legacy).length?{legacy_sources:legacy}:{}),
              values:Object.fromEntries([...Object.keys(row.bindings),...Object.keys(legacy)].filter(k=>k in row.values).map(k=>[k,row.values[k]])),
              T_ref_K:data.reference_K, varies_with_temperature:Object.keys(row.curves).length>0
            }});
            item.part.bindings = row.bindings;
            if (Object.keys(row.curves).length) item.part.curves = row.curves;
            table.updateMaterial(row.part,row.values,true);
          }
          table.finishBatch();
          remember();changed();
          status.textContent = expected.length+" assigned · Save setup to keep changes";
          return data;
        }
      });
    }
    function choose(id,initial) {
      try { pick(id == null ? selection() : [id],initial); }
      catch (error) { report(error.message); }
    }
    find("#pick-material").onclick = () => choose();
    find("#copy-material").onclick = () => {
      try {
        if (!editable() || !copy.value) throw Error("Select a source part when setup is editable.");
        const from = target(Number(copy.value)), ids = selection().filter(id => id !== from.partId);
        if (!from.part.role || !ids.length || ids.some(id => target(id).part.role !== from.part.role ||
          target(id).part.composite_model !== from.part.composite_model)) throw Error("Choose other parts with the same role and composite model.");
        if (!window.confirm("Replace all material properties on "+ids.length+" selected parts with those of "+target(Number(copy.value)).name+"?")) return;
        const remember=capture(ids);
        const link = assignment(from.partId);
        for (const id of ids) {
          const item = target(id);
          if (link) StepThermalProfiles.apply(item,{assignment:structuredClone(link)});
          else if (assignment(id)) delete item.cfg.plugins.thermal_registry.profiles[id];
          for (const key of ["curves","lfa_table","bindings"]) {
            if (from.part[key]) item.part[key] = structuredClone(from.part[key]);
            else delete item.part[key];
          }
          table.updateMaterial(id,structuredClone(from.part.material),true);
        }
        table.finishBatch();
        remember();changed();
        status.textContent = ids.length+" copied · Save setup to keep changes";
      } catch (error) { report(error.message); }
    };
    find("#check-materials").onclick = async () => {
      const item = current();
      try {
        const body = JSON.stringify(item.cfg);
        const data = await api("/api/plugins/thermal_registry/check", {method:"POST", headers:{"Content-Type":"application/json"},body});
        if (current() !== item || body !== JSON.stringify(item.cfg)) return;
        issues.replaceChildren();
        issues.hidden = false;
        issues.append(data.ready + " / " + data.total + " complete · " + data.linked + " linked to cards");
        const solidParts=Object.entries(item.cfg.cad.parts).filter(([,part])=>part.role && part.role!=="fluid");
        const missing=solidParts.map(([id,part])=>[Number(id),["E","nu","cte"].filter(k=>!part.bindings?.[k])]).filter(([,keys])=>keys.length);
        if(solidParts.length){
          const report=document.createElement("details"),heading=document.createElement("summary");
          heading.textContent="STEP elastic properties · "+(solidParts.length-missing.length)+" / "+solidParts.length+" defined";
          report.append(heading);
          for(const [id,keys] of missing){
            const action=document.createElement("button");
            action.className="act";action.textContent=item.names.get(id)+" · Needs "+keys.join(", ");
            action.onclick=()=>table.locate(id);report.append(action);
          }
          report.append(" Review ranges and independent overrides in Thermal stress.");
          issues.append(report);
        }
        for (const row of data.issues) {
          const action = document.createElement("button");
          action.className = "act";
          action.textContent = item.names.get(row.id) + " · " + row.reason;
          action.onclick = () => table.locate(row.id);
          issues.append(action);
        }
      } catch (error) { report(error.message); }
    };
    return {choose, reset};
  }
  return {mount};
})();
