function Get-InventoryOrigin([string]$Address) {
    $parsed = $null
    if ([Uri]::TryCreate($Address,[UriKind]::Absolute,[ref]$parsed) -and $parsed.Scheme -in 'https','http','ftp' -and $parsed.Host) {
        return $parsed.Scheme + '://' + $parsed.Authority
    }
    return ''
}

function Get-WindowsHostInventory {
    $os = Get-CimInstance Win32_OperatingSystem -Property Caption,Version,BuildNumber,OSArchitecture,LastBootUpTime,SystemDrive
    $info = @{
        hostname=[Environment]::MachineName; os=[string]$os.Caption; version=[string]$os.Version; kernel=[string]$os.BuildNumber
        arch=[string]$os.OSArchitecture; cores=[Environment]::ProcessorCount
        boot=([DateTimeOffset]$os.LastBootUpTime).ToUnixTimeMilliseconds(); ips=@(); cpu=''; ram=0
        diskName=[string]$os.SystemDrive; diskTotal=0; diskFree=0
    }
    try {
        $info.ram = [long](Get-CimInstance Win32_ComputerSystem -Property TotalPhysicalMemory).TotalPhysicalMemory
        $processor = Get-CimInstance Win32_Processor -Property Name | Select-Object -First 1
        if ($processor) { $info.cpu = ([string]$processor.Name).Trim() }
    } catch { }
    try {
        $disk = Get-CimInstance Win32_LogicalDisk -Filter ("DeviceID='{0}'" -f $os.SystemDrive)
        if ($disk) { $info.diskTotal = [long]$disk.Size; $info.diskFree = [long]$disk.FreeSpace }
    } catch { }
    try {
        $addresses = @(foreach ($adapter in (Get-CimInstance Win32_NetworkAdapterConfiguration -Filter 'IPEnabled=True' -Property IPAddress)) {
            foreach ($value in $adapter.IPAddress) {
                $ip = $null
                if ([Net.IPAddress]::TryParse($value,[ref]$ip) -and -not [Net.IPAddress]::IsLoopback($ip) -and
                    -not $ip.IsIPv6LinkLocal -and $value -notlike '169.254.*') { $ip.ToString() }
            }
        })
        $info.ips = @($addresses | Select-Object -Unique -First 30)
    } catch { }
    return $info
}

function Get-UpdateLabel($Update) {
    $labels = @(foreach ($kb in $Update.KBArticleIDs) { 'KB' + $kb })
    if ($labels.Count) { return ($labels -join ', ') }
    return [string]$Update.Identity.UpdateID
}

function Save-InstalledPackages([hashtable]$Snapshot, $Rows, [string]$State) {
    $allRows = @($Rows | Where-Object { $_ -and $_.installed })
    $Snapshot.installedPackages = @{
        rows=@($allRows | Sort-Object -Property @{Expression={if ($_.comparison -eq 'different') {0} else {1}}},name | Select-Object -First 2500)
        total=$allRows.Count
        state=$(if ($allRows.Count -gt 2500 -and $State -eq 'ok') { 'partial' } else { $State })
    }
}

