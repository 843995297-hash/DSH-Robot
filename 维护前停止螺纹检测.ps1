[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$HttpPort = 8765,
    [ValidateRange(1, 300)]
    [int]$TimeoutSeconds = 60
)

$ErrorActionPreference = "Stop"
$markerPath = Join-Path $PSScriptRoot ".luowen-maintenance.stop"
[IO.File]::WriteAllText($markerPath, (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已请求看门狗停止检测程序，正在等待 HTTP 端口 $HttpPort 释放……"

$deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
while ([DateTime]::UtcNow -lt $deadline) {
    $listener = Get-NetTCPConnection -LocalPort $HttpPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $listener) {
        Write-Host "检测服务已停止，维护停止标记已保留；现在可以安全修改代码或配置。"
        exit 0
    }
    Start-Sleep -Milliseconds 500
}

throw "等待服务停止超时（HTTP $HttpPort 仍在监听）。维护标记已保留；请检查看门狗日志，确认服务停止前不要替换文件。"
