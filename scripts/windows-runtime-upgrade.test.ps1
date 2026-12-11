$ErrorActionPreference = 'Stop'
$runnerSource = Join-Path $PSScriptRoot '..\agents\windows\Runner.ps1'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($runnerSource,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$declaration = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Initialize-GoRuntime'
}, $true)
. ([scriptblock]::Create($declaration.Extent.Text))

$agentVersion = '2.0.101'
$script:runtimeHealthy = $false
function Write-RunnerLog($Event,$Details) {}
function Test-GoRuntime {
    if (-not $script:runtimeHealthy) { throw 'Simulated launch failure' }
    return $true
}

$directory = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $directory
try {
    $runner = Join-Path $directory 'Runner.ps1'
    $backup = $runner + '.rollback'
    [IO.File]::WriteAllText($runner,'candidate')
    [IO.File]::WriteAllText($backup,'previous')
    if ((Initialize-GoRuntime $runner) -or [IO.File]::ReadAllText($runner) -ne 'previous') {
        throw 'A broken candidate must restore the previous runner.'
    }
    [IO.File]::WriteAllText($runner,'candidate')
    if (-not (Initialize-GoRuntime $runner) -or $script:goReady) {
        throw 'A legacy migration without a backup must use the PowerShell job path.'
    }
    [IO.File]::WriteAllText($backup,'previous')
    $script:runtimeHealthy = $true
    if (-not (Initialize-GoRuntime $runner) -or -not $script:goReady -or
        -not [IO.File]::Exists($backup) -or [IO.File]::ReadAllText($runner) -ne 'candidate') {
        throw 'A healthy local probe must keep the backup until polling succeeds.'
    }
} finally {
    Remove-Item -LiteralPath $directory -Recurse -Force
}
