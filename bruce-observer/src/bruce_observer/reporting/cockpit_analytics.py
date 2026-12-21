"""首屏 30 秒晨会驾驶舱、跨层张力提炼、7 大家族 ETF 拆解、审计临界距离雷达与实证基线装配模块。

严格遵守架构红线：
1. 状态描述 ≠ 择时指令：所有洞察与实证基线均为客观状态组合与历史统计参考，严禁输出买卖指令或点位预测；
2. L2 严禁打分：临界距离雷达仅计算物理阈值差值，严禁任何加权分数；
3. Fail-Closed 优雅降级：空库或缺失研究 CSV 时返回安全空结构，绝不抛错或捏造数据。
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from bruce_observer.config import AppConfig
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import CheckupSnapshot

ETF_FAMILY_META: tuple[tuple[str, str], ...] = (
    ("hs300", "沪深300"),
    ("sse50", "上证50"),
    ("a500", "中证A500"),
    ("csi500", "中证500"),
    ("csi1000", "中证1000"),
    ("chinext", "创业板"),
    ("star50", "科创50"),
)


def _table_exists(db: BruceDB, table_name: str) -> bool:
    row = db.conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name=?",
        [table_name],
    ).fetchone()
    return bool(row and row[0] > 0)


def _pct_change_lag(series: list[float], lag: int) -> float | None:
    if len(series) <= lag:
        return None
    prev = series[-1 - lag]
    curr = series[-1]
    if prev is None or curr is None or prev == 0:
        return None
    return (curr / prev - 1.0) * 100.0


def _diff_lag(series: list[float], lag: int, scale: float = 1.0) -> float | None:
    if len(series) <= lag:
        return None
    prev = series[-1 - lag]
    curr = series[-1]
    if prev is None or curr is None:
        return None
    return (curr - prev) * scale


def _fmt_signed_pct(val: float | None, digits: int = 2) -> str:
    if val is None or pd.isna(val):
        return "—"
    v = 0.0 if abs(float(val)) < 0.5 * (10.0 ** (-digits)) else float(val)
    return f"{v:+.{digits}f}%"


def _fmt_signed_bp(val: float | None) -> str:
    if val is None or pd.isna(val):
        return "—"
    v = 0.0 if abs(float(val)) < 0.05 else float(val)
    return f"{v:+.1f}bp"


# ----------------------------------------------------------------------
# 1. 首屏基准行情条（沪深300 / 恒指 / 恒科 / 中债10Y / USDCNH / 全A成交额）
# ----------------------------------------------------------------------


def build_benchmark_strip(
    db: BruceDB,
    *,
    report_date: date | None = None,
    df_l1: pd.DataFrame | None = None,
    df_hk: pd.DataFrame | None = None,
    df_l3_sh: pd.DataFrame | None = None,
) -> list[dict[str, Any]]:
    """构造首屏核心资产与基准行情条（点位 + 1D / 5D / 20D / 60D 边际变动）。"""
    cards: list[dict[str, Any]] = []

    # 1. 沪深 300 指数 (000300.SH)
    if _table_exists(db, "raw_index_daily"):
        sql = "SELECT trade_date, close FROM raw_index_daily WHERE thscode = '000300.SH' AND close IS NOT NULL AND close > 0"
        params: list[Any] = []
        if report_date is not None:
            sql += " AND trade_date <= ?"
            params.append(report_date)
        sql += " ORDER BY trade_date ASC"
        rows = db.conn.execute(sql, params).fetchall()
        if rows:
            vals = [float(r[1]) for r in rows]
            dt_s = str(rows[-1][0])
            d1, d5, d20, d60 = (
                _pct_change_lag(vals, 1),
                _pct_change_lag(vals, 5),
                _pct_change_lag(vals, 20),
                _pct_change_lag(vals, 60),
            )
            cards.append(
                {
                    "name": "沪深 300",
                    "code": "000300.SH",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:,.2f}",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_pct(d1),
                    "d5_txt": _fmt_signed_pct(d5, 1),
                    "d20_txt": _fmt_signed_pct(d20, 1),
                    "d60_txt": _fmt_signed_pct(d60, 1),
                    "invert_color": False,
                }
            )

    # 2 & 3. 恒生指数 & 恒生科技
    if df_hk is not None and not df_hk.empty:
        for col, name, code in (
            ("hsi_close", "恒生指数", "HSI"),
            ("hstech_close", "恒生科技", "HSTECH"),
        ):
            sub = df_hk.dropna(subset=[col])
            if not sub.empty:
                vals = [float(v) for v in sub[col]]
                dt_s = str(pd.to_datetime(sub["trade_date"].iloc[-1]).date())
                d1, d5, d20, d60 = (
                    _pct_change_lag(vals, 1),
                    _pct_change_lag(vals, 5),
                    _pct_change_lag(vals, 20),
                    _pct_change_lag(vals, 60),
                )
                cards.append(
                    {
                        "name": name,
                        "code": code,
                        "as_of": dt_s,
                        "value": f"{vals[-1]:,.1f}",
                        "d1_val": d1,
                        "d1_txt": _fmt_signed_pct(d1),
                        "d5_txt": _fmt_signed_pct(d5, 1),
                        "d20_txt": _fmt_signed_pct(d20, 1),
                        "d60_txt": _fmt_signed_pct(d60, 1),
                        "invert_color": False,
                    }
                )

    # 4 & 5. 中债 10Y 收益率 & 离岸人民币 USDCNH
    if df_l1 is not None and not df_l1.empty:
        sub_cgb = df_l1.dropna(subset=["cn_10y_cgb"])
        if not sub_cgb.empty:
            vals = [float(v) for v in sub_cgb["cn_10y_cgb"]]
            dt_s = str(pd.to_datetime(sub_cgb["as_of_date"].iloc[-1]).date())
            d1 = _diff_lag(vals, 1, 100.0)
            d5 = _diff_lag(vals, 5, 100.0)
            d20 = _diff_lag(vals, 20, 100.0)
            d60 = _diff_lag(vals, 60, 100.0)
            cards.append(
                {
                    "name": "中债 10Y",
                    "code": "CN10Y",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:.2f}%",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_bp(d1),
                    "d5_txt": _fmt_signed_bp(d5),
                    "d20_txt": _fmt_signed_bp(d20),
                    "d60_txt": _fmt_signed_bp(d60),
                    "invert_color": False,
                }
            )

        sub_fx = df_l1.dropna(subset=["usdcnh"])
        if not sub_fx.empty:
            vals = [float(v) for v in sub_fx["usdcnh"]]
            dt_s = str(pd.to_datetime(sub_fx["as_of_date"].iloc[-1]).date())
            d1, d5, d20, d60 = (
                _pct_change_lag(vals, 1),
                _pct_change_lag(vals, 5),
                _pct_change_lag(vals, 20),
                _pct_change_lag(vals, 60),
            )
            cards.append(
                {
                    "name": "离岸人民币",
                    "code": "USDCNH",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:.4f}",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_pct(d1),
                    "d5_txt": _fmt_signed_pct(d5, 1),
                    "d20_txt": _fmt_signed_pct(d20, 1),
                    "d60_txt": _fmt_signed_pct(d60, 1),
                    "invert_color": True,  # 下行代表人民币升值
                }
            )

    # 6. 沪深两市成交额
    if df_l3_sh is not None and not df_l3_sh.empty:
        sub_amt = df_l3_sh.dropna(subset=["total_amount"])
        if not sub_amt.empty:
            vals = [float(v) / 1e8 for v in sub_amt["total_amount"]]
            dt_s = str(pd.to_datetime(sub_amt["trade_date"].iloc[-1]).date())
            d1 = _pct_change_lag(vals, 1)
            vr5 = sub_amt["vol_ratio_5d"].iloc[-1]
            vr20 = sub_amt["vol_ratio_20d"].iloc[-1]
            vr60 = sub_amt["vol_ratio_60d"].iloc[-1]
            cards.append(
                {
                    "name": "沪深成交额",
                    "code": "sh_sz",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:,.0f} 亿",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_pct(d1, 1),
                    "d5_txt": f"5D {float(vr5):.2f}x" if pd.notna(vr5) else "—",
                    "d20_txt": f"20D {float(vr20):.2f}x" if pd.notna(vr20) else "—",
                    "d60_txt": f"60D {float(vr60):.2f}x" if pd.notna(vr60) else "—",
                    "is_amount_card": True,
                    "invert_color": False,
                }
            )

    return cards


# ----------------------------------------------------------------------
# 2. L1 持续天数（Duration）与边际变化（Delta）
# ----------------------------------------------------------------------


def compute_l1_deltas_and_streak(df_l1: pd.DataFrame) -> dict[str, Any]:
    """计算最新 L1 水位连续维持观测日数及核心慢变量边际变动。"""
    if df_l1.empty:
        return {
            "regime_streak_days": 0,
            "dr007_spread_d5_txt": "—",
            "cn10y_d20_txt": "—",
            "cn_us_d20_txt": "—",
            "usdcnh_d60_txt": "—",
        }

    regimes = [str(v) for v in df_l1["overall_regime"].dropna()]
    streak = 0
    if regimes:
        latest_r = regimes[-1]
        for r in reversed(regimes):
            if r == latest_r:
                streak += 1
            else:
                break

    dr_sp = [float(v) for v in df_l1["dr007_spread_bp"].dropna()]
    cgb = [float(v) for v in df_l1["cn_10y_cgb"].dropna()]
    cn_us = [float(v) for v in df_l1["cn_us_10y_spread_bp"].dropna()]
    fx = [float(v) for v in df_l1["usdcnh"].dropna()]

    return {
        "regime_streak_days": streak,
        "dr007_spread_d5_txt": _fmt_signed_bp(_diff_lag(dr_sp, 5, 1.0)),
        "cn10y_d20_txt": _fmt_signed_bp(_diff_lag(cgb, 20, 100.0)),
        "cn_us_d20_txt": _fmt_signed_bp(_diff_lag(cn_us, 20, 1.0)),
        "usdcnh_d60_txt": _fmt_signed_pct(_pct_change_lag(fx, 60), 2),
    }


# ----------------------------------------------------------------------
# 3. 7 大宽基 ETF 家族近 5D / 20D 清洗份额变动率拆解
# ----------------------------------------------------------------------


def compute_etf_family_flows(
    db: BruceDB,
    *,
    report_date: date | None = None,
) -> list[dict[str, Any]]:
    """按 7 大宽基家族汇总近 5D / 20D 清洗份额变动率（隔离非拆分跳变，绝不看成交量）。"""
    if not (_table_exists(db, "ref_etf_pool") and _table_exists(db, "raw_etf_shares_daily")):
        return []

    pool_rows = db.conn.execute(
        "SELECT thscode, index_family, weight FROM ref_etf_pool WHERE is_active = TRUE ORDER BY thscode"
    ).fetchall()
    if not pool_rows:
        return []

    code_meta = {str(r[0]): (str(r[1]), float(r[2])) for r in pool_rows if float(r[2]) > 0}
    if not code_meta:
        return []

    sql = """
        SELECT thscode, trade_date, COALESCE(adjusted_shares, raw_shares) AS eff_shares,
               COALESCE(is_anomaly_flagged, FALSE) AS is_anom,
               COALESCE(anomaly_reason, '') AS anom_reason
        FROM raw_etf_shares_daily
        WHERE COALESCE(adjusted_shares, raw_shares) IS NOT NULL
          AND COALESCE(adjusted_shares, raw_shares) > 0
    """
    params: list[Any] = []
    if report_date is not None:
        sql += " AND trade_date <= ?"
        params.append(report_date)
    sql += " ORDER BY thscode ASC, trade_date ASC"

    rows = db.conn.execute(sql, params).fetchall()
    if not rows:
        return []

    by_code: dict[str, list[tuple[date, float, bool, str]]] = {}
    for code, td, sh, anom, reason in rows:
        s_code = str(code)
        if s_code in code_meta:
            by_code.setdefault(s_code, []).append((td, float(sh), bool(anom), str(reason)))

    # 对每只 ETF 计算清洗日变动率，累加近 5D / 20D
    fam_terms_5: dict[str, list[tuple[float, float]]] = {}
    fam_terms_20: dict[str, list[tuple[float, float]]] = {}
    fam_etf_cnt: dict[str, int] = {}
    fam_weights: dict[str, float] = {}

    for code, (fam, w) in code_meta.items():
        fam_weights[fam] = fam_weights.get(fam, 0.0) + w
        series = by_code.get(code, [])
        if len(series) < 2:
            continue
        # 仅取尾部 35 个交易日即可精准计算最近 5D / 20D 累积变动率
        tail = series[-35:]
        daily_rates: list[float] = []
        for idx in range(1, len(tail)):
            _, prev_sh, _, _ = tail[idx - 1]
            _, curr_sh, is_anom, reason = tail[idx]
            if prev_sh <= 0:
                continue
            # 与 l2_structure 隔离逻辑一致：非拆分单日跳变（如联接基金转换）剔除，拆分日已由 adjusted_shares 归零
            if is_anom and not reason.startswith("split_event"):
                daily_rates.append(0.0)
            else:
                daily_rates.append(curr_sh / prev_sh - 1.0)
        if not daily_rates:
            continue
        fam_etf_cnt[fam] = fam_etf_cnt.get(fam, 0) + 1
        r5 = sum(daily_rates[-5:])
        fam_terms_5.setdefault(fam, []).append((w, r5))
        if len(daily_rates) >= 10:
            r20 = sum(daily_rates[-20:])
            fam_terms_20.setdefault(fam, []).append((w, r20))

    total_w = sum(fam_weights.values()) or 1.0
    out: list[dict[str, Any]] = []
    for fam_key, fam_cn in ETF_FAMILY_META:
        t5 = fam_terms_5.get(fam_key, [])
        t20 = fam_terms_20.get(fam_key, [])
        if not t5 and not t20:
            continue
        w5_sum = sum(w for w, _ in t5)
        w20_sum = sum(w for w, _ in t20)
        r5_val = (sum(w * r for w, r in t5) / w5_sum) if w5_sum > 0 else None
        r20_val = (sum(w * r for w, r in t20) / w20_sum) if w20_sum > 0 else None
        w_pct = f"{fam_weights.get(fam_key, 0.0) / total_w * 100:.0f}%"
        out.append(
            {
                "family": fam_key,
                "label": fam_cn,
                "etf_count": fam_etf_cnt.get(fam_key, 0),
                "weight_pct": w_pct,
                "rate_5d": r5_val,
                "rate_20d": r20_val,
                "rate_5d_txt": _fmt_signed_pct(r5_val * 100.0 if r5_val is not None else None),
                "rate_20d_txt": _fmt_signed_pct(r20_val * 100.0 if r20_val is not None else None),
            }
        )
    return out


# ----------------------------------------------------------------------
# 4. L2 审计临界距离雷达（Trigger Proximity，严禁打分！）
# ----------------------------------------------------------------------


def build_l2_trigger_proximity(
    snapshot: CheckupSnapshot,
    *,
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    nt_row: dict[str, Any] | None,
    if_primary: dict[str, Any] | None,
    etf_row: dict[str, Any] | None,
    hk_row: dict[str, Any] | None,
    cfg: AppConfig,
) -> dict[str, Any]:
    """计算 6 项观察点距最近枚举翻牌阈值的物理距离（零打分，纯客观门槛度量）。"""
    # 1. 一致性门槛距离摘要
    if snapshot.consensus_status == "仅观察(覆盖不足)":
        need = max(0, 4 - snapshot.valid_count)
        headline = f"当前有效项 {snapshot.valid_count}/6，还需补齐 {need} 项数据才解锁 4/6 判定门槛。"
    elif snapshot.consensus_status.startswith("多数一致("):
        dom_cnt = max(snapshot.high_count, snapshot.neutral_count, snapshot.low_count)
        margin = dom_cnt - 3  # 跌破 4 项所需变化项数
        headline = (
            f"当前「{snapshot.consensus_status}」（同向 {dom_cnt}/6）：再有 {margin} 项脱离当前方向将打破多数一致；"
            f"且按失效触发器②，任一观察项因截点更新发生枚举跳变即触发审计自动失效。"
        )
    else:
        best_dir, best_cnt = max(
            (("偏低", snapshot.low_count), ("中性", snapshot.neutral_count), ("偏高", snapshot.high_count)),
            key=lambda x: x[1],
        )
        need = max(1, 4 - best_cnt)
        headline = f"当前「分歧」（低{snapshot.low_count}/中{snapshot.neutral_count}/高{snapshot.high_count}）：距离形成「多数一致({best_dir})」还差 {need} 项同向。"

    item_map = snapshot.item_map()
    rows: list[dict[str, Any]] = []

    # 锚一：估值位置
    it1 = item_map.get("anchor_1_valuation")
    if val_row and it1 and it1.rating != "N/A":
        p_mkt = val_row.get("mktcap_to_gdp_pct_10y")
        p_eq = val_row.get("full_a_pe_equal_pct_10y")
        hi_th = cfg.l2.valuation_high_pct
        lo_th = cfg.l2.valuation_low_pct
        valid_p = [float(p) for p in (p_mkt, p_eq) if p is not None and pd.notna(p)]
        if valid_p:
            mx, mn = max(valid_p), min(valid_p)
            d_hi = (hi_th - mx) * 100.0
            d_lo = (mn - lo_th) * 100.0
            if it1.rating == "中性":
                if d_hi <= d_lo:
                    dist_txt = f"距 70% 偏高门槛 {d_hi:+.1f}pp（较高分位项 {mx*100:.1f}%）"
                    close = "near" if abs(d_hi) <= 8.0 else "mid"
                else:
                    dist_txt = f"距 30% 偏低门槛 {d_lo:+.1f}pp（较低分位项 {mn*100:.1f}%）"
                    close = "near" if abs(d_lo) <= 8.0 else "mid"
            elif it1.rating == "偏高":
                dist_txt = f"已超 70% 偏高门槛（最低项 {mn*100:.1f}%，回落至 <70% 退回中性）"
                close = "near" if (mn - hi_th) * 100.0 <= 6.0 else "mid"
            else:
                dist_txt = f"已低于 30% 偏低门槛（最高项 {mx*100:.1f}%，回升至 >30% 退回中性）"
                close = "near" if (lo_th - mx) * 100.0 <= 6.0 else "mid"
            cur_txt = f"市值/GDP {p_mkt*100:.1f}% · 等权PE {p_eq*100:.1f}%" if (p_mkt is not None and p_eq is not None) else f"分位 {mx*100:.1f}%"
            rows.append({"role": "锚一", "name": "全市场估值位置", "rating": it1.rating, "current": cur_txt, "threshold": "10Y分位 ≤30%偏低 / ≥70%偏高", "distance": dist_txt, "closeness": close})

    # 锚二：股债利差 ERP
    it2 = item_map.get("anchor_2_erp")
    if erp_row and it2 and it2.rating != "N/A" and erp_row.get("erp_zscore") is not None:
        z = float(erp_row["erp_zscore"])
        sig = float(cfg.l2.erp_band_sigma)
        d_up = sig - z
        d_lo = z - (-sig)
        if it2.rating == "中性":
            if d_up <= d_lo:
                dist_txt = f"距 +{sig:g}σ 上轨(偏低) 差 {d_up:.2f}σ"
                close = "near" if d_up <= 0.6 else ("mid" if d_up <= 1.1 else "far")
            else:
                dist_txt = f"距 -{sig:g}σ 下轨(偏高) 差 {d_lo:.2f}σ"
                close = "near" if d_lo <= 0.6 else ("mid" if d_lo <= 1.1 else "far")
        elif it2.rating == "偏低":
            dist_txt = f"已上穿 +{sig:g}σ（高出 {z - sig:.2f}σ，跌回轨内转中性）"
            close = "near" if (z - sig) <= 0.35 else "mid"
        else:
            dist_txt = f"已跌穿 -{sig:g}σ（低于 {-sig - z:.2f}σ，回升轨内转中性）"
            close = "near" if (-sig - z) <= 0.35 else "mid"
        rows.append({"role": "锚二", "name": "股债利差 ERP", "rating": it2.rating, "current": f"ERP {float(erp_row['erp_pct']):.2f}% ({z:+.2f}σ)", "threshold": f"滚动 ±{sig:g}σ 轨道", "distance": dist_txt, "closeness": close})

    # 锚三：国家队持仓
    it3 = item_map.get("anchor_3_national_team")
    if nt_row and it3 and it3.rating != "N/A":
        qoq = nt_row.get("common_shares_qoq_pct")
        th = cfg.l2.national_team_change_threshold_pct
        qoq_s = f"{float(qoq):+.2f}%" if qoq is not None and pd.notna(qoq) else "N/A"
        inc_s = int(nt_row.get("consecutive_increase_quarters") or 0)
        dec_s = int(nt_row.get("consecutive_decrease_quarters") or 0)
        if inc_s >= 1 or dec_s >= 1:
            dist_txt = f"已连续 {max(inc_s, dec_s)} 季达 ±{th:g}% 门槛（季频披露，下季确认）"
            close = "mid"
        else:
            dist_txt = f"近季交集环比 {qoq_s}，距连续 2 季 ±{th:g}% 门槛较远（季频慢变）"
            close = "far"
        rows.append({"role": "锚三", "name": "国家队季报持股", "rating": it3.rating, "current": f"交集环比 {qoq_s} ({nt_row['report_period']})", "threshold": f"连续≥{cfg.l2.national_team_min_consecutive_quarters}季 ±{th:g}%", "distance": dist_txt, "closeness": close})

    # 验证一：IF 年化基差率
    it4 = item_map.get("validator_1_if_basis")
    if if_primary and it4 and it4.rating != "N/A" and if_primary.get("annualized_discount_rate") is not None:
        ann_pp = float(if_primary["annualized_discount_rate"]) * 100.0
        div_f = bool(if_primary.get("is_dividend_season"))
        low_th = 12.0 if div_f else 8.0
        high_th = -2.0
        d_low = low_th - ann_pp
        d_high = ann_pp - high_th
        if it4.rating == "中性":
            if d_low <= d_high:
                dist_txt = f"距 +{low_th:.0f}% 偏低门槛仅差 {d_low:.2f}pp"
                close = "near" if d_low <= 2.5 else ("mid" if d_low <= 4.5 else "far")
            else:
                dist_txt = f"距 {high_th:+.0f}% 偏高升水门槛差 {d_high:.2f}pp"
                close = "near" if d_high <= 2.5 else "mid"
        elif it4.rating == "偏低":
            dist_txt = f"高于 +{low_th:.0f}% 门槛 {ann_pp - low_th:.2f}pp（收敛破 {low_th:.0f}% 转中性）"
            close = "near" if (ann_pp - low_th) <= 2.0 else "mid"
        else:
            dist_txt = f"升水超过 {high_th:+.0f}% 门槛 {high_th - ann_pp:.2f}pp"
            close = "near" if (high_th - ann_pp) <= 1.5 else "mid"
        rows.append({"role": "验证一", "name": "IF 年化基差率", "rating": it4.rating, "current": f"{if_primary['thscode']} {ann_pp:+.2f}%", "threshold": f"≥+{low_th:.0f}%偏低 / ≤-2%偏高", "distance": dist_txt, "closeness": close})

    # 验证二：19 只宽基 ETF 份额速率
    it5 = item_map.get("validator_2_etf_flow")
    if etf_row and it5 and it5.rating != "N/A":
        sig_v = etf_row.get("rate_20d_smooth")
        if sig_v is None or pd.isna(sig_v):
            sig_v = etf_row.get("rate_5d_smooth")
        up_b = etf_row.get("upper_band")
        lo_b = etf_row.get("lower_band")
        if sig_v is not None and pd.notna(sig_v) and up_b is not None and pd.notna(up_b) and lo_b is not None and pd.notna(lo_b):
            sv, ub, lb = float(sig_v) * 100.0, float(up_b) * 100.0, float(lo_b) * 100.0
            d_up = ub - sv
            d_lo = sv - lb
            if it5.rating == "中性":
                if d_up <= d_lo:
                    dist_txt = f"距上轨({ub:+.1f}% 流入→偏低) 差 {d_up:.2f}pp"
                    close = "near" if d_up <= 4.0 else ("mid" if d_up <= 10.0 else "far")
                else:
                    dist_txt = f"距下轨({lb:+.1f}% 撤离→偏高) 差 {d_lo:.2f}pp"
                    close = "near" if d_lo <= 4.0 else ("mid" if d_lo <= 10.0 else "far")
            elif it5.rating == "偏低":
                dist_txt = f"已升破上轨 {sv - ub:+.2f}pp（回落轨内转中性）"
                close = "near" if (sv - ub) <= 3.0 else "mid"
            else:
                dist_txt = f"已跌破下轨 {lb - sv:+.2f}pp（回升轨内转中性）"
                close = "near" if (lb - sv) <= 3.0 else "mid"
            rows.append({"role": "验证二", "name": "19 ETF 清洗速率", "rating": it5.rating, "current": f"{cfg.l2.etf_smooth_long_window}D {sv:+.2f}%", "threshold": f"[{lb:+.1f}%, {ub:+.1f}%]", "distance": dist_txt, "closeness": close})

    # 验证三：恒生指数 & 恒生科技
    it6 = item_map.get("validator_3_hk_trend")
    if hk_row and it6 and it6.rating != "N/A":
        hc = hk_row.get("hsi_close")
        hm = hk_row.get("hsi_ma60")
        tc = hk_row.get("hstech_close")
        tm = hk_row.get("hstech_ma60")
        h_gap = ((float(hc) / float(hm) - 1.0) * 100.0) if (hc and hm) else None
        t_gap = ((float(tc) / float(tm) - 1.0) * 100.0) if (tc and tm) else None
        gaps = [g for g in (h_gap, t_gap) if g is not None]
        if gaps:
            nearest_g = min(abs(g) for g in gaps)
            h_s = f"恒指距MA60 {h_gap:+.1f}%" if h_gap is not None else ""
            t_s = f"恒科距MA60 {t_gap:+.1f}%" if t_gap is not None else ""
            dist_txt = " / ".join(x for x in (h_s, t_s) if x)
            close = "near" if nearest_g <= 2.5 else ("mid" if nearest_g <= 6.5 else "far")
            rows.append({"role": "验证三", "name": "恒指 & 恒科趋势", "rating": it6.rating, "current": f"恒指 {float(hc):.0f} · 恒科 {float(tc):.0f}", "threshold": "60D/120D均线与60D前低", "distance": dist_txt, "closeness": close})

    return {"headline": headline, "rows": rows}


# ----------------------------------------------------------------------
# 5. 跨层背离与共振自动提炼（严守“状态描述 ≠ 择时指令”）
# ----------------------------------------------------------------------


def build_cross_layer_insights(
    *,
    l1_raw: dict[str, Any] | None,
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    snapshot: CheckupSnapshot,
    l3_sh_raw: dict[str, Any] | None,
) -> list[dict[str, str]]:
    """自动提炼三层之间的客观结构张力、背离或共振背景（绝不给出交易指令）。"""
    insights: list[dict[str, str]] = []
    item_map = snapshot.item_map()

    # 1. 大盘估值 vs 全A中位估值劈叉
    hs300_p10 = l1_raw.get("hs300_pe_pct_10y") if l1_raw else None
    med_p10 = val_row.get("full_a_pe_median_pct_10y") if val_row else None
    if hs300_p10 is not None and med_p10 is not None and (hs300_p10 - med_p10) >= 0.35:
        insights.append(
            {
                "level": "warn",
                "tag": "估值结构劈叉",
                "text": (
                    f"沪深300 PE 10Y分位 {hs300_p10*100:.1f}%，但全A中位PE 10Y分位仅 {med_p10*100:.1f}%"
                    f"（相差 {(hs300_p10 - med_p10)*100:.1f}pp），权重估值水位显著高于普通个股。"
                ),
            }
        )

    # 2. ERP 利率分母主导提醒
    if erp_row and str(erp_row.get("dominant_driver")) == "bond_yield":
        ey_c = float(erp_row.get("ey_contribution_pp") or 0.0)
        bd_c = float(erp_row.get("bond_contribution_pp") or 0.0)
        denom_pct = (abs(bd_c) / (abs(ey_c) + abs(bd_c)) * 100.0) if (abs(ey_c) + abs(bd_c)) > 1e-6 else 0.0
        insights.append(
            {
                "level": "warn",
                "tag": "ERP 分母驱动",
                "text": (
                    f"当前 ERP 偏离均值中，国债利率分母贡献 {bd_c:+.2f}pp（占比 {denom_pct:.0f}%）远高于盈利分子贡献 {ey_c:+.2f}pp，"
                    f"需警惕超低利率环境下的估值幻觉。"
                ),
            }
        )

    # 3. 现货高估值 vs 外部港股/期货贴水背离
    hk_rat = item_map["validator_3_hk_trend"].rating if "validator_3_hk_trend" in item_map else "N/A"
    if_rat = item_map["validator_1_if_basis"].rating if "validator_1_if_basis" in item_map else "N/A"
    if hs300_p10 is not None and hs300_p10 >= 0.70 and (hk_rat == "偏低" or if_rat == "偏低"):
        weak_sides = []
        if hk_rat == "偏低":
            weak_sides.append("港股恒指/恒科处于均线下方弱势")
        if if_rat == "偏低":
            weak_sides.append("IF 股指期货深贴水对冲压制强")
        insights.append(
            {
                "level": "info",
                "tag": "跨市场风偏分歧",
                "text": f"L1 大盘估值处于近10年高位分位，而 L2 验证端显示{'且'.join(weak_sides)}，内资存量水位与外部/对冲定价存在温差。",
            }
        )

    # 4. L1 × L2 多层共振背景
    l1_reg = str(l1_raw.get("overall_regime")) if l1_raw else None
    if l1_reg == "偏松" and snapshot.consensus_status == "多数一致(偏低)":
        insights.append(
            {
                "level": "ok",
                "tag": "多层共振(严格4/6)",
                "text": "当前处于「L1 偏松 × L2 多数一致(偏低)」严格 4/6 共振背景，可对照底部十年实证基线评估中期赔率与回撤边界。",
            }
        )
    elif l1_reg == "偏松" and snapshot.low_count >= 2 and snapshot.high_count == 0:
        insights.append(
            {
                "level": "ok",
                "tag": "多层偏低共振",
                "text": f"当前处于「L1 偏松 × L2 零冲突偏低({snapshot.low_count}低/0高)」共振背景（详见底部十年实证统计基线）。",
            }
        )
    elif l1_reg == "偏紧" and snapshot.high_count >= 2 and snapshot.low_count == 0:
        insights.append(
            {
                "level": "danger",
                "tag": "双紧偏高背景",
                "text": f"当前处于「L1 偏紧 × L2 偏高共振({snapshot.high_count}高/0低)」环境，宏观分母与结构位置同步偏紧。",
            }
        )

    # 5. L3 极端假红/冰点普涨检测
    if l3_sh_raw:
        sp = l3_sh_raw.get("amount_price_spread")
        br = l3_sh_raw.get("breadth")
        vr20 = l3_sh_raw.get("vol_ratio_20d")
        if sp is not None and br is not None and vr20 is not None:
            if sp >= 0.10 and br <= 0.40 and vr20 >= 1.10:
                insights.append(
                    {
                        "level": "danger",
                        "tag": "L3 极端假红命中",
                        "text": f"最新 L3 额价差 {sp*100:+.1f}pp、广度 {br*100:.1f}%、20D量比 {vr20:.2f}x，命中严口径极端假红切片（历史5D额价差显著均值回归）。",
                    }
                )
            elif br >= 0.80:
                insights.append(
                    {
                        "level": "info",
                        "tag": "L3 普涨高热",
                        "text": f"最新全市场广度达 {br*100:.1f}%（>80% 普涨区），需结合 20D 量比（{vr20:.2f}x）辨别普涨持续性与短期透支。",
                    }
                )
            elif br <= 0.20:
                insights.append(
                    {
                        "level": "info",
                        "tag": "L3 普跌冰点",
                        "text": f"最新全市场广度回落至 {br*100:.1f}%（<20% 普跌冰点区），快变量窗口为数日至两周，需向上对照 L1/L2 定相位。",
                    }
                )

    if not insights:
        insights.append(
            {
                "level": "ok",
                "tag": "跨层平稳",
                "text": "当前三层（环境/结构/波动）未见极端背离或统计极值共振，整体处于常态化观察区间。",
            }
        )
    return insights[:5]


# ----------------------------------------------------------------------
# 6. Slice 3.2 十年多层级实证基线 & Slice 3.1 ETF 标定摘要装载
# ----------------------------------------------------------------------


def _fmt_ratio_pct(v: Any, signed: bool = True) -> str:
    if v is None or pd.isna(v):
        return "N/A"
    f = float(v) * 100.0
    return f"{f:+.2f}%" if signed else f"{f:.1f}%"


def load_research_baselines(
    cfg: AppConfig,
    *,
    l1_regime: str | None,
    snapshot: CheckupSnapshot,
    l3_sh_raw: dict[str, Any] | None,
) -> dict[str, Any]:
    """装载 Slice 3.2 十年回测摘要与 Slice 3.1 19只ETF清洗前后标定对比（离线 CSV，缺失优雅降级）。"""
    out: dict[str, Any] = {
        "has_backtest": False,
        "l1_l2_rows": [],
        "l3_rows": [],
        "etf_cal_rows": [],
        "current_match_note": None,
    }

    # 判定当前最贴近的历史实证参照组
    match_ids: set[str] = set()
    if l1_regime == "偏松" and snapshot.consensus_status == "多数一致(偏低)":
        match_ids.update({"l1_loose_l2_strict_low", "l1_loose_l2_res_low"})
        out["current_match_note"] = "当前状态匹配「L1 偏松 + L2 偏低共振」历史统计切片"
    elif l1_regime == "偏松" and snapshot.low_count >= 2 and snapshot.high_count == 0:
        match_ids.add("l1_loose_l2_res_low")
        out["current_match_note"] = "当前状态匹配「L1 偏松 + L2 偏低共振 (>=2偏低且0偏高)」历史切片"
    elif l1_regime == "偏松":
        match_ids.add("l1_loose_only")
        out["current_match_note"] = "当前状态对照「单层仅 L1 偏松」历史基线"
    elif l1_regime == "偏紧" and snapshot.high_count >= 2 and snapshot.low_count == 0:
        match_ids.add("l1_tight_l2_res_high")
        out["current_match_note"] = "当前状态匹配「L1 偏紧 + L2 偏高共振」历史切片"
    elif l1_regime == "偏紧":
        match_ids.add("l1_tight_only")
        out["current_match_note"] = "当前状态对照「单层仅 L1 偏紧」历史基线"
    else:
        match_ids.add("benchmark_unconditional")
        out["current_match_note"] = f"当前为「L1 {l1_regime or 'N/A'} × L2 {snapshot.consensus_status}」，未触发极端多层共振，以全样本无条件基准作回撤参照"

    if l3_sh_raw:
        sp = l3_sh_raw.get("amount_price_spread")
        br = l3_sh_raw.get("breadth")
        vr20 = l3_sh_raw.get("vol_ratio_20d")
        if sp is not None and br is not None and vr20 is not None:
            if sp >= 0.10 and br <= 0.40 and vr20 >= 1.10:
                match_ids.add("l3_fake_red_strict")
                if l1_regime == "偏松":
                    match_ids.add("l3_fake_red_in_l1_loose")
                else:
                    match_ids.add("l3_fake_red_in_l1_non_loose")
            elif sp >= 0.08 and br <= 0.45 and vr20 >= 1.00:
                match_ids.add("l3_fake_red_broad")

    bt_csv = cfg.output_dir / "research" / "multilayer_backtest_summary.csv"
    if bt_csv.exists():
        try:
            df_bt = pd.read_csv(bt_csv)
            if not df_bt.empty:
                out["has_backtest"] = True
                for _, r in df_bt.iterrows():
                    cid = str(r.get("cohort_id", ""))
                    cat = str(r.get("category", ""))
                    row_dict = {
                        "cohort_id": cid,
                        "category": cat,
                        "label": str(r.get("label", "")),
                        "days_ep": f"{int(r['signal_days'])}d / {int(r['episodes'])}次" if pd.notna(r.get("signal_days")) else "—",
                        "h1_mean": _fmt_ratio_pct(r.get("h1_mean_ret")),
                        "h1_median": _fmt_ratio_pct(r.get("h1_median_ret")),
                        "h1_win": _fmt_ratio_pct(r.get("h1_win_rate"), False),
                        "h1_mdd": _fmt_ratio_pct(r.get("h1_mean_mdd")),
                        "h1_worst_mdd": _fmt_ratio_pct(r.get("h1_worst_mdd")),
                        "h2_mean": _fmt_ratio_pct(r.get("h2_mean_ret")),
                        "h2_win": _fmt_ratio_pct(r.get("h2_win_rate"), False),
                        "h2_worst_mdd": _fmt_ratio_pct(r.get("h2_worst_mdd")),
                        "is_match": cid in match_ids,
                    }
                    if cat == "l3_fake_red":
                        out["l3_rows"].append(row_dict)
                    else:
                        out["l1_l2_rows"].append(row_dict)
        except Exception:
            pass

    etf_csv = cfg.output_dir / "research" / "etf_pool_19_calibration_grid.csv"
    if etf_csv.exists():
        try:
            df_ec = pd.read_csv(etf_csv)
            sub_ec = df_ec[
                (df_ec["weighting_scheme"] == "family_balanced")
                & (df_ec["smooth_window"] == cfg.l2.etf_smooth_long_window)
                & ((df_ec["band_sigma"] - cfg.l2.etf_band_sigma).abs() < 1e-6)
            ]
            for _, r in sub_ec.iterrows():
                mode = str(r["cleaning_mode"])
                out["etf_cal_rows"].append(
                    {
                        "mode_label": "清洗后 (calibrated_v1)" if mode == "cleaned" else "清洗前 (原始对照)",
                        "is_cleaned": mode == "cleaned",
                        "params": f"{r['weighting_scheme']} · {int(r['smooth_window'])}D · ±{float(r['band_sigma']):g}σ",
                        "upper_ep": f"{int(r['upper_days'])}d / {int(r['upper_episodes'])}次",
                        "upper_60d": f"{_fmt_ratio_pct(r.get('upper_fwd_60d_mean'))} ({_fmt_ratio_pct(r.get('upper_fwd_60d_win_rate'), False)})",
                        "lower_ep": f"{int(r['lower_days'])}d / {int(r['lower_episodes'])}次",
                        "lower_60d": _fmt_ratio_pct(r.get("lower_fwd_60d_mean")),
                        "spread_60d": _fmt_ratio_pct(r.get("contrarian_spread_60d")),
                        "spread_120d": _fmt_ratio_pct(r.get("contrarian_spread_120d")),
                    }
                )
        except Exception:
            pass

    return out
