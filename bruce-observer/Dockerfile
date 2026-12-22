# ==============================================================================
# Stage 1: 构建 React + TypeScript + ECharts 前端生产静态资源
# ==============================================================================
FROM node:24-bookworm-slim AS web-builder

WORKDIR /build/web
COPY web/package.json web/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ==============================================================================
# Stage 2: Python 3.11 + Node 24 运行时（同时支撑 Web 展示服务与定时自动同步）
# ==============================================================================
FROM python:3.11-slim-bookworm AS runtime

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    BRUCE_OBSERVER_ROOT=/app \
    BRUCE_WEB_HOST=0.0.0.0 \
    BRUCE_WEB_PORT=8000 \
    BRUCE_WEB_STATIC_DIR=/app/web/dist

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      cron \
      curl \
      tzdata \
    && ln -snf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
    && echo "Asia/Shanghai" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# 复用 Stage 1 的 Node 24 运行时，用于同花顺 CLI（hithink-finance data sync）
COPY --from=web-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=web-builder /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g @hithink-tech/hithink-finance-cli --no-audit --no-fund

WORKDIR /app

COPY pyproject.toml README.md ./
COPY config/ ./config/
COPY sql/ ./sql/
COPY src/ ./src/
COPY deploy/ ./deploy/
COPY --from=web-builder /build/web/dist ./web/dist

RUN pip install --no-cache-dir . \
    && chmod +x /app/deploy/scheduler_entrypoint.sh \
    && mkdir -p /app/data/logs /app/data/cache /app/output/research

EXPOSE 8000

CMD ["uvicorn", "bruce_observer.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
