@echo off
chcp 936 >nul
setlocal
title 螺纹检测 - 离线复现单个 CSV

rem ============================================================
rem  用途：拿一份本地 CSV 跑一遍测量，看当时这一件的数值是什么。
rem        不连控制器、不走网络、不写 Excel、不画图。
rem  用法一：把 CSV 文件拖到本 bat 图标上
rem  用法二：双击本 bat，再粘贴 CSV 完整路径回车
rem ============================================================

set "ROOT=%~dp0..\.."
set "CSV=%~1"

if not defined CSV goto ASK
goto CHECK

:ASK
echo 请把 CSV 文件拖到本窗口，或粘贴完整路径后回车：
set /p CSV=^> 

:CHECK
if not defined CSV goto NOFILE
if not exist "%CSV%" goto NOFILE

echo.
echo 数据文件: %CSV%
echo ------------------------------------------------------------

if exist "%ROOT%\main.py" goto RUNPY
if exist "%ROOT%\dist\main.exe" goto RUNEXE
echo [错误] 既找不到 main.py，也找不到 dist\main.exe
goto END

:RUNPY
python "%ROOT%\main.py" --replay "%CSV%"
goto END

:RUNEXE
echo 注意：exe 需为 2026-11-02 之后重新打包的版本才支持 --replay
"%ROOT%\dist\main.exe" --replay "%CSV%"
goto END

:NOFILE
echo.
echo [错误] 文件不存在或路径为空：%CSV%
echo 提示：路径含空格时不要自己加英文双引号，直接拖拽即可。

:END
echo.
echo 退出码 %ERRORLEVEL%
pause
