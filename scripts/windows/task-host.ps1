# Supported absolute paths for background processes and Task Scheduler actions.
# Never search the working directory or PATH for a task executable.
function Get-FactoryTaskHosts {
    $core = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'PowerShell\7\pwsh.exe'
    if (Test-Path -LiteralPath $core -PathType Leaf) { $core }
    Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
}
