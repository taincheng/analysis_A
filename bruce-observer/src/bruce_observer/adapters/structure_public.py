"""L2 结构层公开免费数据源适配器（带超时、退避重试与 Fail-Closed 单序列隔离）。

架构契约与避坑原则：
1. 估值与总市值/GDP：
   - `hs300_pe_ttm`：统一采用乐咕乐股 `stock_index_pe_lg('沪深300')` 滚动市盈率（TTM，单源同口径，严禁混入中证官网静态 `市盈率1` 造成口径跳变；仅在主源完全失败时兜底）
   - `full_a_pe_equal` / `full_a_pe_median`：乐咕乐股 `stock_a_ttm_lyr()`
   - `full_a_pe_cap`：统一采用沪深官方市盈率按总市值调和加权（历史月报 + 最新上深交易所日频总市值同口径延伸；严禁直接覆盖中证 000985 `市盈率1` 造成跨口径断层）
   - `full_a_total_mktcap_yi`：月度 `macro_china_stock_market_cap()` + 最新日频上交所（亿元）+ 深交所（元 ÷ 1e8）
   - `cn_gdp_ttm_yi`：国家统计局季度累计 `macro_china_gdp()` 严格拆分单季后做 4 季度滚动 TTM，附 +18 天发布滞后 `published_at`
2. 国家队持仓（`raw_national_team_holdings`）：
   - 严禁按持仓市值或持股家数判增减，严格记录持股数量 `shares_held` 与占总股本比例 `pct_total_shares`；
   - 合并中央汇金投资有限责任公司 + 中央汇金资产管理有限责任公司为 `huijin`，中国证券金融股份有限公司为 `csf`；
   - 强制附加法定季报披露截止日 `disclosure_deadline` 防止回测前视偏差。
3. 宽基 ETF 每日份额（`ref_etf_pool` + `raw_etf_shares_daily`）：
   - 坚决不使用端内专用的 `etf-flow/net-inflow-historical`；
   - 从上交所/深交所公开份额接口获取原始份额，并验证同花顺 `/api/fund/corporate-actions/dividends` 连通性用于后续除权/拆分清洗。
4. 港股验证器（`hsi_close` & `hstech_close`）：
   - 只看香港（恒生指数 & 恒生科技），主源新浪财经 `index_hk_daily_sina` 避开东财 `push2` 限流。
"""

from __future__ import annotations

import calendar
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd
import requests
import yaml

from bruce_observer.adapters.base import (
    PublicSourceError,
    SeriesProbeReport,
    call_with_timeout_and_retry,
)
from bruce_observer.adapters.hithink_rest import HithinkRestAdapter
from bruce_observer.adapters.macro_public import (
    MacroObsRow,
    _to_date,
    _to_float,
    run_macro_series_job,
    upsert_macro_series_rows,
)
from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB

# 19 只旗舰宽基 ETF 初版池（Phase 2 采集底座，Phase 3 参数标定）
DRAFT_ETF_POOL_19: tuple[tuple[str, str, str], ...] = (
    ("510300.SH", "华泰柏瑞沪深300ETF", "hs300"),
    ("510310.SH", "易方达沪深300ETF", "hs300"),
    ("510330.SH", "华夏沪深300ETF", "hs300"),
    ("159919.SZ", "嘉实沪深300ETF", "hs300"),
    ("510500.SH", "南方中证500ETF", "csi500"),
    ("512500.SH", "华夏中证500ETF", "csi500"),
    ("159922.SZ", "嘉实中证500ETF", "csi500"),
    ("512100.SH", "南方中证1000ETF", "csi1000"),
    ("159845.SZ", "华夏中证1000ETF", "csi1000"),
    ("560010.SH", "广发中证1000ETF", "csi1000"),
    ("510050.SH", "华夏上证50ETF", "sse50"),
    ("510100.SH", "易方达上证50ETF", "sse50"),
    ("159915.SZ", "易方达创业板ETF", "chinext"),
    ("159949.SZ", "华安创业板50ETF", "chinext"),
    ("588000.SH", "华夏科创50ETF", "star50"),
    ("588080.SH", "易方达科创50ETF", "star50"),
    ("512050.SH", "华夏中证A500ETF", "a500"),
    ("159338.SZ", "国泰中证A500ETF", "a500"),
    ("563360.SH", "华泰柏瑞中证A500ETF", "a500"),
)

# 国家队官方实体名称映射（严格区分中央汇金与中证金融）
NATIONAL_TEAM_ENTITIES: tuple[tuple[str, str], ...] = (
    ("huijin", "中央汇金投资有限责任公司"),
    ("huijin", "中央汇金资产管理有限责任公司"),
    ("csf", "中国证券金融股份有限公司"),
)

_GDP_QUARTER_RE = re.compile(r"^(\d{4})年第1(?:-([234]))?季度$")
_CN_MONTH_RE = re.compile(r"^(\d{4})年(\d{1,2})月份$")


# ----------------------------------------------------------------------
# 纯函数工具（严格单测锁定）
# ----------------------------------------------------------------------


def compute_gdp_ttm_from_cumulative(cumulative_records: list[tuple[str, float]]) -> list[MacroObsRow]:
    """将国家统计局季度累计 GDP（亿元）还原为单季 GDP 并计算 4 季度滚动 TTM 年化 GDP。"""
    cum_map: dict[tuple[int, int], float] = {}
    for label, val in cumulative_records:
        if val is None or pd.isna(val):
            continue
        m = _GDP_QUARTER_RE.match(str(label).strip())
        if not m:
            continue
        yr = int(m.group(1))
        q = int(m.group(2)) if m.group(2) else 1
        cum_map[(yr, q)] = float(val)

    # 拆分为各独立单季
    standalone: dict[tuple[int, int], float] = {}
    for (yr, q), c_val in sorted(cum_map.items()):
        if q == 1:
            standalone[(yr, 1)] = c_val
        else:
            prev = cum_map.get((yr, q - 1))
            if prev is not None:
                standalone[(yr, q)] = c_val - prev

    # 计算严格连续 4 个季度的滚动 TTM
    q_end_md = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
    rows: list[MacroObsRow] = []
    for (yr, q) in sorted(standalone.keys()):
        needed: list[tuple[int, int]] = []
        cy, cq = yr, q
        for _ in range(4):
            needed.append((cy, cq))
            cq -= 1
            if cq == 0:
                cq = 4
                cy -= 1
        if all(k in standalone for k in needed):
            ttm_val = sum(standalone[k] for k in needed)
            m_end, d_end = q_end_md[q]
            obs_dt = date(yr, m_end, d_end)
            # 国家统计局通常于季末后约 15-20 天公布季度 GDP，保守记 +18 天防回测前视偏差
            pub_dt = datetime.combine(obs_dt + timedelta(days=18), datetime.min.time())
            rows.append(
                MacroObsRow(
                    series_id="cn_gdp_ttm_yi",
                    obs_date=obs_dt,
                    value=ttm_val,
                    unit="cny_yi",
                    source="国家统计局 (macro_china_gdp 4Q滚动TTM)",
                    published_at=pub_dt,
                )
            )
    return rows


def compute_harmonic_cap_weighted_pe(
    sh_mktcap: float,
    sh_pe: float,
    sz_mktcap: float,
    sz_pe: float,
) -> float | None:
    """按沪深总市值计算调和加权全市场 PE = (M_SH + M_SZ) / (M_SH/PE_SH + M_SZ/PE_SZ)。"""
    if sh_mktcap <= 0 or sz_mktcap <= 0 or sh_pe <= 0 or sz_pe <= 0:
        return None
    total_earnings = (sh_mktcap / sh_pe) + (sz_mktcap / sz_pe)
    if total_earnings <= 0:
        return None
    return (sh_mktcap + sz_mktcap) / total_earnings


