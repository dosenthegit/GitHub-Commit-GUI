param([Parameter(Mandatory)][string]$Config, [switch]$InventoryOnly,
    [ValidateSet('claim','report','execute','boot','reboot')][string]$GoWorker, [switch]$UpgradeProbe, [switch]$InventoryJson)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$agentVersion = '2.0.130'
$script:runnerLog = $null
$script:runnerStage = 'startup'
$script:inventoryHash = ''
$script:goReady = $false
# PATCHPLAN_WINDOWS_INVENTORY

function Write-RunnerLog([string]$Event, [System.Collections.IDictionary]$Details = @{}) {
    if (-not $script:runnerLog) { return }
    try {
        $path = $script:runnerLog
        if ([IO.File]::Exists($path) -and ([IO.FileInfo]::new($path)).Length -ge 65536) {
            Move-Item -LiteralPath $path -Destination ($path + '.1') -Force
        }
        $record = [ordered]@{time=[DateTimeOffset]::UtcNow.ToString('o');event=$Event;stage=$script:runnerStage}
        foreach ($key in $Details.Keys) { $record[$key] = $Details[$key] }
        [IO.File]::AppendAllText($path, ($record | ConvertTo-Json -Compress) + [Environment]::NewLine,
            [Text.UTF8Encoding]::new($false))
    } catch { <# Logging must not interrupt an agent run. #> }
}

function Write-RunnerFailure([System.Management.Automation.ErrorRecord]$Failure) {
    try {
        $exception = $Failure.Exception
        $details = [ordered]@{line=$Failure.InvocationInfo.ScriptLineNumber;type=$exception.GetType().FullName;code=$exception.HResult}
        if ($GoWorker) { $details['workerOperation'] = $GoWorker }
        while ($exception) {
            if ($exception.Data.Contains('patchplanCurlExit')) { $details['curlExit'] = $exception.Data['patchplanCurlExit'] }
            if ($exception.Data.Contains('patchplanHttpStatus')) { $details['httpStatus'] = $exception.Data['patchplanHttpStatus'] }
            if ($exception -is [Net.WebException]) { $details['networkStatus'] = [string]$exception.Status }
            if ($exception.PSObject.Properties['Response'] -and $exception.Response -and
                $exception.Response.PSObject.Properties['StatusCode']) {
                $details['httpStatus'] = [int]$exception.Response.StatusCode
            }
            $exception = $exception.InnerException
        }
        Write-RunnerLog 'error' $details
    } catch { <# Keep the original error visible to Task Scheduler. #> }
}

function New-Result([string]$State, [string]$Message, [string]$Installed='', [bool]$Reboot=$false, [string]$PackageOutput='') {
    return @{state=$State; message=$Message; installed=$Installed; reboot=$Reboot; packageOutput=$PackageOutput}
}

function Invoke-JobApi([string]$Operation, [hashtable]$Payload) {
    $script:runnerStage = 'api-' + $Operation
    $certificate = if ($settings.PSObject.Properties['certPath']) { $settings.certPath } else { '' }
    $request = @{Server=$uri;Operation=$Operation;Payload=$Payload;Token=$settings.token
        TlsPolicy=$tls;CertPath=$certificate;AllowHttp=($allowHttp -or $uri.IsLoopback)}
    $result = Invoke-PatchplanRequest @request -UseDotNet:($GoWorker -in 'claim','report')
    Write-RunnerLog 'api-success'
    return $result
}

function Update-AgentRuntime([switch]$JournalRecovery) {
    if ($uri.Scheme -ne 'https' -or (Get-ExecutionPolicy) -notin 'RemoteSigned','Unrestricted','Bypass') { return $false }
    if ($PSCommandPath -ne (Join-Path $directory 'Runner.ps1') -or
        (Get-Item -LiteralPath $directory).Attributes -band [IO.FileAttributes]::ReparsePoint -or
        (Get-AuthenticodeSignature -LiteralPath $PSCommandPath).Status -ne 'NotSigned') { return $false }
    $reply = Invoke-JobApi 'poll' @{agentVersion=$agentVersion;checkAgentUpdate=$true;journalRecovery=[bool]$JournalRecovery}
    if (-not $reply.update) { return $false }
    $release = $reply.update
    if ($release.channel -ne $settings.channel -or [string]$release.version -notmatch '^\d{1,6}\.\d{1,6}\.\d{1,6}$' -or
        [version]$release.version -le [version]$agentVersion) { throw 'Invalid agent runtime release.' }
    $bytes = [Convert]::FromBase64String($release.files.'Runner.ps1')
    $source = [Text.Encoding]::UTF8.GetString($bytes).TrimStart([char]0xfeff)
    $tokens = $null
    $errors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseInput($source,[ref]$tokens,[ref]$errors)
    if ($errors.Count) { throw 'Agent runtime has invalid PowerShell syntax.' }
    $stage = Join-Path $directory ('Runner-candidate-' + [Guid]::NewGuid().ToString('N') + '.ps1')
    $previous = $PSCommandPath + '.rollback'
    try {
        [IO.File]::WriteAllBytes($stage,$bytes)
        $probe = Invoke-RunnerProbe $stage
        if ($probe -ne ('ready:' + $release.version)) {
            throw 'The downloaded agent failed its readiness check. The installed agent is still active.'
        }
        if ([IO.File]::Exists($previous)) { [IO.File]::Delete($previous) }
        [IO.File]::Replace($stage,$PSCommandPath,$previous)
    } finally {
        if ([IO.File]::Exists($stage)) { [IO.File]::Delete($stage) }
    }
    Write-RunnerLog 'runtime-updated' @{version=$release.version}
    return $true
}

function Remove-LocalAgent([string]$RequestId) {
    $ok = $false
    $detail = ''
    $phase = 'validate installation'
    try {
        $systemWinGet = $settings.PSObject.Properties['wingetSystem'] -and $settings.wingetSystem
        if ($settings.channel -eq 'windows-update') {
            $taskName = 'Patchplan Agent - Windows Update'
            $expected = Join-Path $env:ProgramFiles 'PatchplanAgent - Windows Update'
        } elseif ($systemWinGet) {
            $taskName = 'Patchplan Agent - WinGet System'
            $expected = Join-Path $env:ProgramFiles 'PatchplanAgent - WinGet System'
        } else {
            $taskName = 'Patchplan Agent - WinGet - ' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            $expected = Join-Path $env:LOCALAPPDATA 'PatchplanAgent'
        }
        if ($directory -ne $expected -or $Config -ne (Join-Path $expected 'runner.json') -or
            ($PSCommandPath -ne (Join-Path $expected 'Runner.ps1'))) {
            throw 'Unexpected installation path.'
        }
        if ((Get-Item -LiteralPath $expected).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The agent directory cannot be a reparse point.'
        }
        $phase = 'release the working directory'
        # Task Scheduler starts the runner in its own install directory.
        Set-Location -LiteralPath $env:SystemRoot
        [Environment]::CurrentDirectory = $env:SystemRoot

        $phase = 'unregister the scheduled task'
        $installedTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($installedTask) {
            if (-not ($installedTask.Actions.Arguments -join ' ').Contains((Join-Path $expected 'Runner.ps1'))) {
                throw 'The scheduled task does not use this Patchplan agent.'
            }
            & (Join-Path $env:SystemRoot 'System32\schtasks.exe') /Delete /TN ('\' + $taskName) /F
            if ($LASTEXITCODE -ne 0) { throw 'Could not remove the agent scheduled task.' }
        }
        $phase = 'remove agent files'
        $lock.Dispose()
        $names = 'Launch-Agent.js','Launch-Agent.js.new','Runner.ps1','Inventory.ps1','Transport.ps1','Transport.ps1.new','runner.log','runner.log.1','runner.lock','pending.json','pending.json.tmp',
            'Runner.ps1.new','Runner.ps1.previous','Runner.ps1.rollback','Inventory.ps1.new','runner.json.new','patchplan-windows-inventory.exe','patchplan-windows-inventory.exe.new','pending-go.json','go-job.lock'
        foreach ($name in $names) {
            $path = Join-Path $expected $name
            if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
        }
        Get-ChildItem -LiteralPath $expected -File | Where-Object {
            $_.Name -match '^(Runner-candidate-[a-f0-9]{32}\.ps1|Runner-probe-[a-f0-9]{32}\.exe(\.new)?|Runner\.ps1\.[a-f0-9]{32}\.failed|patchplan-windows-inventory\.exe\.[a-f0-9]{32}\.bak|pending\.json\.[a-f0-9]{32}\.bak|rejected-[a-f0-9-]{36}\.json)$'
        } | Remove-Item -Force
        # Keep the credential on disk until the other owned files have been removed.
        Remove-Item -LiteralPath $Config -Force
        $phase = 'remove the empty installation directory'
        if (-not (Get-ChildItem -LiteralPath $expected -Force | Select-Object -First 1)) {
            [IO.Directory]::Delete($expected)
        }
        $ok = $true
    } catch {
        $script:runnerStage = 'agent-removal'
        Write-RunnerLog 'removal-error' @{phase=$phase;type=$_.Exception.GetType().Name;code=$_.Exception.HResult}
        $detail = 'Local uninstall could not '+$phase+' ('+$_.Exception.GetType().Name+').'
    }
    # Keep an error log if cleanup failed. On success do not recreate the deleted log.
    if ($ok) { $script:runnerLog = $null }
    for ($attempt=0; $attempt -lt 3; $attempt++) {
        try {
            $null = Invoke-JobApi 'poll' @{removalResult=@{id=$RequestId;ok=$ok;detail=$detail}}
            return
        } catch {
            if ($attempt -eq 2) { throw }
            Start-Sleep -Seconds 2
        }
    }
}

function Save-Journal([hashtable]$Entry) {
    $script:runnerStage = 'journal-' + $Entry.phase
    $temp = $journal + '.tmp'
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Entry | ConvertTo-Json -Depth 8 -Compress))
    $stream = [IO.File]::Open($temp, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
    if ([IO.File]::Exists($journal)) {
        $backup = $journal + '.' + [Guid]::NewGuid().ToString('N') + '.bak'
        [IO.File]::Replace($temp, $journal, $backup)
        Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    } else { [IO.File]::Move($temp, $journal) }
}

function Get-BootTime {
    $boot = (Get-CimInstance Win32_OperatingSystem -Property LastBootUpTime).LastBootUpTime
    return $boot.ToUniversalTime().ToString('o')
}

function Publish-Result([hashtable]$Entry) {
    $payload = $Entry.result
    $payload.id = $Entry.id
    try {
        $null = Invoke-JobApi 'report' $payload
    } catch {
        $exception = $_.Exception
        if ($exception.PSObject.Properties['Response'] -and $exception.Response -and
            [int]$exception.Response.StatusCode -in 400,404) {
            $destination = Join-Path (Split-Path $journal) ('rejected-' + $Entry.id + '.json')
            Move-Item -LiteralPath $journal -Destination $destination -Force
            throw 'The server rejected the result. The local journal was retained.'
        }
        throw
    }
    Remove-Item -LiteralPath $journal
}

function Invoke-WindowsUpdates([string[]]$Packages, [string[]]$Excluded = @()) {
    if (@($Packages | Where-Object { $_ -notmatch '^KB\d{4,10}$' }).Count -gt 0) {
        return New-Result 'failed' 'Invalid KB number.'
    }
    $session = New-Object -ComObject Microsoft.Update.Session
    $session.ClientApplicationID = 'Patchplan'
    $searcher = $session.CreateUpdateSearcher()
    $search = $searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
    if ([int]$search.ResultCode -ne 2) {
        return New-Result 'failed' ("Windows Update search returned code {0}." -f $search.ResultCode)
    }
    $selected = [Collections.Generic.List[object]]::new()
    $matchesKb = @{}
    for ($i=0; $i -lt $search.Updates.Count; $i++) {
        $update = $search.Updates.Item($i)
        $ids = @(foreach ($number in $update.KBArticleIDs) { 'KB' + $number })
        if (@($ids | Where-Object { $_ -in $Excluded }).Count) { continue }
        if (@($Packages).Count -eq 0 -or @($ids | Where-Object { $_ -in $Packages }).Count -gt 0) {
            $selected.Add(@{update=$update; label=("$($ids -join ', ') $($update.Title)").Trim()})
            foreach ($kb in $ids) { $matchesKb[$kb] = $true }
        }
    }
    $missing = @($Packages | Where-Object { -not $matchesKb.ContainsKey($_) })
    if ($missing.Count -gt 0) {
        $existing = @{}
        $installedSearch = $searcher.Search("IsInstalled=1 and Type='Software'")
        if ([int]$installedSearch.ResultCode -eq 2) {
            for ($i=0; $i -lt $installedSearch.Updates.Count; $i++) {
                foreach ($number in $installedSearch.Updates.Item($i).KBArticleIDs) { $existing['KB' + $number] = $true }
            }
        }
        $missing = @($missing | Where-Object { -not $existing.ContainsKey($_) })
    }
    $notes = [Collections.Generic.List[string]]::new()
    if ($missing.Count -gt 0) { $notes.Add('KB missing from both offered and installed updates: ' + ($missing -join ', ')) }
    $installed = [Collections.Generic.List[string]]::new()
    $systemInfo = New-Object -ComObject Microsoft.Update.SystemInfo
    $requiresReboot = [bool]$systemInfo.RebootRequired
    $errors = 0
    foreach ($row in $selected) {
        if ($requiresReboot) { $notes.Add('A restart is required before installing more updates.'); break }
        $update = $row.update
        try {
            if ($update.InstallationBehavior.CanRequestUserInput) {
                $notes.Add('Skipped interactive update: ' + $row.label)
                continue
            }
            if (-not $update.EulaAccepted) {
                if ($settings.PSObject.Properties['acceptEulas'] -and $settings.acceptEulas -eq $true) { $update.AcceptEula() }
                else { $notes.Add('License terms require local acceptance: ' + $row.label); continue }
            }
            $collection = New-Object -ComObject Microsoft.Update.UpdateColl
            $null = $collection.Add($update)
            if (-not $update.IsDownloaded) {
                $downloader = $session.CreateUpdateDownloader()
                $downloader.Updates = $collection
                $download = $downloader.Download()
                if ([int]$download.GetUpdateResult(0).ResultCode -ne 2) {
                    throw ('Download failed, HRESULT 0x{0:X8}' -f $download.GetUpdateResult(0).HResult)
                }
            }
            $installer = $session.CreateUpdateInstaller()
            $installer.Updates = $collection
            $installer.AllowSourcePrompts = $false
            if ($installer.RebootRequiredBeforeInstallation) {
                $requiresReboot = $true
                $notes.Add('Windows Update requires a restart before it can continue.')
                break
            }
            $install = $installer.Install()
            $detail = $install.GetUpdateResult(0)
            $requiresReboot = [bool]$install.RebootRequired
            if ([int]$detail.ResultCode -ne 2) { throw ('Installation failed, HRESULT 0x{0:X8}' -f $detail.HResult) }
            $installed.Add($row.label)
        } catch {
            $errors++
            $notes.Add($row.label + ': ' + $_.Exception.Message)
        }
    }
    $state = if ($errors -and -not $installed.Count) {'failed'} elseif ($notes.Count) {'action'} elseif ($installed.Count) {'installed'} else {'noop'}
    $message = if ($notes.Count) {$notes -join "`n"} elseif ($installed.Count) {'Windows Update reported a successful installation.'} else {'None of the selected Windows updates needed installation.'}
    return New-Result $state $message ($installed -join "`n") $requiresReboot
}

function Invoke-HiddenProcess([string]$Path, [string[]]$Arguments, [int]$TimeoutMs = -1) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $Path
    $start.Arguments = ($Arguments | ForEach-Object {
        '"' + ($_ -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
    }) -join ' '
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $start.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($TimeoutMs)) {
            try { $process.Kill() } catch [InvalidOperationException] { }
            throw 'The agent subprocess timed out.'
        }
        @{code=$process.ExitCode;out=$stdout.GetAwaiter().GetResult();err=$stderr.GetAwaiter().GetResult()}
    } finally { $process.Dispose() }
}

