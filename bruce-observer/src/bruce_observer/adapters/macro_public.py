"""L1 环境层公开免费数据源适配器（带超时、退避重试与 Fail-Closed 单序列隔离）。

已实测锁定的主/备数据源（AkShare 1.20.81 + 官网直连，避开易限流的东财 push2）：
1. `cn_10y_cgb` & `us_10y_ust`：主 `ak.bond_zh_us_yield_em`，备 `ak.bond_china_yield` / FRED `DGS10`
2. `dr007`：主 `ak.interest_rate_repo_query_cm(symbol='银银间回购定盘利率')` (`FDR007`)，备 `ak.interest_rate_repo_hist_cm`
3. `ncd_1y_aaa`：主 `ak.bond_china_yield` (`中债商业银行普通债收益率曲线(AAA)` 1 年期，分年度切片)
4. `usdcnh`：主新浪财经离岸人民币日 K (`fx_susdcnh`)，备 `ak.fx_hist_em('USDCNH')`
5. `cnh_hibor_on` & `cnh_hibor_1w`：主 `ak.interest_rate_interbank_em(香港银行同业拆借市场 / Hibor人民币)`，备 `ak.interest_rate_hibor_js`
6. `omo_net_injection`：主中国人民银行总行官网《公开市场业务交易公告》（`pbc.gov.cn/.../125475/`），
   解析每日隔夜/7天/14天正逆回购操作量并按顺延工作日精确轧差计算每日净投放（亿元）
"""

from __future__ import annotations

import bisect
import concurrent.futures
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import akshare as ak
import pandas as pd
import requests
from bs4 import BeautifulSoup

from bruce_observer.adapters.base import (
    PublicSourceError,
    SeriesProbeReport,
    call_with_timeout_and_retry,
)
from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB


@dataclass(frozen=True)
class MacroObsRow:
    series_id: str
    obs_date: date
    value: float
    unit: str
    source: str
    published_at: datetime | None = None


def _to_date(raw: Any) -> date | None:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    try:
        return pd.to_datetime(s).date()
    except Exception:
        return None


def _to_float(raw: Any) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
        if pd.isna(val):
            return None
        return val
    except (TypeError, ValueError):
        return None


def upsert_macro_series_rows(db: BruceDB, rows: list[MacroObsRow]) -> int:
    """幂等写入 `raw_macro_series`（严禁填 0；空值自动跳过不覆盖有效值）。"""
    valid = [r for r in rows if r.obs_date is not None and r.value is not None and not pd.isna(r.value)]
    if not valid:
        return 0
    dedup: dict[tuple[str, date], MacroObsRow] = {}
    for r in valid:
        dedup[(r.series_id, r.obs_date)] = r

    tuples = [
        (r.series_id, r.obs_date, float(r.value), r.unit, r.source, r.published_at)
        for r in dedup.values()
    ]
    db.conn.execute("BEGIN TRANSACTION")
    db.conn.executemany(
        """
        INSERT OR REPLACE INTO raw_macro_series (
            series_id, obs_date, value, unit, source, published_at, ingested_at
        ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """,
        tuples,
    )
    db.conn.execute("COMMIT")
    return len(tuples)


# ----------------------------------------------------------------------
# 各单条 L1 序列采集器
# ----------------------------------------------------------------------


