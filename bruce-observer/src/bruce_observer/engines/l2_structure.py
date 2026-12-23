"""L2 结构层三锚 + 三验证数据管线与双因子 ERP 拆解引擎（Slice 2.3）。

架构红线（docs/ARCHITECTURE.md 第 1、5.3、6.2 节）：
1. 严禁打分制：每个观察项仅允许输出 4 个枚举状态（`偏高` / `中性` / `偏低` / `N/A`），
   绝不产生任何数值分数；六项采用统一位置方向轴（`偏低` = 低位/便宜/托底/弱定价/逆向流入，
   `偏高` = 高位/贵/减持/强升水/资金撤离），保障 Slice 2.4 的 `>= 4/6 同向` 逻辑严格一致。
2. 【锚一】全市场估值位置：总市值 / TTM GDP（严格按 `published_at` 对齐防前视偏差）
   + 全 A 等权/中位 PE，同步输出 5Y & 10Y 混频去偏滚动分位并显式标注窗口差异。
3. 【锚二】股债利差 ERP：`100 / 全A加权PE - 中债10Y(%)`，滚动 `均值 ± 2σ` 轨（混频去偏）：
   - 严格上穿 `+2σ` → `偏低`（股票相对债券极端便宜）；
   - 严格跌穿 `-2σ` → `偏高`（债券更具吸引力，股票相对偏贵）；
   - 轨内 `[-2σ, +2σ]` → 强制 `中性`（噪音区间严禁下结论）；
   - 强制输出精确双因子拆解：`ey_contribution_pp + bond_contribution_pp == erp_pct - erp_mean_pct`，
     当低利率分母贡献主导时显式提醒警惕分母失真。
4. 【锚三】国家队稳定资金（汇金 + 证金）：严禁使用市值或持股家数判增减！
   计算同标的交集持股数量环比与 4 季变动、按股数加权的占总股本比例，并在披露家数骤降时
   显式触发 `coverage_drop_warning` 防止“挤出前十大”伪减仓失真；标注法定披露截止日滞后。
5. 【验证二】19 只宽基 ETF 份额变化速率初版：坚决不看成交量！
   清洗拆分（显式 `split_adj_factor` + 自动拆分比检测）与联接转换单日异常跳变，
   确保“1 拆 2 份额翻倍不产生虚假净流入”；文案严格区隔“接近历史低/高位区 ≠ 已见底/顶”。
6. 【验证三】恒生指数 & 恒生科技中期趋势：只看香港（60D/120D 均线与前高低位结构），
   显式标注“外部风险偏好验证器，非因果关系”。
"""

from __future__ import annotations

import math
import statistics
import time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from bruce_observer.config import AppConfig, L2Settings, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_futures_basis import FuturesBasisCalcSummary, compute_l2_if_basis

VALID_L2_RATINGS: frozenset[str] = frozenset({"偏高", "中性", "偏低", "N/A"})

# 常见 ETF 份额拆分/合并比例（用于自动检测未标注拆分事件，防虚假净流入）
STANDARD_ETF_SPLIT_RATIOS: tuple[float, ...] = (
    2.0,
    3.0,
    4.0,
    5.0,
    1.5,
    0.5,
    1.0 / 3.0,
    0.25,
    0.2,
)


@dataclass(frozen=True)
class PillarCalcSummary:
    pillar_key: str
    rows_written: int
    min_date: date | None
    max_date: date | None
    latest_rating: str | None
    latest_summary: str | None


@dataclass(frozen=True)
class L2StructureCalcSummary:
    valuation: PillarCalcSummary
    erp: PillarCalcSummary
    national_team: PillarCalcSummary
    if_basis: FuturesBasisCalcSummary
    etf_flow: PillarCalcSummary
    hk_trend: PillarCalcSummary
    elapsed_seconds: float


@dataclass(frozen=True)
class ErpEvalResult:
    earnings_yield_pct: float
    cn_10y_cgb_pct: float
    erp_pct: float
    rolling_window_years: int
    erp_mean_pct: float | None
    erp_std_pct: float | None
    erp_upper_2sigma_pct: float | None
    erp_lower_2sigma_pct: float | None
    erp_zscore: float | None
    ey_contribution_pp: float | None
    bond_contribution_pp: float | None
    dominant_driver: str
    band_position: str
    rating: str
    rationale: str


@dataclass(frozen=True)
class NationalTeamHoldingRecord:
    """国家队单季单标的持仓输入（刻意剔除 market_value_cny，物理杜绝按市值判增减）。"""

    report_period: date
    disclosure_deadline: date
    holder_group: str
    thscode: str
    shares_held: int
    pct_total_shares: float | None


@dataclass(frozen=True)
class NationalTeamQuarterResult:
    report_period: date
    disclosure_deadline: date
    huijin_shares: int
    csf_shares: int
    total_shares: int
    huijin_stock_count: int
    csf_stock_count: int
    total_stock_count: int
    weighted_pct_total_shares: float | None
    common_stock_count: int | None
    common_shares_qoq_pct: float | None
    total_shares_qoq_pct: float | None
    common_shares_4q_pct: float | None
    consecutive_increase_quarters: int
    consecutive_decrease_quarters: int
    coverage_drop_warning: bool
    rating: str
    rationale: str


@dataclass(frozen=True)
class EtfShareRawRow:
    thscode: str
    trade_date: date
    raw_shares: float
    split_adj_factor: float = 1.0
    nav: float | None = None


@dataclass(frozen=True)
class EtfShareCleanedRow:
    thscode: str
    trade_date: date
    raw_shares: float
    split_adj_factor: float
    adjusted_shares: float
    daily_change_rate: float | None
    is_anomaly_flagged: bool
    anomaly_reason: str | None
    exclude_from_pool_rate: bool


# ----------------------------------------------------------------------
# 公共时间序列与混频去偏工具
# ----------------------------------------------------------------------


class _SeriesIndex:
    __slots__ = ("dates", "values")

    def __init__(self, pairs: list[tuple[date, float]]) -> None:
        cleaned = sorted(
            (
                (d, float(v))
                for d, v in pairs
                if d is not None and v is not None and math.isfinite(float(v))
            ),
            key=lambda x: x[0],
        )
        dedup_d: list[date] = []
        dedup_v: list[float] = []
        for d, v in cleaned:
            if dedup_d and dedup_d[-1] == d:
                dedup_v[-1] = v
            else:
                dedup_d.append(d)
                dedup_v.append(v)
        self.dates = dedup_d
        self.values = dedup_v

    def latest_as_of(self, as_of_date: date, max_carry_days: int) -> tuple[date, float, int] | None:
        if not self.dates:
            return None
        idx = bisect_right(self.dates, as_of_date) - 1
        if idx < 0:
            return None
        obs_dt = self.dates[idx]
        if (as_of_date - obs_dt).days > max_carry_days:
            return None
        return obs_dt, self.values[idx], idx


def _normalize_mixed_frequency(pairs: list[tuple[date, Any]]) -> list[tuple[date, Any]]:
    """若窗口内中位采样间隔 > 5 天（历史月频+近期日频混频），按自然月取末值等权归并。"""
    if len(pairs) < 2:
        return pairs
    gaps = [
        (pairs[i][0] - pairs[i - 1][0]).days
        for i in range(1, len(pairs))
        if (pairs[i][0] - pairs[i - 1][0]).days > 0
    ]
    if gaps and statistics.median(gaps) > 5.0:
        monthly: dict[tuple[int, int], tuple[date, Any]] = {}
        for d, payload in pairs:
            monthly[(d.year, d.month)] = (d, payload)
        return [monthly[k] for k in sorted(monthly)]
    return pairs


def compute_rolling_percentile_debiased(
    dates: list[date],
    values: list[float],
    as_of_date: date,
    years: int,
    *,
    min_coverage_ratio: float = 0.80,
    max_carry_days: int = 45,
) -> float | None:
    """计算近 N 年滚动经验分位（`[0.0, 1.0]`），自动对月/日混频样本等权去偏。"""
    if not dates or len(dates) != len(values):
        return None
    end_idx = bisect_right(dates, as_of_date) - 1
    if end_idx < 0 or (as_of_date - dates[end_idx]).days > max_carry_days:
        return None
    cur_val = values[end_idx]
    if not math.isfinite(cur_val) or cur_val <= 0:
        return None

    win_start = as_of_date - timedelta(days=round(years * 365.25))
    start_idx = bisect_right(dates, win_start - timedelta(days=1))
    raw_pairs = [
        (dates[i], values[i])
        for i in range(start_idx, end_idx + 1)
        if math.isfinite(values[i]) and values[i] > 0
    ]
    if len(raw_pairs) < 12:
        return None
    if (as_of_date - raw_pairs[0][0]).days < int(years * 365 * min_coverage_ratio):
        return None

    uniform = _normalize_mixed_frequency(raw_pairs)
    sample = [v for _, v in uniform]
    n = len(sample)
    if n < 2:
        return None
    less = sum(1 for v in sample if v < cur_val)
    equal = sum(1 for v in sample if v == cur_val)
    pct = (less + 0.5 * max(equal - 1, 0)) / float(n - 1)
    return max(0.0, min(1.0, pct))


