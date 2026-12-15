const test=require("node:test"), assert=require("node:assert/strict");
const mc=require("node:vm").runInNewContext(require("node:fs").readFileSync("plugin/thermal_registry/static/coverage.js","utf8")+"\nMaterialCoverage");
test("coverage follows the analysis, not the number of properties",()=>{
 const zero={value:0},props={k:zero,emissivity:zero};
 assert.equal(mc.summary(zero),"0");
 for(const [task,want] of Object.entries({steady:"Ready",transient:"Partial",radiation:"Ready",elastic:"Missing",fluid:"N/A"}))
   assert.equal(mc.check("solid",props,task).status,want);
 assert.equal(mc.check("fluid",{k:1,rho:1,cp:1},"fluid").status,"Partial");
 assert.equal(mc.check("solid",{E:1,nu:1,cte:{basis:"instantaneous"},yield:1},"plastic").status,"Partial");
 assert.equal(mc.check("solid",{E:1,nu:1,cte:{basis:"instantaneous"},plastic:1},"plastic").status,"Ready");
 assert.equal(mc.check("solid",{E:1,nu:1,cte:{basis:"secant"}},"elastic").status,"Partial");
 assert.equal(mc.check("solid",{E:{points:[[290,1],[320,2]]},nu:1,cte:{basis:"instantaneous",range_K:[350,400]}},"elastic").status,"Partial");
 assert.equal(mc.evidence({name:"Cu · 温变估算"}),"Reference");
});
test("lineage follows explicit revisions in any order, never a common name",()=>{
 const list=[{id:"c",based_on:"b"},{id:"a",name:"Cu"},{id:"d",name:"Cu"},{id:"b",based_on:"a"}];
 assert.deepEqual(mc.family(list,list[0]).map(x=>x.id),["c","a","b"]);
});
