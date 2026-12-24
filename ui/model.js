"use strict";
const Model = {
  esc: (v) =>
    String(v ?? "").replace(
      /[<>&"']/g,
      (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" })[c],
    ),
  observed(device, entry, monitor) {
    if (
      !monitor?.active ||
      !entry ||
      monitor.generation !== entry.generation ||
      entry.ip !== device.ip ||
      !monitor.ips.includes(device.ip) ||
      entry.seen < (device.seen || 0)
    )
      return device;
    return {
      ...device,
      source: "monitor",
      adbStatus: entry.status,
      statusHint: entry.message,
      online: entry.online,
      seen: entry.seen,
    };
  },
  statusText(d) {
    if (d.adbStatus)
      return (
        { online: "ADB 在线", offline: "ADB 未连接", unauthorized: "未授权", error: "检查异常" }[
          d.adbStatus
        ] || "待确认"
      );
    if (d.online == null) return "未检测";
    if (d.source === "ping") return d.online ? "Ping 可达" : "Ping 未响应";
    return d.online ? "可达" : "未响应";
  },
  stateKey(d) {
    if (d.adbStatus) return d.adbStatus === "online" ? "online" : "offline";
    return d.online == null ? "unknown" : d.online ? "online" : "offline";
  },
  stageInfo(d) {
    const parts = [];
    if (d.packageIndex && d.packageTotal) parts.push("第 " + d.packageIndex + "/" + d.packageTotal + " 个包");
    if (d.reconnects) parts.push("重连 " + d.reconnects + " 次");
    return parts.join(" · ");
  },
  filter: (rows, query, group, status) =>
    rows.filter(
      (d) =>
        (!group || d.group === group) &&
        (!status || Model.stateKey(d) === status) &&
        [d.ip, d.name, d.model, d.group].join(" ").toLowerCase().includes(query.trim().toLowerCase()),
    ),
  signature: (ips, packages) => JSON.stringify([[...ips].sort(), packages.map((p) => p.stamp)]),
  previewBatch(rows, cache) {
    const ips = [];
    for (const [ip, row] of Object.entries(rows)) {
      cache.delete(ip);
      if (row.state === "ok") ips.push(ip);
    }
    const total = ips.length;
    ips.length = Math.min(48, total);
    while (cache.size + ips.length > 48) cache.delete(cache.keys().next().value);
    return { ips, total };
  },
  inventory(ips, lists) {
    return ips.flatMap((ip) => {
      const list = lists.get(ip);
      if (!list?.length) return [{ ip, status: list ? "empty" : "unknown" }];
      return list.map(({ name, version }) => ({ ip, status: "installed", name, version }));
    });
  },
  appPreview(job, request, ips, target) {
    if (
      job.action !== "appPlan" ||
      job.interrupted ||
      request?.action !== "appPlan" ||
      !job.id ||
      job.id !== request.id ||
      !Number.isFinite(job.end) ||
      !["launch", "stopApp", "uninstall"].includes(job.operation) ||
      job.operation !== request.operation ||
      !target ||
      job.target !== target ||
      target !== request.package ||
      this.signature(ips, []) !== this.signature(request.ips, []) ||
      this.signature(ips, []) !== this.signature(Object.keys(job.rows), [])
    )
      return null;
    const eligible = [],
      excluded = [];
    // Keep longVersionCode exact and reject Android's special user and version values.
    const valid = (s, max) => typeof s === "string" && /^(0|[1-9]\d{0,18})$/.test(s) && BigInt(s) <= max;
    for (const ip of ips) {
      const { state, message, data } = job.rows[ip];
      if (state === "cancel") return null;
      if (state === "ok" && valid(data?.userId, 2147483647n) && valid(data?.versionCode, 9223372036854775807n))
        eligible.push({ ip, userId: data.userId, versionCode: data.versionCode });
      else
        excluded.push({ ip, reason: (state === "fail" && message) || "无法核实当前用户和版本码" });
    }
    return { operation: job.operation, planId: job.id, target, expires: job.end + 300, eligible, excluded };
  },
  appSubmission(preview, confirmPackage, now = Date.now() / 1000) {
    const { operation, planId, target, expires, eligible } = preview;
    if (!eligible.length || now >= expires || (operation === "uninstall" && confirmPackage !== target))
      return null;
    return {
      action: operation,
      planId,
      package: target,
      confirmed: true,
      ips: eligible.map((row) => row.ip),
      ...(operation === "uninstall" ? { confirmPackage } : {}),
    };
  },
  matches(checked, ips, packages) {
    return (
      checked?.job.end &&
      checked.job.action === "check" &&
      checked.signature === this.signature(ips, packages)
    );
  },
  comparisons(checked, ips, packages, pkg) {
    if (!this.matches(checked, ips, packages) || !packages.some((p) => p.name === pkg)) return [];
    return ips.map((ip) => {
      const row = checked.job.rows[ip];
      const details = row?.state !== "cancel" && row?.data?.comparisons?.[pkg];
      return {
        ip,
        relation: details?.relation || "unknown",
        version: details?.version || "",
        message: row?.message || "",
        state: row?.state,
      };
    });
  },
  pending(checked, ips, packages) {
    if (!this.matches(checked, ips, packages)) return [];
    return ips.filter((ip) => checked.job.rows[ip]?.state === "ok");
  },
};
if (typeof module !== "undefined") module.exports = Model;