# ----------------------------------------------------------------------
# 【锚一】全市场估值位置：总市值/TTM GDP + 全 A 等权/中位 PE
# ----------------------------------------------------------------------


def evaluate_valuation_position_rating(
    *,
    mktcap_to_gdp: float | None,
    mktcap_pct_5y: float | None,
    mktcap_pct_10y: float | None,
    pe_equal: float | None,
    pe_equal_pct_5y: float | None,
    pe_equal_pct_10y: float | None,
    pe_median: float | None,
    pe_median_pct_10y: float | None,
    gdp_obs_date: date | None,
    high_threshold: float = 0.70,
    low_threshold: float = 0.30,
) -> tuple[str, str, str]:
    """判定锚一（全市场估值位置）的 4 枚举评级、窗口标签与说明。"""
    p_mkt = mktcap_pct_10y if mktcap_pct_10y is not None else mktcap_pct_5y
    p_pe = pe_equal_pct_10y if pe_equal_pct_10y is not None else pe_equal_pct_5y

    if mktcap_pct_10y is not None or pe_equal_pct_10y is not None:
        window_label = "近10年为主/近5年并列"
    elif mktcap_pct_5y is not None or pe_equal_pct_5y is not None:
        window_label = "近5年(10Y样本不足)"
    else:
        window_label = "样本不足"

    valid_pcts = [p for p in (p_mkt, p_pe) if p is not None]
    if not valid_pcts:
        rating = "N/A"
    elif len(valid_pcts) == 2:
        hi_v, lo_v = max(valid_pcts), min(valid_pcts)
        if (lo_v >= high_threshold) or (hi_v >= 0.80 and lo_v >= 0.55):
            rating = "偏高"
        elif (hi_v <= low_threshold) or (lo_v <= 0.20 and hi_v <= 0.45):
            rating = "偏低"
        else:
            rating = "中性"
    else:
        only_p = valid_pcts[0]
        if only_p >= high_threshold:
            rating = "偏高"
        elif only_p <= low_threshold:
            rating = "偏低"
        else:
            rating = "中性"

    parts: list[str] = []
    if mktcap_to_gdp is not None:
        gdp_tag = f"GDP截点{gdp_obs_date}" if gdp_obs_date else "GDP截点N/A"
        p5_s = f"5Y:{mktcap_pct_5y * 100:.1f}%" if mktcap_pct_5y is not None else "5Y:N/A"
        p10_s = f"10Y:{mktcap_pct_10y * 100:.1f}%" if mktcap_pct_10y is not None else "10Y:N/A"
        parts.append(f"总市值/GDP={mktcap_to_gdp * 100:.1f}%({p5_s}, {p10_s}, {gdp_tag})")
    else:
        parts.append("总市值/GDP=N/A")

    if pe_equal is not None:
        e5_s = f"5Y:{pe_equal_pct_5y * 100:.1f}%" if pe_equal_pct_5y is not None else "5Y:N/A"
        e10_s = f"10Y:{pe_equal_pct_10y * 100:.1f}%" if pe_equal_pct_10y is not None else "10Y:N/A"
        med_s = (
            f"，中位PE={pe_median:.2f}"
            + (f"(10Y:{pe_median_pct_10y * 100:.1f}%)" if pe_median_pct_10y is not None else "")
            if pe_median is not None
            else ""
        )
        parts.append(f"全A等权PE={pe_equal:.2f}({e5_s}, {e10_s}{med_s})")
    else:
        parts.append("全A等权PE=N/A")

    # 若 5Y 与 10Y 分位差距显著（>= 20pp），显式提示方法论“窗口差异”防坑点
    window_diffs = []
    if mktcap_pct_5y is not None and mktcap_pct_10y is not None and abs(mktcap_pct_5y - mktcap_pct_10y) >= 0.20:
        window_diffs.append("总市值/GDP")
    if pe_equal_pct_5y is not None and pe_equal_pct_10y is not None and abs(pe_equal_pct_5y - pe_equal_pct_10y) >= 0.20:
        window_diffs.append("等权PE")
    if window_diffs:
        parts.append(f"注意:{'/'.join(window_diffs)}近5Y与近10Y分位差异>=20pp")

    parts.append(f"窗口[{window_label}]→{rating}（仅作背景估值水位，不触发即时反转）")
    assert rating in VALID_L2_RATINGS
    return rating, window_label, "；".join(parts)


