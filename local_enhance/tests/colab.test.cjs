const assert = require("node:assert/strict");
const { test } = require("node:test");
const { preferredResult } = require("../gui/static/colab.js");

test("cloud completion opens the latest available CFD fields before the design", () => {
  const baseline = { kind: "checkpoint", has_fields: true };
  const design = { kind: "design" };
  const unprepared = { kind: "checkpoint", has_fields: false };
  const final = { kind: "checkpoint", has_fields: true };
  const results = { baseline, problem2: design, "verify-problem2": unprepared };

  assert.equal(preferredResult({ results }), baseline);
  assert.equal(preferredResult({ results: { ...results, "verify-problem2": final } }), final);
  assert.equal(preferredResult({ results: { problem2: design, "verify-problem2": unprepared } }), design);
  assert.equal(preferredResult({ results: { "verify-problem2": unprepared } }), undefined);
});

test("only verified pauses on the active shared study can be resumed", () => {
  const { restartFor } = require("../gui/static/colab.js");
  const local = {case:"test", study:"abc", sharedBaseline:()=>true};
  const saved = {identity:{case:"test",study:"abc",scope:"shared-baseline"},
    restart:{iteration:79},state:"partial"};
  const failed = {...saved,state:"error",restart:undefined,iteration:79};
  assert.equal(restartFor([failed], local), undefined);
  assert.equal(restartFor([failed, saved], local), saved);
  assert.equal(restartFor([saved], {...local,study:"def"}), undefined);
  assert.equal(restartFor([saved], {...local,case:"other"}), undefined);
  assert.equal(restartFor([saved], {...local,sharedBaseline:()=>false}), undefined);
});