function Get-GoExecutable {
    $name = if ($UpgradeProbe) { 'Runner-probe-' + [Guid]::NewGuid().ToString('N') + '.exe' }
        else { 'patchplan-windows-inventory.exe' }
    $binary = Join-Path $directory $name
    $stage = $binary + '.new'
    foreach ($path in @($directory,$binary,$stage)) {
        if ((Test-Path -LiteralPath $path) -and
            ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Windows agent files cannot be reparse points.'
        }
    }
    try {
        $script:goRuntimeStep = 'check-installed-binary'
        if (-not (Test-Path -LiteralPath $binary) -or
                (Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash -ne $script:inventoryHash) {
            $script:goRuntimeStep = 'download-runtime'
            if ([IO.File]::Exists($stage)) { [IO.File]::Delete($stage) }
            $artifact = Invoke-JobApi 'poll' @{windowsRuntimeArtifact=$script:inventoryHash}
            if ($artifact.sha256 -cne $script:inventoryHash) { throw 'Windows runtime manifest mismatch.' }
            $script:goRuntimeStep = 'decompress-runtime'
            $compressed = [IO.MemoryStream]::new([Convert]::FromBase64String($artifact.gzip))
            try {
                $gzip = [IO.Compression.GZipStream]::new($compressed,[IO.Compression.CompressionMode]::Decompress)
                try {
                    $file = [IO.File]::Open($stage,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write)
                    try { $gzip.CopyTo($file) } finally { $file.Dispose() }
                } finally { $gzip.Dispose() }
            } finally { $compressed.Dispose() }
            if ((Get-FileHash -LiteralPath $stage -Algorithm SHA256).Hash -ne $script:inventoryHash) {
                throw 'Invalid Windows inventory executable.'
            }
            $script:goRuntimeStep = 'install-runtime'
            if ([IO.File]::Exists($binary)) {
                $backup = $binary + '.' + [Guid]::NewGuid().ToString('N') + '.bak'
                try { [IO.File]::Replace($stage,$binary,$backup) }
                catch {
                    if (-not [IO.File]::Exists($binary) -and [IO.File]::Exists($backup)) {
                        [IO.File]::Move($backup,$binary)
                    }
                    throw
                } finally {
                    if ([IO.File]::Exists($backup) -and [IO.File]::Exists($binary)) { [IO.File]::Delete($backup) }
                }
            }
            else { [IO.File]::Move($stage,$binary) }
        }
        $script:goRuntimeStep = 'return-runtime-path'
        return $binary
    } finally {
        if ([IO.File]::Exists($stage)) { [IO.File]::Delete($stage) }
    }
}

function Invoke-RunnerProbe([string]$Path) {
    $hostPath = (Get-Process -Id $PID).Path
    $probe = Invoke-HiddenProcess $hostPath @('-NoLogo','-NoProfile','-NonInteractive','-File',$Path,'-Config',$Config,'-UpgradeProbe') 240000
    if ($probe.code -ne 0) { throw 'The Windows agent readiness check failed.' }
    $probe.out.Trim()
}

function Test-GoRuntime {
    if (-not $script:inventoryHash -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { return $false }
    $script:goRuntimeStep = 'resolve-runtime'
    $binary = Get-GoExecutable
    try {
        $script:goRuntimeStep = 'launch-runtime-check'
        $probe = Invoke-HiddenProcess $binary @('--check-runtime') 15000
        $script:goRuntimeStep = 'validate-runtime-check'
        if ($probe.code -ne 0 -or $probe.out.Trim() -ne 'patchplan-windows-go:1') {
            throw 'The Go executable failed its runtime check.'
        }
        return $true
    } finally {
        if ($UpgradeProbe -and [IO.File]::Exists($binary)) { [IO.File]::Delete($binary) }
    }
}

function Initialize-GoRuntime([string]$RunnerPath) {
    $rollback = $RunnerPath + '.rollback'
    $script:goRuntimeStep = 'runtime-initialization'
    try {
        $script:goReady = Test-GoRuntime
    } catch {
        $failure = $_.Exception.GetBaseException()
        $reason = [string]$failure.Message
        if ($reason.Length -gt 300) { $reason = $reason.Substring(0,300) }
        Write-RunnerLog 'go-runtime-failed' @{version=$agentVersion;step=$script:goRuntimeStep;type=$failure.GetType().FullName;code=$failure.HResult;reason=$reason}
        if ([IO.File]::Exists($rollback)) {
            try {
                if ([IO.File]::Exists($RunnerPath)) {
                    $failedRunner = $RunnerPath + '.' + [Guid]::NewGuid().ToString('N') + '.failed'
                    [IO.File]::Replace($rollback,$RunnerPath,$failedRunner)
                    try { [IO.File]::Delete($failedRunner) } catch { }
                }
                else { [IO.File]::Move($rollback,$RunnerPath) }
                Write-RunnerLog 'runtime-rolled-back' @{failedVersion=$agentVersion}
                return $false
            } catch {
                $rollbackFailure = $_.Exception.GetBaseException()
                $rollbackReason = [string]$rollbackFailure.Message
                if ($rollbackReason.Length -gt 300) { $rollbackReason = $rollbackReason.Substring(0,300) }
                Write-RunnerLog 'runtime-rollback-deferred' @{type=$rollbackFailure.GetType().FullName;code=$rollbackFailure.HResult;reason=$rollbackReason}
            }
        }
        # A running PowerShell script may prevent Windows from replacing its own
        # file. Keep the backup and continue through the built-in PowerShell path.
        $script:goReady = $false
    }
    return $true
}

function Invoke-CentralWindowsScan {
    $claim = Invoke-JobApi 'poll' @{trivy=@{action='claim'}}
    if (-not $claim.id) { return }
    try {
        $scan = Invoke-HiddenProcess (Get-GoExecutable) @('--evidence') 90000
        if ($scan.code -ne 0 -or -not $scan.out.Trim() -or [Text.Encoding]::UTF8.GetByteCount($scan.out) -gt 750000) { throw 'Windows registry inventory failed or exceeded the request limit.' }
        $evidence = ConvertFrom-Json -InputObject $scan.out
    } catch {
        Write-RunnerFailure $_
        $evidence = @{platform='windows';failed=$true}
    }
    $null = Invoke-JobApi 'poll' @{trivy=@{action='evidence';id=$claim.id;evidence=$evidence}}
}

function Invoke-GoJob($Offer) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = Get-GoExecutable
    # Win32 filenames cannot contain quotes. These are resolved file paths.
    $start.Arguments = '--run-job "{0}" "{1}" "{2}" "{3}"' -f (Get-Process -Id $PID).Path,$PSCommandPath,$Config,$settings.channel
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardError = $true
    $start.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stderr = $process.StandardError.ReadToEndAsync()
        $json = if ($null -eq $Offer) { 'null' } else { ConvertTo-Json -InputObject $Offer -Depth 10 -Compress }
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $process.StandardInput.BaseStream.Write($bytes,0,$bytes.Length)
        $process.StandardInput.Close()
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) {
            $diagnostic = $stderr.GetAwaiter().GetResult().Trim()
            if ($diagnostic -match 'Windows adapter operation (claim|report|execute|boot|reboot) (failed|timed out|returned invalid JSON)(: exit status -?[0-9]+)?') {
                Write-RunnerLog 'go-job-process-failed' @{exitCode=$process.ExitCode;detail=$Matches[0]}
            } else {
                Write-RunnerLog 'go-job-process-failed' @{exitCode=$process.ExitCode}
            }
            throw 'The Windows Go job process failed. Its job journal has been retained.'
        }
    } finally { $process.Dispose() }
}

