"""L3.5 行业 ETF 拥挤度与脆性雷达计算引擎（三阶段 + L1/L2 宏观门控 + Fail-Closed）。

核心工程与方法论红线：
1. 零前视偏差（Zero-Lookahead）：
   - 季报重仓股仅在法定保守生效日 `effective_date <= trade_date` 后生效；
   - 权重漂移严格使用 `t-1` 收盘价相对季末收盘价：`w_i(t) = hold_ratio_i * (close_i(t-1) / close_i(q_end))`；
   - 所有均值、标准差、波动率与 Z-score 严格采用 `shift(1).rolling(...)` 因果历史窗口；
   - 宏观门控（L1 `calc_l1_environment`、L2 `calc_l2_hk_trend_daily`、`000300.SH`）严格 `<= trade_date` 向后对齐。
2. 严禁跨层污染：
   - 仅只读消费 L1/L2/L3 与 `fuyao_raw.v_daily_qfq`，绝不修改任何 L1/L2/L3 表；
   - 仅写入 `calc_sector_radar_daily` 与 `calc_l3_decliner_top50_daily`。
3. Fail-Closed 完备性分级：
   - 绝不用 `t-1` 的份额或两融数据静默填充 `t` 日的 `crowd_z`；
   - 若 `t` 日份额缺失 -> `partial_pv` (`t0_close`)，`crowd_z = NULL`；
   - 若 `t` 日份额已出但两融缺失 -> `evening_no_margin` (`t0_evening`)，`crowd_z = NULL`，改由 OOS 验证通过的 `crowd_no_rz_score >= 2` 发出晚间预警；
   - 仅当份额与两融均齐备 -> `full_complete` (`t1_preopen`)，解锁 `crowd_z` 与 `score_preopen == 6` 黑天鹅熔断。
4. 状态预警 ≠ 自动买卖指令。
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bruce_observer.adapters.sector_radar_source import (
    compute_cleaned_share_changes,
    load_sector_etf_pool_config,
    seed_sector_etf_pool,
)
from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB

CALC_VERSION = "sector_radar_v1"

ALERT_SEVERITY: dict[str, int] = {
    "red_blackswan": 7,
    "red_crowd": 6,
    "orange_crowd": 5,
    "yellow_vol": 4,
    "yellow_watch": 3,
    "pullback_release": 2,
    "low_crowd_uptrend": 1,
    "green": 0,
}


@dataclass(frozen=True)
class SectorRadarSummary:
    rows_written: int
    decliner_rows_written: int
    etf_count: int
    min_date: date | None
    max_date: date | None
    latest_stage: str | None
    latest_completeness: str | None
    latest_macro_gate: str | None
    alert_counts: dict[str, int]
    elapsed_seconds: float


def resolve_target_trade_date(
    db: BruceDB,
    stage: str,
    *,
    reference_date: date | None = None,
    config: AppConfig | None = None,
) -> date | None:
    """解析指定阶段的目标交易日（自动处理周一与长假后首个交易日 08:50 场景）。

    - `t1_preopen`：返回严格 `< reference_date` 的最近一个 A 股交易日（如周一 08:50 → 上周五）；
    - `t0_close` / `t0_evening`：验证 `reference_date` 是否为有效交易日，若休市则返回 `None`；
    - `auto`：返回当前已入库行情的最新交易日。
    """
    cfg = config or load_config()
    ref = reference_date or datetime.now(ZoneInfo(cfg.timezone)).date()
    st = stage.strip().lower()

    if db.market_attached:
        tbl_expr = "fuyao_raw.v_daily"
        col_name = "date"
    else:
        tbl_expr = "raw_sector_etf_prices_daily"
        col_name = "trade_date"

    if st == "t1_preopen":
        row = db.conn.execute(
            f"SELECT MAX({col_name}) FROM {tbl_expr} WHERE {col_name} < ?",
            [ref],
        ).fetchone()
        return row[0] if row and row[0] is not None else None

    if st in ("t0_close", "t0_evening"):
        row = db.conn.execute(
            f"SELECT MAX({col_name}) FROM {tbl_expr} WHERE {col_name} = ?",
            [ref],
        ).fetchone()
        return row[0] if row and row[0] is not None else None

    row = db.conn.execute(
        f"SELECT MAX({col_name}) FROM {tbl_expr} WHERE {col_name} <= ?",
        [ref],
    ).fetchone()
    return row[0] if row and row[0] is not None else None


def classify_sector_alert(
    *,
    macro_gate_mode: str,
    data_completeness: str,
    crowd_z: float | None,
    crowd_no_rz_score: int,
    score_t0: int,
    score_preopen: int,
    c_vol: bool,
    ret_1d: float | None = None,
    top10_fall50_cnt: int | None = None,
    hs300_regime: str | None = None,
    l1_regime: str | None = None,
    l2_etf_rating: str | None = None,
    ma_bull_aligned: bool = False,
    top2_wret: float | None = None,
    top4_rz_bal_z: float | None = None,
    crowd_z_orange: float = 1.0,
    crowd_z_red: float = 1.3,
    pullback_ret_thresh: float = -3.0,
    pullback_combo_ret_thresh: float = -2.0,
    pullback_combo_fall50_cnt: int = 3,
    uptrend_crowd_z_max: float = 0.4,
    uptrend_rz_bal_z_max: float = 0.3,
    uptrend_top2_wret_min: float = 0.5,
) -> tuple[str, str]:
    """Fail-Closed 行业 ETF 拥挤度与脆性分档（严格受 L1/L2 四层宏观门控与数据完备度约束）。"""
    is_full = data_completeness == "full_complete"
    has_evening = data_completeness in ("full_complete", "evening_no_margin")
    is_nonbull = macro_gate_mode != "bull_resonance"

    if is_full and score_preopen >= 6:
        return "red_blackswan", "黑天鹅熔断"

    if is_nonbull and is_full and crowd_z is not None and crowd_z >= crowd_z_red:
        return "red_crowd", "极端拥挤"

    if is_nonbull and (
        (is_full and crowd_z is not None and crowd_z >= crowd_z_orange)
        or (has_evening and crowd_no_rz_score >= 2)
    ):
        return "orange_crowd", ("高危拥挤" if is_full else "晚间拥挤预警")

    if not is_nonbull and (
        (is_full and crowd_z is not None and crowd_z >= crowd_z_orange)
        or (has_evening and crowd_no_rz_score >= 2)
    ):
        return "yellow_vol", "牛市高波剧震"

    if score_t0 >= 4 or c_vol:
        return "yellow_watch", ("局部过热/脆性盯防" if is_full else "盘后重点盯防")

    is_pullback_release = bool(
        ret_1d is not None
        and (
            ret_1d <= pullback_ret_thresh
            or (
                ret_1d <= pullback_combo_ret_thresh
                and top10_fall50_cnt is not None
                and top10_fall50_cnt >= pullback_combo_fall50_cnt
            )
        )
    )
    if is_pullback_release:
        return "pullback_release", "回调释压"

    is_low_crowd_uptrend = bool(
        is_full
        and ma_bull_aligned
        and hs300_regime != "weak_bear"
        and l1_regime != "偏紧"
        and l2_etf_rating != "偏高"
        and ret_1d is not None
        and ret_1d > 0.0
        and top2_wret is not None
        and top2_wret > uptrend_top2_wret_min
        and top10_fall50_cnt is not None
        and top10_fall50_cnt == 0
        and crowd_z is not None
        and crowd_z < uptrend_crowd_z_max
        and top4_rz_bal_z is not None
        and top4_rz_bal_z < uptrend_rz_bal_z_max
    )
    if is_low_crowd_uptrend:
        return "low_crowd_uptrend", "低拥挤走强"

    return "green", "正常/冷清"


def _build_rationale(row: dict[str, Any]) -> str:
    """生成简明直观的中文人话诊断说明（严禁输出自动买卖指令）。"""
    parts: list[str] = []
    gate_txt = "共振牛市门控" if row["macro_gate_mode"] == "bull_resonance" else "非牛市/震荡门控"
    parts.append(f"[{gate_txt}]")

    lvl = row["alert_level"]
    if lvl == "red_blackswan":
        parts.append("6/6 全维脆弱共振（高位拥挤+龙头失血+量价衰竭+份额逆势赎回+两融接力+全A跌股穿透）")
    elif lvl == "red_crowd":
        cz = row["crowd_z"]
        parts.append(f"综合拥挤度 Z={cz:+.2f} 突破极端红线，历史非牛市下未来5日回撤风险显著偏高")
    elif lvl == "orange_crowd":
        if row["data_completeness"] == "full_complete" and row["crowd_z"] is not None and row["crowd_z"] >= 1.0:
            parts.append(f"综合拥挤度 Z={row['crowd_z']:+.2f} 进入高危区")
        elif row["crowd_z"] is not None:
            parts.append(f"量能与份额拥挤共振（无两融拥挤 {row['crowd_no_rz_score']}/3，综合 Z={row['crowd_z']:+.2f}）触发高危预警")
        else:
            parts.append(f"晚间无两融拥挤评分 {row['crowd_no_rz_score']}/3 触发预警")
    elif lvl == "yellow_vol":
        parts.append("拥挤度偏高但处于大盘+港股共振牛市，历史上偏向高波动剧震而非单边见顶")
    elif lvl == "yellow_watch":
        comp_now = row["data_completeness"]
        if row["score_t0"] >= 4:
            if comp_now == "full_complete":
                parts.append(
                    f"盘后4项量价与龙头脆性全亮，但晚间份额与两融终审未触发拥挤升级（终审 {row['score_preopen']}/6），维持局部盯防"
                )
            elif comp_now == "evening_no_margin":
                parts.append("盘后4项量价与龙头脆性全亮，晚间份额暂未触发拥挤升级，待次日08:50两融终审")
            else:
                parts.append("盘后4项量价与龙头脆性全亮，需重点跟踪晚间份额与明早两融验证")
        else:
            parts.append(f"当日显著放量（20日量比 {row['vr20']:.2f}x），关注后续是否伴随资金拥挤")
    elif lvl == "pullback_release":
        ret_v = row.get("ret_1d")
        f50_v = row.get("top10_fall50_cnt")
        if ret_v is not None and ret_v <= -3.0:
            parts.append(f"当日大幅回调 {ret_v:+.2f}%，拥挤筹码释放中")
        elif ret_v is not None and f50_v is not None and f50_v >= 3:
            parts.append(f"当日回调 {ret_v:+.2f}% 且多只重仓股放量领跌，拥挤筹码释放中")
        elif ret_v is not None:
            parts.append(f"当日回调 {ret_v:+.2f}%，拥挤筹码释放中")
        else:
            parts.append("当日回调释压中")
    elif lvl == "low_crowd_uptrend":
        cz = row.get("crowd_z")
        t2 = row.get("top2_wret")
        v20 = row.get("vol20")
        boost_tags: list[str] = []
        if row.get("l1_regime") == "偏松":
            boost_tags.append("L1流动性偏松窗口")
        mbr = row.get("mkt_breadth")
        if mbr is not None and mbr >= 0.60:
            boost_tags.append(f"全A广度偏暖({mbr * 100:.0f}%)")
        boost_prefix = f"{'·'.join(boost_tags)}，" if boost_tags else ""
        cz_txt = f"综合Z={cz:+.2f}" if cz is not None else "低拥挤"
        t2_txt = f"，前二龙头{t2:+.2f}%" if t2 is not None else ""
        trail_txt = (
            f"；收盘动态移动风控参考 -{max(4.0, min(12.0, 2.5 * v20)):.1f}%（2.5×vol20）"
            if (v20 is not None and v20 > 0)
            else ""
        )
        parts.append(f"{boost_prefix}多头排列且筹码未挤（{cz_txt}{t2_txt}），红灯前趋势健康观察态{trail_txt}")
    else:
        parts.append("量价、份额与杠杆未见明显拥挤异常")
        cz = row.get("crowd_z")
        cold_thresh = float(row.get("cold_crowd_z_thresh", -1.0))
        if row.get("data_completeness") == "full_complete" and cz is not None and cz <= cold_thresh:
            l2_r5 = row.get("l2_etf_rate5")
            mbr = row.get("mkt_breadth")
            if l2_r5 is not None and l2_r5 > 0:
                if mbr is not None and mbr > 0.30:
                    parts.append(
                        f"[极低拥挤备注] 综合Z={cz:+.2f}处历史冰点，且L2宽基净流入托底、全A脱离冰点，可纳入左侧跟踪（非直接买点，谨防短线磨底）"
                    )
                else:
                    parts.append(
                        f"[极低拥挤备注] 综合Z={cz:+.2f}处历史冰点，虽有L2宽基净流入托底，但全A广度偏冷仍易磨底，待情绪企稳后再观察"
                    )
            else:
                parts.append(
                    f"[极低拥挤备注] 综合Z={cz:+.2f}处历史冰点，但L2宽基暂未净流入托底，历史超额不显著，严防阴跌接飞刀"
                )

    details: list[str] = []
    if row["vr20"] is not None and row["vr20"] >= 1.5:
        details.append(f"放量{row['vr20']:.2f}x")
    if row["sh_chg_5d"] is not None and row["c_sh_in"]:
        details.append(f"近5日份额{row['sh_chg_5d']:+.2f}%(Z={row['sh_5d_z']:+.2f})")
    if row["prem_chg_1d"] is not None and row["c_prem_surge"]:
        details.append(f"收盘溢价跳升{row['prem_chg_1d']:+.2f}%")
    if row["top4_rz_bal_z"] is not None and row["c_rz_bal"]:
        details.append(f"前4重仓两融Z={row['top4_rz_bal_z']:+.2f}")
    if row["f4_redeem"] and row["sh_chg_1d"] is not None:
        details.append(f"份额逆势净赎回({row['sh_chg_1d']:+.2f}%)")
    if row["top10_fall50_cnt"] is not None and row["top10_fall50_cnt"] >= 2:
        details.append(f"{int(row['top10_fall50_cnt'])}只前十重仓落入全A跌股Top50")
    if details:
        parts.append("；".join(details))

    comp = row["data_completeness"]
    if comp == "partial_pv":
        parts.append("（盘后初筛：份额与两融待晚间/明早披露，综合拥挤Z暂留空）")
    elif comp == "evening_no_margin":
        parts.append("（晚间清算：已纳入官方份额与净值，待次日08:50两融终审）")
    return " ".join(parts)


def _load_macro_gate_frame(db: BruceDB, max_date: date) -> pd.DataFrame:
    """只读聚合 L1 环境 + 沪深300趋势 + L2 港股结构 + L2 19宽基ETF资金流，构建每日零前视四层门控表。"""
    hs_df = db.conn.execute(
        """
        SELECT trade_date, close AS hs300_close
        FROM raw_index_daily
        WHERE thscode = '000300.SH' AND trade_date <= ?
        ORDER BY trade_date
        """,
        [max_date],
    ).fetchdf()
    if hs_df.empty:
        return pd.DataFrame(
            columns=[
                "trade_date",
                "macro_gate_mode",
                "l1_regime",
                "hs300_pe_pct_5y",
                "hs300_regime",
                "hsi_structure",
                "l2_etf_rating",
                "l2_etf_rate5",
            ]
        )

    hs_df["trade_date"] = pd.to_datetime(hs_df["trade_date"])
    hs_df["ma60"] = hs_df["hs300_close"].rolling(60, min_periods=40).mean()
    hs_df["slope20"] = (hs_df["ma60"] / hs_df["ma60"].shift(20) - 1.0) * 100.0
    hs_df["ret60"] = (hs_df["hs300_close"] / hs_df["hs300_close"].shift(60) - 1.0) * 100.0
    hs_df["hs300_regime"] = np.where(
        (hs_df["hs300_close"] > hs_df["ma60"]) & (hs_df["slope20"] > 0.5) & (hs_df["ret60"] > 3.0),
        "bull_trend",
        np.where((hs_df["hs300_close"] < hs_df["ma60"]) & (hs_df["ret60"] < -3.0), "weak_bear", "chop_range"),
    )
    macro = hs_df[["trade_date", "hs300_regime"]].sort_values("trade_date").copy()

    l1_df = db.conn.execute(
        """
        SELECT as_of_date, overall_regime AS l1_regime, hs300_pe_pct_5y
        FROM calc_l1_environment
        WHERE as_of_date <= ?
        ORDER BY as_of_date
        """,
        [max_date],
    ).fetchdf()
    if not l1_df.empty:
        l1_df["as_of_date"] = pd.to_datetime(l1_df["as_of_date"])
        macro = pd.merge_asof(
            macro,
            l1_df.sort_values("as_of_date"),
            left_on="trade_date",
            right_on="as_of_date",
            direction="backward",
        )
    else:
        macro["l1_regime"] = None
        macro["hs300_pe_pct_5y"] = np.nan

    hk_df = db.conn.execute(
        """
        SELECT trade_date AS hk_date, hsi_structure
        FROM calc_l2_hk_trend_daily
        WHERE trade_date <= ?
        ORDER BY trade_date
        """,
        [max_date],
    ).fetchdf()
    if not hk_df.empty:
        hk_df["hk_date"] = pd.to_datetime(hk_df["hk_date"])
        macro = pd.merge_asof(
            macro,
            hk_df.sort_values("hk_date"),
            left_on="trade_date",
            right_on="hk_date",
            direction="backward",
        )
    else:
        macro["hsi_structure"] = None

    has_l2_etf = bool(
        db.conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name='calc_l2_etf_flow_daily'"
        ).fetchone()[0]
    )
    if has_l2_etf:
        l2_etf_df = db.conn.execute(
            """
            SELECT trade_date AS l2_etf_date, rating AS l2_etf_rating, rate_5d_smooth AS l2_etf_rate5
            FROM calc_l2_etf_flow_daily
            WHERE trade_date <= ?
            ORDER BY trade_date
            """,
            [max_date],
        ).fetchdf()
    else:
        l2_etf_df = pd.DataFrame()
    if not l2_etf_df.empty:
        l2_etf_df["l2_etf_date"] = pd.to_datetime(l2_etf_df["l2_etf_date"])
        macro = pd.merge_asof(
            macro,
            l2_etf_df.sort_values("l2_etf_date"),
            left_on="trade_date",
            right_on="l2_etf_date",
            direction="backward",
        )
    else:
        macro["l2_etf_rating"] = None
        macro["l2_etf_rate5"] = np.nan

    is_bull = (macro["hs300_regime"] == "bull_trend") & macro["hsi_structure"].isin(["uptrend", "breakout"])
    macro["macro_gate_mode"] = np.where(is_bull, "bull_resonance", "nonbull_tight")
    return macro[
        [
            "trade_date",
            "macro_gate_mode",
            "l1_regime",
            "hs300_pe_pct_5y",
            "hs300_regime",
            "hsi_structure",
            "l2_etf_rating",
            "l2_etf_rate5",
        ]
    ]


def _load_market_l3_and_top50_decliners(
    db: BruceDB,
    warmup_start: date,
    out_start: date,
    end_date: date,
) -> tuple[pd.DataFrame, dict[pd.Timestamp, set[str]], pd.DataFrame]:
    """从 `fuyao_raw.v_daily_qfq`（若未挂载则回退 `calc_l3_market_daily`）计算市场广度/TRIN 与全A跌股Top50。"""
    if db.market_attached:
        sql_start = warmup_start - timedelta(days=15)
        mkt_df = db.conn.execute(
            """
            WITH d AS (
                SELECT thscode, date, close, amount,
                       LAG(close) OVER (PARTITION BY thscode ORDER BY date) AS pc
                FROM fuyao_raw.v_daily_qfq
                WHERE date BETWEEN ? AND ?
            )
            SELECT date AS trade_date,
                   COUNT(*) AS n_total,
                   SUM(CASE WHEN close > pc THEN 1 ELSE 0 END) AS n_up,
                   SUM(CASE WHEN close < pc THEN 1 ELSE 0 END) AS n_dn,
                   SUM(CASE WHEN close > pc THEN amount ELSE 0 END) AS up_amt,
                   SUM(CASE WHEN close < pc THEN amount ELSE 0 END) AS dn_amt
            FROM d
            WHERE date >= ? AND pc > 0 AND amount > 0
            GROUP BY date
            ORDER BY date
            """,
            [sql_start, end_date, warmup_start],
        ).fetchdf()
        if not mkt_df.empty:
            mkt_df["trade_date"] = pd.to_datetime(mkt_df["trade_date"])
            mkt_df["mkt_breadth"] = mkt_df["n_up"] / mkt_df["n_total"].clip(lower=1)
            mkt_df["mkt_trin"] = (mkt_df["n_up"] / mkt_df["n_dn"].clip(lower=1)) / (
                mkt_df["up_amt"] / mkt_df["dn_amt"].clip(lower=1)
            )
        else:
            mkt_df = pd.DataFrame(columns=["trade_date", "mkt_breadth", "mkt_trin"])

        top50_df = db.conn.execute(
            """
            WITH d AS (
                SELECT thscode, date, open, close, amount,
                       LAG(close) OVER (PARTITION BY thscode ORDER BY date) AS pc
                FROM fuyao_raw.v_daily_qfq
                WHERE date BETWEEN ? AND ?
            ),
            ranked AS (
                SELECT date AS trade_date, thscode, open, close, pc, amount,
                       ROW_NUMBER() OVER (PARTITION BY date ORDER BY amount DESC) AS rn
                FROM d
                WHERE date >= ? AND pc > 0 AND close < pc AND amount > 0
            )
            SELECT r.trade_date, r.rn AS rank, r.thscode,
                   s.name AS sym_name,
                   (r.close / r.pc - 1.0) * 100.0 AS ret_1d,
                   CASE WHEN r.open > 0 THEN (r.close / r.open - 1.0) * 100.0 ELSE NULL END AS oc_ret,
                   r.amount / 1e8 AS amount_yi
            FROM ranked r
            LEFT JOIN fuyao_raw.v_symbol s ON r.thscode = s.thscode
            WHERE r.rn <= 50
            ORDER BY r.trade_date, r.rn
            """,
            [sql_start, end_date, warmup_start],
        ).fetchdf()
        if not top50_df.empty:
            top50_df["trade_date"] = pd.to_datetime(top50_df["trade_date"])
            top50_map = top50_df.groupby("trade_date")["thscode"].apply(set).to_dict()
            top50_out = top50_df[top50_df["trade_date"] >= pd.Timestamp(out_start)].copy()
        else:
            top50_map = {}
            top50_out = pd.DataFrame(columns=["trade_date", "rank", "thscode", "sym_name", "ret_1d", "oc_ret", "amount_yi"])
        return mkt_df[["trade_date", "mkt_breadth", "mkt_trin"]], top50_map, top50_out

    # 未挂载 market.duckdb（例如单元测试孤立环境）：回退读取 calc_l3_market_daily
    mkt_df = db.conn.execute(
        """
        SELECT trade_date, breadth AS mkt_breadth, trin AS mkt_trin
        FROM calc_l3_market_daily
        WHERE universe = 'all_a' AND trade_date BETWEEN ? AND ?
        ORDER BY trade_date
        """,
        [warmup_start, end_date],
    ).fetchdf()
    if not mkt_df.empty:
        mkt_df["trade_date"] = pd.to_datetime(mkt_df["trade_date"])
    else:
        mkt_df = pd.DataFrame(columns=["trade_date", "mkt_breadth", "mkt_trin"])
    return (
        mkt_df,
        {},
        pd.DataFrame(columns=["trade_date", "rank", "thscode", "sym_name", "ret_1d", "oc_ret", "amount_yi"]),
    )


def _safe_float(v: Any, digits: int | None = None) -> float | None:
    if v is None or pd.isna(v):
        return None
    f = float(v)
    if not math.isfinite(f):
        return None
    return round(f, digits) if digits is not None else f


def compute_sector_radar(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    stage: str = "auto",
    stock_daily_override: pd.DataFrame | None = None,
    top50_fall_override: dict[date, set[str]] | None = None,
) -> SectorRadarSummary:
    """计算 L3.5 行业 ETF 三阶段拥挤度与脆性雷达并幂等写入 `calc_sector_radar_daily` 与 `calc_l3_decliner_top50_daily`。

    参数：
    - `start_date` / `end_date`：指定落盘区间；计算时自动向前拉取 220 自然日热身窗口保证 120D/60D 滚窗精确；
    - `stage`：`auto` | `t0_close` | `t0_evening` | `t1_preopen`；仅影响目标日期推断，实际行级完备度由当日数据真值决定（Fail-Closed）；
    - `stock_daily_override` / `top50_fall_override`：仅供单元测试注入离线重仓股行情，生产模式直接只读 `fuyao_raw`。
    """
    t0 = time.perf_counter()
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    _, params, _ = load_sector_etf_pool_config(cfg)

    crowd_z_orange = float(params.get("crowd_z_orange", cfg.sector_radar.crowd_z_orange))
    crowd_z_red = float(params.get("crowd_z_red", cfg.sector_radar.crowd_z_red))
    vr20_thresh = float(params.get("vr20_thresh", cfg.sector_radar.vr20_thresh))
    sh5d_pct_thresh = float(params.get("sh5d_pct_thresh", cfg.sector_radar.sh5d_pct_thresh))
    sh5d_z_thresh = float(params.get("sh5d_z_thresh", cfg.sector_radar.sh5d_z_thresh))
    prem_chg_thresh = float(params.get("prem_chg_thresh", cfg.sector_radar.prem_chg_thresh))
    rz_bal_z_thresh = float(params.get("rz_bal_z_thresh", cfg.sector_radar.rz_bal_z_thresh))
    split_jump_thresh = float(params.get("split_jump_thresh", cfg.sector_radar.split_jump_thresh))
    anomaly_jump_thresh = float(params.get("anomaly_jump_thresh", cfg.sector_radar.anomaly_jump_thresh))
    pullback_ret_thresh = float(params.get("pullback_ret_thresh", cfg.sector_radar.pullback_ret_thresh))
    pullback_combo_ret_thresh = float(
        params.get("pullback_combo_ret_thresh", cfg.sector_radar.pullback_combo_ret_thresh)
    )
    pullback_combo_fall50_cnt = int(
        params.get("pullback_combo_fall50_cnt", cfg.sector_radar.pullback_combo_fall50_cnt)
    )
    uptrend_crowd_z_max = float(params.get("uptrend_crowd_z_max", cfg.sector_radar.uptrend_crowd_z_max))
    uptrend_rz_bal_z_max = float(params.get("uptrend_rz_bal_z_max", cfg.sector_radar.uptrend_rz_bal_z_max))
    uptrend_top2_wret_min = float(params.get("uptrend_top2_wret_min", cfg.sector_radar.uptrend_top2_wret_min))
    cold_crowd_z_thresh = float(params.get("cold_crowd_z_thresh", cfg.sector_radar.cold_crowd_z_thresh))

    pool_df = db.conn.execute(
        """
        SELECT thscode, name, sector_group
        FROM ref_sector_etf_pool
        WHERE is_active = TRUE
        ORDER BY sector_group, thscode
        """
    ).fetchdf()
    if pool_df.empty:
        return SectorRadarSummary(0, 0, 0, None, None, None, None, None, {}, round(time.perf_counter() - t0, 2))

    active_codes = list(pool_df["thscode"])
    ph_codes = ",".join("?" for _ in active_codes)

    max_price_dt = db.conn.execute(
        f"SELECT MAX(trade_date) FROM raw_sector_etf_prices_daily WHERE thscode IN ({ph_codes})",
        active_codes,
    ).fetchone()[0]
    if max_price_dt is None:
        return SectorRadarSummary(0, 0, len(active_codes), None, None, None, None, None, {}, round(time.perf_counter() - t0, 2))

    eff_end = min(end_date, max_price_dt) if end_date is not None else max_price_dt
    eff_start = start_date if start_date is not None else date(2024, 4, 1)
    if eff_start > eff_end:
        eff_start = eff_end
    warmup_start = eff_start - timedelta(days=240)

    # 1. 加载原始行情、净值、份额、季报持仓与重仓股两融
    prices_df = db.conn.execute(
        f"""
        SELECT thscode, trade_date, open, high, low, close, volume, turnover
        FROM raw_sector_etf_prices_daily
        WHERE thscode IN ({ph_codes}) AND trade_date BETWEEN ? AND ?
        ORDER BY thscode, trade_date
        """,
        [*active_codes, warmup_start, eff_end],
    ).fetchdf()
    if prices_df.empty:
        return SectorRadarSummary(0, 0, len(active_codes), None, None, None, None, None, {}, round(time.perf_counter() - t0, 2))

    nav_df = db.conn.execute(
        f"""
        SELECT thscode, trade_date, unit_nav, adj_nav
        FROM raw_sector_etf_nav_daily
        WHERE thscode IN ({ph_codes}) AND trade_date BETWEEN ? AND ?
        ORDER BY thscode, trade_date
        """,
        [*active_codes, warmup_start, eff_end],
    ).fetchdf()

    shares_raw_df = db.conn.execute(
        f"""
        SELECT thscode, trade_date, raw_shares
        FROM raw_sector_etf_shares_daily
        WHERE thscode IN ({ph_codes}) AND trade_date BETWEEN ? AND ?
        ORDER BY thscode, trade_date
        """,
        [*active_codes, warmup_start, eff_end],
    ).fetchdf()

    shares_clean_df = compute_cleaned_share_changes(
        shares_raw_df,
        nav_df,
        prices_df,
        split_jump_thresh=split_jump_thresh,
        anomaly_jump_thresh=anomaly_jump_thresh,
    )

    holdings_df = db.conn.execute(
        f"""
        SELECT etf_code, report_end, effective_date, stock_code, stock_name, hold_ratio, market_value, rank
        FROM raw_sector_etf_holdings_q
        WHERE etf_code IN ({ph_codes})
        ORDER BY etf_code, effective_date, rank
        """,
        active_codes,
    ).fetchdf()

    for df_tmp, col in ((prices_df, "trade_date"), (nav_df, "trade_date"), (shares_clean_df, "trade_date")):
        if not df_tmp.empty:
            df_tmp[col] = pd.to_datetime(df_tmp[col])
    if not holdings_df.empty:
        holdings_df["report_end"] = pd.to_datetime(holdings_df["report_end"])
        holdings_df["effective_date"] = pd.to_datetime(holdings_df["effective_date"])

    # 建立股票名称字典（优先季报里的中文简称，覆盖 v_symbol 可能为空的名称）
    stock_name_map: dict[str, str] = {}
    if not holdings_df.empty:
        for sc, sn in zip(holdings_df["stock_code"], holdings_df["stock_name"]):
            if sc and sn and str(sn).strip():
                stock_name_map[str(sc)] = str(sn).strip()

    # 2. 宏观门控与 L3 市场广度 / 全A跌股Top50
    macro_df = _load_macro_gate_frame(db, eff_end)
    mkt_df, top50_map, top50_out_df = _load_market_l3_and_top50_decliners(db, warmup_start, eff_start, eff_end)
    if top50_fall_override is not None:
        top50_map = {pd.Timestamp(k): set(v) for k, v in top50_fall_override.items()}

    # 3. 重仓股日线与两融特征（严格因果 60D Z-score）
    all_stocks = sorted(holdings_df["stock_code"].unique()) if not holdings_df.empty else []
    st_lookup: pd.DataFrame | None = None
    st_close_by_code: dict[str, pd.Series] = {}

    if all_stocks:
        if stock_daily_override is not None:
            st_df = stock_daily_override.copy()
            st_df["trade_date"] = pd.to_datetime(st_df["trade_date"])
        elif db.market_attached:
            st_sql_start = min(
                warmup_start - timedelta(days=120),
                holdings_df["report_end"].min().date() - timedelta(days=15),
            )
            ph_st = ",".join("?" for _ in all_stocks)
            st_df = db.conn.execute(
                f"""
                WITH d AS (
                    SELECT thscode, date AS trade_date, open, close, amount,
                           LAG(close) OVER (PARTITION BY thscode ORDER BY date) AS pc
                    FROM fuyao_raw.v_daily_qfq
                    WHERE thscode IN ({ph_st}) AND date BETWEEN ? AND ?
                )
                SELECT thscode, trade_date, open, close, pc, amount,
                       CASE WHEN pc > 0 THEN (close / pc - 1.0) * 100.0 ELSE NULL END AS ret,
                       CASE WHEN open > 0 THEN (close / open - 1.0) * 100.0 ELSE NULL END AS oc_ret
                FROM d
                ORDER BY thscode, trade_date
                """,
                [*all_stocks, st_sql_start, eff_end],
            ).fetchdf()
            st_df["trade_date"] = pd.to_datetime(st_df["trade_date"])
        else:
            st_df = pd.DataFrame(columns=["thscode", "trade_date", "open", "close", "pc", "amount", "ret", "oc_ret"])

        if not st_df.empty:
            ph_st = ",".join("?" for _ in all_stocks)
            margin_df = db.conn.execute(
                f"""
                SELECT thscode, trade_date, rzye, rzmre, rzche
                FROM raw_stock_margin_daily
                WHERE thscode IN ({ph_st}) AND trade_date BETWEEN ? AND ?
                ORDER BY thscode, trade_date
                """,
                [*all_stocks, warmup_start - timedelta(days=120), eff_end],
            ).fetchdf()
            if not margin_df.empty:
                margin_df["trade_date"] = pd.to_datetime(margin_df["trade_date"])
                st_df = st_df.merge(margin_df, on=["thscode", "trade_date"], how="left")
            else:
                st_df["rzye"] = np.nan
                st_df["rzmre"] = np.nan
                st_df["rzche"] = np.nan

            st_df["rz_buy_ratio"] = np.where(
                (st_df["amount"] > 0) & st_df["rzmre"].notna(),
                st_df["rzmre"] / st_df["amount"],
                np.nan,
            )
            st_df.loc[st_df["rz_buy_ratio"] > 0.95, "rz_buy_ratio"] = np.nan

            st_df = st_df.sort_values(["thscode", "trade_date"]).reset_index(drop=True)
            g_st = st_df.groupby("thscode", group_keys=False)
            rz_ma60 = g_st["rz_buy_ratio"].transform(lambda s: s.shift(1).rolling(60, min_periods=20).mean())
            rz_sd60 = g_st["rz_buy_ratio"].transform(lambda s: s.shift(1).rolling(60, min_periods=20).std())
            st_df["rz_ratio_z"] = (st_df["rz_buy_ratio"] - rz_ma60) / rz_sd60.replace(0, np.nan)
            st_df["rz_bal_chg5d"] = g_st["rzye"].transform(lambda s: (s / s.shift(5) - 1.0) * 100.0)
            st_df["rz_bal_z"] = g_st["rz_bal_chg5d"].transform(
                lambda s: (s - s.shift(1).rolling(60, min_periods=20).mean())
                / s.shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)
            )
            st_lookup = st_df.set_index(["thscode", "trade_date"])[
                ["close", "ret", "oc_ret", "amount", "rz_ratio_z", "rz_bal_z"]
            ]
            st_close_by_code = {c: grp.set_index("trade_date")["close"] for c, grp in st_df.groupby("thscode")}

    # 4. 逐只 ETF 计算三阶段特征与分档
    out_records: list[tuple[Any, ...]] = []
    # 同时记录每个 (trade_date, stock_code) 命中了哪些活跃 ETF 的前十重仓（写入 calc_l3_decliner_top50_daily）
    stock_hit_etfs: dict[tuple[pd.Timestamp, str], list[dict[str, str]]] = {}

    eff_start_ts = pd.Timestamp(eff_start)
    eff_end_ts = pd.Timestamp(eff_end)

    for _, prow in pool_df.iterrows():
        ec = str(prow["thscode"])
        ename = str(prow["name"])
        egrp = str(prow["sector_group"])

        df = prices_df[prices_df["thscode"] == ec].sort_values("trade_date").copy()
        if df.empty:
            continue

        if not nav_df.empty:
            nav_sub = nav_df[nav_df["thscode"] == ec][["trade_date", "unit_nav", "adj_nav"]]
            df = df.merge(nav_sub, on="trade_date", how="left")
        else:
            df["unit_nav"] = np.nan
            df["adj_nav"] = np.nan

        if not shares_clean_df.empty:
            sh_sub = shares_clean_df[shares_clean_df["thscode"] == ec][
                ["trade_date", "raw_shares", "adj_sh_chg_1d", "is_anomaly"]
            ]
            df = df.merge(sh_sub, on="trade_date", how="left")
        else:
            df["raw_shares"] = np.nan
            df["adj_sh_chg_1d"] = np.nan
            df["is_anomaly"] = False

        if not mkt_df.empty:
            df = df.merge(mkt_df, on="trade_date", how="left")
        else:
            df["mkt_breadth"] = np.nan
            df["mkt_trin"] = np.nan

        if not macro_df.empty:
            df = pd.merge_asof(
                df.sort_values("trade_date"),
                macro_df.sort_values("trade_date"),
                on="trade_date",
                direction="backward",
            )
        else:
            df["macro_gate_mode"] = "nonbull_tight"
            df["l1_regime"] = None
            df["hs300_pe_pct_5y"] = np.nan
            df["hs300_regime"] = "chop_range"
            df["hsi_structure"] = None
            df["l2_etf_rating"] = None
            df["l2_etf_rate5"] = np.nan

        df = df.sort_values("trade_date").reset_index(drop=True)

        # Stage 1 价格与量能因果特征
        df["ma20"] = df["close"].rolling(20, min_periods=15).mean()
        df["ma60"] = df["close"].rolling(60, min_periods=40).mean()
        df["ma_bull_aligned"] = (df["close"] > df["ma20"]) & (df["ma20"] > df["ma60"])
        df["ret_1d"] = (df["close"] / df["close"].shift(1) - 1.0) * 100.0
        df["ret_m1"] = df["ret_1d"].shift(1)
        df["ret5"] = (df["close"] / df["close"].shift(5) - 1.0) * 100.0
        df["ret10"] = (df["close"] / df["close"].shift(10) - 1.0) * 100.0
        df["ret20"] = (df["close"] / df["close"].shift(20) - 1.0) * 100.0
        df["oc_ret"] = np.where(df["open"] > 0, (df["close"] / df["open"] - 1.0) * 100.0, np.nan)

        df["vol20"] = df["ret_1d"].shift(1).rolling(20, min_periods=10).std()
        df["to_ma5"] = df["turnover"].shift(1).rolling(5, min_periods=3).mean()
        df["to_ma20"] = df["turnover"].shift(1).rolling(20, min_periods=10).mean()
        df["vr5"] = df["turnover"] / df["to_ma5"].replace(0, np.nan)
        df["vr20"] = df["turnover"] / df["to_ma20"].replace(0, np.nan)
        df["vr20_z"] = (
            df["vr20"] - df["vr20"].shift(1).rolling(60, min_periods=20).mean()
        ) / df["vr20"].shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)

        df["ret5_z"] = df["ret5"] / (df["vol20"] * math.sqrt(5.0)).replace(0, np.nan)
        df["ret10_z"] = df["ret10"] / (df["vol20"] * math.sqrt(10.0)).replace(0, np.nan)
        df["ret20_pct120"] = df["ret20"].rolling(120, min_periods=40).apply(
            lambda x: float((x[:-1] < x[-1]).mean()) if len(x) > 1 else np.nan,
            raw=True,
        )

        # Stage 2 份额与溢价率特征（已做拆合股清洗与 >30% Fail-Closed 屏蔽）
        adj_sh = df["adj_sh_chg_1d"].astype(float)
        df["sh_chg_1d"] = adj_sh * 100.0
        df["sh_chg_2d"] = ((1.0 + adj_sh).rolling(2).apply(np.prod, raw=True) - 1.0) * 100.0
        df["sh_chg_5d"] = ((1.0 + adj_sh).rolling(5).apply(np.prod, raw=True) - 1.0) * 100.0
        df["sh_2d_z"] = (
            df["sh_chg_2d"] - df["sh_chg_2d"].shift(1).rolling(60, min_periods=20).mean()
        ) / df["sh_chg_2d"].shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)
        df["sh_5d_z"] = (
            df["sh_chg_5d"] - df["sh_chg_5d"].shift(1).rolling(60, min_periods=20).mean()
        ) / df["sh_chg_5d"].shift(1).rolling(60, min_periods=20).std().replace(0, np.nan)

        raw_prem = np.where(
            (df["unit_nav"] > 0) & df["close"].notna(),
            (df["close"] / df["unit_nav"] - 1.0) * 100.0,
            np.nan,
        )
        df["prem_pct"] = np.where(np.abs(raw_prem) < 3.0, raw_prem, np.nan)
        adj_nav_ret = (df["adj_nav"] / df["adj_nav"].shift(1) - 1.0) * 100.0
        df["prem_chg_1d"] = df["ret_1d"] - adj_nav_ret

        # 预构建该 ETF 的零前视季报重仓快照
        hq_etf = holdings_df[holdings_df["etf_code"] == ec].sort_values(["effective_date", "rank"]) if not holdings_df.empty else pd.DataFrame()
        eff_dates = sorted(hq_etf["effective_date"].unique()) if not hq_etf.empty else []
        snap_by_eff: dict[pd.Timestamp, list[tuple[str, str, float, float, int, str, str]]] = {}
        for ed in eff_dates:
            sub_h = hq_etf[hq_etf["effective_date"] == ed].sort_values("rank").head(10)
            q_end = sub_h["report_end"].iloc[0]
            q_end_str = q_end.strftime("%Y-%m-%d")
            ed_str = pd.Timestamp(ed).strftime("%Y-%m-%d")
            items: list[tuple[str, str, float, float, int, str, str]] = []
            for _, hr in sub_h.iterrows():
                sc = str(hr["stock_code"])
                sn = str(hr["stock_name"] or stock_name_map.get(sc, sc))
                bwt = float(hr["hold_ratio"])
                c_ser = st_close_by_code.get(sc)
                q_close = np.nan
                if c_ser is not None:
                    prior = c_ser.loc[:q_end]
                    if len(prior):
                        q_close = float(prior.iloc[-1])
                items.append((sc, sn, bwt, q_close, int(hr["rank"]), q_end_str, ed_str))
            snap_by_eff[ed] = items

        # 逐日计算重仓龙头、两融与跌股穿透（覆盖 eff_start 前 2 个交易日以便计算 top2_wret_m1）
        calc_mask = df["trade_date"] >= (eff_start_ts - timedelta(days=10))
        calc_indices = df.index[calc_mask].tolist()
        prev_dates = df["trade_date"].shift(1)

        top10_wt_col = np.full(len(df), np.nan)
        top2_wret_col = np.full(len(df), np.nan)
        top10_eqret_col = np.full(len(df), np.nan)
        top2_oc_col = np.full(len(df), np.nan)
        top4_rz_z_col = np.full(len(df), np.nan)
        top4_rz_bal_z_col = np.full(len(df), np.nan)
        top10_f50_wt_col = np.full(len(df), np.nan)
        top10_f50_cnt_col = np.full(len(df), np.nan)
        top2_in_f50_col = np.full(len(df), np.nan)
        holdings_json_by_idx: dict[int, str] = {}

        for idx in calc_indices:
            td = df.at[idx, "trade_date"]
            ptd = prev_dates.iloc[idx]
            active_ed = None
            for ed in eff_dates:
                if ed <= td:
                    active_ed = ed
                else:
                    break
            if active_ed is None or st_lookup is None:
                continue

            items = snap_by_eff[active_ed]
            fall50 = top50_map.get(td, set())
            vals: list[tuple[str, str, float, float, int, str, str, Any]] = []
            for sc, sn, bwt, qc, rk, q_end_str, ed_str in items:
                if td >= eff_start_ts and td <= eff_end_ts:
                    stock_hit_etfs.setdefault((td, sc), []).append({"thscode": ec, "name": ename})
                try:
                    sr = st_lookup.loc[(sc, td)]
                except KeyError:
                    continue
                w = bwt
                if pd.notna(ptd) and pd.notna(qc) and qc > 0:
                    c_ser = st_close_by_code.get(sc)
                    if c_ser is not None and ptd in c_ser.index:
                        w = bwt * (float(c_ser.loc[ptd]) / qc)
                vals.append((sc, sn, w, bwt, rk, q_end_str, ed_str, sr))

            if len(vals) < 4:
                continue

            vals.sort(key=lambda x: x[2], reverse=True)
            t10_bwt = sum(x[3] for x in vals)
            t10_w = sum(x[2] for x in vals)

            def _wavg(sub_v: list[Any], field: str) -> float:
                pairs = [(float(x[7][field]), x[2]) for x in sub_v if pd.notna(x[7][field])]
                if not pairs:
                    return np.nan
                sw = sum(w for _, w in pairs)
                return sum(v * w for v, w in pairs) / sw if sw > 0 else np.nan

            eq_rets = [float(x[7]["ret"]) for x in vals if pd.notna(x[7]["ret"])]
            top10_wt_col[idx] = t10_bwt
            top2_wret_col[idx] = _wavg(vals[:2], "ret")
            top10_eqret_col[idx] = float(np.mean(eq_rets)) if eq_rets else np.nan
            top2_oc_col[idx] = _wavg(vals[:2], "oc_ret")
            top4_rz_z_col[idx] = _wavg(vals[:4], "rz_ratio_z")
            top4_rz_bal_z_col[idx] = _wavg(vals[:4], "rz_bal_z")
            top10_f50_wt_col[idx] = (sum(x[2] for x in vals if x[0] in fall50) / t10_w) if t10_w > 0 else 0.0
            top10_f50_cnt_col[idx] = float(sum(1 for x in vals if x[0] in fall50))
            top2_in_f50_col[idx] = float(sum(1 for x in vals[:2] if x[0] in fall50))

            if eff_start_ts <= td <= eff_end_ts:
                h_payload = [
                    {
                        "stock_code": sc,
                        "stock_name": sn,
                        "rank": rk,
                        "report_end": q_end_str,
                        "effective_date": ed_str,
                        "hold_ratio": round(bwt, 2),
                        "drifted_weight": round(w, 2),
                        "ret_1d": _safe_float(sr["ret"], 2),
                        "oc_ret": _safe_float(sr["oc_ret"], 2),
                        "amount_yi": _safe_float(float(sr["amount"]) / 1e8 if pd.notna(sr["amount"]) else None, 2),
                        "rz_bal_z": _safe_float(sr["rz_bal_z"], 2),
                        "in_fall50": sc in fall50,
                    }
                    for sc, sn, w, bwt, rk, q_end_str, ed_str, sr in vals
                ]
                holdings_json_by_idx[idx] = json.dumps(h_payload, ensure_ascii=False)

        df["top10_wt"] = top10_wt_col
        df["top2_wret"] = top2_wret_col
        df["top10_eqret"] = top10_eqret_col
        df["top2_oc"] = top2_oc_col
        df["top4_rz_z"] = top4_rz_z_col
        df["top4_rz_bal_z"] = top4_rz_bal_z_col
        df["top10_fall50_wt"] = top10_f50_wt_col
        df["top10_fall50_cnt"] = top10_f50_cnt_col
        df["top2_in_fall50"] = top2_in_f50_col
        df["top2_wret_m1"] = df["top2_wret"].shift(1)
        df["oc_ret_m1"] = df["oc_ret"].shift(1)

        # 生成目标区间内的三阶段因子与分档
        for idx in calc_indices:
            td = df.at[idx, "trade_date"]
            if td < eff_start_ts or td > eff_end_ts:
                continue

            r = df.iloc[idx]
            close_v = _safe_float(r["close"], 4)
            ret1 = _safe_float(r["ret_1d"], 3)
            ret_m1 = _safe_float(r["ret_m1"], 3)
            oc_ret = _safe_float(r["oc_ret"], 3)
            oc_m1 = _safe_float(r["oc_ret_m1"], 3)
            vol20 = _safe_float(r["vol20"], 4)
            vr5 = _safe_float(r["vr5"], 3)
            vr20 = _safe_float(r["vr20"], 3)
            vr20_z = _safe_float(r["vr20_z"], 3)
            ret5_z = _safe_float(r["ret5_z"], 3)
            ret10_z = _safe_float(r["ret10_z"], 3)
            ret20_p120 = _safe_float(r["ret20_pct120"], 4)

            mkt_br = _safe_float(r["mkt_breadth"], 4)
            mkt_tr = _safe_float(r["mkt_trin"], 4)

            t10_wt = _safe_float(r["top10_wt"], 2)
            t2_wret = _safe_float(r["top2_wret"], 3)
            t2_wret_m1 = _safe_float(r["top2_wret_m1"], 3)
            t10_eq = _safe_float(r["top10_eqret"], 3)
            t2_oc = _safe_float(r["top2_oc"], 3)
            f50_cnt = int(r["top10_fall50_cnt"]) if pd.notna(r["top10_fall50_cnt"]) else None
            f50_wt = _safe_float(r["top10_fall50_wt"], 4)
            t2_f50 = int(r["top2_in_fall50"]) if pd.notna(r["top2_in_fall50"]) else 0

            # Stage 1 因子 (16:30)
            f1 = bool(
                (ret5_z is not None and ret5_z >= 0.75)
                or (ret20_p120 is not None and ret20_p120 >= 0.75)
                or (ret10_z is not None and ret10_z >= 0.85)
            )
            f2 = bool(
                t2_wret is not None
                and t2_wret < -0.25
                and (
                    (mkt_br is not None and mkt_br >= 0.55)
                    or (t10_eq is not None and (t2_wret - t10_eq) <= -0.8)
                    or (ret1 is not None and (t2_wret - ret1) <= -0.6)
                    or (t2_wret_m1 is not None and t2_wret_m1 < -0.5 and t2_oc is not None and t2_oc < -0.5)
                )
            )
            prior_bear = bool(
                vol20 is not None
                and (
                    (ret_m1 is not None and ret_m1 <= -0.8 * vol20)
                    or (oc_m1 is not None and oc_m1 <= -0.9 * vol20)
                )
            )
            weak_bounce = bool(
                prior_bear
                and ret1 is not None
                and ret_m1 is not None
                and vr5 is not None
                and (-0.3 <= ret1 <= abs(ret_m1) * 0.85)
                and (vr5 <= 0.78)
            )
            high_vol_stall = bool(
                vr20 is not None
                and oc_ret is not None
                and vol20 is not None
                and (vr20 >= 1.35)
                and (oc_ret <= -0.75 * vol20)
            )
            f3 = weak_bounce or high_vol_stall
            f5b = bool(
                (mkt_tr is not None and f50_wt is not None and mkt_tr >= 1.35 and f50_wt >= 0.18)
                or (t2_f50 >= 1 and mkt_br is not None and mkt_br >= 0.55)
                or (f50_cnt is not None and f50_cnt >= 3)
            )
            score_t0 = int(f1) + int(f2) + int(f3) + int(f5b)

            # Stage 2 因子 (21:30 晚间清算)
            sh1 = _safe_float(r["sh_chg_1d"], 3)
            sh2 = _safe_float(r["sh_chg_2d"], 3)
            sh5 = _safe_float(r["sh_chg_5d"], 3)
            sh2z = _safe_float(r["sh_2d_z"], 3)
            sh5z = _safe_float(r["sh_5d_z"], 3)
            prem_pct = _safe_float(r["prem_pct"], 3)
            prem_chg = _safe_float(r["prem_chg_1d"], 3)

            c_vol = bool(vr20 is not None and vr20 >= vr20_thresh)
            c_sh_in = bool(sh5 is not None and sh5z is not None and sh5 >= sh5d_pct_thresh and sh5z >= sh5d_z_thresh)
            c_prem_surge = bool(prem_chg is not None and prem_chg >= prem_chg_thresh)
            crowd_no_rz_score = int(c_vol) + int(c_sh_in) + int(c_prem_surge)

            not_deep_disc = prem_pct is None or prem_pct > -0.25
            redemp_up = bool(
                ret1 is not None
                and ret1 >= -0.3
                and not_deep_disc
                and sh1 is not None
                and sh1 <= -0.35
                and sh2 is not None
                and sh2 <= -0.75
            )
            redemp_heavy = bool(
                not_deep_disc
                and sh2 is not None
                and sh2 <= -1.5
                and sh2z is not None
                and sh2z <= -1.0
                and sh1 is not None
                and sh1 <= -0.25
            )
            f4 = redemp_up or redemp_heavy

            # Stage 3 因子 (08:50 盘前终审)
            t4_rz_z = _safe_float(r["top4_rz_z"], 3)
            t4_rz_bal_z = _safe_float(r["top4_rz_bal_z"], 3)
            c_rz_bal = bool(t4_rz_bal_z is not None and t4_rz_bal_z >= rz_bal_z_thresh)
            f5a = bool(
                (t4_rz_z is not None and t4_rz_z >= 0.8)
                or (t4_rz_bal_z is not None and t4_rz_bal_z >= rz_bal_z_thresh)
            )
            score_preopen = score_t0 + int(f4) + int(f5a)

            # Fail-Closed 完备度判定（严禁借用前一日份额/两融填补今日）
            has_shares_t = sh1 is not None and sh5z is not None
            has_margin_t = t4_rz_bal_z is not None
            if has_shares_t and has_margin_t:
                data_comp = "full_complete"
                row_stage = "t1_preopen"
            elif has_shares_t:
                data_comp = "evening_no_margin"
                row_stage = "t0_evening"
            else:
                data_comp = "partial_pv"
                row_stage = "t0_close"

            oc_z = (oc_ret / vol20) if (oc_ret is not None and vol20 is not None and vol20 > 0) else None
            if data_comp == "full_complete" and vr20_z is not None and oc_z is not None:
                cz_raw = (
                    max(-3.0, min(3.0, vr20_z))
                    + max(-3.0, min(3.0, sh5z))
                    + max(-3.0, min(3.0, t4_rz_bal_z))
                    + max(-3.0, min(3.0, oc_z))
                ) / 4.0
                crowd_z = round(cz_raw, 3)
            else:
                crowd_z = None

            gate_mode = str(r["macro_gate_mode"]) if pd.notna(r["macro_gate_mode"]) else "nonbull_tight"
            l1_reg = str(r["l1_regime"]) if pd.notna(r["l1_regime"]) else None
            pe5y = _safe_float(r["hs300_pe_pct_5y"], 4)
            hs_reg = str(r["hs300_regime"]) if pd.notna(r["hs300_regime"]) else None
            hsi_st = str(r["hsi_structure"]) if pd.notna(r["hsi_structure"]) else None
            l2_etf_rat = str(r["l2_etf_rating"]) if pd.notna(r["l2_etf_rating"]) else None
            l2_etf_r5 = _safe_float(r["l2_etf_rate5"], 4)
            ma_bull = bool(r["ma_bull_aligned"]) if pd.notna(r["ma_bull_aligned"]) else False

            alert_lvl, alert_lbl = classify_sector_alert(
                macro_gate_mode=gate_mode,
                data_completeness=data_comp,
                crowd_z=crowd_z,
                crowd_no_rz_score=crowd_no_rz_score,
                score_t0=score_t0,
                score_preopen=score_preopen,
                c_vol=c_vol,
                ret_1d=ret1,
                top10_fall50_cnt=f50_cnt,
                hs300_regime=hs_reg,
                l1_regime=l1_reg,
                l2_etf_rating=l2_etf_rat,
                ma_bull_aligned=ma_bull,
                top2_wret=t2_wret,
                top4_rz_bal_z=t4_rz_bal_z,
                crowd_z_orange=crowd_z_orange,
                crowd_z_red=crowd_z_red,
                pullback_ret_thresh=pullback_ret_thresh,
                pullback_combo_ret_thresh=pullback_combo_ret_thresh,
                pullback_combo_fall50_cnt=pullback_combo_fall50_cnt,
                uptrend_crowd_z_max=uptrend_crowd_z_max,
                uptrend_rz_bal_z_max=uptrend_rz_bal_z_max,
                uptrend_top2_wret_min=uptrend_top2_wret_min,
            )

            rationale = _build_rationale(
                {
                    "macro_gate_mode": gate_mode,
                    "l1_regime": l1_reg,
                    "alert_level": alert_lvl,
                    "data_completeness": data_comp,
                    "crowd_z": crowd_z,
                    "crowd_no_rz_score": crowd_no_rz_score,
                    "score_t0": score_t0,
                    "score_preopen": score_preopen,
                    "vr20": vr20,
                    "vol20": vol20,
                    "ret_1d": ret1,
                    "top2_wret": t2_wret,
                    "mkt_breadth": mkt_br,
                    "l2_etf_rate5": l2_etf_r5,
                    "cold_crowd_z_thresh": cold_crowd_z_thresh,
                    "sh_chg_1d": sh1,
                    "sh_chg_5d": sh5,
                    "sh_5d_z": sh5z,
                    "c_sh_in": c_sh_in,
                    "prem_chg_1d": prem_chg,
                    "c_prem_surge": c_prem_surge,
                    "top4_rz_bal_z": t4_rz_bal_z,
                    "c_rz_bal": c_rz_bal,
                    "f4_redeem": f4,
                    "top10_fall50_cnt": f50_cnt,
                }
            )

            out_records.append(
                (
                    td.date(),
                    ec,
                    ename,
                    egrp,
                    gate_mode,
                    l1_reg,
                    pe5y,
                    hs_reg,
                    hsi_st,
                    close_v,
                    ret1,
                    oc_ret,
                    vol20,
                    vr20,
                    vr20_z,
                    t10_wt,
                    t2_wret,
                    t2_oc,
                    f50_cnt,
                    f50_wt,
                    f1,
                    f2,
                    f3,
                    f5b,
                    score_t0,
                    sh1,
                    sh2,
                    sh5,
                    sh5z,
                    prem_pct,
                    prem_chg,
                    c_vol,
                    c_sh_in,
                    c_prem_surge,
                    crowd_no_rz_score,
                    f4,
                    t4_rz_z,
                    t4_rz_bal_z,
                    c_rz_bal,
                    f5a,
                    crowd_z,
                    score_preopen,
                    row_stage,
                    data_comp,
                    alert_lvl,
                    alert_lbl,
                    rationale,
                    holdings_json_by_idx.get(idx),
                    CALC_VERSION,
                )
            )

    # 5. 构建全 A 跌股 Top50 穿透表落盘记录
    decliner_records: list[tuple[Any, ...]] = []
    if not top50_out_df.empty:
        for _, dr in top50_out_df.iterrows():
            td_ts = pd.Timestamp(dr["trade_date"])
            sc = str(dr["thscode"])
            raw_nm = dr.get("sym_name")
            nm = stock_name_map.get(sc) or (str(raw_nm).strip() if pd.notna(raw_nm) and str(raw_nm).strip() else sc)
            hits = stock_hit_etfs.get((td_ts, sc), [])
            decliner_records.append(
                (
                    td_ts.date(),
                    int(dr["rank"]),
                    sc,
                    nm,
                    _safe_float(dr["ret_1d"], 2),
                    _safe_float(dr["oc_ret"], 2),
                    _safe_float(dr["amount_yi"], 2),
                    json.dumps(hits, ensure_ascii=False),
                )
            )

    # 6. 原子事务写入两张独立派生表
    db.conn.execute("BEGIN TRANSACTION")
    try:
        if out_records:
            db.conn.executemany(
                """
                INSERT INTO calc_sector_radar_daily (
                    trade_date, thscode, name, sector_group,
                    macro_gate_mode, l1_regime, hs300_pe_pct_5y, hs300_regime, hsi_structure,
                    close, ret_1d, oc_ret, vol20, vr20, vr20_z,
                    top10_wt, top2_wret, top2_oc, top10_fall50_cnt, top10_fall50_wt,
                    f1_crowd, f2_leader, f3_exhaust, f5b_l3_pen, score_t0,
                    sh_chg_1d, sh_chg_2d, sh_chg_5d, sh_5d_z, prem_pct, prem_chg_1d,
                    c_vol, c_sh_in, c_prem_surge, crowd_no_rz_score, f4_redeem,
                    top4_rz_z, top4_rz_bal_z, c_rz_bal, f5a_margin, crowd_z, score_preopen,
                    stage, data_completeness, alert_level, alert_label, rationale,
                    top_holdings_json, calc_version, calculated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP
                )
                ON CONFLICT (trade_date, thscode) DO UPDATE SET
                    name = EXCLUDED.name,
                    sector_group = EXCLUDED.sector_group,
                    macro_gate_mode = EXCLUDED.macro_gate_mode,
                    l1_regime = EXCLUDED.l1_regime,
                    hs300_pe_pct_5y = EXCLUDED.hs300_pe_pct_5y,
                    hs300_regime = EXCLUDED.hs300_regime,
                    hsi_structure = EXCLUDED.hsi_structure,
                    close = EXCLUDED.close,
                    ret_1d = EXCLUDED.ret_1d,
                    oc_ret = EXCLUDED.oc_ret,
                    vol20 = EXCLUDED.vol20,
                    vr20 = EXCLUDED.vr20,
                    vr20_z = EXCLUDED.vr20_z,
                    top10_wt = EXCLUDED.top10_wt,
                    top2_wret = EXCLUDED.top2_wret,
                    top2_oc = EXCLUDED.top2_oc,
                    top10_fall50_cnt = EXCLUDED.top10_fall50_cnt,
                    top10_fall50_wt = EXCLUDED.top10_fall50_wt,
                    f1_crowd = EXCLUDED.f1_crowd,
                    f2_leader = EXCLUDED.f2_leader,
                    f3_exhaust = EXCLUDED.f3_exhaust,
                    f5b_l3_pen = EXCLUDED.f5b_l3_pen,
                    score_t0 = EXCLUDED.score_t0,
                    sh_chg_1d = EXCLUDED.sh_chg_1d,
                    sh_chg_2d = EXCLUDED.sh_chg_2d,
                    sh_chg_5d = EXCLUDED.sh_chg_5d,
                    sh_5d_z = EXCLUDED.sh_5d_z,
                    prem_pct = EXCLUDED.prem_pct,
                    prem_chg_1d = EXCLUDED.prem_chg_1d,
                    c_vol = EXCLUDED.c_vol,
                    c_sh_in = EXCLUDED.c_sh_in,
                    c_prem_surge = EXCLUDED.c_prem_surge,
                    crowd_no_rz_score = EXCLUDED.crowd_no_rz_score,
                    f4_redeem = EXCLUDED.f4_redeem,
                    top4_rz_z = EXCLUDED.top4_rz_z,
                    top4_rz_bal_z = EXCLUDED.top4_rz_bal_z,
                    c_rz_bal = EXCLUDED.c_rz_bal,
                    f5a_margin = EXCLUDED.f5a_margin,
                    crowd_z = EXCLUDED.crowd_z,
                    score_preopen = EXCLUDED.score_preopen,
                    stage = EXCLUDED.stage,
                    data_completeness = EXCLUDED.data_completeness,
                    alert_level = EXCLUDED.alert_level,
                    alert_label = EXCLUDED.alert_label,
                    rationale = EXCLUDED.rationale,
                    top_holdings_json = EXCLUDED.top_holdings_json,
                    calc_version = EXCLUDED.calc_version,
                    calculated_at = EXCLUDED.calculated_at
                """,
                out_records,
            )

        if decliner_records:
            db.conn.executemany(
                """
                INSERT INTO calc_l3_decliner_top50_daily (
                    trade_date, rank, thscode, stock_name, ret_1d, oc_ret, amount_yi,
                    hit_etf_codes_json, calculated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (trade_date, rank) DO UPDATE SET
                    thscode = EXCLUDED.thscode,
                    stock_name = EXCLUDED.stock_name,
                    ret_1d = EXCLUDED.ret_1d,
                    oc_ret = EXCLUDED.oc_ret,
                    amount_yi = EXCLUDED.amount_yi,
                    hit_etf_codes_json = EXCLUDED.hit_etf_codes_json,
                    calculated_at = EXCLUDED.calculated_at
                """,
                decliner_records,
            )
        db.conn.execute("COMMIT")
    except Exception:
        db.conn.execute("ROLLBACK")
        raise

    # 汇总最新交易日状态
    min_dt = min((r[0] for r in out_records), default=None)
    max_dt = max((r[0] for r in out_records), default=None)
    latest_rows = [r for r in out_records if max_dt is not None and r[0] == max_dt]
    alert_counts: dict[str, int] = {}
    for r in latest_rows:
        lvl = str(r[44])
        alert_counts[lvl] = alert_counts.get(lvl, 0) + 1

    latest_stage = None
    latest_comp = None
    latest_gate = None
    if latest_rows:
        latest_gate = str(latest_rows[0][4])
        comps = [str(r[43]) for r in latest_rows]
        if all(c == "full_complete" for c in comps):
            latest_comp = "full_complete"
            latest_stage = "t1_preopen"
        elif any(c in ("full_complete", "evening_no_margin") for c in comps):
            latest_comp = "evening_no_margin" if not any(c == "full_complete" for c in comps) else "full_complete"
            latest_stage = "t0_evening" if latest_comp == "evening_no_margin" else "t1_preopen"
        else:
            latest_comp = "partial_pv"
            latest_stage = "t0_close"

    return SectorRadarSummary(
        rows_written=len(out_records),
        decliner_rows_written=len(decliner_records),
        etf_count=len(active_codes),
        min_date=min_dt,
        max_date=max_dt,
        latest_stage=latest_stage,
        latest_completeness=latest_comp,
        latest_macro_gate=latest_gate,
        alert_counts=alert_counts,
        elapsed_seconds=round(time.perf_counter() - t0, 2),
    )
