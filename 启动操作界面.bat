@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title 螺纹检测 - 操作界面

rem ============================================================
rem  用途：双击启动浏览器操作界面
rem  说明：默认只监听本机 127.0.0.1:8765，自动打开浏览器；
rem        端口被占用会自动 +1 重试并在窗口里说明实际端口。
rem  要允许同网段其他电脑访问：把下面的 HOST 改成 0.0.0.0
rem
rem  两个坑（已在本脚本里规避）：
rem  1) 探测解释器不能只看 errorlevel —— 损坏的 venv python 会崩溃
rem     打印 Traceback 但仍返回 0，所以改为校验它能否真正打印出
rem     标记字符串 PYPROBE_OK。
rem  2) 不要设 PYTHONIOENCODING=utf-8 —— 本窗口已 chcp 936，
rem     Python 输出走 cp936 才能正常显示中文；强行设 utf-8 反而乱码。
rem ============================================================

cd /d "%~dp0"

set "HOST=127.0.0.1"
set "PORT=8765"
set "PY="

if not exist "luowen_ui.py" (
    echo.
    echo [错误] 当前目录下找不到 luowen_ui.py。
    echo 请把本 bat 放在程序根目录（与 luowen_ui.py 同级）再运行。
    echo 当前目录：%CD%
    echo.
    pause
    exit /b 1
)

rem ---- 候选 1：项目自带解释器 ----
if exist "%~dp0venv\Scripts\python.exe" (
    "%~dp0venv\Scripts\python.exe" -c "import sys;sys.stdout.write('PYPROBE_OK')" 2>nul | findstr /c:"PYPROBE_OK" >nul
    if not errorlevel 1 set "PY=%~dp0venv\Scripts\python.exe"
)

rem ---- 候选 2：PATH 里的 python ----
if not defined PY (
    python -c "import sys;sys.stdout.write('PYPROBE_OK')" 2>nul | findstr /c:"PYPROBE_OK" >nul
    if not errorlevel 1 set "PY=python"
)

rem ---- 候选 3：py 启动器 ----
if not defined PY (
    py -3 -c "import sys;sys.stdout.write('PYPROBE_OK')" 2>nul | findstr /c:"PYPROBE_OK" >nul
    if not errorlevel 1 set "PY=py -3"
)

if not defined PY (
    echo.
    echo [错误] 没有找到可用的 Python 解释器。
    echo.
    echo 已尝试：
    echo   1^) %~dp0venv\Scripts\python.exe
    echo   2^) python
    echo   3^) py -3
    echo.
    echo 若项目自带的 venv 已损坏（提示 No module named 'encodings'），
    echo 请安装 Python 3.6 及以上，或把可用的 python 加入 PATH。
    echo.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   螺纹检测 · 操作界面
echo   解释器：%PY%
echo   监听地址：%HOST%:%PORT%
echo   浏览器会自动打开；关掉这个窗口即停止服务。
echo ============================================================
echo.

%PY% luowen_ui.py --host %HOST% --port %PORT%
set "RC=%errorlevel%"

echo.
if not "%RC%"=="0" (
    echo [服务异常退出] 退出码 %RC%，请把上面的报错内容截图反馈。
) else (
    echo 服务已退出。
)
pause
