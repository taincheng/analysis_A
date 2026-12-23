#!/usr/bin/env bash
set -euo pipefail

mkdir -p /app/data/logs /app/data/cache /app/output/research

# 启动时若已有主分析库但尚未发布只读副本，先自动发布一次，保证 Web 立即可看
if [[ -f "${BRUCE_DUCKDB:-/app/data/bruce.duckdb}" && ! -f "${BRUCE_SERVE_DUCKDB:-/app/data/bruce_serve.duckdb}" ]]; then
  echo "[scheduler] 首次启动，正在生成只读展示副本..."
  bruce publish-web || true
fi

# 安全导出容器运行环境变量给 cron 任务使用（按 bash %q 转义，不打印到 stdout）
: > /etc/bruce-cron.env
chmod 600 /etc/bruce-cron.env
while IFS='=' read -r k _; do
  case "$k" in
    TZ|PATH|HOME|LANG|LC_*|BRUCE_*|XDG_*)
      printf 'export %s=%q\n' "$k" "${!k}" >> /etc/bruce-cron.env
      ;;
  esac
done < <(env)

cat <<'EOF' > /etc/cron.d/bruce-observer
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin:/bin
CRON_TZ=Asia/Shanghai

# 每个交易日（周一至周五）16:30：日频盘面、期货、期权、ETF/港股及行业雷达盘后初筛 + 重算 + 刷新展示库
30 16 * * 1-5 root source /etc/bruce-cron.env && cd /app && bruce run-pipeline --tier daily >> /app/data/logs/cron_daily.log 2>&1

# 每个交易日（周一至周五）21:30：行业 ETF 晚间清算（官方份额 + 净值 + 港股收盘）+ 重算 + 刷新展示库
30 21 * * 1-5 root source /etc/bruce-cron.env && cd /app && bruce run-pipeline --tier sector_evening >> /app/data/logs/cron_sector_evening.log 2>&1

# 每个交易日（周一至周五）08:50：行业 ETF 盘前终审（重仓两融 + 补漏份额）+ 重算 + 刷新展示库
50 8 * * 1-5 root source /etc/bruce-cron.env && cd /app && bruce run-pipeline --tier sector_preopen >> /app/data/logs/cron_sector_preopen.log 2>&1

# 每周六 10:00：宏观资金面、利率与汇率同步 + 重算 + 刷新展示库
0 10 * * 6 root source /etc/bruce-cron.env && cd /app && bruce run-pipeline --tier weekly >> /app/data/logs/cron_weekly.log 2>&1

# 每月 1 / 15 / 28 日 10:30：估值、股债性价比、宽基 ETF、国家队与港股全量同步 + 重算 + 刷新展示库
30 10 1,15,28 * * root source /etc/bruce-cron.env && cd /app && bruce run-pipeline --tier biweekly >> /app/data/logs/cron_biweekly.log 2>&1
EOF

# Debian cron 自动读取 /etc/cron.d/*（6 字段含用户名），严禁再对其执行 `crontab` 造成重复执行与语法错位
chown root:root /etc/cron.d/bruce-observer
chmod 0644 /etc/cron.d/bruce-observer

echo "[scheduler] 定时自动同步服务已就绪（Asia/Shanghai：daily 16:30 / weekly 周六10:00 / biweekly 1,15,28日10:30）"
exec cron -f
