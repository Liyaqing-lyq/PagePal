#!/usr/bin/env bash
# PagePal 服务器体检脚本
# 用法：bash check_server.sh
# 目的：一次性查清能不能跑 PagePal（系统/内存/Python/权限/端口/已有服务/公网入口）
# 只读操作，不改任何系统配置。

echo "=================================================="
echo " PagePal 服务器体检报告   $(date '+%Y-%m-%d %H:%M:%S')"
echo "=================================================="

sec() { echo; echo "---- $1 ----"; }
ok()  { echo "  [OK]   $1"; }
warn(){ echo "  [注意] $1"; }
bad() { echo "  [不行] $1"; }

# ---------- 1. 系统 ----------
sec "1. 操作系统"
if [ -f /etc/os-release ]; then
  . /etc/os-release
  echo "  发行版: ${PRETTY_NAME:-$NAME $VERSION}"
  echo "  内核  : $(uname -r)"
  echo "  架构  : $(uname -m)"
  case "$ID" in
    ubuntu|debian) ok "Debian 系，server_setup.sh 可直接用" ;;
    centos|rhel|rocky|almalinux|fedora) warn "RPM 系，apt 命令要换成 dnf/yum（跟我说，我改脚本）" ;;
    *) warn "非主流发行版（$ID），可能需要手动装依赖" ;;
  esac
else
  warn "读不到 /etc/os-release，可能是精简容器"
fi

