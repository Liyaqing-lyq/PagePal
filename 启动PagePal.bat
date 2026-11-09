@echo off
chcp 936 >nul
cd /d "%~dp0"
title PagePal 服务 (127.0.0.1:8300)

set "PY=C://Users//85984//.workbuddy//binaries//python//versions//3.13.12//python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -c "import uvicorn" >nul 2>&1
if errorlevel 1 goto nodeps

echo ============================================
echo   PagePal 正在启动...
echo   解释器: %PY%
echo   地址:   http://127.0.0.1:8300/
echo   口令:   见 .env 里的 DEMO_PASSWORD
echo   关掉这个窗口 = 停止服务
echo ============================================
echo.

"%PY%" -m uvicorn backend.app:app --host 127.0.0.1 --port 8300

echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
exit /b 0

:nodeps
echo [X] 这个解释器跑不了 PagePal: %PY%
echo.
echo     原因是依赖没装在这个 Python 里。Windows 自带的 Python 3.11 没有 uvicorn，
echo     所以直接敲 python -m uvicorn 会报 No module named uvicorn。
echo.
echo     两个办法，任选其一:
echo       1) 给这个 Python 装依赖:
echo          "%PY%" -m pip install -r requirements.txt
echo       2) 换回项目解释器（推荐，依赖已就绪）:
echo          C://Users//85984//.workbuddy//binaries//python//versions//3.13.12//python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8300
echo.
pause
exit /b 1