def fetch_cn_us_10y_yields(
    *,
    start_date: date | None = None,
    timeout_seconds: float = 25.0,
) -> dict[str, list[MacroObsRow]]:
    """拉取中债 10Y (`cn_10y_cgb`) 与美债 10Y (`us_10y_ust`) 收益率（%）。"""
    eff_start = start_date or date(2016, 1, 1)
    start_str = eff_start.strftime("%Y%m%d")

    cn_rows: list[MacroObsRow] = []
    us_rows: list[MacroObsRow] = []

    try:
        df = call_with_timeout_and_retry(
            lambda: ak.bond_zh_us_yield_em(start_date=start_str),
            timeout_seconds=timeout_seconds,
        )
        if df is not None and not df.empty:
            src = "东方财富数据中心/中债与美债 (bond_zh_us_yield_em)"
            for _, row in df.iterrows():
                dt = _to_date(row.get("日期"))
                if dt is None:
                    continue
                cn_v = _to_float(row.get("中国国债收益率10年"))
                us_v = _to_float(row.get("美国国债收益率10年"))
                if cn_v is not None:
                    cn_rows.append(MacroObsRow("cn_10y_cgb", dt, cn_v, "pct", src))
                if us_v is not None:
                    us_rows.append(MacroObsRow("us_10y_ust", dt, us_v, "pct", src))
    except PublicSourceError:
        pass

    if not cn_rows:
        end_dt = date.today()
        fb_start = max(eff_start, end_dt - timedelta(days=350))
        df_cb = call_with_timeout_and_retry(
            lambda: ak.bond_china_yield(
                start_date=fb_start.strftime("%Y%m%d"),
                end_date=end_dt.strftime("%Y%m%d"),
            ),
            timeout_seconds=timeout_seconds,
        )
        if df_cb is not None and not df_cb.empty:
            sub = df_cb[df_cb["曲线名称"].astype(str).str.contains("中债国债收益率曲线", na=False)]
            for _, row in sub.iterrows():
                dt = _to_date(row.get("日期"))
                val = _to_float(row.get("10年"))
                if dt is not None and val is not None:
                    cn_rows.append(MacroObsRow("cn_10y_cgb", dt, val, "pct", "中债估值中心 (bond_china_yield)"))

    if not us_rows:
        def _fetch_fred() -> str:
            r = requests.get(
                "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10",
                headers={"User-Agent": "bruce-observer/0.1.0"},
                timeout=min(timeout_seconds, 15.0),
            )
            r.raise_for_status()
            return r.text

        csv_txt = call_with_timeout_and_retry(_fetch_fred, timeout_seconds=timeout_seconds)
        for line in csv_txt.splitlines()[1:]:
            parts = line.split(",")
            if len(parts) < 2:
                continue
            dt = _to_date(parts[0])
            val = _to_float(parts[1])
            if dt is not None and dt >= eff_start and val is not None:
                us_rows.append(MacroObsRow("us_10y_ust", dt, val, "pct", "FRED (DGS10)"))

    if not cn_rows and not us_rows:
        raise PublicSourceError("中债 10Y 与美债 10Y 主备源均无有效返回")
    return {"cn_10y_cgb": cn_rows, "us_10y_ust": us_rows}


def fetch_dr007(*, timeout_seconds: float = 25.0) -> list[MacroObsRow]:
    """拉取银银间 7 天质押式回购定盘利率 (`FDR007` -> `dr007`, %)。"""
    rows: list[MacroObsRow] = []
    try:
        df = call_with_timeout_and_retry(
            lambda: ak.interest_rate_repo_query_cm(symbol="银银间回购定盘利率"),
            timeout_seconds=timeout_seconds,
        )
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                dt = _to_date(r.get("date"))
                val = _to_float(r.get("FDR007"))
                if dt is not None and val is not None:
                    rows.append(
                        MacroObsRow("dr007", dt, val, "pct", "中国外汇交易中心 (CFETS FDR007)")
                    )
    except PublicSourceError:
        pass

    if not rows:
        end_dt = date.today()
        start_dt = end_dt - timedelta(days=28)
        df_h = call_with_timeout_and_retry(
            lambda: ak.interest_rate_repo_hist_cm(
                start_date=start_dt.strftime("%Y%m%d"),
                end_date=end_dt.strftime("%Y%m%d"),
            ),
            timeout_seconds=timeout_seconds,
        )
        if df_h is not None and not df_h.empty:
            for _, r in df_h.iterrows():
                dt = _to_date(r.get("date"))
                val = _to_float(r.get("FDR007"))
                if dt is not None and val is not None:
                    rows.append(
                        MacroObsRow("dr007", dt, val, "pct", "中国外汇交易中心 (CFETS FDR007 hist)")
                    )

    if not rows:
        raise PublicSourceError("CFETS FDR007 未返回有效记录")
    return rows


