using System.Diagnostics;
using System.Text.Json;

namespace DroidQuay;

sealed record DesktopState(int Width, int Height, int Dpi, bool Maximized)
{
    public static DesktopState? Load(string path)
    {
        if (!File.Exists(path)) return null;
        try
        {
            var state = JsonSerializer.Deserialize<DesktopState>(File.ReadAllText(path));
            return state is { Width: > 0, Height: > 0, Dpi: > 0 } ? state : null;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            Trace.WriteLine(ex);
            return null;
        }
    }

    public Size Fit(int dpi, Size minimum, Size workArea)
    {
        int Scale(int length, int min, int max) =>
            (int)Math.Clamp(Math.Round((double)length * dpi / Dpi), Math.Min(min, max), max);
        return new Size(Scale(Width, minimum.Width, workArea.Width),
            Scale(Height, minimum.Height, workArea.Height));
    }

    public void Save(string path)
    {
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            try
            {
                File.WriteAllText(temp, JsonSerializer.Serialize(this));
                File.Move(temp, path, true);
            }
            finally { File.Delete(temp); }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // A read-only preferences directory must not prevent the worker shutting down.
            Trace.WriteLine(ex);
        }
    }

    // Only paths supplied by WebView2's native file objects are eligible.
    public static string[] LocalApks(string?[]? paths)
    {
        const string error = "请只拖入本机的非空 APK 文件，不支持目录、链接或网络路径。";
        if (paths == null || paths.Length == 0) throw new ArgumentException(error);
        return paths.Select(path =>
        {
            if (string.IsNullOrEmpty(path) || !Path.IsPathFullyQualified(path)
                || !char.IsAsciiLetter(path[0]) || path[1] != ':' || path.AsSpan(2).Contains(':')
                || !path.EndsWith(".apk", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException(error);

            var drive = new DriveInfo(path[..3]);
            if (drive.DriveType is not (DriveType.Fixed or DriveType.Removable or DriveType.Ram or DriveType.CDRom))
                throw new ArgumentException(error);
            string full = Path.GetFullPath(path);
            string current = drive.RootDirectory.FullName;
            foreach (var part in full[3..].Split(Path.DirectorySeparatorChar))
            {
                current = Path.Combine(current, part);
                if ((File.GetAttributes(current) & (FileAttributes.ReparsePoint | FileAttributes.Offline)) != 0)
                    throw new ArgumentException(error);
            }
            var file = new FileInfo(full);
            if (!file.Exists || file.Length == 0) throw new ArgumentException(error);
            return full;
        }).ToArray();
    }
}
