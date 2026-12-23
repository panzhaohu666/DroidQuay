"use strict";
const Model = {
  esc: (v) =>
    String(v ?? "").replace(
      /[<>&"']/g,
      (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" })[c],
    ),
  filter: (rows, query, group, status) =>
    rows.filter(
      (d) =>
        (!group || d.group === group) &&
        (!status || (d.online == null ? "unknown" : d.online ? "online" : "offline") === status) &&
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
  pending(checked, ips, packages) {
    if (
      !checked ||
      !checked.job.end ||
      checked.job.action !== "check" ||
      checked.signature !== this.signature(ips, packages)
    )
      return [];
    return ips.filter((ip) => checked.job.rows[ip]?.state === "ok");
  },
};
if (typeof module !== "undefined") module.exports = Model;
