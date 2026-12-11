$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$root = Split-Path -Parent $PSScriptRoot
$windows = Join-Path $root 'agents\windows'
foreach ($name in 'Get-PatchplanAgent.ps1','Install-Runner.ps1','Transport.ps1') {
    $fileTokens = $null
    $fileErrors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $windows $name),
        [ref]$fileTokens,[ref]$fileErrors)
    if ($fileErrors.Count) { throw ($fileErrors | Out-String) }
}
. (Join-Path $windows 'Transport.ps1')
$encoded = ConvertTo-PatchplanCurlValue '{"message":"a\b"}'
if ($encoded -cne '"{\"message\":\"a\\b\"}"') { throw 'Windows curl config escaping failed.' }

if ((Get-PatchplanForbiddenHint '{"code":"proxy_not_trusted"}') -notmatch 'proxyPeer') { throw 'Trusted proxy diagnostic missing.' }
if ((Get-PatchplanForbiddenHint '{"code":"host_source_mismatch"}') -notmatch 'clientIp') { throw 'Host source diagnostic missing.' }
if ((Get-PatchplanForbiddenHint '<html>arbitrary proxy response</html>') -match 'arbitrary') { throw 'Raw proxy response leaked into diagnostic.' }

$runnerPath = Join-Path $root 'agents\windows\Runner.ps1'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($runnerPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$save = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Save-Journal'
}, $false)
if (-not $save) { throw 'Save-Journal was not found.' }
. ([scriptblock]::Create($save.Extent.Text))
foreach ($name in 'Write-RunnerLog','Write-RunnerFailure') {
    $decl = $ast.Find({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $false)
    if (-not $decl) { throw "Missing $name." }
    . ([scriptblock]::Create($decl.Extent.Text))
}

$directory = Join-Path ([IO.Path]::GetTempPath()) ('patchplan-test-' + [guid]::NewGuid().ToString())
$null = New-Item -ItemType Directory -Path $directory
try {
    $journal = Join-Path $directory 'pending.json'
    Save-Journal @{id='test';phase='claiming'}
    if ((Get-Content -LiteralPath $journal -Raw | ConvertFrom-Json).phase -ne 'claiming') { throw 'Initial journal write failed.' }
    $previousBackup = $journal + '.previous.bak'
    Set-Content -LiteralPath $previousBackup -Value 'Retained backup'
    Save-Journal @{id='test';phase='executing'}
    Save-Journal @{id='test';phase='result';result=@{state='verified'}}
    $saved = Get-Content -LiteralPath $journal -Raw | ConvertFrom-Json
    if ($saved.phase -ne 'result' -or $saved.result.state -ne 'verified') { throw 'Journal replacement failed.' }
    if (Test-Path -LiteralPath ($journal + '.tmp')) { throw 'The temporary journal was not consumed.' }
    $backups = @(Get-ChildItem -LiteralPath $directory -Filter 'pending.json.*.bak')
    if ($backups.Count -ne 1 -or $backups[0].FullName -ne $previousBackup) {
        throw 'A successful replacement must clean up its own backup and preserve earlier backups.'
    }
    $script:runnerLog = Join-Path $directory 'runner.log'
    [IO.File]::WriteAllText($script:runnerLog, ('x' * 65536))
    $script:runnerStage = 'api-poll'
    Write-RunnerLog 'started' @{system=$true;tls='Tls13';channel='windows-update'}
    try { throw 'Deliberately private exception text.' } catch { Write-RunnerFailure $_ }
    $entries = @(Get-Content -LiteralPath $script:runnerLog | ForEach-Object { $_ | ConvertFrom-Json })
    if ($entries.Count -ne 2 -or $entries[0].event -ne 'started' -or
        $entries[1].event -ne 'error' -or $entries[1].stage -ne 'api-poll') {
        throw 'Runner logging did not preserve the stage and event.'
    }
    if ((Get-Content -LiteralPath $script:runnerLog -Raw) -match 'Deliberately private') {
        throw 'Raw exception text appeared in the runner log.'
    }
    if (-not (Test-Path -LiteralPath ($script:runnerLog + '.1'))) { throw 'Runner log did not rotate.' }
    Write-Output 'Windows PowerShell journal creation and replacement passed.'
} finally {
    Remove-Item -LiteralPath $directory -Recurse -Force
}

$installerPath = Join-Path (Split-Path -Parent $runnerPath) 'Install-Runner.ps1'
$installer = [System.Management.Automation.Language.Parser]::ParseFile($installerPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$mode = (Get-Command -Name $installerPath).ParameterSets | Where-Object Name -eq 'Update'
if (-not $mode -or $mode.Parameters.Name -contains 'Server' -or $mode.Parameters.Name -contains 'EnrollmentSecret') {
    throw 'The Windows Update mode must reuse the installed configuration.'
}
$policyFunction = $installer.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-AgentExecutionPolicyArgument'
}, $false)
if (-not $policyFunction) { throw 'Task policy selection was not found.' }
. ([scriptblock]::Create($policyFunction.Extent.Text))
$policies = @{MachinePolicy='Undefined';UserPolicy='Undefined';LocalMachine='Undefined';CurrentUser='RemoteSigned'}
function Get-ExecutionPolicy($Scope) { $policies[$Scope] }
try {
    if ((Get-AgentExecutionPolicyArgument 'windows-update' $false) -ne ' -ExecutionPolicy RemoteSigned') { throw 'A compatible Windows Update task needs its own RemoteSigned option.' }
    if ((Get-AgentExecutionPolicyArgument 'windows-update' $true) -or (Get-AgentExecutionPolicyArgument 'winget' $false)) { throw 'The policy override must be limited to opted-in Windows Update tasks.' }
    foreach ($scope in 'MachinePolicy','UserPolicy','LocalMachine','CurrentUser') {
        $earlier=$policies[$scope]
        $policies[$scope]='AllSigned'
        if ((Get-AgentExecutionPolicyArgument 'windows-update' $false)) { throw "The task must respect stricter policy in $scope." }
        $policies[$scope]=$earlier
    }
} finally {
    Remove-Item -LiteralPath 'Function:\Get-ExecutionPolicy'
}
Write-Output 'Windows installer parameter sets and policy selection passed.'

