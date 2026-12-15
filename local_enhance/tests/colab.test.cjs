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
