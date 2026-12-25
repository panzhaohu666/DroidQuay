"""Local JSON command dispatcher. Only explicit, registered devices are eligible."""

import base64
import copy
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from . import app_logs, archives, extras, jobs, panels
from .app_actions import WRITES, validate_package, validate_plan
from .batch_log import _report_row
from .media import Sessions
from .monitor import Monitor
from .operations import _ops_targets
from .recovery import InstallJournal
from .storage import Registry, device_rows, line, read_list, settings

NAMES = {
    "ping": "网络检测",
    "health": "设备体检",
    "logs": "获取日志",
    "appLogs": "获取应用日志",
    "screenshot": "截图",
    "check": "查询版本",
    "install": "安装应用",
    "reboot": "重启设备",
    "apps": "读取应用",
    "appPlan": "应用预检",
    "launch": "批量启动",
    "stopApp": "批量停止",
    "uninstall": "批量卸载",
    "clearCache": "清理应用缓存",
    "panelStatus": "班牌状态",
    "brightness": "调节亮度",
    "volume": "调节媒体音量",
    "timeout": "设置休眠时间",
    "wake": "亮屏",
    "sleep": "熄屏",
    "timedReboot": "定时重启",
    "files": "浏览目录",
    "pull": "下载文件",
    "push": "上传文件",
}
EXTRA = {"apps", "appPlan", *WRITES, *panels.ACTIONS, "files", "pull", "push"}
CONFIRM = {
    "install",
    "reboot",
    "timedReboot",
    *(set(panels.ACTIONS) - {"panelStatus"}),
    *WRITES,
    "push",
    "pull",
    "logs",
    "appLogs",
    "screenshot",
}
FINAL = {"ok", "skip", "fail", "cancel"}


def default_platform():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parents[1] / "platform"
    return Path(__file__).resolve().parents[1] / "platform"


def validate_tool(path, key):
    p = Path(path)
    if (
        not p.is_absolute()
        or str(p).startswith("\\\\")
        or p.name.lower() != key + ".exe"
        or not p.is_file()
    ):
        raise ValueError("在系统设置中选择本机 " + key + ".exe。")
    return str(p)


