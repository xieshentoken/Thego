/* Local browsing only. Never switch the workbench's project or current case. */
"use strict";
const AnalyzerGallery=(()=>{
  const $=id=>document.getElementById(id);
  const project=r=>r.imported?"@import":r.project_id||"@local";
  function create({el,options,update}){
    const previews=AnalyzerPreviews.create();
    const root=$("choices"),bar=$("choose-project"),more=$("more-projects");
    let current="",layout="grid",position=0;
    function reset(anchor,subset,all=false){
      let previous="";
      try{previous=localStorage.getItem("cw-last-project")||"";}catch{}
      if(all)current="";
      else if(subset)current=new Set(subset.map(project)).size===1?project(subset[0]):"";
      else if(anchor)current=anchor.imported?"@import":anchor.project_id||"";
      else current=previous;
      $("choose-solver").value="";
    }
    function select(id){
      current=id;update();
      const selected=bar.querySelector("[aria-pressed=true]");
      selected?.focus({preventScroll:true});reveal();
    }
    function reveal(){
      more.hidden=true;
      more.hidden=bar.scrollWidth<=bar.clientWidth+1;
      const selected=bar.querySelector("[aria-pressed=true]");
      if(selected)selected.scrollIntoView({inline:"nearest",block:"nearest"});
    }
    function projects(rows,visible=rows){
      const counts=new Map(),names=new Map();
      for(const row of rows){
        const key=project(row);
        counts.set(key,0);
        names.set(key,row.imported?"Imported":row.project||"Local");
      }
      for(const r of visible)counts.set(project(r),counts.get(project(r))+1);
      if(!counts.has(current))current="";
      const entries=[["","All"],...[...names].sort((a,b)=>a[1].localeCompare(b[1]))];
      bar.replaceChildren(...entries.map(([id,name])=>{
        const b=el("button","",name);
        b.type="button";b.title=name;
        b.setAttribute("aria-pressed",String(id===current));
        b.append(el("span","",counts.get(id)??visible.length));
        b.setAttribute("aria-label",name+" · "+(counts.get(id)??visible.length)+" results");
        b.onclick=()=>select(id);
        return b;
      }));
      options(more,[["@more","More",true],...entries],"@more");
      more.value="@more";more.title="All project filters";
      return current?visible.filter(r=>project(r)===current):visible;
    }
    function sync(){
      const cards=root.children;
      if(layout!=="gallery"||!cards.length)return;
      const center=root.scrollLeft+root.clientWidth/2;
      let dist=Infinity;
      for(let i=0;i<cards.length;i++){
        const d=Math.abs(cards[i].offsetLeft+cards[i].offsetWidth/2-center);
        if(d<dist){dist=d;position=i;}
      }
      $("gallery-position").textContent=(position+1)+" / "+cards.length;
      $("study-prev").disabled=!position;
      $("study-next").disabled=position===cards.length-1;
      for(let i=0;i<cards.length;i++)cards[i].toggleAttribute("data-center",i===position);
    }
    function move(delta){
      const card=root.children[position+delta];
      if(card)root.scrollTo({left:card.offsetLeft+(card.offsetWidth-root.clientWidth)/2,
        behavior:matchMedia("(prefers-reduced-motion:reduce)").matches?"instant":"smooth"});
    }
    function switchTo(mode){
      if(layout===mode)return;
      const card=layout==="gallery"?root.children[position]:
        Array.from(root.children).find(n=>n.offsetTop+n.offsetHeight>root.scrollTop);
      layout=mode;root.dataset.layout=mode;
      for(const id of ["grid","gallery"])$("study-"+id).setAttribute("aria-pressed",String(id===mode));
      show();
      if(card&&mode==="grid")root.scrollTop=Math.max(0,card.offsetTop-20);
      else if(card){root.scrollLeft=card.offsetLeft+(card.offsetWidth-root.clientWidth)/2;sync();}
      root.focus({preventScroll:true});
    }
    function show(){
      position=0;root.scrollTop=root.scrollLeft=0;
      $("gallery-step").hidden=layout!=="gallery"||!root.querySelector(".ra-study");
      reveal();sync();previews.watch(root);
    }
    more.onchange=()=>select(more.value);
    $("study-grid").onclick=()=>switchTo("grid");
    $("study-gallery").onclick=()=>switchTo("gallery");
    $("study-prev").onclick=()=>move(-1);
    $("study-next").onclick=()=>move(1);
    root.onscroll=sync;
    $("chooser").addEventListener("keydown",e=>{
      if(layout!=="gallery"||e.target.closest("input,select,.ra-projects")||e.altKey||e.ctrlKey||e.metaKey)return;
      if(["ArrowLeft","ArrowRight"].includes(e.key)){
        e.preventDefault();move(e.key==="ArrowLeft"?-1:1);
      }
    });
    new ResizeObserver(()=>{if($("chooser").open){reveal();sync();}}).observe(root);
    return {reset,projects,show,stop:previews.stop};
  }
  return {create};
})();
