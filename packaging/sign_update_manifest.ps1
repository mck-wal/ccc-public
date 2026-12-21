# Sign the exact manifest bytes after verifying the canonical local ZIP.
# The private key is used in its existing Windows certificate store, never exported.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Manifest,
    [Parameter(Mandatory=$true)][string]$Package,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{40}$')][string]$CertificateThumbprint,
    [ValidatePattern('^[89a-f][a-f0-9]{767}$')][string]$ExpectedPublicModulus
)
$ErrorActionPreference = 'Stop'
$manifestFile = Get-Item -LiteralPath $Manifest
$packageFile = Get-Item -LiteralPath $Package
if ($manifestFile.PSIsContainer -or $manifestFile.Length -lt 1 -or $manifestFile.Length -gt 8192) {
    throw 'The manifest must be a regular 1-8192-byte JSON file.'
}
$bytes = [System.IO.File]::ReadAllBytes($manifestFile.FullName)
$utf8 = New-Object System.Text.UTF8Encoding($false, $true)
$value = ConvertFrom-Json -InputObject ($utf8.GetString($bytes))
if ($value.schema -ne 1 -or $value.channel -cne 'stable' -or $value.platform -cne 'windows-x64' -or
    -not ($value.tag -cmatch '^v(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})$') -or
    $value.asset_name -cne ("CCC-" + $value.tag.Substring(1) + "-Windows-x64.zip") -or
    $packageFile.PSIsContainer -or $packageFile.Name -cne $value.asset_name -or
    $packageFile.Length -lt 1 -or $packageFile.Length -ne $value.asset_size -or
    $packageFile.Length -gt 512MB -or
    -not ($value.sha256 -cmatch '^[a-f0-9]{64}$') -or
    (Get-FileHash -LiteralPath $packageFile.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -cne $value.sha256) {
    throw 'The stable manifest does not match the canonical local portable ZIP.'
}
$cert = Get-Item -LiteralPath ("Cert:\CurrentUser\My\" + $CertificateThumbprint)
if (-not $cert.HasPrivateKey) { throw 'The selected certificate has no accessible private key.' }
$private = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
$public = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($cert)
try {
    if ($null -eq $public -or $null -eq $private -or $public.KeySize -ne 3072) {
        throw 'The selected certificate must carry an RSA-3072 key.'
    }
    $parameters = $public.ExportParameters($false)
    if ([Convert]::ToBase64String($parameters.Exponent) -cne 'AQAB') {
        throw 'The selected certificate must use public exponent 65537.'
    }
    $modulus = [BitConverter]::ToString($parameters.Modulus).Replace('-', '').ToLowerInvariant()
    if ($ExpectedPublicModulus -and $modulus -cne $ExpectedPublicModulus) {
        throw 'The selected certificate does not match the pinned publisher key.'
    }
    $signature = $private.SignData($bytes, [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    if (-not $public.VerifyData($bytes, $signature, [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)) {
        throw 'Signature self-verification failed.'
    }
    [System.IO.File]::WriteAllText(($manifestFile.FullName + '.sig'),
        ([Convert]::ToBase64String($signature) + "`n"), [System.Text.Encoding]::ASCII)
} finally {
    if ($null -ne $private) { $private.Dispose() }
    if ($null -ne $public) { $public.Dispose() }
}
