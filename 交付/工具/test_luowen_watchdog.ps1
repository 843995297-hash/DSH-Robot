param()
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Quote-WindowsArgument([string]$Value) {
    if ($Value -match '"') { throw "Embedded quotes are not supported in process arguments" }
    if ($Value -match '\s') { return '"' + $Value + '"' }
    return $Value
}

function Get-FreeTcpPort {
    $listener = [System.Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
    $listener.Stop()
    return $port
}

function Get-ListenerPid([int]$Port) {
    $row = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $row) { return $null }
    return [int]$row.OwningProcess
}

function Test-AppHealth([string]$BaseUrl, [int]$UdpPort) {
    try {
        $health = Invoke-RestMethod -Uri ($BaseUrl + "/api/health") -TimeoutSec 2
        $status = Invoke-RestMethod -Uri ($BaseUrl + "/api/status") -TimeoutSec 2
        return ($health.ok -eq $true -and $status.param_channel.bound -eq $true -and
                ([string]$status.param_channel.bind).EndsWith(":" + $UdpPort))
    } catch { return $false }
}

function Wait-ForHealth([string]$BaseUrl, [int]$UdpPort, [int]$TimeoutSeconds) {
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        if (Test-AppHealth $BaseUrl $UdpPort) { return (Get-ListenerPid ([int]($BaseUrl -replace '^.*:', ''))) }
        Start-Sleep -Milliseconds 500
    }
    throw "Application did not become healthy: $BaseUrl (UDP $UdpPort)"
}

function Wait-ForPortDown([int]$Port, [int]$TimeoutSeconds) {
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($null -eq (Get-ListenerPid $Port)) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "HTTP port $Port remained open"
}

function Start-Watchdog([string]$WatchdogPath, [string[]]$Options) {
    $all = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", $WatchdogPath) + $Options
    $line = ($all | ForEach-Object { Quote-WindowsArgument ([string]$_) }) -join " "
    return Start-Process -FilePath (Join-Path $PSHOME "powershell.exe") -ArgumentList $line -PassThru -WindowStyle Hidden
}

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$watchdogPath = Join-Path $projectRoot "luowen_watchdog.ps1"
if (-not (Test-Path $watchdogPath)) { throw "RED: watchdog implementation is missing: $watchdogPath" }
$installerPath = Join-Path $projectRoot "安装螺纹检测看门狗.ps1"
$installerText = [IO.File]::ReadAllText($installerPath)
if (-not $installerText.Contains('if ($isAdministrator)')) { throw "RED: administrator startup failure must not silently fall back to logon" }
if (-not $installerText.Contains('$distributionRoot = $scriptRoot')) { throw "RED: installer must resolve a local DIST bundle" }
$maintenanceStopPath = Join-Path $projectRoot "维护前停止螺纹检测.ps1"
if (-not (Test-Path -LiteralPath $maintenanceStopPath)) { throw "RED: maintenance stop helper is missing: $maintenanceStopPath" }
$syntaxPaths = @($watchdogPath, $installerPath, (Join-Path $projectRoot "螺纹检测维护控制.ps1"), $maintenanceStopPath, $PSCommandPath)
foreach ($syntaxPath in $syntaxPaths) {
    $tokens = $null
    $parseErrors = $null
    [void][Management.Automation.Language.Parser]::ParseFile($syntaxPath, [ref]$tokens, [ref]$parseErrors)
    if ($parseErrors.Count -gt 0) {
        $details = ($parseErrors | ForEach-Object { "{0}:{1} [{2}] {3}" -f $_.Extent.StartLineNumber, $_.Extent.StartColumnNumber, $_.Extent.Text, $_.Message }) -join "; "
        throw ("PowerShell syntax failed in {0}: {1}" -f $syntaxPath, $details)
    }
}
$appScript = Join-Path $projectRoot "luowen_ui.py"
$pythonExe = (Get-Command python.exe -ErrorAction Stop).Source
$port = Get-FreeTcpPort
if ($port -ge 65535) { $port = $port - 2 }
$udpProbe = [Net.Sockets.UdpClient]::new(0)
$udpPort = $udpProbe.Client.LocalEndPoint.Port
$udpProbe.Close()
$testDir = Join-Path ([IO.Path]::GetTempPath()) ("lw-watchdog-test-" + [Guid]::NewGuid().ToString("N"))
$stateDir = Join-Path $testDir "state"
[void][IO.Directory]::CreateDirectory($testDir)
[void][IO.Directory]::CreateDirectory($stateDir)
$isolatedStopScript = Join-Path $testDir "维护前停止螺纹检测.ps1"
Copy-Item -LiteralPath $maintenanceStopPath -Destination $isolatedStopScript
$settingsPath = Join-Path $testDir "ui_settings.json"
$dataRoot = Join-Path $testDir "data"
$historyDb = Join-Path $testDir "measurement.db"
$maintenanceFile = Join-Path $testDir ".luowen-maintenance.stop"
$logFile = Join-Path $stateDir "watchdog.log"
$mutexName = "Global\LuoWenWatchdogTest_" + [Guid]::NewGuid().ToString("N")
$previousAppMutexName = $env:LW_APP_MUTEX_NAME
$env:LW_APP_MUTEX_NAME = "Global\LuoWenMeasurementAppTest_" + [Guid]::NewGuid().ToString("N")
$watcher = $null
$duplicateWatcher = $null

