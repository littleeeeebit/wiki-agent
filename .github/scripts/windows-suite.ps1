param([string]$Workspace, [string]$Stage, [string]$Python, [string]$Commit, [string]$Shard, [string]$Shards,
      [string]$RunId, [string]$Attempt)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

if ($Workspace) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Expected a standard user' }
    $env:USERPROFILE = [Environment]::GetFolderPath('UserProfile')
    $env:LOCALAPPDATA = [Environment]::GetFolderPath('LocalApplicationData')
    $env:APPDATA = [Environment]::GetFolderPath('ApplicationData')
    $env:USERNAME = $identity.Name.Split('\')[-1]
    $env:TEMP = $env:TMP = Join-Path $env:LOCALAPPDATA 'Temp'
    $null = New-Item -ItemType Directory -Force -Path $env:TEMP
    $env:PATH = "$(Split-Path $Python);$Stage\rust\bin;$env:PATH"
    $env:GITHUB_ACTIONS = 'true'
    $env:RUNNER_ENVIRONMENT = 'github-hosted'
    $env:PYTHONUTF8 = '1'
    $env:PYTEST_SHARD = $Shard
    $env:PYTEST_SHARDS = $Shards
    $env:PYTEST_COMMIT = $Commit
    $env:GITHUB_RUN_ID = $RunId
    $env:GITHUB_RUN_ATTEMPT = $Attempt
    $env:WIKI_SEARCH = $env:WIKI_JEV_FALLBACK = 'off'
    git config --global --add safe.directory ($Workspace.Replace('\', '/'))
    git clone --no-local --quiet $Workspace "$Stage\repo"
    Set-Location -LiteralPath "$Stage\repo"
    if ((git rev-parse HEAD) -ne $Commit) { throw 'Test checkout differs from the requested commit' }
    $snapshot = 'refs/tags/eval-inputs-model-overlay-opt-01-v1'
    git fetch --quiet --no-tags origin "${snapshot}:$snapshot"
    & $Python tool/eval_inputs.py
    rustc --version
    & $Python -m playwright install chromium
    $PSNativeCommandUseErrorActionPreference = $false
    & $Python .github/scripts/windows-shard.py
    exit $LASTEXITCODE
}

# The hosted Windows runner is elevated. Give the suite its own ordinary login and checkout.
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'Hosted CI only' }
$stage = Join-Path $env:RUNNER_TEMP ("wiki-" + [guid]::NewGuid().ToString('N').Substring(0, 10))
$null = New-Item -ItemType Directory -Path $stage
$toolchain = rustc --print sysroot
& { $PSNativeCommandUseErrorActionPreference = $false; robocopy $toolchain "$stage\rust" /E /XJ /XD doc /NFL /NDL /NJH /NJS /NP }
if ($LASTEXITCODE -ge 8) { throw "Copying the installed Rust toolchain failed ($LASTEXITCODE)" }
$name = 'wiki' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$password = ConvertTo-SecureString ('aA1!' + [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))) -AsPlainText -Force
$account = New-LocalUser -Name $name -Password $password
try {
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    if ($account.SID.Value -notin (Get-LocalGroupMember -Group $users).SID.Value) {
        Add-LocalGroupMember -Group $users -Member $account
    }
    icacls $stage /grant ("*" + $account.SID.Value + ':(OI)(CI)M')
    $login = [pscredential]::new("$env:COMPUTERNAME\$name", $password)
    $argsForSuite = @('-NoProfile', '-File', ('"{0}"' -f $PSCommandPath), '-Workspace', ('"{0}"' -f $env:GITHUB_WORKSPACE),
        '-Stage', ('"{0}"' -f $stage), '-Python', ('"{0}"' -f (Get-Command python).Source), '-Commit', (git rev-parse HEAD),
        '-Shard', $env:PYTEST_SHARD, '-Shards', $env:PYTEST_SHARDS,
        '-RunId', $env:GITHUB_RUN_ID, '-Attempt', $env:GITHUB_RUN_ATTEMPT)
    $start = @{
        FilePath = (Get-Command pwsh).Source
        ArgumentList = $argsForSuite
        Credential = $login
        WorkingDirectory = $stage
        RedirectStandardOutput = "$stage.stdout"
        RedirectStandardError = "$stage.stderr"
    }
    $child = Start-Process @start -LoadUserProfile -UseNewEnvironment -WindowStyle Hidden -PassThru
    $null = $child.Handle
    while (-not $child.WaitForExit(30000)) {
        Get-Content -LiteralPath "$stage.stdout" -Tail 1 -Encoding utf8
    }
    Get-Content -LiteralPath "$stage.stdout", "$stage.stderr" -Encoding utf8
    if (Test-Path -LiteralPath "$stage\repo\pytest-windows.xml") {
        Copy-Item -LiteralPath "$stage\repo\pytest-windows.xml" -Destination "$env:GITHUB_WORKSPACE\pytest-windows.xml"
    } elseif ($child.ExitCode -eq 0) {
        throw 'The test process exited without a JUnit report'
    }
    if (Test-Path -LiteralPath "$stage\repo\pytest-costs.json") {
        Copy-Item -LiteralPath "$stage\repo\pytest-costs.json" -Destination "$env:GITHUB_WORKSPACE\pytest-costs.json"
    }
    if ($null -eq $child.ExitCode) { throw 'Missing Windows suite exit code' }
    exit $child.ExitCode
} finally {
    Remove-LocalUser -SID $account.SID
}
