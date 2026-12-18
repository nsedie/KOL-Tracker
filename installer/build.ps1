# Run from a clean x64 Python environment containing requirements.txt and PyInstaller.
param(
    [string]$Python = "python",
    [string]$MakeNSIS = "makensis.exe",
    [string]$OutputFolder = [Environment]::GetFolderPath("DesktopDirectory")
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path ([IO.Path]::GetTempPath()) ("KOLBuild-" + [guid]::NewGuid().ToString("N"))
$payload = Join-Path $build "dist\KOL Tracker"
$manifest = Join-Path $build "uninstall-files.nsh"
$setup = Join-Path $build "KOL_Tracker_Setup_x64.exe"
$destination = Join-Path $OutputFolder "KOL_Tracker_Setup_x64.exe"
if (Test-Path -LiteralPath $destination) { throw "Choose an empty destination. $destination exists." }

& $Python -I -B -m PyInstaller --distpath "$build\dist" --workpath "$build\work" "$root\build.spec"
if ($LASTEXITCODE) { throw "Application build failed." }
Copy-Item -LiteralPath "$PSScriptRoot\Getting started.txt" -Destination $payload
& $Python -I -B -X utf8 "$PSScriptRoot\prepare_release.py" $payload $manifest
if ($LASTEXITCODE) { throw "Release validation failed." }
& $MakeNSIS /V3 "/DPAYLOAD=$payload" "/DMANIFEST=$manifest" "/DOUTPUT=$setup" "$PSScriptRoot\KOLTracker.nsi"
if ($LASTEXITCODE) { throw "Installer build failed." }
[IO.File]::Copy($setup, $destination, $false)
Get-FileHash -LiteralPath $destination -Algorithm SHA256
Write-Output "Temporary build files are in $build"
