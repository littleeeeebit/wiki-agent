# Run the checkout's debug host with disposable data. Only address windows owned by this launch.
using namespace System.Windows.Automation
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$root = (Resolve-Path "$PSScriptRoot/../..").Path
$exe = "$root/web/src-tauri/target/debug/wiki-agent.exe"
$scratch = Join-Path "$root/raw" ("desktop-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $scratch
$launch = [Diagnostics.ProcessStartInfo]::new($exe)
$launch.UseShellExecute = $false
$launch.CreateNoWindow = $true
$launch.WorkingDirectory = $root
foreach ($key in @($launch.Environment.Keys)) {
    if ($key -match 'API_KEY|TOKEN|SECRET|PASSWORD') { $null = $launch.Environment.Remove($key) }
}
foreach ($key in 'WIKI_DATA_HOME','WIKI_USER_HOME','USERPROFILE','HOME','CODEX_HOME','CLAUDE_CONFIG_DIR','GH_CONFIG_DIR') {
    $launch.Environment[$key] = $scratch
}
$launch.Environment['WEBVIEW2_USER_DATA_FOLDER'] = "$scratch/profile"
$launch.Environment['GIT_ALLOW_PROTOCOL'] = 'file'
$launch.Environment['WIKI_SEARCH'] = 'off'
$launch.Environment['JEV_ENV'] = "$scratch/missing.env"
$launch.Environment['TRANSLATE_ENV'] = "$scratch/missing.env"

function Wait-Observed($description, [scriptblock]$probe) {
    $deadline = [DateTime]::UtcNow.AddSeconds(65)
    do {
        $value = & $probe
        if ($value) { return $value }
        Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $deadline -and !$app.HasExited)
    Get-AppWindows | ForEach-Object {
        Write-Host $_.Current.Name $_.Current.NativeWindowHandle $_.Current.ClassName
    }
    throw "Missing $description for process $($app.Id)"
}

function Get-AppWindows {
    $owned = [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $app.Id)
    # The host also owns a hidden Tao Thread Event Target that outlives Settings.
    [AutomationElement]::RootElement.FindAll([TreeScope]::Children, $owned) |
        Where-Object { $_.Current.ClassName -eq 'Tauri Window' }
}

function Find-Control($window, $label) {
    $window.FindFirst([TreeScope]::Descendants, [PropertyCondition]::new([AutomationElement]::NameProperty, $label))
}

function Invoke-Control($window, $label) {
    $button = [AndCondition]::new(
        [PropertyCondition]::new([AutomationElement]::NameProperty, $label),
        [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Button))
    $control = Wait-Observed $label { $window.FindFirst([TreeScope]::Descendants, $button) }
    $control.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
}

$app = [Diagnostics.Process]::Start($launch)
Write-Output "Windows $([Environment]::OSVersion.Version), host PID $($app.Id), SHA256 $((Get-FileHash $exe).Hash)"
try {
    $first = Wait-Observed 'workspace' { Get-AppWindows | Where-Object { $_.Current.Name -eq 'wiki-agent' } }
    $null = Wait-Observed 'composer' { Find-Control $first '자동 스크롤' }
    $origin = [regex]::Match((Get-Content "$root/raw/main.log" -Raw), 'http://127\.0\.0\.1:\d+').Value
    $child = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($app.Id)" |
        Where-Object { $_.CommandLine -like "*--port $(([uri]$origin).Port) --exit-with-stdin*" }
    $server = Get-Process -Id $child.ProcessId
    $null = $server.Handle
    $status = Invoke-RestMethod "$origin/api/onboarding"
    if ($status.data -ne $scratch -or $status.resources -ne $root) { throw 'Unexpected backend ownership' }
    $head = git -C $root rev-parse HEAD
    $update = Invoke-RestMethod "$origin/api/update?local_only=true"
    if ($update.running -ne $head.Substring(0,7)) { throw "Wrong running revision $($update.running)" }
    $html = (Invoke-WebRequest "$origin/").Content
    $asset = [regex]::Match($html, '/assets/index-[\w-]+\.js').Value
    if (!$asset) { throw 'Missing application script' }
    Invoke-WebRequest "$origin$asset" -OutFile "$scratch/served.js"
    $hash = (Get-FileHash "$root/web/dist$asset").Hash
    if ((Get-FileHash "$scratch/served.js").Hash -ne $hash) { throw 'Different frontend bundle' }
    Write-Output "$origin running $($update.running) HEAD $head $asset SHA256 $hash"
    Invoke-Control $first '업데이트 확인'
    Invoke-Control $first '업데이트 닫기'
    $null = Wait-Observed 'offer dismissal' { !(Find-Control $first '업데이트 닫기') }
    Write-Output 'Update surface opened and dismissed'
    Invoke-Control $first '설정'
    $settings = Wait-Observed 'settings window' { Get-AppWindows | Where-Object { $_.Current.Name -eq 'wiki-agent · 설정' } }
    $null = Wait-Observed 'settings navigation' { Find-Control $settings '일반 및 알림' }
    Invoke-Control $settings '계정 및 PC 준비'
    $null = Wait-Observed 'account detection' {
        (Find-Control $settings '상태 확인') -and !(Find-Control $settings '확인 중…')
    }
    Invoke-Control $settings '닫기'
    $null = Wait-Observed 'settings closed' { @(Get-AppWindows).Count -eq 1 }
    Write-Output 'Settings opened and closed'
    Invoke-Control $first '새 창'
    $second = Wait-Observed 'second workspace' {
        Get-AppWindows | Where-Object { $_.Current.Name -eq 'wiki-agent' -and $_.Current.NativeWindowHandle -ne $first.Current.NativeWindowHandle }
    }
    $null = Wait-Observed 'second composer' { Find-Control $second '자동 스크롤' }
    Write-Output "Workspaces $($first.Current.NativeWindowHandle) $($second.Current.NativeWindowHandle)"
    $first.GetCurrentPattern([WindowPattern]::Pattern).Close()
    $null = Wait-Observed 'one remaining workspace' { @(Get-AppWindows).Count -eq 1 }
    if ((Invoke-WebRequest "$origin/api/onboarding").StatusCode -ne 200) { throw 'Server stopped early' }
    Write-Output 'First closed, second GET /api/onboarding 200'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $second.GetCurrentPattern([WindowPattern]::Pattern).Close()
    if (!$app.WaitForExit(20000) -or $app.ExitCode -ne 0) { throw 'Last window failed to exit cleanly' }
    if (!$server.HasExited -or $server.ExitCode -ne 0) { throw "Server exit $($server.ExitCode)" }
    Write-Output "Server PID $($server.Id) exit $($server.ExitCode)"
    $client = [Net.Sockets.TcpClient]::new()
    try { $client.Connect('127.0.0.1', ([uri]$origin).Port); throw 'Server still listening' }
    catch [Net.Sockets.SocketException] { if ($_.Exception.SocketErrorCode -ne 'ConnectionRefused') { throw } }
    finally { $client.Dispose() }
    Write-Output "PASS: last window exit 0, server closed, $($timer.ElapsedMilliseconds) ms"
} finally {
    if (!$app.HasExited) { $null = $app.CloseMainWindow() }
    if ($server) { $server.Dispose() }
    $app.Dispose()
}
