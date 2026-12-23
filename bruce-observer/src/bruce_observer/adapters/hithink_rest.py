"""同花顺金融数据 REST API 直连适配器（fuyao.aicubes.cn）。

工程与安全契约：
1. 凭据仅在请求头 `X-api-key` 中按需加载，严禁写入缓存文件、日志或异常文本；
2. 内置令牌桶限流（max_qps）与指数退避重试（自动处理 code == 4001、HTTP 429/5xx 与网络超时）；
3. 所有拉取结果按参数哈希原子落盘缓存于 `data/cache/hithink_rest/`，支持 TTL 复用；
4. 所有时间戳按 `Asia/Shanghai` 解释。
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

from bruce_observer.adapters.base import AdapterResult
from bruce_observer.config import AppConfig, load_config, sanitize_text

HITHINK_SOURCE_NAME = "同花顺金融数据 API"
RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}
RETRYABLE_API_CODES = {4001, 5000, 5001, 5002, 5003}


class HithinkApiError(RuntimeError):
    """同花顺 REST 接口调用异常（消息强制脱敏）。"""

    def __init__(self, message: str, *, code: int | None = None, http_status: int | None = None) -> None:
        super().__init__(sanitize_text(message))
        self.code = code
        self.http_status = http_status


def ms_to_shanghai_date(ts_ms: int | float | None, tz_name: str = "Asia/Shanghai") -> date | None:
    """将毫秒 Unix 时间戳按 Asia/Shanghai 转换为本地日期。"""
    if ts_ms is None:
        return None
    tz = ZoneInfo(tz_name)
    return datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=tz).date()


def shanghai_date_to_ms(d: date, *, end_of_day: bool = False, tz_name: str = "Asia/Shanghai") -> int:
    """将日期转换为 Asia/Shanghai 毫秒时间戳。"""
    tz = ZoneInfo(tz_name)
    if end_of_day:
        dt = datetime(d.year, d.month, d.day, 23, 59, 59, 999000, tzinfo=tz)
    else:
        dt = datetime(d.year, d.month, d.day, 0, 0, 0, 0, tzinfo=tz)
    return int(dt.timestamp() * 1000)


def parse_iso_date(raw: Any) -> date | None:
    """安全解析 YYYY-MM-DD / YYYYMMDD 字符串或 None。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    if len(text) == 8 and text.isdigit():
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    return None


class _RateLimiter:
    """线程安全的自适应节流器：按 max_qps 控制最小间隔，遇到 4001/429 时全局降速退避。"""

    def __init__(self, max_qps: float) -> None:
        self._base_interval = 1.0 / max(max_qps, 0.1)
        self._current_interval = self._base_interval
        self._max_interval = 2.5
        self._cooldown_until = 0.0
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._cooldown_until:
                time.sleep(self._cooldown_until - now)
                now = time.monotonic()
            elapsed = now - self._last_ts
            if elapsed < self._current_interval:
                time.sleep(self._current_interval - elapsed)
            self._last_ts = time.monotonic()

    def penalize(self, cooldown_seconds: float = 1.0) -> None:
        """触发限流时全局暂停并放宽请求间隔，避免并发雪崩。"""
        with self._lock:
            self._current_interval = min(self._max_interval, self._current_interval * 1.5)
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + cooldown_seconds)

    def reward(self) -> None:
        """请求成功时缓慢恢复到基础间隔。"""
        with self._lock:
            if self._current_interval > self._base_interval:
                self._current_interval = max(self._base_interval, self._current_interval * 0.97)


