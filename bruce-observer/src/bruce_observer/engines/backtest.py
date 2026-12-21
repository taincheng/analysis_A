"""Phase 3 Slice 3.2：十年多层级前瞻收益与回撤实证回测引擎（`bruce backtest`）。

核心原则与防坑纪律：
1. 严格点位对齐（Zero Lookahead Bias）：
   - 锚一 GDP 按 `published_at <= as_of_date` 对齐；
   - 锚三国家队持仓按法定 `disclosure_deadline <= trade_date` 对齐；
   - 严禁任何未来信息穿越回过去。
2. 数据诚实分档展示：
   - **主口径（Strict 4/6 Gate）**：严格按架构门禁统计 `L1 偏松 + L2 多数一致(偏低)` 与 `L1 偏紧 + L2 多数一致(偏高)`，
     若因历史覆盖区间或 `±2σ` 极窄门槛导致触发数偏少或为 0，如实汇报，绝不静默篡改口径；
   - **十年有效子集共振口径（10Y Active-Pillar Resonance）**：在过去 10 年当时已可获取的有效 L2 项中，
     统计 `>= 2 项同向且 0 反向冲突` 与 L1 联合组合的前瞻 60D / 120D 收益、胜率与最大回撤，并与无条件基准对比；
   - **L3 极端假红 5–10 交易日均值回归**：统计“高额价差 + 窄广度 + 放量”在 5D / 10D 内的指数收益、回撤、
     广度与额价差均值回归幅度，并按 L1 环境相位拆解验证“相位比数值更重要”。
3. 状态描述 ≠ 择时指令：输出纯历史统计分布与假设检验报告，不构成任何买卖建议。
"""

from __future__ import annotations

import csv
import statistics
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB

VALID_STRATEGIES: tuple[str, ...] = (
    "all",
    "l1_l2_loose_low",
    "l1_l2_tight_high",
    "l3_fake_red",
)


@dataclass(frozen=True)
class HorizonDistStats:
    horizon_days: int
    n_obs: int
    mean_ret: float | None
    median_ret: float | None
    p25_ret: float | None
    p75_ret: float | None
    win_rate: float | None       # fwd_ret > 0 占比
    neg_rate: float | None       # fwd_ret < 0 占比
    mean_mdd: float | None       # 期间峰谷最大回撤均值（负数）
    worst_mdd: float | None      # 最坏单次最大回撤（负数）


@dataclass(frozen=True)
class CohortBacktestResult:
    cohort_id: str
    category: str                # l1_l2_strict | l1_l2_10y_resonance | l1_l2_baseline | l3_fake_red
    label: str
    description: str
    signal_days: int
    episodes: int
    min_date: date | None
    max_date: date | None
    primary_horizons: tuple[HorizonDistStats, ...]
    episode_horizons: tuple[HorizonDistStats, ...]
    extra_metrics: dict[str, Any]


@dataclass(frozen=True)
class BacktestEventRecord:
    cohort_id: str
    label: str
    trade_date: date
    bench_close: float
    l1_regime: str | None
    context_note: str
    fwd_ret_short: float | None
    fwd_mdd_short: float | None
    fwd_ret_long: float | None
    fwd_mdd_long: float | None


@dataclass(frozen=True)
class BacktestRunSummary:
    strategy: str
    universe: str
    start_date: date | None
    end_date: date | None
    total_trading_days: int
    cohorts: tuple[CohortBacktestResult, ...]
    events: tuple[BacktestEventRecord, ...]
    report_path: Path
    summary_csv_path: Path
    events_csv_path: Path
    elapsed_seconds: float


# ----------------------------------------------------------------------
# 纯函数：前瞻收益/最大回撤计算、去聚簇与分位分布统计
# ----------------------------------------------------------------------