def fetch_ncd_1y_aaa(
    *,
    days: int = 365,
    timeout_seconds: float = 25.0,
) -> list[MacroObsRow]:
    """拉取 1Y AAA 商业银行债券收益率 (`ncd_1y_aaa`, %，中债估值中心官方曲线)。"""
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=max(days, 30))
    rows: list[MacroObsRow] = []

    cur_end = end_dt
    while cur_end >= start_dt:
        cur_start = max(start_dt, cur_end - timedelta(days=349))
        s_str = cur_start.strftime("%Y%m%d")
        e_str = cur_end.strftime("%Y%m%d")
        df = call_with_timeout_and_retry(
            lambda s=s_str, e=e_str: ak.bond_china_yield(start_date=s, end_date=e),
            timeout_seconds=timeout_seconds,
        )
        if df is not None and not df.empty and "曲线名称" in df.columns:
            sub = df[df["曲线名称"].astype(str).str.contains("商业银行普通债收益率曲线\\(AAA\\)", na=False)]
            for _, r in sub.iterrows():
                dt = _to_date(r.get("日期"))
                val = _to_float(r.get("1年"))
                if dt is not None and val is not None:
                    rows.append(
                        MacroObsRow(
                            "ncd_1y_aaa",
                            dt,
                            val,
                            "pct",
                            "中债估值中心 (中债商业银行普通债AAA 1Y)",
                        )
                    )
        cur_end = cur_start - timedelta(days=1)

    if not rows:
        raise PublicSourceError("中债估值中心未返回 1Y AAA 商业银行债收益率数据")
    return rows


