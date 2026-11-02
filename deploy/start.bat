@echo off
rem 一键启动（Windows）：装依赖 - 起服务
cd /d %~dp0..
if not exist .venv (
  python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -r requirements.txt
if exist deploy\.env (
  for /f "usebackq eol=# tokens=*" %%i in ("deploy\.env") do set %%i
)
uvicorn backend.app:app --host 0.0.0.0 --port 5000
