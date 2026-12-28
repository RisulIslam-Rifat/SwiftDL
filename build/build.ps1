# Builds the Windows EXE:  .\build\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "1/3 generating icons..."
python build/make_icons.py
if ($LASTEXITCODE -ne 0) { throw "icon generation failed" }

Write-Host "2/3 running tests..."
python -m pytest tests/test_engine.py -q
if ($LASTEXITCODE -ne 0) { throw "tests failed" }

Write-Host "3/3 building SwiftDL.exe (this takes a few minutes)..."
python -m PyInstaller --noconfirm --clean swiftdl.spec
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

$exe = Join-Path $root "dist\SwiftDL.exe"
if (-not (Test-Path $exe)) { throw "exe not produced" }
$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host ""
Write-Host "BUILD OK: $exe ($size MB)" -ForegroundColor Green
Write-Host "Run self test:  dist\SwiftDL.exe --selftest"
