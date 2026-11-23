@echo off
chcp 936 >nul
cd /d "%~dp0"
title PagePal 本地服务 (127.0.0.1:8300)

rem 优先用项目自带虚拟环境（最稳，不受 WorkBuddy 升级影响）
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=C:/Users/85984/.workbuddy/binaries/python/versions/3.13.12/python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -c "import uvicorn" >nul 2>&1
if errorlevel 1 goto nodeps

echo ============================================
echo   PagePal 正在启动...
echo   解释器: %PY%
echo   地址:   http://127.0.0.1:8300/
echo   口令:   见 .env 里的 DEMO_PASSWORD
echo   关闭本窗口 = 停止服务
echo ============================================
echo.

"%PY%" -m uvicorn backend.app:app --host 127.0.0.1 --port 8300

echo.
echo 服务已停止。
pause >nul
exit /b 0

:nodeps
echo [X] 找不到可用的 Python 环境: %PY%
echo.
echo   备选方案 —— 用项目虚拟环境启动:
echo     .venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8300
echo.
echo   如果虚拟环境缺依赖:
echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
pause
exit /b 1
