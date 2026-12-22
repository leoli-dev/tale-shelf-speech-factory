#Requires -RunAsAdministrator
#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string]$InterfaceAlias)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$owner=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$name='TaleShelfSpeechFactory HTTPS'
$rule='TaleShelfSpeechFactory-Managed-HTTPS'
$script=Join-Path $PSScriptRoot 'start-https.ps1'
$private=Join-Path $root 'data\.secrets\https'
. (Join-Path $PSScriptRoot 'network.ps1')
$config=Get-FactoryNetwork -Https
$local=[string]$config.bind
$peer=[string[]]@($config.client)
if (-not $peer.Count -or ($peer | Sort-Object -Unique | Measure-Object).Count -ne $peer.Count) {throw 'Invalid client list.'}
foreach ($ip in (@($local)+$peer)) {
    if ($ip -notmatch '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -or ([ipaddress]$ip).ToString() -ne $ip) {throw 'Two private IP addresses required.'}
}
if ($peer -eq $local -or $InterfaceAlias -match '[*?\[\]]') {throw 'Invalid network scope.'}
$null=Get-NetIPAddress -InterfaceAlias $InterfaceAlias -IPAddress $local -AddressFamily IPv4
$profile=(Get-NetConnectionProfile -InterfaceAlias $InterfaceAlias).NetworkCategory.ToString()
if ($profile -notin 'Public','Private') {throw 'Only a single Public or Private profile is supported.'}
$factory=Get-ScheduledTask -TaskPath '\' -TaskName 'TaleShelfSpeechFactory'
if ($factory.Actions[0].WorkingDirectory -ne $root -or $factory.Principal.UserId -notin $owner,$env:USERNAME,[Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {throw 'Run as the Factory boot task owner.'}
foreach($f in $script,"$private\server.pem","$private\client-ca.crt","$root\.runtime\https\Scripts\python.exe") {
    if (-not (Test-Path -LiteralPath $f -PathType Leaf)) {throw "Missing $f"}
}
$runtime=@(Get-ChildItem -LiteralPath "$root\.runtime\python" -Directory -Filter 'cpython-3.13.*-windows-x86_64-none')
if ($runtime.Count -ne 1) {throw 'Expected one managed CPython 3.13 installation.'}
$exe=(Get-Item -LiteralPath (Join-Path $runtime[0].FullName 'python.exe')).FullName
if ((Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) -or (Get-NetFirewallRule -Name $rule -PolicyStore ActiveStore -ErrorAction SilentlyContinue)) {throw 'HTTPS task or rule already installed.'}
. (Join-Path $PSScriptRoot 'task-host.ps1')
$taskHost=$factory.Actions[0].Execute
if ($factory.Actions.Count -ne 1 -or $taskHost -notin @(Get-FactoryTaskHosts)) {
    throw 'Use a single supported PowerShell executable for the Factory API task. See docs/setup.md.'
}
$action=New-ScheduledTaskAction -Execute $taskHost -WorkingDirectory $root -Argument ('-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "'+$script+'"')
$user=New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$trigger=New-ScheduledTaskTrigger -AtStartup
$created=New-NetFirewallRule -PolicyStore PersistentStore -Name $rule -DisplayName $name -Enabled True -Direction Inbound -Action Allow -Profile $profile -InterfaceAlias $InterfaceAlias -Program $exe -LocalAddress $local -RemoteAddress $peer -Protocol TCP -LocalPort $config.https_port -EdgeTraversalPolicy Block
try {
    $active=Get-NetFirewallRule -PolicyStore ActiveStore -Name $rule
    $addr=$active | Get-NetFirewallAddressFilter
    if ((Compare-Object @($addr.RemoteAddress) $peer) -or ($addr.LocalAddress -join ',') -ne $local) {throw 'Wrong firewall scope.'}
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Description 'Factory HTTPS transport. Requires the managed loopback API.' -Action $action -Trigger $trigger -Principal $user -Settings $settings | Out-Null
} catch {
    $created | Remove-NetFirewallRule
    throw
}
Start-ScheduledTask -TaskName $name -TaskPath '\'
