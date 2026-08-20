$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$dest = Join-Path $root "platform-tools"
if (Test-Path (Join-Path $dest "adb.exe")) {
    Write-Host "adb already present: $dest\adb.exe"
    exit 0
}
$zip = Join-Path $env:TEMP "platform-tools.zip"
Write-Host "Downloading ADB platform-tools..."
Invoke-WebRequest -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $zip
Expand-Archive -Path $zip -DestinationPath $root -Force
Remove-Item $zip
& (Join-Path $dest "adb.exe") version
