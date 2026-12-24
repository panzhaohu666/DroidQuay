"use strict";
// Inventory rows stay in this window. APK comparison uses the existing read-only check.
let appView = "list",
  appSearch = "",
  appPage = 0,
  relation = "",
  comparisonPackage = "";
let inventoryJob = null;
const inventories = new Map();
const relations = {
  "": "全部",
  missing: "未安装",
  older: "版本较低",
  current: "已达标",
  newer: "版本更高",
  unknown: "待核实",
};
function clearInventory() {
  inventoryJob = null;
  inventories.clear();
  appSearch = "";
  appPage = 0;
}
function appComparison() {
  const target = packages.find((p) => p.name === comparisonPackage) || packages[0];
  return Model.comparisons(checked, ids(), packages, target?.name);
}
function compareTable(rows) {
  const filtered = rows.filter((row) => !relation || row.relation === relation);
  const selectors = Object.entries(relations)
    .map(([key, label]) =>
      btn(
        "relation",
        label + " " + rows.filter((r) => !key || key === r.relation).length,
        "",
        key === relation ? "chosen" : "",
        false,
        key,
      ),
    )
    .join("");
  const body = filtered
    .map((r) => {
      const color = { missing: "blue", older: "blue", current: "good", newer: "neutral", unknown: "bad" }[
        r.relation
      ];
      return `<tr><td>${e(name(r.ip))}<br><small class="path">${e(r.ip)}</small></td>
      <td class="wrap">${e(r.version || "—")}</td>
      <td><span class="pill ${color}">${relations[r.relation]}</span></td>
      <td class="wrap">${e(r.state === "ok" ? "待安装" : r.state === "skip" ? "已达标" : r.message)}</td></tr>`;
    })
    .join("");
  return `<div class="filters app-relations"><div class="tabbar">${selectors}</div></div>
    ${body ? table(["设备", "设备版本", "对比结果", "整批 APK 预检"], body) : empty("没有匹配的设备", "请选择其他对比结果。")}
    <div class="spread bottom"><small>按当前包筛选。更改选择后需重新预检。</small>
    ${btn("selectMatches", "选中这 " + filtered.length + " 台", "check", "", !filtered.length || !!state.job)}</div>`;
}
function applicationsPage() {
  const compare = appView === "compare";
  const busy = !!state.job || state.demo;
  const tabs = `<div class="tabbar">${btn("appView", "应用清单", "grid", compare ? "" : "chosen", false, "list")}${btn("appView", "对比 APK", "package", compare ? "chosen" : "", false, "compare")}</div>`;
  const head = `<div class="spread app-head">${tabs}<small>查询不会安装或更改设备上的应用</small></div>`;
  if (compare) {
    const current = packages.find((p) => p.name === comparisonPackage) || packages[0];
    const choices = packages
      .map((p) =>
        option(p.name, current.name, p.name + " · " + (p.label ? p.label + " " : "") + "(" + p.code + ")"),
      )
      .join("");
    const rows = appComparison();
    const checking = state.job?.action === "check";
    return (
      head +
      `<section class="box panel"><div class="filters">
      ${btn("chooseApk", "选择 APK", "plus", "", busy)}
      ${current ? `<select class="grow" id="comparePkg" aria-label="对比的应用">${choices}</select>` : "<small>可以直接拖入本机 APK</small>"}
      <div class="right">${btn("compareApps", checking ? "正在核对…" : "只查版本与空间", "search", "primary", busy || !selected.size || !current)}</div></div>
      <div id="appResults" class="app-content">${
        rows.length
          ? compareTable(rows)
          : empty(
              checking
                ? "正在核对设备版本"
                : current
                  ? "已选 " + packages.length + " 个安装包"
                  : "按目标 APK 筛选设备",
              !selected.size
                ? "请先在设备总览中勾选设备。"
                : current
                  ? "检查所有已选 APK，按单个包查看结果。"
                  : "拖入 APK 或点击「选择 APK」，可查找未安装、版本较低的设备。",
            )
      }</div>
    </section>`
    );
  }
  const off = busy || !selected.size;
  return (
    head +
    `<section class="box panel"><div class="filters">
    <h2>第三方应用</h2>
    <label class="query">${icon("search")}<input id="appSearch" type="search" placeholder="搜索包名、设备、IP" aria-label="搜索应用或设备" value="${e(appSearch)}"></label>
    <div class="right">${btn("apps", state.job?.action === "apps" ? "读取中…" : "读取应用", "grid", "primary", off)}</div></div>
    <div id="appResults" class="app-content">${inventoryTable()}</div>
  </section>
  <section class="box row app-controls">
    <input class="grow" id="pkg" aria-label="操作的第三方应用包名" placeholder="从清单选用或填写应用包名" value="${e(selectedApp)}">
    ${btn("launch", "启动应用", "play", "", off)}${btn("stopApp", "停止应用", "end", "danger", off)}
  </section>`
  );
}
function inventoryTable() {
  if (!inventoryJob || inventoryJob.signature !== Model.signature(ids(), [])) {
    return empty(
      state.job?.action === "apps" ? "正在读取应用清单" : "查看已安装的第三方应用",
      selected.size
        ? "点击「读取应用」查看每台设备的包名和版本码，清单仅保留在当前窗口。"
        : "请先在设备总览中勾选一台或多台设备。",
    );
  }
  const text = appSearch.trim().toLowerCase();
  const names = new Map(state.devices.map((d) => [d.ip, d.name]));
  const rows = inventoryJob.items.filter(
    (r) => !text || [r.name, r.ip, names.get(r.ip)].join(" ").toLowerCase().includes(text),
  );
  const limit = 100;
  const count = Math.ceil(rows.length / limit) || 1;
  appPage = Math.max(0, Math.min(appPage, count - 1));
  const body = rows
    .slice(appPage * limit, (appPage + 1) * limit)
    .map((r) => {
      const entry = r.status === "installed";
      const detail = entry
        ? e(r.name)
        : r.status === "empty"
          ? "未发现第三方应用"
          : e(inventoryJob.job.rows[r.ip]?.message || "查询未完成");
      return `<tr><td>${e(name(r.ip))}<br><small class="path">${e(r.ip)}</small></td><td class="wrap ${r.status === "unknown" ? "error" : ""}">${detail}</td>
    <td class="path">${entry ? e(r.version || "未知") : "—"}</td><td>${entry ? btn("usePkg", "选用", "", "link", false, r.name) : ""}</td></tr>`;
    })
    .join("");
  const failed = selected.size - inventories.size;
  return (
    (body ? table(["设备", "包名", "版本码", "操作"], body) : empty("没有匹配的应用", "请更换搜索词。")) +
    `<div class="spread bottom"><small>已读取 ${inventories.size} / ${selected.size} 台　${failed ? failed + " 台未完成 · " : ""}${rows.length} 条记录</small>
    ${count > 1 ? `<div class="row">${btn("appPage", "上一页", "", "", appPage === 0, "-1")} ${appPage + 1} / ${count} ${btn("appPage", "下一页", "", "", appPage === count - 1, "1")}</div>` : ""}</div>`
  );
}
function chooseComparisonRows() {
  const ips = appComparison()
    .filter((r) => !relation || r.relation === relation)
    .map((r) => r.ip);
  if (!ips.length || state.job) throw Error("当前设备或安装包已变化，请重新查询。");
  modal(
    "选中设备 · " + ips.length + " 台",
    `<p class="wrap">${e(comparisonPackage || packages[0].name)} · ${relations[relation]}<br>仅替换勾选并返回设备总览，已选 APK 保持不变。不会提交安装。</p>` +
      pickTargets(ips),
    () => {
      resetFilters();
      selectOnly(ips);
      go("home");
    },
    "确认选择",
  );
}
