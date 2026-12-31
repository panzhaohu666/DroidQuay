# 构建、测试与发布

[返回 DroidQuay](../README.md) · [从源码构建](#从源码构建) · [离线测试](#离线测试) · [按标签发布 Windows 版](#按标签发布-windows-版)

## 从源码构建

目标系统为 Windows 11 x64，使用 PowerShell 7、.NET 8 SDK 或兼容的更新 SDK、64 位 Python 3.11–3.13。运行成品需要 [.NET 8 Desktop Runtime x64](https://dotnet.microsoft.com/download/dotnet/8.0) 和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。首次构建需要能访问 PyPI 和 NuGet。

在仓库根目录用 PowerShell 7 执行以下命令。构建依赖见 [requirements-build.txt](../requirements-build.txt)。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements-build.txt
.\build.ps1 -Python (Resolve-Path .\.venv\Scripts\python.exe).Path
.\dist\DroidQuay\DroidQuay.exe --demo
```

演示模式使用 12 台虚构设备，只提供界面预览。正常启动时去掉 `--demo`。请保留完整输出目录。再次构建使用 `-OutputDir` 指定新的空目录。已有 Python 依赖、NuGet 包及所需框架缓存时可加 `-Offline`。

连接已授权的设备前，请按 [Windows 发行包说明](../README.md#使用-windows-发行包) 配置 ADB 和投屏组件。

## 离线测试

测试使用模拟设备，界面测试需要 Node.js 20 或更高版本。[CI](../.github/workflows/ci.yml) 在 Windows 上运行前三项检查。最后两行需先完成本地构建，用于检查打包后的程序。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
node .\tests\ui.test.js
node --check .\ui\app.js
$check = Start-Process .\dist\DroidQuay\DroidQuay.exe -ArgumentList '--check-engine' -WindowStyle Hidden -Wait -PassThru
$check.ExitCode
```

自检退出码 0 表示桌面程序已启动打包后的任务进程，并完成一次初始化通信。

| 测试范围 | 离线检查内容 |
| --- | --- |
| [常规批次](../tests/test_jobs.py)和[混合批次](../tests/test_fleet.py) | 十台设备的查询、安装、重复安装、体检、CSV 导出与历史重读。模拟 10、30、50 台设备，覆盖离线、未授权、空间不足、回执丢失、取消及十台设备各装十个包。 |
| [中断恢复](../tests/test_recovery_console.py) | 意外中断、保存失败和再次启动。 |
| [应用操作](../tests/test_app_actions.py)和[确认流程](../tests/test_app_console.py) | 用户与版本变更、回执不明确、取消、名单变化、重复提交、过期及重启后失效。 |
| [应用日志](../tests/test_app_logs.py) | 用户及 UID 核对、仅崩溃模式、日志权限、响应截断、取消及历史重读。 |
| [班牌管理](../tests/test_panels.py)和[计划任务](../tests/test_panel_console.py) | 档位、回读、自动亮度、过渡状态、取消、缓存保护、计划到期、时钟变化和重启后启动条件。 |
| [任务报告](../tests/test_reporting.py)和[历史重读](../tests/test_archives.py) | 部分指标未知时的导出及旧报告重读。 |

v1.2.0 至 v1.5.3 的设备测试仅做离线模拟。实际网络、设备授权、应用签名、视频解码、厂商权限、应用启动回执和停止状态、日志采集、实体屏幕亮熄及重启后的应用画面仍需在目标机型上核实。已有验收项目见[真机验收清单](acceptance.md)。

## 按标签发布 Windows 版

[发布工作流](../.github/workflows/release.yml) 仅响应推送到 GitHub 的 `v主版本.次版本.修订号` 数字标签（如 `v1.5.3`）。分支推送、拉取请求、删除标签和仅在本地创建标签都不会发布。已有标签不会自动补发。发布前请确认源码中的版本号与计划发布的标签一致。

1. Windows 构建任务从标签检出源码，按 [requirements-build.txt](../requirements-build.txt) 安装依赖，运行 Python、Node.js 测试和 JavaScript 语法检查。
2. 检查通过后执行 [build.ps1](../build.ps1) 和成品自检，将完整程序、更新日志及验收清单打成 `DroidQuay-<版本>-win-x64.zip`，生成 `SHA256SUMS`。
3. 发布任务重新计算 ZIP 的 SHA-256，校验一致后为现有标签创建 Release，正文列出摘要，附件包括 ZIP 和 `SHA256SUMS`。仅发布任务需要仓库内容写权限，已有同名 Release 不会被覆盖。
