# 阿里云 ECS 一键部署与全自动同步指南

本文档面向「**全放阿里云自动跑、个人电脑+手机随时看**」场景，采用三容器隔离架构：

- **`bruce-web`**：FastAPI + React/ECharts 网页看板，**只读**挂载 `bruce_serve.duckdb`，**不挂载任何同花顺 API Key**，内置密码登录保护。
- **`bruce-scheduler`**：独立后台定时同步容器（周一至周五 16:30 日频同步盘面/期货/期权/宽基 ETF/港股、周六 10:00 宏观、每月 1/15/28 日 10:30 全量估值与国家队），同步计算完成后显式执行 `bruce publish-web` 将 `bruce.duckdb` 原子复制为 `bruce_serve.duckdb`，与网页读取彻底零锁冲突。
- **`bruce-caddy`**：反向代理，支持先用阿里云公网 IP 访问，备案域名后一行切换自动 HTTPS。

---

## 一、推荐服务器配置

- **机型**：阿里云 ECS 或轻量应用服务器，**2 核 4G 内存、40G SSD 硬盘**（系统选 **Ubuntu 22.04 / 24.04 LTS**，地域选国内如杭州/上海/北京即可）。
- **安全组 / 防火墙**：
  - 放行 `22`（SSH）和 `80`（HTTP）；绑定域名后放行 `443`（HTTPS）。
  - 如果只给自己看且有固定常用网段，建议在阿里云安全组里顺手限制访问来源，或在 `.env` 设置强密码。

---

## 二、在阿里云服务器上安装 Docker

SSH 登录阿里云服务器后执行：

```bash
curl -fsSL https://get.docker.com | sh
sudo systemctl enable --now docker
docker compose version
```

创建部署目录：

```bash
sudo mkdir -p /opt/bruce-observer /opt/bruce-data/hithink-app/data /opt/bruce-data/hithink-auth
sudo chown -R $USER:$USER /opt/bruce-observer /opt/bruce-data
```

---

## 三、从本机 Mac 迁移代码与 10 年历史库（免重拉数据）

在你的 **Mac 本机终端**执行（把 `<ECS_IP>` 换成你的阿里云公网 IP）：

```bash
# 1. 上传项目代码（不含 .venv / node_modules / 本地缓存）
rsync -avz --exclude '.venv' --exclude 'web/node_modules' --exclude 'web/dist' \
  --exclude 'data/cache' --exclude 'output' \
  /Volumes/External/code/analysis_A/bruce-observer/ \
  root@<ECS_IP>:/opt/bruce-observer/

# 2. 上传当前 25MB 业务分析库
rsync -avz --progress \
  /Volumes/External/code/analysis_A/bruce-observer/data/bruce.duckdb \
  root@<ECS_IP>:/opt/bruce-observer/data/

# 3. 上传已下载好的 10 年全市场 A 股库（779MB）与同花顺凭据
rsync -avz --progress \
  "/Users/zhangtc/Library/Application Support/hithink-finance/data/market.duckdb" \
  root@<ECS_IP>:/opt/bruce-data/hithink-app/data/

rsync -avz \
  "/Users/zhangtc/Library/Application Support/hithink-finance/credentials.env" \
  root@<ECS_IP>:/opt/bruce-data/hithink-app/

# 4. 上传同花顺 CLI 登录态目录（用于 hithink-finance data sync）
rsync -avz \
  /Users/zhangtc/.hithink-finance/ \
  root@<ECS_IP>:/opt/bruce-data/hithink-auth/
```

---

## 四、配置访问密码并一键启动

回到 **阿里云服务器终端**：

```bash
# 锁紧凭据文件权限
chmod 600 /opt/bruce-data/hithink-app/credentials.env

cd /opt/bruce-observer
cp deploy/env.example .env

# 生成随机会话密钥并编辑 .env（必填 BRUCE_WEB_PASSWORD）
openssl rand -hex 32
nano .env
```

确认 `.env` 中已设置好 `BRUCE_WEB_PASSWORD` 和 `BRUCE_WEB_SESSION_SECRET` 后，启动服务：

```bash
docker compose up -d --build
```

检查三容器运行状态与自检：

```bash
docker compose ps
docker exec bruce-scheduler bruce doctor
```

浏览器打开 `http://<你的阿里云公网IP>`，输入 `BRUCE_WEB_PASSWORD` 即可查看交互式看板（支持电脑和手机端自适应）。

---

## 五、绑定域名并开启自动 HTTPS（可选）

如果你已有已完成 ICP 备案的域名（例如 `market.example.com`）：
1. 在阿里云 DNS 将 `market.example.com` 的 `A` 记录解析到你的服务器公网 IP。
2. 编辑 `/opt/bruce-observer/.env`：
   ```env
   BRUCE_SITE_ADDRESS=market.example.com
   BRUCE_WEB_COOKIE_SECURE=true
   ```
3. 重启代理和 Web 容器：
   ```bash
   docker compose up -d caddy web
   ```
Caddy 会自动申请并续期免费 HTTPS 证书，之后即可通过 `https://market.example.com` 访问。

---

## 六、常用运维命令

```bash
# 手动触发一次今日同步（立即更新盘面、期货、期权并刷新网页展示库）
docker exec bruce-scheduler bruce run-pipeline --tier daily

# 手动触发一次宏观利率或估值/ETF 同步
docker exec bruce-scheduler bruce run-pipeline --tier weekly
docker exec bruce-scheduler bruce run-pipeline --tier biweekly

# 查看定时任务日志
tail -n 80 /opt/bruce-observer/data/logs/cron_daily.log

# 查看 Web 服务日志
docker compose logs -f web

# 代码更新后重新部署
cd /opt/bruce-observer && docker compose up -d --build
```
