"use strict";
// Scoped to the mechanical editor. All imports are previewed against the same server parser.
const MechanicalCurves = (() => {
  const root = "/api/mechanics";
  const directional = ["E2_GPa","E3_GPa","nu13","nu23","G12_GPa","G13_GPa","G23_GPa","cte2_ppm","cte3_ppm"];
  function field(host, label, value, type="number") {
    const {el}=MaterialMatrix, box=el("label",label);
    const input=el(type==="textarea"?"textarea":"input","","input");
    if (type!=="textarea") input.type=type;
    if (type==="number") input.step="any";
    input.value=value??"";
    box.append(input); host.append(box);
    return input;
  }
  function section(host,label,open=false) {
    const {el}=MaterialMatrix, box=el("details","","tm-section"), body=el("div","","stack");
    box.open=open; box.append(el("summary",label),body); host.append(box);
    return body;
  }
  function download(csv) {
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob(["\ufeff",csv],{type:"text/csv;charset=utf-8"}));
    link.download="Thego-mechanics.csv"; link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),2000);
  }
  function series(m) {
    const curves=[];
    const groups = new Map();
    for (const r of m.rows) {
      if (!groups.has(r.fraction)) groups.set(r.fraction,[]);
      groups.get(r.fraction).push(r);
    }
    for (const [v,rows] of groups) for (const [k,label] of Object.entries(MechanicalMaterials.columns).slice(2))
      curves.push([label+(groups.size>1?" · "+(v*100)+"%":""), rows.map(r=>[r.K,r[k]])]);
    for (const k of directional) if (m.orthotropic_T?.[0]?.[k]!=null)
      curves.push([k,m.orthotropic_T.map(r=>[r.K,r[k]])]);
    for (const [k,value] of Object.entries(m.allowables||{}))
      curves.push([k+" (MPa)",value.points]);
    const hardening=new Map();
    for (const [s,e,t] of m.hardening_T||[]) {
      if (!hardening.has(t)) hardening.set(t,[]);
      hardening.get(t).push([e,s]);
    }
    for (const [t,points] of hardening) curves.push(["Flow stress (MPa) · "+t+" K",points,"Plastic strain"]);
    return curves;
  }
  function plot(host,m) {
    const {el,select}=MaterialMatrix, list=series(m);
    if (!list.length) return;
    const chosen=host.querySelector("select")?.value;
    const choices=select("Curve",list.map(([label],i)=>[String(i),label]));
    choices.value=list[chosen]?chosen:String(Math.max(0,list.findIndex(([,pairs])=>new Set(pairs.map(p=>p[1])).size>1)));
    const figure=el("div","","tm-figure"),caption=el("small");
    host.replaceChildren(choices,figure,caption);
    choices.onchange=()=>{
      const [label,points,xlabel="Temperature (K)"]=list[choices.value];
      const pairs=points.map(p=>[...p]).sort((a,b)=>a[0]-b[0]);
      figure.replaceChildren();
      if (!pairs.length || pairs.some(p=>p.length!==2 || !p.every(Number.isFinite))) {
        caption.textContent="Complete the selected curve to preview.";return;
      }
      const x=pairs.map(p=>p[0]),y=pairs.map(p=>p[1]);
      const x0=x[0],x1=x.at(-1),lo=Math.min(...y),hi=Math.max(...y);
      const fmt=v=>String(+v.toPrecision(6));
      caption.textContent=label+" · "+fmt(lo)+(hi===lo?" (fixed)":" – "+fmt(hi))+" · "+x.length+" points";
      const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
      svg.setAttribute("viewBox","0 0 460 148");svg.setAttribute("role","img");
      svg.setAttribute("aria-label",caption.textContent);
      function draw(tag,attrs,text) {
        const o=document.createElementNS(svg.namespaceURI,tag);
        for (const [k,v] of Object.entries(attrs)) o.setAttribute(k,v);
        if (text!=null) o.textContent=text;
        svg.append(o);return o;
      }
      const X=v=>x1===x0?260:86+350*(v-x0)/(x1-x0);
      const Y=v=>hi===lo?60:106-90*(v-lo)/(hi-lo);
      for(const v of new Set([lo,hi])) {
        draw("line",{x1:86,x2:436,y1:Y(v),y2:Y(v),stroke:"var(--line)"});
        draw("text",{x:80,y:Y(v)+4,"text-anchor":"end"},fmt(v));
      }
      for(const v of new Set([x0,x1])) draw("text",{x:X(v),y:125,"text-anchor":"middle"},fmt(v));
      draw("text",{x:260,y:143,"text-anchor":"middle"},xlabel);
      draw("polyline",{points:pairs.map(([u,v])=>X(u)+","+Y(v)).join(" "),fill:"none",stroke:"var(--accent)","stroke-width":2});
      for (const [u,v] of pairs) {
        const dot=draw("circle",{cx:X(u),cy:Y(v),r:2.6,fill:"var(--accent)"});
        const title=document.createElementNS(svg.namespaceURI,"title");
        title.textContent=fmt(u)+" · "+fmt(v);dot.append(title);
      }
      figure.append(svg);
    };
    choices.onchange();
  }

  function exchange(host, m, ui) {
    const {el,button}=MaterialMatrix, bar=el("div","","bar"), preview=el("div","","stack");
    const file=el("input");file.type="file";file.accept=".csv,text/csv";file.hidden=true;
    host.append(bar,file,preview);
    let seq=0;
    async function show(get) {
      const id=++seq;preview.replaceChildren();
      const {csv,coupons}=await get();
      const {cards}=await previewCsv(csv,()=>host.isConnected && seq===id);
      if (!host.isConnected || seq!==id) return;
      const title=el("strong",Object.keys(cards).length+" revisions · preview only");
      const choices=MaterialMatrix.select("Preview revision",Object.entries(cards).map(([key,c])=>[key,c.name]));
      const info=el("small"), chart=el("div","","stack"), actions=el("div","","bar");
      choices.onchange=()=>{
        const c=cards[choices.value], ts=c.rows.map(r=>r.K);
        info.textContent=[c.source,Math.min(...ts)+"–"+Math.max(...ts)+" K",
          Object.keys(c.allowables||{}).join(", ")||"No strengths"].join(" · ");
        plot(chart,c);
      };
      choices.onchange();
      preview.append(title,choices,info,chart);
      if (coupons) {
        const data=section(preview,"Cu–diamond bending tests · comparison only");
        for (const r of coupons) data.append(el("small",[r.process,100*r.fraction+"%",r.interface,r.flexural_MPa+" MPa",r.source].join(" · ")));
      }
      preview.append(actions);
      const save=button(actions,"Import all revisions",ui.guard(async()=>{
        save.disabled=true;
        try {
          const result=await post(root+"/import-csv",{csv,confirm:Object.keys(cards)});
          await ui.refresh(result.added);
        } finally {save.disabled=false;}
      }));
      button(actions,"Download CSV",()=>download(csv));
      button(actions,"Cancel",()=>{++seq;preview.replaceChildren();});
    }
    button(bar,"Material references",ui.guard(()=>show(()=>api(root+"/references"))));
    button(bar,"Import CSV",()=>{file.value="";file.click();});
    file.onchange=ui.guard(async()=>{
      const f=file.files[0]; if(!f)return;
      if(f.size>4000000)throw Error("Use a UTF-8 CSV up to 4 MB.");
      await show(async()=>({csv:new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer())}));
    });
    button(bar,"Export draft",ui.guard(async()=>download((await post(root+"/export-csv",m)).csv)));
  }

  // Previews never include a confirmation digest or perform a write.
  async function readPreview(load,current) {
    try {
      return await load();
    } catch (error) {
      if (error?.name!=="TypeError" || error.status || !current()) throw error;
      return load();
    }
  }
  const previewStack=(spec,current)=>readPreview(()=>post(root+"/laminate",spec),current);
  const previewCsv=(csv,current)=>readPreview(()=>post(root+"/import-csv",{csv}),current);
  function stack(host,ui) {
    const {el,select,button}=MaterialMatrix;
    const body=section(host,"Equivalent stack · BT / Carrier / Substrate");
    const part=select("Stack type",["BT","Carrier","Substrate"].map(n=>[n,n]));
    body.append(part,el("small","Perfect bond, flat layers. No bending coupling, failure or delamination. Use unrotated elastic revisions."));
    const source=field(body,"Stack source","","text"),temps=el("div","","bar"), layers=el("div","","stack"),actions=el("div","","bar");
    const low=field(temps,"Min K",298.15), high=field(temps,"Max K",423.15),ref=field(temps,"Reference K",298.15);
    body.append(temps,layers,actions);
    const add=()=>{
      const row=el("div","","bar");
      const revision=select("Layer revision",[["","Choose layer"],...Object.entries(ui.cards).map(([id,c])=>[id,c.name+" · "+id.slice(0,8)])]);
      revision.classList.add("tm-layer");
      row.append(revision);
      const mm=field(row,"Thickness (mm)","");
      const angle=select("Layer rotation",[["0","0°"],["90","90°"]]);
      row.append(angle);
      button(row,"Remove",()=>row.remove());
      row.data=()=>({revision:revision.value,angle:+angle.value,mm:mm.valueAsNumber});
      layers.append(row);
    };
    add();add();button(actions,"Add layer",add);
    button(actions,"Build draft",ui.guard(async()=>{
      const request=()=>({part:part.value,source:source.value,reference_K:ref.valueAsNumber,low_K:low.valueAsNumber,
        high_K:high.valueAsNumber,layers:[...layers.children].map(r=>r.data())});
      const spec=request(),original=JSON.stringify(ui.card);
      const current=()=>host.isConnected && JSON.stringify(spec)===JSON.stringify(request()) &&
        original===JSON.stringify(ui.card);
      // WebKit can reuse an expired socket. Only this read-only preview may retry.
      const result=await previewStack(spec,current);
      if (!current()) throw Error("Draft changed. Rebuild the stack.");
      if(window.confirm("Replace the editor draft with this equivalent stack? Saved revisions stay unchanged.")) ui.replace(result);
    }));
  }

  function numbers(text) {
    return text.trim().split(/\n/).map(row=>row.trim().split(/\s*,\s*|\s+/).map(v=>v===""?NaN:Number(v)));
  }
  function axes(host,m) {
    const {el,button}=MaterialMatrix;
    const body=section(host,"Local directions & temperature table",!!m.orientation);
    body.append(el("small","Enter two perpendicular material directions in STEP XYZ. Leave both blank for global axes."));
    const pair=el("div","","pair");body.append(pair);
    const first=field(pair,"Axis 1",m.orientation?.axis1?.join(", "),"text");
    const second=field(pair,"Axis 2",m.orientation?.axis2?.join(", "),"text");
    first.oninput=second.oninput=()=>{
      if (!first.value.trim()&&!second.value.trim()) delete m.orientation;
      else m.orientation={axis1:numbers(first.value)[0],axis2:numbers(second.value)[0]};
    };
    button(body,"Si axes rotated 45° about Z",()=>{
      first.value="1, 1, 0"; second.value="-1, 1, 0"; first.oninput();
    });
    const t=field(body,"K, "+directional.join(", "),(m.orthotropic_T||[]).map(row=>
      [row.K,...directional.map(k=>row[k]).filter(x=>x!=null)].join(", ")).join("\n"),"textarea");
    body.append(el("small","One line per temperature. Last two CTE columns are optional as a pair. First line supplies base values."));
    const manual=directional.map(k=>document.getElementById("tm-"+k)).filter(Boolean);
    function sync() {
      for (const input of manual) input.disabled=!!t.value.trim();
      if (!t.value.trim()) {delete m.orthotropic_T;return;}
      const keys=["K",...directional];
      m.orthotropic_T=numbers(t.value).map(values=>{
        if (![8,10].includes(values.length)) return {K:null};
        return Object.fromEntries(values.map((v,i)=>[keys[i],v]));
      });
      const base={...m.orthotropic_T[0]};delete base.K;
      for (const k of directional) {
        const input=document.getElementById("tm-"+k);
        if (input) input.value=base[k]??"";
        if (base[k]!=null) m.orthotropic[k]=base[k]; else delete m.orthotropic[k];
      }
    }
    t.oninput=sync;sync();
  }

  function evidence(host,m) {
    const {el,button}=MaterialMatrix;
    const body=section(host,"Sources, grades & temperature bounds");
    body.append(el("small","A · matched test   B · matching specification   C · literature proxy   D · estimate. C and D are for sensitivity only."));
    const rows=el("div","","stack");body.append(rows);
    function render() {
      rows.replaceChildren();
      for (const [k,item] of Object.entries(m.evidence||{})) {
        const sub=section(rows,k+" · "+item.grade+" · "+item.valid_K.join("–")+" K");
        const controls=el("div","","bar");sub.append(controls);
        const grade=MaterialMatrix.select("Grade "+k,["A","B","C","D"].map(x=>[x,x]));grade.value=item.grade;
        controls.append(grade);
        const low=field(controls,"Minimum K",item.valid_K[0]),high=field(controls,"Maximum K",item.valid_K[1]);
        const source=field(sub,"Property source",item.source,"textarea"),condition=field(sub,"Condition",item.condition,"text");
        const update=()=>{
          Object.assign(item,{grade:grade.value,valid_K:[low.valueAsNumber,high.valueAsNumber],
            source:source.value,condition:condition.value});
          sub.previousSibling.textContent=k+" · "+item.grade+" · "+item.valid_K.join("–")+" K";
        };
        for(const f of [grade,low,high,source,condition])f.oninput=update;
        button(sub,"Remove evidence",()=>{delete m.evidence[k];render();});
      }
    }
    render();
    button(body,"Add missing property sources",()=>{
      m.evidence ||= {};
      const keys=["E_GPa","nu","cte_ppm",...Object.keys(m.allowables||{}),
        ...Object.keys(m.orthotropic||{}).filter(k=>m.orthotropic[k]!=null)];
      if(m.hardening_T?.length || m.plastic.length)keys.push("hardening");
      for(const k of keys) {
        const limit=m.allowables?.[k];
        const ts=limit?limit.valid_K||limit.points.map(p=>p[0]):
          k==="hardening"&&m.hardening_T?.length?m.hardening_T.map(p=>p[2]):m.rows.map(r=>r.K);
        m.evidence[k]||={grade:"D",valid_K:[Math.min(...ts),Math.max(...ts)],source:limit?.source||m.source,condition:""};
      }
      render();
    });
  }
  function mount(host,ui) {
    const m=ui.card;
    if (ui.library) {exchange(host,m,ui);stack(host,ui);}
    const chart=section(host,"Property curves"+(m.converted_reference_K?" · reference "+m.converted_reference_K+" K":""),!!m.name);
    const draw=()=>plot(chart,m);
    draw();
    const panel=host.closest("#tm-panel");
    panel.oninput=e=>{if (!host.contains(e.target) || e.target.nodeName==="TEXTAREA")draw();};
    if (m.orthotropic) axes(host,m);
    evidence(host,m);
    if (!m.norton&&!m.orthotropic) {
      const plastic=section(document.getElementById("tm-limits"),"Temperature-dependent hardening",!!m.hardening_T?.length);
      plastic.append(MaterialMatrix.el("small","True stress (MPa), equivalent plastic strain, K. Start at zero strain for each temperature. Clear fixed hardening before use."));
      const box=field(plastic,"Plastic flow curves",(m.hardening_T||[]).map(row=>row.join(", ")).join("\n"),"textarea");
      box.oninput=()=>{if(box.value.trim())m.hardening_T=numbers(box.value);else delete m.hardening_T;};
    }
  }
  function assessment(metrics,settings,title,table) {
    const rows=[], assessed=new Set();
    const show=value=>Number.isFinite(value)?Number(value.toPrecision(5)).toString():"—";
    for(const [id,m] of Object.entries(settings.materials)) {
      const part=id+" · "+m.name, checks=Object.entries(metrics.strength_checks?.[id]||{});
      if (!checks.length) {
        rows.push([part, m.strength_MPa?"Legacy reference only":"Not calibrated",...Array(7).fill("—")]);
        continue;
      }
      for(const [kind,r] of checks) {
        const known=Number.isFinite(r.ratio)&&Number.isFinite(r.limit_MPa);
        const status=!known?(r.reason||"Legacy · review limits"):
          (settings.basis==="demo"||r.estimated?"Screening":"Reference")+(r.ratio>=1?" · at/over limit":"");
        if (known) assessed.add(id);
        rows.push([part,kind+" · "+status,show(r.demand_MPa),show(r.limit_MPa),
          known?show(100*r.ratio):"—",known?show(r.factor):"—",r.element??"—",show(r.temperature_K),
          r.xyz_mm?.map(show).join(", ")||"—"]);
      }
    }
    return '<details class="tm-section tm-assessment"><summary>'+title+' · '+assessed.size+' / '+
      Object.keys(settings.materials).length+' solids with a covered criterion</summary>'+
      '<p class="caution">Final load only. Factor = limit / demand. Missing criteria, demonstration constraints and estimates cannot demonstrate safety.</p>'+
      '<div class="property-scroll" tabindex="0">'+table(["Solid · material","Criterion","MPa","Limit MPa","Use %","Factor","Element","K","XYZ mm"],rows)+'</div></details>';
  }
  return {mount, series, directional, assessment, previewStack, previewCsv};
})();
