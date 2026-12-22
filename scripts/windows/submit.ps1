#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string] $Config,
    [Parameter(Mandatory=$true)][string] $Text,
    [Parameter(Mandatory=$true)][string] $Reference,
    [ValidateRange(1,65535)][int] $Port,
    [Guid] $TaskId = [Guid]::NewGuid()
)
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'network.ps1')
$network = Get-FactoryNetwork
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = $network.api_port }
$python = Join-Path $repoRoot ".runtime\api\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Run .\scripts\windows\setup.ps1 first." }
. (Join-Path $PSScriptRoot "credentials.ps1")
$before = $env:FACTORY_TOKEN
try {
    $cfgPath = (Resolve-Path -LiteralPath $Config).ProviderPath
    $textPath = (Resolve-Path -LiteralPath $Text).ProviderPath
    $refPath = (Resolve-Path -LiteralPath $Reference).ProviderPath
    $env:FACTORY_TOKEN = Get-FactoryApiKey -Root $repoRoot
    $output = Join-Path $repoRoot "outputs\$TaskId"
    Write-Host "Submitting one section. Reconnect with -TaskId $TaskId and the same inputs."
    & $python -E -s -B -X utf8 (Join-Path $repoRoot "src") receive $cfgPath $refPath $output --text $textPath --id $TaskId --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Submission or download did not complete. See the status above." }
} finally { $env:FACTORY_TOKEN = $before }