def fetch_usdcnh(*, timeout_seconds: float = 20.0) -> list[MacroObsRow]:
    """拉取美元兑离岸人民币 (`usdcnh`) 日频收盘汇率（主源新浪财经，零 push2 限流）。"""
    rows: list[MacroObsRow] = []

    def _fetch_sina() -> str:
        url = "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var%20_fx=/NewForexService.getDayKLine?symbol=fx_susdcnh"
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
            timeout=min(timeout_seconds, 15.0),
        )
        r.raise_for_status()
        return r.text

    try:
        txt = call_with_timeout_and_retry(_fetch_sina, timeout_seconds=timeout_seconds)
        start_i = txt.find('("')
        end_i = txt.rfind('")')
        if start_i >= 0 and end_i > start_i:
            raw_bars = txt[start_i + 2 : end_i].split("|")
            for bar in raw_bars:
                parts = [p.strip() for p in bar.split(",")]
                if len(parts) < 5:
                    continue
                dt = _to_date(parts[0])
                close_v = _to_float(parts[4])
                if dt is not None and close_v is not None and close_v > 0:
                    rows.append(MacroObsRow("usdcnh", dt, close_v, "ratio", "新浪财经外汇 (fx_susdcnh)"))
    except PublicSourceError:
        pass

    if not rows:
        df = call_with_timeout_and_retry(
            lambda: ak.fx_hist_em(symbol="USDCNH"),
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if df is not None and not df.empty:
            date_col = "日期" if "日期" in df.columns else df.columns[0]
            close_col = "收盘" if "收盘" in df.columns else ("最新价" if "最新价" in df.columns else df.columns[-1])
            for _, r in df.iterrows():
                dt = _to_date(r.get(date_col))
                val = _to_float(r.get(close_col))
                if dt is not None and val is not None and val > 0:
                    rows.append(MacroObsRow("usdcnh", dt, val, "ratio", "东方财富外汇 (USDCNH)"))

    if not rows:
        raise PublicSourceError("USDCNH 主备源均未返回有效数据")
    return rows


def fetch_cnh_hibor(
    tenor: str,
    *,
    timeout_seconds: float = 25.0,
) -> list[MacroObsRow]:
    """拉取香港离岸人民币 HIBOR（`tenor` 取 `'on'` 或 `'1w'`）。"""
    tenor_map = {
        "on": ("cnh_hibor_on", "隔夜", "ON-定价"),
        "1w": ("cnh_hibor_1w", "1周", "1W-定价"),
    }
    if tenor not in tenor_map:
        raise ValueError(f"不支持的 CNH HIBOR 期限: {tenor!r}")
    series_id, em_ind, js_col = tenor_map[tenor]
    rows: list[MacroObsRow] = []

    try:
        df = call_with_timeout_and_retry(
            lambda: ak.interest_rate_interbank_em(
                market="香港银行同业拆借市场",
                symbol="Hibor人民币",
                indicator=em_ind,
            ),
            timeout_seconds=timeout_seconds,
        )
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                dt = _to_date(r.get("报告日"))
                val = _to_float(r.get("利率"))
                if dt is not None and val is not None:
                    rows.append(
                        MacroObsRow(series_id, dt, val, "pct", f"东方财富/TMA (CNH HIBOR {em_ind})")
                    )
    except PublicSourceError:
        pass

    if not rows:
        df_js = call_with_timeout_and_retry(
            lambda: ak.interest_rate_hibor_js(),
            timeout_seconds=timeout_seconds,
        )
        if df_js is not None and not df_js.empty and js_col in df_js.columns:
            for _, r in df_js.iterrows():
                dt = _to_date(r.get("日期"))
                val = _to_float(r.get(js_col))
                if dt is not None and val is not None:
                    rows.append(MacroObsRow(series_id, dt, val, "pct", f"金十数据 (HIBOR {js_col})"))

    if not rows:
        raise PublicSourceError(f"CNH HIBOR ({tenor}) 主备源均未返回有效数据")
    return rows


PBC_OMO_BASE_URL = "https://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/125475/"
_PBC_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_PBC_AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*亿元")
_PBC_RATE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_PBC_TENOR_RE = re.compile(r"(隔夜|(\d+)\s*天)")
_PBC_PROSE_OP_RE = re.compile(
    r"开展了\s*(\d+(?:\.\d+)?)\s*亿元\s*(隔夜|\d+\s*天)期?\s*(逆回购|正回购)操作"
)


@dataclass(frozen=True)
class PbcOmoOperation:
    """中国人民银行单笔公开市场正/逆回购操作明细。"""

    op_date: date
    op_type: str  # reverse_repo | repo
    tenor_days: int
    amount_yi: float
    rate_pct: float | None = None


def _normalize_pbc_text(raw: str) -> str:
    """清洗人行公告 HTML 中偶发拆分的数字/小数点空白（如 `1. 25 %` -> `1.25%`）。"""
    txt = re.sub(r"\s+", " ", raw).strip()
    txt = re.sub(r"(\d)\s*\.\s*(\d)", r"\1.\2", txt)
    txt = re.sub(r"(\d)\s+(%|亿元|天)", r"\1\2", txt)
    return txt


def _parse_tenor_days(text: str) -> int | None:
    m = _PBC_TENOR_RE.search(text)
    if not m:
        return None
    if m.group(1) == "隔夜":
        return 1
    if m.group(2):
        return int(m.group(2))
    return None


def parse_pbc_omo_bulletin_html(
    html: str,
    *,
    fallback_date: date | None = None,
) -> tuple[date | None, list[PbcOmoOperation]]:
    """解析单篇中国人民银行《公开市场业务交易公告》正文，提取操作日期与逐笔正/逆回购操作。"""
    soup = BeautifulSoup(html, "html.parser")
    zoom = soup.find(id="zoom") or soup
    body_text = _normalize_pbc_text(zoom.get_text(" ", strip=True))

    op_date = fallback_date
    m_dt = _PBC_DATE_RE.search(body_text)
    if m_dt:
        try:
            op_date = date(int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3)))
        except ValueError:
            pass
    if op_date is None:
        return None, []

    # 明确未开展操作日（当日投放为 0，但历史到期仍会产生净回笼）
    if any(kw in body_text for kw in ("未开展逆回购操作", "不开展公开市场操作", "未开展公开市场操作")):
        return op_date, []

    default_op_type = "repo" if ("正回购操作" in body_text and "逆回购操作" not in body_text) else "reverse_repo"
    ops: list[PbcOmoOperation] = []

    # 1. 优先从公告内嵌的规范表格中逐行提取（支持同日 7天 + 14天 多期限并行操作）
    for tbl in zoom.find_all("table"):
        # 仅解析叶子数据表（排除外层布局嵌套表）
        if tbl.find("table") is not None:
            continue
        rows = tbl.find_all("tr")
        if len(rows) < 2:
            continue
        header_cells = [_normalize_pbc_text(c.get_text(" ", strip=True)) for c in rows[0].find_all(["th", "td"])]
        header_join = " ".join(header_cells)
        if "期限" not in header_join or not any(k in header_join for k in ("中标量", "操作量", "交易量")):
            continue

        # 定位列索引
        idx_tenor = next((i for i, h in enumerate(header_cells) if "期限" in h), 0)
        idx_rate = next((i for i, h in enumerate(header_cells) if "利率" in h), None)
        idx_amt = next((i for i, h in enumerate(header_cells) if "中标量" in h), None)
        if idx_amt is None:
            idx_amt = next((i for i, h in enumerate(header_cells) if ("操作量" in h or "交易量" in h)), None)
        if idx_amt is None:
            continue

        for tr in rows[1:]:
            cells = [_normalize_pbc_text(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
            if len(cells) <= max(idx_tenor, idx_amt):
                continue
            tenor = _parse_tenor_days(cells[idx_tenor])
            m_amt = _PBC_AMOUNT_RE.search(cells[idx_amt])
            amt = float(m_amt.group(1)) if m_amt else _to_float(cells[idx_amt])
            if tenor is None or amt is None or amt < 0:
                continue
            rate = None
            if idx_rate is not None and idx_rate < len(cells):
                m_r = _PBC_RATE_RE.search(cells[idx_rate])
                rate = float(m_r.group(1)) if m_r else _to_float(cells[idx_rate])
            ops.append(PbcOmoOperation(op_date, default_op_type, tenor, amt, rate))

    # 2. 若未找到规范表格，回退到公告正文句子正则解析
    if not ops:
        for m in _PBC_PROSE_OP_RE.finditer(body_text):
            amt = float(m.group(1))
            tenor = _parse_tenor_days(m.group(2))
            op_t = "reverse_repo" if m.group(3) == "逆回购" else "repo"
            if tenor is not None:
                m_r = _PBC_RATE_RE.search(body_text)
                rate = float(m_r.group(1)) if m_r else None
                ops.append(PbcOmoOperation(op_date, op_t, tenor, amt, rate))

    return op_date, ops


def compute_omo_net_injection_series(
    daily_ops: dict[date, list[PbcOmoOperation]],
    *,
    warmup_days: int = 14,
) -> list[MacroObsRow]:
    """按人行顺延工作日规则将每日正/逆回购精确轧差为每日净投放 (`omo_net_injection`, 亿元)。

    - 逆回购投放记为 `+amount`，到期回收记为 `-amount`；正回购方向相反；
    - 若名义到期日 `op_date + tenor_days` 落于周末或节假日，顺延至列表中的下一个公开市场工作日；
    - Fail-Closed 预热保护：剔除最早 `warmup_days` 自然日内的结果，防止窗外历史未到期回笼漏算。
    """
    if not daily_ops:
        return []
    sorted_dates = sorted(daily_ops.keys())
    injection_by_day: dict[date, float] = {d: 0.0 for d in sorted_dates}
    maturity_by_day: dict[date, float] = {d: 0.0 for d in sorted_dates}

    for d in sorted_dates:
        for op in daily_ops[d]:
            sign = 1.0 if op.op_type == "reverse_repo" else -1.0
            signed_amt = sign * float(op.amount_yi)
            injection_by_day[d] += signed_amt

            nominal_maturity = d + timedelta(days=op.tenor_days)
            pos = bisect.bisect_left(sorted_dates, nominal_maturity)
            if pos < len(sorted_dates):
                mat_day = sorted_dates[pos]
                maturity_by_day[mat_day] += signed_amt

    cutoff = sorted_dates[0] + timedelta(days=max(warmup_days, 0))
    source_label = "中国人民银行官网 (公开市场业务交易公告)"
    rows: list[MacroObsRow] = []
    for d in sorted_dates:
        if d < cutoff:
            continue
        net_yi = round(injection_by_day[d] - maturity_by_day[d], 4)
        rows.append(MacroObsRow("omo_net_injection", d, net_yi, "cny_yi", source_label))
    return rows


def fetch_omo_net_injection(
    *,
    pages: int = 4,
    cache_dir: Path | None = None,
    timeout_seconds: float = 25.0,
) -> list[MacroObsRow]:
    """从中国人民银行官网抓取近期公开市场业务交易公告并计算每日净投放（亿元）。"""
    cfg = load_config()
    pbc_cache = (cache_dir or (cfg.cache_dir / "pbc_omo")).resolve()
    pbc_cache.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

    # 1. 抓取公告目录页（每页 20 篇，4 页约 80 个交易日 / 4 个月）
    bulletin_links: dict[str, tuple[str, date | None]] = {}
    for pg in range(1, max(1, pages) + 1):
        pg_url = PBC_OMO_BASE_URL + ("index.html" if pg == 1 else f"17081-{pg}.html")

        def _get_page(u: str = pg_url) -> str:
            r = requests.get(u, headers=headers, timeout=min(timeout_seconds, 12.0))
            r.raise_for_status()
            r.encoding = "utf-8"
            return r.text

        html = call_with_timeout_and_retry(_get_page, timeout_seconds=timeout_seconds, max_retries=1)
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a"):
            title = a.get_text(strip=True)
            href = a.get("href") or ""
            if "公开市场业务交易公告" not in title or "/125475/20" not in href:
                continue
            full_url = "https://www.pbc.gov.cn" + href if href.startswith("/") else href
            parts = [p for p in href.split("/") if p]
            bid = parts[-2] if len(parts) >= 2 and parts[-1].endswith(".html") else parts[-1]
            fb_date = None
            if len(bid) >= 8 and bid[:8].isdigit():
                try:
                    fb_date = date(int(bid[:4]), int(bid[4:6]), int(bid[6:8]))
                except ValueError:
                    fb_date = None
            bulletin_links[bid] = (full_url, fb_date)

    if not bulletin_links:
        raise PublicSourceError("中国人民银行官网公开市场公告列表未解析到有效链接")

    # 2. 读取本地缓存并并发抓取未缓存的历史/当日公告正文（历史公告不可变，永久缓存）
    daily_ops: dict[date, list[PbcOmoOperation]] = {}
    to_fetch: list[tuple[str, str, date | None]] = []

    for bid, (url, fb_date) in bulletin_links.items():
        cpath = pbc_cache / f"{bid}.json"
        if cpath.exists():
            try:
                cached = json.loads(cpath.read_text(encoding="utf-8"))
                od = _to_date(cached.get("op_date"))
                if od is not None:
                    ops_list = [
                        PbcOmoOperation(
                            op_date=od,
                            op_type=str(o["op_type"]),
                            tenor_days=int(o["tenor_days"]),
                            amount_yi=float(o["amount_yi"]),
                            rate_pct=_to_float(o.get("rate_pct")),
                        )
                        for o in cached.get("ops", [])
                    ]
                    daily_ops.setdefault(od, []).extend(ops_list)
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                pass
        to_fetch.append((bid, url, fb_date))

    def _fetch_bulletin(item: tuple[str, str, date | None]) -> tuple[str, date | None, list[PbcOmoOperation]]:
        bid, url, fb_dt = item

        def _req() -> str:
            r = requests.get(url, headers=headers, timeout=min(timeout_seconds, 12.0))
            r.raise_for_status()
            r.encoding = "utf-8"
            return r.text

        html_b = call_with_timeout_and_retry(_req, timeout_seconds=timeout_seconds, max_retries=1)
        od, ops_parsed = parse_pbc_omo_bulletin_html(html_b, fallback_date=fb_dt)
        if od is not None:
            payload = {
                "bulletin_id": bid,
                "op_date": od.isoformat(),
                "ops": [
                    {
                        "op_type": o.op_type,
                        "tenor_days": o.tenor_days,
                        "amount_yi": o.amount_yi,
                        "rate_pct": o.rate_pct,
                    }
                    for o in ops_parsed
                ],
            }
            cpath = pbc_cache / f"{bid}.json"
            tmp = cpath.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cpath)
        return bid, od, ops_parsed

    if to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_fetch_bulletin, item) for item in to_fetch]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    _, od, ops_parsed = fut.result()
                    if od is not None:
                        daily_ops.setdefault(od, []).extend(ops_parsed)
                except Exception:
                    continue

    # 3. 精确轧差计算每日净投放（剔除前 14 天预热窗口防历史到期漏算）
    rows = compute_omo_net_injection_series(daily_ops, warmup_days=14)
    if not rows:
        raise PublicSourceError("中国人民银行公开市场公告未能计算出有效净投放序列")
    return rows


