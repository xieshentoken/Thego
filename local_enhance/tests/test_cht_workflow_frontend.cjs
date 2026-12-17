const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../gui/static/cht_workflow.js"), "utf8");
const { latestIteration } = vm.runInNewContext(source + "\nChtWorkflow");

test("OpenFOAM progress shows the last steady iteration from the log tail", () => {
  assert.equal(latestIteration("ExecutionTime = 30.5 s\nTime = 114\nresidual\nTime = 115\n"), 115);
  assert.equal(latestIteration("Time = 120\r\nTime = 12.3\r\n"), 120);
  assert.equal(latestIteration("Preparing mesh\nExecutionTime = 501 s\n"), null);
});

test("checkpoint labels distinguish CFD convergence from a missed design constraint", () => {
  const history = fs.readFileSync(path.join(__dirname, "../gui/static/run_history.js"), "utf8");
  const { checkpointStatus, constraintStatus } = vm.runInNewContext(history + "\nRunHistory");
  const overLimit = { accepted: true, constraint_satisfied: false };
  assert.equal(checkpointStatus(overLimit), "Audit verified");
  assert.equal(constraintStatus(overLimit.constraint_satisfied), "Constraint not met");
  assert.equal(constraintStatus(true), "Constraint met");
  assert.equal(constraintStatus(null), "Constraint not assessed");
  assert.equal(checkpointStatus({ accepted: false, accepted_for_test: true }), "Accepted for test");
  assert.equal(checkpointStatus({ accepted: false }), "Audit unverified");
});

test("Runs preserve separate projects, cases, studies and archived attempts in stage order", () => {
  const history = fs.readFileSync(path.join(__dirname, "../gui/static/run_history.js"), "utf8");
  const { groupRuns } = vm.runInNewContext(history + "\nRunHistory");
  const record = (path, mtime, stage, project_id = "alpha", caseId = "first") => ({
    path, mtime, stage, project_id, case: caseId, study: stage && "shared-study",
  });
  const records = [
    record("current-cfd", 50, "verify-problem2"), record("historical-cfd", 35, "verify-problem2"),
    record("plain", 20, null), record("problem-2", 15, "problem2"),
    record("other-project", 10, "baseline", "beta", "second"),
    record("other-case", 7, "baseline", "alpha", "third"),
    record("legacy", 5, null, null, "legacy"),
    record("baseline", 3, "baseline"),
  ];
  const groups = JSON.parse(JSON.stringify(groupRuns(records)));
  assert.deepEqual(groups.map(project => [project.id, project.count]), [["alpha", 6], ["beta", 1], [null, 1]]);
  assert.deepEqual(groups[0].cases.map(item => item.id), ["first", "third"]);
  assert.deepEqual(groups[0].cases[0].studies.map(study => study.id), ["shared-study", null]);
  assert.deepEqual(groups[0].cases[0].studies[0].entries.map(({ run }) => run.path),
    ["baseline", "problem-2", "current-cfd", "historical-cfd"]);
  assert.equal(groups[0].cases[0].studies[0].updated, 50);
  assert.equal(groups[1].cases[0].studies[0].entries[0].index, 4);
});

test("Runs show optimisation stage titles for automatic study names and preserve named records", () => {
  const history = fs.readFileSync(path.join(__dirname, "../gui/static/run_history.js"), "utf8");
  const { entryLabels } = vm.runInNewContext(history + "\nRunHistory");
  const study = "0011223344bb";
  const problem1 = { study, mode: "problem1", run: `cht-${study}-problem1`, name: `cht-${study}-problem1` };
  const problem2 = { study, mode: "problem2", run: `cht-${study}-problem2` };
  assert.equal(entryLabels(problem1).title, "Problem 1 · Thego optimisation");
  assert.equal(entryLabels(problem1).method, "");
  assert.equal(entryLabels(problem2).title, "Problem 2 · Thego optimisation");
  const custom = { ...problem1, name: "Wu2025 copper baseline comparison" };
  assert.equal(entryLabels(custom).title, custom.name);
  assert.equal(entryLabels(custom).method, "Problem 1 · Thego optimisation");
  assert.equal(entryLabels({ ...problem1, study: null }).title, problem1.name);
});
