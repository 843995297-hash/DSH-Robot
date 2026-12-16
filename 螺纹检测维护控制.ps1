[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("stop", "resume")]
    [string]$Action
)

$markerPath = Join-Path $PSScriptRoot ".luowen-maintenance.stop"
if ($Action -eq "stop") {
    [IO.File]::WriteAllText($markerPath, (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
    Write-Host "维护停止标记已创建；看门狗会停止程序并等待标记移除。"
} else {
    Remove-Item -LiteralPath $markerPath -Force -ErrorAction SilentlyContinue
    Write-Host "维护停止标记已移除；看门狗会自动恢复程序。"
}
