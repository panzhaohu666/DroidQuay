"use strict";
const $ = (id) => document.getElementById(id);
const e = Model.esc;
const bridge = window.chrome?.webview;
const waiting = new Map();
let sequence = 0;
function call(cmd, args = {}, files = null) {
  return new Promise((resolve, reject) => {
    if (!bridge) return reject(new Error("请通过 DroidQuay.exe 打开桌面程序。"));
    const id = ++sequence;
    waiting.set(id, { resolve, reject });
    try {
      if (files) bridge.postMessageWithAdditionalObjects({ id, cmd }, files);
      else bridge.postMessage({ ...args, id, cmd });
    } catch (error) {
      waiting.delete(id);
      reject(error);
    }
  });
}
const pages = {
  home: ["device", "设备总览", "管理终端、查看最近检测结果并执行批量操作"],
  apk: ["package", "应用部署", "核对安装包版本，按设备查看安装结果"],
  apps: ["grid", "应用管理", "查询和管理第三方应用，按目标 APK 对比设备版本"],
  screen: ["cast", "屏幕监控", "按需刷新截图，打开独立投屏或录屏窗口"],
  files: ["folder", "共享文件", "在设备的共享存储与电脑之间传输文件"],
  tasks: ["task", "任务中心", "跟踪本批进度，查看最近 30 次操作和失败详情"],
  settings: ["gear", "系统设置", "管理本地组件、并发数量和结果保存位置"],
};
const labels = {
  health: "设备体检",
  ping: "网络检测",
  logs: "获取日志",
  screenshot: "截图",
  check: "查询版本",
  install: "安装应用",
  reboot: "重启设备",
  apps: "读取应用",
  files: "浏览目录",
  pull: "下载文件",
  push: "上传文件",
};
const stateText = {
  queued: "排队中",
  running: "处理中",
  fail: "失败",
  skip: "已达标",
  ok: "成功",
  cancel: "已停止",
};
const selected = new Set(),
  thumbs = new Map();
const observations = new Map(),
  pendingReadings = new Map();
let watchStarting = false,
  queuedReadings = [],
  watchTimer;
let page = "home",
  state,
  panelTargets = null,
  tab = null,
  packages = [],
  checked = null,
  lastRequest = null,
  selectedApp = "",
  dir = "/sdcard/";
let group = "",
  query = "",
  status = "",
  browse = null,
  toastTimer,
  dialogAction = null,
  frame = 0,
  committing = false;
const ids = () => Array.from(selected);
const pending = () => Model.pending(checked, ids(), packages);
const displayed = () => state.devices.map((d) => Model.observed(d, observations.get(d.ip), state.monitor));
let columns;
const visible = () => columns.sort(Model.filter(displayed(), query, group, status));
const device = (ip) => state.devices.find((d) => d.ip === ip);
const name = (ip) => device(ip)?.name || ip;
const selectedList = () => state.devices.filter((d) => selected.has(d.ip));
const isFinal = (r) => ["ok", "skip", "cancel", "fail"].includes(r.state);
const clock = (t) => (t ? new Date(t * 1000).toLocaleString("zh-CN", { hour12: false }) : "—");
const option = (value, current, label = value) =>
  `<option value="${e(value)}" ${current === value ? "selected" : ""}>${e(label)}</option>`;
const btn = (action, text, symbol = "", cls = "", off = false, arg = "") =>
  `<button type="button" class="${cls}" data-action="${action}" data-arg="${e(arg)}" ${off ? "disabled" : ""}>${symbol ? icon(symbol) : ""}${e(text)}</button>`;
const field = (label, key, value = "", placeholder = "") =>
  `<label class="label">${label}<input id="${key}" value="${e(value)}" placeholder="${e(placeholder)}" maxlength="80"></label>`;
const timeAgo = (t) =>
  !t
    ? "—"
    : Date.now() / 1000 - t < 60
      ? "刚刚"
      : Date.now() / 1000 - t < 3600
        ? Math.floor((Date.now() / 1000 - t) / 60) + " 分钟前"
        : clock(t);
const statusTag = (d) => {
  const hint =
    d.statusHint ||
    (d.source === "ping" ? "Ping 结果仅反映网络响应，不能判断 ADB 是否可用。" : "最近一次检测结果");
  const color = { online: "good", offline: "bad", unknown: "neutral" }[Model.stateKey(d)];
  return `<span title="${e(hint)}" class="pill ${color}"><i class="dot"></i>${e(Model.statusText(d))}</span>`;
};
const tile = (symbol, color = "blue", size = 20) => `<i class="tile ${color}">${icon(symbol, size)}</i>`;
const empty = (title, hint, action = "") =>
  `<div class="empty"><img src="empty.svg" alt=""><h2>${e(title)}</h2><p>${e(hint)}</p>${action}</div>`;