function Invoke-GoWorker([string]$Operation) {
    [Console]::InputEncoding = [Text.Encoding]::UTF8
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $ProgressPreference = 'SilentlyContinue'
    $WarningPreference = 'SilentlyContinue'
    $requestJson = [Console]::In.ReadToEnd()
    $request = if ($requestJson -ne 'null') { ConvertFrom-Json -InputObject $requestJson }
    switch ($Operation) {
        'claim' { Invoke-JobApi 'poll' @{claim=@{id=$request.id;reservation=$request.reservation}} }
        'report' {
            $payload = @{}
            foreach ($property in $request.PSObject.Properties) { $payload[$property.Name] = $property.Value }
            Invoke-JobApi 'report' $payload
        }
        'boot' { Get-BootTime }
        'reboot' {
            if ($settings.channel -ne 'windows-update') { throw 'This channel cannot request a restart.' }
            & (Join-Path $env:SystemRoot 'System32\shutdown.exe') /r /t 0 | Out-Null
            $LASTEXITCODE -eq 0
        }
        'execute' {
            if ($request.action -ne $settings.channel) { throw 'Job action does not match the agent channel.' }
            if ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge [long]$request.deadline) {
                return New-Result 'action' 'The start window expired before the job could start.'
            }
            $packages = [string[]]@($request.packages | Where-Object { $_ })
            $excluded = [string[]]@($request.excluded | Where-Object { $_ })
            if ($settings.channel -eq 'windows-update') {
                Invoke-WindowsUpdates -Packages $packages -Excluded $excluded
            } elseif ($settings.PSObject.Properties['wingetSystem'] -and $settings.wingetSystem) {
                Update-SystemWinGetPackages -Packages $packages -Excluded $excluded
            } else {
                Update-WinGetPackages -Packages $packages -Excluded $excluded
            }
        }
    }
}