def compute_l2_valuation_position(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
) -> PillarCalcSummary:
    """计算并落盘【锚一】`calc_l2_valuation_position`。"""
    cfg = config or load_config()
    st = l2_settings or cfg.l2
    run_id = db.start_etl_run("calc_l2_valuation_position", "raw_macro_series")
    try:
        rows_raw = db.conn.execute(
            """
            SELECT series_id, obs_date, value, published_at
            FROM raw_macro_series
            WHERE series_id IN ('full_a_total_mktcap_yi', 'cn_gdp_ttm_yi', 'full_a_pe_equal', 'full_a_pe_median')
              AND value IS NOT NULL
            ORDER BY series_id, obs_date ASC
            """
        ).fetchall()

        mkt_pairs: list[tuple[date, float]] = []
        pe_eq_pairs: list[tuple[date, float]] = []
        pe_med_pairs: list[tuple[date, float]] = []
        gdp_records: list[tuple[date, date, float]] = []  # (available_date, obs_date, value)

        for sid, obs_dt, val, pub_at in rows_raw:
            fval = float(val)
            if not math.isfinite(fval) or fval <= 0:
                continue
            if sid == "full_a_total_mktcap_yi":
                mkt_pairs.append((obs_dt, fval))
            elif sid == "full_a_pe_equal":
                pe_eq_pairs.append((obs_dt, fval))
            elif sid == "full_a_pe_median":
                pe_med_pairs.append((obs_dt, fval))
            elif sid == "cn_gdp_ttm_yi":
                if isinstance(pub_at, datetime):
                    avail_dt = pub_at.date()
                elif isinstance(pub_at, date):
                    avail_dt = pub_at
                else:
                    avail_dt = obs_dt + timedelta(days=18)
                gdp_records.append((avail_dt, obs_dt, fval))

        gdp_records.sort(key=lambda x: (x[0], x[1]))
        gdp_avail_dates = [r[0] for r in gdp_records]

        mkt_idx = _SeriesIndex(mkt_pairs)
        pe_eq_idx = _SeriesIndex(pe_eq_pairs)
        pe_med_idx = _SeriesIndex(pe_med_pairs)

        # 第一遍：为每个有总市值的日期严格按 published_at <= dt 对齐 GDP 并算出总市值/GDP 序列
        ratio_dates: list[date] = []
        ratio_vals: list[float] = []
        ratio_meta: dict[date, tuple[float, float, date, float]] = {}

        for dt, mkt_val in zip(mkt_idx.dates, mkt_idx.values):
            g_pos = bisect_right(gdp_avail_dates, dt) - 1
            if g_pos >= 0:
                _, gdp_obs_dt, gdp_val = gdp_records[g_pos]
                ratio = mkt_val / gdp_val
                ratio_dates.append(dt)
                ratio_vals.append(ratio)
                ratio_meta[dt] = (mkt_val, gdp_val, gdp_obs_dt, ratio)

        ratio_idx = _SeriesIndex(list(zip(ratio_dates, ratio_vals)))

        target_dates = sorted(set(mkt_idx.dates) | set(pe_eq_idx.dates))
        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        out_rows: list[tuple[Any, ...]] = []

        for dt in target_dates:
            r_hit = ratio_idx.latest_as_of(dt, 45)
            if r_hit is not None:
                r_dt, ratio_val, _ = r_hit
                mkt_val, gdp_val, gdp_obs_dt, _ = ratio_meta[r_dt]
                mkt_pct_5y = compute_rolling_percentile_debiased(ratio_idx.dates, ratio_idx.values, dt, 5)
                mkt_pct_10y = compute_rolling_percentile_debiased(ratio_idx.dates, ratio_idx.values, dt, 10)
            else:
                mkt_hit = mkt_idx.latest_as_of(dt, 45)
                mkt_val = mkt_hit[1] if mkt_hit is not None else None
                gdp_val = None
                gdp_obs_dt = None
                ratio_val = None
                mkt_pct_5y = None
                mkt_pct_10y = None

            eq_hit = pe_eq_idx.latest_as_of(dt, 45)
            pe_eq_val = eq_hit[1] if eq_hit is not None else None
            pe_eq_pct_5y = (
                compute_rolling_percentile_debiased(pe_eq_idx.dates, pe_eq_idx.values, dt, 5)
                if pe_eq_val is not None
                else None
            )
            pe_eq_pct_10y = (
                compute_rolling_percentile_debiased(pe_eq_idx.dates, pe_eq_idx.values, dt, 10)
                if pe_eq_val is not None
                else None
            )

            med_hit = pe_med_idx.latest_as_of(dt, 45)
            pe_med_val = med_hit[1] if med_hit is not None else None
            pe_med_pct_5y = (
                compute_rolling_percentile_debiased(pe_med_idx.dates, pe_med_idx.values, dt, 5)
                if pe_med_val is not None
                else None
            )
            pe_med_pct_10y = (
                compute_rolling_percentile_debiased(pe_med_idx.dates, pe_med_idx.values, dt, 10)
                if pe_med_val is not None
                else None
            )

            rating, win_lbl, rationale = evaluate_valuation_position_rating(
                mktcap_to_gdp=ratio_val,
                mktcap_pct_5y=mkt_pct_5y,
                mktcap_pct_10y=mkt_pct_10y,
                pe_equal=pe_eq_val,
                pe_equal_pct_5y=pe_eq_pct_5y,
                pe_equal_pct_10y=pe_eq_pct_10y,
                pe_median=pe_med_val,
                pe_median_pct_10y=pe_med_pct_10y,
                gdp_obs_date=gdp_obs_dt,
                high_threshold=st.valuation_high_pct,
                low_threshold=st.valuation_low_pct,
            )

            out_rows.append(
                (
                    dt,
                    mkt_val,
                    gdp_val,
                    gdp_obs_dt,
                    ratio_val,
                    mkt_pct_5y,
                    mkt_pct_10y,
                    pe_eq_val,
                    pe_eq_pct_5y,
                    pe_eq_pct_10y,
                    pe_med_val,
                    pe_med_pct_5y,
                    pe_med_pct_10y,
                    rating,
                    win_lbl,
                    rationale,
                    now_ts,
                )
            )

        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM calc_l2_valuation_position")
            if out_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l2_valuation_position (
                        as_of_date, full_a_total_mktcap_yi, cn_gdp_ttm_yi, gdp_obs_date,
                        mktcap_to_gdp, mktcap_to_gdp_pct_5y, mktcap_to_gdp_pct_10y,
                        full_a_pe_equal, full_a_pe_equal_pct_5y, full_a_pe_equal_pct_10y,
                        full_a_pe_median, full_a_pe_median_pct_5y, full_a_pe_median_pct_10y,
                        rating, window_label, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    out_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = out_rows[0][0] if out_rows else None
        max_dt = out_rows[-1][0] if out_rows else None
        latest_rating = str(out_rows[-1][13]) if out_rows else None
        latest_rationale = str(out_rows[-1][15]) if out_rows else None

        db.finish_etl_run(run_id, status="success", rows_affected=len(out_rows), as_of_date=max_dt)
        return PillarCalcSummary(
            "anchor_1_valuation", len(out_rows), min_dt, max_dt, latest_rating, latest_rationale
        )
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


# ----------------------------------------------------------------------
# 【锚二】股债利差 ERP + 均值 ± 2σ 轨 + 盈利/利率双因子精确拆解
# ----------------------------------------------------------------------


def evaluate_erp_point(
    *,
    full_a_pe_cap: float,
    cn_10y_cgb_pct: float,
    window_samples: list[tuple[float, float, float]],  # [(ey_pct, bond_pct, erp_pct), ...]
    rolling_window_years: int,
    band_sigma: float = 2.0,
) -> ErpEvalResult:
    """单点股债利差 ERP 轨道判定与双因子精确拆解（纯函数，可直接单测）。

    核心红线：
    - `ERP = 100 / PE_cap - Y_10Y`（百分点）；
    - 上穿 `+2σ` → `偏低`（股票相对债券极端划算）；
    - 下穿 `-2σ` → `偏高`（债券更有吸引力，股票相对偏贵）；
    - 轨内 `[-2σ, +2σ]` → 强制 `中性`（严禁下结论）；
    - 精确满足：`ey_contribution_pp + bond_contribution_pp == erp_pct - erp_mean_pct`。
    """
    ey_pct = 100.0 / full_a_pe_cap
    erp_pct = ey_pct - cn_10y_cgb_pct

    if len(window_samples) < 12:
        return ErpEvalResult(
            earnings_yield_pct=ey_pct,
            cn_10y_cgb_pct=cn_10y_cgb_pct,
            erp_pct=erp_pct,
            rolling_window_years=rolling_window_years,
            erp_mean_pct=None,
            erp_std_pct=None,
            erp_upper_2sigma_pct=None,
            erp_lower_2sigma_pct=None,
            erp_zscore=None,
            ey_contribution_pp=None,
            bond_contribution_pp=None,
            dominant_driver="na",
            band_position="na",
            rating="N/A",
            rationale=f"ERP={erp_pct:.2f}%(EY={ey_pct:.2f}% - 10Y={cn_10y_cgb_pct:.2f}%)，滚动轨道样本不足 → N/A",
        )

    eys = [s[0] for s in window_samples]
    bonds = [s[1] for s in window_samples]
    erps = [s[2] for s in window_samples]

    ey_mean = statistics.fmean(eys)
    bond_mean = statistics.fmean(bonds)
    erp_mean = statistics.fmean(erps)
    erp_std = statistics.stdev(erps)

    if erp_std <= 1e-9:
        return ErpEvalResult(
            earnings_yield_pct=ey_pct,
            cn_10y_cgb_pct=cn_10y_cgb_pct,
            erp_pct=erp_pct,
            rolling_window_years=rolling_window_years,
            erp_mean_pct=erp_mean,
            erp_std_pct=erp_std,
            erp_upper_2sigma_pct=erp_mean,
            erp_lower_2sigma_pct=erp_mean,
            erp_zscore=None,
            ey_contribution_pp=ey_pct - ey_mean,
            bond_contribution_pp=-(cn_10y_cgb_pct - bond_mean),
            dominant_driver="na",
            band_position="na",
            rating="N/A",
            rationale=f"ERP={erp_pct:.2f}%，滚动标准差为0无法构建±2σ轨道 → N/A",
        )

    upper = erp_mean + band_sigma * erp_std
    lower = erp_mean - band_sigma * erp_std
    zscore = (erp_pct - erp_mean) / erp_std

    ey_contrib = ey_pct - ey_mean
    bond_contrib = -(cn_10y_cgb_pct - bond_mean)

    if abs(bond_contrib) > 1.5 * abs(ey_contrib) and abs(bond_contrib) >= 0.30:
        driver = "bond_yield"
        driver_note = "分母国债利率贡献占主导（警惕低利率环境下的分母失真）"
    elif abs(ey_contrib) > 1.5 * abs(bond_contrib) and abs(ey_contrib) >= 0.30:
        driver = "earnings_yield"
        driver_note = "分子盈利收益率贡献占主导"
    else:
        driver = "balanced"
        driver_note = "盈利收益率与国债利率双因子共同驱动"

    if erp_pct > upper:
        band_pos = "above_upper_2sigma"
        rating = "偏低"
        band_txt = f"上穿+2σ上轨({upper:.2f}%)，股票相对债券进入历史极端便宜区(非当日拐点)"
    elif erp_pct < lower:
        band_pos = "below_lower_2sigma"
        rating = "偏高"
        band_txt = f"跌穿-2σ下轨({lower:.2f}%)，债券更具吸引力、股票相对偏贵"
    else:
        band_pos = "within_bands"
        rating = "中性"
        band_txt = f"位于±2σ轨内[{lower:.2f}%, {upper:.2f}%]，属噪音区间强制中性"

    rationale = (
        f"ERP={erp_pct:.2f}%(EY={ey_pct:.2f}% - 10Y={cn_10y_cgb_pct:.2f}%)，"
        f"{rolling_window_years}Y均值={erp_mean:.2f}%(Z={zscore:+.2f}σ)，{band_txt}；"
        f"双因子拆解(偏离{erp_pct - erp_mean:+.2f}pp): 盈利贡献{ey_contrib:+.2f}pp + 利率贡献{bond_contrib:+.2f}pp，{driver_note}"
    )
    assert rating in VALID_L2_RATINGS
    return ErpEvalResult(
        earnings_yield_pct=ey_pct,
        cn_10y_cgb_pct=cn_10y_cgb_pct,
        erp_pct=erp_pct,
        rolling_window_years=rolling_window_years,
        erp_mean_pct=erp_mean,
        erp_std_pct=erp_std,
        erp_upper_2sigma_pct=upper,
        erp_lower_2sigma_pct=lower,
        erp_zscore=zscore,
        ey_contribution_pp=ey_contrib,
        bond_contribution_pp=bond_contrib,
        dominant_driver=driver,
        band_position=band_pos,
        rating=rating,
        rationale=rationale,
    )


def compute_l2_erp(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
) -> PillarCalcSummary:
    """计算并落盘【锚二】`calc_l2_erp_daily`（含混频去偏与双因子精确拆解）。"""
    cfg = config or load_config()
    st = l2_settings or cfg.l2
    run_id = db.start_etl_run("calc_l2_erp_daily", "raw_macro_series (full_a_pe_cap + cn_10y_cgb)")
    try:
        rows_raw = db.conn.execute(
            """
            SELECT series_id, obs_date, value
            FROM raw_macro_series
            WHERE series_id IN ('full_a_pe_cap', 'cn_10y_cgb')
              AND value IS NOT NULL
            ORDER BY series_id, obs_date ASC
            """
        ).fetchall()

        pe_pairs: list[tuple[date, float]] = []
        cgb_pairs: list[tuple[date, float]] = []
        for sid, d, v in rows_raw:
            fv = float(v)
            if not math.isfinite(fv) or fv <= 0:
                continue
            if sid == "full_a_pe_cap":
                pe_pairs.append((d, fv))
            else:
                cgb_pairs.append((d, fv))

        pe_idx = _SeriesIndex(pe_pairs)
        cgb_idx = _SeriesIndex(cgb_pairs)

        # 构建对齐的 (obs_date, pe_cap, ey_pct, cgb_pct, erp_pct) 历史序列
        aligned: list[tuple[date, float, float, float, float]] = []
        for dt, pe_val in zip(pe_idx.dates, pe_idx.values):
            cgb_hit = cgb_idx.latest_as_of(dt, 14)
            if cgb_hit is None:
                continue
            cgb_val = cgb_hit[1]
            ey_val = 100.0 / pe_val
            aligned.append((dt, pe_val, ey_val, cgb_val, ey_val - cgb_val))

        aligned_dates = [r[0] for r in aligned]
        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        out_rows: list[tuple[Any, ...]] = []

        for idx, (dt, pe_val, ey_val, cgb_val, erp_val) in enumerate(aligned):
            # 优先使用配置窗口（默认 10Y），若历史尚短回退至 5Y 并诚实标注 rolling_window_years
            chosen_years = st.erp_window_years
            chosen_samples: list[tuple[float, float, float]] = []

            candidate_windows = [st.erp_window_years]
            if st.erp_window_years > 5:
                candidate_windows.append(5)

            for yrs in candidate_windows:
                win_start = dt - timedelta(days=round(yrs * 365.25))
                s_idx = bisect_right(aligned_dates, win_start - timedelta(days=1))
                sub_pairs = [
                    (aligned[i][0], (aligned[i][2], aligned[i][3], aligned[i][4]))
                    for i in range(s_idx, idx + 1)
                ]
                min_span = int(yrs * 365 * st.erp_min_coverage_ratio)
                if len(sub_pairs) >= 12 and (dt - sub_pairs[0][0]).days >= min_span:
                    uniform = _normalize_mixed_frequency(sub_pairs)
                    if len(uniform) >= 12:
                        chosen_years = yrs
                        chosen_samples = [p[1] for p in uniform]
                        break

            ev = evaluate_erp_point(
                full_a_pe_cap=pe_val,
                cn_10y_cgb_pct=cgb_val,
                window_samples=chosen_samples,
                rolling_window_years=chosen_years,
                band_sigma=st.erp_band_sigma,
            )

            out_rows.append(
                (
                    dt,
                    pe_val,
                    ev.earnings_yield_pct,
                    ev.cn_10y_cgb_pct,
                    ev.erp_pct,
                    ev.rolling_window_years,
                    ev.erp_mean_pct,
                    ev.erp_std_pct,
                    ev.erp_upper_2sigma_pct,
                    ev.erp_lower_2sigma_pct,
                    ev.erp_zscore,
                    ev.ey_contribution_pp,
                    ev.bond_contribution_pp,
                    ev.dominant_driver,
                    ev.band_position,
                    ev.rating,
                    ev.rationale,
                    now_ts,
                )
            )

        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM calc_l2_erp_daily")
            if out_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l2_erp_daily (
                        as_of_date, full_a_pe_cap, earnings_yield_pct, cn_10y_cgb_pct,
                        erp_pct, rolling_window_years, erp_mean_pct, erp_std_pct,
                        erp_upper_2sigma_pct, erp_lower_2sigma_pct, erp_zscore,
                        ey_contribution_pp, bond_contribution_pp, dominant_driver,
                        band_position, rating, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    out_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = out_rows[0][0] if out_rows else None
        max_dt = out_rows[-1][0] if out_rows else None
        latest_rating = str(out_rows[-1][15]) if out_rows else None
        latest_rationale = str(out_rows[-1][16]) if out_rows else None

        db.finish_etl_run(run_id, status="success", rows_affected=len(out_rows), as_of_date=max_dt)
        return PillarCalcSummary(
            "anchor_2_erp", len(out_rows), min_dt, max_dt, latest_rating, latest_rationale
        )
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


# ----------------------------------------------------------------------
# 【锚三】国家队稳定资金持仓（严禁按市值/家数判增减；同标的交集抗挤出失真）
# ----------------------------------------------------------------------


def evaluate_national_team_series(
    records: list[NationalTeamHoldingRecord],
    *,
    change_threshold_pct: float = 1.0,
    min_consecutive_quarters: int = 2,
    coverage_drop_ratio: float = 0.60,
) -> list[NationalTeamQuarterResult]:
    """基于持股数量与占总股本比例计算国家队多季趋势（完全独立于股价与持仓市值）。"""
    by_quarter: dict[date, list[NationalTeamHoldingRecord]] = {}
    for rec in records:
        by_quarter.setdefault(rec.report_period, []).append(rec)

    quarters = sorted(by_quarter.keys())
    if not quarters:
        return []

    # 每季整理为 {(holder_group, thscode): shares_held} 便于做同标的交集校验
    pos_maps: list[dict[tuple[str, str], int]] = []
    results: list[NationalTeamQuarterResult] = []
    inc_streak = 0
    dec_streak = 0

    for idx, rp in enumerate(quarters):
        q_recs = by_quarter[rp]
        deadline = max(r.disclosure_deadline for r in q_recs)
        huijin_shares = sum(r.shares_held for r in q_recs if r.holder_group == "huijin")
        csf_shares = sum(r.shares_held for r in q_recs if r.holder_group == "csf")
        total_shares = huijin_shares + csf_shares
        huijin_cnt = len({r.thscode for r in q_recs if r.holder_group == "huijin"})
        csf_cnt = len({r.thscode for r in q_recs if r.holder_group == "csf"})
        total_cnt = len({(r.holder_group, r.thscode) for r in q_recs})

        # 按持股数量加权的占总股本比例（完全独立于股价）
        num_pct = 0.0
        den_pct = 0
        pos_map: dict[tuple[str, str], int] = {}
        for r in q_recs:
            key = (r.holder_group, r.thscode)
            pos_map[key] = pos_map.get(key, 0) + r.shares_held
            if r.pct_total_shares is not None and math.isfinite(r.pct_total_shares):
                num_pct += r.shares_held * r.pct_total_shares
                den_pct += r.shares_held
        weighted_pct = (num_pct / float(den_pct)) if den_pct > 0 else None
        pos_maps.append(pos_map)

        common_cnt: int | None = None
        common_qoq_pct: float | None = None
        total_qoq_pct: float | None = None
        common_4q_pct: float | None = None
        cov_drop = False
        trailing_peak_cnt = 0

        if idx > 0:
            prev_map = pos_maps[idx - 1]
            prev_total = sum(prev_map.values())
            trailing_peak_cnt = max(len(pos_maps[j]) for j in range(max(0, idx - 4), idx))
            if prev_total > 0:
                total_qoq_pct = (total_shares / float(prev_total) - 1.0) * 100.0
            common_keys = set(pos_map.keys()) & set(prev_map.keys())
            common_cnt = len(common_keys)
            if common_keys:
                prev_common = sum(prev_map[k] for k in common_keys)
                curr_common = sum(pos_map[k] for k in common_keys)
                if prev_common > 0:
                    common_qoq_pct = (curr_common / float(prev_common) - 1.0) * 100.0
            # 按近 4 季覆盖条数峰值检验覆盖断层，避免连续两季低位（如 261->43->43）时次季误解除告警
            if trailing_peak_cnt > 0 and total_cnt < trailing_peak_cnt * coverage_drop_ratio:
                cov_drop = True

        if idx >= 4:
            old_map = pos_maps[idx - 4]
            common_4q = set(pos_map.keys()) & set(old_map.keys())
            if common_4q:
                old_sum = sum(old_map[k] for k in common_4q)
                curr_sum = sum(pos_map[k] for k in common_4q)
                if old_sum > 0:
                    common_4q_pct = (curr_sum / float(old_sum) - 1.0) * 100.0

        # 大样本基线发生腰斩级覆盖断层（如 261 -> 43）时，同标的交集仅余核心控股仓、存在严重幸存者偏差，
        # 按 Fail-Closed 降级为 N/A（不凭家数误判偏高，也严禁在样本塌缩时输出误导性“中性平稳”有效票）
        severe_baseline_collapse = bool(
            cov_drop and trailing_peak_cnt >= 20 and total_cnt < trailing_peak_cnt * 0.50
        )

        # 主判据：同标的交集持股数量环比（严禁使用市值或家数）
        eff_qoq = common_qoq_pct
        if severe_baseline_collapse:
            inc_streak = 0
            dec_streak = 0
        elif eff_qoq is not None:
            if eff_qoq >= change_threshold_pct:
                inc_streak += 1
                dec_streak = 0
            elif eff_qoq <= -change_threshold_pct:
                dec_streak += 1
                inc_streak = 0
            else:
                inc_streak = 0
                dec_streak = 0

        if idx == 0 or eff_qoq is None:
            rating = "N/A"
            trend_txt = "首期季报缺乏环比基准"
        elif severe_baseline_collapse:
            rating = "N/A"
            drop_pct = (1.0 - total_cnt / float(trailing_peak_cnt)) * 100.0
            trend_txt = (
                f"前十大披露条数较近4季峰值({trailing_peak_cnt}条)骤降至{total_cnt}条(降幅{drop_pct:.1f}%)，"
                f"同标的交集存在严重幸存者偏差，按 Fail-Closed 降级为 N/A（暂不计入有效投票）"
            )
        elif inc_streak >= min_consecutive_quarters or (
            common_4q_pct is not None and common_4q_pct >= 3.0 and eff_qoq >= 0.0
        ):
            rating = "偏低"
            trend_txt = f"连续{max(inc_streak, 1)}季/滚动4季同标的持股稳步增持（稳定资金在场托底）"
        elif dec_streak >= min_consecutive_quarters or (
            common_4q_pct is not None and common_4q_pct <= -3.0 and eff_qoq <= 0.0
        ):
            rating = "偏高"
            trend_txt = f"连续{max(dec_streak, 1)}季/滚动4季同标的持股显著减持"
        else:
            rating = "中性"
            trend_txt = "同标的持股数量总体平稳（无连续多季单向调仓）"

        warn_txt = (
            f"；注意:当期前十大披露条数({total_cnt})较近4季峰值({trailing_peak_cnt})骤降，存在大规模退出前十大/样本断层，已按{common_cnt}只同标的交集校验"
            if cov_drop
            else ""
        )
        qoq_s = f"{common_qoq_pct:+.2f}%" if common_qoq_pct is not None else "N/A"
        yoy_s = f"{common_4q_pct:+.2f}%" if common_4q_pct is not None else "N/A"
        wp_s = f"{weighted_pct:.2f}%" if weighted_pct is not None else "N/A"
        rationale = (
            f"报告期{rp}(法定披露截止{deadline})：汇金+证金合计持股{total_shares / 1e8:.2f}亿股"
            f"(股数加权占比{wp_s})，同标的交集环比{qoq_s}/4季变动{yoy_s}；{trend_txt}{warn_txt}（严禁按市值或家数判增减）"
        )
        assert rating in VALID_L2_RATINGS
        results.append(
            NationalTeamQuarterResult(
                report_period=rp,
                disclosure_deadline=deadline,
                huijin_shares=huijin_shares,
                csf_shares=csf_shares,
                total_shares=total_shares,
                huijin_stock_count=huijin_cnt,
                csf_stock_count=csf_cnt,
                total_stock_count=total_cnt,
                weighted_pct_total_shares=weighted_pct,
                common_stock_count=common_cnt,
                common_shares_qoq_pct=common_qoq_pct,
                total_shares_qoq_pct=total_qoq_pct,
                common_shares_4q_pct=common_4q_pct,
                consecutive_increase_quarters=inc_streak,
                consecutive_decrease_quarters=dec_streak,
                coverage_drop_warning=cov_drop,
                rating=rating,
                rationale=rationale,
            )
        )

    return results


def compute_l2_national_team(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
) -> PillarCalcSummary:
    """计算并落盘【锚三】`calc_l2_national_team_quarterly`。"""
    cfg = config or load_config()
    st = l2_settings or cfg.l2
    run_id = db.start_etl_run("calc_l2_national_team_quarterly", "raw_national_team_holdings")
    try:
        rows_raw = db.conn.execute(
            """
            SELECT report_period, disclosure_deadline, holder_group, thscode,
                   shares_held, pct_total_shares
            FROM raw_national_team_holdings
            ORDER BY report_period ASC, holder_group, thscode
            """
        ).fetchall()

        records = [
            NationalTeamHoldingRecord(
                report_period=r[0],
                disclosure_deadline=r[1],
                holder_group=str(r[2]),
                thscode=str(r[3]),
                shares_held=int(r[4]),
                pct_total_shares=float(r[5]) if r[5] is not None else None,
            )
            for r in rows_raw
        ]

        evaluated = evaluate_national_team_series(
            records,
            change_threshold_pct=st.national_team_change_threshold_pct,
            min_consecutive_quarters=st.national_team_min_consecutive_quarters,
            coverage_drop_ratio=st.national_team_coverage_drop_ratio,
        )

        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        out_rows = [
            (
                q.report_period,
                q.disclosure_deadline,
                q.huijin_shares,
                q.csf_shares,
                q.total_shares,
                q.huijin_stock_count,
                q.csf_stock_count,
                q.total_stock_count,
                q.weighted_pct_total_shares,
                q.common_stock_count,
                q.common_shares_qoq_pct,
                q.total_shares_qoq_pct,
                q.common_shares_4q_pct,
                q.consecutive_increase_quarters,
                q.consecutive_decrease_quarters,
                q.coverage_drop_warning,
                q.rating,
                q.rationale,
                now_ts,
            )
            for q in evaluated
        ]

        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM calc_l2_national_team_quarterly")
            if out_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l2_national_team_quarterly (
                        report_period, disclosure_deadline, huijin_shares, csf_shares,
                        total_shares, huijin_stock_count, csf_stock_count, total_stock_count,
                        weighted_pct_total_shares, common_stock_count, common_shares_qoq_pct,
                        total_shares_qoq_pct, common_shares_4q_pct,
                        consecutive_increase_quarters, consecutive_decrease_quarters,
                        coverage_drop_warning, rating, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    out_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = evaluated[0].report_period if evaluated else None
        max_dt = evaluated[-1].report_period if evaluated else None
        latest_rating = evaluated[-1].rating if evaluated else None
        latest_rationale = evaluated[-1].rationale if evaluated else None

        db.finish_etl_run(run_id, status="success", rows_affected=len(out_rows), as_of_date=max_dt)
        return PillarCalcSummary(
            "anchor_3_national_team", len(out_rows), min_dt, max_dt, latest_rating, latest_rationale
        )
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


# ----------------------------------------------------------------------
# 【验证二】19 只宽基 ETF 份额清洗与变化速率初版（严禁使用成交量）
# ----------------------------------------------------------------------


def _match_standard_split_ratio(raw_ratio: float, tol: float = 0.02) -> float | None:
    """检查单日原始份额比值是否精确命中常见拆分/合并比例（如 1 拆 2 → 2.0）。"""
    for cand in STANDARD_ETF_SPLIT_RATIOS:
        if abs(raw_ratio / cand - 1.0) <= tol:
            return cand
    return None


def clean_etf_shares_series(
    rows: list[EtfShareRawRow],
    *,
    split_ratio_tol: float = 0.02,
    jump_anomaly_threshold: float = 0.35,
    ex_dividend_dates: set[date] | None = None,
) -> list[EtfShareCleanedRow]:
    """对单只 ETF 的日频原始份额序列执行拆分清洗与异常跳变隔离（纯函数，可直接单测）。

    核心防坑保障：
    1. 若当日已有显式 `split_adj_factor` 变化（例如 1 拆 2 设 `split_adj_factor=0.5`），
       直接使用可比份额 `raw_shares * split_adj_factor`，拆分当日净流入速率为 `0.0`；
    2. 若当日未标注 `split_adj_factor`，但 `raw_shares_t / raw_shares_{t-1}` 落在常见拆分比例
       （如 `2.0x` ±2%）内，自动累乘反拆分因子并标记 `split_event`，消除虚假净流入；
    3. 若单日非拆分跳变超过 `±35%`（典型如联接基金转换或异常申报），标记 `feeder_conversion_jump`
       并将其当日变化率从池加权速率中隔离。
    """
    ordered = sorted(
        (r for r in rows if r.raw_shares is not None and math.isfinite(r.raw_shares) and r.raw_shares > 0),
        key=lambda r: r.trade_date,
    )
    if not ordered:
        return []

    ex_divs = ex_dividend_dates or set()
    cleaned: list[EtfShareCleanedRow] = []
    auto_cum_factor = 1.0
    carried_explicit = 1.0

    for idx, row in enumerate(ordered):
        raw_explicit = float(row.split_adj_factor) if (row.split_adj_factor and row.split_adj_factor > 0) else 1.0
        if idx == 0:
            carried_explicit = raw_explicit
            eff_factor = carried_explicit * auto_cum_factor
            adj = row.raw_shares * eff_factor
            cleaned.append(
                EtfShareCleanedRow(
                    thscode=row.thscode,
                    trade_date=row.trade_date,
                    raw_shares=row.raw_shares,
                    split_adj_factor=eff_factor,
                    adjusted_shares=adj,
                    daily_change_rate=None,
                    is_anomaly_flagged=False,
                    anomaly_reason=None,
                    exclude_from_pool_rate=False,
                )
            )
            continue

        prev_raw = ordered[idx - 1]
        prev_clean = cleaned[-1]
        prev_carried = carried_explicit

        is_anom = False
        reason: str | None = None
        exclude = False

        # 区分“真实显式拆分”与“增量同步新行默认写入 split_adj_factor=1.0（尚未继承历史拆分因子）”
        explicit_changed = abs(raw_explicit - prev_carried) > 1e-9
        if explicit_changed and abs(raw_explicit - 1.0) <= 1e-9 and abs(prev_carried - 1.0) > 1e-9:
            raw_ratio_chk = row.raw_shares / prev_raw.raw_shares
            ratio_if_explicit = (row.raw_shares * raw_explicit) / (prev_raw.raw_shares * prev_carried)
            if abs(raw_ratio_chk - 1.0) < abs(ratio_if_explicit - 1.0):
                explicit_changed = False

        if explicit_changed:
            # 显式标注了拆分/合并调整因子（如 1 拆 2：1.0 → 0.5）
            carried_explicit = raw_explicit
            eff_factor = carried_explicit * auto_cum_factor
            adj = row.raw_shares * eff_factor
            rate = (adj / prev_clean.adjusted_shares - 1.0) if prev_clean.adjusted_shares > 0 else None
            is_anom = True
            reason = f"split_event(explicit_factor={carried_explicit:g})"
        else:
            raw_ratio = row.raw_shares / prev_raw.raw_shares
            matched_split = _match_standard_split_ratio(raw_ratio, tol=split_ratio_tol)
            if matched_split is not None:
                auto_cum_factor /= matched_split
                eff_factor = carried_explicit * auto_cum_factor
                adj = row.raw_shares * eff_factor
                rate = (adj / prev_clean.adjusted_shares - 1.0) if prev_clean.adjusted_shares > 0 else None
                is_anom = True
                reason = f"split_event(auto_{matched_split:g}x)"
            else:
                eff_factor = carried_explicit * auto_cum_factor
                adj = row.raw_shares * eff_factor
                rate = (adj / prev_clean.adjusted_shares - 1.0) if prev_clean.adjusted_shares > 0 else None
                if rate is not None and abs(rate) > jump_anomaly_threshold:
                    is_anom = True
                    near_div = any(abs((row.trade_date - d).days) <= 2 for d in ex_divs)
                    reason = "dividend_reinvest_jump" if near_div else "feeder_conversion_jump"
                    exclude = True

        cleaned.append(
            EtfShareCleanedRow(
                thscode=row.thscode,
                trade_date=row.trade_date,
                raw_shares=row.raw_shares,
                split_adj_factor=eff_factor,
                adjusted_shares=adj,
                daily_change_rate=rate,
                is_anomaly_flagged=is_anom,
                anomaly_reason=reason,
                exclude_from_pool_rate=exclude,
            )
        )

    return cleaned


def compute_l2_etf_flow(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
    ex_dividend_map: dict[str, set[date]] | None = None,
) -> PillarCalcSummary:
    """清洗 `raw_etf_shares_daily` 并计算落盘【验证二】`calc_l2_etf_flow_daily`。"""
    cfg = config or load_config()
    st = l2_settings or cfg.l2
    run_id = db.start_etl_run("calc_l2_etf_flow_daily", "raw_etf_shares_daily + ref_etf_pool")
    try:
        pool_rows = db.conn.execute(
            "SELECT thscode, weight, calibrated_version FROM ref_etf_pool WHERE is_active = TRUE ORDER BY thscode"
        ).fetchall()
        weights = {str(r[0]): float(r[1]) for r in pool_rows if float(r[1]) > 0}
        pool_size = len(weights)
        pool_versions = sorted({str(r[2]) for r in pool_rows if r[2]})
        cal_version = pool_versions[0] if pool_versions else "draft_v0"

        raw_rows = db.conn.execute(
            """
            SELECT thscode, trade_date, raw_shares, COALESCE(split_adj_factor, 1.0), nav
            FROM raw_etf_shares_daily
            WHERE raw_shares IS NOT NULL AND raw_shares > 0
            ORDER BY thscode, trade_date ASC
            """
        ).fetchall()

        by_code: dict[str, list[EtfShareRawRow]] = {}
        for code, td, r_sh, fac, nav in raw_rows:
            s_code = str(code)
            if weights and s_code not in weights:
                continue
            by_code.setdefault(s_code, []).append(
                EtfShareRawRow(
                    thscode=s_code,
                    trade_date=td,
                    raw_shares=float(r_sh),
                    split_adj_factor=float(fac),
                    nav=float(nav) if nav is not None else None,
                )
            )

        # 逐只 ETF 执行清洗并回写 adjusted_shares / is_anomaly_flagged / anomaly_reason
        cleaned_updates: list[tuple[Any, ...]] = []
        by_date: dict[date, list[EtfShareCleanedRow]] = {}
        ex_map = ex_dividend_map or {}

        for code, series in by_code.items():
            cleaned = clean_etf_shares_series(
                series,
                split_ratio_tol=st.etf_split_ratio_tol,
                jump_anomaly_threshold=st.etf_jump_anomaly_threshold,
                ex_dividend_dates=ex_map.get(code),
            )
            for c in cleaned:
                cleaned_updates.append(
                    (
                        c.split_adj_factor,
                        c.adjusted_shares,
                        c.is_anomaly_flagged,
                        c.anomaly_reason,
                        c.thscode,
                        c.trade_date,
                    )
                )
                by_date.setdefault(c.trade_date, []).append(c)

        sorted_dates = sorted(by_date.keys())
        daily_weighted: list[tuple[date, int, int, float | None]] = []

        for dt in sorted_dates:
            day_rows = by_date[dt]
            anom_cnt = sum(1 for r in day_rows if r.is_anomaly_flagged)
            valid_terms: list[tuple[float, float]] = []
            for r in day_rows:
                if r.daily_change_rate is None or r.exclude_from_pool_rate:
                    continue
                w = weights.get(r.thscode, 1.0)
                valid_terms.append((w, r.daily_change_rate))

            if valid_terms:
                w_sum = sum(w for w, _ in valid_terms)
                w_rate = sum(w * rt for w, rt in valid_terms) / w_sum
            else:
                w_rate = None
            daily_weighted.append((dt, len(valid_terms), anom_cnt, w_rate))

        # 计算 5D / 20D 平滑速率及滚动轨道
        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        valid_rate_history: list[float] = []
        smooth_history_short: list[float] = []
        smooth_history_long: list[float] = []
        out_rows: list[tuple[Any, ...]] = []

        eff_pool_size = max(pool_size, len(by_code), 1)
        for dt, active_cnt, anom_cnt, w_rate in daily_weighted:
            cov_ratio = active_cnt / float(eff_pool_size)
            if w_rate is not None:
                valid_rate_history.append(w_rate)

            rate_5d: float | None = None
            rate_20d: float | None = None
            short_win = max(1, int(st.etf_smooth_short_window))
            long_win = max(1, int(st.etf_smooth_long_window))
            if len(valid_rate_history) >= min(3, short_win) and w_rate is not None:
                tail5 = valid_rate_history[-short_win:]
                rate_5d = sum(tail5)
                smooth_history_short.append(rate_5d)
            if len(valid_rate_history) >= min(10, long_win) and w_rate is not None:
                tail20 = valid_rate_history[-long_win:]
                rate_20d = sum(tail20)
                smooth_history_long.append(rate_20d)

            # 按配置/标定主窗口构轨（calibrated_v1 默认 5D / ±2.0σ），历史不足时回退短窗并诚实标注
            signal_label = f"{long_win}D平滑速率({cal_version})"
            signal_val: float | None = None
            band_series: list[float] = []

            if rate_20d is not None and len(smooth_history_long) >= st.etf_min_band_history_days:
                signal_val = rate_20d
                band_series = smooth_history_long[-250:]
                signal_label = f"{long_win}D平滑速率({cal_version})"
            elif rate_5d is not None and len(smooth_history_short) >= st.etf_min_band_history_days:
                signal_val = rate_5d
                band_series = smooth_history_short[-250:]
                signal_label = f"{short_win}D平滑速率(初版)"

            rate_mean: float | None = None
            rate_std: float | None = None
            upper_b: float | None = None
            lower_b: float | None = None

            if signal_val is not None and len(band_series) >= st.etf_min_band_history_days:
                rate_mean = statistics.fmean(band_series)
                rate_std = statistics.stdev(band_series)
                if rate_std > 1e-9:
                    upper_b = rate_mean + st.etf_band_sigma * rate_std
                    lower_b = rate_mean - st.etf_band_sigma * rate_std
                    if signal_val > upper_b:
                        band_status = "above_upper"
                        rating = "偏低"
                        status_txt = (
                            f"{signal_label}({signal_val * 100:+.2f}%)升破上轨({upper_b * 100:+.2f}%)，"
                            f"被动资金显著流入→接近历史低位区（注意：接近区间≠已经见底）"
                        )
                    elif signal_val < lower_b:
                        band_status = "below_lower"
                        rating = "偏高"
                        status_txt = (
                            f"{signal_label}({signal_val * 100:+.2f}%)跌破下轨({lower_b * 100:+.2f}%)，"
                            f"被动资金显著撤离→接近历史高位区（注意：接近区间≠已经见顶）"
                        )
                    else:
                        band_status = "within_bands"
                        rating = "中性"
                        status_txt = (
                            f"{signal_label}({signal_val * 100:+.2f}%)位于轨道[{lower_b * 100:+.2f}%, {upper_b * 100:+.2f}%]内→中性"
                        )
                else:
                    band_status = "insufficient_history"
                    rating = "N/A"
                    status_txt = "份额变化速率方差为0，暂无法构轨 → N/A"
            else:
                band_status = "insufficient_history"
                rating = "N/A"
                status_txt = (
                    f"有效历史窗口仅 {len(valid_rate_history)} 日（构轨门槛 {st.etf_min_band_history_days} 日），"
                    f"按 Fail-Closed 暂记 N/A"
                )

            daily_s = f"{w_rate * 100:+.2f}%" if w_rate is not None else "N/A"
            anom_s = f"，清洗/隔离异常{anom_cnt}只" if anom_cnt > 0 else ""
            rationale = (
                f"有效宽基ETF {active_cnt}/{eff_pool_size}只(覆盖{cov_ratio * 100:.1f}%{anom_s})，"
                f"清洗日份额变化{daily_s}；{status_txt}（仅基于清洗份额，绝不使用成交量）"
            )
            assert rating in VALID_L2_RATINGS
            out_rows.append(
                (
                    dt,
                    active_cnt,
                    eff_pool_size,
                    cov_ratio,
                    anom_cnt,
                    w_rate,
                    rate_5d,
                    rate_20d,
                    rate_mean,
                    rate_std,
                    upper_b,
                    lower_b,
                    band_status,
                    rating,
                    rationale,
                    now_ts,
                )
            )

        db.conn.execute("BEGIN TRANSACTION")
        try:
            if cleaned_updates:
                db.conn.executemany(
                    """
                    UPDATE raw_etf_shares_daily
                    SET split_adj_factor = ?,
                        adjusted_shares = ?,
                        is_anomaly_flagged = ?,
                        anomaly_reason = ?
                    WHERE thscode = ? AND trade_date = ?
                    """,
                    cleaned_updates,
                )
            db.conn.execute("DELETE FROM calc_l2_etf_flow_daily")
            if out_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l2_etf_flow_daily (
                        trade_date, active_etf_count, pool_size, coverage_ratio,
                        anomaly_count, weighted_daily_rate, rate_5d_smooth, rate_20d_smooth,
                        rate_mean, rate_std, upper_band, lower_band,
                        band_status, rating, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    out_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = out_rows[0][0] if out_rows else None
        max_dt = out_rows[-1][0] if out_rows else None
        latest_rating = str(out_rows[-1][13]) if out_rows else None
        latest_rationale = str(out_rows[-1][14]) if out_rows else None

        db.finish_etl_run(run_id, status="success", rows_affected=len(out_rows), as_of_date=max_dt)
        return PillarCalcSummary(
            "validator_2_etf_flow", len(out_rows), min_dt, max_dt, latest_rating, latest_rationale
        )
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


# ----------------------------------------------------------------------
# 【验证三】恒生指数 & 恒生科技中期趋势（只看香港；验证器非因果）
# ----------------------------------------------------------------------


def classify_hk_index_structure(
    close: float | None,
    ma60: float | None,
    ma120: float | None,
    prev_high_60d: float | None,
    prev_low_60d: float | None,
) -> str:
    """判定单一港股指数的中期趋势结构：`uptrend` | `consolidation` | `downtrend` | `breakdown` | `na`。"""
    if close is None or ma60 is None or ma120 is None:
        return "na"
    if close < ma60 and close < ma120:
        if prev_low_60d is not None and close < prev_low_60d:
            return "breakdown"
        return "downtrend"
    if close > ma60 and close > ma120 and (ma60 >= ma120 or (prev_high_60d is not None and close > prev_high_60d)):
        return "uptrend"
    return "consolidation"


def evaluate_hk_trend_rating(
    *,
    hsi_close: float | None,
    hsi_ma60: float | None,
    hsi_ma120: float | None,
    hsi_high_60d: float | None,
    hsi_low_60d: float | None,
    hstech_close: float | None,
    hstech_ma60: float | None,
    hstech_ma120: float | None,
    hstech_high_60d: float | None,
    hstech_low_60d: float | None,
) -> tuple[str, str, str, str]:
    """综合恒生指数与恒生科技中期趋势结构，返回 `(hsi_struct, hstech_struct, rating, rationale)`。"""
    hsi_st = classify_hk_index_structure(hsi_close, hsi_ma60, hsi_ma120, hsi_high_60d, hsi_low_60d)
    hstech_st = classify_hk_index_structure(hstech_close, hstech_ma60, hstech_ma120, hstech_high_60d, hstech_low_60d)

    valid_st = [s for s in (hsi_st, hstech_st) if s != "na"]
    if not valid_st:
        return hsi_st, hstech_st, "N/A", "恒生指数与恒生科技均缺乏 120 日均线历史 → N/A"

    weak_set = {"downtrend", "breakdown"}
    if all(s in weak_set for s in valid_st) or (
        "breakdown" in valid_st and not any(s == "uptrend" for s in valid_st)
    ):
        rating = "偏低"
        summary_txt = "港股中期趋势偏弱/破位，外部风险偏好收缩"
    elif all(s == "uptrend" for s in valid_st) and (
        (hsi_close is not None and hsi_ma120 is not None and hsi_close >= hsi_ma120 * 1.05)
        or (hstech_close is not None and hstech_ma120 is not None and hstech_close >= hstech_ma120 * 1.05)
        or (hsi_close is not None and hsi_high_60d is not None and hsi_close > hsi_high_60d)
        or (hstech_close is not None and hstech_high_60d is not None and hstech_close > hstech_high_60d)
    ):
        rating = "偏高"
        summary_txt = "恒指与恒科双双站稳60/120日均线上方且处中期高位，外部风险偏好偏热"
    else:
        rating = "中性"
        summary_txt = "港股中期震荡整固或恒指/恒科分化"

    st_cn = {
        "uptrend": "多头趋势",
        "consolidation": "震荡整固",
        "downtrend": "均线下方偏弱",
        "breakdown": "跌破60D前低破位",
        "na": "N/A",
    }
    hsi_txt = (
        f"恒指={hsi_close:.1f}(MA60={hsi_ma60:.1f}/MA120={hsi_ma120:.1f}, {st_cn[hsi_st]})"
        if hsi_close is not None and hsi_ma60 is not None and hsi_ma120 is not None
        else "恒指=N/A"
    )
    ht_txt = (
        f"恒科={hstech_close:.1f}(MA60={hstech_ma60:.1f}/MA120={hstech_ma120:.1f}, {st_cn[hstech_st]})"
        if hstech_close is not None and hstech_ma60 is not None and hstech_ma120 is not None
        else "恒科=N/A"
    )
    rationale = f"{hsi_txt}；{ht_txt}；{summary_txt}（只看香港，外部风险偏好验证器而非因果关系）"
    assert rating in VALID_L2_RATINGS
    return hsi_st, hstech_st, rating, rationale


def _build_hk_metrics_map(
    idx: _SeriesIndex,
    *,
    ma_short: int = 60,
    ma_long: int = 120,
    breakout_window: int = 60,
) -> dict[date, tuple[float, float | None, float | None, float | None, float | None]]:
    out: dict[date, tuple[float, float | None, float | None, float | None, float | None]] = {}
    vals = idx.values
    for i, dt in enumerate(idx.dates):
        close = vals[i]
        ma_s = statistics.fmean(vals[i - ma_short + 1 : i + 1]) if i + 1 >= ma_short else None
        ma_l = statistics.fmean(vals[i - ma_long + 1 : i + 1]) if i + 1 >= ma_long else None
        if i >= breakout_window:
            prev_win = vals[i - breakout_window : i]
            hi_60 = max(prev_win)
            lo_60 = min(prev_win)
        else:
            hi_60 = None
            lo_60 = None
        out[dt] = (close, ma_s, ma_l, hi_60, lo_60)
    return out


def compute_l2_hk_trend(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
) -> PillarCalcSummary:
    """计算并落盘【验证三】`calc_l2_hk_trend_daily`（仅香港恒指 & 恒科）。"""
    cfg = config or load_config()
    st = l2_settings or cfg.l2
    run_id = db.start_etl_run("calc_l2_hk_trend_daily", "raw_macro_series (hsi_close + hstech_close)")
    try:
        rows_raw = db.conn.execute(
            """
            SELECT series_id, obs_date, value
            FROM raw_macro_series
            WHERE series_id IN ('hsi_close', 'hstech_close')
              AND value IS NOT NULL
            ORDER BY series_id, obs_date ASC
            """
        ).fetchall()

        hsi_pairs = [(d, float(v)) for sid, d, v in rows_raw if sid == "hsi_close" and float(v) > 0]
        ht_pairs = [(d, float(v)) for sid, d, v in rows_raw if sid == "hstech_close" and float(v) > 0]

        hsi_idx = _SeriesIndex(hsi_pairs)
        ht_idx = _SeriesIndex(ht_pairs)
        hsi_map = _build_hk_metrics_map(
            hsi_idx,
            ma_short=st.hk_ma_short,
            ma_long=st.hk_ma_long,
            breakout_window=st.hk_breakout_window,
        )
        ht_map = _build_hk_metrics_map(
            ht_idx,
            ma_short=st.hk_ma_short,
            ma_long=st.hk_ma_long,
            breakout_window=st.hk_breakout_window,
        )

        target_dates = sorted(set(hsi_idx.dates) | set(ht_idx.dates))
        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        out_rows: list[tuple[Any, ...]] = []

        for dt in target_dates:
            hsi_hit = hsi_idx.latest_as_of(dt, 10)
            ht_hit = ht_idx.latest_as_of(dt, 10)
            h_close, h_m60, h_m120, h_hi, h_lo = (
                hsi_map[hsi_hit[0]] if hsi_hit is not None else (None, None, None, None, None)
            )
            t_close, t_m60, t_m120, t_hi, t_lo = (
                ht_map[ht_hit[0]] if ht_hit is not None else (None, None, None, None, None)
            )

            hsi_st, ht_st, rating, rationale = evaluate_hk_trend_rating(
                hsi_close=h_close,
                hsi_ma60=h_m60,
                hsi_ma120=h_m120,
                hsi_high_60d=h_hi,
                hsi_low_60d=h_lo,
                hstech_close=t_close,
                hstech_ma60=t_m60,
                hstech_ma120=t_m120,
                hstech_high_60d=t_hi,
                hstech_low_60d=t_lo,
            )
            out_rows.append(
                (
                    dt,
                    h_close,
                    h_m60,
                    h_m120,
                    h_hi,
                    h_lo,
                    hsi_st,
                    t_close,
                    t_m60,
                    t_m120,
                    t_hi,
                    t_lo,
                    ht_st,
                    rating,
                    rationale,
                    now_ts,
                )
            )

        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM calc_l2_hk_trend_daily")
            if out_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l2_hk_trend_daily (
                        trade_date, hsi_close, hsi_ma60, hsi_ma120, hsi_high_60d, hsi_low_60d, hsi_structure,
                        hstech_close, hstech_ma60, hstech_ma120, hstech_high_60d, hstech_low_60d, hstech_structure,
                        rating, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    out_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = out_rows[0][0] if out_rows else None
        max_dt = out_rows[-1][0] if out_rows else None
        latest_rating = str(out_rows[-1][13]) if out_rows else None
        latest_rationale = str(out_rows[-1][14]) if out_rows else None

        db.finish_etl_run(run_id, status="success", rows_affected=len(out_rows), as_of_date=max_dt)
        return PillarCalcSummary(
            "validator_3_hk_trend", len(out_rows), min_dt, max_dt, latest_rating, latest_rationale
        )
    except Exception as exc:
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=f"{type(exc).__name__}: {exc}")
        raise


# ----------------------------------------------------------------------
# 统一编排：一键重算 L2 全部 3 锚 + 3 验证
# ----------------------------------------------------------------------


def compute_l2_structure_all(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    l2_settings: L2Settings | None = None,
) -> L2StructureCalcSummary:
    """顺序计算 L2 全部三锚与三验证派生表。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    st = l2_settings or cfg.l2

    val_sum = compute_l2_valuation_position(db, cfg, l2_settings=st)
    erp_sum = compute_l2_erp(db, cfg, l2_settings=st)
    nt_sum = compute_l2_national_team(db, cfg, l2_settings=st)
    if_sum = compute_l2_if_basis(db, cfg)
    etf_sum = compute_l2_etf_flow(db, cfg, l2_settings=st)
    hk_sum = compute_l2_hk_trend(db, cfg, l2_settings=st)

    return L2StructureCalcSummary(
        valuation=val_sum,
        erp=erp_sum,
        national_team=nt_sum,
        if_basis=if_sum,
        etf_flow=etf_sum,
        hk_trend=hk_sum,
        elapsed_seconds=time.perf_counter() - t0,
    )