. (Join-Path $windows 'Inventory.ps1')
$upgradeTable = @'
Name                        Id                    Version         Available       Source
----------------------------------------------------------------------------------------
7 Zip                       Test.Zip              22.00 beta      23.00 stable    Custom Source
App                         Test.App              Unknown         1.0
2 upgrades available.
The following packages have an upgrade available, but require explicit targeting:
Name                        Id                    Version         Available       Source
----------------------------------------------------------------------------------------
Pinned                      Test.Pinned           1.0             2.0             winget
'@
$parsed = ConvertFrom-WinGetUpgradeTable $upgradeTable
if (-not $parsed.complete -or $parsed.rows.Count -ne 2 -or $parsed.rows[0].candidate -ne '23.00 stable' -or
    $parsed.rows[0].source -ne 'Custom Source' -or $parsed.rows[1].id -ne 'Test.App') {
    throw 'WinGet upgrade table parsing failed.'
}
$truncated = ConvertFrom-WinGetUpgradeTable "Name  Id  Version  Available`n--------`nApp  Test.App...  1.0  2.0"
if ($truncated.complete -or $truncated.skipped -ne 1 -or $truncated.rows.Count) {
    throw 'A truncated WinGet identifier must not be reported as actionable.'
}

$emptyUpgrade = ConvertFrom-WinGetUpgradeTable "`r`nNo available upgrade found.`r`n"
if (-not $emptyUpgrade.complete -or $emptyUpgrade.rows.Count) { throw 'WinGet empty inventory parsing failed.' }
$unknownUpgrade = ConvertFrom-WinGetUpgradeTable 'Unexpected diagnostic'
if ($unknownUpgrade.complete) { throw 'Unknown WinGet output must remain incomplete.' }

$hiddenProcess = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-HiddenProcess'
}, $false)
. ([scriptblock]::Create($hiddenProcess.Extent.Text))
$command = '[Console]::Write("inventory"); [Console]::Error.Write("diagnostic"); exit 7'
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
$result = Invoke-HiddenProcess (Join-Path $PSHOME 'powershell.exe') @('-NoProfile','-NonInteractive','-EncodedCommand',$encoded) 15000
if ($result.code -ne 7 -or $result.out -ne 'inventory' -or $result.err -ne 'diagnostic') {
    throw 'Hidden agent process did not capture the expected output and exit status.'
}

$noMatchingUpgrade = @'
No installed package found matching input criteria.
1 package(s) have version numbers that cannot be determined. Use --include-unknown to see all results.
'@
foreach ($code in 0,-1978335212) {
    $snapshot = @{updateState='error';updates=@();total=0;notes=@()}
    Read-WinGetUpgradeResult @{code=$code;log=$noMatchingUpgrade} $snapshot
    if ($snapshot.updateState -ne 'ok' -or $snapshot.total -ne 0 -or
        $snapshot.notes.Count -ne 1 -or $snapshot.notes[0] -notmatch 'unknown installed version') {
        throw 'WinGet no-match result with unknown versions was misclassified.'
    }
}
$snapshot = @{updateState='error';updates=@();total=0;notes=@()}
Read-WinGetUpgradeResult @{code=1;log=$noMatchingUpgrade} $snapshot
if ($snapshot.updateState -ne 'error') { throw 'WinGet command failures must remain errors.' }