class HithinkRestAdapter:
    """直连 `https://fuyao.aicubes.cn` 的同步 REST 客户端（支持多线程复用）。"""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        session: requests.Session | None = None,
        cache_dir: Path | None = None,
        sleep_fn=time.sleep,
    ) -> None:
        self._config = config or load_config()
        self._shared_session = session
        self._local = threading.local()
        self._cache_dir = (cache_dir or (self._config.cache_dir / "hithink_rest")).resolve()
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._rate_limiter = _RateLimiter(self._config.api.max_qps)
        self._sleep_fn = sleep_fn
        self._tz_name = self._config.timezone

    def _get_session(self) -> requests.Session:
        if self._shared_session is not None:
            return self._shared_session
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._local.session = sess
        return sess

    def _cache_path(self, endpoint: str, params: dict[str, Any]) -> Path:
        canonical = json.dumps(
            {"endpoint": endpoint, "params": sorted((k, str(v)) for k, v in params.items())},
            ensure_ascii=False,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
        slug = endpoint.strip("/").replace("/", "_").replace("-", "_")
        return self._cache_dir / f"{slug}__{digest}.json"

    def _read_cache(self, path: Path, ttl_hours: float) -> dict[str, Any] | None:
        if ttl_hours <= 0 or not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = float(payload.get("fetched_at", 0.0))
            if (time.time() - fetched_at) <= ttl_hours * 3600.0:
                return payload
        except (OSError, ValueError, TypeError):
            return None
        return None

    def _write_cache(self, path: Path, endpoint: str, params: dict[str, Any], data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "fetched_at": time.time(),
            "endpoint": endpoint,
            "params": {k: v for k, v in params.items()},
            "data": data,
        }
        tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, path)

    def _request_json(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        *,
        ttl_hours: float | None = None,
        force_refresh: bool = False,
    ) -> tuple[Any, bool]:
        """执行 GET 请求并返回 `(data, from_cache)`；自动处理缓存、限流与指数退避重试。"""
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        eff_ttl = self._config.api.cache_ttl_hours if ttl_hours is None else ttl_hours
        cache_file = self._cache_path(endpoint, clean_params)

        if not force_refresh:
            cached = self._read_cache(cache_file, eff_ttl)
            if cached is not None:
                return cached.get("data"), True

        api_key = self._config.load_api_key().get_secret_value()
        url = f"{self._config.api.base_url}/{endpoint.lstrip('/')}"
        headers = {
            "X-api-key": api_key,
            "Accept": "application/json",
            "User-Agent": "bruce-observer/0.1.0",
        }

        max_retries = max(self._config.api.max_retries, 0)
        base_delay = self._config.api.backoff_base_seconds
        max_delay = self._config.api.backoff_max_seconds

        last_err: HithinkApiError | None = None
        for attempt in range(max_retries + 1):
            self._rate_limiter.wait()
            try:
                resp = self._get_session().get(
                    url,
                    params=clean_params,
                    headers=headers,
                    timeout=self._config.api.timeout_seconds,
                )
            except requests.RequestException as exc:
                safe_msg = sanitize_text(f"网络请求异常 ({endpoint}): {type(exc).__name__}: {exc}", (api_key,))
                last_err = HithinkApiError(safe_msg)
                if attempt < max_retries:
                    delay = min(max_delay, base_delay * (2**attempt)) + random.uniform(0.05, 0.35)
                    self._sleep_fn(delay)
                    continue
                raise last_err from None

            if resp.status_code in RETRYABLE_HTTP_STATUS:
                safe_msg = sanitize_text(
                    f"HTTP {resp.status_code} ({endpoint}): {resp.text[:200]}", (api_key,)
                )
                last_err = HithinkApiError(safe_msg, http_status=resp.status_code)
                if resp.status_code == 429:
                    self._rate_limiter.penalize(cooldown_seconds=1.5)
                if attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    if retry_after and retry_after.replace(".", "", 1).isdigit():
                        delay = min(max_delay, float(retry_after))
                    else:
                        delay = min(max_delay, base_delay * (2**attempt)) + random.uniform(0.1, 0.5)
                    self._sleep_fn(delay)
                    continue
                raise last_err

            if resp.status_code >= 400:
                safe_msg = sanitize_text(
                    f"HTTP {resp.status_code} ({endpoint}): {resp.text[:300]}", (api_key,)
                )
                raise HithinkApiError(safe_msg, http_status=resp.status_code)

            try:
                body = resp.json()
            except ValueError as exc:
                raise HithinkApiError(
                    f"响应 JSON 解析失败 ({endpoint}): {exc}", http_status=resp.status_code
                ) from None

            code = body.get("code")
            if code == 0:
                self._rate_limiter.reward()
                data = body.get("data")
                if eff_ttl > 0:
                    self._write_cache(cache_file, endpoint, clean_params, data)
                return data, False

            msg = sanitize_text(str(body.get("message", "unknown error")), (api_key,))
            last_err = HithinkApiError(
                f"API 错误 code={code} ({endpoint}): {msg}",
                code=int(code) if isinstance(code, int) else None,
                http_status=resp.status_code,
            )
            if code == 4001:
                self._rate_limiter.penalize(cooldown_seconds=1.5)
            if code in RETRYABLE_API_CODES and attempt < max_retries:
                delay = min(max_delay, base_delay * (2**attempt)) + random.uniform(0.15, 0.55)
                self._sleep_fn(delay)
                continue
            raise last_err

        assert last_err is not None
        raise last_err

    # ------------------------------------------------------------------
    # 期货相关接口
    # ------------------------------------------------------------------

    def list_futures_contracts(
        self,
        *,
        limit: int = 1000,
        force_refresh: bool = False,
        ttl_hours: float = 24.0,
    ) -> AdapterResult:
        """分页拉取全量期货合约目录。"""
        page_size = max(1, min(int(limit), 1000))
        offset = 0
        all_rows: list[dict[str, Any]] = []
        seen_codes: set[str] = set()
        any_live = False
        as_of: date | None = None

        for _ in range(200):
            data, from_cache = self._request_json(
                "/api/futures/contracts/list",
                {"limit": page_size, "offset": offset},
                ttl_hours=ttl_hours,
                force_refresh=force_refresh,
            )
            if not from_cache:
                any_live = True
            if not isinstance(data, dict):
                break
            ts = data.get("timestamp")
            if ts is not None:
                as_of = ms_to_shanghai_date(ts, self._tz_name)
            items = data.get("item") or []
            if not items:
                break
            new_count = 0
            for it in items:
                code = str(it.get("thscode") or "")
                if code and code in seen_codes:
                    continue
                if code:
                    seen_codes.add(code)
                all_rows.append(it)
                new_count += 1
            raw_total = data.get("total")
            offset += len(items)
            if len(items) < page_size or new_count == 0:
                break
            if raw_total is not None and offset >= int(raw_total):
                break

        return AdapterResult(
            status="ok" if any_live else "cached",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=all_rows,
            meta={"total": len(all_rows)},
        )

    def get_futures_basis_latest(
        self,
        *,
        force_refresh: bool = False,
        ttl_hours: float = 6.0,
    ) -> AdapterResult:
        """获取期货主连最新基差快照（注意：上游 close_basis = F - S）。"""
        data, from_cache = self._request_json(
            "/api/futures/basis/main-continuous-latest",
            {},
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = ms_to_shanghai_date((data or {}).get("timestamp"), self._tz_name) if isinstance(data, dict) else None
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
        )

    def get_futures_basis_history(
        self,
        thscode: str,
        *,
        spot_indicator_id: str | None = None,
        force_refresh: bool = False,
        ttl_hours: float = 12.0,
    ) -> AdapterResult:
        """获取单只期货合约历史基差（注意：上游 close_basis = F - S）。"""
        params: dict[str, Any] = {"thscode": thscode.strip().upper()}
        if spot_indicator_id:
            params["spot_indicator_id"] = spot_indicator_id
        data, from_cache = self._request_json(
            "/api/futures/basis/historical",
            params,
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = None
        for it in items:
            d = parse_iso_date(it.get("date"))
            if d and (as_of is None or d > as_of):
                as_of = d
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
            meta={"thscode": params["thscode"]},
        )

    def get_futures_daily(
        self,
        thscode: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        force_refresh: bool = False,
        ttl_hours: float = 12.0,
    ) -> AdapterResult:
        """获取期货合约日 K 线（未传 start/end 时返回最近 100 根）。"""
        params: dict[str, Any] = {
            "thscode": thscode.strip().upper(),
            "time_period": "day_1",
        }
        if start_date is not None and end_date is not None:
            params["start"] = shanghai_date_to_ms(start_date, end_of_day=False, tz_name=self._tz_name)
            params["end"] = shanghai_date_to_ms(end_date, end_of_day=True, tz_name=self._tz_name)
        data, from_cache = self._request_json(
            "/api/futures/prices/daily",
            params,
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = None
        for it in items:
            d = ms_to_shanghai_date(it.get("timestamp"), self._tz_name)
            if d and (as_of is None or d > as_of):
                as_of = d
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
            meta={"thscode": params["thscode"]},
        )

    # ------------------------------------------------------------------
    # 指数日线接口
    # ------------------------------------------------------------------

    def get_index_daily(
        self,
        thscode: str,
        *,
        start_date: date,
        end_date: date,
        force_refresh: bool = False,
        ttl_hours: float = 12.0,
    ) -> AdapterResult:
        """获取单只指数历史日 K（`/api/a-share-index/prices/historical`，限近 5 个自然年）。"""
        today_sh = datetime.now(ZoneInfo(self._tz_name)).date()
        # 上游限制查询范围为近 5 个自然年，留 2 天安全缓冲防止闰年边界拒单
        min_allowed = date(today_sh.year - 5, today_sh.month, min(today_sh.day, 28)) + timedelta(days=2)
        eff_start = max(start_date, min_allowed)
        eff_end = max(eff_start, end_date)
        params = {
            "thscode": thscode.strip().upper(),
            "interval": "1d",
            "start": shanghai_date_to_ms(eff_start, end_of_day=False, tz_name=self._tz_name),
            "end": shanghai_date_to_ms(eff_end, end_of_day=True, tz_name=self._tz_name),
        }
        data, from_cache = self._request_json(
            "/api/a-share-index/prices/historical",
            params,
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = None
        for it in items:
            d = ms_to_shanghai_date(it.get("date_ms") or it.get("timestamp"), self._tz_name)
            if d and (as_of is None or d > as_of):
                as_of = d
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
            meta={"thscode": params["thscode"]},
        )

    # ------------------------------------------------------------------
    # 期权相关接口（Slice 1.5 使用）
    # ------------------------------------------------------------------

    def list_options_contracts(
        self,
        *,
        limit: int = 1000,
        force_refresh: bool = False,
        ttl_hours: float = 24.0,
    ) -> AdapterResult:
        """分页拉取全量期权合约目录（不含 option_type/strike_price，需本地规则解析）。"""
        page_size = max(1, min(int(limit), 1000))
        offset = 0
        all_rows: list[dict[str, Any]] = []
        seen_codes: set[str] = set()
        any_live = False
        as_of: date | None = None

        for _ in range(200):
            data, from_cache = self._request_json(
                "/api/options/contracts/list",
                {"limit": page_size, "offset": offset},
                ttl_hours=ttl_hours,
                force_refresh=force_refresh,
            )
            if not from_cache:
                any_live = True
            if not isinstance(data, dict):
                break
            ts = data.get("timestamp")
            if ts is not None:
                as_of = ms_to_shanghai_date(ts, self._tz_name)
            items = data.get("item") or []
            if not items:
                break
            new_count = 0
            for it in items:
                code = str(it.get("thscode") or "")
                if code and code in seen_codes:
                    continue
                if code:
                    seen_codes.add(code)
                all_rows.append(it)
                new_count += 1
            raw_total = data.get("total")
            offset += len(items)
            if len(items) < page_size or new_count == 0:
                break
            if raw_total is not None and offset >= int(raw_total):
                break

        return AdapterResult(
            status="ok" if any_live else "cached",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=all_rows,
            meta={"total": len(all_rows)},
        )

    def get_options_contract_detail(
        self,
        thscode: str,
        *,
        force_refresh: bool = False,
        ttl_hours: float = 24.0 * 30.0,
    ) -> AdapterResult:
        """兜底查询单只期权合约详情（获取 option_type 与 strike_price）。"""
        code = thscode.strip().upper()
        data, from_cache = self._request_json(
            "/api/options/contracts/detail",
            {"thscode": code},
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        row = data if isinstance(data, dict) else {}
        as_of = ms_to_shanghai_date(row.get("timestamp"), self._tz_name) if row else None
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=[row] if row else [],
            meta={"thscode": code},
        )

    def get_options_daily(
        self,
        thscode: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        force_refresh: bool = False,
        ttl_hours: float = 12.0,
    ) -> AdapterResult:
        """获取单只期权合约日 K（含 volume 与 open_interest）。"""
        params: dict[str, Any] = {
            "thscode": thscode.strip().upper(),
            "time_period": "day_1",
        }
        if start_date is not None and end_date is not None:
            params["start"] = shanghai_date_to_ms(start_date, end_of_day=False, tz_name=self._tz_name)
            params["end"] = shanghai_date_to_ms(end_date, end_of_day=True, tz_name=self._tz_name)
        data, from_cache = self._request_json(
            "/api/options/prices/daily",
            params,
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = None
        for it in items:
            d = ms_to_shanghai_date(it.get("timestamp"), self._tz_name)
            if d and (as_of is None or d > as_of):
                as_of = d
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
            meta={"thscode": params["thscode"]},
        )

    # ------------------------------------------------------------------
    # Phase 2 补充接口：A 股估值快照（100 只/批）与公募基金分红记录
    # ------------------------------------------------------------------

    def get_a_share_valuations_snapshot(
        self,
        thscodes: list[str],
        *,
        batch_size: int = 100,
        force_refresh: bool = False,
        ttl_hours: float = 6.0,
    ) -> AdapterResult:
        """批量查询 A 股最新估值快照（`/api/a-share/valuations/snapshot`，单批最多 100 只）。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in thscodes:
            code = str(raw).strip().upper()
            if code and code not in seen:
                seen.add(code)
                cleaned.append(code)
        if not cleaned:
            return AdapterResult(
                status="ok",
                as_of_date=None,
                source=HITHINK_SOURCE_NAME,
                rows=[],
                meta={"batches": 0},
            )

        step = max(1, min(int(batch_size), 100))
        all_rows: list[dict[str, Any]] = []
        any_live = False
        as_of: date | None = None
        batches = 0

        for idx in range(0, len(cleaned), step):
            chunk = cleaned[idx : idx + step]
            data, from_cache = self._request_json(
                "/api/a-share/valuations/snapshot",
                {"thscodes": ",".join(chunk)},
                ttl_hours=ttl_hours,
                force_refresh=force_refresh,
            )
            batches += 1
            if not from_cache:
                any_live = True
            if not isinstance(data, dict):
                continue
            d_as_of = ms_to_shanghai_date(data.get("timestamp"), self._tz_name)
            if d_as_of and (as_of is None or d_as_of > as_of):
                as_of = d_as_of
            items = data.get("item") or []
            all_rows.extend(items)

        return AdapterResult(
            status="ok" if any_live else "cached",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=all_rows,
            meta={"batches": batches, "requested": len(cleaned)},
        )

    def get_fund_dividends(
        self,
        thscode: str,
        *,
        force_refresh: bool = False,
        ttl_hours: float = 24.0 * 7.0,
    ) -> AdapterResult:
        """查询公募基金/ETF 历史分红记录（`/api/fund/corporate-actions/dividends`）。"""
        code = thscode.strip().upper()
        data, from_cache = self._request_json(
            "/api/fund/corporate-actions/dividends",
            {"thscode": code},
            ttl_hours=ttl_hours,
            force_refresh=force_refresh,
        )
        items = (data or {}).get("item") or [] if isinstance(data, dict) else []
        as_of = ms_to_shanghai_date((data or {}).get("timestamp"), self._tz_name) if isinstance(data, dict) else None
        return AdapterResult(
            status="cached" if from_cache else "ok",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=list(items),
            meta={
                "thscode": code,
                "dividend_count": (data or {}).get("dividend_count") if isinstance(data, dict) else 0,
            },
        )

    def get_fund_daily_batch(
        self,
        thscodes: list[str],
        *,
        start_date: date,
        end_date: date,
        batch_size: int = 10,
        force_refresh: bool = False,
        ttl_hours: float = 12.0,
    ) -> AdapterResult:
        """批量获取多只场内 ETF 前复权历史日线（`/api/fund/market/historical-batch`，单批最多 10 只，限近 5 年）。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in thscodes:
            code = str(raw).strip().upper()
            if code and code not in seen:
                seen.add(code)
                cleaned.append(code)
        if not cleaned:
            return AdapterResult(
                status="ok",
                as_of_date=None,
                source=HITHINK_SOURCE_NAME,
                rows=[],
                meta={"batches": 0, "requested": 0, "matched_codes": 0},
            )

        today_sh = datetime.now(ZoneInfo(self._tz_name)).date()
        min_allowed = date(today_sh.year - 5, today_sh.month, min(today_sh.day, 28)) + timedelta(days=2)
        eff_start = max(start_date, min_allowed)
        eff_end = max(eff_start, end_date)
        start_ms = shanghai_date_to_ms(eff_start, end_of_day=False, tz_name=self._tz_name)
        end_ms = shanghai_date_to_ms(eff_end, end_of_day=True, tz_name=self._tz_name)

        step = max(1, min(int(batch_size), 10))
        all_rows: list[dict[str, Any]] = []
        matched_codes: set[str] = set()
        any_live = False
        as_of: date | None = None
        batches = 0

        for idx in range(0, len(cleaned), step):
            chunk = cleaned[idx : idx + step]
            data, from_cache = self._request_json(
                "/api/fund/market/historical-batch",
                {
                    "thscodes": ",".join(chunk),
                    "interval": "1d",
                    "start": start_ms,
                    "end": end_ms,
                },
                ttl_hours=ttl_hours,
                force_refresh=force_refresh,
            )
            batches += 1
            if not from_cache:
                any_live = True
            groups = (data or {}).get("item") or [] if isinstance(data, dict) else []
            for grp in groups:
                if not isinstance(grp, dict):
                    continue
                code = str(grp.get("thscode") or "").strip().upper()
                if not code:
                    continue
                bars = grp.get("item") or []
                for bar in bars:
                    if not isinstance(bar, dict):
                        continue
                    dt = ms_to_shanghai_date(bar.get("date_ms") or bar.get("timestamp"), self._tz_name)
                    close_raw = bar.get("close_price")
                    if dt is None or close_raw is None:
                        continue
                    try:
                        close_val = float(close_raw)
                    except (TypeError, ValueError):
                        continue
                    if close_val <= 0:
                        continue
                    matched_codes.add(code)
                    if as_of is None or dt > as_of:
                        as_of = dt
                    all_rows.append(
                        {
                            "thscode": code,
                            "trade_date": dt,
                            "open": float(bar["open_price"]) if bar.get("open_price") is not None else None,
                            "high": float(bar["high_price"]) if bar.get("high_price") is not None else None,
                            "low": float(bar["low_price"]) if bar.get("low_price") is not None else None,
                            "close": close_val,
                            "volume": float(bar["volume"]) if bar.get("volume") is not None else None,
                            "turnover": float(bar["turnover"]) if bar.get("turnover") is not None else None,
                        }
                    )

        return AdapterResult(
            status="ok" if any_live else "cached",
            as_of_date=as_of,
            source=HITHINK_SOURCE_NAME,
            rows=all_rows,
            meta={"batches": batches, "requested": len(cleaned), "matched_codes": len(matched_codes)},
        )