# ----------------------------------------------------------------------
# L1 编排器（每条序列独立 etl_runs 审计 + Fail-Closed 互不阻断）
# ----------------------------------------------------------------------


def run_macro_series_job(
    db: BruceDB,
    *,
    series_id: str,
    layer: str,
    fetcher: Callable[[], list[MacroObsRow]],
    write_db: bool,
) -> SeriesProbeReport:
    """运行单条宏观/结构序列采集并做独立 etl_runs 审计（失败不阻断其他序列）。"""
    t0 = time.perf_counter()
    run_id = db.start_etl_run(f"sync_public_{series_id}", f"public_{layer}") if write_db else None
    try:
        rows = fetcher()
        if not rows:
            raise PublicSourceError(f"{series_id} 返回空记录集")
        rows_written = upsert_macro_series_rows(db, rows) if write_db else 0
        dates = [r.obs_date for r in rows if r.obs_date is not None]
        min_dt = min(dates) if dates else None
        max_dt = max(dates) if dates else None
        src = rows[-1].source if rows else f"public_{layer}"
        elapsed = time.perf_counter() - t0
        if run_id is not None:
            db.finish_etl_run(run_id, status="success", rows_affected=rows_written, as_of_date=max_dt)
        return SeriesProbeReport(
            series_id=series_id,
            layer=layer,
            status="ok",
            source=src,
            rows_fetched=len(rows),
            rows_written=rows_written,
            min_date=min_dt,
            max_date=max_dt,
            elapsed_seconds=elapsed,
        )
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        err_msg = f"{type(exc).__name__}: {exc}"
        if run_id is not None:
            db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err_msg)
        return SeriesProbeReport(
            series_id=series_id,
            layer=layer,
            status="failed",
            source=f"public_{layer}",
            rows_fetched=0,
            rows_written=0,
            min_date=None,
            max_date=None,
            elapsed_seconds=elapsed,
            error=err_msg,
        )


