#Requires -Version 5.1
# Create a per-user shortcut to this checkout. No registry or task changes.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$name = "TaleShelfSpeechFactory"
$entry = Join-Path $PSScriptRoot "$name.cmd"
$desktop = [Environment]::GetFolderPath("DesktopDirectory")
$link = Join-Path $desktop "$name.lnk"
$icon = Join-Path $root ".runtime\$name.ico"
if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { throw "Missing $entry" }
if (-not (Test-Path -LiteralPath "$root\.runtime\api\Scripts\python.exe" -PathType Leaf)) {
    throw "Run .\scripts\windows\setup.ps1 first."
}
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
if ((Test-Path -LiteralPath $link) -and ($shortcut.TargetPath -notin $entry,"$root\$name.cmd" -or $shortcut.Arguments)) {
    throw "A different shortcut already exists at $link."
}

# Draw the same waveform as the offline report at several native icon sizes.
Add-Type -AssemblyName System.Drawing
function New-FactoryIconImage([int] $Size) {
    $bitmap = [Drawing.Bitmap]::new($Size, $Size)
    $g = [Drawing.Graphics]::FromImage($bitmap)
    $shape = [Drawing.Drawing2D.GraphicsPath]::new()
    $green = [Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(18, 109, 88))
    $pen = [Drawing.Pen]::new([Drawing.Color]::FromArgb(255, 254, 250), 2.6)
    $stream = [IO.MemoryStream]::new()
    try {
        $g.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $g.ScaleTransform($Size/34.0, $Size/34.0)
        $shape.AddArc(1, 1, 18, 18, 180, 90)
        $shape.AddArc(15, 1, 18, 18, 270, 90)
        $shape.AddArc(15, 15, 18, 18, 0, 90)
        $shape.AddArc(1, 15, 18, 18, 90, 90)
        $shape.CloseFigure()
        $g.FillPath($green, $shape)
        $pen.StartCap = $pen.EndCap = [Drawing.Drawing2D.LineCap]::Round
        $heights = @(2, 7, 10, 6, 3)
        for ($i = 0; $i -lt 5; $i++) {
            $x = 7 + 5 * $i
            $g.DrawLine($pen, $x, 17 - $heights[$i], $x, 17 + $heights[$i])
        }
        $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
        return ,$stream.ToArray()
    } finally {
        $stream.Dispose()
        $pen.Dispose()
        $green.Dispose()
        $shape.Dispose()
        $g.Dispose()
        $bitmap.Dispose()
    }
}
$sizes = @(16, 24, 32, 48, 64, 128, 256)
$offset = 6 + 16 * $sizes.Count
$images = @()
$buffer = [IO.MemoryStream]::new()
$writer = [IO.BinaryWriter]::new($buffer)
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    foreach ($size in $sizes) {
        $png = New-FactoryIconImage $size
        $images += ,$png
        $writer.Write([byte]($size % 256))
        $writer.Write([byte]($size % 256))
        $writer.Write([uint16]0)
        $writer.Write([uint16]1)
        $writer.Write([uint16]32)
        $writer.Write([uint32]$png.Length)
        $writer.Write([uint32]$offset)
        $offset += $png.Length
    }
    foreach ($png in $images) { $writer.Write([byte[]]$png) }
    $writer.Flush()
    [IO.File]::WriteAllBytes($icon, $buffer.ToArray())
} finally { $writer.Dispose(); $buffer.Dispose() }

$shortcut.TargetPath = $entry
$shortcut.WorkingDirectory = $root
$shortcut.Arguments = ""
$shortcut.Description = "Start TaleShelfSpeechFactory or check its status"
$shortcut.IconLocation = "$icon,0"
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Output $link
