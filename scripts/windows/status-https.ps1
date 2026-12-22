#Requires -Version 5.1
# Local inspection only. No credentials or cross-network probes.
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference='Stop'
$homeTLS=Join-Path $repoRoot 'data\.secrets\https'
. (Join-Path $PSScriptRoot 'network.ps1')
$config=Get-FactoryNetwork -Https
$state=Get-Content -LiteralPath "$homeTLS\status.json" -Raw | ConvertFrom-Json
$ca=[Security.Cryptography.X509Certificates.X509Certificate2]::new("$homeTLS\client-ca.crt")
$task=Get-ScheduledTask -TaskPath '\' -TaskName 'TaleShelfSpeechFactory HTTPS' -ErrorAction SilentlyContinue
$fw=Get-NetFirewallRule -Name 'TaleShelfSpeechFactory-Managed-HTTPS' -PolicyStore ActiveStore -ErrorAction SilentlyContinue
$backend=Get-NetTCPConnection -LocalPort $config.api_port -LocalAddress '127.0.0.1' -State Listen -ErrorAction SilentlyContinue
$front=Get-NetTCPConnection -LocalPort $config.https_port -LocalAddress $config.bind -State Listen -ErrorAction SilentlyContinue
$age=([datetimeoffset]::UtcNow-[datetimeoffset]$state.updated_utc).TotalSeconds
$ready=($state.phase -eq 'ready' -and $age -ge -5 -and $age -lt 150 -and $state.pid -eq $front.OwningProcess -and
    $state.factory_pid -eq $backend.OwningProcess -and [datetimeoffset]$state.expires -gt [datetimeoffset]::UtcNow)
$managed=$false
if ($task -and $fw) {
    $addresses=$fw|Get-NetFirewallAddressFilter
    $ports=$fw|Get-NetFirewallPortFilter
    $managed=($task.State -eq 'Running' -and $task.Settings.Enabled -and
        $task.Triggers.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' -and $task.Triggers.Enabled -and
        $fw.Enabled -eq 'True' -and $fw.Direction -eq 'Inbound' -and $fw.Action -eq 'Allow' -and
        $fw.PolicyStoreSource -eq 'PersistentStore' -and $fw.EnforcementStatus -eq 'Enforced' -and
        -not (Compare-Object @($addresses.RemoteAddress) @($config.client)) -and
        -not (Compare-Object @($state.clients) @($config.client)) -and ($addresses.LocalAddress -join ',') -eq $config.bind -and
        $ports.Protocol -eq 'TCP' -and ($ports.LocalPort -join ',') -eq [string]$config.https_port)
}
[pscustomobject]@{
    ApiPort=$config.api_port
    HttpsPort=$config.https_port
    LocalListenerReady=$ready
    BootAndFirewall=$managed
    AllowedClients=($state.clients -join ', ')
    ListenerPID=$front.OwningProcess
    BackendPID=$backend.OwningProcess
    LastUpdateUtc=$state.updated_utc
    Certificate=$state.certificate
    LeafExpiryUtc=$state.expires
    CAExpiryUtc=$ca.NotAfter.ToUniversalTime().ToString('o')
    Connections=$state.open
    Forwarded=$state.connected
    TLSFailures=$state.tls_failed
    BackendFailures=$state.upstream_failed
} | Format-List
if (-not $ready){exit 1}
if (-not $managed){exit 2}
exit 0
