const test = require("node:test"), assert = require("node:assert/strict");
const { assessment } = require("node:vm").runInNewContext(
  require("node:fs").readFileSync("gui/static/mechanical_curves.js", "utf8")+"\nMechanicalCurves");

test("No implicit approval of historic, missing or out-of-temperature strengths", () => {
  const materials = {1:{name:"Copper"},2:{name:"Si"},3:{name:"Bond"},4:{name:"Legacy"}};
  const result=assessment({strength_checks:{
    1:{yield:{limit_MPa:60,demand_MPa:80,ratio:4/3,element:42,factor:.75,xyz_mm:[3,2,1]}},
    2:{tension:{ratio:null,reason:"outside temperature range"}},
    4:{yield:{ratio:.5}}
  }},{basis:"demo",materials},"Strength",(_,rows)=>JSON.stringify(rows));
  for (const token of ["1 / 4","Screening · at/over limit","0.75","42","3, 2, 1",
                       "outside temperature range","Not calibrated","Legacy · review limits"])
    assert.ok(result.includes(token),token);
});

test("Retry a disconnected stack preview once, never stale inputs or validation failures",async()=>{
  for (const [current,status,expected] of [[true,0,2],[false,0,1],[true,422,1]]) {
    let calls=0;
    const { previewStack }=require("node:vm").runInNewContext(
      require("node:fs").readFileSync("gui/static/mechanical_curves.js","utf8")+"\nMechanicalCurves",{
        post:async(path)=>{
          assert.equal(path,"/api/mechanics/laminate");
          calls++;
          throw Object.assign(new TypeError("socket lost"),{status});
        }
      });
    await assert.rejects(previewStack({},()=>current), /socket lost/);
    assert.equal(calls,expected);
  }
});

test("A CSV preview can recover a closed connection without confirming import",async()=>{
  let calls=0;
  const { previewCsv }=require("node:vm").runInNewContext(
    require("node:fs").readFileSync("gui/static/mechanical_curves.js","utf8")+"\nMechanicalCurves",{
      post:async(path,payload)=>{
        assert.equal(path,"/api/mechanics/import-csv");
        assert.deepEqual(Object.keys(payload),["csv"]);
        if (!calls++) throw new TypeError("Load failed");
        return "preview";
      }
    });
  assert.equal(await previewCsv("sample",()=>true),"preview");
  assert.equal(calls,2);
});
