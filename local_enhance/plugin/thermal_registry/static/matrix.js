/* One row per target. Build a sparse change set and confirm the server preview. */
const MaterialMatrix = (() => {
  const el = (tag,text,cls) => Object.assign(document.createElement(tag),{textContent:text||"",className:cls||""});
  function select(title,options){
    const s=el("select","","select");
    s.setAttribute("aria-label",title);
    for(const [value,label] of options) s.add(new Option(label,value));
    return s;
  }
  function button(parent,text,action){
    const b=el("button",text,"act"); b.onclick=action; parent.append(b); return b;
  }
  function dialog(title,id){
    const d=el("dialog","","case-dialog library prop-dialog");
    d.id=id; d.setAttribute("aria-label",title);
    const header=el("header","","lib-row");
    header.append(el("h2",title)); button(header,"Close",()=>d.close());
    d.append(header); d.onclose=()=>d.remove();
    document.body.append(d);d.showModal();return d;
  }
  function definitions(card){
    const d={...card.properties,...card.laws};
    for(const [k,value] of Object.entries(card.extra||{})) d[k==="viscosity_Pa_s"?"mu":k]={kind:"constant",value};
    if(card.plastic?.length)d.plastic={kind:card.plastic.some(p=>p[0]!=null)?"hardening":"constant",value:"Hardening"};
    return d;
  }
  function open(picker,cards,lib,recipe=false){
    const d=dialog("Review assignment","property-matrix"), bar=el("div","","lib-row");
    const headerBar=d.querySelector("header");
    const detail=button(headerBar,"Part view",()=>{
      const stacked=d.classList.toggle("by-part");detail.textContent=stacked?"Table":"Part view";
    });
    detail.classList.add("mobile-view");
    if(window.matchMedia("(max-width:640px)").matches)detail.click();
    const list=el("div","","lib-scroll"), table=el("table"), header=table.createTHead().insertRow();
    const footer=el("footer"), report=el("div","","prop-report"), actions=el("div","","lib-row");
    const priority=k=>({k:1,rho:2,cp:3,mu:4,E:5,nu:6,cte:7})[k]||8;
    const keys=[...new Set(cards.flatMap(c=>Object.keys(definitions(c))))].sort((a,b)=>priority(a)-priority(b));
    const all=[], rows=[], masters=[];
    const count=el("span"), search=el("input","","input");
    search.type="search"; search.placeholder="Filter selected parts";
    const filter=select("Show rows",[["","All rows"],["changed","Changes only"],["conflict","Conflicts only"]]);
    const temp=el("input","","input");temp.type="number";temp.min=0;temp.step="any";temp.value=picker.reference;
    temp.setAttribute("aria-label","Sample temperature K");
    const axes=el("input");axes.type="checkbox";
    const label=el("label","");label.append(axes," Replace directional overrides");
    const effective=el("input");effective.type="checkbox";
    const remove=el("label");remove.append(effective," Replace matching effective grids with constituents");
    let token=null,busy=false;
    const clear=()=>{token=null;apply.disabled=true;report.textContent="";};
    function update(){
      clear();
      for(const row of rows) {
        const cells=row.cells.filter(c=>c.mode.value!=="keep");
        row.tr.hidden=!row.item.name.toLowerCase().includes(search.value.toLowerCase()) ||
          filter.value==="changed"&&!cells.length || filter.value==="conflict"&&!row.conflict;
      }
      for(const {box,key} of masters){
        const group=all.filter(c=>!c.row.tr.hidden && c.key===key && !c.mode.disabled);
        const n=group.filter(c=>c.mode.value!=="keep").length;
        box.checked=n>0 && n===group.length;box.indeterminate=n>0&&n<group.length;box.disabled=!group.length;
      }
      count.textContent=rows.length+" parts · "+rows.filter(r=>r.tr.hidden).length+" hidden · "+
        all.filter(c=>c.mode.value!=="keep").length+" changes including hidden";
    }
    function batch(mode,group=all){
      for(const c of group){
        if(c.row.tr.hidden||c.mode.disabled) continue;
        const fixed=c.law.kind==="constant";
        if(mode==="constant"&&!fixed || mode==="vary"&&(fixed||!c.mode.querySelector('option[value="vary"]'))) continue;
        c.mode.value=mode==="sample"?(fixed?"constant":c.key==="plastic"?"vary":"freeze"):mode;
        c.at.hidden=c.mode.value!=="freeze"; c.at.value=temp.value;
      }
      update();
    }
    bar.append(search,filter,el("span","Sample K"),temp);
    button(bar,"Thermal + elastic",()=>{
      for(const row of rows){
        if(row.tr.hidden)continue;
        const keys=row.cells.filter(c=>!c.mode.disabled && ["k","rho","cp","mu","E","nu","cte"].includes(c.key));
        for(const c of keys){
          const design=row.item.part.role==="heatsink",mechanical=["E","nu","cte"].includes(c.key);
          if(design&&(mechanical?row.location.value!=="effective":
            (row.location.value==="effective")!==!!c.law?.grid?.length))continue;
          c.mode.value=c.law.kind==="constant"?"constant":"vary";c.at.hidden=true;
        }
      }
      update();
    }).title="Select compatible heat and elastic properties for visible parts. Review before applying.";
    button(bar,"Visible constants",()=>batch("constant"));
    button(bar,"Visible at K",()=>batch("sample"));
    button(bar,"Visible curves",()=>batch("vary"));
    button(bar,"Clear visible",()=>batch("keep"));
    if(picker.items.some(i=>["kx","ky","kz"].some(k=>k in i.part.material)))bar.append(label);
    if(picker.items.some(i=>Object.keys(i.part.bindings||{}).some(k=>k.startsWith("effective_"))))bar.append(remove);
    header.append(el("th","Part / material"));
    for(const key of keys){
      const h=el("th"),box=el("input"); box.type="checkbox";box.setAttribute("aria-label","Apply "+key+" to visible");
      box.onchange=()=>batch(box.checked?"sample":"keep",all.filter(c=>c.key===key));
      masters.push({box,key});h.append(box," "+key);header.append(h);
    }
    const body=table.createTBody();
    const targets=picker.items.flatMap(item=>recipe?["matrix","filler","effective"].map((loc,i)=>({item,loc,only:cards[i]})):[{item}]);
    for(const {item,loc,only} of targets){
      const tr=body.insertRow(), name=tr.insertCell();
      const choices=(only?[only]:cards).filter(c=>(item.part.role==="fluid")===(c.kind==="fluid"));
      const card=select(item.name+" material",choices.map(c=>[c.id,c.name]));
      const location=select(item.name+" location",[["matrix","Matrix"],["filler","Filler"],["effective","Effective"]]);
      const concentration=el("input","","input");
      concentration.type="number";concentration.step="any";concentration.min=0;concentration.max=1;
      concentration.setAttribute("aria-label",item.name+" concentration");concentration.oninput=update;
      const row={tr,item,card,cells:[],concentration,location,conflict:!choices.length};rows.push(row);
      name.append(el("strong",item.name),el("small",item.part.role));
      if(choices.length) name.append(card); else name.append("No matching phase");
      if(item.part.role==="heatsink") name.append(location);
      if(!loc && item.part.role==="heatsink" && choices.length===1 &&
          choices[0].laws?.E && !definitions(choices[0]).k)location.value="effective";
      if(loc){location.value=loc;location.disabled=card.disabled=true;}
      name.append(concentration);
      button(name,"Use row at K",()=>batch("sample",row.cells));
      for(const key of keys){
        const td=tr.insertCell(),mode=select(item.name+" "+key,[]), at=el("input","","input"),old=el("small");
        at.type="number";at.step="any";at.min=0;at.setAttribute("aria-label",item.name+" "+key+" K");
        mode.onchange=()=>{at.hidden=mode.value!=="freeze";update();};at.oninput=update;
        td.dataset.property=key;td.append(old,mode,at);
        const cell={key,mode,at,row,old};all.push(cell);row.cells.push(cell);
      }
      function render(){
        const source=choices.find(c=>c.id===card.value);
        const laws=source?definitions(source):{};
        const dim=Object.values(laws).find(l=>l.axis && l.axis!=="fraction")?.axis;
        concentration.hidden=!dim;
        concentration.placeholder=dim==="mass_fraction"?"Mass fraction 0–1":"Volume fraction 0–1";
        for(const c of row.cells){
          const {key,mode,at}=c, law=c.law=laws[key];
          let dest=key==="mu"?"viscosity_Pa_s":key;
          if(item.part.role==="heatsink"&&["k","rho","cp"].includes(key))dest=location.value==="effective"?"effective_"+key:key+(location.value==="matrix"?"_Cu":"_d");
          const binding=item.part.bindings?.[dest];
          c.old.textContent=(item.part.material[dest]??"—")+" · "+(binding?.mode||(item.part.curves?.[dest]?"vary":"manual"));
          if(binding) c.old.textContent+=" · "+binding.label+" ("+binding.profile_id.slice(0,8)+")";
          mode.replaceChildren(new Option(law?"Keep":"Unavailable","keep"));mode.disabled=!law;
          at.value=temp.value;at.hidden=true;
          if(!law) continue;
          if(item.part.role==="heatsink" && ["E","nu","cte","strength","plastic"].includes(key) && location.value!=="effective"){
            mode.disabled=true;mode.options[0].text="Use Effective";continue;
          }
          if(["G","bulk","tensile","yield","psat","beta","boiling","freezing","nu_kin"].includes(key)){
            mode.disabled=true;mode.options[0].text="Reference only";continue;
          }
          if(law.only_fraction!=null)c.old.textContent+=" · source Vd "+law.only_fraction+" only";
          if(law.kind==="constant") {mode.add(new Option("Constant","constant"));mode.title=String(law.value);}
          else {
            if(key!=="plastic")mode.add(new Option("Freeze at K","freeze"));
            if(!["strength","kx","ky","kz","R_dc","R_contact","d_um","emissivity","thickness_mm"].includes(key)) mode.add(new Option("Vary with T","vary"));
            mode.title=law.kind+" · "+(law.range_K||[law.points?.[0]?.[0],law.points?.at(-1)?.[0]]).join("–")+" K";
          }
        }
      }
      card.onchange=location.onchange=()=>{render();update();};render();
    }
    function changes(){
      return rows.flatMap(row=>{
        const fields={};
        for(const {key,mode,at} of row.cells){
          if(mode.value!=="keep")fields[key]={mode:mode.value,...(mode.value==="freeze"?{at_K:Number(at.value)}:{})};
        }
        return Object.keys(fields).length?[{part:row.item.partId,profile_id:row.card.value,
          concentration:!row.concentration.hidden && row.concentration.value!==""?Number(row.concentration.value):null,
          location:row.item.part.role==="heatsink"?row.location.value:"body",fields,replace_axes:axes.checked,replace_effective:effective.checked}]:[];
      });
    }
    async function submit(commit){
      if(busy||commit&&!token)return;
      busy=true;d.inert=true;
      try{
        const edits=changes();
        if(!edits.length) throw Error("Select properties to apply.");
        const result=await picker.preview(edits,commit?token:undefined);
        if(commit){d.close();lib.close();return;}
        report.replaceChildren();
        for(const r of result.results){
          const row=rows.find(row=>row.item.partId===r.part);
          const lines=r.changes.map(x=>x.field+" · "+(x.before??"—")+" ("+x.previous+") → "+x.after+" "+x.unit+
            " · "+x.mode+(x.at_K?" @ "+x.at_K+" K":x.range_K?" "+x.range_K.join("–")+" K":"")+" · "+x.source+" · "+x.stage+(x.conversion?" · "+x.conversion:""));
          if(r.removed.length)lines.push("Remove "+r.removed.join(", "));
          if(r.retained.length)lines.push("Keep "+r.retained.join(", "));
          report.append(el("p",row.item.name+"\n"+lines.join("\n")));
        }
        token=result.confirm;apply.disabled=false;
      }catch(err){
        clear();report.textContent=err.message;
        for(const row of rows)row.conflict=!row.card.value||err.message.includes("Solid "+row.item.partId+" ");
      }finally{busy=false;d.inert=false;}
    }
    search.oninput=filter.onchange=axes.onchange=effective.onchange=update;
    actions.append(count);button(actions,"Preview changes",()=>submit(false));
    const apply=button(actions,"Apply material",()=>submit(true));apply.classList.add("primary");
    report.setAttribute("role","status");d.oncancel=e=>{if(busy)e.preventDefault();};
    list.append(table);footer.append(report,actions);d.append(bar,list,footer);update();
  }
  return {open,dialog,definitions,el,button,select};
})();
