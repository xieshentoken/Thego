/* Display metadata never replaces the source ID used for a field request. */
"use strict";
const AnalyzerPicker=(()=>{
  const $=id=>document.getElementById(id);
  const designs=["Baseline","Problem 1","Problem 2"];
  const order=r=>designs.includes(r.design)?designs.indexOf(r.design):3;
  const studyKey=r=>JSON.stringify([r.project_id,r.case,r.study,r.imported?r.id:null]);
  const sameStudy=(a,b)=>!!a?.study&&studyKey(a)===studyKey(b);
  const linked=(a,b)=>!!a&&(a.id===b.parent||a.parent===b.id);
  const suggestion=(a,b)=>sameStudy(a,b)&&a.solver===b.solver&&a.design!==b.design&&
    order(a)<3&&order(b)<3&&!b.demo&&!b.prediction&&!b.stage.includes("-archive-")&&
    !b.parent_stage?.includes("-archive-")&&
    (b.solver==="OpenFOAM"?b.status==="Accepted":b.parent_status==="Accepted"&&b.stage==="result");
  function metrics(r){
    const m=r.summary||{};
    const entries=[];
    function add(label,value,unit,precision,scale=1,offset=0){
      if(Number.isFinite(value))entries.push([label,(value*scale+offset).toFixed(precision)+" "+unit]);
    }
    if(r.solver==="OpenFOAM"){
      add("Peak T",m.peak_K,"°C",3,1,-273.15);
      add("Pressure drop",m.pressure_Pa,"kPa",3,.001);
      add("Heat imbalance",m.energy_error,"%",3,100);
    }else{
      add("Warpage",m.warpage_um,"µm",2);
      add("Max von Mises",m.max_vm_MPa,"MPa",2);
      add("Design von Mises",m.vm_MPa,"MPa",2);
      add("Chip principal",m.principal_MPa,"MPa",2);
      add("Max displacement",m.max_um,"µm",2);
    }
    add("Diamond",m.diamond_percent,"vol%",2);
    add("Diamond volume",m.diamond_mm3,"mm³",2);
    return entries;
  }
  function groups(rows,anchor,reference,ids){
    const studies=new Map();
    for(const r of rows){
      const key=studyKey(r);
      if(!studies.has(key))studies.set(key,{first:r,designs:new Map(),count:0});
      const study=studies.get(key),name=r.design||"Imported result";
      study.count++;
      if(!study.designs.has(name))study.designs.set(name,new Map());
      const design=study.designs.get(name);
      const group=r.parent&&r.summary?.similarity?
        JSON.stringify([r.parent,r.status,r.stage,r.summary.similarity]):r.id;
      if(!design.has(group))design.set(group,[]);
      design.get(group).push(r);
    }
    const rank=r=>!anchor?0:studyKey(anchor)===studyKey(r)?0:anchor.project_id===r.project_id?1:2;
    const priority=r=>suggestion(reference,r)?0:linked(reference,r)?1:r.solver==="OpenFOAM"?2:3;
    return [...studies.values()].sort((a,b)=>rank(a.first)-rank(b.first)).map(study=>{
      const designs=[...study.designs].map(([name,buckets])=>{
        const items=[...buckets.values()];
        for(const entries of items)entries.sort((a,b)=>Number(Object.values(ids).includes(b.id))-Number(Object.values(ids).includes(a.id)));
        items.sort((a,b)=>priority(a[0])-priority(b[0]));
        return {name,items,first:items[0][0],suggested:items.some(x=>suggestion(reference,x[0]))};
      });
      designs.sort((a,b)=>Number(b.suggested)-Number(a.suggested)||order(a.first)-order(b.first));
      return {...study,designs};
    });
  }
  function filter(rows,query,project,solver){
    const terms=query.toLowerCase().trim().replace(/\b(?:problem\s*|p)([12])\b/g,"problem$1").split(/\s+/);
    return rows.filter(r=>{
      if(project&&project!==r.project_id||solver&&solver!==r.solver)return false;
      const haystack=[AnalyzerSources.title(r),AnalyzerSources.detail(r),r.alias,r.label,r.step_name,
        r.case_name,r.study,r.path,r.analysis,r.id,r.matrix,r.parent_stage,...metrics(r).flat()].join(" ").toLowerCase().replace(/\bproblem\s+([12])\b/g,"problem$1");
      return terms.every(t=>haystack.includes(t));
    });
  }
  // Use the same exact matcher as the final plots. No geometry-only inference.
  async function compatibility(send,selection,b,signal){
    const {a,regions,field,side,plane,revision}=selection;
    let revisionB,skipped=0,missing=0,compared=0,matched=0,reason="";
    for(let i=0;i<regions.length;i+=8){
      const batch=regions.slice(i,i+8);
      const result=await send("/overview",{signal,body:{a,b,regions:batch,region:batch[0],field,side,plane}});
      if(!result.revision?.b||result.revision.a!==revision||revisionB&&revisionB!==result.revision.b)
        throw Error("Results changed. Reopen the selection.");
      revisionB=result.revision.b;
      const seen=new Set();
      for(const row of result.regions){
        if(!batch.includes(row.region)||seen.has(row.region)||!row.a)throw Error("Invalid range summary.");
        seen.add(row.region);
        if(row.b){compared++;if(row.delta)matched++;}
        else missing++;
      }
      const absent=batch.length-seen.size;
      if(plane&&!result.issues.length)skipped+=absent;
      else missing+=absent;
      reason=reason||result.issues[0]||"";
    }
    if(!missing&&compared&&matched===compared)return ["Can subtract",matched+" matched · "+skipped+" outside slice"];
    if(compared&&!missing&&!matched)return ["Side by side",reason||"No exact mapping."];
    return [compared?"Partial match":"Unavailable",reason||"No common samples for this selection."];
  }
  function create({el,gallery,button,api,temporary,remove,choose,context,saved,studies}){
    let checks=new Map(),controller=new AbortController();
    function stop(){controller.abort();controller=new AbortController();checks.clear();gallery.stop();}
    function details(r){
      const panel=el("div","ra-result-details");
      panel.hidden=true;
      const dl=el("dl","ra-result-facts");
      const fact=(label,value)=>{
        if(value!=null&&value!=="")dl.append(el("dt","",label),el("dd","",String(value)));
      };
      for(const [name,value] of metrics(r))fact(name,value);
      fact("Result",r.result_kind);fact("Iteration",r.step);fact("Matrix",r.matrix);
      fact("STEP",r.step_name);fact("Saved",AnalyzerSources.readableDate(r.date));
      fact("Study",r.study);fact("Case ID",r.case);
      fact("Original name",r.label);fact("Stage",r.stage);fact("Version",r.version);
      fact("Thermal source",r.parent_stage||r.thermal_source);
      fact("Parent status",r.parent_status);fact("Parent ID",r.parent);
      fact("Analysis ID",r.analysis);fact("Result ID",r.id);
      fact("Input files",r.summary?.input_count);fact("Deck SHA-256",r.summary?.deck);
      fact("Field SHA-256",r.summary?.field_digest);
      if(typeof r.summary?.constraint==="boolean")fact("Constraint",r.summary.constraint?"Met":"Not met");
      panel.append(dl);
      if(temporary(r))return panel;
      const form=el("form","ra-alias"),input=el("input","input"),save=el("button","act sm","Save alias");
      input.maxLength=60;input.value=r.alias||"";input.placeholder="Result alias · leave blank to restore";
      input.setAttribute("aria-label","Result alias");
      const note=el("span","caption","Saved in this Thego workspace. Original files stay unchanged.");
      note.setAttribute("role","status");form.append(input,save,note);panel.append(form);
      form.onsubmit=async e=>{
        e.preventDefault();
        if(save.disabled)return;
        save.disabled=input.disabled=true;note.textContent="Saving…";
        try{
          const response=await api("/source/"+AnalyzerSources.key(r.id)+"/alias",{method:"PUT",body:{alias:input.value.trim()}});
          if(response.id!==r.id||typeof response.alias!=="string")throw Error("Alias was not confirmed.");
          saved(r.id,response.alias);input.value=response.alias;
          note.textContent=response.alias?"Alias saved.":"Original name restored.";
        }catch(error){note.textContent=error.message;}
        finally{save.disabled=input.disabled=false;}
      };
      return panel;
    }
    function entry(r,ids,ref,query,panels){
      const root=el("div","ra-result"),line=el("div","ra-result-line");
      root.dataset.result=r.id;
      const pick=el("button","ra-result-pick");
      pick.type="button";pick.title=AnalyzerSources.title(r);
      pick.setAttribute("aria-label",pick.title);
      pick.setAttribute("aria-current",String(r.id===ids.target));
      pick.onclick=()=>choose(r);
      const selected=["a","b"].filter(k=>ids[k]===r.id).join(" + ").toUpperCase();
      const recommended=suggestion(ref,r);
      const name=el("span","ra-result-name",r.design==="Baseline"?"Base":r.design?.replace("Problem ","P")||"Result");
      name.title={"Problem 1":"Min diamond","Problem 2":"Min junction T","Baseline":"Baseline"}[r.design]||r.design||"Result";
      const alias=el("span","ra-alias-name",r.alias);
      alias.dataset.aliasFor=r.id;alias.hidden=!r.alias;
      if(selected)name.append(el("span","ra-key",selected));
      const metric=metrics(r)[0];
      const value=el("span","ra-result-value",metric?metric[1]:r.step!=null?"Step "+r.step:"Open");
      const status=AnalyzerSources.status(r);
      const badge=el("span",status==="Accepted"?"ra-accepted":status==="Completed"?"ra-complete":"ra-review",status);
      pick.append(name,alias,value,badge);
      if(recommended){
        root.dataset.suggested="true";
        const note=el("span","ra-recommended","Suggested");
        note.title="Same study and solver. Check the selected field before subtracting.";
        pick.append(note);
      }
      if(r.prediction||r.stage?.includes("-archive-")||r.parent_status&&r.parent_status!=="Accepted"){
        const tag=[r.prediction||r.stage==="recheck"||r.stage?.includes("-archive-")?r.result_kind:null,
          r.parent_status&&r.parent_status!=="Accepted"?"Source · "+r.parent_status:null];
        pick.append(el("span","ra-version",tag.filter(Boolean).join(" · ")));
      }
      pick.title=[pick.title,metric?.join(" "),AnalyzerSources.detail(r)].filter(Boolean).join(" · ");
      pick.setAttribute("aria-label",pick.title);
      line.append(pick);
      const action=el("div","ra-result-action");
      if(ref&&ref.id!==r.id){
        if(linked(ref,r))action.append(el("span","ra-link-caption","Linked analysis"));
        else if(query&&query.regions.length){
          const check=el("button","ra-check-match");
          check.type="button";
          const show=([text,reason])=>{
            check.textContent=text;check.title=reason;
            check.disabled=text==="Checking…";
            check.dataset.match=text==="Can subtract"?"yes":text==="Side by side"?"side":"";
            check.setAttribute("aria-label",text+" · "+r.design+" · "+r.solver+" · "+reason);
          };
          show(checks.get(r.id)||["Check match","Check this field and selection before comparing"]);
          check.onclick=async()=>{
            const {signal}=controller;
            const result=["Checking…","Checking saved field geometry and units"];
            checks.set(r.id,result);show(result);
            let outcome;
            try{outcome=await compatibility(api,query,r.id,signal);}
            catch(error){outcome=["Retry check",error.message];}
            if(signal.aborted)return;
            checks.set(r.id,outcome);show(outcome);
            if(!check.isConnected)renderCheck(r.id,outcome);
          };
          check.setAttribute("aria-live","polite");
          check.updateMatch=show;
          action.append(check);
        }
      }
      const info=button("down","Result details · "+(r.design||r.solver)+" · "+(r.analysis||r.id).slice(0,8));
      info.setAttribute("aria-expanded","false");
      let panel;
      info.onclick=()=>{
        if(!panel){panel=details(r);panels.append(panel);}
        for(const other of panels.children)if(other!==panel){
          other.hidden=true;other.trigger.setAttribute("aria-expanded","false");
        }
        panel.trigger=info;
        panel.hidden=!panel.hidden;info.setAttribute("aria-expanded",String(!panel.hidden));
        if(!panel.hidden)panel.scrollIntoView({block:"nearest",inline:"nearest"});
      };
      line.append(info);
      if(temporary(r)){
        const del=button("remove","Remove temporary import","Remove");
        del.className="ra-remove";del.onclick=()=>remove(r);action.append(del);
      }
      root.append(line,action);
      return root;
    }
    function renderCheck(id,outcome){
      const check=$("choices").querySelector('[data-result="'+id+'"] .ra-check-match');
      if(check)check.updateMatch(outcome);
    }
    function card(study,ids,ref,query){
      const r=study.first,group=el("article","ra-study");
      const model=el("div","ra-model");
      const canvas=el("canvas");
      canvas.width=canvas.height=0;
      canvas.setAttribute("aria-hidden","true");
      const preview=r.preview&&!r.imported;
      if(preview){model.dataset.key=r.preview;model.dataset.source=r.id;}
      model.setAttribute("role","img");
      model.setAttribute("aria-label",preview?"STEP preview · "+(r.step_name||r.case):"No verified STEP preview");
      model.append(canvas,el("span","caption",preview?"Loading STEP…":"No STEP preview"));
      const head=el("div","ra-study-title");
      const name=el("strong","",r.case_name||r.label||r.case);
      name.title=name.textContent;
      const meta=[r.imported?"Temporary import":r.study?"Study "+r.study.slice(0,6):"Snapshot",
        AnalyzerSources.readableDate(r.date).replace(/:\d\d$/,"")];
      head.append(el("span","ra-project-name",r.project),name,el("span","caption",meta.filter(Boolean).join(" · ")));
      group.append(model,head);
      if(r.studyKey)group.prepend(studies.menu(r));
      const rows=study.designs.flatMap(d=>d.items.flat());
      const solvers=[...new Set(rows.map(item=>item.solver))];
      const score=s=>s===ref?.solver?0:s==="OpenFOAM"?1:2;
      solvers.sort((a,b)=>score(a)-score(b));
      const draw=(item,panels)=>entry(item,ids,ref,query,panels);
      for(const solver of solvers){
        const section=el("section","ra-solver"),grid=el("div","ra-cells"),panels=el("div","ra-panels");
        const items=rows.filter(item=>item.solver===solver);
        const labels=new Set(items.map(item=>metrics(item)[0]?.[0]).filter(Boolean));
        const heading=el("div","ra-solver-heading",solver);
        heading.append(el("span","caption",[...labels].join(" / ")));
        section.append(heading,grid,panels);
        const extra=[];
        const names=[...new Set(items.map(item=>item.design))];
        const columns=names.some(n=>designs.includes(n))?[...designs,...names.filter(n=>!designs.includes(n))]:names;
        for(const name of columns){
          const versions=items.filter(item=>item.design===name);
          if(!versions.length){
            const empty=el("span","ra-absent","—");
            empty.setAttribute("aria-label",name+" unavailable");grid.append(empty);continue;
          }
          const rank=item=>item.id===ids.target?0:[ids.a,ids.b].includes(item.id)?1:
            suggestion(ref,item)?2:item.stage?.includes("-archive-")?4:3;
          versions.sort((a,b)=>rank(a)-rank(b));
          const primary=draw(versions[0],panels);
          if(versions.length>1)primary.append(el("span","ra-version",versions[0].id.slice(0,8)));
          grid.append(primary);
          extra.push(...versions.slice(1));
        }
        if(extra.length){
          const rest=el("details","ra-similar");
          rest.open=extra.some(item=>[ids.a,ids.b].includes(item.id));
          rest.append(el("summary","",extra.length+" more "+(extra.length===1?"record":"records")));
          for(const item of extra){
            const more=el("div","ra-panels");
            rest.append(el("span","caption",AnalyzerSources.detail(item)),draw(item,more),more);
          }
          section.append(rest);
        }
        group.append(section);
      }
      return group;
    }
    function render(rows,ids,choice,subset){
      const ref=choice==="b"?rows.find(r=>r.id===ids.a):null;
      const anchor=ref||rows.find(r=>r.id===ids[choice]);
      const query=ref?context():null;
      const mode=$("choose-status").value;
      const projectRows=gallery.projects(rows,AnalyzerStudies.visible(rows,mode));
      const candidates=subset?projectRows.filter(r=>subset.has(r.id)):projectRows;
      const selected=filter(candidates,$("search").value,"",$("choose-solver").value);
      const studies=groups(selected,anchor,ref,ids);
      const results=studies.map(study=>card(study,{...ids,target:ids[choice]},ref,query));
      $("result-count").textContent=studies.length+(studies.length===1?" study":" studies")+" · "+selected.length+" of "+rows.length+" results";
      $("match-guide").hidden=!ref;
      $("match-guide").textContent=ref?["A",AnalyzerSources.shortName(ref),ref.solver,
        query?.regions.length?query.label||query.field:null,
        query?.regions.length?query.regions.length+" selected":null,query?.plane?"Slice":null].filter(Boolean).join(" · "):"";
      $("choices").replaceChildren(...(results.length?results:[el("p","caption","No matching results.")]));
    }
    return {render,stop};
  }
  return {create,metrics,filter,groups,compatibility,suggestion};
})();
