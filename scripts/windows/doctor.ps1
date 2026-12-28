#Requires -Version 5.1
[CmdletBinding()]
param([ValidateSet("both", "qwen", "cosy", "breeze", "api")][string] $Profile = "both")
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference = "Stop"
& (Join-Path $PSScriptRoot "setup.ps1") -Profile $Profile -CheckOnly
$python = Join-Path $repoRoot ".runtime\api\Scripts\python.exe"
& $python -I -B -X utf8 -u (Join-Path $repoRoot "setup\doctor.py") $Profile
if ($LASTEXITCODE -ne 0) { throw "Could not verify all selected environments." }