function Get-WindowsUpdateInventory([hashtable]$Snapshot) {
    try {
        $manager = New-Object -ComObject Microsoft.Update.ServiceManager
        $Snapshot.repos = @(foreach ($source in $manager.Services) {
            if ($source.OffersWindowsUpdates) {
                @{kind='Windows Update';name=[string]$source.Name;status='Registered'}
            }
        })
        $policy = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate' -ErrorAction SilentlyContinue
        if ($null -ne $policy -and $policy.PSObject.Properties['WUServer'] -and $policy.WUServer) {
            $Snapshot.repos += @{kind='WSUS';name='WSUS';address=(Get-InventoryOrigin $policy.WUServer);status='Set by policy'}
        }
        $Snapshot.repoState = 'ok'
    } catch {
        $Snapshot.notes += ('Windows Update could not read update services (HRESULT {0:X8}).' -f $_.Exception.HResult)
        if (Get-Command Write-RunnerFailure -CommandType Function -ErrorAction SilentlyContinue) {
            $script:runnerStage = 'inventory-windows-update-services'
            Write-RunnerFailure $_
        }
    }
    $replacements = @{}
    try {
        $session = New-Object -ComObject Microsoft.Update.Session
        $session.ClientApplicationID = 'Patchplan inventory'
        $searcher = $session.CreateUpdateSearcher()
        $scan = $searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
        if ([int]$scan.ResultCode -notin 2,3) { throw 'Windows Update returned an incomplete search result.' }
        $Snapshot.updates = @(for ($i=0; $i -lt $scan.Updates.Count; $i++) {
            $row = $scan.Updates.Item($i)
            $identifier = Get-UpdateLabel $row
            foreach ($superseded in $row.SupersededUpdateIDs) {
                if (-not $replacements.ContainsKey($superseded)) { $replacements[$superseded] = @() }
                $replacements[$superseded] += $identifier
            }
            $categories = @(foreach ($category in $row.Categories) {
                if ($category.Type -eq 'UpdateClassification') { $category }
            })
            @{
                id=[string]$identifier; name=[string]$row.Title; source='Windows Update'
                category=(@($categories | ForEach-Object Name) -join ', ')
                security=(@($categories | Where-Object CategoryID -eq '0fa1201d-4330-4fa8-8ae9-b877473b6441').Count -gt 0)
                reboot=([int]$row.InstallationBehavior.RebootBehavior -in 1,2)
            }
        })
        $Snapshot.total = $scan.Updates.Count
        $Snapshot.updateState = if ([int]$scan.ResultCode -eq 2) { 'ok' } else { 'partial' }
        if ($Snapshot.updateState -eq 'partial') { $Snapshot.notes += 'Windows Update reported partial results.' }
    } catch {
        $Snapshot.notes += ('Windows Update could not search for updates (HRESULT {0:X8}).' -f $_.Exception.HResult)
        if (Get-Command Write-RunnerFailure -CommandType Function -ErrorAction SilentlyContinue) {
            $script:runnerStage = 'inventory-windows-update-available'
            Write-RunnerFailure $_
        }
    }
    try {
        $session = New-Object -ComObject Microsoft.Update.Session
        $searcher = $session.CreateUpdateSearcher()
        $searcher.Online = $false
        $searcher.IncludePotentiallySupersededUpdates = $true
        $scan = $searcher.Search("IsInstalled=1 and Type='Software'")
        if ([int]$scan.ResultCode -notin 2,3) { throw 'Windows Update returned no usable inventory results.' }
        $installed = @(for ($i=0; $i -lt $scan.Updates.Count; $i++) {
            $row = $scan.Updates.Item($i)
            $id = Get-UpdateLabel $row
            $replacedBy = @($replacements[[string]$row.Identity.UpdateID] | Select-Object -Unique)
            $latest = if ($replacedBy.Count -eq 1) { [string]$replacedBy[0] } else { '' }
            @{ id=$id; name=[string]$row.Title; installed=$id; latest=$latest; latestSource='Windows Update'
                comparison=$(if ($latest) {'different'} else {'unknown'}) }
        })
        Save-InstalledPackages $Snapshot $installed $(if ([int]$scan.ResultCode -eq 2) {'ok'} else {'partial'})
    } catch {
        $Snapshot.notes += ('Windows Update could not read installed updates (HRESULT {0:X8}).' -f $_.Exception.HResult)
        if (Get-Command Write-RunnerFailure -CommandType Function -ErrorAction SilentlyContinue) {
            $script:runnerStage = 'inventory-windows-update-installed'
            Write-RunnerFailure $_
        }
    }
}