function Invoke-WinGet([string[]]$Arguments, [switch]$FullOutput) {
    $timeout = if ($FullOutput -or $Arguments[0] -eq 'export') { 35000 } else { -1 }
    $result = Invoke-HiddenProcess $winget.Source $Arguments $timeout
    $log = ($result.out + "`n" + $result.err).Trim()
    if (-not $FullOutput -and $log.Length -gt 5200) { $log = $log.Substring($log.Length - 5200) }
    return @{code=$result.code; log=$log}
}

function Get-WinGetInventory {
    $file = Join-Path (Split-Path $journal) ('winget-' + [Guid]::NewGuid().ToString('N') + '.json')
    try {
        $export = Invoke-WinGet @('export','--output',$file,'--include-versions','--disable-interactivity')
        if ($export.code -ne 0 -or -not (Test-Path -LiteralPath $file)) {
            throw ('WinGet could not read installed versions. ' + $export.log)
        }
        $data = Get-Content -LiteralPath $file -Encoding UTF8 -Raw | ConvertFrom-Json
        $result = @{}
        foreach ($source in $data.Sources) {
            foreach ($pkg in $source.Packages) {
                if ($pkg.PackageIdentifier -and $pkg.PSObject.Properties['Version']) { $result[$pkg.PackageIdentifier] = $pkg.Version }
            }
        }
        return $result
    } finally { Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue }
}

