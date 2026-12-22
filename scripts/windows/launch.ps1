#Requires -Version 5.1
# The desktop entry point uses no service credential and never stops a running instance.
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int] $Port,
    [switch] $Quiet,
    [switch] $CheckOnly
)
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'network.ps1')
$network = Get-FactoryNetwork
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = $network.api_port }
$baseUrl = "http://127.0.0.1:$Port/v1"
$startScript = Join-Path $PSScriptRoot "start.ps1"
. (Join-Path $PSScriptRoot 'task-host.ps1')
$taskHosts = @(Get-FactoryTaskHosts)

function Test-FactoryWriter {
    # Only the server that owns this checkout should be treated as our running service.
    $path = Join-Path $repoRoot "data\.writer.lock"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    $stream = [IO.File]::Open($path, "Open", "ReadWrite", "ReadWrite")
    try {
        try { $stream.Lock(0, 1) }
        catch {
            $errorNumber = $_.Exception.GetBaseException().HResult -band 0xffff
            if ($errorNumber -eq 33) { return $true }  # ERROR_LOCK_VIOLATION
            throw
        }
        $stream.Unlock(0, 1)
        return $false
    } finally { $stream.Dispose() }
}

function Get-FactoryState {
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $bound = $listeners | Where-Object {
        $_.Port -eq $Port -and ($_.Address.Equals([Net.IPAddress]::Loopback) -or $_.Address.Equals([Net.IPAddress]::Any))
    }
    if (-not $bound) { return "offline" }
    if (-not (Test-FactoryWriter)) { return "occupied" }

    # Probe the existing authentication guard. Never send a key, follow redirects or use a proxy.
    $handler = New-Object Net.Http.HttpClientHandler
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $http = [Net.Http.HttpClient]::new($handler)
    $http.Timeout = [TimeSpan]::FromSeconds(2)
    $http.MaxResponseContentBufferSize = 2048
    try {
        $res = $http.GetAsync("$baseUrl/tasks/00000000-0000-4000-8000-000000000000").GetAwaiter().GetResult()
        try {
            if ([int]$res.StatusCode -eq 401 -and
                $res.Content.ReadAsStringAsync().GetAwaiter().GetResult() -eq '{"code":"unauthorized"}') {
                return "ready"
            }
            return "occupied"
        } finally { $res.Dispose() }
    } catch { return "pending" }
    finally { $http.Dispose() }
}

function Start-FactoryBackground {
    $arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $startScript + '"'
    $job = $null
    if ($Port -eq $network.api_port) {
        $job = Get-ScheduledTask -TaskName "TaleShelfSpeechFactory" -TaskPath "\" -ErrorAction SilentlyContinue
    }
    if ($job -and $job.Settings.Enabled -and $job.Actions.Count -eq 1 -and
        $job.Actions[0].WorkingDirectory -eq $repoRoot -and
        $job.Actions[0].Execute -in $taskHosts -and
        $job.Actions[0].Arguments -eq $arguments) {
        if ($job.State -ne "Running" -and $job.State -ne "Queued") {
            Start-ScheduledTask -InputObject $job -ErrorAction Stop
        }
        return
    }
    if (Test-FactoryWriter) { throw "此目录已有服务在运行，请检查端口设置。" }
    $arguments += " -Port $Port"
    Start-Process -FilePath $taskHosts[0] -WorkingDirectory $repoRoot -WindowStyle Hidden -ArgumentList $arguments
}

function Invoke-FactoryLaunch {
    if (-not (Test-Path -LiteralPath (Join-Path $repoRoot ".runtime\api\Scripts\python.exe") -PathType Leaf)) {
        throw "请先在项目目录运行 .\scripts\windows\setup.ps1 安装服务。"
    }
    Add-Type -AssemblyName System.Net.Http
    $limit = [Diagnostics.Stopwatch]::StartNew()
    $guard = $null
    $gate = Join-Path $repoRoot ".runtime\launcher.lock"
    # Serialise simultaneous double clicks across sessions. The service also holds its own writer lock.
    do {
        try { $guard = [IO.File]::Open($gate, "OpenOrCreate", "ReadWrite", "None") }
        catch {
            if (($_.Exception.GetBaseException().HResult -band 0xffff) -ne 32) { throw }
            Start-Sleep -Milliseconds 200
        }
    } until ($guard -or $limit.Elapsed.TotalSeconds -ge 45)
    if (-not $guard) { throw "启动器繁忙，请稍后再试。" }
    try {
        $state = Get-FactoryState
        if ($state -eq "ready") { return "服务已在运行" }
        if ($state -eq "occupied") { throw "端口 $Port 已被其他服务占用。请检查端口设置。" }
        if ($CheckOnly) { throw "服务尚未就绪。" }
        if ($state -eq "offline") { Start-FactoryBackground }
        $limit.Restart()
        do {
            Start-Sleep -Milliseconds 350
            $state = Get-FactoryState
            if ($state -eq "ready") { return "服务已启动" }
            if ($state -eq "occupied") { throw "端口 $Port 已被其他服务占用。请检查端口设置。" }
        } while ($limit.Elapsed.TotalSeconds -lt 45)
        throw "启动超时。请在项目目录运行 .\scripts\windows\start.ps1 查看详细错误。"
    } finally { $guard.Dispose() }
}

function Start-RegisteredFactoryHttps {
    if ($CheckOnly -or $Port -ne $network.api_port) { return }
    $scriptPath = Join-Path $PSScriptRoot 'start-https.ps1'
    if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) { return }
    $job = Get-ScheduledTask -TaskPath '\' -TaskName 'TaleShelfSpeechFactory HTTPS' -ErrorAction SilentlyContinue
    $expected = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $scriptPath + '"'
    if ($job -and $job.Settings.Enabled -and $job.State -eq 'Ready' -and $job.Actions.Count -eq 1 -and
        $job.Actions[0].WorkingDirectory -eq $repoRoot -and $job.Actions[0].Execute -in $taskHosts -and
        $job.Actions[0].Arguments -eq $expected) {
        Start-ScheduledTask -InputObject $job -ErrorAction Stop
    }
}

try {
    $status = Invoke-FactoryLaunch
    Start-RegisteredFactoryHttps
    if ($Quiet) { Write-Output "READY $baseUrl" }
    else {
        $message = $status + [Environment]::NewLine + $baseUrl + [Environment]::NewLine + [Environment]::NewLine +
            "模型按需加载。关闭此提示后，服务会继续在后台运行。"
        [void](New-Object -ComObject WScript.Shell).Popup($message, 7, "TaleShelfSpeechFactory", 64)
    }
    exit 0
} catch {
    $message = $_.Exception.Message
    if ($Quiet) { [Console]::Error.WriteLine($message) }
    else { [void](New-Object -ComObject WScript.Shell).Popup($message, 0, "TaleShelfSpeechFactory", 16) }
    exit 1
}
