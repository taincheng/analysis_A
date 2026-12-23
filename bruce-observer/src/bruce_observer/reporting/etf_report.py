"""19 只宽基 ETF 资金流向固定报表引擎（Web 展示 + Markdown / CSV 固定归档导出）。

工程与方法论纪律：
1. 严格区分「份额变动率（%）」与「估算资金净流入（亿元）」两种视角，防止小体量 ETF 增速掩盖真金白银去向；
2. 滞后全池最新截面日超过 7 个自然日的停更标的自动隔离，不混入当期汇总与排名，并在报表尾透明提示；
3. 所有历史查询严格截断在 `trade_date <= report_date`（零未来函数），单日非拆分异动（如联接基金转换）按既有清洗规则剔除；
4. 严禁输出买卖指令、目标点位、主观打分或敏感配置字段（状态描述 ≠ 择时指令）。
"""

from __future__ import annotations

import csv
import io
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB
from bruce_observer.reporting.cockpit_analytics import ETF_FAMILY_META

STALE_CALENDAR_DAYS = 7
SINGLE_DAY_SPIKE_PCT = 20.0

VALID_ETF_REPORT_SORTS: tuple[str, ...] = (
    "flow_5d",
    "flow_1d",
    "flow_20d",
    "rate_5d",
    "rate_20d",
    "aum",
)

SORT_LABELS: dict[str, str] = {
    "flow_5d": "近 5 日估算净流入（亿元）",
    "flow_1d": "近 1 日估算净流入（亿元）",
    "flow_20d": "近 20 日估算净流入（亿元）",
    "rate_5d": "近 5 日份额变动率（%）",
    "rate_20d": "近 20 日份额变动率（%）",
    "aum": "最新估算规模（亿元）",
}

_FAMILY_LABEL_MAP: dict[str, str] = dict(ETF_FAMILY_META)
_FAMILY_ORDER: dict[str, int] = {k: idx for idx, (k, _) in enumerate(ETF_FAMILY_META)}


def _table_exists(db: BruceDB, table_name: str) -> bool:
    row = db.conn.execute(
        """
        SELECT COUNT(*) FROM information_schema.tables
        WHERE table_catalog = current_database()
          AND table_schema = 'main'
          AND table_name = ?
        """,
        [table_name],
    ).fetchone()
    return bool(row and int(row[0]) > 0)


def _round_opt(val: float | None, digits: int = 2) -> float | None:
    if val is None:
        return None
    r = round(float(val), digits)
    return 0.0 if r == 0.0 else r


def _fmt_signed(val: float | None, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.{digits}f}{suffix}"


def _fmt_num(val: float | None, digits: int = 1, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:,.{digits}f}{suffix}"


def _format_anomaly_note(dt: date, reason: str, raw_delta_yi: float | None = None) -> str:
    d_short = dt.strftime("%m-%d")
    if reason.startswith("split_event"):
        return f"{d_short} 份额拆分调整"
    if "feeder_conversion" in reason:
        extra = f"({raw_delta_yi:+.1f}亿份)" if raw_delta_yi is not None else ""
        return f"{d_short} 联接转换跳变已剔除{extra}"
    if "jump" in reason:
        return f"{d_short} 异常跳变已剔除"
    return f"{d_short} 异常已清洗({reason})"


def normalize_sort_key(sort_by: str | None) -> str:
    key = (sort_by or "flow_5d").strip().lower()
    return key if key in VALID_ETF_REPORT_SORTS else "flow_5d"


def _sort_value(row: dict[str, Any], sort_key: str) -> tuple[int, float]:
    """返回排序元组：有效值优先，空值垫底。"""
    if sort_key == "flow_5d":
        v = row.get("flow_5d_yi")
        if v is None:
            v = row.get("rate_5d_pct")
    elif sort_key == "flow_1d":
        v = row.get("flow_1d_yi")
        if v is None:
            v = row.get("rate_1d_pct")
    elif sort_key == "flow_20d":
        v = row.get("flow_20d_yi")
        if v is None:
            v = row.get("rate_20d_pct")
    elif sort_key == "rate_5d":
        v = row.get("rate_5d_pct")
    elif sort_key == "rate_20d":
        v = row.get("rate_20d_pct")
    elif sort_key == "aum":
        v = row.get("aum_yi")
        if v is None:
            v = row.get("shares_yi")
    else:
        v = row.get("flow_5d_yi")
    if v is None:
        return (0, -1e18)
    return (1, float(v))