function ConvertFrom-WinGetUpgradeTable([string]$Log) {
    $rows = [Collections.Generic.List[hashtable]]::new()
    $seenSeparator = $false
    $explicitlyEmpty = $false
    $hasData = $false
    $skipped = 0
    $unreadable = [Collections.Generic.List[string]]::new()
    $offsets = @()
    $header = $null
    $unknownVersions = 0
    $escape = ([char]27).ToString()
    foreach ($line in ($Log -split '[\r\n]+')) {
        $clean = [regex]::Replace($line, ($escape + '\[[0-?]*[ -/]*[@-~]'), '').Trim()
        if ($clean -match '^(?:No (?:available|applicable) upgrade found\.?|No installed package found matching input criteria\.?|Inga? (?:tillg\u00e4ngliga|till\u00e4mpliga) uppgradering(?:ar)? (?:hittades|fanns)\.?)$') {
            $explicitlyEmpty = $true
            continue
        }
        if ($clean -match '^(?<count>\d{1,8})\s+package\(s\) have version numbers that cannot be determined\.') {
            $unknownVersions = [int]$Matches.count
            continue
        }
        if (-not $seenSeparator -and $clean -match '^Name\s+Id\s+Version\s+Available(?:\s+Source)?$') {
            $header = $clean
        }
        if ($clean -match '^-{6,}$') {
            # Subsequent tables can contain packages requiring explicit targeting.
            if ($seenSeparator) { break }
            $seenSeparator = $true
            if ($header) { $offsets = @([regex]::Matches($header, '\S+') | ForEach-Object Index) }
            continue
        }
        if (-not $seenSeparator -or -not $clean) { continue }
        if ($clean -match '^\d+\s+\p{L}' -and $clean -notmatch '\s{2,}') { continue }
        if ($clean -match '^The following packages have an upgrade available' -and $hasData) { break }
        $hasData = $true
        $columns = $clean -split '(?: {2,}|\t+)'
        if ($offsets.Count -ge 4 -and $clean.Length -gt $offsets[3] -and
            $clean -notmatch '[^\x00-\x7F]') {
            $fixed = @(for ($i=0; $i -lt $offsets.Count; $i++) {
                $start = $offsets[$i]
                if ($start -ge $clean.Length) { '' ; continue }
                $end = if ($i+1 -lt $offsets.Count) { [Math]::Min($offsets[$i+1],$clean.Length) } else { $clean.Length }
                $clean.Substring($start,$end-$start).Trim()
            })
            if ($fixed[1] -match '^[A-Za-z0-9][A-Za-z0-9._-]{0,149}$' -and
                $fixed[2] -match '^\S+$' -and $fixed[3] -match '^\S+$') { $columns = $fixed }
        }
        if ($columns.Count -notin 4,5 -or $columns[1] -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,149}$' -or
            $columns[1].EndsWith('...') -or $columns[2] -match '(?:\.{3}|\u2026)$' -or $columns[3] -match '(?:\.{3}|\u2026)$') {
            $skipped++
            if ($unreadable.Count -lt 10) { $unreadable.Add($clean.Substring(0,[Math]::Min(500,$clean.Length))) }
            continue
        }
        $source = if ($columns.Count -eq 5) { $columns[4] } else { '' }
        $rows.Add(@{name=$columns[0];id=$columns[1];current=$columns[2];candidate=$columns[3];source=$source})
    }
    return @{rows=$rows.ToArray();skipped=$skipped;unreadable=$unreadable.ToArray();unknownVersions=$unknownVersions;complete=($skipped -eq 0 -and ($explicitlyEmpty -or ($seenSeparator -and $hasData)))}
}

function Read-WinGetUpgradeResult([hashtable]$Result, [hashtable]$Snapshot) {
    $exitCode = '{0:X8}' -f ([int32]$Result.code)
    if ($Result.code -ne 0 -and $exitCode -notin '8A150014','8A15002B') {
        $Snapshot.updateState = 'error'
        $Snapshot.notes += "WinGet could not list available upgrades (exit code 0x$exitCode)."
        return
    }

    $parsed = ConvertFrom-WinGetUpgradeTable $Result.log
    $Snapshot.updates = $parsed.rows
    $Snapshot.total = $parsed.rows.Count
    $knownEmpty = $exitCode -in '8A150014','8A15002B' -and -not $parsed.rows.Count -and -not $parsed.skipped
    $Snapshot.updateState = if ($parsed.complete -or $knownEmpty) { 'ok' } else { 'partial' }
    if ($parsed.skipped) {
        if (Get-Command Write-RunnerLog -CommandType Function -ErrorAction SilentlyContinue) {
            foreach ($row in $parsed.unreadable) { Write-RunnerLog 'winget-unreadable-row' @{row=$row} }
        }
        $Snapshot.notes += "WinGet skipped $($parsed.skipped) row(s) with truncated or unreadable fields."
    } elseif ($Snapshot.updateState -eq 'partial') {
        $Snapshot.notes += 'WinGet did not return a readable upgrade table.'
    }
    if ($parsed.unknownVersions) {
        $Snapshot.notes += "WinGet skipped $($parsed.unknownVersions) package(s) with an unknown installed version."
    }
}

function Get-WinGetCliInventory([hashtable]$Snapshot) {
    $winget = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $winget) {
        $Snapshot.updateState = 'unsupported'
        $Snapshot.repoState = 'unsupported'
        $Snapshot.notes += 'WinGet is unavailable to the agent account.'
        return
    }
    $sources = Invoke-WinGet @('source','list','--disable-interactivity') -FullOutput
    if ($sources.code -eq 0) {
        $Snapshot.repos = @(foreach ($line in ($sources.log -split '[\r\n]+')) {
            if ($line -match '^\s*(?<source>\S+)\s{2,}(?<address>https?://\S+)') {
                @{kind='WinGet';name=$Matches.source;address=(Get-InventoryOrigin $Matches.address);status='Configured'}
            }
        })
        $Snapshot.repoState = if ($Snapshot.repos.Count) { 'ok' } else { 'partial' }
        if (-not $Snapshot.repos.Count) { $Snapshot.notes += 'No HTTP(S) sources could be parsed from WinGet.' }
    }
    $list = Invoke-WinGet @('upgrade','--disable-interactivity') -FullOutput
    Read-WinGetUpgradeResult $list $Snapshot
    try {
        $apps = Get-WinGetInventory
        $offered = @{}
        foreach ($update in $Snapshot.updates) { $offered[$update.id] = $update }
        $rows = @(foreach ($appId in $apps.Keys) {
            $update = $offered[$appId]
            $installed = [string]$apps[$appId]
            $latest = if ($update) { [string]$update.candidate } else { '' }
            @{ id=$appId; name=$(if ($update) {$update.name} else {$appId}); installed=$installed; latest=$latest
                latestSource=$(if ($update) {$update.source} else {''})
                comparison=$(if (-not $latest -or $installed -eq 'Unknown') {'unknown'} elseif ($installed -eq $latest) {'current'} else {'different'}) }
        })
        Save-InstalledPackages $Snapshot $rows 'partial'
    } catch { $Snapshot.notes += 'WinGet could not read installed applications.' }
}

