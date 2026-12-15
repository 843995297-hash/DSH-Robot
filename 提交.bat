@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "交付\工具\auto_commit.py" %*
if errorlevel 1 (
  echo.
  echo [!] 提交失败，退出码 %errorlevel%
)
if "%~1"=="" timeout /t 3 >nul