def sort_etf_report_members(
    members: list[dict[str, Any]],
    sort_by: str = "flow_5d",
) -> list[dict[str, Any]]:
    """按指定口径对 19 只 ETF 排序（有效标的在前并赋排名，停更标的自动置底且 rank=None）。"""
    sk = normalize_sort_key(sort_by)
    fresh = [dict(m) for m in members if not m.get("is_stale")]
    stale = [dict(m) for m in members if m.get("is_stale")]

    fresh.sort(key=lambda r: (_sort_value(r, sk), r.get("thscode", "")), reverse=True)
    stale.sort(key=lambda r: r.get("thscode", ""))

    ranked: list[dict[str, Any]] = []
    for idx, item in enumerate(fresh, 1):
        item["rank"] = idx
        ranked.append(item)
    for item in stale:
        item["rank"] = None
        ranked.append(item)
    return ranked


def _build_objective_highlights(
    fresh_members: list[dict[str, Any]],
    stale_members: list[dict[str, Any]],
    families_summary: list[dict[str, Any]],
    totals: dict[str, Any],
) -> list[str]:
    """基于客观数字生成 3–4 条精炼观察要点（严禁买卖建议与预测）。"""
    notes: list[str] = []
    has_rmb = totals.get("flow_5d_yi") is not None and any(m.get("flow_5d_yi") is not None for m in fresh_members)

    if has_rmb:
        by_flow5 = sorted(
            [m for m in fresh_members if m.get("flow_5d_yi") is not None],
            key=lambda x: float(x["flow_5d_yi"]),
            reverse=True,
        )
        by_rate5 = sorted(
            [m for m in fresh_members if m.get("rate_5d_pct") is not None],
            key=lambda x: float(x["rate_5d_pct"]),
            reverse=True,
        )
        if len(by_flow5) >= 2:
            m1, m2 = by_flow5[0], by_flow5[1]
            f1 = float(m1["flow_5d_yi"])
            f2 = float(m2["flow_5d_yi"])
            tot5 = float(totals["flow_5d_yi"] or 0.0)
            share_txt = ""
            if tot5 > 0 and (f1 + f2) > 0:
                pct = min(100.0, (f1 + f2) / tot5 * 100.0)
                share_txt = f"，两只合计占全池近 5 日净流入约 {pct:.0f}%"
            rate_diff = ""
            if by_rate5 and by_rate5[0]["thscode"] not in (m1["thscode"], m2["thscode"]):
                r1 = by_rate5[0]
                rate_diff = (
                    f"；份额增速首位为 {r1['name']}（{_fmt_signed(r1['rate_5d_pct'], 1, '%')}，"
                    f"金额 {_fmt_signed(r1['flow_5d_yi'], 2, '亿')}），体量差异下需结合金额与增速双视角观察"
                )
            notes.append(
                f"近 5 日真金白银净流入居前为 {m1['name']}（{_fmt_signed(f1, 2, '亿')}）与 "
                f"{m2['name']}（{_fmt_signed(f2, 2, '亿')}）{share_txt}{rate_diff}。"
            )

        # 板块全线净流出 / 板块内部分化提示
        neg_fams = [
            f for f in families_summary
            if f.get("flow_5d_yi") is not None
            and float(f["flow_5d_yi"]) < 0
            and (f.get("flow_20d_yi") is None or float(f["flow_20d_yi"]) < 0)
        ]
        if neg_fams:
            desc = "、".join(
                f"{f['label']}（5日 {_fmt_signed(f['flow_5d_yi'], 2, '亿')} / 20日 {_fmt_signed(f['flow_20d_yi'], 2, '亿')}）"
                for f in neg_fams[:2]
            )
            notes.append(f"板块对比中，{desc} 在近 5 日与近 20 日均呈净流出状态。")

        # 资金集中度（近 1 日）
        by_flow1 = sorted(
            [m for m in fresh_members if m.get("flow_1d_yi") is not None],
            key=lambda x: float(x["flow_1d_yi"]),
            reverse=True,
        )
        if by_flow1 and by_flow1[-1]["flow_1d_yi"] is not None:
            top1 = by_flow1[0]
            bot1 = by_flow1[-1]
            if abs(float(top1["flow_1d_yi"])) >= 5.0 or abs(float(bot1["flow_1d_yi"])) >= 5.0:
                notes.append(
                    f"最近 1 日（{totals.get('as_of_date') or '最新'}）单只流入最多为 {top1['name']}（{_fmt_signed(top1['flow_1d_yi'], 2, '亿')}），"
                    f"流出最多为 {bot1['name']}（{_fmt_signed(bot1['flow_1d_yi'], 2, '亿')}）。"
                )
    elif fresh_members:
        by_rate5 = sorted(
            [m for m in fresh_members if m.get("rate_5d_pct") is not None],
            key=lambda x: float(x["rate_5d_pct"]),
            reverse=True,
        )
        if len(by_rate5) >= 2:
            notes.append(
                f"当前库内尚未同步全部 ETF 日线收盘价，暂按清洗后份额变动率排序：居前为 "
                f"{by_rate5[0]['name']}（{_fmt_signed(by_rate5[0]['rate_5d_pct'], 2, '%')}）与 "
                f"{by_rate5[1]['name']}（{_fmt_signed(by_rate5[1]['rate_5d_pct'], 2, '%')}）。"
            )

    # 单日异动 / 停更提醒
    spikes = [m for m in fresh_members if m.get("single_day_spike")]
    if spikes:
        sp_txt = "、".join(
            f"{m['name']}（1日 {_fmt_signed(m['rate_1d_pct'], 1, '%')}）" for m in spikes[:3]
        )
        notes.append(f"单日大幅申赎观察：{sp_txt} 达 ±{SINGLE_DAY_SPIKE_PCT:.0f}% 以上，可留意后续份额留存情况以区分持续配置与单次大额申赎。")

    if stale_members:
        st_txt = "、".join(f"{m['name']}（停留在 {m['as_of_date']}）" for m in stale_members)
        notes.append(f"数据滞后隔离：{st_txt} 滞后当前截面超 {STALE_CALENDAR_DAYS} 天，已自动排除出当期汇总与排序。")

    return notes


