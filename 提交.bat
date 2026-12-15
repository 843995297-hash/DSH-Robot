@echo off
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
set "PY=python"
where python >nul 2>&1 || set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
"%PY%" "交付\工具\auto_commit.py" %*
set RC=%ERRORLEVEL%
if not %RC%==0 echo [!] 提交失败，退出码 %RC%
if "%~1"=="" timeout /t 3 >nul
endlocal & exit /b %RC%