class Console:
    def __init__(self, root, send, demo=False):
        self.db = Registry(root, demo)
        self.send = send
        self.screens = Sessions(self.media_event)
        self.monitor = Monitor(send)
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.job = None
        self.thread = None
        self.packages = []
        self.app_plan = None
        self.views = {}
        self.journal = InstallJournal(self.db.root)
        self.journal_warning = ""
        self.startup_warning = "" if demo else self._recover_install()

    def _recover_install(self):
        try:
            job = self.journal.recover()
            if job is None:
                return ""
            if any(j["id"] == job["id"] for j in self.db.history):
                self.journal.finish()
                return ""
            self.db.history = [job] + self.db.history[:29]
            self.db.save()
            self.journal.finish()
        except (OSError, ValueError, RecursionError) as exc:
            return f"安装恢复记录处理失败，已保留原记录。请检查本地工作区。{exc}"
        return "已恢复上次中断的安装记录。请在任务中心查看待核实设备，先查版本与空间。"

    def tools(self):
        opts = dict(self.db.prefs)
        for key in ("adb", "scrcpy"):
            if not opts[key]:
                p = default_platform() / (key + ".exe")
                if p.is_file():
                    opts[key] = str(p)
        if not opts["output"]:
            opts["output"] = str(self.db.root / "Exports")
        return opts

    def media_event(self, ip, mode, status, message):
        self.send(dict(event="media", ip=ip, mode=mode, status=status, message=message))

    def targets(self, req):
        raw = req.get("ips")
        if not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
            raise ValueError("请勾选设备。")
        ips = _ops_targets(raw)
        if any(ip not in self.db.devices for ip in ips):
            raise ValueError("名单已变更，请重新选择设备。")
        return ips

    def handle(self, req):
        with self.lock:
            return self._handle(req)

    def _remember_plan(self, job, adb):
        # Only this process can issue a plan. History and imported reports cannot.
        rows = job["rows"]
        if job.get("interrupted") or self.cancel.is_set() or any(
            row["state"] not in ("ok", "fail") for row in rows.values()
        ):
            job["interrupted"] = True
            return
        expected = {
            ip: {key: row["data"].get(key) for key in ("userId", "versionCode")}
            for ip, row in rows.items()
            if row["state"] == "ok"
        }
        if expected:
            self.app_plan = dict(
                id=job["id"],
                operation=job["operation"],
                package=job["target"],
                adb=adb,
                expected=expected,
                expires=time.monotonic() + 300,
            )

    @staticmethod
    def _approved_targets(plan, req, ips, adb):
        if (
            not plan
            or time.monotonic() >= plan["expires"]
            or plan["id"] != req.get("planId")
            or plan["operation"] != req["action"]
            or plan["package"] != req["package"]
            or plan["adb"] != adb
            or ips != req["ips"]
        ):
            raise ValueError("应用预检已失效或与本次操作不符，请重新预检。")
        if req["action"] == "uninstall" and req.get("confirmPackage") != plan["package"]:
            raise ValueError("请完整输入目标包名并重新确认卸载。")
        return validate_plan(ips, plan["expected"])

    def _log_preview(self, req):
        # Resolve an actual completed capture. The UI never supplies a file path.
        job = self.job
        if not job or job["id"] != req["jobId"]:
            job = next((j for j in self.db.history if j["id"] == req["jobId"]), None)
        ip = req["ip"]
        folder = job and {"logs": "设备日志", "appLogs": "应用日志"}.get(job["action"])
        row = folder and job["rows"].get(ip)
        if "path" in req or not row or row["state"] != "ok":
            raise ValueError("未找到这台设备的已完成日志。")
        path = Path(row["data"].get("path", ""))
        if (
            path.parent.name != folder
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parent.parent.name)
            or not re.fullmatch(re.escape(ip) + r"_\d{6}_\d{9}(?:_\d+)?\.txt", path.name)
        ):
            raise ValueError("日志路径不正确。")
        query = req.get("query", "")
        if not isinstance(query, str) or len(query) > 128:
            raise ValueError("请输入不超过 128 个字符的关键词。")
        with archives._local(path).open("rb") as stream:
            return self._read_log(stream, query.strip().casefold())

    @staticmethod
    def _read_log(stream, query):
        limit = 256 * 1024
        size = stream.seek(0, os.SEEK_END)
        if size > 64 * 1024 * 1024 + 3:  # Allow the UTF-8 BOM added during export.
            raise ValueError("日志超过 64 MiB，请在输出目录查看。")
        if not query:
            stream.seek(max(0, size - limit))
            tail = stream.read(limit)
            truncated = size > limit
        else:
            stream.seek(0)
            tail = bytearray()
            truncated = False
            # Search the complete captured file, keeping only recent matching lines.
            while size and (line := stream.readline(size)):
                size -= len(line)
                if query in line.decode("utf-8", "replace").casefold():
                    tail.extend(line[-limit:])
                    truncated |= len(line) > limit or len(tail) > limit
                    if len(tail) > 2 * limit:
                        del tail[:-limit]
            if not tail:
                return "没有匹配的日志。"
        notice = ""
        if truncated:
            # A byte offset may land inside the first UTF-8 code point.
            tail = re.sub(rb"^[\x80-\xbf]{1,3}", b"", tail[-limit:])
            notice = ("匹配内容较多，" if query else "") + "仅显示末尾 256 KiB，请在输出目录查看全文。\n"
        return notice + tail.decode("utf-8-sig", "replace")

    def _inspect(self, req):
        self.packages = []
        db = self.db
        packages = jobs.inspect_apks(req["paths"])
        if "stamp" in req and (len(packages) != 1 or packages[0]["stamp"] != req["stamp"]):
            raise ValueError("最近使用的 APK 内容已改变，请重新选择安装包并核对版本。")
        if db.prefs["rememberApks"]:
            old = db.recent
            paths = {Path(p["path"]) for p in packages}
            db.recent = (packages + [p for p in old if Path(p["path"]) not in paths])[:12]
            try:
                db.save()
            except Exception:
                db.recent = old
                raise
        self.packages = packages
        if req.get("withRecent"):
            return dict(packages=packages, recent=db.recent)
        return packages

    def _handle(self, req):
        cmd = req.get("cmd")
        db = self.db
        if cmd == "init":
            return dict(
                devices=list(db.devices.values()),
                history=db.history,
                recent=db.recent,
                settings=db.prefs,
                tools=self.tools(),
                demo=db.demo,
                sessions=self.screens.snapshot(),
                monitor=self.monitor.snapshot(),
                startupWarning=self.startup_warning,
                job=self.job,
            )
        if db.demo:
            raise ValueError("演示模式仅供预览，请正常启动后使用。")
        if cmd == "stopMonitor":
            return self.monitor.stop()
        if cmd == "logPreview":
            return self._log_preview(req)
        if cmd == "cancel":
            self.app_plan = None
            self.cancel.set()
            return True
        if cmd == "stopAll":
            self.screens.stop_all()
            return True
        if cmd == "endScreen":
            self.screens.stop(self.targets(req)[0])
            return True
        if cmd == "folder":
            folder = Path(self.tools()["output"])
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder), "explore")
            return True
        if cmd == "image":
            file = self.views[self.targets(req)[0]]
            if file.suffix.lower() != ".png" or file.stat().st_size > 12 * 1024 * 1024:
                raise ValueError("预览过大，请在输出目录查看。")
            return "data:image/png;base64," + base64.b64encode(
                file.read_bytes()
            ).decode("ascii")
        if self.job is not None:
            raise ValueError("请先等待本批任务完成，或在任务中心停止任务。")
        if cmd in ("settings", "add", "edit", "remove", "group", "screen"):
            self.app_plan = None
        if cmd == "startMonitor":
            if req.get("confirmed") is not True:
                raise ValueError("请先确认自动刷新的设备清单。")
            ips = self.targets(req)
            adb = validate_tool(self.tools()["adb"], "adb")
            return self.monitor.start(ips, adb, req.get("interval", 60))
        if cmd == "readList":
            return read_list(req["path"])
        if cmd == "reports":
            return archives.list_reports(db.root, self.tools()["output"])
        if cmd == "readReport":
            return archives.read_report(req["path"])
        if cmd in ("settings", "add", "edit", "remove", "group", "clearRecent"):
            snapshot = copy.deepcopy((db.prefs, db.devices, db.recent))
            try:
                if cmd == "settings":
                    if self.screens.snapshot():
                        raise ValueError("请先结束投屏和录屏。")
                    updated = settings(req["settings"])
                    if self.monitor.snapshot()["active"] and db.prefs["adb"] != updated["adb"]:
                        raise ValueError("请先停止自动刷新，再更换 ADB 路径。")
                    db.prefs = updated
                    if not db.prefs["rememberApks"]:
                        db.recent = []
                if cmd == "clearRecent":
                    db.recent = []
                if cmd == "group":
                    group = line(req["group"])
                    for ip in self.targets(req):
                        db.devices[ip]["group"] = group
                if cmd == "add":
                    for d in device_rows(req["text"], line(req.get("group", ""))):
                        db.devices.setdefault(d["ip"], d)
                    if len(db.devices) > 1000:
                        raise ValueError("单个工作区最多保存 1000 台设备。")
                if cmd == "edit":
                    db.devices[req["ip"]].update(
                        name=line(req["name"]), group=line(req["group"])
                    )
                if cmd == "remove":
                    ips = self.targets(req)
                    if set(ips).intersection(self.monitor.snapshot()["ips"]):
                        raise ValueError("请先停止自动刷新，再移出这些设备。")
                    if set(ips) & self.screens.snapshot().keys():
                        raise ValueError("请先结束这些设备的投屏或录屏。")
                    for ip in ips:
                        db.devices.pop(ip)
                        self.views.pop(ip, None)
                db.save()
            except Exception:
                db.prefs, db.devices, db.recent = snapshot
                raise
            if cmd == "settings":
                return dict(settings=db.prefs, tools=self.tools(), recent=db.recent)
            if cmd == "clearRecent":
                return db.recent
            return list(db.devices.values())
        if cmd == "inspect":
            return self._inspect(req)
        if cmd == "screen":
            ips = self.targets(req)
            if req.get("confirmed") is not True or len(ips) != 1:
                raise ValueError("请确认一台设备。")
            opts = self.tools()
            for k in ("adb", "scrcpy"):
                opts[k] = validate_tool(opts[k], k)
            opts["control"] = req.get("control") is True
            self.screens.start(ips[0], req["mode"], opts)
            return self.screens.snapshot()
        if cmd != "run" or req.get("action") not in NAMES:
            raise ValueError("不支持的操作。")
        action = req["action"]
        # Consume before dispatch, even on a rejected or failed submission.
        plan, self.app_plan = self.app_plan, None
        ips = self.targets(req)
        if action in CONFIRM and req.get("confirmed") is not True:
            raise ValueError("请先核对本次操作和设备名单。")
        if action in {"files", "pull"} and len(ips) != 1:
            raise ValueError("请只选一台设备。")
        if (
            action in {"install", "reboot", "timedReboot", "sleep", "stopApp", "uninstall", "clearCache"}
            and set(ips) & self.screens.snapshot().keys()
        ):
            raise ValueError("请先结束目标设备的投屏或录屏。")
        options = self.tools()
        if action != "ping":
            options["adb"] = validate_tool(options["adb"], "adb")
        if action in ("check", "install"):
            if not self.packages or self.packages != req.get("packages"):
                raise ValueError("请重新选择 APK 并核对目标版本。")
            options["packages"] = self.packages
        for key in ("remote", "local"):
            if key in req:
                options[key] = req[key]
        now = time.time()
        title = NAMES[action]
        target = "、".join(
            p["name"] + " " + (p["label"] or str(p["code"]))
            for p in options.get("packages", [])
        )
        if action == "appLogs":
            app_logs.validate(req.get("package"), req.get("logMode"))
            options.update(package=req["package"], logMode=req["logMode"])
            target = req["package"] + " · " + app_logs.MODES[req["logMode"]]
        if action == "appPlan" or action in WRITES:
            target = options["package"] = validate_package(req.get("package"))
            if action == "appPlan":
                if req.get("operation") not in WRITES:
                    raise ValueError("请指定要预检的第三方应用操作。")
                options["operation"] = req["operation"]
                title = NAMES[req["operation"]] + "预检"
            else:
                options["expected"] = self._approved_targets(plan, req, ips, options["adb"])
        if action in panels.ACTIONS:
            options["value"] = req.get("value")
            target = panels.validate(action, options["value"])
        if action == "timedReboot":
            minutes = req.get("value")
            if type(minutes) is not int or not 1 <= minutes <= 1440:
                raise ValueError("重启延迟须为 1 到 1440 的整数分钟。")
            options["dueAt"] = now + minutes * 60
            options["deadline"] = time.monotonic() + minutes * 60
            target = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(options["dueAt"])) + " 单次重启"
            if "restartPackage" in req:
                options["restartPackage"] = validate_package(req["restartPackage"])
                target += "，恢复后启动 " + options["restartPackage"]
        job = dict(
            id=uuid.uuid4().hex[:12],
            title=title,
            action=action,
            start=now,
            target=target,
            rows={i: dict(state="queued", message="排队中", data={}) for i in ips},
        )
        if action == "appPlan":
            job["operation"] = req["operation"]
        if action == "timedReboot":
            job["dueAt"] = options["dueAt"]
            for row in job["rows"].values():
                row["message"] = "等待计划时间，尚未发送重启。"
        snapshot = copy.deepcopy(job)
        if action == "install":
            try:
                self.journal.begin(job)
            except FileExistsError as exc:
                raise ValueError("上次的安装恢复记录尚未处理。请重启程序并检查恢复提示。") from exc
            except (OSError, ValueError) as exc:
                raise ValueError(f"无法建立安装恢复记录，未开始安装。{exc}") from exc
            self.journal_warning = ""
        self.monitor.pause()
        self.job = job
        self.cancel = threading.Event()
        try:
            self.thread = threading.Thread(
                target=self.execute, args=(action, ips, options), daemon=True
            )
            self.thread.start()
        except (RuntimeError, OSError):
            self.job = None
            self.thread = None
            try:
                if action == "install":
                    self.journal.finish()
            finally:
                self.monitor.resume()
            raise
        return snapshot

    def emit(self, ip, state, message, data):
        with self.lock:
            row = self.job["rows"][ip]
            if row["state"] in FINAL:
                return
            now = time.time()
            row.setdefault("start", now)
            logs = row.setdefault("logs", [])
            summary = message if len(message) <= 512 else message[:511] + "…"
            if not logs or logs[-1]["message"] != summary:
                logs.append(dict(time=now, message=summary))
                del logs[:-40]
            elif state in FINAL:
                logs[-1]["time"] = now
            row["data"].update(
                {k: v for k, v in data.items() if k not in ("files", "apps")}
            )
            row.update(state=state, message=message)
            if state in FINAL:
                row["end"] = now
                d = self.db.devices[ip]
                action = self.job["action"]
                if action == "install":
                    try:
                        self.journal.append(ip, row)
                    except (OSError, ValueError) as exc:
                        self.journal_warning = "安装中断恢复记录写入失败 " + str(exc)
                if state == "ok" and action == "screenshot" and data.get("path"):
                    self.views[ip] = Path(data["path"])
                if action in ("health", "ping"):
                    reached = state == "ok" or row["data"].get("reachable") is True
                    d.update(
                        online=reached if state != "cancel" else None,
                        seen=time.time(),
                        source=action,
                    )
                if action == "health" and state == "ok":
                    d.update(
                        {k: data[k] for k in ("model", "android", "space") if k in data}
                    )
                if action in ("check", "install") and "version" in row["data"]:
                    d.update(version=row["data"]["version"])
            self.send(
                dict(
                    event="progress",
                    jobId=self.job["id"],
                    ip=ip,
                    row=copy.deepcopy(row),
                    extra={k: data[k] for k in ("files", "apps") if k in data},
                )
            )

    def execute(self, action, ips, options):
        error = None
        try:
            runner = extras.run_extra if action in EXTRA else jobs.run
            runner(action, ips, options, self.emit, self.cancel)
        except Exception as exc:
            error = f"{type(exc).__name__} · {exc}"
        with self.lock:
            job = self.job
            if action == "appPlan":
                # Check before synthesizing missing results. Only explicit per-device
                # failures can be excluded from an otherwise complete review.
                if error:
                    job["interrupted"] = True
                self._remember_plan(job, options["adb"])
            for ip in ips:
                if job["rows"][ip]["state"] not in FINAL:
                    self.emit(ip, "fail", error or "未收到设备结果，请核实。", {})
            job["end"] = time.time()
            self.db.history = [job] + self.db.history[:29]
            warnings = []
            if action == "install" and self.journal_warning:
                warnings.append(self.journal_warning)
            try:
                self.export(job, Path(options["output"]))
            except OSError as exc:
                warnings.append("结果导出失败 " + str(exc))
            try:
                self.db.save()
            except OSError as exc:
                warnings.append("本地记录保存失败 " + str(exc))
            else:
                if action == "install":
                    try:
                        self.journal.finish()
                    except (OSError, ValueError) as exc:
                        warnings.append("安装恢复记录清理失败 " + str(exc))
            self.job = None
            try:
                monitor = self.monitor.resume()
            except (OSError, RuntimeError) as exc:
                monitor = self.monitor.stop()
                warnings.append("自动刷新恢复失败 " + str(exc))
            self.send(
                dict(
                    event="done",
                    job=job,
                    monitor=monitor,
                    devices=list(self.db.devices.values()),
                    warning="，".join(warnings),
                )
            )

    @staticmethod
    def export(job, folder):
        folder = folder / "Reports"
        folder.mkdir(parents=True, exist_ok=True)
        prefix = (
            time.strftime("%Y%m%d_%H%M%S", time.localtime(job["start"]))
            + "_"
            + job["id"]
        )
        path = folder / (prefix + ".csv")
        labels = {
            "ok": "待安装" if job["action"] == "check" else "成功",
            "fail": "失败",
            "cancel": "已停止",
            "skip": "已达标",
        }
        failed = []
        with path.open("x", encoding="utf-8-sig", newline="") as fp:
            fp.write(
                _report_row(
                    [
                        "任务",
                        "开始时间",
                        "IP",
                        "结果",
                        "目标",
                        "读取版本",
                        "耗时(秒)",
                        "详情",
                        "安装前版本",
                        "安装后回读版本",
                        "安装尝试次数",
                        "失败详情",
                        "安装预检",
                        "重连次数",
                    ]
                )
            )
            for ip, row in job["rows"].items():
                result = labels[row["state"]]
                if job["action"] == "panelStatus" and row["state"] == "ok" and row["data"].get("partial"):
                    result = archives.PARTIAL_PANEL
                if result in archives.NEEDS_REVIEW:
                    failed.append(ip)
                fp.write(
                    _report_row(
                        [
                            job["title"],
                            time.strftime(
                                "%Y-%m-%d %H:%M:%S", time.localtime(job["start"])
                            ),
                            ip,
                            result,
                            job["target"],
                            row["data"].get("version", row["data"].get("versionCode", "")),
                            round(row["end"] - row["start"], 2),
                            row["message"],
                            row["data"].get("beforeVersion", ""),
                            row["data"].get("afterVersion", ""),
                            row["data"].get("installAttempts", ""),
                            row["message"] if row["state"] in ("fail", "cancel") else "",
                            row["data"].get("preflight", ""),
                            row["data"].get("reconnects", ""),
                        ]
                    )
                )
        job["csv"] = str(path)
        if failed:
            with (folder / (prefix + "_retry.txt")).open(
                "x", encoding="utf-8-sig"
            ) as fp:
                fp.write("\n".join(failed) + "\n")

    def shutdown(self):
        self.cancel.set()
        self.monitor.stop()
        if self.thread:
            self.thread.join(timeout=4)
        self.screens.stop_all()
        for _ in range(100):
            if not self.screens.snapshot():
                break
            time.sleep(0.1)