function Update-WinGetPackages([string[]]$Packages, [string[]]$Excluded = @()) {
    if ([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem) {
        return New-Result 'failed' 'Run WinGet CLI in a user session.'
    }
    if (@($Packages | Where-Object { $_ -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,149}$' }).Count -gt 0) {
        return New-Result 'failed' 'Invalid WinGet package ID.'
    }
    $winget = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $winget) { return New-Result 'failed' 'WinGet is unavailable to the user. Install App Installer and try winget --version.' }
    $before = Get-WinGetInventory
    $requests = if (@($Packages).Count -gt 0) { $Packages } elseif (@($Excluded | Where-Object { $_ }).Count) { @($before.Keys | Where-Object { $_ -notin $Excluded }) } else { '*' }
    $notes = [Collections.Generic.List[string]]::new()
    $packageOutput = ''
    $attempts = 0
    $failures = 0
    $success = 0
    foreach ($pkg in $requests) {
        if ($pkg -in $Excluded) { continue }
        $argsForWinGet = @('upgrade','--silent','--disable-interactivity')
        if ($pkg -eq '*') { $argsForWinGet += '--all' }
        else { $argsForWinGet += @('--id',$pkg,'--exact') }
        $attempts++
        $attempt = Invoke-WinGet $argsForWinGet
        $hex = '{0:X8}' -f ([int32]$attempt.code)
        $packageOutput += "WinGet $pkg (0x$hex)`n$($attempt.log)`n"
        if ($packageOutput.Length -gt 15000) {
            $packageOutput = "[Earlier output omitted]`n" + $packageOutput.Substring($packageOutput.Length - 14970)
        }
        if ($attempt.code -eq 0) { $success++; $notes.Add("WinGet $pkg reported success.") }
        elseif ($hex -eq '8A15002B') { $notes.Add("WinGet $pkg found no applicable upgrade.") }
        else { $failures++; $notes.Add("WinGet $pkg exited with 0x$hex.") }
    }
    try { $after = Get-WinGetInventory }
    catch {
        $notes.Add($_.Exception.Message)
        return New-Result 'action' ($notes -join "`n") -PackageOutput $packageOutput
    }
    $changes = @(foreach ($pkg in ($after.Keys | Sort-Object)) {
        if (($Packages.Count -eq 0 -or $pkg -in $Packages) -and $before[$pkg] -ne $after[$pkg]) {
            "$pkg $($before[$pkg]) -> $($after[$pkg])"
        }
    })
    $state = if ($failures -eq $attempts -and -not $changes.Count) {'failed'}
        elseif ($failures) {'action'} elseif ($changes.Count) {'installed'}
        elseif ($success) {'action'} else {'noop'}
    if ($success -and -not $changes.Count) { $notes.Add('The WinGet export could not confirm any version changes.') }
    if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') {
        return New-Result $state ($notes -join "`n") ($changes -join "`n") $true $packageOutput
    }
    return New-Result $state ($notes -join "`n") ($changes -join "`n") -PackageOutput $packageOutput
}

