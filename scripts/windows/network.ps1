function Get-FactoryNetwork([switch]$Https) {
    $root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $python=Join-Path $root '.runtime\api\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run .\scripts\windows\setup.ps1 first.' }
    $options=@()
    if ($Https) { $options+='--https' }
    $json=& $python -I -S -B -X utf8 (Join-Path $root 'src\taleshelf_factory\config.py') @options
    if ($LASTEXITCODE -ne 0 -or -not $json) { throw 'Check the network settings in .env.' }
    return ($json | ConvertFrom-Json)
}
