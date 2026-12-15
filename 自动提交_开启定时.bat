@echo off
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
set "MIN=%~1"
if "%MIN%"=="" set "MIN=10"
set "TASK=DSH_Luowen_AutoCommit"
set "PY=python"
where python >nul 2>&1 || set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
schtasks /query /tn "%TASK%" >nul 2>&1 && (
  echo 已存在同名任务，先删除...
  schtasks /delete /tn "%TASK%" /f >nul
)
schtasks /create /tn "%TASK%" /tr "\"%PY%\" \"%~dp0交付\工具\auto_commit.py\" --quiet" /sc minute /mo %MIN% /f
if errorlevel 1 (
  echo [!] 创建计划任务失败
  pause
  exit /b 1
)
echo.
echo 已创建计划任务 %TASK%，每 %MIN% 分钟自动检查并提交推送。
echo 立即试跑一次...
schtasks /run /tn "%TASK%"
echo.
echo 查看日志: 交付\工具\auto_commit.log
pause
endlocal
