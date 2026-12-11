#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('windows-update','winget')][string]$Channel,
    [uri]$Server,
    [string]$CertificateThumbprint,
    [SecureString]$EnrollmentSecret,
    [switch]$Update,
    [ValidateSet('Tls12','Tls13','SystemDefault')][string]$TlsPolicy = 'SystemDefault',
    [switch]$AcceptWindowsUpdateEulas,
    [switch]$AcceptWinGetAgreements,
    [switch]$WinGetSystem,
    [switch]$UseSystemExecutionPolicy
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# PATCHPLAN_DEFAULTS
. (Join-Path $PSScriptRoot 'Transport.ps1') # PATCHPLAN_TRANSPORT

if (-not $Channel) { throw 'Select windows-update or winget using -Channel.' }

$storedSettings = $null
$requestCertPath = ''
if ($Update) {
    $settingsDirectory = if ($Channel -eq 'windows-update') {
        Join-Path $env:ProgramFiles 'PatchplanAgent - Windows Update'
    } elseif ($WinGetSystem) {
        Join-Path $env:ProgramFiles 'PatchplanAgent - WinGet System'
    } else {
        Join-Path $env:LOCALAPPDATA 'PatchplanAgent'
    }
    $settingsPath = Join-Path $settingsDirectory 'runner.json'
    if (-not (Test-Path -LiteralPath $settingsPath)) {
        throw 'The existing agent configuration was not found. Use the normal installation flow instead.'
    }
    $storedSettings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($storedSettings.channel -cne $Channel -or $storedSettings.token -cnotmatch '^[a-f0-9]{64}$') {
        throw 'The existing agent configuration does not match the selected channel.'
    }
    if ($Channel -eq 'winget' -and [bool]($storedSettings.PSObject.Properties['wingetSystem'] -and $storedSettings.wingetSystem) -ne [bool]$WinGetSystem) {
        throw 'Select the same WinGet execution mode as the installed agent.'
    }
    if (-not $PSBoundParameters.ContainsKey('Server')) { $Server = [uri]$storedSettings.url }
    if ($storedSettings.PSObject.Properties['certPath'] -and $storedSettings.certPath) {
        $requestCertPath = [string]$storedSettings.certPath
    }
}

if (-not $Server -or -not $Server.IsAbsoluteUri -or $Server.Scheme -ne 'https' -or
    $Server.AbsolutePath -ne '/' -or $Server.Query -or $Server.Fragment -or $Server.UserInfo) {
    throw 'Enter the HTTPS Patchplan origin without a path.'
}
if ($Channel -eq 'windows-update' -or $WinGetSystem) {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this bootstrap from an elevated PowerShell session.'
    }
}

if ($Update) {
    $token = [string]$storedSettings.token
} else {
    $secret = if ($EnrollmentSecret) { $EnrollmentSecret } else { Read-Host 'Enrollment code or Home agent token' -AsSecureString }
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
    try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

if ($token -cnotmatch '^(enroll-)?[a-f0-9]{64}$') { throw 'Invalid agent credential.' }
$certPath = ''
if ($token.StartsWith('enroll-') -and -not $CertificateThumbprint) {
    $CertificateThumbprint = Read-Host 'Device certificate store thumbprint'
}
if ($CertificateThumbprint) {
    $thumbprint = $CertificateThumbprint -replace '\s',''
    if ($thumbprint -notmatch '^[a-f0-9A-F]{40}$') { throw 'Invalid certificate store thumbprint.' }
    $store = if ($Channel -eq 'windows-update' -or $WinGetSystem) { 'LocalMachine' } else { 'CurrentUser' }
    $certPath = "Cert:\$store\My\$thumbprint"
    $requestCertPath = $certPath
}
try {
    $bundle = Invoke-PatchplanRequest -Server $Server -Operation download -Payload @{channel=$Channel} `
        -Token $token -TlsPolicy $(if ($Update -and $storedSettings.PSObject.Properties['tlsPolicy'] -and $storedSettings.tlsPolicy) { [string]$storedSettings.tlsPolicy } else { $TlsPolicy }) -CertPath $requestCertPath
} finally { Remove-Variable token }

if ($bundle.channel -cne $Channel) { throw 'Patchplan returned an unexpected agent channel.' }
$stage = Join-Path $env:LOCALAPPDATA ('PatchplanBootstrap-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -Path $stage -ItemType Directory
try {
    foreach ($name in 'Install-Runner.ps1','Inventory.ps1','Runner.ps1','Transport.ps1') {
        $contents = [Convert]::FromBase64String($bundle.files.$name)
        [IO.File]::WriteAllBytes((Join-Path $stage $name),$contents)
    }
    if ($Update) {
        $arguments = @{Channel=$Channel;Update=$true}
        if ($WinGetSystem) { $arguments.WinGetSystem = $true }
    } else {
        $arguments = @{}
        foreach ($entry in $PSBoundParameters.GetEnumerator()) { $arguments[$entry.Key] = $entry.Value }
        $arguments.Channel = $Channel
        $arguments.Server = $Server
        $arguments.EnrollmentSecret = $secret
        if ($CertificateThumbprint) { $arguments.CertificateThumbprint = $CertificateThumbprint }
    }
    & (Join-Path $stage 'Install-Runner.ps1') @arguments
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
