"use strict";

const Columns = (() => {
  const model = typeof module === "undefined" ? Model : require("./model.js");
  const preference = "DroidQuay.deviceColumns.v1";
  const keys = ["name", "ip", "group", "status", "seen"];
  const minimum = [124, 138, 84, 126, 108];
  const maximum = 640;
  const collator = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });
  const clamp = (value, index) => Math.max(minimum[index], Math.min(maximum, Math.round(value)));

  function value(row, key) {
    if (key === "status") return { online: 1, offline: 2 }[model.stateKey(row)];
    return row[key] || null;
  }

  function create(repaint, { demo = false, storage } = {}) {
    const defaults = () => ({ key: "", direction: 1, widths: null });
    let settings = defaults(),
      table,
      scrollLeft = 0;

    // WebView profiles can disable local storage. Keep the session usable in that case.
    function local(visit) {
      if (demo) return;
      try {
        const store = storage ?? globalThis.window?.localStorage;
        if (store) visit(store);
      } catch (error) {
        if (!["SecurityError", "QuotaExceededError", "SyntaxError"].includes(error.name)) throw error;
      }
    }
    local((store) => {
      const saved = JSON.parse(store.getItem(preference) || "null");
      if (!saved || !(saved.key === "" || keys.includes(saved.key)) || ![1, -1].includes(saved.direction))
        return;
      const { key, direction, widths } = saved;
      if (
        widths !== null &&
        !(
          Array.isArray(widths) &&
          widths.length === keys.length &&
          widths.every((v, i) => Number.isInteger(v) && v === clamp(v, i))
        )
      )
        return;
      settings = { key, direction, widths };
    });
    function save() {
      local((store) => {
        if (settings.key || settings.widths) store.setItem(preference, JSON.stringify(settings));
        else store.removeItem(preference);
      });
    }
    function sort(rows) {
      const { key, direction } = settings;
      if (!key) return rows;
      return [...rows].sort((a, b) => {
        const x = value(a, key),
          y = value(b, key);
        if (x == null || y == null) return Number(x == null) - Number(y == null);
        return direction * (typeof x === "number" ? x - y : collator.compare(x, y));
      });
    }
    function toggle(key) {
      if (!keys.includes(key)) return;
      const repeat = key === settings.key;
      settings.key = repeat && settings.direction < 0 ? "" : key;
      settings.direction = repeat && settings.direction > 0 ? -1 : 1;
      save();
      repaint();
      table?.querySelector('[data-sort="' + key + '"]')?.focus({ preventScroll: true });
    }
    function reset() {
      settings = defaults();
      scrollLeft = 0;
      save();
      repaint();
      table?.querySelector('[data-sort="name"]')?.focus({ preventScroll: true });
    }

    // Freeze the five data widths on first edit. The action column absorbs spare space.
    function applyWidths() {
      if (!table || !settings.widths) return;
      table.classList.add("sized");
      table.style.minWidth = settings.widths.reduce((sum, w) => sum + w, 48 + 196) + "px";
      table.querySelectorAll("[data-resize]").forEach((handle, index) => {
        const width = settings.widths[index];
        handle.parentElement.style.width = width + "px";
        handle.setAttribute("aria-valuenow", width);
      });
      table.querySelector(".columns-reset").hidden = false;
    }
    function resize(widths, index, next, persist = true) {
      settings.widths = widths.map((w, i) => clamp(i === index ? next : w, i));
      applyWidths();
      if (persist) save();
      return settings.widths;
    }
    function bindHandle(handle, index, cells) {
      const measure = () => settings.widths || cells.map((cell) => cell.getBoundingClientRect().width);
      handle.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        const current = measure();
        resize(current, index, current[index] + (event.key === "ArrowLeft" ? -8 : 8));
      });
      handle.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        const start = measure(),
          x = event.clientX;
        // The table can be redrawn by a status refresh while dragging.
        const root = document.documentElement;
        root.setPointerCapture(event.pointerId);
        root.classList.add("column-drag");
        function move(e) {
          if (e.pointerId === event.pointerId) resize(start, index, start[index] + e.clientX - x, false);
        }
        function finish(e) {
          if (e.pointerId !== event.pointerId) return;
          root.classList.remove("column-drag");
          root.removeEventListener("pointermove", move);
          root.removeEventListener("lostpointercapture", finish);
          save();
        }
        root.addEventListener("pointermove", move);
        root.addEventListener("lostpointercapture", finish);
      });
    }
    function attach(element) {
      table = element;
      if (!table) return;
      const headings = Array.from(table.querySelectorAll("thead th"));
      const cells = headings.slice(1, -1);
      table.classList.add("device-columns");
      cells.forEach((cell, i) => {
        const key = keys[i],
          label = cell.textContent;
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.sort = key;
        button.title = "按" + label + "排序，再次点击切换方向，第三次恢复原顺序";
        button.textContent = label;
        button.addEventListener("click", () => toggle(key));
        if (settings.key === key)
          cell.setAttribute("aria-sort", settings.direction > 0 ? "ascending" : "descending");
        const handle = document.createElement("span");
        handle.dataset.resize = key;
        handle.tabIndex = 0;
        handle.title = "拖动或按左右方向键调整列宽";
        handle.setAttribute("role", "separator");
        handle.setAttribute("aria-label", label + "列宽");
        handle.setAttribute("aria-orientation", "vertical");
        handle.setAttribute("aria-valuemin", minimum[i]);
        handle.setAttribute("aria-valuemax", maximum);
        bindHandle(handle, i, cells);
        cell.replaceChildren(button, handle);
      });
      const restore = document.createElement("button");
      restore.type = "button";
      restore.className = "columns-reset";
      restore.textContent = "恢复默认";
      restore.title = "恢复默认列宽和排序";
      restore.hidden = !settings.key && !settings.widths;
      restore.addEventListener("click", reset);
      headings.at(-1).append(restore);
      applyWidths();
      if (!settings.widths) {
        const measured = cells.map((cell, i) => clamp(cell.getBoundingClientRect().width, i));
        cells.forEach((cell, i) =>
          cell.querySelector("[data-resize]").setAttribute("aria-valuenow", measured[i]),
        );
      }
      const scroll = table.parentElement;
      scroll.scrollLeft = scrollLeft;
      scroll.addEventListener("scroll", () => {
        if (element === table) scrollLeft = scroll.scrollLeft;
      });
    }
    return {
      sort,
      attach,
      toggle,
      reset,
      resize,
      get widths() {
        return settings.widths;
      },
    };
  }
  return { create };
})();
if (typeof module !== "undefined") module.exports = Columns;