def compute_multi_horizon_forward_map(
    dates: list[date],
    closes: list[float],
    horizons: tuple[int, ...] = (5, 10, 60, 120),
) -> dict[date, dict[int, tuple[float | None, float | None]]]:
    """为每个交易日计算多期限 `(fwd_ret, fwd_mdd)`（严格前瞻 `[t, t+H]`，无前视污染）。"""
    n = len(dates)
    out: dict[date, dict[int, tuple[float | None, float | None]]] = {}
    for i in range(n):
        c0 = closes[i]
        if c0 <= 0:
            continue
        h_map: dict[int, tuple[float | None, float | None]] = {}
        for h in horizons:
            if i + h >= n:
                h_map[h] = (None, None)
                continue
            ret = closes[i + h] / c0 - 1.0
            peak = c0
            mdd = 0.0
            for k in range(i + 1, i + h + 1):
                ck = closes[k]
                if ck > peak:
                    peak = ck
                dd = ck / peak - 1.0
                if dd < mdd:
                    mdd = dd
            h_map[h] = (ret, mdd)
        out[dates[i]] = h_map
    return out


def decluster_dates(signal_dates: list[date], min_gap_calendar_days: int) -> list[date]:
    """按最小自然日间隔将连续触发日去聚簇为独立事件起点。"""
    chosen: list[date] = []
    for d in sorted(signal_dates):
        if not chosen or (d - chosen[-1]).days >= min_gap_calendar_days:
            chosen.append(d)
    return chosen


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def summarize_horizon_stats(
    target_dates: list[date],
    fwd_map: dict[date, dict[int, tuple[float | None, float | None]]],
    horizon: int,
) -> HorizonDistStats:
    rets: list[float] = []
    mdds: list[float] = []
    for d in target_dates:
        h_info = fwd_map.get(d, {}).get(horizon)
        if h_info is None:
            continue
        r, m = h_info
        if r is not None:
            rets.append(r)
        if m is not None:
            mdds.append(m)

    if not rets:
        return HorizonDistStats(horizon, 0, None, None, None, None, None, None, None, None)

    s_rets = sorted(rets)
    n = len(rets)
    return HorizonDistStats(
        horizon_days=horizon,
        n_obs=n,
        mean_ret=statistics.fmean(rets),
        median_ret=statistics.median(s_rets),
        p25_ret=_quantile(s_rets, 0.25),
        p75_ret=_quantile(s_rets, 0.75),
        win_rate=sum(1 for v in rets if v > 0) / float(n),
        neg_rate=sum(1 for v in rets if v < 0) / float(n),
        mean_mdd=statistics.fmean(mdds) if mdds else None,
        worst_mdd=min(mdds) if mdds else None,
    )


def build_cohort_result(
    *,
    cohort_id: str,
    category: str,
    label: str,
    description: str,
    signal_dates: list[date],
    fwd_map: dict[date, dict[int, tuple[float | None, float | None]]],
    horizons: tuple[int, int],
    decluster_gap_days: int,
    extra_metrics: dict[str, Any] | None = None,
) -> tuple[CohortBacktestResult, list[date]]:
    ordered = sorted(set(signal_dates))
    episodes = decluster_dates(ordered, decluster_gap_days)
    all_h = tuple(summarize_horizon_stats(ordered, fwd_map, h) for h in horizons)
    ep_h = tuple(summarize_horizon_stats(episodes, fwd_map, h) for h in horizons)
    return (
        CohortBacktestResult(
            cohort_id=cohort_id,
            category=category,
            label=label,
            description=description,
            signal_days=len(ordered),
            episodes=len(episodes),
            min_date=ordered[0] if ordered else None,
            max_date=ordered[-1] if ordered else None,
            primary_horizons=all_h,
            episode_horizons=ep_h,
            extra_metrics=extra_metrics or {},
        ),
        episodes,
    )


# ----------------------------------------------------------------------
# 数据库读取与多层级实证回测编排
# ----------------------------------------------------------------------


def _fmt_pct(v: float | None, *, signed: bool = True) -> str:
    if v is None:
        return "N/A"
    return f"{v * 100:+.2f}%" if signed else f"{v * 100:.1f}%"


def _fmt_pp(v: float | None) -> str:
    if v is None:
        return "N/A"
    return f"{v * 100:+.2f}pp"


