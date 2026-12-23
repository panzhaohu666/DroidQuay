# Build a fresh Windows x64 distribution. Existing installations are never replaced.
[CmdletBinding()]
param(
    [string]$OutputDir = (Join-Path $PSScriptRoot 'dist\DroidQuay'),
    [string]$Python = 'python',
    [switch]$Offline
)
$ErrorActionPreference = 'Stop'

function New-DroidQuayIcon([string]$Path) {
    # Use a PNG-compressed 256px ICO entry so the source tree stays text-only.
    Add-Type -AssemblyName System.Drawing
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
    $bitmap = [Drawing.Bitmap]::new(256,256)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $tile = [Drawing.Drawing2D.GraphicsPath]::new()
    $letter = [Drawing.Drawing2D.GraphicsPath]::new()
    $blue = [Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(36,99,235))
    $mint = [Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(113,246,235))
    $png = [IO.MemoryStream]::new()
    try {
        $graphics.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $tile.AddArc(4,4,108,108,180,90)
        $tile.AddArc(144,4,108,108,270,90)
        $tile.AddArc(144,144,108,108,0,90)
        $tile.AddArc(4,144,108,108,90,90)
        $tile.CloseFigure()
        $graphics.FillPath($blue,$tile)
        $letter.AddLine(60,54,130,54)
        $letter.AddArc(56,54,148,148,-90,180)
        $letter.AddLine(130,202,60,202)
        $letter.CloseFigure()
        $letter.AddLine(94,86,130,86)
        $letter.AddArc(88,86,84,84,-90,180)
        $letter.AddLine(130,170,94,170)
        $letter.CloseFigure()
        $graphics.FillPath([Drawing.Brushes]::White,$letter)
        $graphics.FillEllipse($mint,111,112,32,32)
        $bitmap.Save($png,[Drawing.Imaging.ImageFormat]::Png)
        $writer = [IO.BinaryWriter]::new([IO.File]::Create($Path))
        try {
            $writer.Write([byte[]](0,0,1,0,1,0,0,0,0,0,1,0,32,0))
            $writer.Write([int]$png.Length)
            $writer.Write([int]22)
            $writer.Write($png.ToArray())
        } finally { $writer.Dispose() }
    } finally {
        foreach ($item in $png,$mint,$blue,$letter,$tile,$graphics,$bitmap) { $item.Dispose() }
    }
}

$out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDir)
if ((Test-Path -LiteralPath $out) -and (Get-ChildItem -LiteralPath $out -Force)) {
    throw "Select a new or empty output directory using -OutputDir. Already populated: $out"
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -c "import sys,struct,PyInstaller,xlrd; assert sys.version_info >= (3,11) and struct.calcsize('P') == 8"
    if ($LASTEXITCODE) { throw 'Requires Python 3.11+ x64 with PyInstaller and xlrd.' }
    $scratch = Join-Path $PSScriptRoot ('build\' + [guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($scratch)
    New-DroidQuayIcon (Join-Path $PSScriptRoot 'host\obj\DroidQuay.ico')
    $restore = @()
    if ($Offline) {
        # Only use the local NuGet package cache. No network package feeds.
        $restore = @('--source', $scratch, '-p:NuGetAudit=false')
    }
    & dotnet publish .\host\DroidQuay.csproj -c Release -r win-x64 --self-contained false -o $out @restore
    if ($LASTEXITCODE) { throw 'Desktop build failed.' }
    & $Python -m PyInstaller --onedir --console --noupx --log-level WARN --name worker `
        --specpath $scratch --workpath (Join-Path $scratch 'work') --distpath $out `
        --paths $PSScriptRoot (Join-Path $PSScriptRoot 'engine\main.py')
    if ($LASTEXITCODE) { throw 'Device engine build failed.' }
    & $Python -c "import sys,shutil,pathlib; shutil.copyfile(pathlib.Path(sys.base_prefix)/'LICENSE.txt',sys.argv[1])" (Join-Path $out 'licenses\Python.txt')
    if ($LASTEXITCODE) { throw 'Python license copy failed.' }
    & $Python -c "from importlib.metadata import distribution; import sys,shutil; d=distribution('pyinstaller'); p=next(i for i in d.files if i.name=='COPYING.txt'); shutil.copyfile(d.locate_file(p),sys.argv[1])" (Join-Path $out 'licenses\PyInstaller.txt')
    if ($LASTEXITCODE) { throw 'PyInstaller license copy failed.' }
    & $Python -c "from importlib.metadata import distribution; import sys,shutil; d=distribution('xlrd'); p=next(i for i in d.files if i.name=='LICENSE'); shutil.copyfile(d.locate_file(p),sys.argv[1])" (Join-Path $out 'licenses\xlrd.txt')
    if ($LASTEXITCODE) { throw 'xlrd license copy failed.' }
    foreach ($doc in 'LICENSE', 'README.md', 'THIRD_PARTY.md') {
        if (Test-Path -LiteralPath $doc -PathType Leaf) { Copy-Item -LiteralPath $doc -Destination $out }
    }
    foreach ($asset in 'DroidQuay.exe','WebView2Loader.dll','worker\worker.exe','ui\index.html','licenses\WebView2.txt') {
        if (!(Test-Path -LiteralPath (Join-Path $out $asset) -PathType Leaf)) { throw "Missing $asset" }
    }
    $check = Start-Process -FilePath (Join-Path $out 'DroidQuay.exe') -ArgumentList '--check-engine' -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode -ne 0) { throw 'Packaged engine check failed.' }
    Write-Output 'Packaged engine check passed.'
    Write-Output "Built $out\DroidQuay.exe"
} finally {
    Pop-Location
}
