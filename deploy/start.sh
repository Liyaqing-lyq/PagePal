#!/usr/bin/env bash
# 一键启动：装依赖 -> 起服务
set -e
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  python -m venv .venv
fi
source .venv/bin/activate
pip install -r requirements.txt

if [ -f deploy/.env ]; then
  set -a; source deploy/.env; set +a
fi

uvicorn backend.app:app --host 0.0.0.0 --port 5000
