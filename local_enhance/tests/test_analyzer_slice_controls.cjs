"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const source=name=>fs.readFileSync(path.join(__dirname,"../gui/static",name),"utf8");

function controls(){
  const nodes={},calls=[];
  function node(dataset={}){
    return {dataset,style:{},validity:{},value:"",attrs:{},offsetHeight:320,
      setAttribute(k,v){this.attrs[k]=v;},toggleAttribute(k,v){this.attrs[k]=v;},
      setCustomValidity(reason){this.error=reason;},reportValidity(){this.reported=true;},
      get valueAsNumber(){return this.value===""?NaN:Number(this.value);},
      getBoundingClientRect(){return {bottom:150};},focus(){this.focused=true;},closest(){return null;}};
  }
  for(const [,id] of source("analyzer.html").matchAll(/ id="([\w-]+)"/g))nodes[id]=node();
  nodes["slice-panel"].hidden=true;
  const view=["2d","3d","context"].map(sliceMode=>node({sliceMode}));
  nodes["slice-modes"].querySelectorAll=()=>view;
  const doc={getElementById:id=>nodes[id],addEventListener(){},querySelector(){return null;}};
  const context=vm.createContext({document:doc,window:{innerWidth:1440,innerHeight:900,addEventListener(){}},
    ResizeObserver:class{observe(){}}});
  for(const file of ["analyzer_data.js","analyzer_slice_session.js","analyzer_slice.js"])
    vm.runInContext(source(file),context,{filename:file});
  const panel=vm.runInContext("AnalyzerSlice",context).bind(Object.fromEntries(
    ["preview","apply","mode","vectorMode","opacity","flip","pick","arrows"].map(key=>
      [key,value=>calls.push([key,Array.isArray(value)?Array.from(value):value])])));
  const state={available:true,plane:null,mode:"2d",box:{lo:[-15,-2,2.205],hi:[1,8,2.275]},
    opacity:.15,vectors:true,arrows:true,vectorMode:"plane"};
  const sync=changes=>panel.sync(Object.assign(state,changes));
  sync();nodes.cut.onclick();
  return {nodes,calls,sync,view,submit:()=>nodes["slice-form"].onsubmit({preventDefault(){}})};
}

test("slice slider previews locally, commits on release and retains the draft across redraws",()=>{
  const {nodes:n,calls,sync}=controls();
  assert.equal(n.plane.value,"z");
  assert.equal(n.offset.valueAsNumber,2.24);
  const slider=n["slice-range"];
  assert.deepEqual([+slider.min,+slider.max],[2.205,2.275]);
  slider.value=2.23;slider.oninput();
  slider.value=2.231;slider.oninput();
  sync({arrows:false});
  assert.equal(n.offset.valueAsNumber,2.231);
  assert.deepEqual(calls,[["preview",[0,0,1,2.23]],["preview",[0,0,1,2.231]]]);
  slider.onchange();
  assert.deepEqual(calls.slice(-2),[["preview",null],["apply",[0,0,1,2.231]]]);
  sync({plane:[0,0,1,2.231]});
  slider.value=2.25;slider.oninput();slider.onpointercancel();
  assert.equal(n.offset.valueAsNumber,2.231);
  assert.equal(calls.filter(c=>c[0]==="apply").length,1);
  n["slice-plus"].onclick();
  assert.ok(calls.at(-1)[1][3]>2.231&&calls.at(-1)[1][3]<2.232);
});

test("XY, XZ and YZ use physical coordinates and custom normals remain signed",()=>{
  const {nodes:n,calls,submit}=controls();
  for(const [axis,plane] of [["x",[1,0,0,-7]],["y",[0,1,0,3]],["z",[0,0,1,2.24]]]){
    n.plane.value=axis;n.plane.onchange();submit();
    assert.deepEqual(calls.at(-1),["apply",plane]);
  }
  n.plane.value="custom";n.plane.onchange();
  n.nx.value=0;n.ny.value=0;n.nz.value=0;n.nz.oninput();
  calls.length=0;submit();
  assert.ok(n.nx.error);
  assert.equal(calls.length,0);
  n.nx.value=-3;n.nz.value=4;n.nx.oninput();
  assert.equal(n.nx.error,"");
  n.offset.value=-.123456789;n.offset.oninput();submit();
  assert.deepEqual(calls.at(-1),["apply",[-.6,0,.8,-.123456789]]);
  n["slice-pick"].onclick();
  assert.deepEqual(calls.at(-1),["pick",[-.6,0,.8]]);
  assert.ok(n["slice-panel"].hidden);
});

test("mode, background and vector changes are independent of sampling and Close differs from Off",()=>{
  const {nodes:n,calls,sync,view}=controls();
  sync({plane:[0,0,1,2.24]});
  assert.equal(n["slice-vectors"].hidden,false);
  view[2].onclick();sync({mode:"context"});
  assert.equal(n["slice-background"].hidden,false);
  assert.equal(n["slice-opacity-value"].textContent,"15%");
  n["slice-opacity"].value=26;n["slice-opacity"].oninput();
  assert.equal(n["slice-opacity-value"].textContent,"26%");
  n["slice-vector-mode"].value="normal";n["slice-vector-mode"].onchange();
  n["slice-arrows"].checked=false;n["slice-arrows"].onchange();
  n["slice-close"].onclick();
  assert.deepEqual(calls,[["mode","context"],["opacity",.26],["vectorMode","normal"],["arrows",false]]);
  n.cut.onclick();sync({vectors:false});
  assert.ok(n["slice-vectors"].hidden);
  n["slice-off"].onclick();
  assert.deepEqual(calls.at(-1),["apply",null]);
  sync({available:false,plane:null});
  assert.ok(n.cut.hidden&&n["slice-panel"].hidden);
});
