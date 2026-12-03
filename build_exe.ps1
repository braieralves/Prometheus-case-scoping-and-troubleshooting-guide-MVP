# Builds dist\PrometheusCaseGuide\PrometheusCaseGuide.exe (a self-contained folder): no Python or install needed on the target machine.
# Usage (from the repository root):  powershell -ExecutionPolicy Bypass -File .\build_exe.ps1 [-OneFile]
# The default folder build keeps the runtime next to the exe. -OneFile makes a single exe that unpacks into %TEMP% at start,
# which Windows Application Control (AppLocker/WDAC) policies often block.
param([switch]$OneFile)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install --quiet pyinstaller

$data = @("--add-data", "web;web", "--add-data", "knowledge\playbook.json;knowledge")
# Translations only: skip the translator skeleton and scratch files. The internal wiki cache is never bundled.
Get-ChildItem knowledge\i18n -Filter *.json | Where-Object { $_.Name -ne "_template.json" } | ForEach-Object {
    $data += @("--add-data", "knowledge\i18n\$($_.Name);knowledge\i18n")
}

$mode = if ($OneFile) { "--onefile" } else { "--onedir" }
python -m PyInstaller --noconfirm --clean $mode --name PrometheusCaseGuide @data app.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$built = if ($OneFile) { "dist\PrometheusCaseGuide.exe" } else { "dist\PrometheusCaseGuide\PrometheusCaseGuide.exe" }
Write-Host "Built: $(Resolve-Path $built)"
