# PagePal 云服务器部署指南

目标：把 PagePal 跑在自己的云服务器上，任何人访问 `http://服务器IP:8300` 输一次口令就能用，**国内直连、不需要 VPN、不用别的电脑装环境**。

整个过程约 40 分钟，其中买服务器 5 分钟、等依赖安装 10 分钟。

---

## 一、买服务器

| 项目 | 选什么 |
| --- | --- |
| 平台 | 腾讯云「轻量应用服务器」或 阿里云「轻量应用服务器」（哪个有学生优惠买哪个） |
| 配置 | **2 核 4G**（4G 内存是硬要求，RapidOCR + ffmpeg 合成吃内存；2G 会很勉强） |
| 系统镜像 | **Ubuntu 22.04 LTS** 或 **Ubuntu 24.04 LTS**（不要选 CentOS / Debian 老版本，脚本按 Ubuntu 写的） |
| 带宽 | 3M 以上（demo 页图几 MB，够用） |
| 时长 | 一年最划算；比赛演示用 1 个月也行 |

买完在控制台记下：**公网 IP**、**root 密码**（或绑好 SSH 密钥）。

---

## 二、本地打包

在项目根目录（`pagepal`）执行：

```powershell
cd C:\Users\85984\WorkBuddy\2026-10-30-13-31-04\pagepal
python deploy\make_deploy_zip.py
```

产物是 `pagepal-deploy-YYYYMMDD.zip`（约 60~85MB，含 demo 绘本页图、成片视频、书架数据）。

> 默认**不打包 `.env`**（里面是 API 密钥），密钥单独传，避免压缩包被误传出去。

---

## 三、上传到服务器

Windows PowerShell 自带 `scp`，直接执行（把 `服务器IP` 换掉，会提示输 root 密码）：

```powershell
cd C:\Users\85984\WorkBuddy\2026-10-30-13-31-04\pagepal

# 1. 传部署包
scp pagepal-deploy-*.zip root@服务器IP:/opt/

# 2. 在服务器上解压
ssh root@服务器IP "cd /opt && unzip -q pagepal-deploy-*.zip -d pagepal"

# 3. 单独传密钥文件
scp .env root@服务器IP:/opt/pagepal/.env
```

如果 `scp` 报错连不上，用云控制台自带的「文件上传 / 远程连接」也能传。

---

## 四、一键部署

```powershell
ssh root@服务器IP "cd /opt/pagepal && bash deploy/server_setup.sh"
```

脚本会自动完成：
- 装系统依赖（python3-venv、ffmpeg、unzip）
- 建虚拟环境、装 `requirements.txt` 里的全部依赖
- 注册 systemd 服务 `pagepal`（**开机自启、崩溃自动重启**）
- 健康检查并打印访问地址

看到 `部署成功！服务已在 8300 端口运行` 就成了。

---

## 五、放行端口（必做，否则打不开）

在云控制台 → 该服务器 → **防火墙 / 安全组** → 添加规则：

| 协议 | 端口 | 来源 |
| --- | --- | --- |
| TCP | 8300 | 0.0.0.0/0（全部） |

服务器本地如果开了 ufw，也执行一下：

```bash
ufw allow 8300/tcp
```

---

## 六、打开使用

浏览器访问：

```
http://服务器IP:8300
```

会先看到咕咕的口令页，输入 `gugu2026`（改口令就改 `.env` 里的 `DEMO_PASSWORD`，然后 `systemctl restart pagepal`）。

进去后：书架 → 选《月亮船》→ 翻页 / 问问题 / 听朗读，全部在服务器上跑，任何人的电脑打开都能用。

---

## 七、可选：绑域名 + HTTPS

想要 `https://pagepal.你的域名.com` 这种更像产品的地址：

1. 域名解析：加一条 A 记录指向服务器 IP；
2. 服务器上装 nginx：

```bash
apt install -y nginx
cp /opt/pagepal/deploy/nginx-pagepal.conf /etc/nginx/sites-available/pagepal
nano /etc/nginx/sites-available/pagepal     # 把 server_name 换成你的域名
ln -s /etc/nginx/sites-available/pagepal /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
```

3. 免费证书（自动配好 HTTPS 并跳转）：

```bash
apt install -y certbot python3-certbot-nginx
certbot --nginx -d pagepal.你的域名.com
```

> 国内服务器绑域名需要域名**已完成 ICP 备案**，否则 80/443 会被拦。只想演示的话用 IP:8300 就够了。

---

## 八、日常运维

```bash
systemctl status pagepal        # 运行状态
systemctl restart pagepal       # 改完 .env 或代码后重启
journalctl -u pagepal -f        # 实时日志（报错看这里）
```

更新代码：改完本地重新打包 → 上传解压覆盖 → `systemctl restart pagepal`。注意 `.env`、`output/`、`data/` 是线上数据，覆盖前想保留就先备份。

---

## 九、常见问题

**1. 打不开、浏览器一直转圈**
安全组没放行 8300（90% 是这个）。先在服务器上 `curl -I http://127.0.0.1:8300` 确认服务活着，再查安全组。

**2. 依赖装到一半内存不足被杀**
换 4G 配置；或临时加 swap：
```bash
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
```

**3. pip 安装很慢**
```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

**4. 点画面识别不准**
`.env` 里 `DETECTION_URL` 若指向你本机的检测服务，服务器上访问不到，会自动走内置 OpenCV 检测（效果略降但可用）。演示时以服务端检测为准。

**5. 音频/视频播放不了**
确认 `ffmpeg` 装了：`ffmpeg -version`。脚本里已经装过，若手动跳过则补一句 `apt install -y ffmpeg`。

**6. 想省钱先试跑**
按量计费开 1 小时测通，再决定是否包月；测完记得关机/退订，避免继续计费。