def statutory_disclosure_deadline(report_period: date) -> date | None:
    """返回 A 股定期报告法定披露截止日（仅接受标准季末日期 03-31/06-30/09-30/12-31）。"""
    md = (report_period.month, report_period.day)
    if md == (3, 31):
        return date(report_period.year, 4, 30)
    if md == (6, 30):
        return date(report_period.year, 8, 31)
    if md == (9, 30):
        return date(report_period.year, 10, 31)
    if md == (12, 31):
        return date(report_period.year + 1, 4, 30)
    return None


def aggregate_national_team_records(raw_records: list[dict[str, Any]]) -> list[tuple]:
    """清洗并按 (report_period, holder_group, thscode) 汇总国家队持股股数与占总股本比例。

    严禁按市值或家数判增减；同一实体组（如汇金投资 + 汇金资管同持一只银行股）按股数相加。
    """
    agg: dict[tuple[date, str, str], dict[str, Any]] = {}
    for rec in raw_records:
        rp = _to_date(rec.get("report_period"))
        if rp is None:
            continue
        deadline = statutory_disclosure_deadline(rp)
        if deadline is None:
            continue  # 跳过非标准季报日（如临时公告日）
        grp = str(rec.get("holder_group") or "").strip().lower()
        code = str(rec.get("thscode") or "").strip().upper()
        shares = _to_float(rec.get("shares_held"))
        if grp not in ("huijin", "csf") or not code or shares is None or shares < 0:
            continue
        pct = _to_float(rec.get("pct_total_shares"))
        mv = _to_float(rec.get("market_value_cny"))
        src = str(rec.get("source") or "东方财富数据中心 (RPT_F10_EH_HOLDERS)")

        key = (rp, grp, code)
        if key not in agg:
            agg[key] = {
                "deadline": deadline,
                "shares": int(round(shares)),
                "pct": pct,
                "mv": mv,
                "source": src,
            }
        else:
            agg[key]["shares"] += int(round(shares))
            if pct is not None:
                agg[key]["pct"] = (agg[key]["pct"] or 0.0) + pct
            if mv is not None:
                agg[key]["mv"] = (agg[key]["mv"] or 0.0) + mv

    return [
        (
            rp,
            v["deadline"],
            grp,
            code,
            v["shares"],
            v["pct"],
            v["mv"],
            v["source"],
        )
        for (rp, grp, code), v in sorted(agg.items())
    ]


# ----------------------------------------------------------------------
# L2 公开序列采集函数
# ----------------------------------------------------------------------


def fetch_hs300_pe_ttm(*, timeout_seconds: float = 25.0) -> list[MacroObsRow]:
    """拉取沪深 300 历史滚动 PE (`hs300_pe_ttm`)：保持乐咕乐股 TTM 单口径一致，绝不混入中证静态市盈率1造成跳变。"""
    rows_by_date: dict[date, MacroObsRow] = {}

    try:
        df_lg = call_with_timeout_and_retry(
            lambda: ak.stock_index_pe_lg(symbol="沪深300"),
            timeout_seconds=timeout_seconds,
        )
        if df_lg is not None and not df_lg.empty:
            col = "滚动市盈率" if "滚动市盈率" in df_lg.columns else "静态市盈率"
            for _, r in df_lg.iterrows():
                dt = _to_date(r.get("日期"))
                val = _to_float(r.get(col))
                if dt is not None and val is not None and val > 0:
                    rows_by_date[dt] = MacroObsRow(
                        "hs300_pe_ttm", dt, val, "multiple", "乐咕乐股 (stock_index_pe_lg 沪深300)"
                    )
    except PublicSourceError:
        pass

    # 仅在主源完全不可用且返回空表时，回退至中证官网兜底（绝不与乐咕乐股混频拼接）
    if not rows_by_date:
        try:
            df_csi = call_with_timeout_and_retry(
                lambda: ak.index_value_csindex(symbol="000300"),
                timeout_seconds=15.0,
                max_retries=1,
            )
            if df_csi is not None and not df_csi.empty and "市盈率1" in df_csi.columns:
                for _, r in df_csi.iterrows():
                    dt = _to_date(r.get("日期"))
                    val = _to_float(r.get("市盈率1"))
                    if dt is not None and val is not None and val > 0:
                        rows_by_date[dt] = MacroObsRow(
                            "hs300_pe_ttm", dt, val, "multiple", "中证指数官网兜底 (index_value_csindex 000300)"
                        )
        except PublicSourceError:
            pass

    if not rows_by_date:
        raise PublicSourceError("沪深 300 PE 未返回有效数据")
    return [rows_by_date[d] for d in sorted(rows_by_date)]


def fetch_full_a_pe_equal(*, timeout_seconds: float = 25.0) -> dict[str, list[MacroObsRow]]:
    """拉取全 A 滚动 PE 等权均值 (`full_a_pe_equal`) 与中位数 (`full_a_pe_median`)。"""
    df = call_with_timeout_and_retry(
        lambda: ak.stock_a_ttm_lyr(),
        timeout_seconds=timeout_seconds,
    )
    if df is None or df.empty:
        raise PublicSourceError("stock_a_ttm_lyr 返回空表")
    eq_rows: list[MacroObsRow] = []
    med_rows: list[MacroObsRow] = []
    src = "乐咕乐股 (stock_a_ttm_lyr)"
    for _, r in df.iterrows():
        dt = _to_date(r.get("date"))
        if dt is None:
            continue
        avg_pe = _to_float(r.get("averagePETTM"))
        med_pe = _to_float(r.get("middlePETTM"))
        if avg_pe is not None and avg_pe > 0:
            eq_rows.append(MacroObsRow("full_a_pe_equal", dt, avg_pe, "multiple", src))
        if med_pe is not None and med_pe > 0:
            med_rows.append(MacroObsRow("full_a_pe_median", dt, med_pe, "multiple", src))
    if not eq_rows:
        raise PublicSourceError("stock_a_ttm_lyr 未包含有效 averagePETTM")
    return {"full_a_pe_equal": eq_rows, "full_a_pe_median": med_rows}


