@echo off
chcp 65001 >nul
rem ============================================================
rem  注册 Windows 计划任务：每天定时运行 Trae 签到脚本
rem  用法：右键"以管理员身份运行"，或改下面的 TASK_TIME 再运行
rem  删除任务：schtasks /Delete /TN TraeAutoCheckin /F
rem ============================================================

rem 签到时间，24 小时制（HH:MM）
set TASK_TIME=09:30

set SCRIPT_DIR=%~dp0
set TASK_NAME=TraeAutoCheckin

rem 优先用 pythonw（无黑色控制台窗口），找不到再退回 python
for /f "delims=" %%i in ('where pythonw 2^>nul') do (
    set PYTHON_EXE=%%i
    goto :found
)
for /f "delims=" %%i in ('where python') do (
    set PYTHON_EXE=%%i
    goto :found
)
echo [错误] 未找到 python，请先安装并加入 PATH
pause
exit /b 1

:found
echo 计划任务：%TASK_NAME%  每天 %TASK_TIME% 运行
echo Python  ：%PYTHON_EXE%
echo 脚本    ：%SCRIPT_DIR%trae_gui_checkin.py

set TR="\"%PYTHON_EXE%\" \"%SCRIPT_DIR%trae_gui_checkin.py\""
schtasks /Create /F /TN %TASK_NAME% /SC DAILY /ST %TASK_TIME% /TR %TR%
if errorlevel 1 (
    echo [失败] 注册未成功，请以管理员身份重试，或手动在任务计划程序里创建
) else (
    echo [完成] 已注册！注意：任务默认"只在用户登录时运行"，请勿锁屏注销。
    echo        手动试跑：schtasks /Run /TN TraeAutoCheckin
)
pause
