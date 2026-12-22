"""Bruce Observer FastAPI Web 应用入口。

设计要点：
1. 只读隔离：全程仅读取 `bruce_serve.duckdb`（缺失时安全回退 `bruce.duckdb`），绝不持有长连接，
   与定时同步任务零锁冲突；文件 mtime 变化时内存缓存自动失效；
2. 个人私密访问：设置 `BRUCE_WEB_PASSWORD` 后自动启用签名 Cookie 登录保护；
3. 前后端一体托管：生产模式下直接托管 `web/dist` 构建产物，开发模式可配合 Vite 代理热重载。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bruce_observer import __version__
from bruce_observer.config import AppConfig, load_config, sanitize_text
from bruce_observer.db import BruceDB, resolve_serving_db_path
from bruce_observer.ops.scheduler import VALID_TIERS, run_tiered_pipeline
from bruce_observer.reporting.dashboard_service import (
    get_macro_charts_payload,
    get_ops_status_payload,
    get_overview_payload,
    get_tape_charts_payload,
    get_valuation_charts_payload,
    list_available_dates,
)
from bruce_observer.web.auth import SESSION_COOKIE_NAME, SessionAuthManager

_ALLOWED_RANGES = frozenset({"90d", "6m", "1y", "3y", "5y", "all"})
_ALLOWED_UNIVERSES = frozenset({"sh_sz", "all_a"})
_CACHE_MAX_ITEMS = 64


class LoginRequest(BaseModel):
    password: str


class SyncTriggerRequest(BaseModel):
    tier: str = "daily"
    force_weekend: bool = False


class _ReadOnlyDataStore:
    """基于展示库 mtime 自动失效的有界内存缓存 + 短连接只读查询器。"""

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], Any] = OrderedDict()

    def current_db_path(self) -> Path:
        return resolve_serving_db_path(self._cfg)

    def _mtime_ns(self, path: Path) -> int:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    def query_cached(self, cache_key: tuple[Any, ...], fn: Callable[[BruceDB], Any]) -> Any:
        db_path = self.current_db_path()
        if not db_path.exists():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="分析数据库尚未就绪，请先在服务端执行一次数据同步或计算。",
            )
        mtime = self._mtime_ns(db_path)
        full_key = (str(db_path), mtime, *cache_key)

        with self._lock:
            if full_key in self._cache:
                self._cache.move_to_end(full_key)
                return self._cache[full_key]

        with BruceDB(
            self._cfg,
            bruce_db_path=db_path,
            attach_market=False,
            auto_migrate=False,
            read_only=True,
        ) as db:
            result = fn(db)

        with self._lock:
            self._cache[full_key] = result
            self._cache.move_to_end(full_key)
            while len(self._cache) > _CACHE_MAX_ITEMS:
                self._cache.popitem(last=False)
        return result


class _BackgroundSyncCoordinator:
    """后台异步触发 `run_tiered_pipeline`，记录状态且不阻塞 Web 请求。"""

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._running: bool = False
        self._active_tier: str | None = None
        self._started_at: str | None = None
        self._last_result: dict[str, Any] | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "active_tier": self._active_tier,
                "started_at": self._started_at,
                "last_result": self._last_result,
            }

    def trigger(self, tier: str, *, force_weekend: bool = False) -> dict[str, Any]:
        t_norm = tier.strip().lower()
        if t_norm not in VALID_TIERS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"不支持的同步类型 {tier!r}，可选: {', '.join(VALID_TIERS)}",
            )
        tz = ZoneInfo(self._cfg.timezone)
        with self._lock:
            if self._running:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"当前已有「{self._active_tier}」同步任务正在后台执行，请稍候完成后再试。",
                )
            self._running = True
            self._active_tier = t_norm
            self._started_at = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")

        def _worker() -> None:
            result_payload: dict[str, Any]
            try:
                summary = run_tiered_pipeline(t_norm, self._cfg, force=force_weekend)
                result_payload = {
                    "run_id": summary.run_id,
                    "tier": summary.tier,
                    "status": summary.status,
                    "started_at": summary.started_at,
                    "finished_at": summary.finished_at,
                    "audit_alert_required": summary.audit_alert_required,
                    "audit_alert_message": summary.audit_alert_message,
                    "steps": [
                        {
                            "name": s.name,
                            "status": s.status,
                            "elapsed_seconds": s.elapsed_seconds,
                            "returncode": s.returncode,
                        }
                        for s in summary.steps
                    ],
                }
            except Exception as exc:
                result_payload = {
                    "tier": t_norm,
                    "status": "failed",
                    "finished_at": datetime.now(tz).isoformat(),
                    "error": sanitize_text(f"{type(exc).__name__}: {exc}"),
                    "steps": [],
                }
            finally:
                with self._lock:
                    self._last_result = result_payload
                    self._running = False
                    self._active_tier = None

        thread = threading.Thread(target=_worker, name=f"bruce-web-sync-{t_norm}", daemon=True)
        thread.start()
        return self.snapshot()


def _parse_optional_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"日期格式不正确（需要 YYYY-MM-DD）: {raw!r}",
        ) from exc


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def create_app(config: AppConfig | None = None) -> FastAPI:
    """构建并返回 Bruce Observer FastAPI 应用实例。"""
    cfg = config or load_config()
    auth = SessionAuthManager(cfg)
    store = _ReadOnlyDataStore(cfg)
    sync_mgr = _BackgroundSyncCoordinator(cfg)

    app = FastAPI(
        title="Bruce Observer Market Dashboard API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Callable[..., Any]) -> Response:
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def require_auth(request: Request) -> None:
        if not auth.is_enabled:
            return
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if not auth.verify_token(token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="请先输入访问密码登录后查看看板。",
            )

    # ------------------------------------------------------------------
    # 公开接口：探活 & 鉴权
    # ------------------------------------------------------------------

    @app.get("/api/v1/healthz")
    def healthz() -> dict[str, Any]:
        db_path = store.current_db_path()
        return {
            "status": "ok",
            "version": __version__,
            "db_ready": db_path.exists(),
            "serving_isolated": cfg.serve_duckdb_path.exists(),
        }

    @app.get("/api/v1/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        return {
            "auth_enabled": auth.is_enabled,
            "authenticated": auth.verify_token(token),
        }

    @app.post("/api/v1/auth/login")
    def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        if not auth.is_enabled:
            return {"authenticated": True, "auth_enabled": False}
        ip = _client_ip(request)
        if auth.is_rate_limited(ip):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="密码尝试次数过多，请 10 分钟后再试。",
            )
        if not auth.verify_password(payload.password):
            auth.record_failure(ip)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="访问密码不正确，请重试。",
            )
        auth.clear_failures(ip)
        token = auth.issue_token()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=auth.ttl_seconds,
            httponly=True,
            samesite="lax",
            secure=cfg.web.cookie_secure,
            path="/",
        )
        return {"authenticated": True, "auth_enabled": True}

    @app.post("/api/v1/auth/logout")
    def auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"authenticated": False, "auth_enabled": auth.is_enabled}

    # ------------------------------------------------------------------
    # 业务数据接口（受鉴权保护）
    # ------------------------------------------------------------------

    @app.get("/api/v1/meta/dates", dependencies=[Depends(require_auth)])
    def api_dates(limit: int = Query(default=260, ge=10, le=2000)) -> dict[str, Any]:
        return store.query_cached(("dates", limit), lambda db: list_available_dates(db, limit=limit))

    @app.get("/api/v1/overview", dependencies=[Depends(require_auth)])
    def api_overview(
        date_str: str | None = Query(default=None, alias="date"),
    ) -> dict[str, Any]:
        dt = _parse_optional_date(date_str)
        return store.query_cached(
            ("overview", dt.isoformat() if dt else "latest"),
            lambda db: get_overview_payload(db, cfg, report_date=dt),
        )

    @app.get("/api/v1/charts/valuation", dependencies=[Depends(require_auth)])
    def api_charts_valuation(
        date_str: str | None = Query(default=None, alias="date"),
        range_key: str = Query(default="1y", alias="range"),
    ) -> dict[str, Any]:
        dt = _parse_optional_date(date_str)
        rk = range_key.lower() if range_key.lower() in _ALLOWED_RANGES else "1y"
        return store.query_cached(
            ("valuation", dt.isoformat() if dt else "latest", rk),
            lambda db: get_valuation_charts_payload(db, cfg, report_date=dt, range_key=rk),
        )

    @app.get("/api/v1/charts/macro", dependencies=[Depends(require_auth)])
    def api_charts_macro(
        date_str: str | None = Query(default=None, alias="date"),
        range_key: str = Query(default="1y", alias="range"),
    ) -> dict[str, Any]:
        dt = _parse_optional_date(date_str)
        rk = range_key.lower() if range_key.lower() in _ALLOWED_RANGES else "1y"
        return store.query_cached(
            ("macro", dt.isoformat() if dt else "latest", rk),
            lambda db: get_macro_charts_payload(db, cfg, report_date=dt, range_key=rk),
        )

    @app.get("/api/v1/charts/tape", dependencies=[Depends(require_auth)])
    def api_charts_tape(
        date_str: str | None = Query(default=None, alias="date"),
        range_key: str = Query(default="90d", alias="range"),
        universe: str = Query(default="sh_sz"),
    ) -> dict[str, Any]:
        dt = _parse_optional_date(date_str)
        rk = range_key.lower() if range_key.lower() in _ALLOWED_RANGES else "90d"
        univ = universe if universe in _ALLOWED_UNIVERSES else "sh_sz"
        return store.query_cached(
            ("tape", dt.isoformat() if dt else "latest", rk, univ),
            lambda db: get_tape_charts_payload(db, cfg, report_date=dt, range_key=rk, universe=univ),
        )

    @app.get("/api/v1/ops/status", dependencies=[Depends(require_auth)])
    def api_ops_status(
        date_str: str | None = Query(default=None, alias="date"),
    ) -> dict[str, Any]:
        dt = _parse_optional_date(date_str)
        payload = dict(
            store.query_cached(
                ("ops", dt.isoformat() if dt else "latest"),
                lambda db: get_ops_status_payload(db, cfg, report_date=dt),
            )
        )
        payload["sync_job"] = sync_mgr.snapshot()
        return payload

    @app.post("/api/v1/ops/sync", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_auth)])
    def api_ops_sync(body: SyncTriggerRequest) -> dict[str, Any]:
        if not cfg.web.allow_manual_sync:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前服务已关闭网页端手动同步，请通过服务器定时任务或命令行同步。",
            )
        return {"accepted": True, "sync_job": sync_mgr.trigger(body.tier, force_weekend=body.force_weekend)}

    # ------------------------------------------------------------------
    # 前端 SPA 静态资源托管（web/dist）
    # ------------------------------------------------------------------

    static_dir = cfg.web.static_dir
    assets_dir = static_dir / "assets"
    if assets_dir.exists() and assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "接口不存在"})
        index_file = static_dir / "index.html"
        if not index_file.exists():
            return HTMLResponse(
                status_code=200,
                content=(
                    "<!doctype html><html lang='zh-CN'><meta charset='utf-8'/>"
                    "<title>Bruce Observer Web</title>"
                    "<body style='font-family:sans-serif;max-width:640px;margin:64px auto;padding:0 20px;color:#1a1d23'>"
                    "<h2>Bruce Observer 后端接口已就绪</h2>"
                    "<p>尚未检测到前端构建产物（<code>web/dist/index.html</code>）。"
                    "请先在 <code>web/</code> 目录运行 <code>npm install && npm run build</code>，"
                    "或开发模式运行 <code>npm run dev</code> 访问前端。</p>"
                    "<p>接口健康检查：<a href='/api/v1/healthz'>/api/v1/healthz</a></p>"
                    "</body></html>"
                ),
            )
        if full_path:
            candidate = (static_dir / full_path).resolve()
            try:
                candidate.relative_to(static_dir.resolve())
                if candidate.is_file():
                    return FileResponse(candidate)
            except ValueError:
                pass
        return FileResponse(index_file)

    return app


app = create_app()
