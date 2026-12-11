param([Parameter(Mandatory)][string]$Executable)

$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $root
try {
    $adapter = Join-Path $root 'Adapter.ps1'
    $config = Join-Path $root 'runner.json'
    Set-Content -LiteralPath $adapter -Encoding UTF8 -Value @'
param($Config,$GoWorker)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Content -LiteralPath "$Config.events" -Value $GoWorker -Encoding UTF8
switch ($GoWorker) {
    'claim' {
        if ($request.reservation -cne '0123456789abcdef0123456789abcdef') { exit 3 }
        '{"accepted":true}'
    }
    'execute' { '{"state":"installed","message":"Installed"}' }
    'report' {
        if ($request.state -cne 'installed') { exit 4 }
        if (-not (Test-Path -LiteralPath "$Config.reconnect")) {
            New-Item -ItemType File -Path "$Config.reconnect" | Out-Null
            exit 5
        }
        '{"ok":true}'
    }
}
'@
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $offer = @{
        id='12345678-1234-1234-1234-123456789012'
        reservation='0123456789abcdef0123456789abcdef'
        action='windows-update'
        deadline=[DateTimeOffset]::UtcNow.AddMinutes(2).ToUnixTimeMilliseconds()
    } | ConvertTo-Json -Compress
    $offer | & $Executable --run-job $powershell $adapter $config windows-update
    if ($LASTEXITCODE -eq 0 -or -not (Test-Path -LiteralPath (Join-Path $root 'pending-go.json'))) {
        throw 'A report failure must retain the Go journal.'
    }
    'null' | & $Executable --run-job $powershell $adapter $config windows-update
    if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath (Join-Path $root 'pending-go.json'))) {
        throw 'The journal must be cleared after reporting succeeds.'
    }
    if (((Get-Content -LiteralPath "$config.events") -join ',') -ne 'claim,execute,report,report') {
        throw 'Unexpected Windows adapter operation sequence.'
    }
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
}