def fetch_full_a_pe_cap_and_mktcap(
    *,
    timeout_seconds: float = 25.0,
) -> dict[str, list[MacroObsRow]]:
    """拉取全 A 市值加权 PE (`full_a_pe_cap`) 与全 A 总市值亿元 (`full_a_total_mktcap_yi`)。"""
    mkt_by_date: dict[date, MacroObsRow] = {}
    pe_cap_by_date: dict[date, MacroObsRow] = {}

    # 1. 历史月度上深总市值（2008-2026，亿元）
    monthly_caps: dict[tuple[int, int], tuple[date, float, float]] = {}
    try:
        df_mc = call_with_timeout_and_retry(
            lambda: ak.macro_china_stock_market_cap(),
            timeout_seconds=timeout_seconds,
        )
        if df_mc is not None and not df_mc.empty:
            for _, r in df_mc.iterrows():
                m = _CN_MONTH_RE.match(str(r.get("数据日期") or "").strip())
                if not m:
                    continue
                yr, mo = int(m.group(1)), int(m.group(2))
                sh_v = _to_float(r.get("市价总值-上海"))
                sz_v = _to_float(r.get("市价总值-深圳"))
                if sh_v is not None and sz_v is not None and sh_v > 0 and sz_v > 0:
                    last_day = date(yr, mo, calendar.monthrange(yr, mo)[1])
                    monthly_caps[(yr, mo)] = (last_day, sh_v, sz_v)
                    mkt_by_date[last_day] = MacroObsRow(
                        "full_a_total_mktcap_yi",
                        last_day,
                        sh_v + sz_v,
                        "cny_yi",
                        "东方财富/交易所月报 (macro_china_stock_market_cap 沪深合计)",
                    )
    except PublicSourceError:
        pass

    # 2. 最新日频上深总市值（提取上交所 `报告时间` 并传入深交所，确保沪深 100% 同日对齐）
    latest_daily_caps: tuple[date, float, float] | None = None
    try:
        df_sse = call_with_timeout_and_retry(lambda: ak.stock_summary_sse(), timeout_seconds=15.0)
        sse_cap = None
        sse_report_dt: date | None = None
        if df_sse is not None and not df_sse.empty:
            proj_col = df_sse["项目"].astype(str).str.strip()
            sub_s = df_sse[proj_col == "总市值"]
            if not sub_s.empty:
                sse_cap = _to_float(sub_s.iloc[0].get("股票"))
            sub_dt = df_sse[proj_col == "报告时间"]
            if not sub_dt.empty:
                sse_report_dt = _to_date(sub_dt.iloc[0].get("股票"))

        if sse_cap is not None and sse_cap > 0 and sse_report_dt is not None:
            dt_str = sse_report_dt.strftime("%Y%m%d")
            df_szse = call_with_timeout_and_retry(
                lambda s=dt_str: ak.stock_summary_szse(date=s),
                timeout_seconds=15.0,
            )
            szse_cap = None
            if df_szse is not None and not df_szse.empty:
                sub_z = df_szse[df_szse["证券类别"].astype(str).str.strip() == "股票"]
                if not sub_z.empty:
                    raw_z = _to_float(sub_z.iloc[0].get("总市值"))
                    if raw_z is not None and raw_z > 0:
                        # 深交所返回单位为元（~3.6e13），统一换算为亿元
                        szse_cap = raw_z / 1e8 if raw_z > 1e9 else raw_z
            if szse_cap is not None and szse_cap > 0:
                latest_daily_caps = (sse_report_dt, sse_cap, szse_cap)
                mkt_by_date[sse_report_dt] = MacroObsRow(
                    "full_a_total_mktcap_yi",
                    sse_report_dt,
                    sse_cap + szse_cap,
                    "cny_yi",
                    "上交所+深交所官方概览 (同日对齐 stock_summary_sse + szse)",
                )
    except PublicSourceError:
        pass

    # 3. 历史月报 + 最新日频沪深官方市盈率按总市值调和加权构建全口径一致的 full_a_pe_cap
    try:
        df_sh_pe = call_with_timeout_and_retry(
            lambda: ak.stock_market_pe_lg(symbol="上证"),
            timeout_seconds=timeout_seconds,
        )
        df_sz_pe = call_with_timeout_and_retry(
            lambda: ak.stock_market_pe_lg(symbol="深证"),
            timeout_seconds=timeout_seconds,
        )
        sh_pe_ym: dict[tuple[int, int], float] = {}
        sz_pe_ym: dict[tuple[int, int], float] = {}
        latest_sh_pe: tuple[date, float] | None = None
        latest_sz_pe: tuple[date, float] | None = None
        if df_sh_pe is not None and not df_sh_pe.empty:
            for _, r in df_sh_pe.iterrows():
                dt = _to_date(r.get("日期"))
                val = _to_float(r.get("平均市盈率"))
                if dt and val and val > 0:
                    sh_pe_ym[(dt.year, dt.month)] = val
                    if latest_sh_pe is None or dt >= latest_sh_pe[0]:
                        latest_sh_pe = (dt, val)
        if df_sz_pe is not None and not df_sz_pe.empty:
            for _, r in df_sz_pe.iterrows():
                dt = _to_date(r.get("日期"))
                val = _to_float(r.get("平均市盈率"))
                if dt and val and val > 0:
                    sz_pe_ym[(dt.year, dt.month)] = val
                    if latest_sz_pe is None or dt >= latest_sz_pe[0]:
                        latest_sz_pe = (dt, val)
        for ym, (obs_dt, sh_mc, sz_mc) in sorted(monthly_caps.items()):
            pe_sh = sh_pe_ym.get(ym)
            pe_sz = sz_pe_ym.get(ym)
            if pe_sh and pe_sz:
                w_pe = compute_harmonic_cap_weighted_pe(sh_mc, pe_sh, sz_mc, pe_sz)
                if w_pe is not None:
                    pe_cap_by_date[obs_dt] = MacroObsRow(
                        "full_a_pe_cap",
                        obs_dt,
                        w_pe,
                        "multiple",
                        "上深官方PE市值调和加权 (stock_market_pe_lg)",
                    )
        # 用最新同日上深总市值 + 上深最新官方平均市盈率做同口径日频延伸（消除中证000985跨口径跳变）
        if (
            latest_daily_caps is not None
            and latest_sh_pe is not None
            and latest_sz_pe is not None
        ):
            cap_dt, sh_mc_d, sz_mc_d = latest_daily_caps
            if abs((cap_dt - latest_sh_pe[0]).days) <= 14 and abs((cap_dt - latest_sz_pe[0]).days) <= 14:
                daily_w_pe = compute_harmonic_cap_weighted_pe(
                    sh_mc_d, latest_sh_pe[1], sz_mc_d, latest_sz_pe[1]
                )
                if daily_w_pe is not None:
                    pe_cap_by_date[cap_dt] = MacroObsRow(
                        "full_a_pe_cap",
                        cap_dt,
                        daily_w_pe,
                        "multiple",
                        "上深官方PE市值调和加权 (stock_market_pe_lg + 交易所日频总市值)",
                    )
    except PublicSourceError:
        pass

    # 4. 仅在主口径完全缺失时，才回退使用中证全指 (000985) 兜底（绝不与上深调和加权口径混拼）
    if not pe_cap_by_date:
        try:
            df_000985 = call_with_timeout_and_retry(
                lambda: ak.index_value_csindex(symbol="000985"),
                timeout_seconds=15.0,
                max_retries=1,
            )
            if df_000985 is not None and not df_000985.empty and "市盈率1" in df_000985.columns:
                for _, r in df_000985.iterrows():
                    dt = _to_date(r.get("日期"))
                    val = _to_float(r.get("市盈率1"))
                    if dt and val and val > 0:
                        pe_cap_by_date[dt] = MacroObsRow(
                            "full_a_pe_cap",
                            dt,
                            val,
                            "multiple",
                            "中证指数官网兜底 (中证全指 000985 市盈率1)",
                        )
        except PublicSourceError:
            pass

    return {
        "full_a_pe_cap": [pe_cap_by_date[d] for d in sorted(pe_cap_by_date)],
        "full_a_total_mktcap_yi": [mkt_by_date[d] for d in sorted(mkt_by_date)],
    }


def fetch_cn_gdp_ttm(*, timeout_seconds: float = 20.0) -> list[MacroObsRow]:
    """拉取国家统计局季度 GDP 并计算 4 季度滚动 TTM 年化 GDP（亿元）。"""
    df = call_with_timeout_and_retry(lambda: ak.macro_china_gdp(), timeout_seconds=timeout_seconds)
    if df is None or df.empty:
        raise PublicSourceError("macro_china_gdp 返回空表")
    pairs = [
        (str(r.get("季度") or ""), _to_float(r.get("国内生产总值-绝对值")))
        for _, r in df.iterrows()
    ]
    rows = compute_gdp_ttm_from_cumulative([(k, v) for k, v in pairs if v is not None])
    if not rows:
        raise PublicSourceError("未能从 macro_china_gdp 解析出有效 TTM GDP")
    return rows


