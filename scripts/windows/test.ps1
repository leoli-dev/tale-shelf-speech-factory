#Requires -Version 5.1
[CmdletBinding()]
param()
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference = "Stop"
$api = Join-Path $repoRoot ".runtime\api\Scripts"
$python = Join-Path $api "python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Run .\scripts\windows\setup.ps1 -Profile api first." }
Push-Location -LiteralPath $repoRoot
try {
    & "$api\ruff.exe" check .
    if ($LASTEXITCODE -ne 0) { throw "Lint failed." }
    & "$api\ruff.exe" format --check .
    if ($LASTEXITCODE -ne 0) { throw "Formatting failed." }
    & $python -E -s -B -X utf8 -m pytest tests -q --tb=short
    if ($LASTEXITCODE -ne 0) { throw "Tests failed." }
    & $python -E -s -B -X utf8 tests\stress.py
    if ($LASTEXITCODE -ne 0) { throw "Stress input check failed." }
    & $python -E -s -B -X utf8 -S kit\smoke.py
    if ($LASTEXITCODE -ne 0) { throw "Replay check failed." }
    $https = Join-Path $repoRoot ".runtime\https\Scripts\python.exe"
    if (Test-Path -LiteralPath $https -PathType Leaf) {
        & $https -I -B -X utf8 tests\https_smoke.py
        if ($LASTEXITCODE -ne 0) { throw "HTTPS checks failed." }
    }
} finally { Pop-Location }