def sync_l1_public_macro(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    write_db: bool = True,
    include_omo: bool = True,
) -> list[SeriesProbeReport]:
    """逐条同步 L1 环境层全部公开宏观序列；任一序列失败仅记录 failed，绝不阻断其余序列。"""
    _ = config or load_config()
    reports: list[SeriesProbeReport] = []

    t0 = time.perf_counter()
    yield_cache: dict[str, list[MacroObsRow]] = {}
    yield_err: str | None = None
    try:
        yield_cache = fetch_cn_us_10y_yields()
    except Exception as exc:
        yield_err = f"{type(exc).__name__}: {exc}"

    for sid in ("cn_10y_cgb", "us_10y_ust"):
        if yield_err is not None or not yield_cache.get(sid):
            err_txt = yield_err or f"{sid} 返回为空"
            run_id = db.start_etl_run(f"sync_public_{sid}", "public_l1") if write_db else None
            if run_id is not None:
                db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err_txt)
            reports.append(
                SeriesProbeReport(
                    series_id=sid,
                    layer="l1",
                    status="failed",
                    source="public_l1",
                    rows_fetched=0,
                    rows_written=0,
                    min_date=None,
                    max_date=None,
                    elapsed_seconds=time.perf_counter() - t0,
                    error=err_txt,
                )
            )
        else:
            sub_rows = yield_cache[sid]
            reports.append(
                run_macro_series_job(
                    db,
                    series_id=sid,
                    layer="l1",
                    fetcher=lambda r=sub_rows: r,
                    write_db=write_db,
                )
            )

    jobs: list[tuple[str, Callable[[], list[MacroObsRow]]]] = [
        ("dr007", fetch_dr007),
        ("ncd_1y_aaa", fetch_ncd_1y_aaa),
        ("usdcnh", fetch_usdcnh),
        ("cnh_hibor_on", lambda: fetch_cnh_hibor("on")),
        ("cnh_hibor_1w", lambda: fetch_cnh_hibor("1w")),
    ]
    if include_omo:
        jobs.append(("omo_net_injection", fetch_omo_net_injection))

    for sid, fn in jobs:
        reports.append(run_macro_series_job(db, series_id=sid, layer="l1", fetcher=fn, write_db=write_db))

    return reports
