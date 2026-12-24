const test = require("node:test");
const assert = require("node:assert/strict");
const model = require("../ui/model.js");

test("volume accepts zero, manual brightness starts at one and both require whole percentages", () => {
  assert.deepEqual(model.panelParams("volume", "0"), { value: 0 });
  assert.deepEqual(model.panelParams("brightness", "1"), { value: 1 });
  assert.throws(() => model.panelParams("brightness", "0"));
  for (const action of ["volume", "brightness"]) {
    assert.deepEqual(model.panelParams(action, "100"), { value: 100 });
    for (const raw of ["", " ", "101", "-1", "25.5", "1e2", "0x10", undefined])
      assert.throws(() => model.panelParams(action, raw));
  }
});

test("sleep settings use explicit seconds and power commands never inherit form values", () => {
  for (const value of [30, 60, 120, 300, 600, 1800, 3600])
    assert.deepEqual(model.panelParams("timeout", String(value)), { value });
  for (const raw of ["0", "59", "60000", "30.0", ""])
    assert.throws(() => model.panelParams("timeout", raw));
  for (const action of ["panelStatus", "wake", "sleep"])
    assert.deepEqual(model.panelParams(action, "50", "com.example.app"), {});
  assert.throws(() => model.panelParams("reboot", "1"));
});

test("timed reboot accepts 1 to 1440 minutes and at most one optional package", () => {
  assert.deepEqual(model.panelParams("timedReboot", "1"), { value: 1 });
  assert.deepEqual(model.panelParams("timedReboot", "1440", " org.example.app "), {
    value: 1440,
    restartPackage: "org.example.app",
  });
  for (const raw of ["", "0", "-1", "1.5", "1441", "1e2"])
    assert.throws(() => model.panelParams("timedReboot", raw));
  for (const pkg of ["android", "a.b c.d", "a.b;xyz", "org.a.", "org.1x"])
    assert.throws(() => model.panelParams("timedReboot", "10", pkg));
  assert.deepEqual(model.panelParams("volume", "75", "org.example.app"), { value: 75 });
});

test("panel summary selects unreadable measurements and failures, ignoring valid sleep and auto mode", () => {
  const panel = { volume: "0%", brightness: "自动", timeout: "1 分钟", power: "熄屏" };
  const rows = {
    a: { state: "ok", data: { panel } },
    b: { state: "ok", data: { panel: { ...panel, timeout: "未知" } } },
    c: { state: "fail", data: {} },
    d: { state: "cancel", data: {} },
    e: { state: "running", data: {} },
    f: { state: "queued", data: {} },
    g: { state: "ok", data: {} },
    h: { state: "ok", data: { panel: { ...panel, power: " " } } },
  };
  assert.deepEqual(model.panelSummary(rows), {
    complete: 1,
    partial: 3,
    failed: 2,
    issues: ["b", "c", "d", "g", "h"],
  });
});

test("panel details and totals agree on partial readings without changing other outcomes", () => {
  const panel = { volume: "0%", brightness: "自动 30%", timeout: "1 分钟", power: "熄屏" };
  for (const [state, data, partial] of [
    ["ok", { panel }, false],
    ["ok", { partial: true, panel }, true],
    ["ok", { panel: { ...panel, timeout: "未知" } }, true],
    ["ok", {}, true],
    ["cancel", {}, false],
    ["fail", {}, false],
    ["running", {}, false],
  ]) {
    const row = { state, data };
    assert.equal(model.partialPanel(row), partial);
    assert.equal(model.panelSummary({ row }).partial, Number(partial));
  }
});

test("cache clearing uses its own reviewed app plan with no uninstall input or ineligible targets", () => {
  const ips = ["192.0.2.8", "192.0.2.9"];
  const target = "org.example.panel";
  const request = { action: "appPlan", operation: "clearCache", id: "cache", ips, package: target };
  const rows = {
    [ips[0]]: { state: "ok", data: { userId: "0", versionCode: "39" } },
    [ips[1]]: { state: "fail", message: "未授权" },
  };
  const job = { ...request, target, rows, end: 100 };
  const preview = model.appPreview(job, request, ips, target);
  assert.ok(preview);
  assert.deepEqual(model.appSubmission(preview, undefined, 101), {
    action: "clearCache",
    planId: "cache",
    package: target,
    confirmed: true,
    ips: [ips[0]],
  });
  assert.equal(model.appPreview(job, { ...request, operation: "uninstall" }, ips, target), null);
  assert.equal(model.appSubmission(preview, undefined, 400), null);
});