def fetch_hk_index(symbol: str, *, timeout_seconds: float = 20.0) -> list[MacroObsRow]:
    """拉取恒生指数 (`HSI` -> `hsi_close`) 或恒生科技 (`HSTECH` -> `hstech_close`) 日线收盘。"""
    sym = symbol.strip().upper()
    series_map = {"HSI": "hsi_close", "HSTECH": "hstech_close"}
    if sym not in series_map:
        raise ValueError(f"只允许追踪香港指数 HSI / HSTECH，收到非法标的: {symbol!r}")
    series_id = series_map[sym]

    rows: list[MacroObsRow] = []
    try:
        df = call_with_timeout_and_retry(
            lambda: ak.index_hk_daily_sina(symbol=sym),
            timeout_seconds=timeout_seconds,
        )
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                dt = _to_date(r.get("date"))
                val = _to_float(r.get("close"))
                if dt is not None and val is not None and val > 0:
                    rows.append(MacroObsRow(series_id, dt, val, "points", f"新浪财经港股 ({sym})"))
    except PublicSourceError:
        pass

    if not rows:
        df_em = call_with_timeout_and_retry(
            lambda: ak.index_hk_daily_em(symbol=sym),
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if df_em is not None and not df_em.empty:
            for _, r in df_em.iterrows():
                dt = _to_date(r.get("date"))
                val = _to_float(r.get("latest"))
                if dt is not None and val is not None and val > 0:
                    rows.append(MacroObsRow(series_id, dt, val, "points", f"东方财富港股 ({sym})"))

    if not rows:
        raise PublicSourceError(f"香港指数 {sym} 主备源均无有效返回")
    return rows


def fetch_national_team_holdings(
    *,
    since_year: int = 2023,
    max_pages_per_entity: int = 10,
    timeout_seconds: float = 25.0,
) -> list[tuple]:
    """从东方财富数据中心 `RPT_F10_EH_HOLDERS` 拉取中央汇金 + 中证金融季报前十大股东持仓。"""
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    raw_items: list[dict[str, Any]] = []
    cutoff_date = date(since_year, 1, 1)

    for grp, entity_name in NATIONAL_TEAM_ENTITIES:
        for page_no in range(1, max_pages_per_entity + 1):
            params = {
                "reportName": "RPT_F10_EH_HOLDERS",
                "columns": "SECUCODE,SECURITY_NAME_ABBR,END_DATE,HOLDER_NAME,HOLD_NUM,HOLD_NUM_RATIO",
                "filter": f'(HOLDER_NAME="{entity_name}")',
                "pageNumber": page_no,
                "pageSize": 500,
                "sortColumns": "END_DATE,HOLD_NUM",
                "sortTypes": "-1,-1",
            }

            def _req(p=params) -> dict[str, Any]:
                r = requests.get(
                    url,
                    params=p,
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=min(timeout_seconds, 15.0),
                )
                r.raise_for_status()
                return r.json()

            j = call_with_timeout_and_retry(_req, timeout_seconds=timeout_seconds, max_retries=2)
            res = j.get("result") or {}
            data = res.get("data") or []
            if not data:
                break

            hit_cutoff = False
            for row in data:
                rp = _to_date(row.get("END_DATE"))
                if rp is None:
                    continue
                if rp < cutoff_date:
                    hit_cutoff = True
                    continue
                raw_items.append(
                    {
                        "report_period": rp,
                        "holder_group": grp,
                        "thscode": row.get("SECUCODE"),
                        "shares_held": row.get("HOLD_NUM"),
                        "pct_total_shares": row.get("HOLD_NUM_RATIO"),
                        "market_value_cny": None,
                        "source": "东方财富数据中心 (RPT_F10_EH_HOLDERS)",
                    }
                )
            total_pages = int(res.get("pages") or page_no)
            if hit_cutoff or page_no >= total_pages:
                break

    aggregated = aggregate_national_team_records(raw_items)
    if not aggregated:
        raise PublicSourceError("国家队季报持仓未拉取到有效记录")
    return aggregated


def seed_draft_etf_pool(db: BruceDB, config: AppConfig | None = None) -> int:
    """幂等写入 19 只宽基 ETF 池（优先读取 config/etf_pool_19.yaml，缺省回退至 DRAFT_ETF_POOL_19）。"""
    cfg = config or load_config()
    if cfg.etf_pool_path.exists():
        raw = yaml.safe_load(cfg.etf_pool_path.read_text(encoding="utf-8")) or {}
        etfs = raw.get("etfs") or []
        cal_ver = str(raw.get("calibrated_version") or "draft_v0")
        if etfs:
            active_codes = {str(e["thscode"]).strip().upper() for e in etfs if e.get("is_active", True)}
            db.conn.execute("BEGIN TRANSACTION")
            try:
                # 停用已从配置池中替换移除的旧代码（如 510710.SH），保留历史份额行不删库
                existing = [r[0] for r in db.conn.execute("SELECT thscode FROM ref_etf_pool").fetchall()]
                for old_code in existing:
                    if old_code not in active_codes:
                        db.conn.execute("UPDATE ref_etf_pool SET is_active = FALSE WHERE thscode = ?", [old_code])
                for item in etfs:
                    db.conn.execute(
                        """
                        INSERT INTO ref_etf_pool (
                            thscode, name, index_family, weight, is_active, calibrated_version
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT (thscode) DO UPDATE SET
                            name = EXCLUDED.name,
                            index_family = EXCLUDED.index_family,
                            weight = EXCLUDED.weight,
                            is_active = EXCLUDED.is_active,
                            calibrated_version = EXCLUDED.calibrated_version
                        """,
                        [
                            str(item["thscode"]).strip().upper(),
                            str(item["name"]).strip(),
                            str(item["index_family"]).strip(),
                            float(item.get("weight", 1.0)),
                            bool(item.get("is_active", True)),
                            cal_ver,
                        ],
                    )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise
            return len(active_codes)

    db.conn.execute("BEGIN TRANSACTION")
    for code, name, family in DRAFT_ETF_POOL_19:
        db.conn.execute(
            """
            INSERT OR IGNORE INTO ref_etf_pool (
                thscode, name, index_family, weight, is_active, calibrated_version
            ) VALUES (?, ?, ?, 1.0, TRUE, 'draft_v0')
            """,
            [code, name, family],
        )
    db.conn.execute("COMMIT")
    return len(DRAFT_ETF_POOL_19)


def sync_csi300_long_history(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    start_date: date = date(2015, 1, 1),
    timeout_seconds: float = 25.0,
) -> int:
    """从新浪财经 `index_zh_daily_sina('sh000300')` 补齐 2015–2026 沪深 300 长期日线至 `raw_index_daily`。

    采用 `INSERT OR IGNORE` 保留同花顺官方近端日线优先权，同时为 Phase 3 标定与 10 年回测提供完整基准。
    """
    run_id = db.start_etl_run("sync_public_csi300_long_history", "新浪财经指数 (index_zh_daily_sina sh000300)")
    try:
        df = call_with_timeout_and_retry(
            lambda: ak.index_zh_daily_sina(symbol="sh000300"),
            timeout_seconds=timeout_seconds,
        )
        if df is None or df.empty:
            raise PublicSourceError("index_zh_daily_sina('sh000300') 返回空表")

        rows: list[tuple[Any, ...]] = []
        for _, r in df.iterrows():
            dt = _to_date(r.get("date"))
            cl = _to_float(r.get("close"))
            if dt is None or dt < start_date or cl is None or cl <= 0:
                continue
            rows.append(
                (
                    "000300.SH",
                    dt,
                    _to_float(r.get("open")),
                    _to_float(r.get("high")),
                    _to_float(r.get("low")),
                    cl,
                    _to_float(r.get("volume")),
                    None,
                    "新浪财经指数 (index_zh_daily_sina sh000300)",
                )
            )
        if rows:
            db.conn.execute("BEGIN TRANSACTION")
            try:
                db.conn.executemany(
                    """
                    INSERT OR IGNORE INTO raw_index_daily (
                        thscode, trade_date, open, high, low, close, volume, amount, source, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    rows,
                )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise
        max_dt = max(r[1] for r in rows) if rows else None
        db.finish_etl_run(run_id, status="success", rows_affected=len(rows), as_of_date=max_dt)
        return len(rows)
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


def backfill_etf_shares_history(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    start_date: date = date(2021, 1, 1),
    end_date: date | None = None,
    max_workers: int = 6,
    sse_step_days: int = 1,
    timeout_seconds: float = 25.0,
) -> dict[str, Any]:
    """增量回补 19 只宽基 ETF 在 `start_date ~ end_date` 的上交所 + 深交所官方日频份额。

    - 深交所（6 只）：调用 `ak.fund_scale_daily_szse` 按 150 天分片批量拉取全量日频历史；
    - 上交所（13 只）：基于 A 股交易日历跳过已入库日期，并发拉取缺失日期并按批落盘，断点续传不丢进度。
    """
    cfg = config or load_config()
    seed_draft_etf_pool(db, cfg)
    eff_end = end_date or datetime.now(ZoneInfo(cfg.timezone)).date()
    run_id = db.start_etl_run("backfill_etf_shares_history", "上交所(fund_etf_scale_sse) + 深交所(fund_scale_daily_szse)")

    pool_codes = {
        r[0]
        for r in db.conn.execute("SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE").fetchall()
    }
    sse_tickers = {c.split(".")[0]: c for c in pool_codes if c.endswith(".SH")}
    szse_tickers = {c.split(".")[0]: c for c in pool_codes if c.endswith(".SZ")}

    szse_written = 0
    sse_written = 0
    sse_days_fetched = 0
    sse_days_failed = 0

    def _upsert_batch(batch_rows: list[tuple[Any, ...]]) -> int:
        if not batch_rows:
            return 0
        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.executemany(
                """
                INSERT INTO raw_etf_shares_daily (
                    thscode, trade_date, raw_shares, split_adj_factor, adjusted_shares,
                    nav, is_anomaly_flagged, anomaly_reason, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (thscode, trade_date) DO UPDATE SET
                    raw_shares = EXCLUDED.raw_shares,
                    nav = COALESCE(EXCLUDED.nav, raw_etf_shares_daily.nav),
                    source = EXCLUDED.source,
                    ingested_at = EXCLUDED.ingested_at
                """,
                batch_rows,
            )
            db.conn.execute("COMMIT")
            return len(batch_rows)
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

    try:
        # 1. 深交所历史日频份额（按 150 自然日分片，跳过已完整覆盖的区间）
        existing_szse_dates = {
            r[0]
            for r in db.conn.execute(
                """
                SELECT trade_date FROM raw_etf_shares_daily
                WHERE thscode LIKE '%.SZ' AND trade_date BETWEEN ? AND ?
                GROUP BY trade_date
                HAVING COUNT(*) >= 3
                """,
                [start_date, eff_end],
            ).fetchall()
        }
        cur_s = start_date
        while cur_s <= eff_end:
            cur_e = min(eff_end, cur_s + timedelta(days=150))
            # 若该区间已有 >= 80 个深交所交易日（约 5 个月），视为已回补跳过
            in_range_cnt = sum(1 for d in existing_szse_dates if cur_s <= d <= cur_e)
            expected_approx = max(1, int((cur_e - cur_s).days * 0.62))
            if in_range_cnt < expected_approx * 0.85:
                s_str = cur_s.strftime("%Y%m%d")
                e_str = cur_e.strftime("%Y%m%d")
                try:
                    df_sz = call_with_timeout_and_retry(
                        lambda a=s_str, b=e_str: ak.fund_scale_daily_szse(start_date=a, end_date=b, symbol="ETF"),
                        timeout_seconds=max(timeout_seconds, 35.0),
                        max_retries=2,
                    )
                    if df_sz is not None and not df_sz.empty:
                        sub_sz = df_sz[df_sz["基金代码"].isin(szse_tickers.keys())]
                        chunk_rows: list[tuple[Any, ...]] = []
                        for _, r in sub_sz.iterrows():
                            tk = str(r["基金代码"]).strip()
                            td = _to_date(r["日期"])
                            sh = _to_float(r["基金份额"])
                            if td is not None and sh is not None and sh > 0:
                                chunk_rows.append(
                                    (
                                        szse_tickers[tk],
                                        td,
                                        sh,
                                        1.0,
                                        sh,
                                        None,
                                        False,
                                        None,
                                        "深圳证券交易所历史日频份额 (fund_scale_daily_szse)",
                                    )
                                )
                        szse_written += _upsert_batch(chunk_rows)
                except PublicSourceError:
                    pass
            cur_s = cur_e + timedelta(days=1)

        # 2. 获取精确 A 股交易日历（优先读只读 fuyao_raw.v_daily，避免向节假日发空请求）
        if db.market_attached:
            cal_dates = [
                r[0]
                for r in db.conn.execute(
                    """
                    SELECT DISTINCT date FROM fuyao_raw.v_daily
                    WHERE date BETWEEN ? AND ?
                    ORDER BY date ASC
                    """,
                    [start_date, eff_end],
                ).fetchall()
            ]
        else:
            cal_dates = []
            c = start_date
            while c <= eff_end:
                if c.weekday() < 5:
                    cal_dates.append(c)
                c += timedelta(days=1)

        if sse_step_days > 1 and cal_dates:
            cal_dates = cal_dates[::sse_step_days] + ([cal_dates[-1]] if cal_dates[-1] != cal_dates[::sse_step_days][-1] else [])

        # 检查哪些交易日尚未完整覆盖池内上交所 ETF（2021 年尚无 A500 等新基，>= 6 只即视为已回补；2025+ 需全覆盖）
        sse_counts = dict(
            db.conn.execute(
                """
                SELECT trade_date, COUNT(DISTINCT thscode)
                FROM raw_etf_shares_daily
                WHERE thscode IN (SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE AND thscode LIKE '%.SH')
                  AND trade_date BETWEEN ? AND ?
                GROUP BY trade_date
                """,
                [start_date, eff_end],
            ).fetchall()
        )
        missing_sse_dates = [
            d
            for d in cal_dates
            if sse_counts.get(d, 0) < (len(sse_tickers) if d >= date(2025, 1, 1) else 6)
        ]

        def _fetch_one_sse_day(target_dt: date) -> tuple[date, list[tuple[Any, ...]], bool]:
            dt_str = target_dt.strftime("%Y%m%d")
            try:
                df_day = call_with_timeout_and_retry(
                    lambda s=dt_str: ak.fund_etf_scale_sse(date=s),
                    timeout_seconds=18.0,
                    max_retries=1,
                )
                if df_day is None or df_day.empty:
                    return target_dt, [], True
                sub_day = df_day[df_day["基金代码"].astype(str).str.strip().isin(sse_tickers.keys())]
                day_rows: list[tuple[Any, ...]] = []
                for _, r in sub_day.iterrows():
                    tk = str(r["基金代码"]).strip()
                    td = _to_date(r.get("统计日期")) or target_dt
                    sh = _to_float(r.get("基金份额"))
                    if sh is not None and sh > 0:
                        day_rows.append(
                            (
                                sse_tickers[tk],
                                td,
                                sh,
                                1.0,
                                sh,
                                None,
                                False,
                                None,
                                "上海证券交易所公开份额 (fund_etf_scale_sse)",
                            )
                        )
                return target_dt, day_rows, True
            except PublicSourceError:
                return target_dt, [], False

        # 分批并发抓取并每 60 天落盘一次（断点续传）
        batch_size = 60
        for b_start in range(0, len(missing_sse_dates), batch_size):
            chunk_dates = missing_sse_dates[b_start : b_start + batch_size]
            pending_rows: list[tuple[Any, ...]] = []
            with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
                futs = [pool.submit(_fetch_one_sse_day, d) for d in chunk_dates]
                for fut in as_completed(futs):
                    _, d_rows, ok = fut.result()
                    if ok:
                        sse_days_fetched += 1
                        pending_rows.extend(d_rows)
                    else:
                        sse_days_failed += 1
            sse_written += _upsert_batch(pending_rows)

        total_rows, n_dates, min_dt, max_dt = db.conn.execute(
            """
            SELECT COUNT(*), COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date)
            FROM raw_etf_shares_daily
            WHERE thscode IN (SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE)
            """
        ).fetchone()
        db.finish_etl_run(
            run_id,
            status="success" if sse_days_failed == 0 else "partial",
            rows_affected=szse_written + sse_written,
            as_of_date=max_dt,
            error_message=f"sse_days_failed={sse_days_failed}" if sse_days_failed else None,
        )
        return {
            "szse_rows_written": szse_written,
            "sse_rows_written": sse_written,
            "sse_days_fetched": sse_days_fetched,
            "sse_days_failed": sse_days_failed,
            "total_pool_rows": int(total_rows),
            "total_dates": int(n_dates),
            "min_date": min_dt,
            "max_date": max_dt,
        }
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=szse_written + sse_written, error_message=f"{type(exc).__name__}: {exc}")
        raise


def fetch_etf_shares_recent(
    db: BruceDB,
    *,
    sse_days: int = 5,
    force_refresh: bool = False,
    timeout_seconds: float = 25.0,
) -> list[tuple]:
    """从上交所与深交所官方公开份额接口拉取 19 只宽基 ETF 每日原始份额（支持增量跳过已入库上交所日期）。"""
    seed_draft_etf_pool(db)
    pool_codes = {
        r[0]
        for r in db.conn.execute("SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE").fetchall()
    }
    sse_tickers = {c.split(".")[0]: c for c in pool_codes if c.endswith(".SH")}
    szse_tickers = {c.split(".")[0]: c for c in pool_codes if c.endswith(".SZ")}

    # 仅统计当前启用池（is_active=TRUE）的上交所 ETF 全覆盖日期，避免已停用代码顶替计数或遗漏单只活跃 ETF
    existing_sse_dates: set[date] = set()
    if not force_refresh and sse_tickers:
        rows_ex = db.conn.execute(
            """
            SELECT trade_date
            FROM raw_etf_shares_daily
            WHERE thscode IN (
                SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE AND thscode LIKE '%.SH'
            )
            GROUP BY trade_date
            HAVING COUNT(DISTINCT thscode) >= ?
            """,
            [len(sse_tickers)],
        ).fetchall()
        existing_sse_dates = {r[0] for r in rows_ex}

    records: dict[tuple[str, date], tuple] = {}
    today_sh = datetime.now(ZoneInfo("Asia/Shanghai")).date()

    # 1. 上交所 ETF 每日份额（倒推近 sse_days 个交易日，已入库日期直接跳过）
    checked_workdays = 0
    latest_sse_date: date | None = max(existing_sse_dates) if existing_sse_dates else None
    cursor = today_sh
    max_scan_days = max(sse_days * 2 + 20, 20)
    for _ in range(max_scan_days):
        if checked_workdays >= sse_days:
            break
        if cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
            continue
        if cursor in existing_sse_dates:
            checked_workdays += 1
            cursor -= timedelta(days=1)
            continue
        dt_str = cursor.strftime("%Y%m%d")
        try:
            df_sse = call_with_timeout_and_retry(
                lambda s=dt_str: ak.fund_etf_scale_sse(date=s),
                timeout_seconds=timeout_seconds,
                max_retries=1,
            )
            if df_sse is not None and not df_sse.empty:
                checked_workdays += 1
                for _, r in df_sse.iterrows():
                    tk = str(r.get("基金代码") or "").strip()
                    if tk not in sse_tickers:
                        continue
                    td = _to_date(r.get("统计日期")) or cursor
                    shares = _to_float(r.get("基金份额"))
                    if shares is not None and shares > 0:
                        thscode = sse_tickers[tk]
                        if latest_sse_date is None or td > latest_sse_date:
                            latest_sse_date = td
                        records[(thscode, td)] = (
                            thscode,
                            td,
                            shares,
                            1.0,
                            shares,
                            None,
                            False,
                            None,
                            "上海证券交易所公开份额 (fund_etf_scale_sse)",
                        )
        except PublicSourceError:
            pass
        cursor -= timedelta(days=1)

    # 2. 深交所 ETF 最新公开份额快照（含基金份额与净值）
    try:
        df_szse = call_with_timeout_and_retry(
            lambda: ak.fund_etf_scale_szse(),
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if df_szse is not None and not df_szse.empty:
            snap_dt = latest_sse_date or today_sh
            if records:
                snap_dt = max(max(k[1] for k in records), snap_dt) if latest_sse_date else max(k[1] for k in records)
            for _, r in df_szse.iterrows():
                tk = str(r.get("基金代码") or "").strip()
                if tk not in szse_tickers:
                    continue
                shares = _to_float(r.get("基金份额"))
                nav = _to_float(r.get("净值"))
                if shares is not None and shares > 0:
                    thscode = szse_tickers[tk]
                    records[(thscode, snap_dt)] = (
                        thscode,
                        snap_dt,
                        shares,
                        1.0,
                        shares,
                        nav,
                        False,
                        None,
                        "深圳证券交易所公开份额 (fund_etf_scale_szse)",
                    )
    except PublicSourceError:
        pass

    if not records and not existing_sse_dates:
        raise PublicSourceError("上交所与深交所 ETF 份额接口均未返回有效数据")
    return [records[k] for k in sorted(records)]


# ----------------------------------------------------------------------
# L2 编排器（每条序列独立 etl_runs 审计 + Fail-Closed 互不阻断）
# ----------------------------------------------------------------------


def _purge_stale_cross_source_pe_rows(db: BruceDB, series_id: str, primary_source_prefix: str) -> int:
    """主口径成功落盘后，清理历史上混入的中证官网跨口径 PE 行，防止旧脏数据残留。"""
    cnt_row = db.conn.execute(
        """
        SELECT COUNT(*) FROM raw_macro_series
        WHERE series_id = ? AND source LIKE '中证指数官网%'
        """,
        [series_id],
    ).fetchone()
    stale_cnt = int(cnt_row[0]) if cnt_row else 0
    if stale_cnt <= 0:
        return 0
    # 确认库中已存在主口径行再删，确保 Fail-Closed
    pri_row = db.conn.execute(
        """
        SELECT COUNT(*) FROM raw_macro_series
        WHERE series_id = ? AND source LIKE ?
        """,
        [series_id, f"{primary_source_prefix}%"],
    ).fetchone()
    if not pri_row or int(pri_row[0]) == 0:
        return 0
    db.conn.execute(
        """
        DELETE FROM raw_macro_series
        WHERE series_id = ? AND source LIKE '中证指数官网%'
        """,
        [series_id],
    )
    return stale_cnt


def sync_etf_prices_daily(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    days: int = 90,
    write_db: bool = True,
    force_refresh: bool = False,
    hithink_adapter: HithinkRestAdapter | None = None,
) -> SeriesProbeReport:
    """从同花顺金融数据 API 批量同步 19 只活跃宽基 ETF 的前复权日线收盘价至 `raw_etf_prices_daily`。"""
    cfg = config or load_config()
    seed_draft_etf_pool(db, cfg)
    t0 = time.perf_counter()
    run_id = db.start_etl_run("sync_hithink_etf_prices_daily", "同花顺金融数据 API") if write_db else None
    try:
        pool_codes = [
            str(r[0])
            for r in db.conn.execute(
                "SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE ORDER BY thscode"
            ).fetchall()
        ]
        if not pool_codes:
            raise PublicSourceError("ref_etf_pool 中未找到启用中的宽基 ETF")

        today_sh = datetime.now(ZoneInfo(cfg.timezone)).date()
        eff_days = max(45, int(days))
        start_dt = today_sh - timedelta(days=eff_days)
        adapter = hithink_adapter or HithinkRestAdapter(cfg)
        res = adapter.get_fund_daily_batch(
            pool_codes,
            start_date=start_dt,
            end_date=today_sh,
            force_refresh=force_refresh,
        )
        upsert_rows = [
            (
                r["thscode"],
                r["trade_date"],
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r["volume"],
                r["turnover"],
                "forward",
                res.source,
            )
            for r in res.rows
        ]
        written = 0
        if write_db and upsert_rows:
            db.conn.execute("BEGIN TRANSACTION")
            db.conn.executemany(
                """
                INSERT INTO raw_etf_prices_daily (
                    thscode, trade_date, open, high, low, close, volume, turnover,
                    adjust_mode, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (thscode, trade_date) DO UPDATE SET
                    open = EXCLUDED.open,
                    high = EXCLUDED.high,
                    low = EXCLUDED.low,
                    close = EXCLUDED.close,
                    volume = EXCLUDED.volume,
                    turnover = EXCLUDED.turnover,
                    adjust_mode = EXCLUDED.adjust_mode,
                    source = EXCLUDED.source,
                    ingested_at = EXCLUDED.ingested_at
                """,
                upsert_rows,
            )
            db.conn.execute("COMMIT")
            written = len(upsert_rows)

        dates = [r[1] for r in upsert_rows]
        min_dt = min(dates) if dates else None
        max_dt = max(dates) if dates else res.as_of_date
        if run_id is not None:
            db.finish_etl_run(run_id, status="success", rows_affected=written, as_of_date=max_dt)
        return SeriesProbeReport(
            "etf_prices_daily",
            "l2",
            "ok",
            "同花顺金融数据 API (19只ETF前复权日线)",
            len(upsert_rows),
            written,
            min_dt,
            max_dt,
            time.perf_counter() - t0,
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        err_msg = f"{type(exc).__name__}: {exc}"
        if run_id is not None:
            db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err_msg)
        return SeriesProbeReport(
            "etf_prices_daily",
            "l2",
            "failed",
            "同花顺金融数据 API (19只ETF前复权日线)",
            0,
            0,
            None,
            None,
            time.perf_counter() - t0,
            err_msg,
        )


def sync_l2_daily_validators(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    write_db: bool = True,
    etf_sse_days: int = 5,
    force_refresh_etf: bool = False,
    etf_price_days: int = 90,
    hithink_adapter: HithinkRestAdapter | None = None,
) -> list[SeriesProbeReport]:
    """轻量日频同步 L2 中 SLA <= 7d 的高频验证器：港股指数（HSI/HSTECH）、19 只宽基 ETF 份额与 ETF 前复权日线。"""
    cfg = config or load_config()
    reports: list[SeriesProbeReport] = []

    # 1. 港股验证器：恒生指数 & 恒生科技（只看香港）
    reports.append(
        run_macro_series_job(db, series_id="hsi_close", layer="l2", fetcher=lambda: fetch_hk_index("HSI"), write_db=write_db)
    )
    reports.append(
        run_macro_series_job(
            db, series_id="hstech_close", layer="l2", fetcher=lambda: fetch_hk_index("HSTECH"), write_db=write_db
        )
    )

    # 2. 19 只宽基 ETF 公开原始份额（raw_etf_shares_daily）
    t_etf = time.perf_counter()
    run_etf = db.start_etl_run("sync_public_etf_shares_daily", "上交所/深交所公开份额") if write_db else None
    try:
        etf_rows = fetch_etf_shares_recent(
            db,
            sse_days=etf_sse_days,
            force_refresh=force_refresh_etf,
        )
        written = 0
        if write_db and etf_rows:
            db.conn.execute("BEGIN TRANSACTION")
            db.conn.executemany(
                """
                INSERT INTO raw_etf_shares_daily (
                    thscode, trade_date, raw_shares, split_adj_factor, adjusted_shares,
                    nav, is_anomaly_flagged, anomaly_reason, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (thscode, trade_date) DO UPDATE SET
                    raw_shares = EXCLUDED.raw_shares,
                    nav = COALESCE(EXCLUDED.nav, raw_etf_shares_daily.nav),
                    source = EXCLUDED.source,
                    ingested_at = EXCLUDED.ingested_at
                """,
                etf_rows,
            )
            db.conn.execute("COMMIT")
            written = len(etf_rows)
        dates = [r[1] for r in etf_rows]
        if not dates:
            span = db.conn.execute(
                "SELECT MIN(trade_date), MAX(trade_date) FROM raw_etf_shares_daily"
            ).fetchone()
            min_dt, max_dt = (span[0], span[1]) if span else (None, None)
        else:
            max_dt = max(dates)
            min_dt = min(dates)
        if run_etf is not None:
            db.finish_etl_run(run_etf, status="success", rows_affected=written, as_of_date=max_dt)
        reports.append(
            SeriesProbeReport(
                "etf_shares_daily",
                "l2",
                "ok",
                "上交所+深交所官方 ETF 份额",
                len(etf_rows),
                written,
                min_dt,
                max_dt,
                time.perf_counter() - t_etf,
            )
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        err_msg = f"{type(exc).__name__}: {exc}"
        if run_etf is not None:
            db.finish_etl_run(run_etf, status="failed", rows_affected=0, error_message=err_msg)
        reports.append(
            SeriesProbeReport(
                "etf_shares_daily",
                "l2",
                "failed",
                "上交所+深交所官方 ETF 份额",
                0,
                0,
                None,
                None,
                time.perf_counter() - t_etf,
                err_msg,
            )
        )

    # 3. 19 只宽基 ETF 前复权日线收盘价（供固定资金流向报表折算亿元金额，Fail-Closed 不阻断主份额）
    reports.append(
        sync_etf_prices_daily(
            db,
            cfg,
            days=max(etf_price_days, etf_sse_days * 2 + 45),
            write_db=write_db,
            force_refresh=force_refresh_etf,
            hithink_adapter=hithink_adapter,
        )
    )

    return reports


def sync_l2_public_structure(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    write_db: bool = True,
    national_team_since_year: int = 2023,
    etf_sse_days: int = 5,
    force_refresh_etf: bool = False,
    hithink_adapter: HithinkRestAdapter | None = None,
) -> list[SeriesProbeReport]:
    """逐条同步 L2 结构层公开数据源；单条失败记 etl_runs(failed) 且绝不阻断其余序列。"""
    cfg = config or load_config()
    reports: list[SeriesProbeReport] = []

    # 1. 沪深 300 PE（主口径成功后自动清除旧跨源中证静态 PE 脏行）
    rep_hs300 = run_macro_series_job(
        db, series_id="hs300_pe_ttm", layer="l2", fetcher=fetch_hs300_pe_ttm, write_db=write_db
    )
    if write_db and rep_hs300.ok and rep_hs300.source.startswith("乐咕乐股"):
        _purge_stale_cross_source_pe_rows(db, "hs300_pe_ttm", "乐咕乐股")
    reports.append(rep_hs300)

    # 2. 全 A 等权 & 中位 PE（合并一次拉取，分别落库审计）
    t_eq = time.perf_counter()
    eq_data: dict[str, list[MacroObsRow]] = {}
    eq_err: str | None = None
    try:
        eq_data = fetch_full_a_pe_equal()
    except Exception as exc:
        eq_err = f"{type(exc).__name__}: {exc}"

    for sid in ("full_a_pe_equal", "full_a_pe_median"):
        if eq_err is not None or not eq_data.get(sid):
            err_txt = eq_err or f"{sid} 返回为空"
            run_id = db.start_etl_run(f"sync_public_{sid}", "public_l2") if write_db else None
            if run_id is not None:
                db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err_txt)
            reports.append(
                SeriesProbeReport(sid, "l2", "failed", "public_l2", 0, 0, None, None, time.perf_counter() - t_eq, err_txt)
            )
        else:
            sub_rows = eq_data[sid]
            reports.append(
                run_macro_series_job(db, series_id=sid, layer="l2", fetcher=lambda r=sub_rows: r, write_db=write_db)
            )

    # 3. 全 A 加权 PE & 全 A 总市值（主口径成功后自动清除旧中证 000985 跨口径脏行）
    t_mc = time.perf_counter()
    mc_data: dict[str, list[MacroObsRow]] = {}
    mc_err: str | None = None
    try:
        mc_data = fetch_full_a_pe_cap_and_mktcap()
    except Exception as exc:
        mc_err = f"{type(exc).__name__}: {exc}"

    for sid in ("full_a_pe_cap", "full_a_total_mktcap_yi"):
        if mc_err is not None or not mc_data.get(sid):
            err_txt = mc_err or f"{sid} 返回为空"
            run_id = db.start_etl_run(f"sync_public_{sid}", "public_l2") if write_db else None
            if run_id is not None:
                db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err_txt)
            reports.append(
                SeriesProbeReport(sid, "l2", "failed", "public_l2", 0, 0, None, None, time.perf_counter() - t_mc, err_txt)
            )
        else:
            sub_rows = mc_data[sid]
            rep_mc = run_macro_series_job(
                db, series_id=sid, layer="l2", fetcher=lambda r=sub_rows: r, write_db=write_db
            )
            if write_db and sid == "full_a_pe_cap" and rep_mc.ok and rep_mc.source.startswith("上深官方PE"):
                _purge_stale_cross_source_pe_rows(db, "full_a_pe_cap", "上深官方PE")
            reports.append(rep_mc)

    # 4. 国家统计局 TTM GDP
    reports.append(
        run_macro_series_job(db, series_id="cn_gdp_ttm_yi", layer="l2", fetcher=fetch_cn_gdp_ttm, write_db=write_db)
    )

    # 5 & 7. 港股验证器（HSI/HSTECH）、19 只宽基 ETF 份额与前复权日线（复用轻量日频同步编排）
    reports.extend(
        sync_l2_daily_validators(
            db,
            cfg,
            write_db=write_db,
            etf_sse_days=etf_sse_days,
            force_refresh_etf=force_refresh_etf,
            hithink_adapter=hithink_adapter,
        )
    )

    # 6. 国家队季度前十大股东持股（raw_national_team_holdings）
    t_nt = time.perf_counter()
    run_nt = db.start_etl_run("sync_public_national_team_holdings", "东方财富数据中心 (RPT_F10_EH_HOLDERS)") if write_db else None
    try:
        nt_rows = fetch_national_team_holdings(since_year=national_team_since_year)
        written = 0
        if write_db and nt_rows:
            db.conn.execute("BEGIN TRANSACTION")
            db.conn.executemany(
                """
                INSERT OR REPLACE INTO raw_national_team_holdings (
                    report_period, disclosure_deadline, holder_group, thscode,
                    shares_held, pct_total_shares, market_value_cny, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                nt_rows,
            )
            db.conn.execute("COMMIT")
            written = len(nt_rows)
        dates = [r[0] for r in nt_rows]
        max_dt = max(dates) if dates else None
        min_dt = min(dates) if dates else None
        if run_nt is not None:
            db.finish_etl_run(run_nt, status="success", rows_affected=written, as_of_date=max_dt)
        reports.append(
            SeriesProbeReport(
                "national_team_holdings",
                "l2",
                "ok",
                "东方财富数据中心 (汇金+证金十大股东)",
                len(nt_rows),
                written,
                min_dt,
                max_dt,
                time.perf_counter() - t_nt,
            )
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        err_msg = f"{type(exc).__name__}: {exc}"
        if run_nt is not None:
            db.finish_etl_run(run_nt, status="failed", rows_affected=0, error_message=err_msg)
        reports.append(
            SeriesProbeReport(
                "national_team_holdings",
                "l2",
                "failed",
                "东方财富数据中心",
                0,
                0,
                None,
                None,
                time.perf_counter() - t_nt,
                err_msg,
            )
        )

    # 8. 同花顺补充探针：基金分红（510300.SH）+ 估值快照（代表样本），确认清洗与日增通道就绪
    t_ht = time.perf_counter()
    run_ht = db.start_etl_run("sync_hithink_l2_aux_probe", "同花顺金融数据 API") if write_db else None
    try:
        adapter = hithink_adapter or HithinkRestAdapter(cfg)
        div_res = adapter.get_fund_dividends("510300.SH")
        val_res = adapter.get_a_share_valuations_snapshot(["600519.SH", "000001.SZ", "300750.SZ"])
        total_cnt = len(div_res.rows) + len(val_res.rows)
        as_of = val_res.as_of_date or div_res.as_of_date
        if run_ht is not None:
            db.finish_etl_run(run_ht, status="success", rows_affected=total_cnt, as_of_date=as_of)
        reports.append(
            SeriesProbeReport(
                "hithink_val_and_dividends",
                "l2",
                "ok",
                "同花顺金融数据 API (valuation snapshot + fund dividends)",
                total_cnt,
                0,
                as_of,
                as_of,
                time.perf_counter() - t_ht,
            )
        )
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        if run_ht is not None:
            db.finish_etl_run(run_ht, status="failed", rows_affected=0, error_message=err_msg)
        reports.append(
            SeriesProbeReport(
                "hithink_val_and_dividends",
                "l2",
                "failed",
                "同花顺金融数据 API",
                0,
                0,
                None,
                None,
                time.perf_counter() - t_ht,
                err_msg,
            )
        )

    return reports
