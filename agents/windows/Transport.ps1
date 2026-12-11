function Get-PatchplanCurl {
    $system = if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) { 'Sysnative' } else { 'System32' }
    $path = Join-Path $env:SystemRoot "$system\curl.exe"
    if ([IO.File]::Exists($path)) { return $path }
}

function ConvertTo-PatchplanCurlValue([string]$Value) {
    return '"' + $Value.Replace('\','\\').Replace('"','\"').Replace([string][char]13,'\r').Replace([string][char]10,'\n') + '"'
}

function Get-PatchplanForbiddenHint([string]$Content) {
    $reply = try { ConvertFrom-Json -InputObject $Content -ErrorAction Stop } catch { $null }
    if ($reply -and $reply.PSObject.Properties['code'] -and $reply.code -is [string]) {
        switch -CaseSensitive ($reply.code) {
            'proxy_not_trusted' { return ' The immediate proxy IP is not trusted. Check proxyPeer in Patchplan container logs and set PATCHPLAN_AGENT_TRUSTED_PROXIES.' }
            'proxy_https_header_invalid' { return ' The trusted proxy must forward X-Forwarded-Proto: https.' }
            'proxy_client_ip_invalid' { return ' The trusted proxy must forward the client IP as the final X-Forwarded-For entry.' }
            'host_source_mismatch' { return ' The client IP does not match the registered host IP or DNS address. Check clientIp in Patchplan container logs.' }
            'host_address_changed' { return ' The registered host address changed. Confirm the inventory record and retry.' }
            'agent_https_required' { return ' Configure the Patchplan agent origin as an HTTPS URL.' }
        }
    }
    if ($reply -and $reply.PSObject.Properties['message'] -and $reply.message -ceq 'A trusted HTTPS gateway is required.') {
        return ' The Enterprise device gateway is not trusted. Check the HTTPS agent origin and gateway configuration.'
    }
    return ' Check the reverse proxy and Patchplan container logs for the denial reason.'
}

function Invoke-PatchplanRequest {
    param(
        [uri]$Server,
        [ValidateSet('download','enroll','poll','report')][string]$Operation,
        [hashtable]$Payload,
        [string]$Token,
        [ValidateSet('SystemDefault','Tls12','Tls13')][string]$TlsPolicy = 'SystemDefault',
        [string]$CertPath,
        [switch]$AllowHttp,
        [switch]$UseDotNet
    )

    if (-not $Server.IsAbsoluteUri -or $Server.AbsolutePath -ne '/' -or $Server.Query -or
        $Server.Fragment -or $Server.UserInfo -or
        ($Server.Scheme -ne 'https' -and -not ($Server.Scheme -eq 'http' -and $AllowHttp))) {
        throw 'Invalid Patchplan server origin.'
    }
    if ($Token -cnotmatch '^(enroll-)?[a-f0-9]{64}$') { throw 'Invalid agent credential.' }
    $uri = $Server.GetLeftPart([UriPartial]::Authority) + '/api/runner/' + $Operation
    $body = ConvertTo-Json -InputObject $Payload -Compress -Depth 6
    $certificate = $null
    if ($CertPath) {
        if ($Server.Scheme -ne 'https' -or $CertPath -notmatch '^Cert:\\(CurrentUser|LocalMachine)\\My\\[a-f0-9]{40}$') {
            throw 'Invalid certificate store path for Patchplan.'
        }
        $certificate = Get-Item -LiteralPath $CertPath
        if (-not $certificate.HasPrivateKey) { throw 'The device certificate must have an accessible private key.' }
    }

    $curl = if (-not $UseDotNet) { Get-PatchplanCurl }
    if (-not $curl) {
        $request = @{Uri=$uri; Method='Post'; ContentType='application/json; charset=utf-8'
            Body=[Text.Encoding]::UTF8.GetBytes($body); Headers=@{Authorization='Bearer '+$Token}
            TimeoutSec=30; MaximumRedirection=0; UseBasicParsing=$true}
        if ($certificate) { $request.Certificate = $certificate }
        $previousTls = [Net.ServicePointManager]::SecurityProtocol
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]$TlsPolicy
            if ($PSVersionTable.PSVersion.Major -ge 7 -and $TlsPolicy -ne 'SystemDefault') { $request.SslProtocol = $TlsPolicy }
            return (Invoke-RestMethod @request)
        } finally {
            [Net.ServicePointManager]::SecurityProtocol = $previousTls
        }
    }

    # Pass headers and JSON on stdin so credentials stay out of process arguments.
    $lines = @(
        ('url = ' + (ConvertTo-PatchplanCurlValue $uri))
        ('proto = "=' + $Server.Scheme + '"')
        ('header = "Authorization: Bearer ' + $Token + '"')
        'header = "Content-Type: application/json; charset=utf-8"'
        ('data-binary = ' + (ConvertTo-PatchplanCurlValue $body))
        'silent'
        'connect-timeout = 10'
        'max-time = 30'
        ('max-filesize = ' + $(if ($Operation -eq 'poll' -and $Payload.ContainsKey('windowsRuntimeArtifact')) { '8000000' } else { '2000000' }))
        'write-out = "\n%{http_code}"'
    )
    if ($Server.Scheme -eq 'https') {
        $version = if ($TlsPolicy -eq 'Tls13') { '1.3' } else { '1.2' }
        $lines += 'tlsv' + $version
        if ($TlsPolicy -ne 'SystemDefault') { $lines += 'tls-max = ' + $version }
    }
    if ($certificate) { $lines += 'cert = ' + (ConvertTo-PatchplanCurlValue $CertPath.Substring(6)) }

    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $curl
    $start.Arguments = '--disable --config -'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($start)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        $bytes = [Text.Encoding]::UTF8.GetBytes(($lines -join "`n") + "`n")
        try { $process.StandardInput.BaseStream.Write($bytes,0,$bytes.Length) }
        finally { $process.StandardInput.BaseStream.Dispose() }
        if (-not $process.WaitForExit(35000)) {
            $process.Kill()
            throw "Patchplan ${Operation}: curl timed out."
        }
        if ($process.ExitCode -ne 0) {
            $reason = switch ($process.ExitCode) {
                6 { 'DNS lookup failed' }
                7 { 'could not connect to the server' }
                28 { 'connection timed out' }
                35 { 'TLS handshake failed' }
                58 { 'could not use the client certificate' }
                60 { 'server certificate validation failed' }
                default { 'transport failed' }
            }
            $failure = [InvalidOperationException]::new("Patchplan ${Operation}: $reason (curl exit $($process.ExitCode)).")
            $failure.Data['patchplanCurlExit'] = $process.ExitCode
            throw $failure
        }
        $response = $output.GetAwaiter().GetResult()
        if ($response -notmatch '(?s)^(.*)\n(\d{3})$') { throw "Patchplan ${Operation}: missing HTTP status." }
        $content = $Matches[1]
        $status = [int]$Matches[2]
        if ($status -lt 200 -or $status -ge 300) {
            $hint = switch ($status) {
                401 { ' Check the token or enrollment code and the selected agent channel.' }
                403 { Get-PatchplanForbiddenHint $content }
                default { '' }
            }
            $failure = [InvalidOperationException]::new("Patchplan ${Operation}: HTTP $status.$hint")
            $failure.Data['patchplanHttpStatus'] = $status
            throw $failure
        }
        return $content | ConvertFrom-Json
    } finally { $process.Dispose() }
}
