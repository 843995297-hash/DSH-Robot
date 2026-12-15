@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================================
echo  Luowen UI - build single-file EXE
echo  Output: dist\luowen_ui.exe
echo ============================================================
echo.

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (
    where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
    echo [ERROR] python not found in PATH.
    echo         Install Python 3 with "Add Python to PATH", then reopen this window.
    pause
    exit /b 1
)
echo [1/4] Interpreter: %PY%
%PY% -c "import sys;print('      Python',sys.version.split()[0])"
if errorlevel 1 (
    echo [ERROR] this python cannot run. Try another one.
    pause
    exit /b 1
)

%PY% -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [2/4] PyInstaller missing, installing...
    %PY% -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] pip install pyinstaller failed.
        pause
        exit /b 1
    )
) else (
    echo [2/4] PyInstaller ready
)

echo [3/4] Stopping old luowen_ui.exe ...
taskkill /F /T /IM luowen_ui.exe >nul 2>nul
set /a WAIT=0
:LOCKWAIT
if not exist "dist\luowen_ui.exe" goto BUILD
ren "dist\luowen_ui.exe" "luowen_ui.exe.old" >nul 2>nul
if errorlevel 1 (
    set /a WAIT+=1
    if !WAIT! GEQ 20 (
        echo [ERROR] dist\luowen_ui.exe still in use. Close it manually and retry.
        pause
        exit /b 1
    )
    timeout /t 1 >nul
    goto LOCKWAIT
)
del /f /q "dist\luowen_ui.exe.old" >nul 2>nul

:BUILD
echo [4/4] Building (1-3 minutes, do not close this window) ...
echo.
%PY% build_exe.py %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo ============================================================
    echo  BUILD FAILED, exit code %RC%
    echo  Copy the error text above.
    echo ============================================================
    pause
    exit /b %RC%
)

echo ============================================================
echo  BUILD OK
echo  Output : %~dp0dist\luowen_ui.exe
echo  Launch : run dist\启动操作界面_EXE.bat
echo ============================================================
echo.
echo To run the full acceptance too:
echo    %PY% build_exe.py --verify
echo.
pause
endlocal
