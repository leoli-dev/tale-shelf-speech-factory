# Keep credentials in the current user's private directory or accept an injected key.
function Get-FactoryApiKey([string]$Root, [switch]$Create) {
    if ($env:FACTORY_TOKEN) { return $env:FACTORY_TOKEN }
    $private = Join-Path $Root "data\.secrets"
    $path = Join-Path $private "service.key"
    if ($Create) {
        [void][IO.Directory]::CreateDirectory($private)
        if ((Get-Item -LiteralPath $private -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "The key directory cannot be a link."
        }
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $sid, "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow"))
        if ($PSVersionTable.PSEdition -eq "Core") {
            [IO.FileSystemAclExtensions]::SetAccessControl([IO.DirectoryInfo]::new($private), $acl)
        } else {
            [IO.Directory]::SetAccessControl($private, $acl)
        }
        if (-not (Test-Path -LiteralPath $path)) {
            $bytes = New-Object byte[] 32
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
            $out = [IO.File]::Open($path, "CreateNew", "Write", "None")
            try {
                $text = [Text.Encoding]::ASCII.GetBytes([Convert]::ToBase64String($bytes))
                $out.Write($text, 0, $text.Length)
            } finally { $out.Dispose() }
            Write-Host "Created the local service key in data\.secrets\service.key"
        }
    }
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Start the server in this checkout first, or set FACTORY_TOKEN."
    }
    return [IO.File]::ReadAllText($path, [Text.Encoding]::ASCII).Trim()
}
