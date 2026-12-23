"""Web 看板 JSON 数据服务层（复用既有大白话分析与合规契约，零外链、零打分、零密钥泄露）。

职责边界：
- 仅对 `bruce_serve.duckdb`（或回退 `bruce.duckdb`）执行只读查询（`attach_market=False`），不触碰上游 779MB 全市场库；
- 输出结构化、无 NaN/Inf 的纯 JSON 数据供 FastAPI + React/ECharts 前端消费；
- 严格保留全部大白话转译、中长期 6 项禁打分、300/500 与成交/持仓期权隔离、以及合规声明。
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bruce_observer import __version__
from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l1_environment import load_policy_anchors_from_db, lookup_policy_anchor
from bruce_observer.engines.l2_checkup import build_checkup_snapshot_from_db, list_audit_records
from bruce_observer.ops.scheduler import collect_system_health
from bruce_observer.reporting.cockpit_analytics import (
    CONSENSUS_PLAIN_MAP,
    FUNDING_REGIME_PLAIN_MAP,
    _HEALTH_DATASET_PLAIN,
    _HEALTH_LAYER_PLAIN,
    _classify_l1_val_rate_badge,
    _compute_lag_meta,
    _describe_spread_plain,
    _describe_trin_plain,
    _describe_vol_breadth_quadrant,
    _fmt_vol_compare,
    _humanize_audit_reason,
    _sanitize_offline_text,
    build_benchmark_strip,
    build_cross_layer_insights,
    build_investor_briefing,
    build_l2_trigger_proximity,
    build_plain_audit_memo,
    build_plain_checkup_items,
    build_plain_macro_points,
    build_plain_summary,
    build_plain_tape_sentence,
    compute_etf_family_flows,
    compute_l1_deltas_and_streak,
    load_research_baselines,
    translate_contract_role,
    translate_tape_regime,
    translate_val_rate_label,
)
from bruce_observer.reporting.etf_report import compute_etf_flow_report

COMPLIANCE_NOTICE: dict[str, str] = {
    "source": "同花顺金融数据 API 及公开市场统计",
    "principle": "状态描述 ≠ 择时指令",
    "disclaimer": "本看板仅基于公开金融数据提供客观市场状态追踪与复盘参考，不构成任何投资建议或买卖择时指令。",
}

RANGE_DAYS_MAP: dict[str, int | None] = {
    "90d": 95,
    "6m": 186,
    "1y": 370,
    "3y": 1100,
    "5y": 1830,
    "all": None,
}

MARKET_MILESTONES: tuple[tuple[str, str], ...] = (
    ("2024-09-24", "9·24政策组合拳"),
    ("2025-01-10", "央行暂停买债"),
    ("2025-04-08", "汇率7.43弱点"),
    ("2025-05-07", "降准降息转松"),
    ("2025-12-25", "人民币破7.0"),
)


def _load_hs300_series(db: BruceDB, report_date: date | None) -> tuple[list[date], list[float]]:
    """加载严格截止于 report_date 的沪深 300 收盘价序列，供各二级走势图叠加复盘对照。"""
    if not _table_exists(db, "raw_index_daily"):
        return [], []
    sql = "SELECT trade_date, close FROM raw_index_daily WHERE thscode = '000300.SH' AND close IS NOT NULL AND close > 0"
    params: list[Any] = []
    if report_date is not None:
        sql += " AND trade_date <= ?"
        params.append(report_date)
    sql += " ORDER BY trade_date ASC"
    rows = db.conn.execute(sql, params).fetchall()
    dts: list[date] = []
    vals: list[float] = []
    for r in rows:
        dt_obj = r[0].date() if isinstance(r[0], datetime) else (r[0] if isinstance(r[0], date) else date.fromisoformat(str(r[0])[:10]))
        dts.append(dt_obj)
        vals.append(round(float(r[1]), 2))
    return dts, vals


def _align_hs300_to_dates(
    target_dates: list[str],
    hs_dates: list[date],
    hs_closes: list[float],
    *,
    max_stale_days: int = 10,
) -> list[float | None]:
    """将沪深 300 收盘价按不超前（<= target_date）规则对齐到任意图表的日期轴。"""
    if not target_dates or not hs_dates:
        return [None] * len(target_dates)
    import bisect

    aligned: list[float | None] = []
    for ds in target_dates:
        if not ds:
            aligned.append(None)
            continue
        try:
            dt_obj = date.fromisoformat(ds[:10])
        except ValueError:
            aligned.append(None)
            continue
        pos = bisect.bisect_right(hs_dates, dt_obj) - 1
        if pos >= 0 and (dt_obj - hs_dates[pos]).days <= max_stale_days:
            aligned.append(hs_closes[pos])
        else:
            aligned.append(None)
    return aligned


def _filter_milestones_for_dates(
    target_dates: list[str],
    eff_report_date: date,
) -> list[dict[str, str]]:
    """筛选落入当前图表时间范围且不晚于报告截点的历史关键节点，并吸附到最近的类目轴日期。"""
    clean_dts = [d for d in target_dates if d]
    if len(clean_dts) < 2:
        return []
    import bisect

    min_s, max_s = clean_dts[0], clean_dts[-1]
    cap_s = min(max_s, eff_report_date.isoformat())
    out: list[dict[str, str]] = []
    seen_axis: set[str] = set()
    for ms_dt, label in MARKET_MILESTONES:
        if ms_dt < min_s or ms_dt > cap_s:
            continue
        pos = bisect.bisect_left(clean_dts, ms_dt)
        cand: str | None = None
        if pos < len(clean_dts):
            d_hi = clean_dts[pos]
            if abs((date.fromisoformat(d_hi) - date.fromisoformat(ms_dt)).days) <= 7:
                cand = d_hi
        if cand is None and pos > 0:
            d_lo = clean_dts[pos - 1]
            if abs((date.fromisoformat(ms_dt) - date.fromisoformat(d_lo)).days) <= 7:
                cand = d_lo
        if cand and cand not in seen_axis:
            seen_axis.add(cand)
            out.append({"date": cand, "orig_date": ms_dt, "label": label})
    return out


def _clean_float(val: Any, digits: int | None = None) -> float | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
        f = float(val)
        if not math.isfinite(f):
            return None
        return round(f, digits) if digits is not None else f
    except (TypeError, ValueError):
        return None


def _clean_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
        return int(val)
    except (TypeError, ValueError):
        return None


def _fmt_date(val: Any) -> str | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except TypeError:
        pass
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val)[:10]


def _table_exists(db: BruceDB, name: str) -> bool:
    row = db.conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name=?",
        [name],
    ).fetchone()
    return bool(row and row[0] > 0)


def _slice_df_by_range(df: pd.DataFrame, date_col: str, range_key: str) -> pd.DataFrame:
    if df.empty:
        return df
    days = RANGE_DAYS_MAP.get(range_key.lower(), 370)
    if days is None:
        return df
    dts = pd.to_datetime(df[date_col]).dt.date
    max_dt = dts.max()
    cutoff = max_dt - timedelta(days=days)
    sliced = df[dts >= cutoff]
    return sliced if not sliced.empty else df.tail(30)


def _load_extra_secrets(cfg: AppConfig) -> tuple[str, ...]:
    try:
        kv = cfg.load_api_key().get_secret_value()
        if kv:
            return (kv,)
    except (RuntimeError, OSError):
        pass
    return ()


def list_available_dates(db: BruceDB, *, limit: int = 260) -> dict[str, Any]:
    """返回可供回看的历史交易日列表（降序）。"""
    queries: list[str] = []
    for tbl, col in (
        ("calc_l3_market_daily", "trade_date"),
        ("calc_l1_environment", "as_of_date"),
        ("calc_l2_if_basis_daily", "trade_date"),
        ("calc_l3_options_pcr_daily", "trade_date"),
        ("calc_sector_radar_daily", "trade_date"),
    ):
        if _table_exists(db, tbl):
            queries.append(f"SELECT DISTINCT CAST({col} AS DATE) AS dt FROM {tbl} WHERE {col} IS NOT NULL")

    if not queries:
        return {"latest_date": None, "earliest_date": None, "total_count": 0, "dates": []}

    union_sql = " UNION ".join(queries)
    rows = db.conn.execute(f"SELECT dt FROM ({union_sql}) ORDER BY dt DESC").fetchall()
    all_dates = [_fmt_date(r[0]) for r in rows if r[0] is not None]
    all_dates = [d for d in all_dates if d is not None]
    return {
        "latest_date": all_dates[0] if all_dates else None,
        "earliest_date": all_dates[-1] if all_dates else None,
        "total_count": len(all_dates),
        "dates": all_dates[: max(1, int(limit))],
    }


def _load_core_frames(
    db: BruceDB,
    cfg: AppConfig,
    report_date: date | None,
) -> dict[str, Any]:
    """一次查询加载核心派生表快照，供概览与图表服务复用。"""
    # 1. L3 短期盘面（双口径）
    l3_frames: dict[str, pd.DataFrame] = {}
    l3_latest_map: dict[str, dict[str, Any] | None] = {}
    l3_sh_raw: dict[str, Any] | None = None
    l3_as_of: date | None = None

    has_l3 = _table_exists(db, "calc_l3_market_daily")
    for univ in ("sh_sz", "all_a"):
        if not has_l3:
            l3_frames[univ] = pd.DataFrame()
            l3_latest_map[univ] = None
            continue
        sql = "SELECT * FROM calc_l3_market_daily WHERE universe = ?"
        params: list[Any] = [univ]
        if report_date is not None:
            sql += " AND trade_date <= ?"
            params.append(report_date)
        sql += " ORDER BY trade_date ASC"
        df_u = db.conn.execute(sql, params).df()
        l3_frames[univ] = df_u

        latest_rec: dict[str, Any] | None = None
        if not df_u.empty:
            last = df_u.iloc[-1]
            prev = df_u.iloc[-2] if len(df_u) >= 2 else None
            dt_val = pd.to_datetime(last["trade_date"]).date()
            if l3_as_of is None or dt_val > l3_as_of:
                l3_as_of = dt_val
            vr20 = _clean_float(last["vol_ratio_20d"])
            br = _clean_float(last["breadth"])
            sp_val = _clean_float(last["amount_price_spread"])
            trin_val = _clean_float(last["trin"])
            amt_yi = float(last["total_amount"]) / 1e8

            br_d1 = (
                f"{(br - float(prev['breadth'])) * 100:+.1f}%"
                if (prev is not None and br is not None and pd.notna(prev["breadth"]))
                else "—"
            )
            sp_d1 = (
                f"{(sp_val - float(prev['amount_price_spread'])) * 100:+.1f}%"
                if (prev is not None and sp_val is not None and pd.notna(prev["amount_price_spread"]))
                else "—"
            )
            amt_d1 = (
                f"{(amt_yi / (float(prev['total_amount']) / 1e8) - 1.0) * 100:+.1f}%"
                if (prev is not None and pd.notna(prev["total_amount"]) and float(prev["total_amount"]) > 0)
                else "—"
            )
            raw_regime = str(last["breadth_spread_trin_regime"])
            plain_regime = translate_tape_regime(raw_regime)
            if univ == "sh_sz":
                prev_br = _clean_float(prev["breadth"]) if (prev is not None and pd.notna(prev["breadth"])) else None
                prev_sp = (
                    _clean_float(prev["amount_price_spread"])
                    if (prev is not None and pd.notna(prev["amount_price_spread"]))
                    else None
                )
                l3_sh_raw = {
                    "trade_date": dt_val,
                    "breadth": br,
                    "prev_breadth": prev_br,
                    "breadth_d1": (br - prev_br) if (br is not None and prev_br is not None) else None,
                    "amount_price_spread": sp_val,
                    "prev_spread": prev_sp,
                    "spread_d1": (sp_val - prev_sp) if (sp_val is not None and prev_sp is not None) else None,
                    "vol_ratio_20d": vr20,
                    "total_amount_yi": amt_yi,
                    "avg_amount_20d_yi": (amt_yi / vr20) if (vr20 is not None and vr20 > 0) else None,
                    "regime": raw_regime,
                    "regime_plain": plain_regime,
                    "quadrant": _describe_vol_breadth_quadrant(vr20, br),
                }
            latest_rec = {
                "trade_date": dt_val.isoformat(),
                "n_total": int(last["n_total"]),
                "n_up": int(last["n_up"]),
                "n_down": int(last["n_down"]),
                "n_flat": int(last["n_flat"]),
                "total_amount_yi": round(amt_yi, 1),
                "amount_d1_pct": amt_d1,
                "breadth_val": _clean_float(br * 100.0 if br is not None else None, 1),
                "breadth_pct": f"{br * 100:.1f}%" if br is not None else "暂无",
                "breadth_d1_txt": br_d1,
                "spread_val": _clean_float(sp_val * 100.0 if sp_val is not None else None, 1),
                "spread_pct": f"{sp_val * 100:+.1f}%" if sp_val is not None else "暂无",
                "spread_d1_txt": sp_d1,
                "spread_positive": bool(sp_val is not None and sp_val >= 0),
                "spread_plain": _describe_spread_plain(sp_val),
                "trin_val": _clean_float(trin_val, 2),
                "trin": f"{trin_val:.2f}" if trin_val is not None else "暂无",
                "trin_plain": _describe_trin_plain(trin_val),
                "vol_ratio_5d": f"{float(last['vol_ratio_5d']):.2f}倍" if pd.notna(last["vol_ratio_5d"]) else "—",
                "vol_ratio_20d": f"{vr20:.2f}倍" if vr20 is not None else "—",
                "vol_ratio_60d": f"{float(last['vol_ratio_60d']):.2f}倍" if pd.notna(last["vol_ratio_60d"]) else "—",
                "vol_compare_text": _fmt_vol_compare(vr20),
                "regime_plain": plain_regime,
                "quadrant": _describe_vol_breadth_quadrant(vr20, br),
            }
            latest_rec["tape_sentence"] = build_plain_tape_sentence(latest_rec, report_date=report_date)
        l3_latest_map[univ] = latest_rec

    # 2. L1 宏观资金与利率
    df_l1 = pd.DataFrame()
    l1_as_of: date | None = None
    l1_data: dict[str, Any] | None = None
    l1_raw_latest: dict[str, Any] | None = None
    anchors: list[Any] = []
    if _table_exists(db, "calc_l1_environment"):
        sql_l1 = "SELECT * FROM calc_l1_environment"
        params_l1: list[Any] = []
        if report_date is not None:
            sql_l1 += " WHERE as_of_date <= ?"
            params_l1.append(report_date)
        sql_l1 += " ORDER BY as_of_date ASC"
        df_l1 = db.conn.execute(sql_l1, params_l1).df()
        anchors = load_policy_anchors_from_db(db)
        if not df_l1.empty:
            last_l1 = df_l1.iloc[-1]
            l1_as_of = pd.to_datetime(last_l1["as_of_date"]).date()
            active_anc = lookup_policy_anchor(anchors, l1_as_of)
            omo_5d = None
            if _table_exists(db, "raw_macro_series"):
                omo_row = db.conn.execute(
                    """
                    SELECT SUM(value)
                    FROM (
                        SELECT value FROM raw_macro_series
                        WHERE series_id = 'omo_net_injection' AND obs_date <= ?
                        ORDER BY obs_date DESC LIMIT 5
                    )
                    """,
                    [l1_as_of],
                ).fetchone()
                omo_5d = _clean_float(omo_row[0]) if omo_row else None
            trend_cn = {"down": "近3月继续走低", "flat": "近3月基本走平", "up": "近3月有所上行", "na": "暂无趋势"}
            pe_5y_raw = _clean_float(last_l1["hs300_pe_pct_5y"])
            pe_10y_raw = _clean_float(last_l1["hs300_pe_pct_10y"])
            trend_raw = str(last_l1["cn_10y_trend_60d"] or "na")
            val_rate_label, val_rate_badge_cls = _classify_l1_val_rate_badge(pe_5y_raw, pe_10y_raw, trend_raw)
            l1_deltas = compute_l1_deltas_and_streak(df_l1)
            dr_sp_bp = _clean_float(last_l1["dr007_spread_bp"])
            cn_us_bp = _clean_float(last_l1["cn_us_10y_spread_bp"])
            overall_reg = str(last_l1["overall_regime"])
            plain_reg_lbl, plain_reg_cls = FUNDING_REGIME_PLAIN_MAP.get(overall_reg, (overall_reg, "badge-na"))

            l1_raw_latest = {
                "overall_regime": overall_reg,
                "hs300_pe": _clean_float(last_l1["hs300_pe"]),
                "hs300_pe_pct_5y": pe_5y_raw,
                "hs300_pe_pct_10y": pe_10y_raw,
                "cn_10y_cgb": _clean_float(last_l1["cn_10y_cgb"]),
                "cn_10y_trend_60d": trend_raw,
                "dr007": _clean_float(last_l1["dr007"]),
                "dr007_spread_bp": dr_sp_bp,
                "corridor_ceiling_touch_20d": _clean_int(last_l1["corridor_ceiling_touch_20d"]),
                "cn_us_10y_spread_bp": cn_us_bp,
                "usdcnh": _clean_float(last_l1["usdcnh"]),
                "cnh_hibor_1w": _clean_float(last_l1["cnh_hibor_1w"]),
                "regime_streak_days": l1_deltas["regime_streak_days"],
            }
            l1_data = {
                "as_of_date": l1_as_of.isoformat(),
                "overall_regime": overall_reg,
                "overall_regime_plain": plain_reg_lbl,
                "overall_regime_class": plain_reg_cls,
                "regime_streak_days": l1_deltas["regime_streak_days"],
                "dr007_spread_d5": l1_deltas["dr007_spread_d5_txt"],
                "cn10y_d20": l1_deltas["cn10y_d20_txt"],
                "cn_us_d20": l1_deltas["cn_us_d20_txt"],
                "usdcnh_d60": l1_deltas["usdcnh_d60_txt"],
                "val_rate_plain_label": translate_val_rate_label(val_rate_label),
                "val_rate_badge_class": val_rate_badge_cls,
                "hs300_pe": f"{float(last_l1['hs300_pe']):.2f}倍" if pd.notna(last_l1["hs300_pe"]) else "暂无",
                "hs300_pe_pct_5y": f"{pe_5y_raw * 100:.0f}%" if pe_5y_raw is not None else "暂无",
                "hs300_pe_pct_10y": f"{pe_10y_raw * 100:.0f}%" if pe_10y_raw is not None else "暂无",
                "cn_10y_cgb": f"{float(last_l1['cn_10y_cgb']):.2f}%" if pd.notna(last_l1["cn_10y_cgb"]) else "暂无",
                "cn_10y_trend_60d": trend_cn.get(trend_raw, "暂无"),
                "dr007": f"{float(last_l1['dr007']):.2f}%" if pd.notna(last_l1["dr007"]) else "暂无",
                "dr007_20d_avg": f"{float(last_l1['dr007_20d_avg']):.2f}%" if pd.notna(last_l1["dr007_20d_avg"]) else "暂无",
                "omo_anchor": f"{float(last_l1['omo_7d_anchor']):.2f}%" if pd.notna(last_l1["omo_7d_anchor"]) else "暂无",
                "anchor_effective": str(active_anc.effective_date) if active_anc is not None else "—",
                "corridor_range": (
                    f"{active_anc.corridor_floor_rate:.2f}% ~ {active_anc.corridor_ceiling_rate:.2f}%"
                    if active_anc is not None and active_anc.corridor_floor_rate is not None
                    else "无固定区间"
                ),
                "dr007_spread_pct": f"{dr_sp_bp / 100.0:+.2f}%" if dr_sp_bp is not None else "暂无",
                "ceiling_touches": int(last_l1["corridor_ceiling_touch_20d"]) if pd.notna(last_l1["corridor_ceiling_touch_20d"]) else 0,
                "ncd_1y_aaa": f"{float(last_l1['ncd_1y_aaa']):.2f}%" if pd.notna(last_l1["ncd_1y_aaa"]) else "暂无",
                "omo_net_5d": f"{omo_5d:+.0f} 亿" if omo_5d is not None else "暂无",
                "cn_us_spread_pct": f"{cn_us_bp / 100.0:+.2f}%" if cn_us_bp is not None else "暂无",
                "usdcnh": f"{float(last_l1['usdcnh']):.4f}" if pd.notna(last_l1["usdcnh"]) else "暂无",
                "cnh_hibor_1w": f"{float(last_l1['cnh_hibor_1w']):.2f}%" if pd.notna(last_l1["cnh_hibor_1w"]) else "暂无",
                "fx_regime_shift": bool(last_l1["fx_regime_shift_flag"]) if pd.notna(last_l1["fx_regime_shift_flag"]) else False,
            }

    # 3. IF 股指期货
    df_if = pd.DataFrame()
    if_as_of: date | None = None
    latest_if_rows: list[dict[str, Any]] = []
    if _table_exists(db, "calc_l2_if_basis_daily"):
        sql_if = "SELECT * FROM calc_l2_if_basis_daily"
        params_if: list[Any] = []
        if report_date is not None:
            sql_if += " WHERE trade_date <= ?"
            params_if.append(report_date)
        sql_if += " ORDER BY trade_date ASC, dte_calendar_days ASC"
        df_if = db.conn.execute(sql_if, params_if).df()
        if not df_if.empty:
            max_if_dt = pd.to_datetime(df_if["trade_date"].max()).date()
            if_as_of = max_if_dt
            day_if = df_if[pd.to_datetime(df_if["trade_date"]).dt.date == max_if_dt].sort_values("dte_calendar_days")
            for _, r in day_if.iterrows():
                ann_v = _clean_float(r["annualized_discount_rate"])
                raw_v = _clean_float(r["raw_discount_rate"])
                if ann_v is None:
                    ann_txt = "临近到期不计"
                elif ann_v >= 0:
                    ann_txt = f"折价 {ann_v * 100:.2f}%"
                else:
                    ann_txt = f"溢价 {abs(ann_v) * 100:.2f}%"
                latest_if_rows.append(
                    {
                        "trade_date": max_if_dt.isoformat(),
                        "thscode": str(r["thscode"]),
                        "contract_role": str(r["contract_role"]),
                        "role_cn": translate_contract_role(str(r["contract_role"])),
                        "spot_close": _clean_float(r["spot_close"], 2),
                        "futures_close": _clean_float(r["futures_close"], 2),
                        "dte_calendar_days": _clean_int(r["dte_calendar_days"]),
                        "raw_discount_rate": raw_v,
                        "raw_discount_txt": f"{raw_v * 100:+.2f}%" if raw_v is not None else "—",
                        "annualized_discount_rate": ann_v,
                        "annualized_txt": ann_txt,
                        "is_dividend_season": bool(r["is_dividend_season"]),
                        "is_near_expiry": bool(r["is_near_expiry"]),
                    }
                )

    # 4. 股债性价比 ERP
    df_erp = pd.DataFrame()
    erp_latest: dict[str, Any] | None = None
    erp_raw_latest: dict[str, Any] | None = None
    if _table_exists(db, "calc_l2_erp_daily"):
        sql_erp = "SELECT * FROM calc_l2_erp_daily"
        params_erp: list[Any] = []
        if report_date is not None:
            sql_erp += " WHERE as_of_date <= ?"
            params_erp.append(report_date)
        sql_erp += " ORDER BY as_of_date ASC"
        df_erp = db.conn.execute(sql_erp, params_erp).df()
        if not df_erp.empty:
            last_e = df_erp.iloc[-1]
            ey_c = _clean_float(last_e["ey_contribution_pp"])
            bd_c = _clean_float(last_e["bond_contribution_pp"])
            erp_v = _clean_float(last_e["erp_pct"])
            mean_v = _clean_float(last_e["erp_mean_pct"])
            dev_v = (
                round(erp_v - mean_v, 2)
                if (erp_v is not None and mean_v is not None)
                else (round((ey_c or 0.0) + (bd_c or 0.0), 2) if (ey_c is not None and bd_c is not None) else None)
            )
            erp_raw_latest = {
                "erp_pct": erp_v,
                "erp_mean_pct": mean_v,
                "earnings_yield_pct": _clean_float(last_e["earnings_yield_pct"]),
                "cn_10y_cgb_pct": _clean_float(last_e["cn_10y_cgb_pct"]),
                "erp_zscore": _clean_float(last_e["erp_zscore"]),
                "ey_contribution_pp": ey_c,
                "bond_contribution_pp": bd_c,
                "dominant_driver": str(last_e["dominant_driver"]),
            }
            erp_latest = {
                "as_of_date": _fmt_date(last_e["as_of_date"]),
                "erp_pct": f"{float(last_e['erp_pct']):.2f}%",
                "mean_pct": f"{mean_v:.2f}%" if mean_v is not None else "—",
                "dev_pct": f"{dev_v:+.2f}%" if dev_v is not None else "—",
                "ey_pct": f"{float(last_e['earnings_yield_pct']):.2f}%",
                "cgb_pct": f"{float(last_e['cn_10y_cgb_pct']):.2f}%",
                "ey_contrib": f"{ey_c:+.2f}%" if ey_c is not None else "—",
                "bond_contrib": f"{bd_c:+.2f}%" if bd_c is not None else "—",
                "dominant_driver": str(last_e["dominant_driver"]),
                "rating": str(last_e["rating"]),
            }

    # 5. 估值位置
    val_raw_latest: dict[str, Any] | None = None
    val_dispersion_items: list[dict[str, Any]] = []
    if l1_raw_latest and l1_raw_latest.get("hs300_pe") is not None:
        val_dispersion_items.append(
            {
                "label": "沪深300市盈率（大盘）",
                "value_text": f"{l1_raw_latest['hs300_pe']:.2f}倍",
                "pct_10y": _clean_float(
                    l1_raw_latest["hs300_pe_pct_10y"] * 100.0
                    if l1_raw_latest.get("hs300_pe_pct_10y") is not None
                    else None,
                    1,
                ),
                "pct_5y": _clean_float(
                    l1_raw_latest["hs300_pe_pct_5y"] * 100.0
                    if l1_raw_latest.get("hs300_pe_pct_5y") is not None
                    else None,
                    1,
                ),
            }
        )
    if _table_exists(db, "calc_l2_valuation_position"):
        sql_v = "SELECT * FROM calc_l2_valuation_position"
        params_v: list[Any] = []
        if report_date is not None:
            sql_v += " WHERE as_of_date <= ?"
            params_v.append(report_date)
        sql_v += " ORDER BY as_of_date DESC LIMIT 1"
        df_v = db.conn.execute(sql_v, params_v).df()
        if not df_v.empty:
            lv = df_v.iloc[0]
            val_raw_latest = {
                "as_of_date": _fmt_date(lv["as_of_date"]),
                "mktcap_to_gdp": _clean_float(lv["mktcap_to_gdp"]),
                "mktcap_to_gdp_pct_5y": _clean_float(lv["mktcap_to_gdp_pct_5y"]),
                "mktcap_to_gdp_pct_10y": _clean_float(lv["mktcap_to_gdp_pct_10y"]),
                "full_a_pe_equal": _clean_float(lv["full_a_pe_equal"]),
                "full_a_pe_equal_pct_5y": _clean_float(lv["full_a_pe_equal_pct_5y"]),
                "full_a_pe_equal_pct_10y": _clean_float(lv["full_a_pe_equal_pct_10y"]),
                "full_a_pe_median": _clean_float(lv["full_a_pe_median"]),
                "full_a_pe_median_pct_5y": _clean_float(lv["full_a_pe_median_pct_5y"]),
                "full_a_pe_median_pct_10y": _clean_float(lv["full_a_pe_median_pct_10y"]),
            }
            for key, p10_k, p5_k, lbl, fmt in (
                ("full_a_pe_equal", "full_a_pe_equal_pct_10y", "full_a_pe_equal_pct_5y", "全A平均市盈率", lambda v: f"{v:.2f}倍"),
                ("full_a_pe_median", "full_a_pe_median_pct_10y", "full_a_pe_median_pct_5y", "全A中位数（普通股）", lambda v: f"{v:.2f}倍"),
                ("mktcap_to_gdp", "mktcap_to_gdp_pct_10y", "mktcap_to_gdp_pct_5y", "股市总市值 ÷ GDP", lambda v: f"{v * 100:.1f}%"),
            ):
                if val_raw_latest[key] is not None:
                    val_dispersion_items.append(
                        {
                            "label": lbl,
                            "value_text": fmt(val_raw_latest[key]),
                            "pct_10y": _clean_float(
                                val_raw_latest[p10_k] * 100.0 if val_raw_latest[p10_k] is not None else None, 1
                            ),
                            "pct_5y": _clean_float(
                                val_raw_latest[p5_k] * 100.0 if val_raw_latest[p5_k] is not None else None, 1
                            ),
                        }
                    )

    # 6. 国家队季报
    df_nt = pd.DataFrame()
    nt_raw_latest: dict[str, Any] | None = None
    if _table_exists(db, "calc_l2_national_team_quarterly"):
        sql_nt = "SELECT * FROM calc_l2_national_team_quarterly"
        params_nt: list[Any] = []
        if report_date is not None:
            sql_nt += " WHERE disclosure_deadline <= ?"
            params_nt.append(report_date)
        sql_nt += " ORDER BY report_period ASC"
        df_nt = db.conn.execute(sql_nt, params_nt).df()
        if not df_nt.empty:
            last_nt = df_nt.iloc[-1]
            nt_raw_latest = {
                "report_period": _fmt_date(last_nt["report_period"]),
                "disclosure_deadline": _fmt_date(last_nt["disclosure_deadline"]),
                "total_shares_yi": f"{float(last_nt['total_shares']) / 1e8:,.1f} 亿股",
                "total_stock_count": _clean_int(last_nt["total_stock_count"]),
                "common_stock_count": _clean_int(last_nt["common_stock_count"]),
                "coverage_drop_warning": bool(last_nt["coverage_drop_warning"])
                if pd.notna(last_nt["coverage_drop_warning"])
                else False,
                "common_shares_qoq_pct": _clean_float(last_nt["common_shares_qoq_pct"], 2),
                "common_shares_4q_pct": _clean_float(last_nt["common_shares_4q_pct"], 2),
                "consecutive_increase_quarters": int(last_nt["consecutive_increase_quarters"]),
                "consecutive_decrease_quarters": int(last_nt["consecutive_decrease_quarters"]),
            }

    # 7. 宽基 ETF 资金流向 + 7 大板块
    df_etf = pd.DataFrame()
    etf_raw_latest: dict[str, Any] | None = None
    if _table_exists(db, "calc_l2_etf_flow_daily"):
        sql_etf = "SELECT * FROM calc_l2_etf_flow_daily"
        params_etf: list[Any] = []
        if report_date is not None:
            sql_etf += " WHERE trade_date <= ?"
            params_etf.append(report_date)
        sql_etf += " ORDER BY trade_date ASC"
        df_etf = db.conn.execute(sql_etf, params_etf).df()
        if not df_etf.empty:
            last_etf = df_etf.iloc[-1]
            etf_raw_latest = {
                "trade_date": _fmt_date(last_etf["trade_date"]),
                "active_etf_count": int(last_etf["active_etf_count"]),
                "pool_size": int(last_etf["pool_size"]),
                "rate_5d_smooth": _clean_float(last_etf["rate_5d_smooth"]),
                "rate_20d_smooth": _clean_float(last_etf["rate_20d_smooth"]),
                "upper_band": _clean_float(last_etf["upper_band"]),
                "lower_band": _clean_float(last_etf["lower_band"]),
                "band_status": str(last_etf["band_status"]),
                "smooth_window": int(cfg.l2.etf_smooth_long_window),
                "band_sigma": float(cfg.l2.etf_band_sigma),
            }
    etf_family_rows = compute_etf_family_flows(db, report_date=report_date)

    # 8. 港股风向标
    df_hk = pd.DataFrame()
    hk_raw_latest: dict[str, Any] | None = None
    if _table_exists(db, "calc_l2_hk_trend_daily"):
        sql_hk = "SELECT * FROM calc_l2_hk_trend_daily"
        params_hk: list[Any] = []
        if report_date is not None:
            sql_hk += " WHERE trade_date <= ?"
            params_hk.append(report_date)
        sql_hk += " ORDER BY trade_date ASC"
        df_hk = db.conn.execute(sql_hk, params_hk).df()
        if not df_hk.empty:
            last_hk = df_hk.iloc[-1]
            hk_raw_latest = {
                "trade_date": _fmt_date(last_hk["trade_date"]),
                "hsi_close": _clean_float(last_hk["hsi_close"]),
                "hsi_ma60": _clean_float(last_hk["hsi_ma60"]),
                "hsi_structure": str(last_hk["hsi_structure"]),
                "hstech_close": _clean_float(last_hk["hstech_close"]),
                "hstech_ma60": _clean_float(last_hk["hstech_ma60"]),
                "hstech_structure": str(last_hk["hstech_structure"]),
            }

    # 9. 期权 PCR
    df_pcr_all = pd.DataFrame()
    pcr_as_of: date | None = None
    pcr_latest_cards: list[dict[str, Any]] = []
    if _table_exists(db, "calc_l3_options_pcr_daily"):
        sql_pcr = "SELECT * FROM calc_l3_options_pcr_daily"
        params_pcr: list[Any] = []
        if report_date is not None:
            sql_pcr += " WHERE trade_date <= ?"
            params_pcr.append(report_date)
        sql_pcr += " ORDER BY variety_code ASC, trade_date ASC"
        df_pcr_all = db.conn.execute(sql_pcr, params_pcr).df()

    pcr_meta_order = [
        ("IO", "沪深 300 股指期权（大盘蓝筹）", "hs300"),
        ("510300O", "沪深 300 ETF 期权（大盘蓝筹）", "hs300"),
        ("510500O", "中证 500 ETF 期权（中盘成长）", "csi500"),
    ]
    for vc, label, group_tag in pcr_meta_order:
        sub_p = df_pcr_all[df_pcr_all["variety_code"] == vc].copy() if not df_pcr_all.empty else pd.DataFrame()
        latest_p = None
        if not sub_p.empty:
            last_p = sub_p.iloc[-1]
            dt_p = pd.to_datetime(last_p["trade_date"]).date()
            if pcr_as_of is None or dt_p > pcr_as_of:
                pcr_as_of = dt_p
            latest_p = {
                "trade_date": dt_p.isoformat(),
                "coverage_pct": f"{float(last_p['coverage_ratio']) * 100:.1f}%",
                "coverage_ok": float(last_p["coverage_ratio"]) >= cfg.options.coverage_warn_threshold,
                "contracts_txt": f"{int(last_p['active_contracts_fetched'])}/{int(last_p['active_contracts_total'])}",
                "volume_pcr": _clean_float(last_p["volume_pcr"], 2),
                "volume_pcr_ma5": _clean_float(last_p["volume_pcr_ma5"], 2),
                "oi_pcr": _clean_float(last_p["oi_pcr"], 2),
                "oi_pcr_ma5": _clean_float(last_p["oi_pcr_ma5"], 2),
                "is_expiry_week": bool(last_p["is_expiry_week"]),
            }
        pcr_latest_cards.append(
            {
                "variety_code": vc,
                "title": label,
                "group_tag": group_tag,
                "latest": latest_p,
            }
        )

    tz = ZoneInfo(cfg.timezone)
    now_sh = datetime.now(tz)
    candidate_dates = [d for d in (report_date, l1_as_of, if_as_of, pcr_as_of, l3_as_of) if d is not None]
    eff_report_date = report_date or (max(candidate_dates) if candidate_dates else now_sh.date())
    latest_meta = list_available_dates(db, limit=1)
    latest_db_date_str = latest_meta.get("latest_date")
    is_historical = bool(
        report_date is not None and latest_db_date_str is not None and eff_report_date.isoformat() < latest_db_date_str
    )

    return {
        "now_sh": now_sh,
        "eff_report_date": eff_report_date,
        "is_historical": is_historical,
        "l3_frames": l3_frames,
        "l3_latest_map": l3_latest_map,
        "l3_sh_raw": l3_sh_raw,
        "l3_as_of": l3_as_of,
        "df_l1": df_l1,
        "l1_as_of": l1_as_of,
        "l1_data": l1_data,
        "l1_raw_latest": l1_raw_latest,
        "anchors": anchors,
        "df_if": df_if,
        "if_as_of": if_as_of,
        "latest_if_rows": latest_if_rows,
        "df_erp": df_erp,
        "erp_latest": erp_latest,
        "erp_raw_latest": erp_raw_latest,
        "val_raw_latest": val_raw_latest,
        "val_dispersion_items": val_dispersion_items,
        "df_nt": df_nt,
        "nt_raw_latest": nt_raw_latest,
        "df_etf": df_etf,
        "etf_raw_latest": etf_raw_latest,
        "etf_family_rows": etf_family_rows,
        "df_hk": df_hk,
        "hk_raw_latest": hk_raw_latest,
        "df_pcr_all": df_pcr_all,
        "pcr_as_of": pcr_as_of,
        "pcr_latest_cards": pcr_latest_cards,
    }


def _build_health_view(
    db: BruceDB,
    cfg: AppConfig,
    eff_report_date: date,
    as_of_lags: dict[str, dict[str, Any]],
    *,
    is_historical: bool = False,
) -> dict[str, Any] | None:
    extra_secrets = _load_extra_secrets(cfg)
    try:
        h_rep = collect_system_health(db, cfg, reference_date=eff_report_date, as_of_cutoff=is_historical)
        st_cn_map = {"healthy": "全部正常", "warn": "基本正常（个别有延迟）", "degraded": "需同步更新"}
        st_cls_map = {"healthy": "badge-ok", "warn": "badge-neutral", "degraded": "badge-high"}
        stale_or_missing = [f for f in h_rep.freshness if f.status != "ok"]
        lagged_names = [
            {"funding": "资金利率", "tape": "每日盘面", "futures": "股指期货", "options": "期权数据"}[k]
            for k, m in as_of_lags.items()
            if m["level"] in ("warn", "danger")
        ]
        eff_overall = h_rep.overall_status
        if eff_overall == "healthy" and lagged_names:
            eff_overall = "warn"
        issue_parts: list[str] = []
        if lagged_names:
            issue_parts.append(f"{'、'.join(lagged_names)}为上一交易日数据")
        if stale_or_missing:
            issue_parts.append(f"有 {len(stale_or_missing)} 项数据超期或缺失")
        if h_rep.recent_etl_failed > 0:
            issue_parts.append(f"近期后台同步失败 {h_rep.recent_etl_failed} 次")

        return {
            "overall_status": eff_overall,
            "overall_label": st_cn_map.get(eff_overall, eff_overall),
            "overall_badge_class": st_cls_map.get(eff_overall, "badge-na"),
            "summary_note": "；".join(issue_parts) if issue_parts else "全部 9 项基础数据均已正常更新",
            "reference_date": h_rep.reference_date.isoformat(),
            "recent_sync_failed": h_rep.recent_etl_failed,
            "recent_sync_failures": [
                {
                    "job_name": f["job_name"],
                    "started_at": str(f["started_at"])[:19],
                    "error_message": _sanitize_offline_text(str(f["error_message"]), extra_secrets)[:160],
                }
                for f in h_rep.recent_etl_failures
            ],
            "recent_pipeline_runs": list(h_rep.recent_pipeline_runs),
            "freshness": [
                {
                    "group": _HEALTH_LAYER_PLAIN.get(f.layer, f.layer),
                    "dataset": _HEALTH_DATASET_PLAIN.get(f.dataset, f.dataset),
                    "latest_date": f.latest_date.isoformat() if f.latest_date else "—",
                    "age_days": f.age_days,
                    "sla_max_days": f.sla_max_days,
                    "age_txt": f"距今 {f.age_days} 天（正常 ≤{f.sla_max_days} 天）" if f.age_days is not None else "暂无数据",
                    "status": f.status,
                    "status_label": {"ok": "正常", "stale": "偏旧", "missing": "缺失"}.get(f.status, f.status),
                    "status_class": {"ok": "badge-ok", "stale": "badge-neutral", "missing": "badge-high"}.get(
                        f.status, "badge-na"
                    ),
                    "row_count": f.row_count,
                }
                for f in h_rep.freshness
            ],
        }
    except Exception:
        return None


def get_overview_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
) -> dict[str, Any]:
    """构建首屏总览 + 6 项体检 + 行情一览 + 重点提醒 + 观察纪要 JSON 载荷（严禁打分）。"""
    c = cfg or load_config()
    core = _load_core_frames(db, c, report_date)
    eff_report_date: date = core["eff_report_date"]

    snapshot = build_checkup_snapshot_from_db(db, c, checkup_date=report_date)
    consensus_plain_label, consensus_badge_class = CONSENSUS_PLAIN_MAP.get(
        snapshot.consensus_status, (snapshot.consensus_status, "badge-na")
    )
    span_days = snapshot.cross_section_span_days
    hf_span_days = snapshot.high_freq_span_days
    if snapshot.is_quarterly_lag_only and hf_span_days is not None:
        date_span_note = f"5 项日频指标均在 {hf_span_days} 天内更新，国家队持股为最近一期季报"
    elif snapshot.has_abnormal_cross_section_gap and span_days is not None:
        date_span_note = f"部分指标更新日期相差 {span_days} 天，建议先同步最新数据"
    elif span_days is not None:
        date_span_note = f"各项数据更新日期齐整（相差 {span_days} 天内）"
    else:
        date_span_note = "暂无有效更新日期"

    if_preferred = [
        r
        for r in core["latest_if_rows"]
        if r["contract_role"] in ("near_2", "quarter_1", "quarter_2")
        and r["annualized_discount_rate"] is not None
    ] or [r for r in core["latest_if_rows"] if r["annualized_discount_rate"] is not None]
    if_primary = if_preferred[0] if if_preferred else None

    l2_proximity = build_l2_trigger_proximity(
        snapshot,
        val_row=core["val_raw_latest"],
        erp_row=core["erp_raw_latest"],
        nt_row=core["nt_raw_latest"],
        if_primary=if_primary,
        etf_row=core["etf_raw_latest"],
        hk_row=core["hk_raw_latest"],
        cfg=c,
    )
    checkup_items = build_plain_checkup_items(
        snapshot,
        val_row=core["val_raw_latest"],
        erp_row=core["erp_raw_latest"],
        nt_row=core["nt_raw_latest"],
        latest_if_rows=core["latest_if_rows"],
        etf_row=core["etf_raw_latest"],
        hk_row=core["hk_raw_latest"],
        l2_proximity=l2_proximity,
    )
    cross_layer_insights = build_cross_layer_insights(
        l1_raw=core["l1_raw_latest"],
        val_row=core["val_raw_latest"],
        erp_row=core["erp_raw_latest"],
        snapshot=snapshot,
        l3_sh_raw=core["l3_sh_raw"],
        etf_row=core["etf_raw_latest"],
        etf_family_rows=core["etf_family_rows"],
    )
    near_items = [r for r in l2_proximity.get("rows", []) if r.get("closeness") == "near"]
    if near_items and len(cross_layer_insights) < 5:
        first_near = near_items[0]
        cross_layer_insights.append(
            {
                "level": "info",
                "tag": "接近变盘门槛",
                "text": f"「{first_near['name']}」目前{first_near['distance']}，是 6 项指标中最容易率先变化的一项，值得留意。",
            }
        )

    plain_summary = build_plain_summary(
        l1_data=core["l1_data"],
        l1_raw=core["l1_raw_latest"],
        snapshot=snapshot,
        checkup_plain_items=checkup_items,
        l3_sh_summary=core["l3_latest_map"].get("sh_sz"),
        l3_sh_raw=core["l3_sh_raw"],
        l2_proximity=l2_proximity,
        erp_latest=core["erp_latest"],
        report_date=eff_report_date,
        l3_as_of=core["l3_as_of"],
        etf_latest=core["etf_raw_latest"],
        etf_family_rows=core["etf_family_rows"],
        is_historical=core["is_historical"],
    )
    benchmark_strip = build_benchmark_strip(
        db,
        report_date=report_date,
        df_l1=core["df_l1"],
        df_hk=core["df_hk"],
        df_l3_sh=core["l3_frames"].get("sh_sz"),
    )
    for card in benchmark_strip:
        if "d1_val" in card:
            card["d1_val"] = _clean_float(card["d1_val"], 3)

    audit_history = list_audit_records(db, limit=20)
    if core["is_historical"]:
        audit_history = [r for r in audit_history if r.created_date <= eff_report_date]
    audit_history = audit_history[:8]
    active_audit = next((r for r in audit_history if r.lifecycle_state == "active"), None)
    audit_memo = build_plain_audit_memo(
        snapshot,
        checkup_items,
        is_committed=active_audit is not None,
        created_date=str(active_audit.created_date) if active_audit is not None else eff_report_date.isoformat(),
        horizon_days_max=active_audit.horizon_days_max if active_audit is not None else 180,
    )
    lifecycle_cn = {"active": "生效中", "invalidated": "已更新重评", "expired": "已到期归档"}
    audit_history_rows = [
        {
            "record_id": r.record_id,
            "created_date": str(r.created_date),
            "lifecycle_state": r.lifecycle_state,
            "lifecycle_label": lifecycle_cn.get(r.lifecycle_state, r.lifecycle_state),
            "invalidation_reason": _humanize_audit_reason(r.invalidation_reason),
        }
        for r in audit_history
    ]

    research_baselines = load_research_baselines(
        c,
        l1_regime=core["l1_raw_latest"]["overall_regime"] if core["l1_raw_latest"] else None,
        snapshot=snapshot,
        l3_sh_raw=core["l3_sh_raw"],
    )
    briefing = build_investor_briefing(
        l1_data=core["l1_data"],
        l1_raw=core["l1_raw_latest"],
        snapshot=snapshot,
        checkup_plain_items=checkup_items,
        l2_proximity=l2_proximity,
        val_row=core["val_raw_latest"],
        erp_row=core["erp_raw_latest"],
        nt_row=core["nt_raw_latest"],
        if_primary=if_primary,
        etf_row=core["etf_raw_latest"],
        etf_family_rows=core["etf_family_rows"],
        hk_row=core["hk_raw_latest"],
        l3_sh_summary=core["l3_latest_map"].get("sh_sz"),
        l3_sh_raw=core["l3_sh_raw"],
        pcr_latest_cards=core["pcr_latest_cards"],
        audit_history_rows=audit_history_rows,
        research_baselines=research_baselines,
        report_date=eff_report_date,
        is_historical=core["is_historical"],
    )

    as_of_lags = {
        "funding": _compute_lag_meta(core["l1_as_of"], eff_report_date, warn_days=7, danger_days=12),
        "tape": _compute_lag_meta(core["l3_as_of"], eff_report_date, warn_days=1, danger_days=4),
        "futures": _compute_lag_meta(core["if_as_of"], eff_report_date, warn_days=1, danger_days=4),
        "options": _compute_lag_meta(core["pcr_as_of"], eff_report_date, warn_days=1, danger_days=4),
    }
    health_view = _build_health_view(db, c, eff_report_date, as_of_lags, is_historical=core["is_historical"])

    return {
        "version": __version__,
        "generated_at": core["now_sh"].strftime("%Y-%m-%d %H:%M"),
        "report_date": eff_report_date.isoformat(),
        "is_historical": core["is_historical"],
        "compliance": COMPLIANCE_NOTICE,
        "plain_summary": plain_summary,
        "briefing": briefing,
        "benchmark_strip": benchmark_strip,
        "insights": cross_layer_insights,
        "checkup": {
            "consensus_label": consensus_plain_label,
            "consensus_badge_class": consensus_badge_class,
            "valid_count": snapshot.valid_count,
            "counts": {
                "high": snapshot.high_count,
                "neutral": snapshot.neutral_count,
                "low": snapshot.low_count,
                "na": snapshot.na_count,
            },
            "date_span_note": date_span_note,
            "items": checkup_items,
            "proximity": l2_proximity,
        },
        "macro_summary": {
            "latest": core["l1_data"],
            "points": build_plain_macro_points(core["l1_data"], core["l1_raw_latest"]),
        },
        "tape_summary": {
            "sh_sz": core["l3_latest_map"].get("sh_sz"),
            "all_a": core["l3_latest_map"].get("all_a"),
            "pcr": core["pcr_latest_cards"],
            "futures_if": core["latest_if_rows"],
        },
        "audit": {
            "memo": audit_memo,
            "history": audit_history_rows,
        },
        "health": health_view,
    }


def get_valuation_charts_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
    range_key: str = "1y",
) -> dict[str, Any]:
    """构建「估值与大资金」页签的全部 ECharts 交互图表时序与明细数据。"""
    c = cfg or load_config()
    core = _load_core_frames(db, c, report_date)
    hs_dates, hs_closes = _load_hs300_series(db, core["eff_report_date"])

    # 1. ERP 股债性价比
    df_erp = _slice_df_by_range(core["df_erp"], "as_of_date", range_key)
    erp_dates = [_fmt_date(v) or "" for v in df_erp["as_of_date"]] if not df_erp.empty else []
    erp_payload = {
        "dates": erp_dates,
        "erp_pct": [_clean_float(v, 2) for v in df_erp["erp_pct"]] if not df_erp.empty else [],
        "mean_pct": [_clean_float(v, 2) for v in df_erp["erp_mean_pct"]] if not df_erp.empty else [],
        "upper_band": [_clean_float(v, 2) for v in df_erp["erp_upper_2sigma_pct"]] if not df_erp.empty else [],
        "lower_band": [_clean_float(v, 2) for v in df_erp["erp_lower_2sigma_pct"]] if not df_erp.empty else [],
        "earnings_yield_pct": [_clean_float(v, 2) for v in df_erp["earnings_yield_pct"]] if not df_erp.empty else [],
        "cn_10y_cgb_pct": [_clean_float(v, 2) for v in df_erp["cn_10y_cgb_pct"]] if not df_erp.empty else [],
        "ey_contrib": [_clean_float(v, 2) for v in df_erp["ey_contribution_pp"]] if not df_erp.empty else [],
        "bond_contrib": [_clean_float(v, 2) for v in df_erp["bond_contribution_pp"]] if not df_erp.empty else [],
        "hs300_close": _align_hs300_to_dates(erp_dates, hs_dates, hs_closes),
        "milestones": _filter_milestones_for_dates(erp_dates, core["eff_report_date"]),
        "latest": core["erp_latest"],
    }

    # 2. 宽基 ETF 资金流向
    # 注意：calibrated_v1 中主信号窗口为 5 日（rate_5d_smooth 与 rate_20d_smooth 在库内同为 5 日），
    # 这里在切片前基于 `weighted_daily_rate` 额外计算真正的 20 日平滑趋势（按 5 日折算以与 5 日线及上下轨同量纲对比）
    # 以及 20 日累计份额变动率，彻底消除 5 日线与 20 日线重合的错觉。
    df_etf_full = core["df_etf"].copy()
    if not df_etf_full.empty and "weighted_daily_rate" in df_etf_full.columns:
        w_daily = pd.to_numeric(df_etf_full["weighted_daily_rate"], errors="coerce")
        df_etf_full["pace_20d_5d_eq"] = w_daily.rolling(20, min_periods=10).mean() * 5.0
        df_etf_full["cum_20d"] = w_daily.rolling(20, min_periods=10).sum()
    else:
        df_etf_full["pace_20d_5d_eq"] = None
        df_etf_full["cum_20d"] = None
    df_etf = _slice_df_by_range(df_etf_full, "trade_date", range_key)
    etf_dates = [_fmt_date(v) or "" for v in df_etf["trade_date"]] if not df_etf.empty else []
    etf_payload = {
        "dates": etf_dates,
        "rate_5d": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in df_etf["rate_5d_smooth"]
        ]
        if not df_etf.empty
        else [],
        "rate_20d": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in df_etf["pace_20d_5d_eq"]
        ]
        if not df_etf.empty
        else [],
        "rate_20d_cum": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in df_etf["cum_20d"]
        ]
        if not df_etf.empty
        else [],
        "upper_band": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in df_etf["upper_band"]
        ]
        if not df_etf.empty
        else [],
        "lower_band": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in df_etf["lower_band"]
        ]
        if not df_etf.empty
        else [],
        "hs300_close": _align_hs300_to_dates(etf_dates, hs_dates, hs_closes),
        "milestones": _filter_milestones_for_dates(etf_dates, core["eff_report_date"]),
        "latest": core["etf_raw_latest"],
        "families": [
            {
                "family": r["family"],
                "label": r["label"],
                "etf_count": r["etf_count"],
                "weight_pct": r["weight_pct"],
                "rate_5d": _clean_float(r["rate_5d"] * 100.0 if r.get("rate_5d") is not None else None, 2),
                "rate_20d": _clean_float(r["rate_20d"] * 100.0 if r.get("rate_20d") is not None else None, 2),
                "rate_5d_txt": r["rate_5d_txt"],
                "rate_20d_txt": r["rate_20d_txt"],
            }
            for r in core["etf_family_rows"]
        ],
        "member_report": compute_etf_flow_report(db, report_date=core["eff_report_date"]),
    }

    # 3. 港股风向标
    df_hk = _slice_df_by_range(core["df_hk"], "trade_date", range_key)
    hsi_low60 = _clean_float(df_hk["hsi_close"].tail(60).min(), 1) if (not df_hk.empty and df_hk["hsi_close"].notna().any()) else None
    hstech_low60 = _clean_float(df_hk["hstech_close"].tail(60).min(), 1) if (not df_hk.empty and df_hk["hstech_close"].notna().any()) else None
    hk_payload = {
        "dates": [_fmt_date(v) for v in df_hk["trade_date"]] if not df_hk.empty else [],
        "hsi_close": [_clean_float(v, 1) for v in df_hk["hsi_close"]] if not df_hk.empty else [],
        "hsi_ma60": [_clean_float(v, 1) for v in df_hk["hsi_ma60"]] if not df_hk.empty else [],
        "hsi_ma120": [_clean_float(v, 1) for v in df_hk["hsi_ma120"]] if not df_hk.empty else [],
        "hsi_low60": hsi_low60,
        "hstech_close": [_clean_float(v, 1) for v in df_hk["hstech_close"]] if not df_hk.empty else [],
        "hstech_ma60": [_clean_float(v, 1) for v in df_hk["hstech_ma60"]] if not df_hk.empty else [],
        "hstech_ma120": [_clean_float(v, 1) for v in df_hk["hstech_ma120"]] if not df_hk.empty else [],
        "hstech_low60": hstech_low60,
        "latest": core["hk_raw_latest"],
    }

    # 4. 沪深 300 股指期货年化折溢价
    df_if = _slice_df_by_range(core["df_if"], "trade_date", range_key)
    if_dates: list[str] = []
    if_roles: dict[str, list[float | None]] = {"near_2": [], "quarter_1": [], "near_1": []}
    if not df_if.empty:
        piv = (
            df_if.assign(dt=pd.to_datetime(df_if["trade_date"]).dt.strftime("%Y-%m-%d"))
            .pivot_table(index="dt", columns="contract_role", values="annualized_discount_rate", aggfunc="first")
            .sort_index()
        )
        if_dates = list(piv.index)
        for role in ("near_2", "quarter_1", "near_1"):
            if role in piv.columns:
                if_roles[role] = [
                    _clean_float(float(v) * 100.0 if pd.notna(v) else None, 2) for v in piv[role]
                ]
            else:
                if_roles[role] = [None] * len(if_dates)
    if_payload = {
        "dates": if_dates,
        "near_2": if_roles["near_2"],
        "quarter_1": if_roles["quarter_1"],
        "near_1": if_roles["near_1"],
        "hs300_close": _align_hs300_to_dates(if_dates, hs_dates, hs_closes),
        "milestones": _filter_milestones_for_dates(if_dates, core["eff_report_date"]),
        "latest_contracts": core["latest_if_rows"],
    }

    # 5. 国家队季报
    df_nt = core["df_nt"]
    nt_payload = {
        "periods": [_fmt_date(v) for v in df_nt["report_period"]] if not df_nt.empty else [],
        "disclosure_deadlines": [_fmt_date(v) for v in df_nt["disclosure_deadline"]] if not df_nt.empty else [],
        "total_shares_yi": [
            _clean_float(float(v) / 1e8 if pd.notna(v) else None, 1) for v in df_nt["total_shares"]
        ]
        if not df_nt.empty
        else [],
        "common_stock_count": [_clean_int(v) for v in df_nt["common_stock_count"]] if not df_nt.empty else [],
        "qoq_pct": [_clean_float(v, 2) for v in df_nt["common_shares_qoq_pct"]] if not df_nt.empty else [],
        "yoy_4q_pct": [_clean_float(v, 2) for v in df_nt["common_shares_4q_pct"]] if not df_nt.empty else [],
        "latest": core["nt_raw_latest"],
    }

    return {
        "report_date": core["eff_report_date"].isoformat(),
        "is_historical": core["is_historical"],
        "range": range_key,
        "valuation_dispersion": {
            "as_of_date": core["val_raw_latest"]["as_of_date"] if core["val_raw_latest"] else None,
            "items": core["val_dispersion_items"],
        },
        "erp": erp_payload,
        "etf_flow": etf_payload,
        "hk_trend": hk_payload,
        "if_basis": if_payload,
        "national_team": nt_payload,
    }


def get_macro_charts_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
    range_key: str = "1y",
) -> dict[str, Any]:
    """构建「资金面与利率」页签的全部 ECharts 交互图表数据。"""
    c = cfg or load_config()
    core = _load_core_frames(db, c, report_date)
    hs_dates, hs_closes = _load_hs300_series(db, core["eff_report_date"])
    df_l1 = _slice_df_by_range(core["df_l1"], "as_of_date", range_key)
    anchors = core["anchors"]

    dates: list[str] = []
    dr007: list[float | None] = []
    dr007_20d: list[float | None] = []
    ncd_1y: list[float | None] = []
    cn_10y: list[float | None] = []
    anchor_line: list[float | None] = []
    floor_line: list[float | None] = []
    ceiling_line: list[float | None] = []
    cn_us_spread: list[float | None] = []
    usdcnh: list[float | None] = []
    cnh_hibor: list[float | None] = []
    regimes: list[str] = []
    plain_regimes: list[str] = []

    if not df_l1.empty:
        for _, row in df_l1.iterrows():
            dt_obj = pd.to_datetime(row["as_of_date"]).date()
            anc = lookup_policy_anchor(anchors, dt_obj)
            dates.append(dt_obj.isoformat())
            dr007.append(_clean_float(row["dr007"], 3))
            dr007_20d.append(_clean_float(row["dr007_20d_avg"], 3))
            ncd_1y.append(_clean_float(row["ncd_1y_aaa"], 3))
            cn_10y.append(_clean_float(row["cn_10y_cgb"], 3))
            anchor_line.append(_clean_float(row["omo_7d_anchor"], 3))
            floor_line.append(_clean_float(anc.corridor_floor_rate, 3) if anc is not None else None)
            ceiling_line.append(_clean_float(anc.corridor_ceiling_rate, 3) if anc is not None else None)
            sp_bp = _clean_float(row["cn_us_10y_spread_bp"])
            cn_us_spread.append(_clean_float(sp_bp / 100.0 if sp_bp is not None else None, 2))
            usdcnh.append(_clean_float(row["usdcnh"], 4))
            cnh_hibor.append(_clean_float(row["cnh_hibor_1w"], 2))
            reg = str(row["overall_regime"]) if pd.notna(row["overall_regime"]) else "数据不足"
            regimes.append(reg)
            plain_regimes.append(FUNDING_REGIME_PLAIN_MAP.get(reg, (reg, "badge-na"))[0])

    return {
        "report_date": core["eff_report_date"].isoformat(),
        "is_historical": core["is_historical"],
        "range": range_key,
        "summary": {
            "latest": core["l1_data"],
            "points": build_plain_macro_points(core["l1_data"], core["l1_raw_latest"]),
        },
        "corridor": {
            "dates": dates,
            "dr007": dr007,
            "dr007_20d": dr007_20d,
            "ncd_1y_aaa": ncd_1y,
            "cn_10y_cgb": cn_10y,
            "anchor": anchor_line,
            "floor": floor_line,
            "ceiling": ceiling_line,
            "regimes": regimes,
            "plain_regimes": plain_regimes,
            "hs300_close": _align_hs300_to_dates(dates, hs_dates, hs_closes),
            "milestones": _filter_milestones_for_dates(dates, core["eff_report_date"]),
        },
        "fx": {
            "dates": dates,
            "cn_us_spread_pct": cn_us_spread,
            "usdcnh": usdcnh,
            "cnh_hibor_1w": cnh_hibor,
        },
    }


def get_tape_charts_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
    range_key: str = "90d",
    universe: str = "sh_sz",
) -> dict[str, Any]:
    """构建「短线盘面与期权」页签的交互图表与 10 年历史参照数据。"""
    c = cfg or load_config()
    univ = universe if universe in ("sh_sz", "all_a") else "sh_sz"
    core = _load_core_frames(db, c, report_date)
    hs_dates, hs_closes = _load_hs300_series(db, core["eff_report_date"])
    df_full = core["l3_frames"].get(univ, pd.DataFrame())
    df_u = _slice_df_by_range(df_full, "trade_date", range_key)
    tape_dates = [_fmt_date(v) or "" for v in df_u["trade_date"]] if not df_u.empty else []

    series = {
        "dates": tape_dates,
        "breadth_pct": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 1) for v in df_u["breadth"]
        ]
        if not df_u.empty
        else [],
        "spread_pct": [
            _clean_float(float(v) * 100.0 if pd.notna(v) else None, 1) for v in df_u["amount_price_spread"]
        ]
        if not df_u.empty
        else [],
        "trin": [_clean_float(v, 2) for v in df_u["trin"]] if not df_u.empty else [],
        "total_amount_yi": [
            _clean_float(float(v) / 1e8 if pd.notna(v) else None, 1) for v in df_u["total_amount"]
        ]
        if not df_u.empty
        else [],
        "vol_ratio_5d": [_clean_float(v, 2) for v in df_u["vol_ratio_5d"]] if not df_u.empty else [],
        "vol_ratio_20d": [_clean_float(v, 2) for v in df_u["vol_ratio_20d"]] if not df_u.empty else [],
        "vol_ratio_60d": [_clean_float(v, 2) for v in df_u["vol_ratio_60d"]] if not df_u.empty else [],
        "n_up": [_clean_int(v) for v in df_u["n_up"]] if not df_u.empty else [],
        "n_down": [_clean_int(v) for v in df_u["n_down"]] if not df_u.empty else [],
        "regime_plain": [
            translate_tape_regime(str(v)) if pd.notna(v) else "暂无数据" for v in df_u["breadth_spread_trin_regime"]
        ]
        if not df_u.empty
        else [],
        "hs300_close": _align_hs300_to_dates(tape_dates, hs_dates, hs_closes),
        "milestones": _filter_milestones_for_dates(tape_dates, core["eff_report_date"]),
    }

    # 四象限最近 60 交易日
    quad_df = df_full.tail(60) if not df_full.empty else pd.DataFrame()
    quadrant_points: list[dict[str, Any]] = []
    if not quad_df.empty:
        total_q = len(quad_df)
        for idx, (_, row) in enumerate(quad_df.iterrows()):
            vr = _clean_float(row["vol_ratio_20d"], 2)
            br = _clean_float(float(row["breadth"]) * 100.0 if pd.notna(row["breadth"]) else None, 1)
            if vr is not None and br is not None:
                quadrant_points.append(
                    {
                        "date": _fmt_date(row["trade_date"]),
                        "vol_ratio_20d": vr,
                        "breadth_pct": br,
                        "amount_yi": _clean_float(float(row["total_amount"]) / 1e8, 0),
                        "is_latest": idx == total_q - 1,
                    }
                )

    # 期权 PCR（严格 3 品种隔离，成交比与持仓比隔离）
    df_pcr_all = core["df_pcr_all"]
    pcr_series: list[dict[str, Any]] = []
    for card in core["pcr_latest_cards"]:
        vc = card["variety_code"]
        sub_raw = df_pcr_all[df_pcr_all["variety_code"] == vc].copy() if not df_pcr_all.empty else pd.DataFrame()
        sub = _slice_df_by_range(sub_raw, "trade_date", range_key)
        pcr_series.append(
            {
                "variety_code": vc,
                "title": card["title"],
                "group_tag": card["group_tag"],
                "latest": card["latest"],
                "dates": [_fmt_date(v) for v in sub["trade_date"]] if not sub.empty else [],
                "volume_pcr": [_clean_float(v, 2) for v in sub["volume_pcr"]] if not sub.empty else [],
                "volume_pcr_ma5": [_clean_float(v, 2) for v in sub["volume_pcr_ma5"]] if not sub.empty else [],
                "oi_pcr": [_clean_float(v, 2) for v in sub["oi_pcr"]] if not sub.empty else [],
                "oi_pcr_ma5": [_clean_float(v, 2) for v in sub["oi_pcr_ma5"]] if not sub.empty else [],
            }
        )

    # 10 年大小盘资金偏向分布直方图（始终以沪深 10 年可比口径）
    df_sh = core["l3_frames"].get("sh_sz", pd.DataFrame())
    spread_hist: dict[str, Any] = {
        "has_data": False,
        "sample_days": 0,
        "bin_labels": [],
        "counts": [],
        "stats": None,
        "extreme_neg": [],
        "extreme_pos": [],
    }
    if not df_sh.empty and "amount_price_spread" in df_sh.columns:
        clean_s = df_sh["amount_price_spread"].dropna().astype(float)
        if not clean_s.empty:
            counts, edges = np.histogram(clean_s.to_numpy() * 100.0, bins=24, range=(-24.0, 24.0))
            labels = [f"{edges[i]:+.0f}%~{edges[i + 1]:+.0f}%" for i in range(len(counts))]
            spread_hist["has_data"] = True
            spread_hist["sample_days"] = int(len(clean_s))
            spread_hist["bin_labels"] = labels
            spread_hist["counts"] = [int(x) for x in counts]
            spread_hist["stats"] = {
                "mean": f"{float(clean_s.mean()) * 100:+.2f}%",
                "p5": f"{float(clean_s.quantile(0.05)) * 100:+.1f}%",
                "p50": f"{float(clean_s.quantile(0.50)) * 100:+.2f}%",
                "p95": f"{float(clean_s.quantile(0.95)) * 100:+.1f}%",
            }

    csv_path = c.output_dir / "research" / "l89_extreme_days.csv"
    if csv_path.exists():
        try:
            ext_df = pd.read_csv(csv_path)
            if core["is_historical"] and "trade_date" in ext_df.columns:
                ext_df = ext_df[ext_df["trade_date"].astype(str).str[:10] <= core["eff_report_date"].isoformat()]
            for slice_key, target_list in (
                ("extreme_negative_top20", spread_hist["extreme_neg"]),
                ("extreme_positive_top20", spread_hist["extreme_pos"]),
            ):
                sub_e = ext_df[ext_df["slice_type"] == slice_key].head(8)
                for _, er in sub_e.iterrows():
                    target_list.append(
                        {
                            "trade_date": str(er["trade_date"])[:10],
                            "spread": f"{float(er['amount_price_spread']) * 100:+.1f}%",
                            "large_up": f"{float(er['large_up_ratio']) * 100:.0f}%",
                            "large_ret": f"{float(er['large_avg_ret']) * 100:+.2f}%",
                            "small_up": f"{float(er['small_up_ratio']) * 100:.0f}%",
                            "small_ret": f"{float(er['small_avg_ret']) * 100:+.2f}%",
                        }
                    )
        except Exception:
            pass

    snapshot = build_checkup_snapshot_from_db(db, c, checkup_date=report_date)
    research_baselines = load_research_baselines(
        c,
        l1_regime=core["l1_raw_latest"]["overall_regime"] if core["l1_raw_latest"] else None,
        snapshot=snapshot,
        l3_sh_raw=core["l3_sh_raw"],
    )

    return {
        "report_date": core["eff_report_date"].isoformat(),
        "is_historical": core["is_historical"],
        "range": range_key,
        "universe": univ,
        "universe_label": "沪深两市（10年可比）" if univ == "sh_sz" else "全A市场（含北交所）",
        "sample_days": int(len(df_full)),
        "latest": core["l3_latest_map"].get(univ),
        "latest_by_universe": core["l3_latest_map"],
        "series": series,
        "quadrant": quadrant_points,
        "pcr": pcr_series,
        "spread_history": spread_hist,
        "research_baselines": research_baselines,
    }


def get_ops_status_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
) -> dict[str, Any]:
    """构建「数据状态与复盘」页签所需的新鲜度、流水线日志与库副本信息。"""
    c = cfg or load_config()
    core = _load_core_frames(db, c, report_date)
    eff_report_date: date = core["eff_report_date"]

    as_of_lags = {
        "funding": _compute_lag_meta(core["l1_as_of"], eff_report_date, warn_days=7, danger_days=12),
        "tape": _compute_lag_meta(core["l3_as_of"], eff_report_date, warn_days=1, danger_days=4),
        "futures": _compute_lag_meta(core["if_as_of"], eff_report_date, warn_days=1, danger_days=4),
        "options": _compute_lag_meta(core["pcr_as_of"], eff_report_date, warn_days=1, danger_days=4),
    }
    health_view = _build_health_view(db, c, eff_report_date, as_of_lags, is_historical=core["is_historical"])

    snapshot = build_checkup_snapshot_from_db(db, c, checkup_date=report_date)
    checkup_items = build_plain_checkup_items(
        snapshot,
        val_row=core["val_raw_latest"],
        erp_row=core["erp_raw_latest"],
        nt_row=core["nt_raw_latest"],
        latest_if_rows=core["latest_if_rows"],
        etf_row=core["etf_raw_latest"],
        hk_row=core["hk_raw_latest"],
    )
    audit_history = list_audit_records(db, limit=24)
    if core["is_historical"]:
        audit_history = [r for r in audit_history if r.created_date <= eff_report_date]
    audit_history = audit_history[:12]
    active_audit = next((r for r in audit_history if r.lifecycle_state == "active"), None)
    audit_memo = build_plain_audit_memo(
        snapshot,
        checkup_items,
        is_committed=active_audit is not None,
        created_date=str(active_audit.created_date) if active_audit is not None else eff_report_date.isoformat(),
        horizon_days_max=active_audit.horizon_days_max if active_audit is not None else 180,
    )
    lifecycle_cn = {"active": "生效中", "invalidated": "已更新重评", "expired": "已到期归档"}
    audit_history_rows = [
        {
            "record_id": r.record_id,
            "created_date": str(r.created_date),
            "lifecycle_state": r.lifecycle_state,
            "lifecycle_label": lifecycle_cn.get(r.lifecycle_state, r.lifecycle_state),
            "invalidation_reason": _humanize_audit_reason(r.invalidation_reason),
        }
        for r in audit_history
    ]

    def _file_meta(p: Path) -> dict[str, Any]:
        if not p.exists():
            return {"exists": False, "size_mb": 0.0, "updated_at": None}
        st = p.stat()
        dt_str = datetime.fromtimestamp(st.st_mtime, tz=ZoneInfo(c.timezone)).strftime("%Y-%m-%d %H:%M:%S")
        return {"exists": True, "size_mb": round(st.st_size / (1024 * 1024), 2), "updated_at": dt_str}

    return {
        "report_date": eff_report_date.isoformat(),
        "is_historical": core["is_historical"],
        "generated_at": core["now_sh"].strftime("%Y-%m-%d %H:%M"),
        "health": health_view,
        "audit": {
            "memo": audit_memo,
            "history": audit_history_rows,
        },
        "storage": {
            "primary_db": _file_meta(c.bruce_duckdb_path),
            "serve_db": _file_meta(c.serve_duckdb_path),
            "serving_isolated": c.serve_duckdb_path.exists(),
        },
        "allow_manual_sync": c.web.allow_manual_sync,
    }


_SECTOR_GROUP_LABELS: dict[str, str] = {
    "tech": "科技 / AI / 消费电子",
    "growth": "制造 / 成长 / 医药",
    "fin_cyc": "金融 / 消费 / 周期 / 红利",
}

_SECTOR_STAGE_LABELS: dict[str, str] = {
    "t1_preopen": "08:50 盘前终审（全维完备）",
    "t0_evening": "21:30 晚间清算（含份额/净值）",
    "t0_close": "16:30 盘后初筛（仅量价/龙头）",
}

_SECTOR_COMPLETENESS_LABELS: dict[str, str] = {
    "full_complete": "量价 + 份额 + 净值 + 两融全完备",
    "evening_no_margin": "份额与净值已出，待次日08:50两融终审",
    "partial_pv": "盘后量价初筛，待21:30份额与次日08:50两融",
}

_ALERT_BADGE_MAP: dict[str, str] = {
    "red_blackswan": "badge-high",
    "red_crowd": "badge-high",
    "orange_crowd": "badge-neutral",
    "yellow_vol": "badge-info",
    "yellow_watch": "badge-neutral",
    "pullback_release": "badge-info",
    "low_crowd_uptrend": "badge-ok",
    "green": "badge-na",
}


def get_sector_radar_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    *,
    report_date: date | None = None,
) -> dict[str, Any]:
    """构建「板块拥挤雷达」主视图数据（仅只读查询展示副本，零外部依赖）。"""
    _ = cfg or load_config()
    if not _table_exists(db, "calc_sector_radar_daily"):
        return {
            "has_data": False,
            "report_date": report_date.isoformat() if report_date else None,
            "is_historical": False,
            "stage": "t0_close",
            "stage_label": _SECTOR_STAGE_LABELS["t0_close"],
            "data_completeness": "partial_pv",
            "completeness_label": "尚未生成行业雷达数据",
            "macro_gate": {
                "mode": "nonbull_tight",
                "label": "数据未就绪",
                "badge_class": "badge-na",
                "l1_regime": None,
                "hs300_pe_pct_5y": None,
                "hs300_regime": None,
                "hsi_structure": None,
                "plain_note": "请先运行行业雷达同步与计算任务。",
            },
            "summary_counts": {
                "red_blackswan": 0,
                "red_crowd": 0,
                "orange_crowd": 0,
                "yellow": 0,
                "pullback_release": 0,
                "low_crowd_uptrend": 0,
                "green": 0,
                "total": 0,
            },
            "etfs": [],
            "decliner_top50": [],
            "compliance": COMPLIANCE_NOTICE,
        }

    latest_avail = db.conn.execute("SELECT MAX(trade_date) FROM calc_sector_radar_daily").fetchone()[0]
    if latest_avail is None:
        return get_sector_radar_payload(db, cfg, report_date=None) if report_date else {
            "has_data": False,
            "report_date": None,
            "is_historical": False,
            "stage": "t0_close",
            "stage_label": _SECTOR_STAGE_LABELS["t0_close"],
            "data_completeness": "partial_pv",
            "completeness_label": "尚未生成行业雷达数据",
            "macro_gate": {
                "mode": "nonbull_tight",
                "label": "数据未就绪",
                "badge_class": "badge-na",
                "l1_regime": None,
                "hs300_pe_pct_5y": None,
                "hs300_regime": None,
                "hsi_structure": None,
                "plain_note": "库内暂无行业雷达记录。",
            },
            "summary_counts": {
                "red_blackswan": 0,
                "red_crowd": 0,
                "orange_crowd": 0,
                "yellow": 0,
                "pullback_release": 0,
                "low_crowd_uptrend": 0,
                "green": 0,
                "total": 0,
            },
            "etfs": [],
            "decliner_top50": [],
            "compliance": COMPLIANCE_NOTICE,
        }

    if report_date is not None:
        eff_dt = db.conn.execute(
            "SELECT MAX(trade_date) FROM calc_sector_radar_daily WHERE trade_date <= ?",
            [report_date],
        ).fetchone()[0] or latest_avail
    else:
        eff_dt = latest_avail
    is_historical = bool(report_date is not None and eff_dt < latest_avail)

    df = db.conn.execute(
        """
        SELECT trade_date, thscode, name, sector_group,
               macro_gate_mode, l1_regime, hs300_pe_pct_5y, hs300_regime, hsi_structure,
               close, ret_1d, oc_ret, vol20, vr20, vr20_z,
               top10_wt, top2_wret, top2_oc, top10_fall50_cnt, top10_fall50_wt,
               f1_crowd, f2_leader, f3_exhaust, f5b_l3_pen, score_t0,
               sh_chg_1d, sh_chg_2d, sh_chg_5d, sh_5d_z, prem_pct, prem_chg_1d,
               c_vol, c_sh_in, c_prem_surge, crowd_no_rz_score, f4_redeem,
               top4_rz_z, top4_rz_bal_z, c_rz_bal, f5a_margin, crowd_z, score_preopen,
               stage, data_completeness, alert_level, alert_label, rationale
        FROM calc_sector_radar_daily
        WHERE trade_date = ?
        ORDER BY CASE alert_level
            WHEN 'red_blackswan' THEN 7
            WHEN 'red_crowd' THEN 6
            WHEN 'orange_crowd' THEN 5
            WHEN 'yellow_vol' THEN 4
            WHEN 'yellow_watch' THEN 3
            WHEN 'pullback_release' THEN 2
            WHEN 'low_crowd_uptrend' THEN 1
            ELSE 0 END DESC,
            CASE
                WHEN alert_level = 'pullback_release' THEN -COALESCE(ret_1d, 0.0)
                WHEN alert_level = 'low_crowd_uptrend' THEN COALESCE(top2_wret, 0.0)
                ELSE COALESCE(crowd_z, -99.0)
            END DESC,
            COALESCE(crowd_z, -99.0) DESC,
            crowd_no_rz_score DESC,
            COALESCE(vr20, 0.0) DESC
        """,
        [eff_dt],
    ).fetchdf()

    etfs: list[dict[str, Any]] = []
    counts = {
        "red_blackswan": 0,
        "red_crowd": 0,
        "orange_crowd": 0,
        "yellow": 0,
        "pullback_release": 0,
        "low_crowd_uptrend": 0,
        "green": 0,
        "total": len(df),
    }
    for _, r in df.iterrows():
        lvl = str(r["alert_level"])
        if lvl == "red_blackswan":
            counts["red_blackswan"] += 1
        elif lvl == "red_crowd":
            counts["red_crowd"] += 1
        elif lvl == "orange_crowd":
            counts["orange_crowd"] += 1
        elif lvl in ("yellow_vol", "yellow_watch"):
            counts["yellow"] += 1
        elif lvl == "pullback_release":
            counts["pullback_release"] += 1
        elif lvl == "low_crowd_uptrend":
            counts["low_crowd_uptrend"] += 1
        else:
            counts["green"] += 1

        grp = str(r["sector_group"])
        etfs.append(
            {
                "thscode": str(r["thscode"]),
                "name": str(r["name"]),
                "sector_group": grp,
                "sector_group_label": _SECTOR_GROUP_LABELS.get(grp, grp),
                "close": _clean_float(r["close"], 4),
                "ret_1d": _clean_float(r["ret_1d"], 2),
                "oc_ret": _clean_float(r["oc_ret"], 2),
                "vol20": _clean_float(r["vol20"], 2),
                "vr20": _clean_float(r["vr20"], 2),
                "vr20_z": _clean_float(r["vr20_z"], 2),
                "top10_wt": _clean_float(r["top10_wt"], 1),
                "top2_wret": _clean_float(r["top2_wret"], 2),
                "top2_oc": _clean_float(r["top2_oc"], 2),
                "top10_fall50_cnt": _clean_int(r["top10_fall50_cnt"]),
                "top10_fall50_wt": _clean_float(
                    float(r["top10_fall50_wt"]) * 100.0 if pd.notna(r["top10_fall50_wt"]) else None, 1
                ),
                "f1_crowd": bool(r["f1_crowd"]),
                "f2_leader": bool(r["f2_leader"]),
                "f3_exhaust": bool(r["f3_exhaust"]),
                "f5b_l3_pen": bool(r["f5b_l3_pen"]),
                "score_t0": int(r["score_t0"]),
                "sh_chg_1d": _clean_float(r["sh_chg_1d"], 2),
                "sh_chg_2d": _clean_float(r["sh_chg_2d"], 2),
                "sh_chg_5d": _clean_float(r["sh_chg_5d"], 2),
                "sh_5d_z": _clean_float(r["sh_5d_z"], 2),
                "prem_pct": _clean_float(r["prem_pct"], 2),
                "prem_chg_1d": _clean_float(r["prem_chg_1d"], 2),
                "c_vol": bool(r["c_vol"]),
                "c_sh_in": bool(r["c_sh_in"]),
                "c_prem_surge": bool(r["c_prem_surge"]),
                "crowd_no_rz_score": int(r["crowd_no_rz_score"]),
                "f4_redeem": bool(r["f4_redeem"]),
                "top4_rz_z": _clean_float(r["top4_rz_z"], 2),
                "top4_rz_bal_z": _clean_float(r["top4_rz_bal_z"], 2),
                "c_rz_bal": bool(r["c_rz_bal"]),
                "f5a_margin": bool(r["f5a_margin"]),
                "crowd_z": _clean_float(r["crowd_z"], 2),
                "score_preopen": int(r["score_preopen"]),
                "stage": str(r["stage"]),
                "data_completeness": str(r["data_completeness"]),
                "alert_level": lvl,
                "alert_label": str(r["alert_label"]),
                "alert_badge_class": _ALERT_BADGE_MAP.get(lvl, "badge-na"),
                "rationale": str(r["rationale"]),
            }
        )

    # 汇总当日阶段、完备度与宏观门控
    first = df.iloc[0] if not df.empty else None
    comps = [e["data_completeness"] for e in etfs]
    if comps and all(c == "full_complete" for c in comps):
        eff_comp = "full_complete"
        eff_stage = "t1_preopen"
    elif any(c == "full_complete" for c in comps):
        eff_comp = "full_complete"
        eff_stage = "t1_preopen"
    elif any(c == "evening_no_margin" for c in comps):
        eff_comp = "evening_no_margin"
        eff_stage = "t0_evening"
    else:
        eff_comp = "partial_pv"
        eff_stage = "t0_close"

    gate_mode = str(first["macro_gate_mode"]) if first is not None else "nonbull_tight"
    l1_reg = str(first["l1_regime"]) if (first is not None and pd.notna(first["l1_regime"])) else None
    pe5y = _clean_float(first["hs300_pe_pct_5y"] * 100.0 if (first is not None and pd.notna(first["hs300_pe_pct_5y"])) else None, 1)
    hs_reg = str(first["hs300_regime"]) if (first is not None and pd.notna(first["hs300_regime"])) else None
    hsi_st = str(first["hsi_structure"]) if (first is not None and pd.notna(first["hsi_structure"])) else None

    hs_reg_cn = {"bull_trend": "沪深300上升趋势", "weak_bear": "沪深300偏弱下行", "chop_range": "沪深300震荡区间"}.get(hs_reg or "", "沪深300震荡")
    hsi_cn = {"uptrend": "恒指上升", "breakout": "恒指突破", "sideways": "恒指震荡", "downtrend": "恒指走弱", "breakdown": "恒指破位"}.get(hsi_st or "", "恒指待确认")

    if gate_mode == "bull_resonance":
        gate_label = "共振牛市门控（降级高波提示）"
        gate_badge = "badge-info"
        gate_note = f"{hs_reg_cn} + {hsi_cn}（资金面：{l1_reg or '—'}，估值5Y分位 {f'{pe5y:.1f}%' if pe5y is not None else '—'}），高拥挤偏向剧烈震荡而非单边见顶。"
    else:
        gate_label = "非牛市 / 震荡紧平衡门控（高危单边风控）"
        gate_badge = "badge-high"
        gate_note = f"{hs_reg_cn} + {hsi_cn}（资金面：{l1_reg or '—'}，估值5Y分位 {f'{pe5y:.1f}%' if pe5y is not None else '—'}），拥挤超阈值后回撤风险显著抬升。"

    # 全 A 跌股 Top50 穿透表
    decliners: list[dict[str, Any]] = []
    if _table_exists(db, "calc_l3_decliner_top50_daily"):
        d_rows = db.conn.execute(
            """
            SELECT rank, thscode, stock_name, ret_1d, oc_ret, amount_yi, hit_etf_codes_json
            FROM calc_l3_decliner_top50_daily
            WHERE trade_date = ?
            ORDER BY rank ASC
            LIMIT 50
            """,
            [eff_dt],
        ).fetchall()
        for r in d_rows:
            try:
                hits = json.loads(r[6]) if r[6] else []
            except ValueError:
                hits = []
            decliners.append(
                {
                    "rank": int(r[0]),
                    "thscode": str(r[1]),
                    "stock_name": str(r[2] or r[1]),
                    "ret_1d": _clean_float(r[3], 2),
                    "oc_ret": _clean_float(r[4], 2),
                    "amount_yi": _clean_float(r[5], 2),
                    "hit_etfs": hits,
                }
            )

    return {
        "has_data": not df.empty,
        "report_date": eff_dt.isoformat(),
        "is_historical": is_historical,
        "stage": eff_stage,
        "stage_label": _SECTOR_STAGE_LABELS.get(eff_stage, eff_stage),
        "data_completeness": eff_comp,
        "completeness_label": _SECTOR_COMPLETENESS_LABELS.get(eff_comp, eff_comp),
        "macro_gate": {
            "mode": gate_mode,
            "label": gate_label,
            "badge_class": gate_badge,
            "l1_regime": l1_reg,
            "hs300_pe_pct_5y": pe5y,
            "hs300_regime": hs_reg,
            "hsi_structure": hsi_st,
            "plain_note": gate_note,
        },
        "summary_counts": counts,
        "etfs": etfs,
        "decliner_top50": decliners,
        "compliance": COMPLIANCE_NOTICE,
    }


def get_sector_radar_detail_payload(
    db: BruceDB,
    cfg: AppConfig | None = None,
    thscode: str = "",
    *,
    report_date: date | None = None,
    days: int = 60,
) -> dict[str, Any]:
    """返回单只行业 ETF 近 N 个交易日的拥挤度时序与当日零前视前十重仓明细。"""
    _ = cfg or load_config()
    code = thscode.strip().upper()
    if not code or not _table_exists(db, "calc_sector_radar_daily"):
        return {"found": False, "thscode": code}

    if report_date is not None:
        eff_dt = db.conn.execute(
            "SELECT MAX(trade_date) FROM calc_sector_radar_daily WHERE thscode = ? AND trade_date <= ?",
            [code, report_date],
        ).fetchone()[0]
    else:
        eff_dt = db.conn.execute(
            "SELECT MAX(trade_date) FROM calc_sector_radar_daily WHERE thscode = ?",
            [code],
        ).fetchone()[0]

    if eff_dt is None:
        return {"found": False, "thscode": code}

    hist = db.conn.execute(
        """
        SELECT trade_date, name, sector_group, close, ret_1d, vr20, sh_chg_1d, sh_chg_5d,
               top4_rz_bal_z, crowd_z, crowd_no_rz_score, score_t0, score_preopen,
               alert_level, alert_label, rationale, top_holdings_json
        FROM calc_sector_radar_daily
        WHERE thscode = ? AND trade_date <= ?
        ORDER BY trade_date DESC
        LIMIT ?
        """,
        [code, eff_dt, max(10, min(int(days), 360))],
    ).fetchdf()
    if hist.empty:
        return {"found": False, "thscode": code}

    hist = hist.sort_values("trade_date").reset_index(drop=True)
    latest = hist.iloc[-1]
    holdings: list[dict[str, Any]] = []
    raw_hj = latest.get("top_holdings_json")
    if raw_hj and pd.notna(raw_hj):
        try:
            holdings = json.loads(str(raw_hj))
        except ValueError:
            holdings = []

    return {
        "found": True,
        "thscode": code,
        "name": str(latest["name"]),
        "sector_group": str(latest["sector_group"]),
        "sector_group_label": _SECTOR_GROUP_LABELS.get(str(latest["sector_group"]), str(latest["sector_group"])),
        "report_date": _fmt_date(latest["trade_date"]),
        "alert_level": str(latest["alert_level"]),
        "alert_label": str(latest["alert_label"]),
        "rationale": str(latest["rationale"]),
        "history": {
            "dates": [_fmt_date(v) for v in hist["trade_date"]],
            "close": [_clean_float(v, 4) for v in hist["close"]],
            "ret_1d": [_clean_float(v, 2) for v in hist["ret_1d"]],
            "vr20": [_clean_float(v, 2) for v in hist["vr20"]],
            "sh_chg_5d": [_clean_float(v, 2) for v in hist["sh_chg_5d"]],
            "top4_rz_bal_z": [_clean_float(v, 2) for v in hist["top4_rz_bal_z"]],
            "crowd_z": [_clean_float(v, 2) for v in hist["crowd_z"]],
            "crowd_no_rz_score": [int(v) for v in hist["crowd_no_rz_score"]],
            "alert_level": [str(v) for v in hist["alert_level"]],
            "alert_label": [str(v) for v in hist["alert_label"]],
        },
        "holdings": holdings,
    }
