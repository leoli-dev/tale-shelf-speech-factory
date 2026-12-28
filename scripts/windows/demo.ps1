#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet("qwen", "cosy", "breeze")][string] $Model = "qwen",
    [ValidateSet("section", "reading", "letter", "ferry")][string] $Example = "reading",
    [ValidateRange(1,65535)][int] $Port,
    [Guid] $TaskId = [Guid]::NewGuid()
)
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'network.ps1')
$network = Get-FactoryNetwork
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = $network.api_port }
$python = Join-Path $repoRoot ".runtime\api\Scripts\python.exe"
$voice = Join-Path $repoRoot ".runtime\sample-pcm16.wav"
if (-not (Test-Path -LiteralPath $voice)) { throw "Install a speech profile using .\scripts\windows\setup.ps1 first." }
. (Join-Path $PSScriptRoot "credentials.ps1")
$before = $env:FACTORY_TOKEN
try {
    $env:FACTORY_TOKEN = Get-FactoryApiKey -Root $repoRoot
    $spec = Join-Path $repoRoot "examples\$Example.json"
    $modelId = @{ cosy = "cosyvoice3"; qwen = "qwen3-tts"; breeze = "breeze-tts-2" }[$Model]
    $output = Join-Path $repoRoot "outputs\$TaskId"
    Write-Host "Submitting $Example to $modelId with task id $TaskId"
    & $python -E -s -B -X utf8 (Join-Path $repoRoot "src") receive $spec $voice $output --id $TaskId --port $Port --model $modelId
    if ($LASTEXITCODE -ne 0) { throw "Download did not complete. See the error above." }
} finally { $env:FACTORY_TOKEN = $before }
