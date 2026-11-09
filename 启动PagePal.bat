@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PagePal 服务 (127.0.0.1:8300)

set "PY=C:\Users\85984\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%PY%" set "PY=python"

echo ============================================
echo   PagePal 正在启动...
echo   地址: http://127.0.0.1:8300/
echo   演示口令见 .env 里的 DEMO_PASSWORD
echo   关掉这个窗口 = 停止服务
echo ============================================
echo.

"%PY%" -m uvicorn backend.app:app --host 127.0.0.1 --port 8300

echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
