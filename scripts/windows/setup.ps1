#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet("both", "qwen", "cosy", "breeze", "api")][string] $Profile = "both",
    [switch] $Offline,
    [switch] $CheckOnly
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
if ($env:OS -ne "Windows_NT" -or $env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
    throw "The pinned CUDA environments require 64-bit Windows on x86-64."
}
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runtime = Join-Path $root ".runtime"
$uv = Join-Path $runtime "bin\uv.exe"
$cache = Join-Path $runtime "cache"
$api = Join-Path $runtime "api\Scripts\python.exe"
if (Test-Path -LiteralPath "$runtime\bin\uv" -PathType Leaf) {
    throw "Found a Linux runtime. Use a separate checkout for Windows."
}
$zip = Join-Path $cache "uv-bootstrap.zip"
$zipDigest = "35fc29e03e62f3cda769bc12773f3cb70ce305d0d36c0d8bd0c117dd0b3fcd14"
$uvDigest = "8b195342b08f0df907ec9341a6e6b9fd1a0b30db2a2e8bf8fb0552d8bf94f59c"
$url = "https://github.com/astral-sh/uv/releases/download/0.11.17/uv-x86_64-pc-windows-msvc.zip"
$previous = @{}
$progressBefore = $ProgressPreference

function Test-FactoryFile([string]$Path, [string]$Digest) {
    return ((Test-Path -LiteralPath $Path -PathType Leaf) -and
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Digest)
}
function Invoke-FactoryUv {
    & $uv @args
    if ($LASTEXITCODE -ne 0) { throw "uv failed with exit code $LASTEXITCODE" }
}
function Set-FactoryVariable([string]$Name, [string]$Value) {
    if (-not $previous.ContainsKey($Name)) {
        $previous[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process")
    }
    if ($Value -eq "") {
        [Environment]::SetEnvironmentVariable($Name, $null, "Process")
    } else {
        [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
    }
}
Push-Location -LiteralPath $root
try {
    $ProgressPreference = "SilentlyContinue"
    foreach ($name in [Environment]::GetEnvironmentVariables().Keys) {
        if ($name -match '^(UV_|PIP_|PYTHON|VIRTUAL_ENV|CONDA_PREFIX|FACTORY_TOKEN|HF_TOKEN|GITHUB_TOKEN|GH_TOKEN)') {
            Set-FactoryVariable $name ""
        }
    }
    $settings = @{
        UV_PYTHON_INSTALL_DIR = "$runtime\python"
        UV_PYTHON_BIN_DIR = "$runtime\bin"
        UV_TOOL_DIR = "$runtime\tools"
        UV_TOOL_BIN_DIR = "$runtime\bin"
        UV_PROJECT_ENVIRONMENT = "$runtime\api"
        UV_CACHE_DIR = "$cache\uv"
        UV_MANAGED_PYTHON = "1"
        UV_NO_CONFIG = "1"
        UV_HTTP_TIMEOUT = "600"
        UV_LINK_MODE = "copy"
        UV_NO_PROGRESS = "1"
        PYTHONNOUSERSITE = "1"
        PYTHONUTF8 = "1"
    }
    foreach ($item in $settings.GetEnumerator()) { Set-FactoryVariable $item.Key $item.Value }
    if ($Offline -or $CheckOnly) { Set-FactoryVariable UV_OFFLINE "1" }
    if (-not $CheckOnly) {
        foreach ($dir in @("$runtime\bin", "$runtime\python", $cache, "$cache\tmp")) {
            [void][IO.Directory]::CreateDirectory($dir)
        }
        if (-not (Test-FactoryFile $uv $uvDigest)) {
            if (-not (Test-FactoryFile $zip $zipDigest)) {
                if ($Offline) { throw "Offline mode requires an existing verified uv binary or bootstrap archive." }
                Write-Host "Downloading uv 0.11.17 from astral-sh/uv"
                Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile "$zip.partial"
                if (-not (Test-FactoryFile "$zip.partial" $zipDigest)) { throw "uv archive SHA-256 mismatch" }
                Move-Item -LiteralPath "$zip.partial" -Destination $zip -Force
            }
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $archive = [IO.Compression.ZipFile]::OpenRead($zip)
            try {
                $entry = $archive.GetEntry("uv.exe")
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $uv, $true)
            } finally { $archive.Dispose() }
        }
    }
    if (-not (Test-FactoryFile $uv $uvDigest)) { throw "Missing or damaged repo-local uv.exe" }
    if (-not $CheckOnly) {
        $versions = @("3.13.13")
        if ($Profile -ne "api") { $versions += "3.11.15" }
        if ($Profile -in "cosy", "both") { $versions += "3.10.20" }
        Invoke-FactoryUv python install @versions --no-bin --no-registry
        Invoke-FactoryUv sync --frozen --python 3.13.13
    }
    if (-not (Test-Path -LiteralPath $api)) { throw "API environment missing. Run .\scripts\windows\setup.ps1." }
    $parameters = @("--profile", $Profile)
    if ($Offline -or $CheckOnly) { $parameters += "--offline" }
    if ($CheckOnly) { $parameters += "--check-only" }
    & $api -I -B -X utf8 -u "setup\install.py" @parameters
    if ($LASTEXITCODE -ne 0) { throw "Factory setup failed. Fix the error above, then rerun setup." }
} finally {
    foreach ($item in $previous.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($item.Key, $item.Value, "Process")
    }
    $ProgressPreference = $progressBefore
    Pop-Location
}
