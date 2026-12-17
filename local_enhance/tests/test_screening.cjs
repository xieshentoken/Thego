const {test} = require("node:test");
const assert = require("node:assert/strict");
const {compare} = require("../gui/static/screening_worker.js");
const {read} = require("../gui/static/screening_path.js");

const path = {L:65,W:35,H:15,a:30,b:30,Q:60};
const A = {x:96,y:96,z:96,k:6,t:0.5,rc:0,extra:0};
const B = {...A,x:370,y:370,z:370};
const demo = {path,A,B,axes:[0,1,2],cards:[],mode:"boss"};

test("Boss spreading agrees with reference and orthotropic example",()=>{
  const {a,b,rows} = compare({...demo,cards:[{id:"layer",xyz:[629,629,46]},{id:"Cu",xyz:[370,370,370]}]});
  assert.ok(Math.abs(a.drop-12.4846674)<1e-6);
  assert.ok(Math.abs(b.drop-7.3533792)<1e-6);
  assert.ok(Math.abs(rows[1].drop-15.89799)<1e-5);
  assert.equal(rows[0].drop,b.drop);
  assert.ok(a.error<0.001);
});

test("One-dimensional limit, area contact, normal-axis TIM ranking and extra K/W",()=>{
  const full = {L:20,W:10,H:3,a:20,b:10,Q:10};
  const settings = {...A,x:100,y:2,z:3,rc:2e-5,extra:0.3};
  const {a,rows} = compare({...demo,path:full,A:settings,B:settings,axes:[1,2,0],
    mode:"tim",cards:[{id:"pad",xyz:[5,2,3]}]});
  assert.equal(a.boss,0.15);
  assert.equal(a.contact,0.4);
  assert.equal(a.error,0);
  assert.equal(rows[0].tim,0.5);
  assert.equal(rows[0].drop,10.5);
});

test("Reject invalid inputs and insufficient coverage",()=>{
  for (const invalid of [{a:0.01},{b:36},{Q:NaN},{W:-3}])
    assert.throws(()=>compare({...demo,path:{...path,...invalid}}));
  for (const invalid of [{x:0},{rc:-1e-7},{k:NaN},{extra:Infinity}])
    assert.throws(()=>compare({...demo,B:{...B,...invalid}}));
});

function step() {
  const solids = [[0,0,0,2,4,4],[2,0,0,2.2,4,4],[2,-1,-1,6,5,5]].map((bounds_mm,i)=>
    ({id:i+1,bounds_mm,volume_mm3:[32,3.2,128][i]}));
  const parts = {1:{role:"chip",material:{}},2:{role:"tim1",material:{kx:3,ky:4,kz:5,R_contact:1e-6}},
    3:{role:"heatsink",material:{k_Cu:395}}};
  const surface = {points:[2.2,6].flatMap(x=>[[x,-1,-1],[x,5,-1],[x,5,5],[x,-1,5]]),
    faces:[[0,1,2],[0,2,3],[4,5,6],[4,6,7]],entity:[3,3,3,3]};
  return {metadata:{solids},cfg:{cad:{parts},power:{Q_chip:99}},surface};
}
test("A recessed X-normal stack uses contact depth, never shared power or full span",()=>{
  const item = step(), before=structuredClone(item);
  const {path,base,n,notes} = read(item,[1,2,3],"auto");
  assert.equal(n,0);
  assert.deepEqual(path,{L:6,W:6,H:3.8,a:4,b:4,Q:null});
  assert.deepEqual(base,{x:395,y:395,z:395,t:0.2,k:3,rc:1e-6,extra:0});
  assert.ok(notes.length);
  assert.deepEqual(item,before);
  assert.throws(()=>read(item,[1,1,3],"auto"),/different/);
  item.surface.faces.splice(0,2);
  assert.throws(()=>read(item,[1,2,3],"auto"),/contact/);
  item.cfg.cad.parts[1].role="fluid";
  assert.throws(()=>read(item,[1,2,3],"auto"),/solid/);
});
