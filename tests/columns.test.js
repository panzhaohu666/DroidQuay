const test = require("node:test");
const assert = require("node:assert/strict");
const Columns = require("../ui/columns.js");

const rows = [
  { ip: "192.0.2.103", name: "屏 10", group: "B", seen: 30, online: true },
  { ip: "192.0.2.21", name: "屏 2", group: "B", seen: 10, adbStatus: "unauthorized" },
  { ip: "192.0.2.4", name: "", group: "" },
  { ip: "192.0.2.85", name: "屏 6", group: "A", seen: 20, online: false },
];
const order = (columns) => columns.sort(rows).map((row) => rows.indexOf(row));
const widths = [180, 148, 115, 139, 168];

function memory(value) {
  return {
    getItem() {
      return value;
    },
    setItem(key, data) {
      value = data;
    },
    removeItem() {
      value = null;
    },
  };
}

test("device sort cycles through numeric IP order without mutating the selection source", () => {
  const original = rows.slice();
  const columns = Columns.create(() => {}, { storage: memory() });
  assert.deepEqual(order(columns), [0, 1, 2, 3]);
  columns.toggle("ip");
  assert.deepEqual(order(columns), [2, 1, 3, 0]);
  columns.toggle("ip");
  assert.deepEqual(order(columns), [0, 3, 1, 2]);
  columns.toggle("ip");
  assert.deepEqual(order(columns), [0, 1, 2, 3]);
  assert.deepEqual(rows, original);
});

test("natural Chinese names, stable groups, status and timestamps keep missing items last", () => {
  const columns = Columns.create(() => {}, { storage: memory() });
  for (const [key, ascending, descending] of [
    ["name", [1, 3, 0, 2], [0, 3, 1, 2]],
    ["group", [3, 0, 1, 2], [0, 1, 3, 2]],
    ["status", [0, 1, 3, 2], [1, 3, 0, 2]],
    ["seen", [1, 3, 0, 2], [0, 3, 1, 2]],
  ]) {
    columns.toggle(key);
    assert.deepEqual(order(columns), ascending);
    columns.toggle(key);
    assert.deepEqual(order(columns), descending);
  }
});

test("saving and reopening the table preserves widths and sort only, reset removes both", () => {
  const storage = memory();
  const open = () => Columns.create(() => {}, { storage });
  const columns = open();
  columns.toggle("ip");
  columns.resize(widths, 0, 212);
  assert.deepEqual(open().widths, [212, ...widths.slice(1)]);
  assert.deepEqual(order(open()), [2, 1, 3, 0]);
  assert.doesNotMatch(storage.getItem(), /192\.0|屏/);
  assert.equal(columns.resize(widths, 1, -10)[1], 138);
  assert.equal(columns.resize(widths, 1, 5000)[1], 640);
  columns.reset();
  assert.equal(open().widths, null);
  assert.deepEqual(order(open()), [0, 1, 2, 3]);
});

test("malformed preferences cannot break rendering or select a sort field", () => {
  for (const value of [
    "{",
    "null",
    "{}",
    '{"key":"__proto__","direction":1,"widths":null}',
    '{"key":"ip","direction":-1,"widths":[180,1]}',
    '{"key":"ip","direction":-1,"widths":[180,"150",110,128,168]}',
    '{"key":"ip","direction":1,"widths":[99999,148,115,139,168]}',
  ]) {
    const columns = Columns.create(() => {}, { storage: memory(value) });
    assert.deepEqual(order(columns), [0, 1, 2, 3]);
    assert.equal(columns.widths, null);
    columns.attach(null);
  }
});

test("demo is isolated and unavailable storage still allows session-only changes", () => {
  const storage = memory();
  Columns.create(() => {}, { storage }).toggle("ip");
  const saved = storage.getItem();
  const demo = Columns.create(() => {}, { storage, demo: true });
  assert.deepEqual(order(demo), [0, 1, 2, 3]);
  demo.toggle("seen");
  demo.resize(widths, 1, 220);
  demo.reset();
  assert.equal(storage.getItem(), saved);
  const blocked = () => {
    throw new DOMException("Access denied", "SecurityError");
  };
  const columns = Columns.create(() => {}, {
    storage: { getItem: blocked, setItem: blocked, removeItem: blocked },
  });
  columns.toggle("ip");
  assert.deepEqual(order(columns), [2, 1, 3, 0]);
  columns.reset();
});
