const test = require("node:test"), assert = require("node:assert/strict");
const { capabilities } = require("node:vm").runInNewContext(
  require("node:fs").readFileSync("gui/static/mechanical_review.js", "utf8")+"\nMechanicalReview");

test("Current mechanics page uses its version and needs no schema request", async () => {
  const support = await capabilities("2", () => assert.fail("unexpected schema request"));
  assert.ok(support.review && support.iterative);
});

test("Review and iterative solver are negotiated separately for earlier processes", async () => {
  const doc = {paths:{}, components:{schemas:{
    Settings:{properties:{parent:{}}}, Material:{properties:{allowables:{}}},
    Submission:{properties:{review_stamp:{}}}
  }}};
  const check = () => capabilities("{{material_review}}", async path => {
    assert.equal(path,"/openapi.json");
    return doc;
  });
  assert.equal((await check()).review, false);
  for (const route of ["material-review","select-properties","engineering-review"])
    doc.paths["/api/mechanics/"+route] = {post:{}};
  assert.equal((await check()).review, true);
  assert.equal((await check()).iterative, false);
  doc.components.schemas.Settings.properties.linear_solver = {};
  assert.equal((await check()).iterative, true);
  delete doc.components.schemas.Submission;
  assert.equal((await check()).review, false);
  assert.equal((await capabilities("", async () => {throw {status:404};})).review, false);
  await assert.rejects(capabilities("", async () => {throw Error("offline");}), /offline/);
});
