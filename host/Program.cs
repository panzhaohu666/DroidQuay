using System.Diagnostics;
using System.Text;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace DroidQuay;

static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        if (args is ["--check-engine"]) return Engine.Check();
        bool demo = args.Contains("--demo");
        int i = Array.IndexOf(args, "--smoke-test");
        if (i >= 0 && (i + 1 == args.Length || !args[i + 1].EndsWith(".png", StringComparison.OrdinalIgnoreCase)))
            return 2;
        string? capture = i < 0 ? null : Path.GetFullPath(args[i + 1]);
        if (capture != null && File.Exists(capture)) return 2;
        string key = capture != null ? Guid.NewGuid().ToString("N") : demo ? "Demo" : "Desktop";
        using var instance = new Mutex(true, @"Local\DroidQuay." + key, out var first);
        if (!first)
        {
            MessageBox.Show("程序已打开，请切换至正在运行的窗口。", "DroidQuay");
            return 3;
        }
        using var window = new Desktop(demo, capture);
        Application.Run(window);
        return window.Result;
    }
}

static class Engine
{
    static readonly UTF8Encoding Utf8 = new(false);

    public static Process Start(bool demo)
    {
        string root = AppContext.BaseDirectory;
        var info = new ProcessStartInfo(Path.Combine(root, "worker", "worker.exe"))
        {
            WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardInputEncoding = Utf8, StandardOutputEncoding = Utf8, StandardErrorEncoding = Utf8
        };
        if (demo) info.ArgumentList.Add("--demo");
        var engine = Process.Start(info) ?? throw new IOException("设备服务启动失败。");
        engine.BeginErrorReadLine();
        return engine;
    }

    // Exercise the packaged backend and its JSON channel without a browser or hardware.
    public static int Check()
    {
        try
        {
            using var engine = Start(true);
            engine.StandardInput.WriteLine("""{"cmd":"init","id":1}""");
            engine.StandardInput.Close();
            var line = engine.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(20))
                .GetAwaiter().GetResult();
            if (line == null || !engine.WaitForExit(10000) || engine.ExitCode != 0) return 1;
            using var message = JsonDocument.Parse(line);
            var data = message.RootElement;
            return data.GetProperty("id").GetInt64() == 1 && data.GetProperty("ok").GetBoolean()
                && data.GetProperty("result").GetProperty("demo").GetBoolean() ? 0 : 1;
        }
        catch (Exception ex) { Trace.WriteLine(ex); return 1; }
    }
}

sealed class Desktop : Form
{
    const string Host = "app.droidquay.invalid";
    const string StartPage = "https://" + Host + "/index.html";
    readonly WebView2 web = new() { Dock = DockStyle.Fill };
    readonly SemaphoreSlim sending = new(1, 1);
    readonly bool demo;
    readonly string? capture;
    readonly string? windowFile;
    bool maximized;
    Process? worker;
    long? initId;
    bool initialized, stopping, canClose;
    public int Result { get; private set; }

