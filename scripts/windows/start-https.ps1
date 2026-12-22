#Requires -Version 5.1
# Same unprivileged account as the Factory boot task.
[CmdletBinding()]
param([switch] $UntilRegistered)
$ErrorActionPreference='Stop'
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if ([Diagnostics.Process]::GetCurrentProcess().SessionId -eq 0) {
    . (Join-Path $PSScriptRoot 'service-lifetime.ps1')
    Initialize-FactoryServiceLifetime
}
. (Join-Path $PSScriptRoot 'network.ps1')
$config=Get-FactoryNetwork -Https
$private=Join-Path $repoRoot 'data\.secrets\https'
$python=Join-Path $repoRoot '.runtime\https\Scripts\python.exe'
$log=Join-Path $private 'supervisor.log'
function Write-GatewayEvent([string] $Message) {
    if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 1048576) {
        Move-Item -LiteralPath $log -Destination "$log.old" -Force
    }
    Add-Content -LiteralPath $log -Encoding UTF8 -Value ("{0:o} {1}" -f [datetime]::UtcNow,$Message)
}
function Get-FactoryOwner {
    $listener=Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -LocalPort $config.api_port -ErrorAction SilentlyContinue
    if (-not $listener) {return}
    $service=New-Object -ComObject Schedule.Service
    $service.Connect()
    $job=$service.GetFolder('\').GetTask('TaleShelfSpeechFactory')
    $instances=@($job.GetInstances(0))
    if ($instances.Count -ne 1) {return}
    $rootId=$instances[0].EnginePID
    $processId=$listener.OwningProcess
    for ($i=0;$i -lt 4 -and $processId;$i++) {
        if ($processId -eq $rootId) {return [int]$listener.OwningProcess}
        $processId=(Get-CimInstance Win32_Process -Filter "ProcessId=$processId").ParentProcessId
    }
}
$marker=Join-Path $private 'boot-owner'
if ($UntilRegistered) {
    if (Test-Path -LiteralPath $marker) {throw 'Boot supervisor already installed.'}
    $env:FACTORY_SESSION_GATEWAY='1'
} else {
    $env:FACTORY_SESSION_GATEWAY=$null
    Set-Content -LiteralPath $marker -Value $PID -Encoding ASCII
}
Write-GatewayEvent "supervisor started pid=$PID temporary=$UntilRegistered"
$last=''
while ($true) {
    if ($UntilRegistered -and (Test-Path -LiteralPath $marker)) {
        Write-GatewayEvent 'session supervisor handed over to boot task'
        return
    }
    try {
        $owner=Get-FactoryOwner
        if ($owner) {
            Write-GatewayEvent "launch backend=$owner"
            & $python -E -s -B -X utf8 (Join-Path $repoRoot "src") https $owner
            Write-GatewayEvent "worker exit code=$LASTEXITCODE"
            $last=''
        } elseif ($last -ne 'waiting') {
            Write-GatewayEvent 'waiting for the managed Factory API'
            $last='waiting'
        }
    } catch {
        $cause=$_.Exception.GetType().Name
        if ($last -ne $cause) { Write-GatewayEvent "supervisor error=$cause"; $last=$cause }
    }
    Start-Sleep -Seconds 5
}