function Import-PatchplanWinGetModule {
    $modulesRoot = Join-Path $env:ProgramFiles 'PowerShell\Modules\Microsoft.WinGet.Client'
    $manifest = Get-ChildItem -LiteralPath $modulesRoot -Filter 'Microsoft.WinGet.Client.psd1' -Recurse -File |
        Where-Object { $_.Directory.Name -match '^\d+\.\d+\.\d+(\.\d+)?$' } |
        Sort-Object -Property { [version]$_.Directory.Name } -Descending | Select-Object -First 1
    if (-not $manifest) { throw 'Microsoft.WinGet.Client is missing from the machine-wide module directory.' }
    Import-Module -Name $manifest.FullName -Global -ErrorAction Stop
}

function Update-SystemWinGetPackages([string[]]$Packages, [string[]]$Excluded = @()) {
    if (-not [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem -or
        -not $settings.PSObject.Properties['acceptWinget'] -or $settings.acceptWinget -ne $true) {
        return New-Result 'failed' 'SYSTEM and locally accepted WinGet agreements are required.'
    }
    if (@($Packages | Where-Object { $_ -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,149}$' }).Count -gt 0) {
        return New-Result 'failed' 'Invalid WinGet package ID.'
    }
    Import-PatchplanWinGetModule
    $before = @(Get-WinGetPackage -AcceptSourceAgreements)
    $candidates = @($before | Where-Object { $_.IsUpdateAvailable -and $_.Id -notin $Excluded -and (@($Packages).Count -eq 0 -or $_.Id -in $Packages) })
    $notes = [Collections.Generic.List[string]]::new()
    $changed = [Collections.Generic.List[string]]::new()
    foreach ($pkg in $Packages) {
        if (-not @($before | Where-Object { $_.Id -eq $pkg }).Count) { $notes.Add("Package $pkg was not found among installed system applications.") }
    }
    $needsReboot = $false
    $failures = 0
    foreach ($pkg in $candidates) {
        try {
            $update = Update-WinGetPackage -PSCatalogPackage $pkg -Mode Silent -Scope System -AcceptPackageAgreements -Confirm:$false
            if ($null -ne $update -and $update.PSObject.Properties['RebootRequired'] -and $update.RebootRequired) { $needsReboot = $true }
            if ($null -ne $update -and $update.PSObject.Properties['Status'] -and [string]$update.Status -ne 'Ok') {
                $notes.Add("$($pkg.Id) returned status $($update.Status).")
            }
            $after = @(Get-WinGetPackage -Id $pkg.Id -MatchOption EqualsCaseInsensitive -AcceptSourceAgreements |
                Where-Object { $_.Source -eq $pkg.Source })
            if ($after.Count -eq 1 -and $after[0].InstalledVersion -and $after[0].InstalledVersion -ne $pkg.InstalledVersion) {
                $changed.Add("$($pkg.Id) $($pkg.InstalledVersion) -> $($after[0].InstalledVersion)")
            } else { $notes.Add("Could not confirm a version change for $($pkg.Id).") }
        } catch { $failures++; $notes.Add("$($pkg.Id): " + $_.Exception.Message) }
    }
    $state = if ($failures -and -not $changed.Count) {'failed'} elseif ($notes.Count) {'action'} elseif ($changed.Count) {'installed'} else {'noop'}
    $message = if ($notes.Count) {$notes -join "`n"} elseif ($changed.Count) {'WinGet reported version changes for system-installed applications.'} else {'No applicable system-wide upgrades were found.'}
    return New-Result $state $message ($changed -join "`n") $needsReboot
}

$Config = [IO.Path]::GetFullPath($Config)
$directory = Split-Path -Parent $Config
if (-not $InventoryOnly -and -not $UpgradeProbe) { $script:runnerLog = Join-Path $directory 'runner.log' }
try {
    $settings = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json
    $tls = if ($settings.PSObject.Properties['tlsPolicy']) { [string]$settings.tlsPolicy } else { 'SystemDefault' }
    if ($tls -notin 'Tls12','Tls13','SystemDefault') { throw 'Invalid agent TLS policy.' }
    $uri = [Uri]$settings.url
    $allowHttp = $settings.PSObject.Properties['allowHttp'] -and
        ($settings.allowHttp -is [bool]) -and $settings.allowHttp
    if ((($uri.Scheme -ne 'https') -and -not ($uri.Scheme -eq 'http' -and ($uri.IsLoopback -or $allowHttp))) -or
        $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment -or $uri.UserInfo) { throw 'Enter an HTTPS origin without a path. LAN HTTP requires explicit test mode.' }
    if ($settings.token -cnotmatch '^[a-f0-9]{64}$') { throw 'Invalid agent token.' }
    if ($settings.channel -notin 'windows-update','winget') { throw 'Invalid agent channel.' }
    . (Join-Path $PSScriptRoot 'Transport.ps1')
    $journal = Join-Path $directory 'pending.json'
    if ($UpgradeProbe) {
        $null = Test-GoRuntime
        $probe = Invoke-HiddenProcess (Get-Process -Id $PID).Path @('-NoLogo','-NoProfile','-NonInteractive',
            '-File',$PSCommandPath,'-Config',$Config,'-InventoryOnly','-InventoryJson') 120000
        # The candidate must start its inventory subprocess and return a structured snapshot.
        if ($probe.code -ne 0 -or -not $probe.out.Trim()) { throw 'Candidate inventory process failed.' }
        $snapshot = ConvertFrom-Json -InputObject $probe.out
        if (-not $snapshot -or -not $snapshot.PSObject.Properties['updateState'] -or $snapshot.updateState -cne 'ok') {
            throw 'Candidate inventory did not complete successfully.'
        }
        $ready = Invoke-JobApi 'poll' @{windowsRuntimeProbe=$true}
        if (-not $ready.PSObject.Properties['ok'] -or $ready.ok -ne $true) {
            throw 'The server did not confirm the Windows runtime probe.'
        }
        Write-Output ('ready:' + $agentVersion)
        return
    }
    if ($GoWorker) {
        $result = Invoke-GoWorker $GoWorker
        ConvertTo-Json -InputObject $result -Depth 10 -Compress
        return
    }
    if ($InventoryOnly) {
        . (Join-Path $PSScriptRoot 'Inventory.ps1')
        if ($InventoryJson) {
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $snapshot = Get-PatchplanInventory
            ConvertTo-Json -InputObject $snapshot -Depth 15 -Compress
        } else {
            Get-PatchplanInventory
        }
        return
    }
} catch {
    Write-RunnerFailure $_
    throw
}
$lockPath = Join-Path $directory 'runner.lock'
try { $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
catch [IO.IOException] {
    if (($_.Exception.HResult -band 0xffff) -in 32,33) { Write-RunnerLog 'lock-busy'; exit 0 }
    Write-RunnerFailure $_
    throw
} catch {
    Write-RunnerFailure $_
    throw
}
try {
    $transport = if (Get-PatchplanCurl) { 'curl' } else { 'dotnet' }
    Write-RunnerLog 'started' @{transport=$transport;system=[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem;tls=$tls;channel=$settings.channel}
    $raw = $null
    $journalIssue = ''
    $goJournal = Join-Path $directory 'pending-go.json'
    if (Test-Path -LiteralPath $journal) {
        try {
            $raw = Get-Content -LiteralPath $journal -Encoding UTF8 -Raw | ConvertFrom-Json
            if (-not $raw -or $raw.phase -cnotin 'claiming','executing','reboot','result' -or
                [string]$raw.id -cnotmatch '^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$') {
                throw 'Invalid Windows job journal.'
            }
            if (($raw.phase -eq 'claiming' -and -not $raw.job) -or
                ($raw.phase -eq 'result' -and -not $raw.result) -or
                ($raw.phase -eq 'reboot' -and (-not $raw.boot -or [long]$raw.started -le 0))) {
                throw 'Incomplete Windows job journal.'
            }
        } catch {
            $journalIssue = 'unreadable'
            Write-RunnerFailure $_
        }
        if (Test-Path -LiteralPath $goJournal) { $journalIssue = 'conflict' }
    }
    if ($journalIssue) {
        Write-RunnerLog 'job-journal-blocked' @{reason=$journalIssue}
        $null = Invoke-JobApi 'poll' @{agentVersion=$agentVersion;windowsJournalBlocked=$journalIssue}
        return
    }
    if (Test-Path -LiteralPath $goJournal) {
        try { Invoke-GoJob $null }
        catch {
            Write-RunnerFailure $_
            if (Update-AgentRuntime -JournalRecovery) { return }
            throw
        }
        return
    }
    if ($raw -and $raw.phase -ne 'claiming') {
        Write-RunnerLog 'recovering' @{phase=$raw.phase}
        $entry = @{id=$raw.id;phase=$raw.phase}
        if ($raw.phase -eq 'reboot') {
            if ((Get-BootTime) -ne $raw.boot) { $entry.result = New-Result 'verified' ('A new boot time was observed: ' + (Get-BootTime)) }
            elseif ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$raw.started -lt 600) { return }
            else { $entry.result = New-Result 'unknown' 'No new boot time was observed within ten minutes. Verify the restart before releasing the host.' }
        } elseif ($raw.phase -eq 'executing') {
            $entry.result = New-Result 'unknown' 'The run was interrupted. Check update status manually before releasing the host.'
        } else {
            $entry.result = New-Result $raw.result.state $raw.result.message $raw.result.installed $raw.result.reboot
            if ($raw.result.PSObject.Properties['packageOutput']) {
                $entry.result.packageOutput = $raw.result.packageOutput
            }
        }
        $entry.phase = 'result'
        Save-Journal $entry
        Publish-Result $entry
        return
    }

    if ($raw) {
        $job = $raw.job
    } else {
        if (-not (Initialize-GoRuntime $PSCommandPath)) { return }
        $windowsEvidence = $settings.channel -eq 'windows-update' -and $script:goReady
        $reply = Invoke-JobApi 'poll' @{agentVersion=$agentVersion;trivyEvidence=$windowsEvidence;inventoryAttemptProtocol=$true;packageExceptions=$true;wantInstalledPackages=$true;reserveJob=$true;supportsRemoval=$true}
        $rollback = $PSCommandPath + '.rollback'
        if ($script:goReady -and [IO.File]::Exists($rollback)) { [IO.File]::Delete($rollback) }
        if ($reply.PSObject.Properties['agentUpdateAvailable'] -and $reply.agentUpdateAvailable) {
            try { if (Update-AgentRuntime) { return } } catch { Write-RunnerFailure $_ }
        }
        if ($null -eq $reply.job -and -not $reply.PSObject.Properties['removal'] -and $reply.PSObject.Properties['inventoryDue'] -and $reply.inventoryDue) {
            $attempt = if ($reply.PSObject.Properties['inventoryAttempt']) { $reply.inventoryAttempt } else { $null }
            if ($attempt) {
                $start = Invoke-JobApi 'poll' @{inventoryStart=$attempt}
                if (-not $start.inventoryStartAccepted) { return }
            }
            $scanFailure = $null
            try {
                $executable = (Get-Process -Id $PID).Path
                $scan = Invoke-HiddenProcess $executable @('-NoLogo','-NoProfile','-NonInteractive',
                    '-File',$PSCommandPath,'-Config',$Config,'-InventoryOnly','-InventoryJson') 120000
                if ($scan.code -ne 0 -or -not $scan.out.Trim()) {
                    Write-RunnerLog 'inventory-process-failed' @{exitCode=$scan.code;stdoutLength=$scan.out.Length;stderrLength=$scan.err.Length}
                    throw ('The Windows inventory process returned no usable results (exit code {0}).' -f $scan.code)
                }
                $snapshot = ConvertFrom-Json -InputObject $scan.out
            } catch {
                $scanFailure = [string]$_.Exception.Message
                if (-not $scanFailure) { $scanFailure = 'The inventory scan failed or timed out.' }
                if ($scanFailure.Length -gt 900) { $scanFailure = $scanFailure.Substring(0,900) }
                Write-RunnerLog 'inventory-failed' @{message=$scanFailure}
            }
            $inventoryPayload = @{packageExceptions=$true;wantInstalledPackages=$true;reserveJob=$true;supportsRemoval=$true;trivyEvidence=$windowsEvidence}
            if ($attempt) { $inventoryPayload.inventoryAttempt = $attempt }
            if ($scanFailure) { $inventoryPayload.inventoryFailure = $scanFailure }
            else { $inventoryPayload.inventory = $snapshot }
            $reply = Invoke-JobApi 'poll' $inventoryPayload
            if (-not $reply.PSObject.Properties['inventorySuperseded'] -and $null -eq $scanFailure -and $reply.PSObject.Properties['inventoryAccepted'] -and $reply.inventoryAccepted -eq $false) {
                Write-Warning 'Patchplan rejected the inventory report.'
            }
        }
        if ($reply.PSObject.Properties['removal'] -and $reply.removal) {
            if ([string]$reply.removal.id -cnotmatch '^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$') { throw 'Invalid host removal identifier.' }
            Remove-LocalAgent $reply.removal.id
            return
        }
        if ($windowsEvidence -and $reply.PSObject.Properties['trivyDue'] -and $reply.trivyDue) {
            Invoke-CentralWindowsScan
            return
        }
        $job = $reply.job
        if ($null -eq $job) { return }
    }
    if (-not $raw -and $script:goReady -and
            $job.PSObject.Properties['reservation']) {
        Invoke-GoJob $job
        return
    }
    if ([string]$job.id -cnotmatch '^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$') { throw 'Invalid job identifier.' }
    if ($job.PSObject.Properties['reservation']) {
        if (-not $raw) { Save-Journal @{id=$job.id;phase='claiming';job=$job} }
        $reply = Invoke-JobApi 'poll' @{claim=@{id=$job.id;reservation=$job.reservation}}
        if (-not $reply.PSObject.Properties['accepted'] -or $reply.accepted -isnot [bool]) {
            throw 'The server did not confirm the job reservation.'
        }
        if (-not $reply.accepted) {
            Remove-Item -LiteralPath $journal
            return
        }
    } elseif ($raw) { throw 'The job journal does not contain its reservation.' }
    $entry = @{id=$job.id;phase='executing'}
    Save-Journal $entry
    try {
        if ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge [long]$job.deadline) {
            $entry.result = New-Result 'action' 'The start window expired before the job could start.'
        } elseif ($job.action -eq 'reboot' -and $settings.channel -eq 'windows-update') {
            $entry.phase = 'reboot'
            $entry.boot = Get-BootTime
            $entry.started = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
            Save-Journal $entry
            $script:runnerStage = 'request-restart'
            Write-RunnerLog 'restart-requested'
            & "$env:SystemRoot\System32\shutdown.exe" /r /t 0
            Write-RunnerLog 'restart-command-result' @{exitCode=$LASTEXITCODE}
            if ($LASTEXITCODE -eq 0) { return }
            $entry.result = New-Result 'failed' ('shutdown.exe returned code ' + $LASTEXITCODE)
        } elseif ($job.action -eq 'windows-update' -and $settings.channel -eq 'windows-update') {
            $entry.result = Invoke-WindowsUpdates -Packages ([string[]]@($job.packages)) -Excluded $(if ($job.PSObject.Properties['excluded']) { $job.excluded })
        } elseif ($job.action -eq 'winget' -and $settings.channel -eq 'winget') {
            if ($settings.PSObject.Properties['wingetSystem'] -and $settings.wingetSystem) {
                $entry.result = Update-SystemWinGetPackages -Packages ([string[]]@($job.packages)) -Excluded $(if ($job.PSObject.Properties['excluded']) { $job.excluded })
            } else {
                $entry.result = Update-WinGetPackages -Packages ([string[]]@($job.packages)) -Excluded $(if ($job.PSObject.Properties['excluded']) { $job.excluded })
            }
        } else { $entry.result = New-Result 'failed' 'This agent channel does not support the action.' }
    } catch {
        Write-RunnerFailure $_
        $entry.result = New-Result 'failed' $_.Exception.Message
    }
    $entry.phase = 'result'
    Save-Journal $entry
    Publish-Result $entry
} catch {
    Write-RunnerFailure $_
    throw
} finally { $lock.Dispose() }