# ---------- 2. 硬件 ----------
sec "2. CPU / 内存 / 磁盘"
echo "  CPU 核数: $(nproc)"
mem_mb=$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null)
swap_mb=$(awk '/SwapTotal/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null)
echo "  内存    : ${mem_mb} MB     Swap: ${swap_mb} MB"
if [ "${mem_mb:-0}" -ge 3500 ]; then
  ok "内存 >= 4G，跑 OCR + ffmpeg 没问题"
elif [ "${mem_mb:-0}" -ge 1800 ]; then
  warn "内存约 ${mem_mb}MB（2G 档），能跑但导入绘本/转码时容易 OOM，建议加 swap"
  [ "${swap_mb:-0}" -lt 1024 ] && warn "当前 swap 不足 1G，建议：sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile"
else
  bad "内存不足 2G，不建议用"
fi
echo "  磁盘使用: $(df -h / | awk 'NR==2{print $3"/"$2" (已用 "$5")"}')"
echo "  磁盘剩余: $(df -h / | awk 'NR==2{print $4}')"
disk_avail_gb=$(df -BG / | awk 'NR==2{gsub("G","",$4); print $4}')
[ "${disk_avail_gb:-0}" -lt 5 ] && warn "剩余空间不足 5G（部署包 + 视频约占 1G，还要留运行空间）"

# ---------- 3. Python ----------
sec "3. Python 环境"
found_py=0
for p in python3.12 python3.11 python3.10 python3 python; do
  if command -v $p >/dev/null 2>&1; then
    v=$($p -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
    echo "  $p -> $v  ($(command -v $p))"
    found_py=1
  fi
done
[ "$found_py" = "0" ] && bad "没装 Python3，需要先 apt install python3 python3-venv python3-pip"
command -v pip3 >/dev/null 2>&1 && echo "  pip3: $(pip3 --version 2>/dev/null | cut -d' ' -f1-3)" || warn "没装 pip3"
python3 -c "import venv" 2>/dev/null && ok "venv 可用" || warn "python3-venv 未安装：apt install python3-venv"

# ---------- 4. 权限 ----------
sec "4. 权限"
echo "  当前用户: $(whoami)  (uid=$(id -u))"
if [ "$(id -u)" = "0" ]; then
  ok "root 权限，可直接部署"
elif sudo -n true 2>/dev/null; then
  ok "有免密 sudo"
elif sudo -v 2>/dev/null; then
  ok "有 sudo（需要输密码）"
else
  bad "没有 root / sudo，装系统依赖和 systemd 服务都做不了"
fi

# ---------- 5. 端口占用 ----------
sec "5. 端口占用（PagePal 默认用 8300）"
PORT_TOOL=""
command -v ss >/dev/null 2>&1 && PORT_TOOL="ss" || { command -v netstat >/dev/null 2>&1 && PORT_TOOL="netstat"; }
if [ -n "$PORT_TOOL" ]; then
  echo "  监听中的端口："
  if [ "$PORT_TOOL" = "ss" ]; then
    ss -tlnp 2>/dev/null | awk 'NR>1{print "    "$4"  "$6}' | sort -u | head -20
  else
    netstat -tlnp 2>/dev/null | awk 'NR>2{print "    "$4"  "$7}' | sort -u | head -20
  fi
  if [ "$PORT_TOOL" = "ss" ]; then
    ss -tln 2>/dev/null | grep -q ':8300 ' && bad "8300 已被占用，需要换端口" || ok "8300 空闲"
    ss -tln 2>/dev/null | grep -q ':80 ' && warn "80 被占用（多半是已有 nginx/apache，共存配置需小心）"
  fi
else
  warn "没有 ss/netstat，无法查端口"
fi

# ---------- 6. 已有服务 ----------
sec "6. 已有 Web 服务（避免打架）"
for s in nginx apache2 httpd docker; do
  if command -v $s >/dev/null 2>&1; then
    st=$(systemctl is-active $s 2>/dev/null || echo "unknown")
    echo "  $s: 已安装，状态=$st"
  fi
done
if command -v nginx >/dev/null 2>&1; then
  echo "  现有站点："
  ls /etc/nginx/sites-enabled/ 2>/dev/null | sed 's/^/    /'
  echo "  现有站点数量: $(ls /etc/nginx/sites-enabled/ 2>/dev/null | wc -l)"
fi
command -v docker >/dev/null 2>&1 && { echo "  运行中的容器："; docker ps --format '    {{.Names}}  {{.Image}}  {{.Ports}}' 2>/dev/null | head; }

# ---------- 7. 网络 / 公网入口 ----------
sec "7. 网络与公网可达性"
echo "  本机网卡 IP："
(ip -4 addr show 2>/dev/null || ifconfig 2>/dev/null) | grep -oP 'inet \K[\d.]+' | grep -v '^127\.' | sed 's/^/    /'
pub=$(curl -s --max-time 6 https://api.ipify.org 2>/dev/null || curl -s --max-time 6 http://ifconfig.me 2>/dev/null)
if [ -n "$pub" ]; then
  echo "  出口公网 IP: $pub"
  local_ips=$((ip -4 addr show 2>/dev/null) | grep -oP 'inet \K[\d.]+')
  if echo "$local_ips" | grep -qx "$pub"; then
    ok "网卡上就有公网 IP（云服务器/独立主机，外部可直接访问）"
  else
    warn "公网 IP 不在本机网卡上 —— 处于 NAT/内网，必须有人在网关做端口映射，否则外部打不开"
  fi
else
  warn "取不到公网 IP（可能无外网出口，或需要代理）"
fi
echo "  出网测试（装依赖必需）："
curl -s -o /dev/null --max-time 8 -w "    pypi.org -> %{http_code}\n" https://pypi.org/simple/ || warn "    pypi 不通，pip 装不了依赖"
curl -s -o /dev/null --max-time 8 -w "    api.siliconflow.cn -> %{http_code}\n" https://api.siliconflow.cn 2>/dev/null || warn "    硅基流动 API 不通（问答/朗读/生图都会失效）"

# ---------- 8. 防火墙 ----------
sec "8. 防火墙"
if command -v ufw >/dev/null 2>&1; then
  echo "  ufw: $(ufw status 2>/dev/null | head -1)"
  ufw status 2>/dev/null | grep -E '8300|80 |443' | sed 's/^/    /'
elif command -v firewall-cmd >/dev/null 2>&1; then
  echo "  firewalld: $(firewall-cmd --state 2>/dev/null)"
else
  echo "  未检测到 ufw/firewalld（云厂商安全组仍需单独放行端口）"
fi

# ---------- 9. 时间/时区 ----------
sec "9. 时区"
echo "  $(timedatectl 2>/dev/null | grep -i 'time zone' || date)"

echo
echo "=================================================="
echo " 体检结束。把以上输出整段发给我即可。"
echo "=================================================="