def compute_etf_flow_report(
    db: BruceDB,
    *,
    report_date: date | None = None,
    sort_by: str = "flow_5d",
) -> dict[str, Any]:
    """计算 19 只宽基 ETF 逐只资金流向明细、7 大板块金额汇总及全池合计。"""
    sk = normalize_sort_key(sort_by)
    empty_payload: dict[str, Any] = {
        "as_of_date": None,
        "report_date": report_date.isoformat() if report_date else None,
        "sort_by": sk,
        "sort_label": SORT_LABELS[sk],
        "has_price_data": False,
        "windows": {"d1": None, "d5": None, "d20": None},
        "totals": {
            "pool_size": 0,
            "fresh_count": 0,
            "stale_count": 0,
            "price_coverage_count": 0,
            "total_aum_yi": None,
            "flow_1d_yi": None,
            "flow_5d_yi": None,
            "flow_20d_yi": None,
            "inflow_count_1d": 0,
            "outflow_count_1d": 0,
            "inflow_count_5d": 0,
            "outflow_count_5d": 0,
            "inflow_count_20d": 0,
            "outflow_count_20d": 0,
            "as_of_date": None,
        },
        "families": [],
        "members": [],
        "highlights": [],
        "sources": {
            "shares": "上交所 / 深交所公开份额（raw_etf_shares_daily）",
            "prices": "同花顺金融数据 API（raw_etf_prices_daily 前复权日线）",
        },
    }
    if not (_table_exists(db, "ref_etf_pool") and _table_exists(db, "raw_etf_shares_daily")):
        return empty_payload

    pool_rows = db.conn.execute(
        """
        SELECT thscode, name, index_family, weight
        FROM ref_etf_pool
        WHERE is_active = TRUE
        ORDER BY thscode ASC
        """
    ).fetchall()
    if not pool_rows:
        return empty_payload

    total_w = sum(max(float(r[3] or 0.0), 0.0) for r in pool_rows) or 1.0
    pool_meta = {
        str(r[0]): {
            "thscode": str(r[0]),
            "name": str(r[1]),
            "family": str(r[2]),
            "family_label": _FAMILY_LABEL_MAP.get(str(r[2]), str(r[2])),
            "weight": float(r[3] or 0.0),
            "weight_pct": round(float(r[3] or 0.0) / total_w * 100.0, 1),
        }
        for r in pool_rows
    }

    # 读取每只 ETF 库内最新的拆分因子，仅用于将 adjusted_shares 对齐到同花顺前复权价格同一份额尺度
    latest_fac_map: dict[str, float] = {}
    for code, fac in db.conn.execute(
        """
        SELECT thscode, ARG_MAX(COALESCE(split_adj_factor, 1.0), trade_date)
        FROM raw_etf_shares_daily
        WHERE thscode IN (SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE)
        GROUP BY thscode
        """
    ).fetchall():
        fval = float(fac) if fac is not None and float(fac) > 0 else 1.0
        latest_fac_map[str(code)] = fval

    # 读取份额历史（严格 <= report_date）
    sql_sh = """
        SELECT thscode, trade_date, raw_shares,
               COALESCE(split_adj_factor, 1.0) AS split_adj_factor,
               COALESCE(adjusted_shares, raw_shares) AS eff_shares,
               nav,
               COALESCE(is_anomaly_flagged, FALSE) AS is_anom,
               COALESCE(anomaly_reason, '') AS anom_reason
        FROM raw_etf_shares_daily
        WHERE COALESCE(adjusted_shares, raw_shares) IS NOT NULL
          AND COALESCE(adjusted_shares, raw_shares) > 0
          AND thscode IN (SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE)
    """
    params_sh: list[Any] = []
    if report_date is not None:
        sql_sh += " AND trade_date <= ?"
        params_sh.append(report_date)
    sql_sh += " ORDER BY thscode ASC, trade_date ASC"

    sh_rows = db.conn.execute(sql_sh, params_sh).fetchall()
    if not sh_rows:
        return empty_payload

    by_code: dict[str, list[tuple[date, float, float, float, float | None, bool, str]]] = {}
    for code, td, raw_sh, fac, eff_sh, nav, is_anom, reason in sh_rows:
        s_code = str(code)
        if s_code in pool_meta:
            by_code.setdefault(s_code, []).append(
                (
                    td,
                    float(raw_sh),
                    float(fac) if fac and float(fac) > 0 else 1.0,
                    float(eff_sh),
                    float(nav) if nav is not None and float(nav) > 0 else None,
                    bool(is_anom),
                    str(reason or ""),
                )
            )

    # 读取前复权收盘价历史（严格 <= report_date；若迁移未跑则优雅回退至 nav）
    px_by_code: dict[str, list[tuple[date, float]]] = {}
    px_exact: dict[tuple[str, date], float] = {}
    has_price_table = _table_exists(db, "raw_etf_prices_daily")
    if has_price_table:
        sql_px = """
            SELECT thscode, trade_date, close
            FROM raw_etf_prices_daily
            WHERE close IS NOT NULL AND close > 0
              AND thscode IN (SELECT thscode FROM ref_etf_pool WHERE is_active = TRUE)
        """
        params_px: list[Any] = []
        if report_date is not None:
            sql_px += " AND trade_date <= ?"
            params_px.append(report_date)
        sql_px += " ORDER BY thscode ASC, trade_date ASC"
        for code, td, close_v in db.conn.execute(sql_px, params_px).fetchall():
            sc = str(code)
            cv = float(close_v)
            px_exact[(sc, td)] = cv
            px_by_code.setdefault(sc, []).append((td, cv))

    def _lookup_forward_price(code: str, target_dt: date) -> float | None:
        exact = px_exact.get((code, target_dt))
        if exact is not None:
            return exact
        series = px_by_code.get(code)
        if not series:
            return None
        # 允许向前最多 7 个自然日沿用最近有效收盘价（防节假日/停牌微小错位，绝不看未来）
        best_dt: date | None = None
        best_px: float | None = None
        for d, p in series:
            if d <= target_dt:
                best_dt = d
                best_px = p
            else:
                break
        if best_dt is not None and (target_dt - best_dt).days <= 7:
            return best_px
        return None

    latest_dates = [s[-1][0] for s in by_code.values() if s]
    ref_max_date = max(latest_dates) if latest_dates else None
    if ref_max_date is None:
        return empty_payload

    members: list[dict[str, Any]] = []
    window_spans: dict[str, tuple[date, date] | None] = {"d1": None, "d5": None, "d20": None}

    for code, meta in pool_meta.items():
        series = by_code.get(code, [])
        if not series:
            members.append(
                {
                    **meta,
                    "rank": None,
                    "as_of_date": None,
                    "is_stale": True,
                    "stale_days": None,
                    "latest_price": None,
                    "price_source": "none",
                    "shares_yi": None,
                    "aum_yi": None,
                    "flow_1d_yi": None,
                    "shares_1d_yi": None,
                    "rate_1d_pct": None,
                    "flow_5d_yi": None,
                    "shares_5d_yi": None,
                    "rate_5d_pct": None,
                    "flow_20d_yi": None,
                    "shares_20d_yi": None,
                    "rate_20d_pct": None,
                    "single_day_spike": False,
                    "notes": ["暂无份额数据"],
                }
            )
            continue

        tail = series[-35:]
        latest_dt, latest_raw, latest_fac_at_dt, latest_eff, latest_nav, _, _ = tail[-1]
        stale_days = (ref_max_date - latest_dt).days
        is_stale = stale_days > STALE_CALENDAR_DAYS
        price_norm_fac = latest_fac_map.get(code, latest_fac_at_dt) or 1.0

        daily_steps: list[dict[str, Any]] = []
        for idx in range(1, len(tail)):
            _, p_raw, _, p_eff, _, _, _ = tail[idx - 1]
            c_dt, c_raw, c_fac, c_eff, c_nav, is_anom, reason = tail[idx]
            if p_eff <= 0:
                continue

            fwd_px = _lookup_forward_price(code, c_dt)
            use_px: float | None
            use_fac_for_rmb: float
            if fwd_px is not None:
                use_px = fwd_px
                use_fac_for_rmb = price_norm_fac
            elif c_nav is not None:
                use_px = c_nav
                use_fac_for_rmb = c_fac
            else:
                use_px = None
                use_fac_for_rmb = c_fac

            raw_delta_yi = (c_raw - p_raw) / 1e8
            if is_anom and not reason.startswith("split_event"):
                rate = 0.0
                d_sh_curr = 0.0
                d_rmb = 0.0 if use_px is not None else None
            else:
                rate = c_eff / p_eff - 1.0
                # 展示用份额变动统一折算到最新截面份额口径（latest_fac_at_dt）
                d_sh_curr = (c_eff - p_eff) / (latest_fac_at_dt or 1.0)
                if use_px is not None:
                    d_sh_for_rmb = (c_eff - p_eff) / (use_fac_for_rmb or 1.0)
                    d_rmb = d_sh_for_rmb * use_px
                else:
                    d_rmb = None

            daily_steps.append(
                {
                    "date": c_dt,
                    "rate": rate,
                    "d_sh_curr": d_sh_curr,
                    "d_rmb": d_rmb,
                    "is_anom": is_anom,
                    "reason": reason,
                    "raw_delta_yi": raw_delta_yi,
                }
            )

        def _agg_window(n: int, min_req: int) -> tuple[float | None, float | None, float | None, tuple[date, date] | None]:
            if len(daily_steps) < min_req:
                return None, None, None, None
            sl = daily_steps[-n:]
            r_sum = sum(x["rate"] for x in sl) * 100.0
            sh_sum = sum(x["d_sh_curr"] for x in sl) / 1e8
            rmbs = [x["d_rmb"] for x in sl]
            rmb_sum = (sum(rmbs) / 1e8) if rmbs and all(v is not None for v in rmbs) else None
            return r_sum, sh_sum, rmb_sum, (sl[0]["date"], sl[-1]["date"])

        r1, sh1, rmb1, sp1 = _agg_window(1, 1)
        r5, sh5, rmb5, sp5 = _agg_window(5, 1)
        r20, sh20, rmb20, sp20 = _agg_window(20, 10)

        if not is_stale:
            if sp1 and window_spans["d1"] is None:
                window_spans["d1"] = sp1
            if sp5 and window_spans["d5"] is None:
                window_spans["d5"] = sp5
            if sp20 and window_spans["d20"] is None:
                window_spans["d20"] = sp20

        # 最新价格与估算规模
        fwd_latest = _lookup_forward_price(code, latest_dt)
        if fwd_latest is not None:
            latest_px = fwd_latest
            price_source = "close"
            aum_yi = (latest_eff / price_norm_fac) * fwd_latest / 1e8
        elif latest_nav is not None:
            latest_px = latest_nav
            price_source = "nav"
            aum_yi = latest_raw * latest_nav / 1e8
        else:
            latest_px = None
            price_source = "none"
            aum_yi = None

        notes: list[str] = []
        if is_stale:
            notes.append(f"份额停留在 {latest_dt.isoformat()}（滞后 {stale_days} 天），不计入当期汇总")
        for x in daily_steps[-20:]:
            if x["is_anom"]:
                notes.append(_format_anomaly_note(x["date"], x["reason"], x["raw_delta_yi"]))
        single_day_spike = bool((not is_stale) and r1 is not None and abs(r1) >= SINGLE_DAY_SPIKE_PCT)
        if single_day_spike:
            notes.append(f"{latest_dt.strftime('%m-%d')} 单日份额大幅变动 {_fmt_signed(r1, 1, '%')}")

        members.append(
            {
                **meta,
                "rank": None,
                "as_of_date": latest_dt.isoformat(),
                "is_stale": is_stale,
                "stale_days": stale_days,
                "latest_price": _round_opt(latest_px, 4),
                "price_source": price_source,
                "shares_yi": _round_opt(latest_raw / 1e8, 2),
                "aum_yi": _round_opt(aum_yi, 1),
                "flow_1d_yi": _round_opt(rmb1, 2),
                "shares_1d_yi": _round_opt(sh1, 2),
                "rate_1d_pct": _round_opt(r1, 2),
                "flow_5d_yi": _round_opt(rmb5, 2),
                "shares_5d_yi": _round_opt(sh5, 2),
                "rate_5d_pct": _round_opt(r5, 2),
                "flow_20d_yi": _round_opt(rmb20, 2),
                "shares_20d_yi": _round_opt(sh20, 2),
                "rate_20d_pct": _round_opt(r20, 2),
                "single_day_spike": single_day_spike,
                "notes": notes,
            }
        )

    ranked_members = sort_etf_report_members(members, sort_by=sk)
    fresh_members = [m for m in ranked_members if not m["is_stale"]]
    stale_members = [m for m in ranked_members if m["is_stale"]]

    def _sum_opt(items: list[dict[str, Any]], field: str, digits: int = 2) -> float | None:
        vals = [m[field] for m in items if m.get(field) is not None]
        if not vals:
            return None
        return round(sum(float(v) for v in vals), digits)

    def _weighted_rate(items: list[dict[str, Any]], field: str) -> float | None:
        pairs = [(float(m["weight"]), float(m[field])) for m in items if m.get(field) is not None and float(m["weight"]) > 0]
        if not pairs:
            return None
        w_sum = sum(w for w, _ in pairs)
        return round(sum(w * r for w, r in pairs) / w_sum, 2) if w_sum > 0 else None

    # 7 大宽基板块汇总（仅统计当期有效 ETF）
    fam_groups: dict[str, list[dict[str, Any]]] = {}
    for m in fresh_members:
        fam_groups.setdefault(m["family"], []).append(m)

    families_summary: list[dict[str, Any]] = []
    for fam_key, fam_label in ETF_FAMILY_META:
        grp = fam_groups.get(fam_key, [])
        if not grp:
            continue
        families_summary.append(
            {
                "family": fam_key,
                "label": fam_label,
                "etf_count": len(grp),
                "aum_yi": _sum_opt(grp, "aum_yi", 1),
                "flow_1d_yi": _sum_opt(grp, "flow_1d_yi", 2),
                "flow_5d_yi": _sum_opt(grp, "flow_5d_yi", 2),
                "flow_20d_yi": _sum_opt(grp, "flow_20d_yi", 2),
                "rate_5d_pct": _weighted_rate(grp, "rate_5d_pct"),
                "rate_20d_pct": _weighted_rate(grp, "rate_20d_pct"),
            }
        )
    families_summary.sort(
        key=lambda f: (
            1 if f["flow_5d_yi"] is not None else 0,
            float(f["flow_5d_yi"]) if f["flow_5d_yi"] is not None else float(f["rate_5d_pct"] or -1e9),
            -_FAMILY_ORDER.get(f["family"], 99),
        ),
        reverse=True,
    )

    def _dir_counts(flow_field: str, rate_field: str) -> tuple[int, int]:
        pos = 0
        neg = 0
        for m in fresh_members:
            v = m.get(flow_field)
            if v is None:
                v = m.get(rate_field)
            if v is None:
                continue
            if float(v) > 0:
                pos += 1
            elif float(v) < 0:
                neg += 1
        return pos, neg

    in1, out1 = _dir_counts("flow_1d_yi", "rate_1d_pct")
    in5, out5 = _dir_counts("flow_5d_yi", "rate_5d_pct")
    in20, out20 = _dir_counts("flow_20d_yi", "rate_20d_pct")
    price_cov = sum(1 for m in fresh_members if m.get("price_source") in ("close", "nav"))

    totals = {
        "as_of_date": ref_max_date.isoformat(),
        "pool_size": len(pool_meta),
        "fresh_count": len(fresh_members),
        "stale_count": len(stale_members),
        "price_coverage_count": price_cov,
        "total_aum_yi": _sum_opt(fresh_members, "aum_yi", 1),
        "flow_1d_yi": _sum_opt(fresh_members, "flow_1d_yi", 2),
        "flow_5d_yi": _sum_opt(fresh_members, "flow_5d_yi", 2),
        "flow_20d_yi": _sum_opt(fresh_members, "flow_20d_yi", 2),
        "inflow_count_1d": in1,
        "outflow_count_1d": out1,
        "inflow_count_5d": in5,
        "outflow_count_5d": out5,
        "inflow_count_20d": in20,
        "outflow_count_20d": out20,
    }

    def _fmt_span(sp: tuple[date, date] | None) -> str | None:
        if sp is None:
            return None
        if sp[0] == sp[1]:
            return sp[0].isoformat()
        return f"{sp[0].isoformat()} ~ {sp[1].isoformat()}"

    highlights = _build_objective_highlights(fresh_members, stale_members, families_summary, totals)

    return {
        "as_of_date": ref_max_date.isoformat(),
        "report_date": (report_date or ref_max_date).isoformat(),
        "sort_by": sk,
        "sort_label": SORT_LABELS[sk],
        "has_price_data": price_cov > 0 and totals["flow_5d_yi"] is not None,
        "windows": {
            "d1": _fmt_span(window_spans["d1"]),
            "d5": _fmt_span(window_spans["d5"]),
            "d20": _fmt_span(window_spans["d20"]),
        },
        "totals": totals,
        "families": families_summary,
        "members": ranked_members,
        "highlights": highlights,
        "sources": {
            "shares": "上交所 / 深交所公开份额（raw_etf_shares_daily）",
            "prices": "同花顺金融数据 API（raw_etf_prices_daily 前复权日线）",
        },
    }


