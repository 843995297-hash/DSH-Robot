[CmdletBinding()]
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$currentPrincipal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
$isAdministrator = $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$taskName = "LuoWenMeasurementWatchdog"
$scriptRoot = $PSScriptRoot
$projectRoot = $scriptRoot
$distributionRoot = $scriptRoot
if (Test-Path -LiteralPath (Join-Path $scriptRoot "luowen_ui.exe")) {
    $projectRoot = Split-Path -Parent $scriptRoot
} elseif (Test-Path -LiteralPath (Join-Path (Join-Path $scriptRoot "dist") "luowen_ui.exe")) {
    $distributionRoot = Join-Path $scriptRoot "dist"
} elseif ((Split-Path -Leaf $scriptRoot) -ieq "dist" -and (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $scriptRoot) "luowen_ui.py"))) {
    $projectRoot = Split-Path -Parent $scriptRoot
}
$watchdogPath = Join-Path $distributionRoot "luowen_watchdog.ps1"
$markerPath = Join-Path $distributionRoot ".luowen-maintenance.stop"
$logPath = Join-Path $distributionRoot ".luowen-watchdog.log"

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    }
    Write-Host "已移除计划任务：$taskName"
    exit 0
}
if (-not (Test-Path -LiteralPath $watchdogPath)) { throw "找不到看门狗脚本：$watchdogPath" }

$exePath = Join-Path $distributionRoot "luowen_ui.exe"
if (Test-Path -LiteralPath $exePath) {
    $appPath = $exePath
    $appScriptPath = ""
    $workingDirectory = Split-Path -Parent $exePath
    $settingsPath = Join-Path $workingDirectory "ui_settings.json"
} else {
    $python = Get-Command python.exe -ErrorAction Stop
    $appPath = $python.Source
    $appScriptPath = Join-Path $projectRoot "luowen_ui.py"
    $workingDirectory = $projectRoot
    $settingsPath = Join-Path $projectRoot "ui_settings.json"
}
if (-not (Test-Path -LiteralPath $settingsPath)) { throw "找不到程序设置：$settingsPath" }
$settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
$udpPort = [int]$settings.network.'udp.bind_port'

function Quote-TaskArgument([string]$Value) {
    if ($Value -match '"') { throw "Embedded quotes are not supported in task arguments" }
    if ($Value -match '\s') { return '"' + $Value + '"' }
    return $Value
}

$watchdogArguments = @(
    "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
    "-File", $watchdogPath,
    "-AppPath", $appPath,
    "-HostAddress", "127.0.0.1",
    "-HttpPort", "8765",
    "-UdpPort", [string]$udpPort,
    "-SettingsPath", $settingsPath,
    "-WorkingDirectory", $workingDirectory,
    "-MaintenanceFile", $markerPath,
    "-LogPath", $logPath
)
if ($appScriptPath) { $watchdogArguments += @("-AppScriptPath", $appScriptPath) }
$watchdogArgumentLine = ($watchdogArguments | ForEach-Object { Quote-TaskArgument ([string]$_) }) -join " "
$powerShellExe = Join-Path $PSHOME "powershell.exe"
$action = New-ScheduledTaskAction -Execute $powerShellExe -Argument $watchdogArgumentLine -WorkingDirectory $workingDirectory
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$settingsSet = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
}

$registeredMode = "AtStartup (S4U)"
try {
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType S4U -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settingsSet -Description "Start and supervise the LuoWen measurement service." -Force | Out-Null
} catch {
    $bootError = $_.Exception.Message
    if ($isAdministrator) {
        $retainedTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($null -ne $retainedTask) { Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }
        throw "管理员开机启动任务注册失败；不会静默改为登录启动。请检查任务计划程序权限或策略后重试。原因：$bootError"
    }
    Write-Host "开机前台启动任务无法注册，改用当前用户登录时启动：$bootError"
    $registeredMode = "AtLogOn (current user)"
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settingsSet -Description "Start and supervise the LuoWen measurement service." -Force | Out-Null
}
$registeredTask = Get-ScheduledTask -TaskName $taskName
$actualTrigger = [string]$registeredTask.Triggers[0].CimClass.CimClassName
if ($registeredMode -like "AtStartup*" -and $actualTrigger -ne "MSFT_TaskBootTrigger") { throw "开机触发器校验失败：$actualTrigger" }
if ($registeredMode -like "AtLogOn*" -and $actualTrigger -ne "MSFT_TaskLogonTrigger") { throw "登录触发器校验失败：$actualTrigger" }
Start-ScheduledTask -TaskName $taskName
Write-Host "计划任务已安装并启动：$taskName"
Write-Host "触发方式：$registeredMode"
Write-Host "程序：$appPath"
Write-Host "HTTP：127.0.0.1:8765；PLC UDP：$udpPort"
Write-Host "维护停止文件：$markerPath"
Write-Host "运行日志：$logPath"
