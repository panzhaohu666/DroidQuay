"use strict";
// A drop may supply file objects only. The native host resolves and checks their local paths.
let inspecting = false;
async function readPackages(previous, files = null) {
  if (inspecting || committing || state.job || state.demo) throw Error("请在正式窗口空闲时选择安装包。");
  const origin = page;
  inspecting = true;
  try {
    let paths;
    if (files) {
      if (!files.length || files.some((f) => !/\.apk$/i.test(f.name))) throw Error("请只拖入 APK 文件。");
      if (!bridge?.postMessageWithAdditionalObjects)
        throw Error("当前运行库不支持拖入，请点击「选择 APK」。");
      paths = await call("dropApks", {}, files);
    } else paths = previous ? [previous.path] : await call("pick", { kind: "apks" });
    if (!paths.length) return;
    packages = [];
    checked = null;
    relation = "";
    comparisonPackage = "";
    if (lastRequest?.packages) lastRequest = null;
    if (files && origin === page && page === "apps") appView = "compare";
    if (files && origin === page && page === "home") go("apk");
    else if (page === "apk" || page === "apps") render();
    const result = await call("inspect", {
      paths,
      withRecent: true,
      ...(previous ? { stamp: previous.stamp } : {}),
    });
    packages = result.packages;
    state.recent = result.recent;
    if (page === "apk" || page === "apps") render();
    if (files) toast("已读取 " + packages.length + " 个 APK，没有提交安装");
  } catch (error) {
    if (files && packages.length) throw Error(error.message + " 已保留原安装包，请核对后再操作。");
    throw error;
  } finally {
    inspecting = false;
  }
}
function acceptsFiles() {
  return (
    state &&
    !state.demo &&
    !state.job &&
    !inspecting &&
    !committing &&
    !$("dialog").open &&
    ["home", "apk", "apps"].includes(page)
  );
}
document.addEventListener("dragover", (event) => {
  event.preventDefault();
  const active = acceptsFiles() && Array.from(event.dataTransfer?.types || []).includes("Files");
  if (event.dataTransfer) event.dataTransfer.dropEffect = active ? "copy" : "none";
  $("dropHint").hidden = !active;
});
document.addEventListener("dragleave", (event) => {
  if (!event.relatedTarget) $("dropHint").hidden = true;
});
document.addEventListener("drop", (event) => {
  event.preventDefault();
  $("dropHint").hidden = true;
  if (!acceptsFiles()) return;
  hideDeviceMenu();
  readPackages(null, Array.from(event.dataTransfer?.files || [])).catch(showError);
});
function hideDeviceMenu() {
  $("deviceMenu").hidden = true;
}
document.addEventListener("contextmenu", (event) => {
  hideDeviceMenu();
  const row = event.target.closest("tr[data-ip]");
  if (!row || page !== "home" || $("dialog").open) return;
  event.preventDefault();
  const ip = row.dataset.ip,
    menu = $("deviceMenu");
  menu.innerHTML =
    `<small class="path">${e(ip)}</small>` +
    btn("rowApps", "查看应用清单", "grid", "flat", false, ip) +
    btn("rowCompare", "对比 APK", "package", "flat", false, ip) +
    btn("onlyRow", "只选这台设备", "check", "flat", false, ip) +
    btn("edit", "编辑设备", "device", "flat", !!state.job, ip) +
    btn("row", "更多操作", "arrow", "flat", false, ip);
  menu.hidden = false;
  const rect = row.getBoundingClientRect();
  menu.style.left =
    Math.max(4, Math.min(event.clientX || rect.left + 35, window.innerWidth - menu.offsetWidth - 8)) + "px";
  menu.style.top =
    Math.max(4, Math.min(event.clientY || rect.bottom, window.innerHeight - menu.offsetHeight - 8)) + "px";
  menu.querySelector("button").focus({ preventScroll: true });
});
document.addEventListener("keydown", (event) => {
  const menu = $("deviceMenu");
  if (menu.hidden) return;
  if (event.key === "Escape" || event.key === "Tab") hideDeviceMenu();
  if (["ArrowDown", "ArrowUp"].includes(event.key)) {
    event.preventDefault();
    const buttons = Array.from(menu.querySelectorAll("button:not(:disabled)"));
    const i = buttons.indexOf(document.activeElement) + (event.key === "ArrowDown" ? 1 : -1);
    buttons[(i + buttons.length) % buttons.length].focus();
  }
});
window.addEventListener("blur", hideDeviceMenu);
window.addEventListener("resize", hideDeviceMenu);
document.addEventListener("scroll", hideDeviceMenu, true);
