#Requires -Version 5.1
# Preview by default. Only the existing Factory tasks and named firewall rule are managed.
[CmdletBinding()]
param([switch]$Apply)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'network.ps1')
$cfg=Get-FactoryNetwork -Https
$name='TaleShelfSpeechFactory HTTPS'
$rule='TaleShelfSpeechFactory-Managed-HTTPS'
$api=Get-ScheduledTask -TaskPath '\' -TaskName 'TaleShelfSpeechFactory'
$gateway=Get-ScheduledTask -TaskPath '\' -TaskName $name
foreach ($task in @($api,$gateway)) {
    if ($task.Actions.Count -ne 1 -or $task.Actions[0].WorkingDirectory -ne $root -or -not $task.Settings.Enabled) {
        throw 'Tasks must be enabled and belong to this checkout.'
    }
}
$fw=Get-NetFirewallRule -Name $rule -PolicyStore PersistentStore
if ($fw.Direction -ne 'Inbound' -or $fw.Action -ne 'Allow' -or $fw.Enabled -ne 'True' -or
    -not ($fw | Get-NetFirewallApplicationFilter).Program.StartsWith("$root\.runtime\python\", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Unexpected Factory firewall rule.'
}
$iface=($fw | Get-NetFirewallInterfaceFilter).InterfaceAlias
if (@($iface).Count -ne 1 -or $iface -eq 'Any') {throw 'Expected one network adapter.'}
$null=Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias $iface -IPAddress $cfg.bind
if ((Get-NetConnectionProfile -InterfaceAlias $iface).NetworkCategory.ToString() -ne $fw.Profile.ToString()) {
    throw 'Network profile changed. Check the dedicated firewall rule.'
}
$addr=$fw|Get-NetFirewallAddressFilter
$ports=$fw|Get-NetFirewallPortFilter
$state=Get-Content -Raw -LiteralPath (Join-Path $root 'data\.secrets\https\status.json')|ConvertFrom-Json
$apiChange=-not (Get-NetTCPConnection -State Listen -LocalPort $cfg.api_port -LocalAddress 127.0.0.1 -OwningProcess $state.factory_pid -ErrorAction SilentlyContinue)
$fwChange=($ports.Protocol -ne 'TCP' -or ($ports.LocalPort -join ',') -ne [string]$cfg.https_port -or
    ($addr.LocalAddress -join ',') -ne $cfg.bind -or [bool](Compare-Object @($addr.RemoteAddress) @($cfg.client)))
$gatewayChange=($apiChange -or $fwChange -or [bool](Compare-Object @($state.clients) @($cfg.client)) -or
    -not (Get-NetTCPConnection -State Listen -LocalPort $cfg.https_port -LocalAddress $cfg.bind -OwningProcess $state.pid -ErrorAction SilentlyContinue))
[pscustomobject]@{
    ApiPort=$cfg.api_port
    HttpsAddress=$cfg.bind
    HttpsPort=$cfg.https_port
    AllowedClients=($cfg.client -join ', ')
    UpdateFirewall=$fwChange
    RestartAPI=$apiChange
    RestartHTTPS=$gatewayChange
} | Format-List
if (-not $Apply -or -not $gatewayChange) {return}
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {throw 'Apply changes in administrator PowerShell.'}
if (Get-NetTCPConnection -State Established -OwningProcess $state.pid -ErrorAction SilentlyContinue) {
    throw 'Wait for HTTPS connections to finish.'
}
foreach ($port in $cfg.api_port,$cfg.https_port) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -notin $state.pid,$state.factory_pid }) {
        throw "Port $port already in use."
    }
}
if ($apiChange) {
    $python=Join-Path $root '.runtime\api\Scripts\python.exe'
    $db=Join-Path $root 'data\queue.db'
    $check=@'
import sqlite3, sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri()+'?mode=ro', uri=True) as db:
    sys.exit(1 if db.execute("SELECT 1 FROM tasks WHERE status IN ('running','queued') LIMIT 1").fetchone() else 0)
'@
    $check | & $python -I -B -S - $db
    if ($LASTEXITCODE) {throw 'Cannot confirm an idle Factory queue.'}
}
function Stop-FactoryNetworkTask($Task) {
    if ($Task.State -eq 'Ready') { return }
    Stop-ScheduledTask -InputObject $Task
    $limit=[Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Milliseconds 250
        if ((Get-ScheduledTask -TaskPath '\' -TaskName $Task.TaskName).State -eq 'Ready') {return}
    } while ($limit.Elapsed.TotalSeconds -lt 20)
    throw "Timed out stopping $($Task.TaskName)."
}
Stop-FactoryNetworkTask $gateway
if ($fwChange) {
    Set-NetFirewallRule -PolicyStore PersistentStore -Name $rule -Protocol TCP -LocalPort $cfg.https_port -LocalAddress $cfg.bind -RemoteAddress $cfg.client
}
if ($apiChange) {
    Stop-FactoryNetworkTask $api
    Start-ScheduledTask -InputObject $api
}
Start-ScheduledTask -InputObject $gateway
$deadline=(Get-Date).AddSeconds(45)
do {
    Start-Sleep -Seconds 2
    $current=Get-Content -Raw -LiteralPath (Join-Path $root 'data\.secrets\https\status.json')|ConvertFrom-Json
    if ($current.phase -eq 'ready' -and $current.pid -ne $state.pid) {
        & (Join-Path $PSScriptRoot 'status-https.ps1')
        if ($LASTEXITCODE) {throw 'Check gateway and firewall status.'}
        return
    }
} while ((Get-Date) -lt $deadline)
throw 'Gateway not ready. Check supervisor.log and https.log.'