    public Desktop(bool demo, string? capture)
    {
        this.demo = demo;
        this.capture = capture;
        Text = "DroidQuay 1.5.1" + (demo ? " · 演示" : "");
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(246, 248, 252);
        web.AllowExternalDrop = !demo && capture == null;
        Controls.Add(web);
        var screen = Screen.PrimaryScreen!.WorkingArea;
        int Fit(int pixels, int limit) => Math.Min(limit, pixels * DeviceDpi / 96);
        Size = SizeFromClientSize(new Size(Fit(1360, screen.Width - 32), Fit(850, screen.Height - 64)));
        MinimumSize = new Size(Fit(940, screen.Width), Fit(620, screen.Height));
        StartPosition = FormStartPosition.CenterScreen;
        if (!demo && capture == null)
        {
            windowFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "DroidQuay", "window.json");
            if (DesktopState.Load(windowFile) is { } saved)
            {
                Size = saved.Fit(DeviceDpi, MinimumSize, screen.Size);
                StartPosition = FormStartPosition.Manual;
                Location = new Point(screen.Left + (screen.Width - Width) / 2, screen.Top + (screen.Height - Height) / 2);
                if (saved.Maximized) WindowState = FormWindowState.Maximized;
            }
        }
        if (capture != null)
        {
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            Location = new Point(-20000, -20000);
        }
    }

    protected override bool ShowWithoutActivation => capture != null;

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (WindowState != FormWindowState.Minimized)
            maximized = WindowState == FormWindowState.Maximized;
    }

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        try
        {
            var baseDir = AppContext.BaseDirectory;
            var assets = Path.Combine(baseDir, "ui");
            if (!File.Exists(Path.Combine(assets, "index.html")))
                throw new FileNotFoundException("找不到 ui/index.html，请完整解压程序包。");
            var profile = capture == null
                ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "DroidQuay", demo ? "WebViewDemo" : "WebView")
                : Path.Combine(Path.GetTempPath(), "DroidQuay", Guid.NewGuid().ToString("N"));
            var env = await CoreWebView2Environment.CreateAsync(null, profile);
            if (stopping) return;
            await web.EnsureCoreWebView2Async(env);
            if (stopping) return;
            ConfigureWebView(web.CoreWebView2, assets);
            worker = Engine.Start(demo);
            _ = Listen(worker);
            web.CoreWebView2.Navigate(StartPage);
            await WaitForStartup();
        }
        catch (Exception ex) { Error("窗口初始化失败，请检查 WebView2 运行库和本机权限。\n" + ex.Message); }
    }

    void ConfigureWebView(CoreWebView2 core, string assets)
    {
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.Settings.AreBrowserAcceleratorKeysEnabled = false;
        core.Settings.AreDefaultScriptDialogsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsZoomControlEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.SetVirtualHostNameToFolderMapping(Host, assets, CoreWebView2HostResourceAccessKind.Deny);
        core.NavigationStarting += (_, args) => args.Cancel = args.Uri != StartPage || initialized;
        core.FrameNavigationStarting += (_, args) => args.Cancel = true;
        core.NewWindowRequested += (_, args) => args.Handled = true;
        core.DownloadStarting += (_, args) => args.Cancel = true;
        core.LaunchingExternalUriScheme += (_, args) => args.Cancel = true;
        core.PermissionRequested += (_, args) => args.State = CoreWebView2PermissionState.Deny;
        core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
            CoreWebView2WebResourceRequestSourceKinds.All);
        core.WebResourceRequested += (_, args) =>
        {
            if (!args.Request.Uri.StartsWith("https://" + Host + "/", StringComparison.Ordinal))
                args.Response = core.Environment.CreateWebResourceResponse(null, 403, "Blocked", "");
        };
        core.WebMessageReceived += (_, args) => Receive(args);
        core.ProcessFailed += (_, args) =>
        {
            if (args.ProcessFailedKind is CoreWebView2ProcessFailedKind.BrowserProcessExited
                or CoreWebView2ProcessFailedKind.RenderProcessExited)
                BeginInvoke(() => Error("界面进程意外退出，请重新启动。"));
        };
    }

    async Task WaitForStartup()
    {
        for (int tries = 0; tries < 180 && !stopping; tries++)
        {
            await Task.Delay(150);
            if (!initialized || stopping) continue;
            if (await web.CoreWebView2.ExecuteScriptAsync("document.body?.dataset.ready==='true'") != "true")
                continue;
            if (capture == null) return;
            await Task.Delay(400);
            if (stopping) return;
            using var image = new MemoryStream();
            await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, image);
            using (var file = new FileStream(capture, FileMode.CreateNew, FileAccess.Write))
                image.WriteTo(file);
            Shutdown();
            return;
        }
        if (!stopping) Error("界面初始化超时，请确认 ui 与 worker 文件夹完整。");
    }

    async Task Listen(Process engine)
    {
        try
        {
            while (await engine.StandardOutput.ReadLineAsync() is { } line)
            {
                if (stopping) continue;
                using var message = JsonDocument.Parse(line);
                var data = message.RootElement;
                if (initId != null && data.TryGetProperty("id", out var id) && id.GetInt64() == initId)
                {
                    initialized = data.GetProperty("ok").GetBoolean();
                    initId = null;
                }
                web.CoreWebView2.PostWebMessageAsJson(line);
            }
            if (!stopping) Error("设备服务已停止，请重新启动。");
        }
        catch (Exception ex) { Error("设备服务通信中断。 " + ex.Message); }
    }

    async void Receive(CoreWebView2WebMessageReceivedEventArgs args)
    {
        if (stopping || worker == null || args.Source != StartPage || web.CoreWebView2.Source != StartPage) return;
        long requestId = 0;
        try
        {
            using var message = JsonDocument.Parse(args.WebMessageAsJson);
            var data = message.RootElement;
            requestId = data.GetProperty("id").GetInt64();
            var cmd = data.GetProperty("cmd").GetString();
            if (capture != null && cmd != "init") throw new InvalidOperationException("自检仅允许初始化。");
            // Read native file objects inside the callback, before returning control to WebView2.
            string?[]? dropped = null;
            if (cmd == "dropApks")
            {
                if (demo || !initialized) throw new InvalidOperationException("请在正式窗口加载完成后拖入 APK。");
                dropped = args.AdditionalObjects?.Select(item => (item as CoreWebView2File)?.Path).ToArray();
            }
            // Native file pickers must run after the WebView callback has returned.
            await Task.Yield();
            if (stopping || web.CoreWebView2.Source != StartPage) return;
            if (cmd == "close") { Shutdown(); return; }
            if (cmd is "pick" or "dropApks")
            {
                var paths = cmd == "dropApks" ? DesktopState.LocalApks(dropped) : Pick(data.GetProperty("kind").GetString());
                Reply(new { id = requestId, ok = true, result = paths });
                return;
            }
            if (cmd == "init") initId = requestId;
            // Serialize each request as a single UTF-8 line and preserve arrival order.
            await sending.WaitAsync();
            try
            {
                if (!stopping) await worker.StandardInput.WriteLineAsync(JsonSerializer.Serialize(data));
            }
            finally { sending.Release(); }
        }
        catch (Exception ex) { Reply(new { id = requestId, ok = false, error = ex.Message }); }
    }

    string[] Pick(string? kind)
    {
        if (kind == "folder")
        {
            using var folder = new FolderBrowserDialog { Description = "选择保存目录" };
            return folder.ShowDialog(this) == DialogResult.OK ? [folder.SelectedPath] : [];
        }
        using var file = new OpenFileDialog
        {
            Multiselect = kind == "apks",
            RestoreDirectory = true,
            CheckFileExists = true,
            Filter = kind switch
            {
                "apks" => "安卓安装包|*.apk",
                "adb" => "Android 调试桥|adb.exe",
                "scrcpy" => "投屏组件|scrcpy.exe",
                "list" => "设备清单|*.txt;*.csv;*.xls;*.xlsx",
                "report" => "设备任务报告|*.csv",
                "file" => "所有文件|*.*",
                _ => throw new ArgumentException("未知的文件类型。")
            }
        };
        return file.ShowDialog(this) == DialogResult.OK ? file.FileNames : [];
    }

    void Reply(object value)
    {
        if (!stopping) web.CoreWebView2.PostWebMessageAsJson(JsonSerializer.Serialize(value));
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        if (canClose) return;
        e.Cancel = true;
        if (stopping) return;
        if (initialized && e.CloseReason == CloseReason.UserClosing && capture == null)
            Reply(new { @event = "closing" });
        else BeginInvoke(Shutdown);
    }

    void Error(string message)
    {
        if (stopping) return;
        Result = 1;
        if (capture == null)
            MessageBox.Show(this, message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        else
        {
            try { using var log = new StreamWriter(File.Open(capture + ".error.txt", FileMode.CreateNew)); log.WriteLine(message); }
            catch (IOException) { Trace.WriteLine(message); }
            catch (UnauthorizedAccessException) { Trace.WriteLine(message); }
        }
        Shutdown();
    }

    async void Shutdown()
    {
        if (stopping) return;
        stopping = true;
        if (windowFile != null && initialized && Result == 0)
        {
            Size normal = WindowState == FormWindowState.Normal ? Size : RestoreBounds.Size;
            if (normal.Width > 0 && normal.Height > 0)
                new DesktopState(normal.Width, normal.Height, DeviceDpi, maximized).Save(windowFile);
        }
        Hide();
        if (worker != null)
        {
            try
            {
                await sending.WaitAsync();
                try { worker.StandardInput.Close(); }
                finally { sending.Release(); }
                await worker.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(30));
                if (worker.ExitCode != 0) Result = 1;
            }
            catch (IOException) { Result = 1; }
            catch (TimeoutException) { Result = 1; }
            finally { worker.Dispose(); }
        }
        canClose = true;
        Close();
    }
}
