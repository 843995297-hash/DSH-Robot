[CmdletBinding()]
param(
    [string]$AppPath = "",
    [string]$AppScriptPath = "",
    [string]$HostAddress = "127.0.0.1",
    [int]$HttpPort = 8765,
    [int]$UdpPort = 19967,
    [string]$SettingsPath = "",
    [string]$DataRoot = "",
    [string]$HistoryDb = "",
    [string]$WorkingDirectory = "",
    [string]$MaintenanceFile = "",
    [string]$LogPath = "",
    [string]$MutexName = "Global\LuoWenMeasurementWatchdog",
    [int]$PollSeconds = 10,
    [int]$FailureLimit = 3,
    [int]$RestartDelaySeconds = 5,
    [int]$MaxRestartDelaySeconds = 60
)

$ErrorActionPreference = "Stop"

function Write-WatchdogLog([string]$Message) {
    try {
        $parent = Split-Path -Parent $LogPath
        if (-not (Test-Path -LiteralPath $parent)) {
            [void][IO.Directory]::CreateDirectory($parent)
        }
        if ((Test-Path -LiteralPath $LogPath) -and (Get-Item -LiteralPath $LogPath).Length -gt 2097152) {
            $oldPath = $LogPath + ".1"
            Remove-Item -LiteralPath $oldPath -Force -ErrorAction SilentlyContinue
            Move-Item -LiteralPath $LogPath -Destination $oldPath -Force
        }
        $line = "{0} {1}{2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message, [Environment]::NewLine
        [IO.File]::AppendAllText($LogPath, $line, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}

function Quote-ProcessArgument([string]$Value) {
    if ($Value -match '"') { throw "Embedded quotes are not supported in process arguments" }
    if ($Value -match '\s') { return '"' + $Value + '"' }
    return $Value
}

function Get-ListenerProcessId {
    try {
        $row = Get-NetTCPConnection -LocalPort $HttpPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $row) { return [int]$row.OwningProcess }
    } catch { }
    return $null
}

function Test-ExpectedAppProcess([int]$ProcessId) {
    try {
        $row = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = {0}" -f $ProcessId)
        if ($null -eq $row) { return $false }
        if ($AppScriptPath) {
            $scriptName = [IO.Path]::GetFileName($AppScriptPath)
            return ([string]$row.CommandLine).IndexOf($scriptName, [StringComparison]::OrdinalIgnoreCase) -ge 0
        }
        $expectedPath = [IO.Path]::GetFullPath($AppPath)
        return ([string]$row.ExecutablePath).Equals($expectedPath, [StringComparison]::OrdinalIgnoreCase) -or
            ([string]$row.Name).Equals([IO.Path]::GetFileName($expectedPath), [StringComparison]::OrdinalIgnoreCase)
    } catch { return $false }
}

function Get-ExpectedAppProcess([int]$ProcessId) {
    if ($null -eq $ProcessId -or -not (Test-ExpectedAppProcess $ProcessId)) { return $null }
    try { return Get-Process -Id $ProcessId -ErrorAction Stop } catch { return $null }
}

function Test-AppHealth {
    try {
        $health = Invoke-RestMethod -Uri ("http://{0}:{1}/api/health" -f $HostAddress, $HttpPort) -TimeoutSec 3
        if ($health.ok -ne $true) { return $false }
        $status = Invoke-RestMethod -Uri ("http://{0}:{1}/api/status" -f $HostAddress, $HttpPort) -TimeoutSec 3
        if ($status.param_channel.bound -ne $true) { return $false }
        return ([string]$status.param_channel.bind).EndsWith(":" + [string]$UdpPort)
    } catch { return $false }
}

function Stop-AppProcess($Process, [string]$Reason) {
    if ($null -eq $Process) { return }
    try {
        if (-not $Process.HasExited) {
            Write-WatchdogLog ("停止进程 pid={0}：{1}" -f $Process.Id, $Reason)
            Stop-Process -Id $Process.Id -Force -ErrorAction Stop
            [void]$Process.WaitForExit(10000)
        }
    } catch { Write-WatchdogLog ("停止进程失败 pid={0}：{1}" -f $Process.Id, $_.Exception.Message) }
}

function Start-AppProcess {
    $arguments = @()
    if ($AppScriptPath) { $arguments += $AppScriptPath }
    $arguments += @("--host", $HostAddress, "--port", [string]$HttpPort, "--no-browser", "--quiet")
    if ($SettingsPath) { $arguments += @("--settings", $SettingsPath) }
    if ($DataRoot) { $arguments += @("--data-root", $DataRoot) }
    if ($HistoryDb) { $arguments += @("--history-db", $HistoryDb) }
    $line = ($arguments | ForEach-Object { Quote-ProcessArgument ([string]$_) }) -join " "
    try {
        $process = Start-Process -FilePath $AppPath -ArgumentList $line -WorkingDirectory $WorkingDirectory -PassThru -WindowStyle Hidden
        Write-WatchdogLog ("启动进程 pid={0}：{1} {2}" -f $process.Id, $AppPath, $line)
        return $process
    } catch {
        Write-WatchdogLog ("启动失败：{0}" -f $_.Exception.Message)
        return $null
    }
}

if (-not $WorkingDirectory) { $WorkingDirectory = $PSScriptRoot }
if (-not $AppPath) {
    $exePath = Join-Path $PSScriptRoot "dist\luowen_ui.exe"
    if (-not (Test-Path -LiteralPath $exePath)) { $exePath = Join-Path $PSScriptRoot "luowen_ui.exe" }
    if (Test-Path -LiteralPath $exePath) {
        $AppPath = $exePath
        if (-not $WorkingDirectory -or $WorkingDirectory -eq $PSScriptRoot) {
            $WorkingDirectory = Split-Path -Parent $exePath
        }
        if (-not $SettingsPath) { $SettingsPath = Join-Path (Split-Path -Parent $exePath) "ui_settings.json" }
    } else {
        $python = Get-Command python.exe -ErrorAction Stop
        $AppPath = $python.Source
        if (-not $AppScriptPath) { $AppScriptPath = Join-Path $PSScriptRoot "luowen_ui.py" }
        if (-not $SettingsPath) { $SettingsPath = Join-Path $PSScriptRoot "ui_settings.json" }
    }
}
if (-not (Test-Path -LiteralPath $AppPath)) { throw "找不到程序：$AppPath" }
if ($AppScriptPath -and -not (Test-Path -LiteralPath $AppScriptPath)) { throw "找不到程序脚本：$AppScriptPath" }
if (-not $MaintenanceFile) { $MaintenanceFile = Join-Path $PSScriptRoot ".luowen-maintenance.stop" }
if (-not $LogPath) { $LogPath = Join-Path $PSScriptRoot ".luowen-watchdog.log" }
$healthUrl = "http://{0}:{1}/api/health" -f $HostAddress, $HttpPort

$createdNew = $false
$mutex = [System.Threading.Mutex]::new($false, $MutexName, [ref]$createdNew)
if (-not $createdNew) {
    Write-WatchdogLog "已有看门狗运行，忽略重复启动。"
    $mutex.Dispose()
    exit 0
}

Write-WatchdogLog ("看门狗启动，健康检查 {0}，UDP={1}" -f $healthUrl, $UdpPort)
$managedProcess = $null
$healthFailures = 0
$restartDelay = [Math]::Max(1, $RestartDelaySeconds)
$nextStartAt = [DateTime]::MinValue
$maintenanceWasActive = $false
try {
    while ($true) {
        if (Test-Path -LiteralPath $MaintenanceFile) {
            if (-not $maintenanceWasActive) {
                Write-WatchdogLog "维护停止标记生效，正在停止程序。"
                $maintenanceWasActive = $true
            }
            if ($null -eq $managedProcess) {
                $ownerId = Get-ListenerProcessId
                if ($null -ne $ownerId) { $managedProcess = Get-ExpectedAppProcess $ownerId }
            }
            if ($null -ne $managedProcess) {
                Stop-AppProcess $managedProcess "维护停止"
                $managedProcess = $null
            }
            Start-Sleep -Seconds ([Math]::Max(1, $PollSeconds))
            continue
        }
        if ($maintenanceWasActive) {
            Write-WatchdogLog "维护停止标记已移除，恢复服务。"
            $maintenanceWasActive = $false
            $nextStartAt = [DateTime]::MinValue
        }

        if ($null -ne $managedProcess -and $managedProcess.HasExited) {
            Write-WatchdogLog ("程序异常退出 pid={0} exit={1}" -f $managedProcess.Id, $managedProcess.ExitCode)
            $managedProcess = $null
            $nextStartAt = [DateTime]::Now.AddSeconds($restartDelay)
            $restartDelay = [Math]::Min($MaxRestartDelaySeconds, $restartDelay * 2)
            $healthFailures = 0
        }

        $healthy = Test-AppHealth
        if ($null -ne $managedProcess) {
            if ($healthy) {
                $healthFailures = 0
                $restartDelay = [Math]::Max(1, $RestartDelaySeconds)
            } else {
                $healthFailures++
                if ($healthFailures -ge [Math]::Max(1, $FailureLimit)) {
                    Stop-AppProcess $managedProcess "连续 $healthFailures 次健康检查失败"
                    $managedProcess = $null
                    $healthFailures = 0
                    $nextStartAt = [DateTime]::Now.AddSeconds($restartDelay)
                    $restartDelay = [Math]::Min($MaxRestartDelaySeconds, $restartDelay * 2)
                }
            }
        } elseif ($healthy) {
            $ownerId = Get-ListenerProcessId
            $adopted = Get-ExpectedAppProcess $ownerId
            if ($null -ne $adopted) {
                $managedProcess = $adopted
                $healthFailures = 0
                $restartDelay = [Math]::Max(1, $RestartDelaySeconds)
                Write-WatchdogLog ("接管已运行的程序 pid={0}" -f $managedProcess.Id)
            } else {
                Write-WatchdogLog "健康接口响应，但端口进程不是本程序；为避免重复启动，暂不拉起。"
            }
        } else {
            $ownerId = Get-ListenerProcessId
            if ($null -ne $ownerId) {
                $staleApp = Get-ExpectedAppProcess $ownerId
                if ($null -ne $staleApp) {
                    $managedProcess = $staleApp
                    $healthFailures = [Math]::Max(0, $FailureLimit - 1)
                    Write-WatchdogLog ("发现本程序端口不健康 pid={0}" -f $ownerId)
                } else {
                    Write-WatchdogLog ("HTTP 端口 {0} 被其他进程 pid={1} 占用；不启动副本。" -f $HttpPort, $ownerId)
                }
            } elseif ([DateTime]::Now -ge $nextStartAt) {
                $managedProcess = Start-AppProcess
                if ($null -eq $managedProcess) {
                    $nextStartAt = [DateTime]::Now.AddSeconds($restartDelay)
                    $restartDelay = [Math]::Min($MaxRestartDelaySeconds, $restartDelay * 2)
                }
            }
        }
        Start-Sleep -Seconds ([Math]::Max(1, $PollSeconds))
    }
} finally {
    Write-WatchdogLog "看门狗退出。"
    $mutex.Dispose()
}
