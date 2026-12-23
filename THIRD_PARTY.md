# 第三方组件

DroidQuay 的 MIT 许可适用于本项目原创代码。第三方工具、运行库和依赖分别适用各自的条款。此源码仓库不附带这些组件的可执行文件。

| 组件 | 用途 | 许可或条款 |
| --- | --- | --- |
| [CPython](https://docs.python.org/3/license.html) | 设备任务运行时与标准库 | PSF License Agreement 等，构建后见 `licenses/Python.txt` |
| [PyInstaller 6.15.0](https://pyinstaller.org/en/v6.15.0/license.html) | 将任务进程打包为 Windows 程序 | GPL，附引导程序等相关例外，见 `licenses/PyInstaller.txt` |
| [xlrd 2.0.2](https://pypi.org/project/xlrd/2.0.2/) | 读取旧格式 XLS 名单 | BSD 风格许可，见 `licenses/xlrd.txt` |
| [.NET Desktop](https://github.com/dotnet/winforms) | Windows 桌面窗口 | 框架依赖式发布，运行库单独安装 |
| [Microsoft.Web.WebView2 1.0.3719.77](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3719.77) | 本地页面宿主 | Microsoft SDK 条款，见 `licenses/WebView2.txt` 及 `licenses/WebView2-NOTICE.txt` |
| [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) | 显示本机界面 | Microsoft 运行库条款，单独安装 |
| [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) | 提供 ADB | 单独下载并遵守 Android SDK 条款及随附声明 |
| [scrcpy](https://github.com/Genymobile/scrcpy) | 投屏与录屏 | Apache-2.0，预编译发行包还包括具有各自许可的第三方组件 |
| [Node.js](https://nodejs.org/) | 运行前端单元测试 | 仅开发时使用 |

如需分发自己构建的程序，请保留构建目录内的许可、声明，并核对实际分发的全部组件和相应义务。构建脚本不会下载或复制 ADB、scrcpy、设备名单或测试数据。
