#!/usr/bin/env bash
# PagePal 云服务器一键部署（Ubuntu 20.04 / 22.04 / 24.04）
# 用法：把项目解压到服务器任意目录（建议 /opt/pagepal），再执行
#       bash deploy/server_setup.sh
# 做的事：装系统依赖 -> 建 venv -> 装依赖 -> 注册 systemd 服务 -> 健康检查
set -e

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

echo "==> 应用目录: $APP_DIR"

# 1. 系统依赖
if command -v apt-get >/dev/null; then
  apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip ffmpeg unzip curl
fi

# 2. Python 版本检查（3.10+）
PYVER=$(python3 -c 'import sys; print("%d%02d" % sys.version_info[:2])')
if [ "$PYVER" -lt 310 ]; then
  echo "!! Python 3.10+ 才能跑本项目，当前 $(python3 --version)。"
  echo "   建议 Ubuntu 22.04/24.04 镜像，或自行安装新版 Python 后重试。"
  exit 1
fi

# 3. 虚拟环境 + 依赖
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -U pip -q
pip install -r requirements.txt -q

# 4. 检查 .env（密钥文件，不含在压缩包里，需单独上传）
if [ ! -f .env ]; then
  echo "!! 项目根目录缺少 .env（API 密钥配置）。"
  echo "   先把本地的 .env 上传到 $APP_DIR/.env 再重跑本脚本。"
  echo "   格式参考 deploy/env.example"
  exit 1
fi

# 5. 注册 systemd 常驻服务（开机自启 + 崩溃自动拉起）
cat > /tmp/pagepal.service <<EOF
[Unit]
Description=PagePal 绘本智伴
After=network.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -m uvicorn backend.app:app --host 0.0.0.0 --port 8300
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
install -m 644 /tmp/pagepal.service /etc/systemd/system/pagepal.service
systemctl daemon-reload
systemctl enable pagepal >/dev/null 2>&1 || true
systemctl restart pagepal

# 6. 健康检查（口令门开着，401 也算活着）
sleep 5
CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8300/ || true)
if [ "$CODE" = "200" ] || [ "$CODE" = "401" ]; then
  echo ""
  echo "=============================================="
  echo "  部署成功！服务已在 8300 端口运行"
  echo "  访问地址: http://服务器公网IP:8300"
  echo "  演示口令: 看 .env 里的 DEMO_PASSWORD"
  echo "=============================================="
  echo "常用命令："
  echo "  systemctl status pagepal      # 看运行状态"
  echo "  journalctl -u pagepal -f       # 看实时日志"
  echo "  systemctl restart pagepal     # 重启服务"
  echo ""
  echo "别忘了：云控制台安全组放行 8300 端口（TCP）"
else
  echo "!! 服务没起来（HTTP $CODE），看日志：journalctl -u pagepal -n 50"
  exit 1
fi