def _render_backtest_markdown(summary: BacktestRunSummary) -> str:
    lines: list[str] = [
        "# Bruce Observer · 十年多层级前瞻收益与回撤实证回测报告（Slice 3.2）",
        "",
        f"> **样本区间**：`{summary.start_date} ~ {summary.end_date}`（共 `{summary.total_trading_days:,}` 个交易日，基准标的：`000300.SH` 沪深 300；L3 口径：`{summary.universe}`）",
        f"> **回测策略预设**：`{summary.strategy}` | **点位对齐纪律**：锚一 GDP 严格按 `published_at <= as_of_date`，锚三国家队严格按法定 `disclosure_deadline <= trade_date`（零财报前视偏差）。",
        "> **核心纪律**：历史统计检验仅用于压力测试框架有效性与边界条件，**状态描述 ≠ 择时指令，不构成任何投资建议**。",
        "",
    ]

    med_cohorts = [c for c in summary.cohorts if c.category != "l3_fake_red"]
    l3_cohorts = [c for c in summary.cohorts if c.category == "l3_fake_red"]

    if med_cohorts:
        lines.extend(
            [
                "## 1. 第一层（L1 环境）× 第二层（L2 结构）前瞻 60D / 120D 收益与最大回撤",
                "",
                "> 注：**严格主口径**执行架构 `valid_count >= 4` 且 `>= 4/6` 同向门禁；**十年有效子集共振口径**在 2016–2026 当期可获有效 L2 项中要求 `>= 2 项同向且 0 反向冲突`，便于在历史早期子集不足 6 项时观察跨周期统计特征。",
                "",
                "| 分档 | 观察组合 | 触发日 / 独立波段 | 60D 均收益(中位) | 60D 胜率 | 60D 均最大回撤(最坏) | 120D 均收益(中位) | 120D 胜率 | 120D 均最大回撤 | 独立波段 60D 均值 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        cat_cn = {
            "l1_l2_strict": "严格 4/6 门禁",
            "l1_l2_10y_resonance": "10Y 零冲突共振",
            "l1_l2_baseline": "单层/基准对照",
        }
        for c in med_cohorts:
            h60, h120 = c.primary_horizons[0], c.primary_horizons[1]
            ep60 = c.episode_horizons[0]
            lines.append(
                f"| {cat_cn.get(c.category, c.category)} | **{c.label}** | {c.signal_days}d / {c.episodes}次 | "
                f"{_fmt_pct(h60.mean_ret)} ({_fmt_pct(h60.median_ret)}) | {_fmt_pct(h60.win_rate, signed=False)} | "
                f"{_fmt_pct(h60.mean_mdd)} ({_fmt_pct(h60.worst_mdd)}) | "
                f"{_fmt_pct(h120.mean_ret)} ({_fmt_pct(h120.median_ret)}) | {_fmt_pct(h120.win_rate, signed=False)} | "
                f"{_fmt_pct(h120.mean_mdd)} | {_fmt_pct(ep60.mean_ret)} |"
            )
        lines.append("")

    if l3_cohorts:
        lines.extend(
            [
                "## 2. 第三层（L3 波动层）极端假红 5–10 交易日均值回归与 L1 相位拆解",
                "",
                "| 极端假红切片 | 触发日 / 独立波段 | 当日均额价差 / 均广度 | 5D 均收益(下跌率) | 5D 均最大回撤 | 10D 均收益(下跌率) | 5D 额价差回归 | 5D 广度回归 | 10D 额价差回归 |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for c in l3_cohorts:
            h5, h10 = c.primary_horizons[0], c.primary_horizons[1]
            ex = c.extra_metrics
            lines.append(
                f"| **{c.label}** | {c.signal_days}d / {c.episodes}次 | "
                f"{_fmt_pp(ex.get('avg_spread'))} / {_fmt_pct(ex.get('avg_breadth'), signed=False)} | "
                f"{_fmt_pct(h5.mean_ret)} ({_fmt_pct(h5.neg_rate, signed=False)}) | {_fmt_pct(h5.mean_mdd)} | "
                f"{_fmt_pct(h10.mean_ret)} ({_fmt_pct(h10.neg_rate, signed=False)}) | "
                f"{_fmt_pp(ex.get('spread_rev_5d'))} | {_fmt_pp(ex.get('breadth_rev_5d'))} | {_fmt_pp(ex.get('spread_rev_10d'))} |"
            )
        lines.append("")

    if summary.events:
        lines.extend(
            [
                "## 3. 典型独立波段事件抽样（前 25 条，完整清单见 `multilayer_backtest_events.csv`）",
                "",
                "| 组合 | 触发日期 | 沪深300点位 | L1 环境 | 截点结构背景 | 短窗前瞻收益 | 短窗最大回撤 | 长窗前瞻收益 |",
                "| :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: |",
            ]
        )
        for ev in summary.events[:25]:
            lines.append(
                f"| {ev.label} | `{ev.trade_date}` | {ev.bench_close:.1f} | {ev.l1_regime or 'N/A'} | "
                f"{ev.context_note} | {_fmt_pct(ev.fwd_ret_short)} | {_fmt_pct(ev.fwd_mdd_short)} | {_fmt_pct(ev.fwd_ret_long)} |"
            )
        lines.append("")

    lines.extend(
        [
            "---",
            "*免责声明：历史回测结果受样本区间、历史制度变迁与公开数据源覆盖窗口制约，不代表未来表现，状态描述 ≠ 择时指令，不构成任何投资建议。*",
        ]
    )
    return "\n".join(lines) + "\n"


def run_multilayer_backtest(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    strategy: str = "all",
    start_date: date = date(2016, 1, 1),
    end_date: date | None = None,
    universe: str = "sh_sz",
    output_dir: Path | None = None,
) -> BacktestRunSummary:
    """运行十年多层级前瞻收益与回撤实证回测并导出 Markdown/CSV 研究报告。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    strat = strategy.strip().lower()
    if strat not in VALID_STRATEGIES:
        raise ValueError(f"不支持的回测策略预设: {strategy!r}，可选：{VALID_STRATEGIES}")
    univ = universe.strip().lower()
    if univ not in ("sh_sz", "all_a"):
        raise ValueError(f"不支持的 L3 口径: {universe!r}，可选：sh_sz / all_a")

    # 1. 读取沪深 300 全量收盘以精确计算前瞻 5/10/60/120D 收益与期间最大回撤
    bench_rows = db.conn.execute(
        """
        SELECT trade_date, close
        FROM raw_index_daily
        WHERE thscode = '000300.SH' AND close IS NOT NULL AND close > 0
        ORDER BY trade_date ASC
        """
    ).fetchall()
    bench_dates = [r[0] for r in bench_rows]
    bench_closes = [float(r[1]) for r in bench_rows]
    bench_close_map = dict(zip(bench_dates, bench_closes))
    fwd_map = compute_multi_horizon_forward_map(bench_dates, bench_closes, horizons=(5, 10, 60, 120))

    # 2. 读取无前视偏差的多层级对齐视图 v_research_multilayer_daily
    ml_sql = """
        SELECT trade_date, bench_close, l1_regime,
               l2_valid_count, l2_high_count, l2_neutral_count, l2_low_count, l2_consensus_strict
        FROM v_research_multilayer_daily
        WHERE trade_date >= ?
    """
    ml_params: list[Any] = [start_date]
    if end_date is not None:
        ml_sql += " AND trade_date <= ?"
        ml_params.append(end_date)
    ml_sql += " ORDER BY trade_date ASC"
    ml_rows = db.conn.execute(ml_sql, ml_params).fetchall()
    ml_by_date = {r[0]: r for r in ml_rows}

    cohorts: list[CohortBacktestResult] = []
    events: list[BacktestEventRecord] = []

    def _add_med_cohort(
        cid: str,
        cat: str,
        lbl: str,
        desc: str,
        matched_dates: list[date],
        record_events: bool = True,
    ) -> None:
        res, eps = build_cohort_result(
            cohort_id=cid,
            category=cat,
            label=lbl,
            description=desc,
            signal_dates=matched_dates,
            fwd_map=fwd_map,
            horizons=(60, 120),
            decluster_gap_days=30,
        )
        cohorts.append(res)
        if record_events:
            for d in eps:
                row = ml_by_date.get(d)
                r60, dd60 = fwd_map.get(d, {}).get(60, (None, None))
                r120, dd120 = fwd_map.get(d, {}).get(120, (None, None))
                note = (
                    f"L2有效{row[3]}/6(低{row[6]}/中{row[5]}/高{row[4]}, {row[7]})"
                    if row
                    else ""
                )
                events.append(
                    BacktestEventRecord(
                        cohort_id=cid,
                        label=lbl,
                        trade_date=d,
                        bench_close=bench_close_map.get(d, 0.0),
                        l1_regime=str(row[2]) if row and row[2] else None,
                        context_note=note,
                        fwd_ret_short=r60,
                        fwd_mdd_short=dd60,
                        fwd_ret_long=r120,
                        fwd_mdd_long=dd120,
                    )
                )

    if strat in ("all", "l1_l2_loose_low"):
        _add_med_cohort(
            "l1_loose_l2_strict_low",
            "l1_l2_strict",
            "L1 偏松 + L2 多数一致(偏低) [严格4/6]",
            "L1=偏松 且 L2 满足 >=4/6 项同时评为偏低",
            [r[0] for r in ml_rows if r[2] == "偏松" and r[7] == "多数一致(偏低)"],
        )
        _add_med_cohort(
            "l1_loose_l2_res_low",
            "l1_l2_10y_resonance",
            "L1 偏松 + L2 偏低共振 (>=2偏低且0偏高)",
            "10年有效子集口径：L1=偏松 且当期已披露有效 L2 至少2项偏低、0项偏高",
            [r[0] for r in ml_rows if r[2] == "偏松" and r[6] >= 2 and r[4] == 0],
        )
        _add_med_cohort(
            "l1_loose_only",
            "l1_l2_baseline",
            "单层对照：仅 L1 偏松",
            "不叠加 L2 结构筛选的 L1 偏松全样本基线",
            [r[0] for r in ml_rows if r[2] == "偏松"],
            record_events=False,
        )

    if strat in ("all", "l1_l2_tight_high"):
        _add_med_cohort(
            "l1_tight_l2_strict_high",
            "l1_l2_strict",
            "L1 偏紧 + L2 多数一致(偏高) [严格4/6]",
            "L1=偏紧 且 L2 满足 >=4/6 项同时评为偏高",
            [r[0] for r in ml_rows if r[2] == "偏紧" and r[7] == "多数一致(偏高)"],
        )
        _add_med_cohort(
            "l1_tight_l2_res_high",
            "l1_l2_10y_resonance",
            "L1 偏紧 + L2 偏高共振 (>=2偏高且0偏低)",
            "10年有效子集口径：L1=偏紧 且当期已披露有效 L2 至少2项偏高、0项偏低",
            [r[0] for r in ml_rows if r[2] == "偏紧" and r[4] >= 2 and r[6] == 0],
        )
        _add_med_cohort(
            "l1_tight_only",
            "l1_l2_baseline",
            "单层对照：仅 L1 偏紧",
            "不叠加 L2 结构筛选的 L1 偏紧全样本基线",
            [r[0] for r in ml_rows if r[2] == "偏紧"],
            record_events=False,
        )

    if strat in ("all", "l1_l2_loose_low", "l1_l2_tight_high"):
        _add_med_cohort(
            "benchmark_unconditional",
            "l1_l2_baseline",
            "全样本无条件基准 (000300.SH)",
            "样本期内所有交易日无条件持有沪深 300 的滚动 60D/120D 分布",
            [r[0] for r in ml_rows],
            record_events=False,
        )

    # 3. L3 极端假红（高额价差 + 窄广度 + 放量）5–10 交易日均值回归
    if strat in ("all", "l3_fake_red"):
        l3_sql = """
            SELECT trade_date, breadth, amount_price_spread, vol_ratio_20d,
                   fwd_5d_breadth, fwd_10d_breadth, fwd_5d_spread, fwd_10d_spread,
                   l1_regime
            FROM v_research_l3_fake_red_daily
            WHERE universe = ?
              AND trade_date >= ?
        """
        l3_params: list[Any] = [univ, start_date]
        if end_date is not None:
            l3_sql += " AND trade_date <= ?"
            l3_params.append(end_date)
        l3_sql += " ORDER BY trade_date ASC"
        l3_rows = db.conn.execute(l3_sql, l3_params).fetchall()
        l3_by_date = {r[0]: r for r in l3_rows}

        def _add_l3_cohort(
            cid: str,
            lbl: str,
            desc: str,
            matched_rows: list[tuple[Any, ...]],
            record_events: bool = True,
        ) -> None:
            dts = [r[0] for r in matched_rows]
            spreads = [float(r[2]) for r in matched_rows if r[2] is not None]
            breadths = [float(r[1]) for r in matched_rows if r[1] is not None]
            vrs = [float(r[3]) for r in matched_rows if r[3] is not None]
            sp_rev_5 = [float(r[6]) - float(r[2]) for r in matched_rows if r[6] is not None and r[2] is not None]
            sp_rev_10 = [float(r[7]) - float(r[2]) for r in matched_rows if r[7] is not None and r[2] is not None]
            br_rev_5 = [float(r[4]) - float(r[1]) for r in matched_rows if r[4] is not None and r[1] is not None]
            br_rev_10 = [float(r[5]) - float(r[1]) for r in matched_rows if r[5] is not None and r[1] is not None]

            extra = {
                "avg_spread": statistics.fmean(spreads) if spreads else None,
                "avg_breadth": statistics.fmean(breadths) if breadths else None,
                "avg_vr20": statistics.fmean(vrs) if vrs else None,
                "spread_rev_5d": statistics.fmean(sp_rev_5) if sp_rev_5 else None,
                "spread_rev_10d": statistics.fmean(sp_rev_10) if sp_rev_10 else None,
                "breadth_rev_5d": statistics.fmean(br_rev_5) if br_rev_5 else None,
                "breadth_rev_10d": statistics.fmean(br_rev_10) if br_rev_10 else None,
            }
            res, eps = build_cohort_result(
                cohort_id=cid,
                category="l3_fake_red",
                label=lbl,
                description=desc,
                signal_dates=dts,
                fwd_map=fwd_map,
                horizons=(5, 10),
                decluster_gap_days=8,
                extra_metrics=extra,
            )
            cohorts.append(res)
            if record_events:
                for d in eps:
                    rr = l3_by_date.get(d)
                    r5, dd5 = fwd_map.get(d, {}).get(5, (None, None))
                    r10, dd10 = fwd_map.get(d, {}).get(10, (None, None))
                    note = (
                        f"额价差{float(rr[2])*100:+.1f}pp / 广度{float(rr[1])*100:.1f}% / 20D量比{float(rr[3]):.2f}x"
                        if rr and rr[2] is not None and rr[1] is not None and rr[3] is not None
                        else ""
                    )
                    events.append(
                        BacktestEventRecord(
                            cohort_id=cid,
                            label=lbl,
                            trade_date=d,
                            bench_close=bench_close_map.get(d, 0.0),
                            l1_regime=str(rr[8]) if rr and rr[8] else None,
                            context_note=note,
                            fwd_ret_short=r5,
                            fwd_mdd_short=dd5,
                            fwd_ret_long=r10,
                            fwd_mdd_long=dd10,
                        )
                    )

        strict_fake_red = [
            r
            for r in l3_rows
            if r[2] is not None
            and r[1] is not None
            and r[3] is not None
            and float(r[2]) >= 0.10
            and float(r[1]) <= 0.40
            and float(r[3]) >= 1.10
        ]
        broad_fake_red = [
            r
            for r in l3_rows
            if r[2] is not None
            and r[1] is not None
            and r[3] is not None
            and float(r[2]) >= 0.08
            and float(r[1]) <= 0.45
            and float(r[3]) >= 1.00
        ]
        _add_l3_cohort(
            "l3_fake_red_strict",
            "L3 极端假红 [严口径: 额价差≥+10pp & 广度≤40% & 量比≥1.1x]",
            "高额价差 + 窄广度 + 放量，检验 5–10 交易日内结构均值回归与指数表现",
            strict_fake_red,
        )
        _add_l3_cohort(
            "l3_fake_red_broad",
            "L3 假红扩展 [宽口径: 额价差≥+8pp & 广度≤45% & 量比≥1.0x]",
            "放宽阈值检验假红 5–10 交易日均值回归稳健性",
            broad_fake_red,
            record_events=False,
        )
        _add_l3_cohort(
            "l3_fake_red_in_l1_loose",
            "相位拆解：L3 极端假红 × L1 偏松背景",
            "验证布鲁斯铁律二（相位比数值更重要）：L1 偏松环境下的极端假红后 5–10D 表现",
            [r for r in strict_fake_red if r[8] == "偏松"],
            record_events=False,
        )
        _add_l3_cohort(
            "l3_fake_red_in_l1_non_loose",
            "相位拆解：L3 极端假红 × L1 非偏松(紧平衡/偏紧)",
            "验证 L1 紧平衡/偏紧背景下的极端假红后 5–10D 回撤风险",
            [r for r in strict_fake_red if r[8] in ("紧平衡", "偏紧")],
            record_events=False,
        )

    all_sample_dates = [r[0] for r in ml_rows]
    eff_start = all_sample_dates[0] if all_sample_dates else None
    eff_end = all_sample_dates[-1] if all_sample_dates else None

    out_dir = output_dir or (cfg.output_dir / "research")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "multilayer_backtest_report.md"
    summary_csv = out_dir / "multilayer_backtest_summary.csv"
    events_csv = out_dir / "multilayer_backtest_events.csv"

    summary = BacktestRunSummary(
        strategy=strat,
        universe=univ,
        start_date=eff_start,
        end_date=eff_end,
        total_trading_days=len(all_sample_dates),
        cohorts=tuple(cohorts),
        events=tuple(sorted(events, key=lambda e: (e.cohort_id, e.trade_date))),
        report_path=report_path,
        summary_csv_path=summary_csv,
        events_csv_path=events_csv,
        elapsed_seconds=time.perf_counter() - t0,
    )

    report_path.write_text(_render_backtest_markdown(summary), encoding="utf-8")

    with summary_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "cohort_id", "category", "label", "signal_days", "episodes", "min_date", "max_date",
                "h1_days", "h1_n", "h1_mean_ret", "h1_median_ret", "h1_win_rate", "h1_neg_rate", "h1_mean_mdd", "h1_worst_mdd",
                "h2_days", "h2_n", "h2_mean_ret", "h2_median_ret", "h2_win_rate", "h2_neg_rate", "h2_mean_mdd", "h2_worst_mdd",
                "ep_h1_mean_ret", "ep_h2_mean_ret",
            ]
        )
        for c in cohorts:
            h1, h2 = c.primary_horizons[0], c.primary_horizons[1]
            e1, e2 = c.episode_horizons[0], c.episode_horizons[1]
            w.writerow(
                [
                    c.cohort_id, c.category, c.label, c.signal_days, c.episodes, c.min_date, c.max_date,
                    h1.horizon_days, h1.n_obs, h1.mean_ret, h1.median_ret, h1.win_rate, h1.neg_rate, h1.mean_mdd, h1.worst_mdd,
                    h2.horizon_days, h2.n_obs, h2.mean_ret, h2.median_ret, h2.win_rate, h2.neg_rate, h2.mean_mdd, h2.worst_mdd,
                    e1.mean_ret, e2.mean_ret,
                ]
            )

    with events_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "cohort_id", "label", "trade_date", "bench_close", "l1_regime",
                "context_note", "fwd_ret_short", "fwd_mdd_short", "fwd_ret_long", "fwd_mdd_long",
            ]
        )
        for ev in summary.events:
            w.writerow(
                [
                    ev.cohort_id, ev.label, ev.trade_date, ev.bench_close, ev.l1_regime,
                    ev.context_note, ev.fwd_ret_short, ev.fwd_mdd_short, ev.fwd_ret_long, ev.fwd_mdd_long,
                ]
            )

    return summary
