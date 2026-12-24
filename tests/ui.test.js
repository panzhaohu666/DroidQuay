const test = require("node:test");
const assert = require("node:assert/strict");
const model = require("../ui/model.js");
require("./columns.test.js");
require("./app-actions.test.js");
require("./panels.test.js");
test("APK filters require the same selection and use only the chosen package", () => {
  const ips = ["a", "b", "c", "d"],
    pkgs = [
      { name: "aa", stamp: "one" },
      { name: "bb", stamp: "two" },
    ];
  const rows = {
    a: {
      state: "ok",
      data: { comparisons: { aa: { relation: "older", version: "2 (4)" }, bb: { relation: "missing" } } },
    },
    b: { state: "ok", data: { comparisons: { aa: { relation: "missing" } } } },
    c: { state: "fail", data: {} },
    d: { state: "cancel", data: { comparisons: { aa: { relation: "older" } } } },
  };
  const check = { signature: model.signature(ips, pkgs), job: { action: "check", end: 1, rows } };
  assert.deepEqual(
    model.comparisons(check, ips, pkgs, "aa").map((r) => r.relation),
    ["older", "missing", "unknown", "unknown"],
  );
  assert.deepEqual(
    model.comparisons(check, ips, pkgs, "bb").map((r) => r.relation),
    ["missing", "unknown", "unknown", "unknown"],
  );
  assert.deepEqual(model.comparisons(check, ips.slice(1), pkgs, "aa"), []);
  assert.deepEqual(model.comparisons(check, ips, pkgs.slice(1), "bb"), []);
  assert.deepEqual(model.comparisons(null, ips, pkgs, "aa"), []);
});
test("application inventory distinguishes a failed read, no apps and an unknown version", () => {
  const lists = new Map([
    [
      "a",
      [
        { name: "org.demo", version: "9007199254740993" },
        { name: "org.two", version: "" },
      ],
    ],
    ["b", []],
  ]);
  const rows = model.inventory(["a", "b", "c"], lists);
  assert.deepEqual(
    rows.map((r) => r.status),
    ["installed", "installed", "empty", "unknown"],
  );
  assert.equal(rows[0].version, "9007199254740993");
  assert.equal(rows[1].version, "");
  assert.deepEqual(
    model.inventory(["b"], lists).map((r) => r.ip),
    ["b"],
  );
});
const devices = [
  { ip: "192.0.2.4", group: "A", name: "西门", online: true },
  { ip: "192.0.2.5", group: "A", name: "北门", online: false },
  { ip: "192.0.2.6", group: "B", name: "大堂" },
];
test("automatic refresh keeps Ping and ADB results separate", () => {
  const base = { ip: "192.0.2.4", source: "ping", online: false, seen: 10 };
  const observation = { ip: base.ip, online: true, seen: 12, status: "online", generation: 3 };
  const session = { active: true, ips: [base.ip], generation: 3 };
  assert.equal(model.statusText(base), "Ping 未响应");
  assert.equal(model.statusText(model.observed(base, observation, session)), "ADB 在线");
  assert.equal(model.observed(base, observation, { ...session, active: false }), base);
  assert.equal(model.observed(base, observation, { ...session, generation: 5 }), base);
  assert.equal(model.observed(base, observation, { ...session, ips: [] }), base);
  assert.equal(model.observed(base, { ...observation, seen: 2 }, session), base);
  assert.equal(base.online, false);
});
test("authorization failures are neither connected nor untested", () => {
  const row = { ...devices[0], online: null, adbStatus: "unauthorized" };
  assert.equal(model.statusText(row), "未授权");
  assert.deepEqual(model.filter([row], "", "", "unknown"), []);
  assert.deepEqual(model.filter([row], "", "", "offline"), [row]);
  assert.deepEqual(model.filter([row], "", "", "online"), []);
});
test("package position and reconnect count are shown without inventing percentages", () => {
  assert.equal(
    model.stageInfo({ packageIndex: 1, packageTotal: 2, reconnects: 3 }),
    "第 1/2 个包 · 重连 3 次",
  );
  assert.equal(model.stageInfo({ reconnects: 1 }), "重连 1 次");
  assert.equal(model.stageInfo({}), "");
});
test("filter and select only visible rows", () => {
  assert.deepEqual(model.filter(devices, "门", "A", "offline"), [devices[1]]);
  assert.deepEqual(model.filter(devices, "", "B", "unknown"), [devices[2]]);
  assert.deepEqual(model.filter(devices, ".4", "", "online"), [devices[0]]);
});
test("only checked, pending devices with the same APK may install", () => {
  const apk = [{ stamp: "first" }],
    ip = devices.map((d) => d.ip);
  const job = {
    action: "check",
    end: 2,
    rows: { [ip[0]]: { state: "ok" }, [ip[1]]: { state: "fail" }, [ip[2]]: { state: "skip" } },
  };
  const checked = { job, signature: model.signature(ip, apk) };
  assert.deepEqual(model.pending(checked, ip, apk), [ip[0]]);
  assert.deepEqual(model.pending(checked, ip.slice(1), apk), []);
  assert.deepEqual(model.pending(checked, ip, [{ stamp: "changed" }]), []);
  assert.deepEqual(model.pending(null, ip, apk), []);
});
test("escape device text in labels and attributes", () => {
  assert.equal(model.esc("a<\"&>'"), "a&lt;&quot;&amp;&gt;&#39;");
});
test("a screenshot batch reserves at most 48 new previews, evicting older images", () => {
  const cache = new Map(Array.from({ length: 48 }, (_, i) => ["old" + i, "pic"]));
  const rows = Object.fromEntries(Array.from({ length: 100 }, (_, i) => ["new" + i, { state: "ok" }]));
  rows.old47 = { state: "fail" };
  const planned = model.previewBatch(rows, cache);
  assert.equal(planned.total, 100);
  assert.equal(planned.ips.length, 48);
  assert.equal(planned.ips[0], "new0");
  assert.equal(cache.size, 0);
  const partial = new Map([
    ["a", "stale"],
    ["b", "previous"],
  ]);
  assert.deepEqual(model.previewBatch({ a: { state: "fail" }, c: { state: "ok" } }, partial).ips, ["c"]);
  assert.deepEqual([...partial.keys()], ["b"]);
});