def render_etf_report_markdown(
    report: dict[str, Any],
    *,
    sort_by: str | None = None,
) -> str:
    """将 19 只宽基 ETF 资金流向报表渲染为固定格式 Markdown 文档。"""
    sk = normalize_sort_key(sort_by or report.get("sort_by"))
    members = sort_etf_report_members(report.get("members") or [], sort_by=sk)
    totals = report.get("totals") or {}
    windows = report.get("windows") or {}
    families = report.get("families") or []
    highlights = report.get("highlights") or []
    as_of = report.get("as_of_date") or "—"

    lines: list[str] = [
        f"# 19 只宽基 ETF 资金流向固定报表（截至 {as_of}）",
        "",
        f"- **有效覆盖**：{totals.get('fresh_count', 0)}/{totals.get('pool_size', 0)} 只活跃更新（含价格估值 {totals.get('price_coverage_count', 0)} 只）",
        f"- **排序口径**：{SORT_LABELS[sk]}（由多到少）",
        f"- **统计窗口**：近 1 日 `{windows.get('d1') or '—'}` · 近 5 日 `{windows.get('d5') or '—'}` · 近 20 日 `{windows.get('d20') or '—'}`",
        "",
        "## 一、全池资金流向总览",
        "",
        "| 维度 | 估算净流入（亿元） | 净流入 / 净流出只数 | 合计最新规模（亿元） |",
        "| :--- | ---: | :---: | ---: |",
        f"| 近 5 个交易日 | **{_fmt_signed(totals.get('flow_5d_yi'), 2)}** | {totals.get('inflow_count_5d', 0)} 进 / {totals.get('outflow_count_5d', 0)} 出 | {_fmt_num(totals.get('total_aum_yi'), 1)} |",
        f"| 近 1 个交易日 | {_fmt_signed(totals.get('flow_1d_yi'), 2)} | {totals.get('inflow_count_1d', 0)} 进 / {totals.get('outflow_count_1d', 0)} 出 | — |",
        f"| 近 20 个交易日 | {_fmt_signed(totals.get('flow_20d_yi'), 2)} | {totals.get('inflow_count_20d', 0)} 进 / {totals.get('outflow_count_20d', 0)} 出 | — |",
        "",
        f"## 二、19 只宽基 ETF 明细排行（按{SORT_LABELS[sk]}）",
        "",
        "| 排名 | 代码 | 名称 | 板块 | 最新规模(亿) | 近5日净流入(亿) | 近5日份额变动(亿份) | 近5日变动率 | 近1日净流入(亿) | 近20日净流入(亿) | 备注 |",
        "| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]

    for m in members:
        rank_txt = str(m["rank"]) if m.get("rank") is not None else "—"
        note_txt = "；".join(m.get("notes") or []) or "—"
        if m.get("is_stale"):
            lines.append(
                f"| {rank_txt} | `{m['thscode']}` | {m['name']} | {m['family_label']} | "
                f"{_fmt_num(m.get('aum_yi'), 1)} | *停更未计* | *{_fmt_signed(m.get('shares_5d_yi'), 2)}* | "
                f"*{_fmt_signed(m.get('rate_5d_pct'), 2, '%')}* | *停更未计* | *停更未计* | {note_txt} |"
            )
        else:
            lines.append(
                f"| {rank_txt} | `{m['thscode']}` | {m['name']} | {m['family_label']} | "
                f"{_fmt_num(m.get('aum_yi'), 1)} | **{_fmt_signed(m.get('flow_5d_yi'), 2)}** | "
                f"{_fmt_signed(m.get('shares_5d_yi'), 2)} | {_fmt_signed(m.get('rate_5d_pct'), 2, '%')} | "
                f"{_fmt_signed(m.get('flow_1d_yi'), 2)} | {_fmt_signed(m.get('flow_20d_yi'), 2)} | {note_txt} |"
            )

    lines.extend(
        [
            "",
            "## 三、7 大宽基板块资金汇总（按近 5 日净流入排序）",
            "",
            "| 排名 | 板块 | 有效只数 | 合计规模(亿) | 近5日净流入(亿) | 近5日加权变动率 | 近1日净流入(亿) | 近20日净流入(亿) |",
            "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for idx, f in enumerate(families, 1):
        lines.append(
            f"| {idx} | **{f['label']}** | {f['etf_count']} | {_fmt_num(f.get('aum_yi'), 1)} | "
            f"**{_fmt_signed(f.get('flow_5d_yi'), 2)}** | {_fmt_signed(f.get('rate_5d_pct'), 2, '%')} | "
            f"{_fmt_signed(f.get('flow_1d_yi'), 2)} | {_fmt_signed(f.get('flow_20d_yi'), 2)} |"
        )

    if highlights:
        lines.extend(["", "## 四、客观读数要点", ""])
        for h in highlights:
            lines.append(f"- {h}")

    lines.extend(
        [
            "",
            "---",
            "",
            "> **数据来源与口径说明**：ETF 份额来自上交所 / 深交所公开份额（已按拆分与联接基金转换规则清洗），"
            "各交易日前复权收盘价由同花顺金融数据 API 提供；估算净流入金额按逐日（清洗后份额变化 × 当日收盘价）累加计算。"
            "本报表仅做客观资金状态记录，不构成任何买卖指令或投资建议（状态描述 ≠ 择时指令）。",
            "",
        ]
    )
    return "\n".join(lines)


def render_etf_report_csv(
    report: dict[str, Any],
    *,
    sort_by: str | None = None,
) -> str:
    """将 19 只宽基 ETF 资金流向报表渲染为 UTF-8 BOM CSV（Excel / Numbers 直开不乱码）。"""
    sk = normalize_sort_key(sort_by or report.get("sort_by"))
    members = sort_etf_report_members(report.get("members") or [], sort_by=sk)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(
        [
            "排名",
            "代码",
            "名称",
            "所属板块",
            "最新份额日期",
            "状态",
            "参考价格(元)",
            "最新份额(亿份)",
            "估算规模(亿元)",
            "近5日估算净流入(亿元)",
            "近5日份额变动(亿份)",
            "近5日份额变动率(%)",
            "近1日估算净流入(亿元)",
            "近1日份额变动率(%)",
            "近20日估算净流入(亿元)",
            "近20日份额变动率(%)",
            "备注",
        ]
    )
    for m in members:
        stale = bool(m.get("is_stale"))
        writer.writerow(
            [
                "" if m.get("rank") is None else m["rank"],
                m.get("thscode", ""),
                m.get("name", ""),
                m.get("family_label", ""),
                m.get("as_of_date") or "",
                "停更隔离" if stale else "正常",
                "" if m.get("latest_price") is None else m["latest_price"],
                "" if m.get("shares_yi") is None else m["shares_yi"],
                "" if m.get("aum_yi") is None else m["aum_yi"],
                "" if (stale or m.get("flow_5d_yi") is None) else m["flow_5d_yi"],
                "" if m.get("shares_5d_yi") is None else m["shares_5d_yi"],
                "" if m.get("rate_5d_pct") is None else m["rate_5d_pct"],
                "" if (stale or m.get("flow_1d_yi") is None) else m["flow_1d_yi"],
                "" if m.get("rate_1d_pct") is None else m["rate_1d_pct"],
                "" if (stale or m.get("flow_20d_yi") is None) else m["flow_20d_yi"],
                "" if m.get("rate_20d_pct") is None else m["rate_20d_pct"],
                "；".join(m.get("notes") or []),
            ]
        )
    return "\ufeff" + buf.getvalue()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def export_etf_report_files(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    report_date: date | None = None,
    output_dir: Path | None = None,
    sort_by: str = "flow_5d",
) -> dict[str, Any]:
    """生成并原子落盘固定 Markdown + CSV 报表（含带日期归档版与 latest 最新版）。"""
    cfg = config or load_config()
    report = compute_etf_flow_report(db, report_date=report_date, sort_by=sort_by)
    target_dir = (output_dir or (cfg.project_root / "output" / "etf_reports")).expanduser().resolve()

    as_of = report.get("as_of_date") or datetime.now(ZoneInfo(cfg.timezone)).date().isoformat()
    md_content = render_etf_report_markdown(report, sort_by=sort_by)
    csv_content = render_etf_report_csv(report, sort_by=sort_by)

    md_dated = target_dir / f"etf_flow_report_{as_of}.md"
    md_latest = target_dir / "etf_flow_report_latest.md"
    csv_dated = target_dir / f"etf_flow_report_{as_of}.csv"
    csv_latest = target_dir / "etf_flow_report_latest.csv"

    _atomic_write_text(md_dated, md_content)
    _atomic_write_text(md_latest, md_content)
    _atomic_write_text(csv_dated, csv_content)
    _atomic_write_text(csv_latest, csv_content)

    return {
        "report": report,
        "output_dir": target_dir,
        "files": {
            "markdown_dated": md_dated,
            "markdown_latest": md_latest,
            "csv_dated": csv_dated,
            "csv_latest": csv_latest,
        },
    }
