# DroidQuay

面向已授权 Android 终端的 Windows 桌面管理工具，支持 ADB 批量部署、设备体检、投屏和任务报告。

**[下载最新版](https://github.com/panzhaohu666/DroidQuay/releases/latest)** / [更新日志](CHANGELOG.md) / [真机验收](docs/acceptance.md) / [MIT](LICENSE)

[![CI](https://github.com/panzhaohu666/DroidQuay/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/panzhaohu666/DroidQuay/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/panzhaohu666/DroidQuay?label=Release&color=2563eb)](https://github.com/panzhaohu666/DroidQuay/releases/latest)
[![License](https://img.shields.io/github/license/panzhaohu666/DroidQuay?label=License)](LICENSE)
[![Windows x64](https://img.shields.io/badge/Windows-x64-0078D4)](#使用-windows-发行包)

**设备总览** · 演示数据，非真实设备。在解压目录运行 `.\DroidQuay.exe --demo` 可预览 12 台虚构设备。

<img src="docs/screenshots/overview.jpg" alt="设备总览显示 12 台演示设备，其中 10 台最近可达，2 台连接异常" width="820">

**应用管理** · 已选中 12 台演示设备。演示模式只读，图中为读取应用清单前的界面。

<img src="docs/screenshots/applications.jpg" alt="应用管理的初始界面，可见应用清单、对比 APK 和获取应用日志入口" width="820">

## 1.5.3 更新

- 在「应用管理」选定第三方应用，按设备获取[运行及崩溃日志](#获取应用日志)，也可只读崩溃记录。
- 每台设备采集完成后即可在任务中心预览。应用日志和整机日志都能搜索本机保存的完整文件。

[查看历次更新 →](CHANGELOG.md)

## 目录

[使用 Windows 发行包](#使用-windows-发行包) · [从十台设备开始](#从十台设备开始) · [功能](#功能) · [获取应用日志](#获取应用日志) · [名单格式与范围](#名单格式与范围) · [使用限制](#使用限制) · [验证状态](#验证状态) · [数据与许可](#数据与许可) · [开发与发布](#开发与发布)

## 使用 Windows 发行包

1. 准备 Windows 11 x64、[.NET 8 Desktop Runtime x64](https://dotnet.microsoft.com/download/dotnet/8.0) 和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。
2. [下载 Windows x64 ZIP](https://github.com/panzhaohu666/DroidQuay/releases/latest)。在下载目录打开 PowerShell，运行 `Get-FileHash .\DroidQuay-1.5.3-win-x64.zip -Algorithm SHA256`（按实际文件名替换），与对应 Release 正文或同版附件 `SHA256SUMS` 核对。一致后完整解压，运行 `DroidQuay.exe`。
3. **公开 ZIP 不含 ADB 和 scrcpy。** 连接设备前准备 [Android Platform-Tools](https://developer.android.com/tools/releases/platform-tools)，投屏或录屏另需 [scrcpy Windows 发行包](https://github.com/Genymobile/scrcpy/releases)（2.x 或更新版本）。保留各自完整解压目录，在「系统设置」分别选择 `adb.exe` 和 `scrcpy.exe`。未指定路径时，程序会检查与主程序同级的 `platform` 文件夹。投屏需要与客户端匹配的 `scrcpy-server` 及发行包依赖。

## 从十台设备开始

1. **先试一台**　在可信局域网内添加一台已授权设备的[私网 IPv4 地址](#名单格式与范围)，勾选后做「体检」。确认 ADB 授权后再导入其余设备，按组筛选并勾选目标。「Ping 列表」只检查网络响应，未响应时仍可做 ADB 体检。
2. **查版本和空间**　在「应用部署」选择独立 APK，核对包名、版本名和版本码，点击「只查版本与空间」。此步骤不提交安装。
3. **核对后安装**　查看「待安装」「已达标」和「失败」的数量，点「安装待更新」，再次核对名单并确认。默认同时处理 2 台，可在设置中改为 1–3 台。已达标的设备会跳过，不自动降级。
4. **检查结果**　在「任务中心」看安装后的版本回读和失败原因。修复存储、授权或连接问题后，可对最近一次支持重试的任务选择「重试未完成」。旧任务可用「选中未完成设备」恢复选择。

安装回执丢失时会先回读版本。异常退出后，缺少完整结果的设备标为「待核实」，程序不会自动重装。详见[安装与恢复](docs/usage.md#安装与恢复)。

## 功能

| 页面 | 可以做什么 |
| --- | --- |
| [设备总览](docs/usage.md#分组与刷新) | 名单、分组、筛选、排序、列宽、右键菜单、Ping、自动刷新、体检、整机日志、截图、[班牌管理](docs/usage.md#管理班牌)、立即或定时重启 |
| [应用部署](docs/usage.md#安装与恢复) | 检查多个独立 APK 的版本和空间，安装待更新的包，直接安装前检查，安装后回读版本 |
| [应用管理](docs/usage.md#查询与对比) | 读取第三方应用清单、对比 APK、筛选设备、[获取应用日志](#获取应用日志)，预检后[批量启动、停止、清缓存或卸载](docs/usage.md#批量管理第三方应用) |
| 屏幕监控 | 按需刷新截图，最多预览 48 台。单独打开 scrcpy 窗口，可选择启用控制，支持无声 MP4 录制 |
| 共享文件 | 浏览单台设备共享存储、下载普通文件、向选中设备上传文件，保留同名文件 |
| [任务中心](docs/usage.md#任务与历史报告) | 查看每台设备的阶段、耗时和详情，最近 30 次批量任务、CSV 报告、未完成名单及班牌异常汇总 |
| 系统设置 | 组件路径、输出目录、并发数、画质及深浅主题 |

## 获取应用日志

1. 在「设备总览」勾选已获授权的一体机。进入「应用管理 → 应用清单」，点击「读取应用」并在目标包名旁点「选用」。也可直接填入完整包名。选用包名不会改变设备勾选。
2. 点击「获取应用日志」，核对包名和设备。默认「运行及崩溃」读取 Android 的 main、system 和 crash 缓冲区。「仅崩溃」只读 crash 缓冲区。确认后获取当前仍保留的一份快照，不启动应用、不清空日志。
3. 在「任务中心」点对应设备的「预览应用日志」。输入不超过 128 个字符的关键词并按回车或点「搜索全文」，按行查找已保存的文件，忽略大小写。清空关键词可恢复预览。预览和搜索结果最多显示末尾 256 KiB。TXT 文件按设备保存在「输出目录 → 日期 → 应用日志」，首行注明包名和范围，时间为 UTC。应用日志超过 64 MiB 时会报错，不保存残缺文件。

采集前后核对当前 Android 用户和应用 UID，并逐条核对日志写入者。应用退出后仍可读取缓冲区中符合条件的记录。多个包共享 UID、设备不支持按 UID 过滤或身份无法核实时，该台会提示原因，不回退到整机日志。建议在问题出现后尽快获取，日志轮转、重启和厂商限制可能导致无记录。没有读到崩溃记录不能证明应用从未崩溃。

只覆盖当前用户下由目标第三方应用 UID 写出的 logcat 记录。系统或隔离进程代写的内容、部分原生崩溃、ANR 报告和应用私有目录中的日志文件不在此范围。日志可能包含敏感信息，分享前请脱敏。「设备总览 → 获取日志」仍用于整机最近 2000 条记录，单独确认后执行。

## 名单格式与范围

手动输入、粘贴和导入 TXT、CSV、XLS、XLSX 时，点击「添加」会逐个核对地址。只接受 `10.0.0.0/8`、`172.16.0.0/12`（第二段为 16–31）和 `192.168.0.0/16` 内的单个 IPv4 地址。可以附带 `:5555`，不接受其他端口或网段表达式。

公网地址、共享地址 `100.64.0.0/10`、链路本地地址 `169.254.0.0/16`、回环地址等一律拒绝。混合名单中任何一项不合规时，整批都不会写入，请修正后再添加。此规则仅在添加时生效，旧工作区已登记的地址和历史报告保持原样。

文本使用 UTF-8 或带字节顺序标记的 UTF-16。单文件最多 500 KB（512000 字节），工作区最多登记 1000 台。

- XLS 只读取第一张表第三列的地址。
- XLSX 读取第一张表，首个非空行有「IP」或「设备IP」等表头时按该列读取，并识别「名称」「分组」两列。无表头时读取第三列。含公式的名单请先粘贴为值。展开后上限 8 MiB，压缩包最多 256 个条目。

请将 CSV 示例中的 IP 替换为已授权设备的私网地址。截图中的 `192.0.2.x` 仅供演示，不能导入。

```csv
IP,名称,分组
10.0.2.11,东门屏,大厅
10.0.2.12,西门屏,大厅
```

## 使用限制

- 仅在可信局域网内管理已获授权的设备。ADB 端口固定为 5555。程序启动时不扫描网络，不自动连接设备。请勿将 ADB 暴露到公网。
- 批量应用操作仅限当前用户的第三方应用。**卸载会删除该用户的应用及数据，无法撤回。** 设备不支持仅清缓存时跳过，不会改为清除应用数据。停止任务无法撤回设备已接受的命令。
- [班牌管理](docs/usage.md#管理班牌)支持巡检、调节媒体音量、手动亮度和休眠时间。亮熄屏按系统唤醒状态判断，无法确认实体屏幕是否发光。定时重启只执行一次，需保持电脑唤醒、程序运行和设备地址稳定。
- 不支持无线调试配对、拆分 APK 安装、系统应用卸载、全用户卸载、后台或周期定时任务、永久开机自启、厂商私有接口、实时多路视频拼墙或群控。
- 文件操作限于 `/sdcard/` 下的常规路径，排除 Android 应用数据目录、隐藏文件、链接和部分特殊字符。传输结束后核对文件大小。
- 各设备的系统命令、权限、编码器及厂商策略可能不同。建议先做单台验收，再逐步增大批量。

## 验证状态

| 项目 | 状态 |
| --- | --- |
| 自动测试与离线模拟 | 已通过 Python 和前端测试、JavaScript 语法检查。[离线测试范围](docs/development.md#离线测试)包括批量部署、异常恢复、应用日志和班牌操作。 |
| GitHub Actions | [v1.5.3 对应的 Windows CI](https://github.com/panzhaohu666/DroidQuay/actions/runs/51731253519) 已通过。当前分支结果见 [main 的 CI 记录](https://github.com/panzhaohu666/DroidQuay/actions/workflows/ci.yml?query=branch%3Amain)。 |
| 真机验收 | **尚未完成。** v1.2.0 至 v1.5.3 的设备测试仅使用离线模拟。[真机验收清单](docs/acceptance.md)的 22 项均未勾选，应用日志也尚未在实际一体机上验证。 |

## 数据与许可

界面从本机加载，无需登录。桌面窗口通过标准输入输出与本地任务进程交换 JSON。**名单、日志、截图和录屏可能含敏感信息，分享前请脱敏。** 移出设备不会删除已有报告。

| 数据 | 保存位置与范围 |
| --- | --- |
| 设备和设置 | `%LOCALAPPDATA%\DroidQuay\workspace.json` 保存地址、备注、设置和最近任务。最近使用的 APK 默认不记录，开启后最多保留 12 条路径、版本和文件指纹。 |
| 应用与班牌 | 完整应用清单只保留在当前窗口。任务历史记录每台设备的读取摘要、对比的目标包和版本。应用操作预检和执行记录包含包名、已核实的用户编号、版本码和结果。班牌任务记录读数、目标设置或计划时间及选填的启动包名。 |
| 导出与恢复 | 默认输出到 `%LOCALAPPDATA%\DroidQuay\Exports`，报告在 `Reports` 子目录，日志、截图和录屏按日期归档。[安装恢复记录](docs/usage.md#安装与恢复)位于工作区的 `active-install.jsonl`。 |
| 界面偏好 | 设备列表列宽和排序保存在本机 WebView2 配置中，窗口尺寸保存在 `%LOCALAPPDATA%\DroidQuay\window.json`。 |

项目原创代码以 [MIT](LICENSE) 发布。详见[第三方组件说明](THIRD_PARTY.md)。

## 开发与发布

[从源码构建](docs/development.md#从源码构建) · [离线测试](docs/development.md#离线测试) · [按标签发布 Windows 版](docs/development.md#按标签发布-windows-版) · [在线文档](https://github.com/panzhaohu666/DroidQuay/tree/main/docs)