const table = (head, body) =>
  `<div class="scroll"><table><thead><tr>${head.map((x) => "<th>" + x + "</th>").join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
function toast(message, bad = false) {
  clearTimeout(toastTimer);
  $("toast").hidden = false;
  $("toast").className = bad ? "error" : "";
  $("toast").textContent = message;
  toastTimer = setTimeout(() => ($("toast").hidden = true), bad ? 6900 : 3400);
}
function showError(error) {
  const msg = error.message || String(error);
  if ($("dialog").open && $("modalError")) $("modalError").textContent = msg;
  else toast(msg, true);
}
function modal(title, html, submit = null, verb = "确认", danger = false) {
  const d = $("dialog");
  dialogAction = submit;
  d.innerHTML = `<div class="spread"><h2>${e(title)}</h2><button class="small" aria-label="关闭" data-action="dismiss">${icon("x")}</button></div>
   <div class="stack">${html}<div id="modalError" role="alert" class="error"></div></div>
   ${submit ? `<div class="buttons">${btn("dismiss", "取消")}${btn("confirm", verb, "", danger ? "danger" : "primary")}</div>` : ""}`;
  if (!d.open) d.showModal();
}
function dismiss() {
  $("dialog").close();
  dialogAction = null;
  appIntent = null;
  panelTargets = null;
}
function selectOnly(ips) {
  const changed = ids().slice().sort().join(",") !== ips.slice().sort().join(",");
  selected.clear();
  for (const ip of ips) if (device(ip)) selected.add(ip);
  if (changed) {
    appIntent = null;
    panelTargets = null;
    if (state?.job?.action !== "apps") clearInventory();
    browse = null;
    dir = "/sdcard/";
  }
}
function go(key) {
  hideDeviceMenu();
  appIntent = null;
  panelTargets = null;
  page = key;
  tab = null;
  $("page").scrollTop = 0;
  render();
}
function pickTargets(ips) {
  return `<div class="targets">${ips.map((ip) => `<div class="entry">${e(device(ip)?.name || "终端")}<span class="right path">${e(ip)}</span></div>`).join("")}</div>`;
}
function monitorButton() {
  const m = state.monitor;
  if (!m?.active)
    return btn("monitorSetup", "自动刷新", "clock", "", !selected.size || !!state.job || state.demo);
  return btn("stopMonitor", "停止刷新 · " + m.ips.length + " 台", "end", "watching");
}
function handleReading(message) {
  if (watchStarting) {
    queuedReadings.push(message);
    return;
  }
  const session = state?.monitor;
  if (!session?.active || message.generation !== session.generation || !session.ips.includes(message.ip))
    return;
  // Keep selection and list-wide commands on the same snapshot as the visible rows.
  const previous = pendingReadings.get(message.ip) || observations.get(message.ip);
  if (
    !Number.isFinite(message.seen) ||
    (previous?.generation === message.generation && previous.seen > message.seen)
  )
    return;
  pendingReadings.set(message.ip, message);
  if (watchTimer) return;
  watchTimer = setTimeout(() => {
    watchTimer = null;
    const current = state.monitor;
    for (const [ip, reading] of pendingReadings) {
      if (current?.active && current.generation === reading.generation && current.ips.includes(ip))
        observations.set(ip, reading);
    }
    pendingReadings.clear();
    if (!current?.active) return;
    // Keep selected rows visible if a fresh result no longer matches the status filter.
    if (status && visible().filter((d) => selected.has(d.ip)).length !== selected.size) {
      status = "";
      if (page === "home") $("status").value = "";
    }
    if (page !== "home") return;
    const scroll = $("deviceList").querySelector(".scroll")?.scrollTop;
    const focus = document.activeElement?.dataset?.check;
    $("stats").innerHTML = metrics(displayed());
    paintDevices();
    if (scroll && $("deviceList").querySelector(".scroll"))
      $("deviceList").querySelector(".scroll").scrollTop = scroll;
    if (focus) document.querySelector('[data-check="' + focus + '"]')?.focus({ preventScroll: true });
  }, 200);
}
function chromeUI() {
  const item = (k) =>
    `<button title="${pages[k][1]}" data-action="go" data-arg="${k}" class="${k === page ? "chosen" : ""}">${icon(pages[k][0], 19)}<span>${pages[k][1]}</span>${k === "tasks" && state.job ? '<i class="count">1</i>' : ""}</button>`;
  $("nav").innerHTML =
    '<div class="navlabel">设备工作区</div>' +
    ["home", "apk", "apps", "screen", "files"].map(item).join("") +
    '<div class="navlabel">记录</div>' +
    item("tasks");
  $("sidefoot").innerHTML =
    item("settings") +
    `<div class="connection"><span>${state.demo ? "演示模式" : "本地工作区"}</span><small>v1.5.3</small></div>`;
  const primary =
    page === "home"
      ? monitorButton() + btn("import", "导入名单", "upload") + btn("add", "添加设备", "plus", "primary")
      : page === "tasks"
        ? btn("reports", "历史报告", "clock", "", !!state.job) + btn("folder", "打开输出目录", "folder")
        : page === "settings"
          ? btn("save", "保存设置", "check", "primary", !!state.job)
          : btn("go", "已选 " + selected.size + " 台 · 更改选择", "device", "", false, "home");
  $("toolbar").innerHTML =
    `<div><h1>${pages[page][1]}${state.demo ? ' <span class="pill bad">演示数据 · 只读</span>' : ""}</h1><p>${pages[page][2]}</p></div><div class="actions">${primary}</div>`;
  const t = state.job;
  $("footer").innerHTML =
    `<span><i class="dot"></i>　${state.tools.adb ? "ADB 路径已设置" : "ADB 未配置"}</span><span>安装并发 ${state.settings.parallel} 台</span>
  <span>屏幕会话 ${Object.keys(state.sessions).length}</span>${state.monitor?.active ? `<span class="watch-note">${state.job ? "自动刷新已暂停" : "刷新 " + state.monitor.ips.length + " 台 · 间隔 " + state.monitor.interval + " 秒"}</span>` : ""}<div class="right"></div>
  ${t ? btn("go", t.title + " · " + Object.values(t.rows).filter(isFinal).length + "/" + Object.keys(t.rows).length, "pulse", "link", false, "tasks") : state.history[0] ? btn("go", "上次任务 · " + state.history[0].title, "clock", "flat", false, "tasks") : "暂无运行任务"}`;
}
function render() {
  if (!state) return;
  document.documentElement.dataset.theme = state.settings.theme;
  chromeUI();
  const root = $("page"),
    lastTop = root.querySelector(".scroll")?.scrollTop;
  root.innerHTML = { home, apk, apps: applicationsPage, files, screen: monitor, tasks, settings }[page]();
  if (page === "home") paintDevices();
  if (lastTop && root.querySelector(".scroll")) root.querySelector(".scroll").scrollTop = lastTop;
}
function metrics(ds) {
  const metric = (label, value, symbol, color, filter) =>
    `<button class="metric" data-action="filter" data-arg="${filter}">${tile(symbol, color, 23)}<div><span>${label}</span><strong>${value}</strong></div></button>`;
  const count = (key) => ds.filter((d) => Model.stateKey(d) === key).length;
  return (
    metric("全部设备", ds.length, "device", "blue", "") +
    metric("最近可达", count("online"), "check", "good", "online") +
    metric("连接异常", count("offline"), "warn", "bad", "offline") +
    metric("尚未检测", count("unknown"), "clock", "purple", "unknown")
  );
}
function home() {
  const ds = displayed();
  const groups = [...new Set(ds.map((d) => d.group).filter(Boolean))];
  if (!groups.includes(group)) group = "";
  return `<div id="stats" class="metrics">${metrics(ds)}</div>
   <section class="box panel"><div class="filters"><h2>设备列表</h2>
    <label class="query">${icon("search")}<input id="query" type="search" value="${e(query)}" placeholder="搜索名称、IP、型号" aria-label="搜索设备"></label>
    <select id="group" aria-label="设备分组">${option("", group, "全部分组") + groups.map((g) => option(g, group)).join("")}</select>
    <select id="status" aria-label="检测状态">${["", "online", "offline", "unknown"].map((k, i) => option(k, status, ["全部状态", "可达", "连接异常", "未检测"][i])).join("")}</select>
    <div class="right">${btn("testAll", "Ping 列表", "pulse", "", !!state.job || !ds.length)}</div>
   </div><div id="deviceList" class="scroll stackDevices"></div><div id="selection" class="spread bottom"></div></section>`;
}
function paintDevices() {
  const enableWatch = $("toolbar").querySelector('[data-action="monitorSetup"]');
  if (enableWatch) enableWatch.disabled = !selected.size || !!state.job || state.demo;
  const ds = visible();
  const all = ds.length && ds.every((d) => selected.has(d.ip));
  const head = `<input type="checkbox" aria-label="全选当前列表" id="all" ${all ? "checked" : ""}>`;
  $("deviceList").innerHTML = ds.length
    ? table(
        [head, "设备名称", "IP 地址", "分组", "状态", "最近检测", "快捷操作"],
        ds
          .map(
            (d) => `<tr class="${selected.has(d.ip) ? "selected" : ""}" data-ip="${e(d.ip)}">
   <td><input type="checkbox" aria-label="选择 ${e(d.ip)}" data-check="${e(d.ip)}" ${selected.has(d.ip) ? "checked" : ""}></td>
   <td><div class="cell">${tile("device", "blue", 17)}<div class="ellipse"><b title="${e(d.name)}">${e(d.name || "未命名终端")}</b><br><small>${e(d.model || "待体检")}${d.android ? " · Android " + e(d.android) : ""}</small></div></div></td>
   <td class="nowrap path">${e(d.ip)}</td><td><div class="ellipse">${e(d.group || "未分组")}</div></td>
   <td>${statusTag(d)}</td><td class="muted nowrap" title="${clock(d.seen)}">${timeAgo(d.seen)}</td>
   <td class="nowrap">${btn("mirror", "投屏", "", "link", false, d.ip)}${btn("edit", "编辑", "", "link", false, d.ip)}${btn("row", "更多", "arrow", "flat", false, d.ip)}</td></tr>`,
          )
          .join(""),
      )
    : state.devices.length
      ? empty("没有匹配的设备", "换一个关键词或清除筛选条件。", btn("reset", "清除筛选"))
      : empty(
          "添加第一台设备",
          "输入终端 IP，或从 TXT、CSV、XLS 和 XLSX 批量导入。",
          btn("add", "添加设备", "plus", "primary"),
        );
  columns.attach($("deviceList").querySelector("table"));
  if ($("all")) $("all").indeterminate = !all && ds.some((d) => selected.has(d.ip));
  const off = !selected.size || !!state.job;
  $("selection").innerHTML =
    `<span>共 ${ds.length} 台　<b>已选 ${selected.size} 台</b></span><div class="actions">
   ${btn("health", "体检", "pulse", "", off)}${btn("screenshot", "截图", "photo", "", off)}${btn("panels", "班牌管理", "device", "", off || state.demo)}${btn("more", "更多操作", "arrow", "", off)}${btn("go", "安装 APK", "package", "primary", off, "apk")}</div>`;
}

function targetCard() {
  return `<section class="box stack"><div class="spread"><h2>目标设备 · ${selected.size} 台</h2>${btn("go", "更改选择", "", "link", false, "home")}</div>
    ${selected.size ? pickTargets(ids()) : "<p>请先在设备总览勾选目标设备。</p>"}</section>`;
}
function apk() {
  const off = !!state.job || !selected.size || !packages.length;
  const recent = state.recent?.length
    ? `<section class="box stack">
    <div class="spread"><h2>最近使用的 APK</h2>${btn("clearRecent", "清空记录", "", "link", !!state.job)}</div>
    <div class="targets">${state.recent
      .map(
        (p, i) => `<div class="entry">
      <div class="grow wrap"><b>${e(p.name)}</b> · ${e(p.label || p.code)}<br><small>${e(p.path)}</small></div>
      ${btn("recentApk", "选用", "", "link", !!state.job, String(i))}</div>`,
      )
      .join("")}</div>
    <small>选用时会替换当前选择并重新检查文件，不会自动安装。</small></section>`
    : "";
  return `<div class="split"><section class="box stack"><div class="spread"><h2>安装包</h2>${btn("chooseApk", "选择 APK", "plus", "primary", !!state.job)}</div>
    ${packages.length ? packages.map((p) => `<div class="entry">${tile("package")}<div class="wrap"><b>${e(p.name)}</b><p>${e(p.label || "版本名未知")}（${e(p.code)}）</p><small>${e(p.path)}</small></div></div>`).join("") : empty("尚未选择 APK", "拖入 APK 或点击「选择 APK」，支持一次读取多个独立安装包。")}
    <div class="note">并发 ${state.settings.parallel} 台。自动检查连接、系统就绪状态和版本。待更新的包会检查可用空间，安装后回读版本。</div>
    ${Model.matches(checked, ids(), packages) ? btn("appView", "按版本筛选设备", "grid", "", !!state.job, "compare") : ""}
    <div class="actions">${btn("check", "只查版本与空间", "search", "", off)}${btn("pending", "安装待更新 (" + pending().length + ")", "", "primary", off || !pending().length)}${btn("install", "直接安装", "", "", off)}</div></section>
    <div class="stack">${targetCard()}${recent}<section class="box"><h2>安装记录</h2><p>查看每台终端的处理阶段、回读版本和失败详情。</p>${btn("go", "查看任务中心", "task", "", false, "tasks")}</section></div></div>`;
}
const one = () => (selected.size === 1 ? ids()[0] : "");
function files() {
  const listed = browse?.kind === "files" && browse.ip === one() && browse.dir === dir ? browse.items : null;
  return `<section class="box panel"><div class="filters">${btn("up", "上级", "back", "", dir === "/sdcard/" || !!state.job)}
   <span class="grow path">${e(dir)}</span>${btn("files", "读取目录", "folder", "", !one() || !!state.job)}${btn("push", "上传文件", "upload", "primary", !selected.size || !!state.job)}</div>
   ${
     listed?.length
       ? table(
           ["名称", "类型", "操作"],
           listed
             .map(
               (
                 f,
               ) => `<tr><td><div class="cell">${icon(f.dir ? "folder" : "doc")}<span class="wrap">${e(f.name)}</span></div></td>
     <td>${f.dir ? "文件夹" : "文件"}</td><td>${btn(f.dir ? "enter" : "pull", f.dir ? "打开" : "下载", f.dir ? "right" : "down", "link", !!state.job, f.name)}</td></tr>`,
             )
             .join(""),
         )
       : empty(
           listed ? "没有可显示的文件" : "浏览共享存储",
           one() ? "选择「读取目录」查看这台设备的文件。" : "选择一台设备浏览，或选择多台设备上传文件。",
         )
   }
     <div class="spread bottom"><small>仅访问 /sdcard/ 下受支持的普通文件，不覆盖同名文件。</small>${btn("folder", "打开输出目录", "folder")}</div></section>`;
}
function monitor() {
  const ds = selectedList();
  return `<div class="spread"><span class="muted">最多预览 48 台，完整截图见输出目录。投屏默认只读、无声。</span><div class="actions">
    ${btn("stopAll", "结束全部会话", "end", "", !Object.keys(state.sessions).length)}${btn("screenshot", "刷新截图", "photo", "primary", !ds.length || !!state.job)}</div></div>
    ${
      ds.length
        ? `<div class="wall">${ds
            .map((d) => {
              const s = state.sessions[d.ip],
                pic = thumbs.get(d.ip);
              return `<section class="box screen"><div class="spread"><b class="ellipse">${e(name(d.ip))}</b><small>${e(d.ip)}</small></div>
       <div class="preview">${pic ? `<img alt="最近截图" src="${e(pic)}">` : icon("cast", 28) + "暂无截图"}</div>
       <div class="spread"><small>${s ? { starting: "正在连接", stopping: "正在收尾", running: s.mode === "record" ? "录屏中" : "投屏中" }[s.status] : pic ? "上次截图" : "无会话"}</small><div class="actions">
        ${s ? btn("endScreen", "停止", "end", "danger", s.status === "stopping", d.ip) : btn("mirror", "投屏", "cast", "link", !!state.job, d.ip) + btn("record", "录屏", "rec", "flat", !!state.job, d.ip)}</div></div></section>`;
            })
            .join("")}</div>`
        : empty(
            "选择要查看的设备",
            "勾选设备后可以并排查看截图，或逐台打开投屏。",
            btn("go", "选择设备", "device", "primary", false, "home"),
          )
    }`;
}
let reportList = [],
  detailRef = null;
function currentJob() {
  const list = state.job ? [state.job, ...state.history] : state.history;
  return list.find((j) => j.id === tab) || list[0];
}
function logButton(job, row, ip, direct = false) {
  if (!["logs", "appLogs"].includes(job.action) || row.state !== "ok" || !row.data.path) return "";
  const label = job.action === "appLogs" ? "预览应用日志" : "预览设备日志";
  return btn(direct ? "openLog" : "logPreview", label, "doc", direct ? "link" : "", false, ip);
}
async function previewLog(ref) {
  const job = state.job?.id === ref.jobId ? state.job : state.history.find((j) => j.id === ref.jobId);
  if (!job) throw Error("任务记录已失效，请重新选择。");
  const app = job.action === "appLogs";
  modal(
    (app ? "应用日志 · " : "设备日志 · ") + ref.ip,
    `${app ? `<b class="wrap">${e(job.target)}</b>` : ""}
    <div class="row">
      <input class="grow" type="search" maxlength="128" id="findLog" aria-label="查找日志" placeholder="输入关键词，按回车搜索已保存的完整日志">
      <button type="button" id="searchLog">${icon("search")}搜索全文</button>
    </div>
    <pre id="logText" class="timeline">正在读取…</pre>
    <small>默认预览末尾 256 KiB。清空关键词可恢复预览。${app ? " 时间为 UTC。" : ""}</small>`,
  );
  const input = $("findLog"), output = $("logText"), search = $("searchLog");
  let request = 0;
  async function read() {
    const token = ++request;
    const query = input.value.trim();
    const current = () => token === request && $("dialog").open && $("logText") === output;
    search.disabled = true;
    output.textContent = query ? "正在搜索…" : "正在读取…";
    try {
      const text = await call("logPreview", { ...ref, query });
      if (current()) {
        output.textContent = text;
        output.scrollTop = 0;
      }
    } catch (error) {
      if (current()) output.textContent = error.message;
    } finally {
      if (current()) search.disabled = false;
    }
  }
  search.addEventListener("click", read);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      read();
    }
  });
  input.addEventListener("input", () => {
    if (!input.value) read();
  });
  return read();
}
function preflightLine(data) {
  const info = Model.stageInfo(data);
  return (
    (info ? `<small class="package-progress">${e(info)}</small>` : "") +
    (data.preflight ? `<small class="package-progress wrap">${e(data.preflight)}</small>` : "")
  );
}
function refreshDetail() {
  const target = $("rowLog");
  if (!detailRef || !$("dialog").open || !target) return;
  const job =
    state.job?.id === detailRef.jobId ? state.job : state.history.find((j) => j.id === detailRef.jobId);
  const row = job?.rows[detailRef.ip];
  if (!row) return;
  const d = row.data;
  const logs = row.logs?.length ? row.logs : [{ time: row.end || row.start, message: row.message }];
  const last = target.querySelector(".timeline");
  const follow = !last || last.scrollHeight - last.scrollTop - last.clientHeight < 20;
  const position = last?.scrollTop || 0;
  const stages = logs
    .map((l) => `<div><small>${clock(l.time)}</small><div class="wrap">${e(l.message)}</div></div>`)
    .join("");
  const partial = job.action === "panelStatus" && Model.partialPanel(row);
  target.innerHTML = `<div class="spread"><b>${e(job.title)}</b><span class="pill ${partial || row.state === "fail" ? "bad" : "blue"}">${partial ? "部分未知" : e(d.stage || stateText[row.state])}</span></div>
    ${job.action === "install" && d.installAttempts != null ? `<div class="note wrap">安装前　${e(d.beforeVersion || "未读取")}<br>回读结果　${e(d.afterVersion || (d.installAttempts ? "未回读" : "未提交"))}<br>安装尝试　${d.installAttempts} 次</div>` : d.version ? `<div class="note wrap">读取版本　${e(d.version)}</div>` : ""}
    ${preflightLine(d)}
    <div class="spread"><b>过程记录</b><small>最近 40 条</small></div>
    <div class="timeline">${stages}</div>
    ${logButton(job, row, detailRef.ip)}`;
  const timeline = target.querySelector(".timeline");
  timeline.scrollTop = follow ? timeline.scrollHeight : position;
}
async function openReport(path) {
  const report = await call("readReport", { path });
  const ips = report.failed.filter((ip) => device(ip));
  const hasPartial = report.rows.some((row) => row.result === "部分未知");
  modal(
    report.title + " · " + report.date,
    `<small class="wrap">${e(report.path)}</small>
    <div class="note">共 ${report.rows.length} 台，${hasPartial ? "部分未知、失败或已停止" : "失败或已停止"} ${report.failed.length} 台，仍在名单中 ${ips.length} 台。选中后请核对地址，不会自动运行。</div>
    <div class="timeline">${report.rows
      .map(
        (r) => `<div><div class="spread"><b class="path">${e(r.ip)}</b>
    <span class="pill ${report.failed.includes(r.ip) ? "bad" : "neutral"}">${e(r.result)}</span></div>
    <div class="wrap">${r.before ? "首次读取　" + e(r.before) + "<br>" : ""}${r.after ? "末次读取　" + e(r.after) : r.observed ? "读取版本　" + e(r.observed) : ""}</div>
    ${preflightLine({ ...r, reconnects: Number(r.reconnects) || 0 })}
    <small class="wrap">${e(r.message)}</small></div>`,
      )
      .join("")}</div>` + btn("reports", "返回报告列表", "back"),
    ips.length
      ? () => {
          resetFilters();
          selectOnly(ips);
          go("home");
        }
      : null,
    (hasPartial ? "选中异常设备 " : "选中未完成的 ") + ips.length + " 台",
  );
}
function taskVersion(job, data) {
  if (job.action === "appLogs") return data.logCount ? e(data.logCount) + " 条" : "—";
  if (data.panel) {
    const fields = { power: "屏幕", brightness: "亮度", volume: "音量", timeout: "休眠" };
    const readings = Object.entries(fields)
      .filter(([key]) => job.action === "panelStatus" || data.panel[key])
      .map(([key, label]) => label + "　" + e(data.panel[key] || "未知"));
    return readings.join("<br>") || "—";
  }
  if (job.action === "install" && data.beforeVersion)
    return e(data.beforeVersion) + "<br><b>" + e(data.afterVersion || (data.installAttempts ? "未回读" : "未提交")) + "</b>";
  if (data.userId != null && data.versionCode != null)
    return `用户 ${e(data.userId)}<br>版本码 ${e(data.versionCode)}`;
  return e(data.version || "—");
}
function tasks() {
  const list = state.job ? [state.job, ...state.history] : state.history;
  const job = currentJob();
  if (!job)
    return `<div class="box">${empty("暂无任务记录", "完成设备检测或安装后，在这里查看每台设备的处理详情。", btn("go", "前往设备总览", "device", "primary", false, "home"))}</div>`;
  const rows = Object.entries(job.rows),
    count = rows.filter(([, r]) => isFinal(r)).length;
  const failed = rows.filter(([, r]) => ["fail", "cancel"].includes(r.state));
  const ok = rows.filter(([, r]) => r.state === "ok").length;
  const skip = rows.filter(([, r]) => r.state === "skip").length;
  const planning = job.action === "appPlan";
  const appTask = planning || Object.hasOwn(appActions, job.action);
  const appLogs = job.action === "appLogs";
  const panelTask = Object.hasOwn(panelActions, job.action);
  const summary = job.action === "panelStatus" && Model.panelSummary(job.rows);
  const issues = new Set(summary ? summary.issues : []);
  function statusPill(ip, row) {
    if (row.state === "ok" && issues.has(ip)) return '<span class="pill bad">部分未知</span>';
    const color = row.state === "ok" ? "good" : row.state === "fail" ? "bad" : "blue";
    return `<span class="pill ${color}">${e(row.data.stage || stateText[row.state])}</span>`;
  }
  const summaryButton = !job.end
    ? btn("cancel", "停止任务", "end", "danger")
    : summary
      ? btn("panelIssues", "选中异常设备", "", "", !!state.job || !summary.issues.length, job.id)
      : failed.length
        ? btn("failed", "选中未完成设备", "", "", false, job.id)
        : "";
  const totals = summary
    ? `<span class="pill good">读取完整 ${summary.complete}</span>
       <span class="pill ${summary.partial ? "bad" : "neutral"}">部分未知 ${summary.partial}</span>
       <span class="pill bad">失败或停止 ${summary.failed}</span>`
    : `<span class="pill good">${planning ? "预检通过" : job.action === "check" ? "待安装" : "成功"} ${ok}</span>${appTask || panelTask ? "" : `<span class="pill neutral">已达标 ${skip}</span>`}<span class="pill bad">${planning ? "已排除" : "失败或停止"} ${failed.length}</span>`;
  const reading =
    appLogs ? "日志条数" : appTask || job.action === "timedReboot"
      ? "用户 / 版本码"
      : panelTask
        ? "班牌状态"
        : job.action === "install"
          ? "安装前 / 回读"
          : "读取版本";
  return `<div class="taskgrid"><div class="history box">${list.map((j) => `<button class="${j === job ? "chosen" : ""}" data-action="tab" data-arg="${e(j.id)}"><b>${e(j.title)}</b> · ${Object.keys(j.rows).length} 台<small>${clock(j.start)} ${j.recovered ? "中断恢复" : j.end ? "" : "进行中"}</small></button>`).join("")}</div>
    <div class="box panel"><div class="progress"><div class="spread"><h2>${e(job.title)}　${count} / ${rows.length}</h2>
    <span>${summaryButton}</span></div>
    <progress max="${rows.length}" value="${count}"></progress>
    <div class="row">${totals}</div>
    ${summary && summary.issues.length ? "<p>异常设备包含部分未知、读取失败和已停止的设备。选中后可在设备总览核对名单。</p>" : ""}
    ${job.action === "timedReboot" && job.dueAt ? `<p>计划重启时间　${clock(job.dueAt)}${job.end ? "" : "　请保持电脑唤醒和程序运行。"}</p>` : ""}
    ${planning ? "<p>本记录仅包含只读预检。请在应用管理页重新预检并确认，无法从历史记录直接执行。</p>" : ""}
    ${job.recovered ? "<p>已恢复中断前的记录。待核实设备请先使用「只查版本与空间」，程序不会自动重装。</p>" : ""}
    ${job.target ? `<p class="wrap">${e(job.target)}</p>` : ""}</div>
    ${table(
      ["设备", "阶段", reading, "用时", "详情"],
      rows
        .map(
          ([ip, r]) => `<tr>
     <td class="path">${e(ip)}</td><td>${statusPill(ip, r)}</td>
     <td class="wrap">${taskVersion(job, r.data)}</td><td class="nowrap">${r.start && r.data.stage !== "待核实" ? Math.max(0, Math.floor((r.end || Date.now() / 1000) - r.start)) + " 秒" : "—"}</td>
     <td class="wrap">${e(r.message)}${preflightLine(r.data)}<br>${btn("rowDetail", "查看记录", "", "link", false, ip)}${logButton(job, r, ip, true)}</td></tr>`,
        )
        .join(""),
    )}
    <div class="spread bottom"><small class="wrap">${e(job.csv || (job.end ? "本次未生成 CSV" : "结束后自动导出 CSV"))}</small>
    ${
      job.end && checked?.job.id === job.id && pending().length
        ? btn("pending", "安装待更新 (" + pending().length + ")", "", "primary", !!state.job)
        : job.end &&
            failed.length &&
            lastRequest?.id === job.id &&
            ["check", "install", "ping", "health"].includes(job.action)
          ? btn("retry", "重试未完成", "", "", !!state.job, job.id)
          : btn("folder", "输出目录", "folder")
    }</div></div></div>`;
}
function settings() {
  const s = state.settings;
  const fieldPath = (
    k,
    label,
    kind,
  ) => `<label class="label">${label}<div class="cols"><input class="grow" id="${k}" value="${e(s[k])}" placeholder="${e(state.tools[k] || "尚未配置")}" />
    ${btn("pickPath", "选择", "folder", "", false, kind)}</div></label>`;
  return `<div class="split"><div class="box stack"><h2>本机路径</h2>
   ${fieldPath("adb", "Android 调试桥 · adb.exe", "adb")}
   ${fieldPath("scrcpy", "投屏组件 · scrcpy.exe", "scrcpy")}
   ${fieldPath("output", "截图、录屏、文件和任务报告", "folder")}
   <p>留空时优先使用程序旁 platform 文件夹中的组件。投屏需要完整的 scrcpy Windows 压缩包及配套服务文件。</p>
   <p>设备清单、偏好和最近 30 次任务记录保存在当前 Windows 用户的本地数据目录。请妥善保管导出文件。</p></div>
   <div class="box stack"><h2>使用偏好</h2>
    <label class="label">安装并发<select id="parallel">${[1, 2, 3].map((i) => option(i, s.parallel, i + " 台")).join("")}</select></label>
    <label class="label">投屏和录屏画质<select id="quality">${["low", "standard", "high"].map((k, i) => option(k, s.quality, ["流畅", "标准", "高清"][i])).join("")}</select></label>
    <label class="label">窗口主题<select id="theme">${option("light", s.theme, "浅色") + option("dark", s.theme, "深色")}</select></label>
    <label class="row"><input type="checkbox" id="rememberApks" ${s.rememberApks ? "checked" : ""}>记住最近 12 个 APK</label>
    <small>仅在本机保存路径、版本与文件指纹。关闭并保存设置时会清空记录。</small>
    <div class="note">DroidQuay 1.5.3 · MIT<br>面向已授权的 Android 终端，添加设备仅支持私网 IPv4 地址，使用 ADB 端口 5555。</div></div></div>`;
}

function resetFilters() {
  query = "";
  status = "";
  group = "";
}
function clearHidden() {
  const shown = new Set(visible().map((d) => d.ip));
  selectOnly(ids().filter((ip) => shown.has(ip)));
}
function addDialog(text = "") {
  modal(
    "添加设备",
    `<label class="label">终端地址<textarea id="addresses" placeholder="10.0.2.11&#10;10.0.2.12" rows="6">${e(text)}</textarea></label>
   <p>仅支持私网 IPv4（10.0.0.0/8、172.16.0.0/12、192.168.0.0/16）。每行一个地址，也可用逗号、空格或分号分隔。CSV 首行使用 IP,名称,分组。重复地址保留原备注。</p>
   ${field("默认分组（可选）", "addGroup", group, "例如 一号楼")}`,
    async () => {
      const xs = await call("add", { text: $("addresses").value, group: $("addGroup").value });
      toast("已添加 " + (xs.length - state.devices.length) + " 台设备");
      state.devices = xs;
      resetFilters();
      selectOnly([]);
      go("home");
    },
    "添加",
  );
  $("addresses").focus();
}
function edit(ip) {
  const d = device(ip);
  modal(
    "编辑设备",
    `<p class="path">${e(ip)}</p>${field("设备名称", "editName", d.name)}${field("分组", "editGroup", d.group)}
    <p>型号　${e(d.model || "—")}<br>系统　${e(d.android || "—")}<br>存储可用　${e(d.space || "—")}<br>最近检测　${clock(d.seen)}</p>`,
    async () => {
      state.devices = await call("edit", { ip, name: $("editName").value, group: $("editGroup").value });
      resetFilters();
      render();
    },
    "保存",
  );
}
function more(ips) {
  const actions = [
    ["ping", "网络检测", "pulse"],
    ["health", "设备体检", "check"],
    ["logs", "获取日志", "doc"],
    ["screenshot", "截图", "photo"],
    ["deploy", "应用部署", "package"],
    ["wall", "屏幕监控", "cast"],
    ["group", "批量分组", "group"],
    ["reboot", "重启设备", "power"],
    ["remove", "移出名单", "x"],
  ];
  if (ips.length === 1) actions.splice(4, 0, ["mirror", "投屏", "device"], ["record", "录屏", "rec"]);
  modal(
    "设备操作 · " + ips.length + " 台",
    pickTargets(ips) +
      `<div class="dialog-grid">${actions.map(([a, t, s]) => btn("doMore", t, s, ["reboot", "remove"].includes(a) ? "danger" : "", false, a)).join("")}</div>`,
  );
  $("dialog")._ips = ips;
}
const panelActions = {
  panelStatus: "读取班牌状态",
  volume: "媒体音量",
  brightness: "屏幕亮度",
  timeout: "自动休眠",
  wake: "亮屏",
  sleep: "熄屏",
  timedReboot: "定时重启",
};
const sleepTime = (seconds) => (seconds < 60 ? seconds + " 秒" : seconds / 60 + " 分钟");
function panelDialog() {
  if (state.demo || state.job || !selected.size || page !== "home") return;
  panelTargets = ids();
  const percent = (key, min, hint) =>
    `<div class="panel-option">
      <label for="${key}"><b>${panelActions[key]}</b><small>${hint}</small></label>
      <div class="cols"><input type="number" id="${key}" min="${min}" max="100" value="50">%</div>
      ${btn(key, "设置" + (key === "volume" ? "音量" : "亮度"))}
    </div>`;
  modal(
    "班牌管理 · " + panelTargets.length + " 台",
    `<div id="panelOptions">
      <div class="row">
        <details class="grow"><summary>查看已选设备</summary>${pickTargets(panelTargets)}</details>
        ${btn("panelStatus", "读取班牌状态", "pulse", "primary")}
      </div>
      <div class="panel-group">
        ${percent("volume", 0, "按各设备可用档位调整")}
        ${percent("brightness", 1, "仅手动模式，最低 1%")}
        <div class="panel-option">
          <label for="timeout"><b>自动休眠</b><small>屏幕无操作时等待</small></label>
          <select id="timeout">${Model.panelTimeouts.map((v) => option(v, 300, sleepTime(v))).join("")}</select>
          ${btn("timeout", "设置休眠")}
        </div>
        <div class="panel-option">
          <div><b>屏幕开关</b><small>亮屏后仍需手动解锁</small></div>
          ${btn("wake", "亮屏") + btn("sleep", "熄屏")}
        </div>
      </div>
      <div class="panel-group">
        <div class="panel-option">
          <label for="timedReboot"><b>定时重启</b><small>仅一次，1 至 1440 分钟</small></label>
          <div class="cols"><input id="timedReboot" type="number" min="1" max="1440" value="10">分钟后</div>
          ${btn("timedReboot", "安排重启", "clock", "danger")}
        </div>
        <label class="label">重启后启动一次（可选）
          <input id="restartPackage" placeholder="填写第三方应用包名，留空仅重启" spellcheck="false" autocomplete="off">
        </label>
      </div>
    </div>`,
  );
}
function reviewPanel(action, button) {
  if (!$("dialog").open || !$("panelOptions")?.contains(button)) return;
  const ips = panelTargets;
  const valid = () =>
    ips?.length &&
    ips === panelTargets &&
    !state.demo &&
    !state.job &&
    page === "home" &&
    ips.length === selected.size &&
    ips.every((ip) => selected.has(ip) && device(ip));
  if (!valid()) throw Error("设备名单已变化，请重新打开班牌管理。");
  if (action === "panelStatus") {
    dismiss();
    return start(action, ips);
  }
  const params = Model.panelParams(action, $(action)?.value, $("restartPackage").value);
  const { value, restartPackage } = params;
  const risk = {
    volume: "将改变媒体播放音量，调高音量可能解除媒体静音。实际音量取决于设备可用档位。",
    brightness: "仅对手动模式生效。过低的亮度可能导致屏幕难以看清。",
    timeout: "将改变设备无操作后进入休眠的等待时间，实际效果受应用常亮和系统策略影响。",
    wake: "将唤醒屏幕，不会解锁设备。",
    sleep: "屏幕将熄灭，可能中断正在展示的内容或锁定设备。",
    timedReboot: "到期后分批重启，设备会暂时离线。请保持电脑唤醒和程序运行。等待期间暂停自动刷新并占用任务队列，可在任务中心停止。计划尚未开始且已超时 60 秒，或系统时间偏移超过 60 秒时，将放弃本次计划。",
  };
  const detail =
    action === "timedReboot"
      ? value + " 分钟后重启一次" +
        (restartPackage ? "\n重启后启动一次　" + restartPackage : "，仅安排重启")
      : action === "timeout"
        ? "无操作 " + sleepTime(value) + " 后休眠"
        : panelActions[action] + (value === undefined ? "" : "　" + value + "%");
  function confirm() {
    if (!$("dialog").open || dialogAction !== confirm) return;
    const ready = valid();
    dismiss();
    if (!ready) throw Error("设备名单已变化，未提交操作。请重新核对。");
    return start(action, ips, { ...params, confirmed: true });
  }
  modal(
    panelActions[action] + " · 核对 " + ips.length + " 台设备",
    `<div class="note wrap">${e(detail)}</div>${pickTargets(ips)}
      <p>${risk[action]}</p>
      ${restartPackage ? '<div class="notice">到期时逐台核对第三方应用、用户和版本。无法核实时该台不重启。重启后再次核对，仅本次尝试启动。</div>' : ""}`,
    confirm,
    action === "timedReboot" ? "确认安排重启" : "确认" + (value == null ? panelActions[action] : "设置"),
    ["sleep", "timedReboot"].includes(action),
  );
}
function approve(action, ips, params = {}, detail = "") {
  if (!ips.length) throw Error("请先选择设备。");
  if (action === "appPlan" || Object.hasOwn(appActions, action)) throw Error("请从应用管理重新预检。");
  if (action === "remove") {
    modal(
      "从名单移出 " + ips.length + " 台设备",
      `<p>仅移除本机登记的地址和备注，设备内的数据不会改变。</p>` + pickTargets(ips),
      async () => {
        state.devices = await call("remove", { ips });
        if (ips.some((ip) => checked?.job.rows[ip])) checked = null;
        if (ips.some((ip) => lastRequest?.ips.includes(ip))) lastRequest = null;
        clearInventory();
        ips.forEach((ip) => thumbs.delete(ip));
        resetFilters();
        selectOnly([]);
        go("home");
      },
      "移出名单",
      true,
    );
    return;
  }
  const descriptions = {
    reboot: "每台设备会暂时离线，请确认设备没有正在处理的工作。",
    install: "将检查当前版本，仅向符合条件的设备提交安装。已提交的安装无法通过停止任务撤回。",
    screenshot: "将读取设备当前画面并保存到本机，请确认画面可以采集。",
    logs: "将保存整机最近 2000 条日志，可能包含业务信息。如需指定应用，请前往「应用管理 → 获取应用日志」。",
    push: "文件将写入以下设备的共享目录，不覆盖同名文件。",
    pull: "将文件保存到本机输出目录。",
  };
  if (!descriptions[action]) return start(action, ips, params);
  modal(
    labels[action] + " · " + ips.length + " 台",
    `<p>${descriptions[action]}</p>${detail ? `<div class="note wrap">${e(detail)}</div>` : ""}${pickTargets(ips)}`,
    () => start(action, ips, { ...params, confirmed: true }),
    "确认" + labels[action],
    action === "reboot",
  );
}
function deploy(action, ips, pkgs = packages) {
  const detail = pkgs.map((p) => p.name + "　" + (p.label || "版本码") + " (" + p.code + ")").join("\n");
  return approve(action, ips, { packages: pkgs }, detail);
}
function beginScreen(ip, mode) {
  const record = mode === "record";
  modal(
    record ? "开始录屏" : "开始投屏",
    pickTargets([ip]) +
      `<p>${record ? "将无声录制设备画面并保存到本机。" : "在独立窗口显示设备画面，默认禁用远程控制。"}</p>
    ${record ? "" : '<label class="row"><input type="checkbox" id="control">允许鼠标与键盘操作这台设备</label>'}`,
    async () => {
      if (committing || inspecting || state.job) throw Error("请等待当前操作完成。");
      committing = true;
      try {
        state.sessions = await call("screen", {
          mode,
          ips: [ip],
          confirmed: true,
          control: !!$("control")?.checked,
        });
        if (!selected.has(ip)) selectOnly([ip]);
        go("screen");
      } finally {
        committing = false;
      }
    },
    record ? "开始录屏" : "打开投屏",
  );
}
async function start(action, ips, params) {
  if (committing || inspecting || state.job) throw Error("请等待当前操作完成。");
  committing = true;
  try {
    const payload = { action, ips, ...params };
    const job = await call("run", payload);
    state.job = job;
    lastRequest = { ...payload, id: job.id };
    if (["check", "install", "uninstall"].includes(action)) checked = null;
    if (action === "files") browse = null;
    if (["apps", "install", "uninstall"].includes(action)) clearInventory();
    if (action === "check") relation = "";
    // A slow preflight acknowledgement must not overwrite another page's unsaved form.
    if (action === "appPlan" && page !== "apps") return chromeUI();
    if (
      (action === "check" && page === "apps") ||
      ["apps", "appPlan", "files", "screenshot", "pull", "push"].includes(action)
    )
      render();
    else go("tasks");
  } finally {
    committing = false;
  }
}
function closeRequest() {
  if (committing || inspecting || watchStarting) {
    showError(new Error("操作正在启动，请稍后再关闭窗口。"));
    return;
  }
  if (state.job || Object.keys(state.sessions).length) {
    modal(
      "还有任务或屏幕会话正在运行",
      `<p>请先停止任务并等待投屏或录屏收尾，完成后再次关闭窗口。已经提交的操作不会被撤回。</p>`,
      async () => {
        if (state.job) await call("cancel");
        if (Object.keys(state.sessions).length) await call("stopAll");
      },
      "停止并等待",
      true,
    );
    return;
  }
  bridge.postMessage({ id: ++sequence, cmd: "close" });
}
async function act(action, arg, button) {
  if (action === "go") return go(arg);
  if (action === "dismiss") return dismiss();
  if (action === "confirm") {
    const fn = dialogAction;
    if (!fn) return;
    button.disabled = true;
    try {
      await fn();
      if (dialogAction === fn) dismiss();
    } finally {
      button.disabled = false;
    }
    return;
  }
  if (action === "filter" || action === "reset") {
    resetFilters();
    status = arg || "";
    clearHidden();
    render();
    return;
  }
  if (action === "add") return addDialog();
  if (action === "panels") return panelDialog();
  if (Object.hasOwn(panelActions, action)) return reviewPanel(action, button);
  if (action === "panelIssues") {
    const j = state.history.find((item) => item.id === arg && item.action === "panelStatus");
    if (!j?.end || state.job) throw Error("请在班牌状态查询完成后再选择设备。");
    const ips = Model.panelSummary(j.rows).issues.filter(device);
    if (!ips.length) throw Error("异常设备已移出名单。");
    resetFilters();
    selectOnly(ips);
    return go("home");
  }
  if (action === "monitorSetup") {
    const ips = ids();
    if (!ips.length) throw Error("请先勾选设备。");
    return modal(
      "自动刷新 ADB 状态 · " + ips.length + " 台",
      `<p>只检查以下设备，后续调整勾选不会更改刷新名单。任务运行时暂停，完成后继续。关闭程序后自动停止。</p>
       ${pickTargets(ips)}
       <label class="label">每轮完成后等待<select id="watchInterval">${[30, 60, 120].map((v) => option(v, 60, v + " 秒")).join("")}</select></label>
       <p>将尝试连接指定设备并检查 ADB 状态，不读取画面、不写入设备。未授权时请在设备端确认。</p>`,
      async () => {
        watchStarting = true;
        try {
          const interval = Number($("watchInterval").value);
          state.monitor = await call("startMonitor", { ips, interval, confirmed: true });
          observations.clear();
          render();
        } finally {
          watchStarting = false;
          queuedReadings.splice(0).forEach(handleReading);
        }
      },
      "开始刷新",
    );
  }
  if (action === "stopMonitor") {
    state.monitor = await call("stopMonitor");
    clearTimeout(watchTimer);
    watchTimer = null;
    pendingReadings.clear();
    observations.clear();
    if (status && visible().filter((d) => selected.has(d.ip)).length !== selected.size) status = "";
    render();
    toast("自动刷新已停止，列表显示最近一次手动检测结果");
    return;
  }
  if (action === "import") {
    const [path] = await call("pick", { kind: "list" });
    if (path) addDialog(await call("readList", { path }));
    return;
  }
  if (action === "edit") return edit(arg);
  if (action === "row" || action === "more") return more(arg ? [arg] : ids());
  if (action === "doMore") {
    const ips = $("dialog")._ips;
    dismiss();
    if (["wall", "deploy"].includes(arg)) {
      selectOnly(ips);
      go(arg === "wall" ? "screen" : "apk");
      return;
    }
    if (["mirror", "record"].includes(arg)) return beginScreen(ips[0], arg);
    if (arg === "group") {
      const current = device(ips[0])?.group || "";
      const same = ips.every((ip) => device(ip)?.group === current);
      return modal(
        "调整分组 · " + ips.length + " 台",
        pickTargets(ips) +
          field("新分组", "bulkGroup", same ? current : "", "填写分组名称") +
          '<label class="row"><input type="checkbox" id="ungroup">移出原分组，保留设备及名称</label>',
        async () => {
          const group = $("ungroup").checked ? "" : $("bulkGroup").value.trim();
          if (!group && !$("ungroup").checked) throw Error("请填写分组名称，或勾选移出原分组。");
          state.devices = await call("group", { ips, group });
          resetFilters();
          selectOnly(ips);
          render();
          toast("已更新 " + ips.length + " 台设备的分组");
        },
        "保存分组",
      );
    }
    return approve(arg, ips);
  }
  if (action === "testAll") {
    const ips = visible().map((d) => d.ip);
    if (!ips.length) throw Error("当前列表为空。");
    modal(
      "检测列表 · " + ips.length + " 台",
      `<p>使用 Ping 检测当前筛选列表内的全部地址。网络可达并不代表 ADB 已就绪。</p>${pickTargets(ips)}`,
      () => start("ping", ips, {}),
      "开始检测",
    );
    return;
  }
  if (action === "clearRecent") {
    return modal(
      "清空最近使用记录",
      "<p>清空本机记住的 APK 路径和版本。安装包文件与当前选择将保留。</p>",
      async () => {
        state.recent = await call("clearRecent");
        render();
      },
      "清空记录",
      true,
    );
  }
  if (action === "chooseApk" || action === "recentApk") {
    const previous = action === "recentApk" ? state.recent[Number(arg)] : null;
    return readPackages(previous);
  }
  if (action === "reports") {
    reportList = await call("reports");
    return modal(
      "历史报告",
      `<p>从默认和当前输出目录读取最近 200 份报告，也可打开其他目录中的 CSV 文件。</p>
      ${btn("pickReport", "打开其他 CSV", "folder")}
      <div class="timeline">${
        reportList.length
          ? reportList
              .map(
                (
                  r,
                  i,
                ) => `<div><div class="spread"><b>${e(r.title)}</b>${btn("readReport", "查看", "", "link", false, String(i))}</div>
      <small>${e(r.date)}</small><br><small class="wrap">${e(r.path)}</small></div>`,
              )
              .join("")
          : "<p>没有找到可读的报告。</p>"
      }</div>`,
    );
  }
  if (action === "readReport") return openReport(reportList[Number(arg)].path);
  if (action === "pickReport") {
    const [path] = await call("pick", { kind: "report" });
    if (path) await openReport(path);
    return;
  }
  if (action === "rowDetail") {
    detailRef = { jobId: currentJob().id, ip: arg };
    modal("设备详情 · " + arg, '<div class="stack" id="rowLog"></div>');
    refreshDetail();
    return;
  }
  if (action === "logPreview") return previewLog(detailRef);
  if (action === "openLog") return previewLog({ jobId: currentJob().id, ip: arg });
  if (["install", "pending", "check"].includes(action))
    return deploy(action === "pending" ? "install" : action, action === "pending" ? pending() : ids());
  if (action === "tab") {
    tab = arg;
    render();
    return;
  }
  if (action === "failed" || action === "retry") {
    const j = state.history.find((t) => t.id === arg);
    if (!j) throw Error("本批历史记录已失效，请重新选择任务。");
    const ips = Object.keys(j.rows).filter(
      (ip) => device(ip) && ["fail", "cancel"].includes(j.rows[ip].state),
    );
    if (!ips.length) throw Error("未完成的设备已移出名单。");
    if (action === "failed") {
      resetFilters();
      selectOnly(ips);
      return go("home");
    }
    if (arg !== lastRequest?.id || !["check", "install", "ping", "health"].includes(j.action))
      throw Error("当前任务无法直接重试，请重新选择操作。");
    if (j.action === "check") {
      resetFilters();
      selectOnly(ips);
    }
    return lastRequest.packages ? deploy(j.action, ips, lastRequest.packages) : approve(j.action, ips);
  }
  if (action === "cancel") {
    modal(
      "停止当前任务",
      "<p>尚未提交的操作将停止。已交给设备的操作无法撤回，请再次核实结果。</p>",
      async () => {
        await call("cancel");
        toast("已请求停止，请等待当前操作收尾。");
      },
      "停止任务",
      true,
    );
    return;
  }
  if (["mirror", "record"].includes(action)) return beginScreen(arg, action);
  if (action === "endScreen") return call(action, { ips: [arg] });
  if (action === "stopAll") {
    modal("结束所有投屏与录屏", pickTargets(Object.keys(state.sessions)), () => call("stopAll"), "结束全部");
    return;
  }
  if (action === "appView") {
    if (appView !== arg) appIntent = null;
    appView = arg;
    if (page !== "apps") go("apps");
    else render();
    return;
  }
  if (action === "compareApps") return deploy("check", ids());
  if (action === "relation") {
    relation = arg;
    render();
    return;
  }
  if (action === "selectMatches") return chooseComparisonRows();
  if (action === "appPage") {
    appPage += Number(arg);
    $("appResults").innerHTML = inventoryTable();
    return;
  }
  if (action === "rowApps" || action === "rowCompare" || action === "onlyRow") {
    if (!device(arg)) throw Error("设备名单已变化。");
    resetFilters();
    selectOnly([arg]);
    appView = action === "rowCompare" ? "compare" : "list";
    return go(action === "onlyRow" ? "home" : "apps");
  }
  if (action === "usePkg") {
    appIntent = null;
    selectedApp = arg;
    $("pkg").value = arg;
    return;
  }
  if (action === "appLogs") return appLogDialog();
  if (Object.hasOwn(appActions, action)) return planAppAction(action);
  if (["up", "enter", "files"].includes(action)) {
    if (action === "up") dir = dir.slice(0, -1).replace(/[^/]+$/, "");
    if (action === "enter") dir += arg + "/";
    return approve("files", ids(), { remote: dir });
  }
  if (action === "pull") return approve(action, ids(), { remote: dir + arg }, dir + arg);
  if (action === "push") {
    const [local] = await call("pick", { kind: "file" });
    if (local) return approve(action, ids(), { remote: dir, local }, local + " → " + dir);
    return;
  }
  if (action === "folder") return call("folder");
  if (action === "pickPath") {
    const [path] = await call("pick", { kind: arg });
    if (path) $(arg === "folder" ? "output" : arg).value = path;
    return;
  }
  if (action === "save") {
    let settings = {};
    for (const k of ["adb", "scrcpy", "output", "theme", "quality", "parallel"]) settings[k] = $(k).value;
    settings.parallel = Number(settings.parallel);
    settings.rememberApks = !!$("rememberApks").checked;
    Object.assign(state, await call("settings", { settings }));
    render();
    toast("设置已保存");
    return;
  }
  if (action in labels) return approve(action, ids());
}

function refreshProgress() {
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    if (page === "tasks") render();
    else if (page !== "settings") chromeUI();
    refreshDetail();
  });
}
function onMessage({ data: m }) {
  if (m.id != null) {
    const task = waiting.get(m.id);
    waiting.delete(m.id);
    if (task) m.ok ? task.resolve(m.result) : task.reject(new Error(m.error));
    return;
  }
  if (m.event === "closing") return closeRequest();
  if (m.event === "monitor") return handleReading(m);
  if (m.event === "progress" && state.job?.id === m.jobId) {
    state.job.rows[m.ip] = m.row;
    if (state.job.action === "apps" && Array.isArray(m.extra?.apps) && m.row.state === "ok")
      inventories.set(m.ip, m.extra.apps);
    if (m.extra?.files && m.ip === one()) browse = { kind: "files", ip: m.ip, dir, items: m.extra.files };
    refreshProgress();
  }
  if (m.event === "done") {
    const j = m.job;
    if (j.id !== state.job?.id) return;
    state.history = [j, ...state.history].slice(0, 30);
    state.devices = m.devices;
    if (m.monitor) state.monitor = m.monitor;
    const shown = new Set(visible().map((d) => d.ip));
    if (ids().some((ip) => !shown.has(ip))) resetFilters();
    state.job = null;
    const failed = Object.values(j.rows).filter((r) => r.state === "fail" || r.state === "cancel");
    if (j.action === "check" && lastRequest?.id === j.id)
      checked = { job: j, signature: Model.signature(lastRequest.ips, lastRequest.packages) };
    if (
      j.action === "apps" &&
      lastRequest?.id === j.id &&
      Model.signature(lastRequest.ips, []) === Model.signature(ids(), [])
    ) {
      inventoryJob = {
        job: j,
        signature: Model.signature(ids(), []),
        items: Model.inventory(ids(), inventories),
      };
    }
    if (j.action === "screenshot") loadPreviews(j.rows);
    if (j.action === "push") browse = null;
    if ($("dialog").open && $("dialog").querySelector(".danger")?.textContent === "停止任务") dismiss();
    if (page !== "settings") render();
    else chromeUI();
    refreshDetail();
    if (j.action === "appPlan") {
      reviewAppPlan(j);
      if (m.warning) showError(new Error(m.warning));
      return;
    }
    toast(
      m.warning ||
        (failed.length ? j.title + " · " + failed.length + " 台未完成，详情见任务中心" : j.title + "已完成"),
      !!m.warning || !!failed.length,
    );
  }
  if (m.event === "media") {
    if (["ended", "error"].includes(m.status)) delete state.sessions[m.ip];
    else state.sessions[m.ip] = { mode: m.mode, status: m.status };
    if (page === "screen") render();
    else chromeUI();
    toast(m.ip + "　" + m.message, m.status === "error");
  }
}
let wallGeneration = 0;
async function loadPreviews(rows) {
  const generation = ++wallGeneration;
  const { ips } = Model.previewBatch(rows, thumbs);
  // Read one image at a time so a large batch cannot flood the desktop bridge.
  for (const ip of ips) {
    try {
      const data = await call("image", { ips: [ip] });
      if (generation !== wallGeneration) return;
      if (device(ip)) thumbs.set(ip, data);
    } catch (error) {
      if (generation !== wallGeneration) return;
      showError(error);
    }
  }
  if (page === "screen") render();
}
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-action]");
  if (!$("deviceMenu").hidden) hideDeviceMenu();
  if (b && !b.disabled) act(b.dataset.action, b.dataset.arg, b).catch(showError);
});
document.addEventListener("change", (ev) => {
  const t = ev.target;
  if (t.id === "comparePkg") {
    comparisonPackage = t.value;
    relation = "";
    render();
  }
  if (t.id === "status" || t.id === "group") {
    status = $("status").value;
    group = $("group").value;
    clearHidden();
    paintDevices();
  }
  if (t.id === "all" || t.dataset.check) {
    appIntent = null;
    panelTargets = null;
    const changed = t.id === "all" ? visible().map((d) => d.ip) : [t.dataset.check];
    for (const ip of changed) t.checked ? selected.add(ip) : selected.delete(ip);
    if (state.job?.action !== "apps") clearInventory();
    browse = null;
    dir = "/sdcard/";
    const scroll = $("deviceList").querySelector(".scroll")?.scrollTop;
    paintDevices();
    if (scroll) $("deviceList").querySelector(".scroll").scrollTop = scroll;
  }
});
document.addEventListener("input", (ev) => {
  if (ev.target.id === "query") {
    query = ev.target.value;
    clearHidden();
    paintDevices();
  }
  if (ev.target.id === "appSearch") {
    appSearch = ev.target.value;
    appPage = 0;
    $("appResults").innerHTML = inventoryTable();
  }
  if (ev.target.id === "pkg") {
    appIntent = null;
    selectedApp = ev.target.value;
  }
});
document.addEventListener("dblclick", (ev) => {
  const row = ev.target.closest("tr[data-ip]");
  if (row && !ev.target.closest("button,input")) edit(row.dataset.ip);
});
bridge?.addEventListener("message", onMessage);
call("init")
  .then((result) => {
    state = result;
    columns = Columns.create(paintDevices, { demo: state.demo });
    render();
    if (state.startupWarning) toast(state.startupWarning, true);
    document.body.dataset.ready = "true";
  })
  .catch((err) => {
    $("page").textContent = "启动失败 · " + err.message;
  });
