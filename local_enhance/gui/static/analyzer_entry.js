/* Links carry the selected case and record, never a mutable "latest" pointer. */
"use strict";
globalThis.ThegoAnalyzer = (() => {
  let last="", serial=0, checked=0;
  function url(row, stage) {
    const args = new URLSearchParams({case:row.case});
    if (row.path) args.set("path",row.path);
    if (stage) args.set("stage",stage);
    return "/analyzer?"+args;
  }
  function link(row, stage) {
    const a=document.createElement("a");
    a.target="_blank";
    a.rel="noopener";
    a.href=url(row,stage);
    a.textContent="Analyze ↗";
    a.className="act sm";
    a.dataset.runAction="analyze";
    return a;
  }
  async function refresh(name,checkpoint,force=false) {
    const entry=document.getElementById("analyzer-open");
    if(!entry)return;
    const path=checkpoint?.case===name?checkpoint.path:null;
    const identity=JSON.stringify([name,path]);
    if(!force&&last===identity&&Date.now()-checked<10000)return;
    if(last!==identity)entry.hidden=true;
    last=identity;
    checked=Date.now();
    const id=++serial;
    if(!name)return;
    try {
      const res=await fetch("/api/analyzer/sources",{cache:"no-store"});
      if(!res.ok)throw Error("Unavailable result catalog.");
      const rows=(await res.json()).filter(r=>!r.imported&&r.case===name&&(!path||r.path===path));
      if(serial!==id)return;
      entry.hidden=!rows.length;
      entry.href=rows.length===1?"/analyzer?source="+encodeURIComponent(rows[0].id):url({case:name,path});
    }catch(error){
      if(serial===id)entry.hidden=true;
      console.warn("Analyzer catalog",error);
    }
  }
  return {refresh,url,link};
})();
