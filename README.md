# DroidQuay

**Windows 上的 Android 多设备管理工具** · v1.1.0 · [MIT](LICENSE)

在同一窗口中整理设备、检查 APK 版本、分批部署，并查看每台设备的结果。适合管理已获授权、在可信局域网中开放 ADB 的 Android 终端。

## 1.1.0 更新

- 选择多台设备后点击「更多操作 → 批量分组」，可以统一调整分组或移出原分组，保留设备名称。
- 「系统设置」可以开启最近使用的 APK 列表。默认关闭，开启后在本机保留最多 12 条路径、版本与文件指纹。再次选用时会核对文件，内容变化后需重新选择。清空记录或关闭此设置不会删除安装包文件。
- 在「任务中心」点某台设备的「查看记录」，可以查看最近 40 条带时间的过程记录、安装尝试次数、首次版本和安装后回读版本。没有回读的设备不会显示为已验证。获取设备日志后可以预览并筛选本机文件末尾的 256 KiB。
- 「历史报告」从当前和默认输出目录的 `Reports` 文件夹中列出最近 200 份可识别的报告，也能手动打开其他目录的 UTF-8 CSV（每份最多 8 MiB、1000 台）。可以重新选中仍在名单中的失败和已停止设备，无需重新输入地址。载入报告不会执行任务。

## 从十台设备开始

1. 在「设备总览」添加 IPv4 地址，按组筛选，勾选目标。先用一台测试设备完成体检，确认 ADB 已获授权。网络检测只检查 Ping 回应。
2. 在「应用部署」选择独立 APK，核对包名、版本名和版本码，点击「只查版本」。此步骤不提交安装。
3. 查看「待安装」「已达标」和「失败」的数量。点击「安装待更新」，再次核对名单并确认。默认同时处理 2 台，可在设置中改为 1–3 台。
4. 在「任务中心」查看安装后的版本回读和失败原因。修复存储、授权或连接问题后，对最近一次支持重试的任务选择「重试未完成」。旧任务可用「选中未完成设备」恢复选择。

安装前再次检查 APK 文件及版本。已达标的设备会跳过，禁止自动降级。版本码相同且版本名不同的情况下，仅允许能够明确比较的纯数字分段版本升级。若 APK 的版本名是未解析的资源引用，则按版本码判断。安装回执丢失时优先回读，无法确认的结果会标为失败。停止任务无法撤回设备已接受的操作。

## 功能

| 页面 | 可用操作 |
| --- | --- |
| 设备总览 | 添加、导入、分组、搜索、检测、体检、读取日志、截图及确认后重启 |
| 应用部署 | 多个独立 APK、只查版本、仅安装待更新、直接安装前检查及安装后回读 |
| 应用管理 | 读取单台设备上的第三方应用，按包名批量启动或停止 |
| 屏幕监控 | 按需刷新截图，最多预览 48 台。单独打开 scrcpy 窗口，可选择启用控制，支持无声 MP4 录制 |
| 共享文件 | 浏览单台设备共享存储、下载普通文件、向选中设备上传文件，保留同名文件 |
| 任务中心 | 每台设备的阶段、耗时和详情，最近 30 次批量任务、CSV 报告及未完成名单 |
| 系统设置 | 组件路径、输出目录、并发数、画质及深浅主题 |

### 名单格式与范围

支持逐行 IPv4 地址、TXT、CSV、XLS 和 XLSX。文本使用 UTF-8 或带字节顺序标记的 UTF-16。单文件最多 500 KB，工作区最多登记 1000 台。

- XLS 只读取第一张表第三列的地址。
- XLSX 读取第一张表，首个非空行有「IP」或「设备IP」等表头时按该列读取，并识别「名称」「分组」两列。无表头时读取第三列。含公式的名单请先粘贴为值。展开后上限 8 MiB，压缩包最多 256 个条目。

下面的 CSV 示例使用文档专用地址，请替换为已授权的设备地址。

```csv
IP,名称,分组
192.0.2.11,东门屏,大厅
192.0.2.12,西门屏,大厅
```

- 仅支持明确添加的 IPv4 地址，ADB 端口固定为 5555。程序启动时不扫描网络，不自动连接设备。请勿将 ADB 暴露到公网。
- 不支持无线调试配对、拆分 APK、应用卸载、定时任务、厂商私有接口、实时多路视频拼墙或群控。
- 文件操作限于 `/sdcard/` 下的常规路径，排除 Android 应用数据目录、隐藏文件、链接和部分特殊字符。传输结束后核对文件大小。
- 各设备的系统命令、权限、编码器及厂商策略可能不同。建议先做单台验收，再逐步增大批量。

## 从源码构建

本仓库提供源码。目标系统为 Windows 11 x64，使用 PowerShell 7、.NET 8 SDK 或兼容的更新 SDK、64 位 Python 3.11–3.13。运行成品需要 [.NET 8 Desktop Runtime x64](https://dotnet.microsoft.com/download/dotnet/8.0) 和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。首次构建需要能访问 PyPI 和 NuGet。

在仓库根目录执行下列 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements-build.txt
.\build.ps1 -Python (Resolve-Path .\.venv\Scripts\python.exe).Path
.\dist\DroidQuay\DroidQuay.exe --demo
```

演示模式使用 12 台虚构设备，只提供界面预览。正常启动时去掉 `--demo`。请保留完整输出目录。再次构建使用 `-OutputDir` 指定新的空目录。已有 Python 依赖、NuGet 包及所需框架缓存时可加 `-Offline`。

**连接设备前**，从官方渠道准备 [Android Platform-Tools](https://developer.android.com/tools/releases/platform-tools) 和 [scrcpy Windows 发行包](https://github.com/Genymobile/scrcpy/releases)（2.x 或更新版本）。保留各自完整解压目录，在「系统设置」分别选择 `adb.exe` 和 `scrcpy.exe`。未指定路径时，程序会检查与主程序同级的 `platform` 文件夹。投屏需要与客户端匹配的 `scrcpy-server` 及发行包依赖。

## 离线测试

测试使用模拟设备。运行界面逻辑测试需要 Node.js 20 或更高版本。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
node .\tests\ui.test.js
node --check .\ui\app.js
$check = Start-Process .\dist\DroidQuay\DroidQuay.exe -ArgumentList '--check-engine' -WindowStyle Hidden -Wait -PassThru
$check.ExitCode
```

自检退出码 0 表示桌面程序成功启动打包后的任务进程并完成一次初始化通信。模拟十台设备的回归用例位于 [tests/test_jobs.py](tests/test_jobs.py)，覆盖查询、安装、重复安装、体检、CSV 导出与历史重读。离线测试无法验证实际网络、设备授权、应用签名和视频解码。

## 数据与许可

桌面窗口通过标准输入输出与本地任务进程交换 JSON。界面从本机加载，无需登录。设备地址、备注、设置和最近任务保存在 `%LOCALAPPDATA%\DroidQuay\workspace.json`。默认输出目录为 `%LOCALAPPDATA%\DroidQuay\Exports`。任务报告位于输出目录的 `Reports` 子目录，截图和录屏等按日期归档。移出设备不会删除已有报告。请妥善保管设备日志、截图、视频和名单，分享问题时先脱敏。

项目原创代码以 [MIT](LICENSE) 发布。详见 [第三方组件说明](THIRD_PARTY.md)。
