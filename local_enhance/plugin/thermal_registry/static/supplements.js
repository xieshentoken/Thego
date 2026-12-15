/* Review a source before opening a new, unsaved draft. No project mutations. */
const MaterialSupplements=(()=>{
  const base="/api/plugins/thermal_registry/library/";
  async function open(api,cards,selected){
    const refs=await api(base+"references");
    const {dialog,el,select,button}=MaterialMatrix;
    const d=dialog("Material references","mc-reference");
    const panel=el("div","","prop-editor"),foot=el("footer","","lib-row"),note=el("div","","prop-report");
    const choice=select("Reference", [["mix","Copper / diamond · Estimate"],...refs.map((c,i)=>[String(i),c.name])]);
    const controls=el("div","","mc-inputs"),description=el("p"),table=el("div","","lib-scroll");
    panel.append(choice,controls,description,table,note);d.append(panel,foot);
    const bulk=cards.filter(c=>c.kind==="solid" && ["E","nu","cte"].every(k=>
      c.laws?.[k] && !c.laws[k].grid?.length && c.laws[k].only_fraction==null));
    function field(label,control){
      const group=el("label",label);group.append(control);controls.append(group);
      return control;
    }
    function material(label){
      return field(label,select(label,[["","Choose a revision"],...bulk.map(c=>[c.id,c.name+" · "+c.id.slice(0,8)])]));
    }
    function temperature(label,value){
      const i=el("input","","input");i.type="number";i.step="any";i.min=0;i.value=value;
      return field(label,i);
    }
    const matrix=material("Copper matrix"),particle=material("Diamond · bulk insert and particles");
    const low=temperature("Min K",293.15),high=temperature("Max K",423.15),zero=temperature("Stress-free K",293.15);
    let draft=null;
    const preview=button(foot,"Preview grid",async()=>{
      const request={matrix:matrix.value,particle:particle.value,low:low.valueAsNumber,high:high.valueAsNumber,zero:zero.valueAsNumber};
      if(!request.matrix||!request.particle){note.textContent="Choose both constituent revisions.";return;}
      d.inert=true;
      try{
        const card=await api(base+"composite",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(request)});
        const data=el("table"),head=data.createTHead().insertRow(),body=data.createTBody();
        for(const label of ["Vd","E · GPa","ν","CTE · ppm/K"])head.append(el("th",label));
        for(const [i,[t,v]] of card.laws.E.grid.entries()){
          if(t!==request.zero)continue;
          const row=body.insertRow();
          row.insertCell().textContent=v===1?"100% · insert":Math.round(100*v)+"%";
          for(const key of ["E","nu","cte"])row.insertCell().textContent=String(+card.laws[key].grid[i][2].toPrecision(6));
        }
        table.replaceChildren(data);
        note.textContent="Shown at "+request.zero+" K · "+card.laws.E.grid.length+" rows per property. Apply as Effective on a design solid.";
        draft=card;edit.disabled=false;
      }catch(e){note.textContent=e.message;edit.disabled=true;draft=null;}
      finally{d.inert=false;}
    });
    const target=cards.find(c=>c.id===selected?.id && c.kind==="solid" && c.schema_version===3 &&
      !c.laws?.R_contact && !c.laws?.k_d && !c.laws?.v_sample && !c.laws?.E?.composite_max);
    const merge=button(foot,"Supplement selection",async()=>{
      if(!draft||!target)return;
      const keys=["E","nu","cte"],added=keys.filter(k=>!target.laws?.[k]);
      if(!added.length || !window.confirm("Add "+added.join(", ")+" from "+draft.name+" to a new revision of "+target.name+"? Check grade and assumptions. Existing properties stay unchanged."))return;
      const laws={...target.laws};
      for(const k of added)laws[k]=draft.laws[k];
      try{
        await MaterialEditor.open(api,{...target,laws,name:(target.name.slice(0,142)+" · Reference")});
        d.close();
      }catch(e){note.textContent=e.message;}
    });
    const edit=button(foot,"Open draft",async()=>{
      if(!draft)return;
      try{await MaterialEditor.open(api,draft);d.close();}
      catch(e){note.textContent=e.message;}
    });
    edit.classList.add("primary");
    function reset(){
      const mix=choice.value==="mix";
      table.replaceChildren();draft=mix?null:refs[Number(choice.value)];
      preview.hidden=controls.hidden=!mix;
      description.textContent=mix?
        "Isotropic Mori–Tanaka / Levin estimate · 0–80% bonded spheres and an independent 100% insert. Check constituent grades. Prefer measured grids, especially at high loading.":
        draft.description;
      note.textContent=mix?"Preview only. Import measured grids via Import CSV → Table templates.":draft.evidence;
      if(draft)MaterialCoverage.details(table,draft,draft.laws);
      merge.hidden=!target || !draft || !["E","nu","cte"].some(k=>!target.laws?.[k]);
      if(!merge.hidden)merge.title="Add missing elastic properties to "+target.name;
      edit.disabled=!draft;
    }
    controls.oninput=choice.onchange=reset;reset();
  }
  return {open};
})();
