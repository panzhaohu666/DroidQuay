const test = require("node:test");
const assert = require("node:assert/strict");
const model = require("../ui/model.js");

const ips = ["192.0.2.21", "192.0.2.22", "192.0.2.23"];
const target = "org.example.app";
const request = { action: "appPlan", operation: "uninstall", package: target, ips, id: "current" };
const rows = {
  [ips[0]]: { state: "ok", data: { userId: "10", versionCode: "9007199254740993" } },
  [ips[1]]: { state: "fail", message: "未授权", data: { userId: "0", versionCode: "2" } },
  [ips[2]]: { state: "ok", data: { userId: "0", versionCode: "8" } },
};
const job = { id: "current", action: "appPlan", operation: "uninstall", target, rows, end: 200 };
const plan = (changes = {}) => model.appPreview({ ...job, ...changes }, request, ips, target);

test("application log requests stay bound to the reviewed selection, package and mode", () => {
  const submitted = (devices, pkg, mode) => model.appLogParams(ips, target, devices, pkg, mode);
  assert.deepEqual(submitted([...ips].reverse(), target, "crash"), { package: target, logMode: "crash" });
  assert.deepEqual(submitted(ips, target, "all"), { package: target, logMode: "all" });
  assert.throws(() => submitted(ips.slice(1), target, "all"));
  assert.throws(() => submitted(ips, "org.other", "all"));
  assert.throws(() => submitted(ips, target, "device"));
  for (const pkg of ["", "bad", "org.example --help", "org.app;id"])
    assert.throws(() => model.appLogParams(ips, pkg, ips, pkg, "all"));
  assert.throws(() => model.appLogParams([], target, [], target, "all"));
});

test("preview preserves user and exact version for each eligible device and explains exclusions", () => {
  const preview = plan();
  assert.deepEqual(preview.eligible, [
    { ip: ips[0], userId: "10", versionCode: "9007199254740993" },
    { ip: ips[2], userId: "0", versionCode: "8" },
  ]);
  assert.deepEqual(preview.excluded, [{ ip: ips[1], reason: "未授权" }]);
});

test("preview rejects stale IDs, operations, packages, target changes and interrupted jobs", () => {
  for (const changes of [
    { action: "apps" },
    { interrupted: true },
    { operation: "stopApp" },
    { id: "previous" },
    { target: "org.other" },
    { rows: { ...rows, "192.0.2.30": rows[ips[0]] } },
    { rows: { ...rows, [ips[1]]: { state: "cancel" } } },
    { end: undefined },
  ])
    assert.equal(plan(changes), null);
  assert.equal(model.appPreview(job, request, ips.slice(1), target), null);
  assert.equal(model.appPreview(job, request, ips, "other.app"), null);
  assert.equal(model.appPreview(job, null, ips, target), null);
});

test("unconfirmed users and versions cannot generate any device command", () => {
  for (const data of [
    { userId: 0, versionCode: "1" },
    { userId: "-1", versionCode: "1" },
    { userId: "01", versionCode: "1" },
    { userId: "2147483648", versionCode: "1" },
    { userId: "0", versionCode: "9223372036854775808" },
    { userId: "0", versionCode: 1 },
    { userId: "0", versionCode: "" },
    { userId: "current", versionCode: "12" },
    {},
  ]) {
    const preview = plan({ rows: Object.fromEntries(ips.map((ip) => [ip, { state: "ok", data }])) });
    assert.equal(preview.excluded.length, 3);
    assert.equal(model.appSubmission(preview, target, 201), null);
  }
});

test("uninstall requires exact package confirmation and a fresh plan and sends eligible IPs only", () => {
  const preview = plan();
  for (const value of ["", "org.example", "org.example.app ", "org.example.App", null])
    assert.equal(model.appSubmission(preview, value, 201), null);
  assert.equal(model.appSubmission(preview, target, 500), null);
  assert.deepEqual(model.appSubmission(preview, target, 499), {
    action: "uninstall",
    planId: "current",
    package: target,
    confirmed: true,
    confirmPackage: target,
    ips: [ips[0], ips[2]],
  });
});

test("launch and stop must use their own plans, without an uninstall confirmation field", () => {
  for (const operation of ["launch", "stopApp"]) {
    const preview = model.appPreview({ ...job, operation }, { ...request, operation }, ips, target);
    assert.deepEqual(model.appSubmission(preview, undefined, 201), {
      action: operation,
      planId: "current",
      package: target,
      confirmed: true,
      ips: [ips[0], ips[2]],
    });
  }
});