try {
    $settings = Get-Content -LiteralPath (Join-Path $projectRoot "ui_settings.json") -Raw | ConvertFrom-Json
    $settings.network.'udp.bind_ip' = "127.0.0.1"
    $settings.network.'udp.bind_port' = $udpPort
    [IO.File]::WriteAllText($settingsPath, (ConvertTo-Json -InputObject $settings -Depth 20), (New-Object System.Text.UTF8Encoding($false)))

    $ownedAppPids = @(); $duplicateApp = $null; $opts = @( 
        "-AppPath", $pythonExe, "-AppScriptPath", $appScript,
        "-HostAddress", "127.0.0.1", "-HttpPort", ([string]$port), "-UdpPort", ([string]$udpPort),
        "-SettingsPath", $settingsPath, "-DataRoot", $dataRoot, "-HistoryDb", $historyDb,
        "-WorkingDirectory", $projectRoot, "-MaintenanceFile", $maintenanceFile,
        "-LogPath", $logFile, "-MutexName", $mutexName,
        "-PollSeconds", "1", "-FailureLimit", "2", "-RestartDelaySeconds", "1", "-MaxRestartDelaySeconds", "2"
    )
    $watcher = Start-Watchdog $watchdogPath $opts
    $baseUrl = "http://127.0.0.1:$port"
    $firstPid = Wait-ForHealth $baseUrl $udpPort 60; $ownedAppPids += [int]$firstPid
    Write-Host "PASS: isolated app healthy; pid=$firstPid http=$port udp=$udpPort"

    $duplicatePort = Get-FreeTcpPort; while ($duplicatePort -eq $port) { $duplicatePort = Get-FreeTcpPort }; $directArgs = @( $appScript, "--host", "127.0.0.1", "--port", ([string]$duplicatePort), "--no-browser",
        "--settings", $settingsPath, "--data-root", $dataRoot, "--history-db", $historyDb, "--quiet")
    $directLine = ($directArgs | ForEach-Object { Quote-WindowsArgument ([string]$_) }) -join " "
    $duplicateApp = Start-Process -FilePath $pythonExe -ArgumentList $directLine -WorkingDirectory $projectRoot -PassThru -WindowStyle Hidden
    if (-not $duplicateApp.WaitForExit(15000)) {
        Stop-Process -Id $duplicateApp.Id -Force -ErrorAction SilentlyContinue
        throw "Duplicate app did not exit after the single-instance lock"
    }
    if ($duplicateApp.ExitCode -ne 0 -or $null -ne (Get-ListenerPid $duplicatePort)) {
        throw "Duplicate app was not blocked (exit=$($duplicateApp.ExitCode))"
    }
    Write-Host "PASS: second app process was blocked by the single-instance lock"

    $duplicateWatcher = Start-Watchdog $watchdogPath $opts
    if (-not $duplicateWatcher.WaitForExit(10000)) {
        Stop-Process -Id $duplicateWatcher.Id -Force -ErrorAction SilentlyContinue
        throw "Second watchdog did not exit after the named mutex check"
    }
    if ((Get-ListenerPid $port) -ne $firstPid) { throw "Second watchdog changed the active app instance" }
    Write-Host "PASS: second watchdog exited without launching another app"
    $duplicateWatcher = $null

    Stop-Process -Id $firstPid -Force
    $secondPid = Wait-ForHealth $baseUrl $udpPort 60; $ownedAppPids += [int]$secondPid
    if ($secondPid -eq $firstPid) { throw "App PID did not change after forced exit" }
    Write-Host "PASS: forced app exit restarted; pid=$firstPid -> $secondPid"

    & (Join-Path $PSHOME "powershell.exe") -NoProfile -ExecutionPolicy Bypass -File $isolatedStopScript -HttpPort $port -TimeoutSeconds 20
    if ($LASTEXITCODE -ne 0) { throw "Maintenance stop helper returned exit code $LASTEXITCODE" }
    if (-not (Test-Path -LiteralPath $maintenanceFile)) { throw "Maintenance stop helper did not create its marker" }
    Wait-ForPortDown $port 2
    Write-Host "PASS: maintenance stop helper stopped the isolated app"
    Remove-Item -LiteralPath $maintenanceFile -Force
    $thirdPid = Wait-ForHealth $baseUrl $udpPort 60; $ownedAppPids += [int]$thirdPid
    if ($thirdPid -eq $secondPid) { throw "App did not restart after maintenance marker removal" }
    Write-Host "PASS: removing maintenance marker resumed the app; pid=$thirdPid"

    [IO.File]::WriteAllText($maintenanceFile, "maintenance")
    Wait-ForPortDown $port 20
    Stop-Process -Id $watcher.Id -Force
    $watcher = $null
    Write-Host "WATCHDOG_TEST_ALL_PASS"
} catch {
    if (Test-Path -LiteralPath $logFile) { Write-Host "WATCHDOG_TEST_FAILURE_LOG:"; Get-Content -LiteralPath $logFile -Tail 30 }
    throw
} finally {
    if ($null -ne $duplicateWatcher -and -not $duplicateWatcher.HasExited) { Stop-Process -Id $duplicateWatcher.Id -Force -ErrorAction SilentlyContinue }
    if ($null -ne $watcher -and -not $watcher.HasExited) {
        [IO.File]::WriteAllText($maintenanceFile, "maintenance")
        Start-Sleep -Seconds 2
        Stop-Process -Id $watcher.Id -Force -ErrorAction SilentlyContinue
    }
    if ($null -ne $duplicateApp -and -not $duplicateApp.HasExited) { Stop-Process -Id $duplicateApp.Id -Force -ErrorAction SilentlyContinue }; foreach ($ownedPid in $ownedAppPids) { try { $ownedProcess = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = {0}" -f $ownedPid); if ($null -ne $ownedProcess -and ([string]$ownedProcess.CommandLine).IndexOf($appScript, [StringComparison]::OrdinalIgnoreCase) -ge 0) { Stop-Process -Id $ownedPid -Force -ErrorAction SilentlyContinue } } catch { } }



    if ($null -eq $previousAppMutexName) { Remove-Item Env:LW_APP_MUTEX_NAME -ErrorAction SilentlyContinue } else { $env:LW_APP_MUTEX_NAME = $previousAppMutexName }
    Remove-Item -LiteralPath $testDir -Recurse -Force -ErrorAction SilentlyContinue
}
