param([int]$X = 0, [int]$Y = 1500, [int]$W = 2880, [int]$H = 300, [string]$Out = "$PSScriptRoot\shot.png", [double]$Scale = 1.0)
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public static class Dpi { [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c); }
"@
[Dpi]::SetThreadDpiAwarenessContext([IntPtr]::new(-4)) | Out-Null
Add-Type -AssemblyName System.Drawing
$bmp = New-Object System.Drawing.Bitmap $W, $H
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($X, $Y, 0, 0, (New-Object System.Drawing.Size $W, $H), [System.Drawing.CopyPixelOperation]::SourceCopy)
if ($Scale -ne 1.0) {
  $w2 = [int]($W * $Scale); $h2 = [int]($H * $Scale)
  $b2 = New-Object System.Drawing.Bitmap $w2, $h2
  $g2 = [System.Drawing.Graphics]::FromImage($b2); $g2.InterpolationMode = 'HighQualityBicubic'
  $g2.DrawImage($bmp, 0, 0, $w2, $h2); $b2.Save($Out); $g2.Dispose(); $b2.Dispose()
} else { $bmp.Save($Out) }
$g.Dispose(); $bmp.Dispose()
$Out
