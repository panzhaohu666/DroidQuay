const test = require("node:test");
const assert = require("node:assert/strict");
const model = require("../ui/model.js");
const devices = [
  { ip: "192.0.2.4", group: "A", name: "西门", online: true },
  { ip: "192.0.2.5", group: "A", name: "北门", online: false },
  { ip: "192.0.2.6", group: "B", name: "大堂" },
];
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
