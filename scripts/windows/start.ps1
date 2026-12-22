#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateRange(1,65535)][int] $Port,
    [ValidateRange(1,999999)][int] $MaxBodyMiB,
    [ValidateRange(1,999999)][int] $MaxConfigMiB,
    [ValidateRange(1,999999)][int] $MaxTextMiB,
    [ValidateRange(1,999999)][int] $MaxReferenceMiB,
    [ValidateRange(0,100)][double] $MaxFailedCharPercent,
    [ValidateRange(256,50000)][int] $UnitChars = 12000
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if ([Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0) {
    . (Join-Path $PSScriptRoot 'service-lifetime.ps1')
    Initialize-FactoryServiceLifetime
}
. (Join-Path $PSScriptRoot 'network.ps1')
$network = Get-FactoryNetwork
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = $network.api_port }
$python = Join-Path $repoRoot ".runtime\api\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Run .\scripts\windows\setup.ps1 first." }
. (Join-Path $PSScriptRoot "credentials.ps1")
$before = $env:FACTORY_TOKEN
try {
    $env:FACTORY_TOKEN = Get-FactoryApiKey -Root $repoRoot -Create
    $options = @("--port", $Port, "--unit-chars", $UnitChars)
    if ($PSBoundParameters.ContainsKey("MaxFailedCharPercent")) {
        $options += @("--max-failed-char-percent", $MaxFailedCharPercent.ToString("R", [Globalization.CultureInfo]::InvariantCulture))
    }
    foreach ($part in @("body","config","text","reference")) {
        $parameter = "Max" + $part + "MiB"
        if ($PSBoundParameters.ContainsKey($parameter)) {
            $options += @("--max-$part-mib", $PSBoundParameters[$parameter])
        }
    }
    & $python -E -s -B -X utf8 (Join-Path $repoRoot "src") api @options
    if ($LASTEXITCODE -ne 0) { throw "Factory exited with code $LASTEXITCODE" }
} finally { $env:FACTORY_TOKEN = $before }
