#Requires -Version 5.1
[CmdletBinding()]
param([ipaddress]$BindAddress,
      [ipaddress[]]$ClientAddress)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runtime=Join-Path $root '.runtime'
$uv=Join-Path $runtime 'bin\uv.exe'
$api=Join-Path $runtime 'api\Scripts\python.exe'
$dest=Join-Path $runtime 'https'
$python=Join-Path $dest 'Scripts\python.exe'
$parent=Join-Path $root 'data\.secrets'
$private=Join-Path $parent 'https'
if (-not (Test-Path -LiteralPath $api -PathType Leaf) -or -not (Test-Path -LiteralPath $parent -PathType Container)) {
    throw 'Run setup and start the authenticated local service first.'
}
if ((Get-Item -LiteralPath $parent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'Invalid secrets directory.'}
if (Test-Path -LiteralPath $private) {
    if ((Get-Item -LiteralPath $private -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'Invalid TLS directory.'}
} else { [void][IO.Directory]::CreateDirectory($private) }
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=[Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
Set-Acl -LiteralPath $private -AclObject $acl
. (Join-Path $PSScriptRoot 'network.ps1')
$envFile=Join-Path $root '.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    if (-not $BindAddress -and -not $ClientAddress) {
        $legacy=Join-Path $private 'config.json'
        if (-not (Test-Path -LiteralPath $legacy)) {throw 'Copy .env.example to .env and set the HTTPS fields.'}
        $old=Get-Content -LiteralPath $legacy -Raw | ConvertFrom-Json
        $BindAddress=[ipaddress]$old.bind
        $ClientAddress=[ipaddress[]]@($old.client)
    }
    if (-not $BindAddress -or -not $ClientAddress){throw 'Both addresses are required.'}
    $lines=@('TSF_API_PORT=8786','TSF_HTTPS_PORT=8787',"TSF_HTTPS_BIND=$BindAddress","TSF_ALLOWED_IPS=$($ClientAddress -join ',')")
    New-Item -Path $envFile -ItemType File -Value ($lines -join [Environment]::NewLine) -ErrorAction Stop |Out-Null
}
$config=Get-FactoryNetwork -Https
if ($BindAddress -and $BindAddress.ToString() -ne $config.bind) {throw 'BindAddress conflicts with .env'}
if ($ClientAddress -and (Compare-Object @($config.client) @($ClientAddress | ForEach-Object {$_.ToString()}))) {throw 'ClientAddress conflicts with .env'}
$cache=Join-Path $runtime 'cache'
if (-not (Test-Path -LiteralPath $python)) {
    & $uv venv --no-config --cache-dir $cache --no-python-downloads --python $api $dest
    if($LASTEXITCODE){throw 'HTTPS environment creation failed.'}
}
& $uv pip install --no-config --cache-dir $cache --python $python --only-binary :all: --require-hashes -r (Join-Path $root 'setup\https.txt')
if($LASTEXITCODE){throw 'HTTPS dependencies failed.'}
& $python -E -s -B (Join-Path $root "src") certificates
if($LASTEXITCODE){throw 'Certificate setup failed.'}