function Get-WinGetSystemInventory([hashtable]$Snapshot, [switch]$Interactive) {
    try {
        if ($Interactive) { Import-Module Microsoft.WinGet.Client -ErrorAction Stop }
        else { Import-PatchplanWinGetModule }
    }
    catch {
        $Snapshot.updateState = 'unsupported'
        $Snapshot.repoState = 'unsupported'
        $Snapshot.notes += 'Microsoft.WinGet.Client could not be loaded.'
        return
    }
    try {
        $Snapshot.repos = @(foreach ($entry in (Get-WinGetSource)) {
            $address = if ($entry.PSObject.Properties['Argument']) { Get-InventoryOrigin $entry.Argument } else { '' }
            @{kind='WinGet';name=[string]$entry.Name;address=$address;status='Configured'}
        })
        $Snapshot.repoState = 'ok'
    } catch { $Snapshot.notes += 'WinGet could not list its sources.' }
    try {
        $packages = @(Get-WinGetPackage -AcceptSourceAgreements -ErrorAction Stop)
        $Snapshot.updates = @(foreach ($pkg in ($packages | Where-Object IsUpdateAvailable)) {
            $candidate = if ($pkg.PSObject.Properties['AvailableVersions']) { $pkg.AvailableVersions | Select-Object -First 1 } else { '' }
            @{id=[string]$pkg.Id; name=[string]$pkg.Name; current=[string]$pkg.InstalledVersion; candidate=[string]$candidate; source=[string]$pkg.Source}
        })
        $installed = @(foreach ($pkg in $packages) {
            $versions = if ($pkg.PSObject.Properties['AvailableVersions']) { @($pkg.AvailableVersions | Where-Object { $_ }) } else { @() }
            # Match a singleton catalog version, or a known update offered by the module.
            $latest = if ($pkg.IsUpdateAvailable -or @($versions).Count -eq 1) { [string]($versions | Select-Object -First 1) } else { '' }
            $current = [string]$pkg.InstalledVersion
            @{id=[string]$pkg.Id;name=[string]$pkg.Name;installed=$current;latest=$latest;latestSource=[string]$pkg.Source
              comparison=$(if (-not $latest -or $current -eq 'Unknown') {'unknown'} elseif ($current -eq $latest) {'current'} else {'different'}) }
        })
        Save-InstalledPackages $Snapshot $installed 'ok'
        if (@($Snapshot.updates | Where-Object { -not $_.id -or -not $_.candidate }).Count) {
            throw 'Microsoft.WinGet.Client returned incomplete upgrade records.'
        }
        $Snapshot.total = $Snapshot.updates.Count
        $Snapshot.updateState = 'ok'
    } catch { $Snapshot.notes += 'Microsoft.WinGet.Client could not list available upgrades.' }
}

function Get-PatchplanInventory {
    $snapshot = @{system=@{};updates=@();repos=@();total=0;updateState='error';repoState='error';notes=@();packageComparison=$true;installedPackages=@{state='error';total=0;rows=@()}}
    try { $snapshot.system = Get-WindowsHostInventory }
    catch { $snapshot.notes += 'Could not read all host details using CIM.' }
    if ($settings.channel -eq 'windows-update') {
        Get-WindowsUpdateInventory $snapshot
    } elseif ($settings.PSObject.Properties['wingetSystem'] -and $settings.wingetSystem) {
        Get-WinGetSystemInventory $snapshot
    } else {
        $structured = $snapshot.Clone()
        Get-WinGetSystemInventory $structured -Interactive
        if ($structured.updateState -eq 'ok') { $snapshot = $structured }
        else { Get-WinGetCliInventory $snapshot }
    }
    $snapshot.truncated = $snapshot.total -gt 500 -or $snapshot.repos.Count -gt 100
    $snapshot.updates = @($snapshot.updates | Sort-Object -Property @{Expression={if ($_.ContainsKey('security')) { $_.security } else { $false }};Descending=$true},id | Select-Object -First 500)
    $snapshot.repos = @($snapshot.repos | Select-Object -First 100)
    return $snapshot
}
