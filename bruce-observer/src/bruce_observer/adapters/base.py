"""适配器统一返回契约、超时重试与 Fail-Closed 探针结果。"""

from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, TypeVar

from bruce_observer.config import sanitize_text

T = TypeVar("T")


class PublicSourceError(RuntimeError):
    """公开数据源采集异常（消息强制脱敏）。"""

    def __init__(self, message: str) -> None:
        super().__init__(sanitize_text(message))


@dataclass(frozen=True)
class AdapterResult:
    """所有外部/远程数据适配器的统一返回结构。"""

    status: str  # ok | cached | partial | failed
    as_of_date: date | None
    source: str
    rows: list[dict[str, Any]]
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "cached", "partial")


@dataclass(frozen=True)
class SeriesProbeReport:
    """单条公开数据序列的探针与入库审计摘要（Fail-Closed 隔离粒度）。"""

    series_id: str
    layer: str  # l1 | l2
    status: str  # ok | partial | failed
    source: str
    rows_fetched: int
    rows_written: int
    min_date: date | None
    max_date: date | None
    elapsed_seconds: float
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "partial")


def call_with_timeout_and_retry(
    fn: Callable[[], T],
    *,
    timeout_seconds: float = 25.0,
    max_retries: int = 2,
    backoff_base: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """以有界超时和指数退避执行同步公开源请求，防止单点卡死拖垮整条管线。"""
    last_exc: Exception | None = None
    for attempt in range(max(0, max_retries) + 1):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(fn)
        try:
            result = fut.result(timeout=timeout_seconds)
            pool.shutdown(wait=False)
            return result
        except concurrent.futures.TimeoutError:
            fut.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            last_exc = TimeoutError(f"请求超时 (>{timeout_seconds:.1f}s)")
        except Exception as exc:
            pool.shutdown(wait=False)
            last_exc = exc

        if attempt < max_retries:
            sleep_fn(backoff_base * (2**attempt))

    assert last_exc is not None
    raise PublicSourceError(f"{type(last_exc).__name__}: {last_exc}") from None
