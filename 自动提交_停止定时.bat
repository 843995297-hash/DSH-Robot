@echo off
setlocal
set "TASK=DSH_Luowen_AutoCommit"
schtasks /delete /tn "%TASK%" /f
if errorlevel 1 (echo [!] 任务不存在或删除失败) else (echo 已删除计划任务 %TASK%)
pause
endlocal
