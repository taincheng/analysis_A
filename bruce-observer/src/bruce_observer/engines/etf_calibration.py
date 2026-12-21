"""Phase 3 Slice 3.1：19 只宽基 ETF 代表池与份额变化速率公式历史标定引擎。

核心任务与纪律：
1. 管理并校验 `config/etf_pool_19.yaml`（严格覆盖 7 大宽基指数家族共 19 只旗舰 ETF），
   幂等同步至 `ref_etf_pool`；
2. 在 2021–2026 真实上深交所官方每日份额历史数据上，系统对比：
   - **清洗前（raw_uncleaned）** vs **清洗后（cleaned：拆分折算 + 联接转换单日跳变隔离）**；
   - **等权（equal）** vs **家族均衡权重（family_balanced）**；
   - 平滑窗口（`5D / 10D / 20D`）× 上下轨倍数（`1.0σ / 1.5σ / 2.0σ`），滚动 250 日因果构轨（零前视偏差）；
3. 使用沪深 300（`000300.SH`）前瞻 60 交易日（3M）与 120 交易日（6M）收益、胜率与最大回撤
   及去聚簇独立事件（间隔 >= 20 交易日）评估逆向指示效度，严守“状态描述 ≠ 择时指令”与“接近区间 ≠ 已见底/顶”。
"""

from __future__ import annotations

import csv
import math
import statistics
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from bruce_observer.config import AppConfig, L2Settings, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_structure import (
    EtfShareRawRow,
    clean_etf_shares_series,
    compute_l2_etf_flow,
)

REQUIRED_INDEX_FAMILIES: frozenset[str] = frozenset(
    {"hs300", "csi500", "csi1000", "sse50", "chinext", "star50", "a500"}
)


@dataclass(frozen=True)
class EtfPoolMember:
    thscode: str
    name: str
    index_family: str
    weight: float
    is_active: bool
    note: str = ""


@dataclass(frozen=True)
class EtfPoolConfig:
    schema_version: str
    calibrated_version: str
    calibrated_at: str
    calibration_period: str
    smooth_window: int
    band_sigma: float
    band_lookback_days: int
    split_ratio_tol: float
    jump_anomaly_threshold: float
    weighting_scheme: str
    members: tuple[EtfPoolMember, ...]

    def active_weights(self, scheme: str | None = None) -> dict[str, float]:
        eff = scheme or self.weighting_scheme
        if eff == "equal":
            return {m.thscode: 1.0 for m in self.members if m.is_active}
        return {m.thscode: m.weight for m in self.members if m.is_active}


@dataclass(frozen=True)
class ForwardStats:
    fwd_60d_ret: float | None
    fwd_60d_mdd: float | None
    fwd_120d_ret: float | None
    fwd_120d_mdd: float | None


@dataclass(frozen=True)
class CalibrationGridRow:
    cleaning_mode: str         # raw_uncleaned | cleaned
    weighting_scheme: str      # equal | family_balanced
    smooth_window: int
    band_sigma: float
    valid_days: int
    anomalies_detected: int
    split_events_detected: int
    jump_events_detected: int
    upper_signal_days: int
    upper_episodes: int
    upper_fwd_60d_mean: float | None
    upper_fwd_60d_win_rate: float | None
    upper_fwd_60d_mdd_mean: float | None
    upper_fwd_120d_mean: float | None
    upper_fwd_120d_win_rate: float | None
    lower_signal_days: int
    lower_episodes: int
    lower_fwd_60d_mean: float | None
    lower_fwd_60d_win_rate: float | None
    lower_fwd_60d_mdd_mean: float | None
    lower_fwd_120d_mean: float | None
    lower_fwd_120d_win_rate: float | None
    contrarian_spread_60d: float | None
    contrarian_spread_120d: float | None
    episode_spread_60d: float | None


@dataclass(frozen=True)
class EtfCalibrationSummary:
    sample_start: date | None
    sample_end: date | None
    total_trading_days: int
    total_etfs_with_data: int
    anomalies_detected: int
    split_events_detected: int
    jump_events_detected: int
    max_raw_single_day_distortion_pct: float
    grid_rows: tuple[CalibrationGridRow, ...]
    recommended: CalibrationGridRow | None
    raw_baseline_matched: CalibrationGridRow | None
    report_path: Path
    csv_path: Path
    applied: bool


# ----------------------------------------------------------------------
# YAML 配置解析、校验与入库
# ----------------------------------------------------------------------


def load_etf_pool_yaml(yaml_path: Path) -> EtfPoolConfig:
    """加载并严格校验 `config/etf_pool_19.yaml`（19 只活跃宽基 ETF，覆盖 7 大指数家族）。"""
    if not yaml_path.exists():
        raise FileNotFoundError(f"宽基 ETF 池配置文件不存在: {yaml_path}")

    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("etfs"), list):
        raise ValueError(f"宽基 ETF 池配置格式非法（缺少 etfs 列表）: {yaml_path}")

    members: list[EtfPoolMember] = []
    seen: set[str] = set()
    for item in raw["etfs"]:
        code = str(item["thscode"]).strip().upper()
        if code in seen:
            raise ValueError(f"ETF 池存在重复代码: {code}")
        seen.add(code)
        w = float(item.get("weight", 1.0))
        if not math.isfinite(w) or w <= 0:
            raise ValueError(f"ETF {code} 权重非法: {w}")
        members.append(
            EtfPoolMember(
                thscode=code,
                name=str(item["name"]).strip(),
                index_family=str(item["index_family"]).strip(),
                weight=w,
                is_active=bool(item.get("is_active", True)),
                note=str(item.get("note", "")).strip(),
            )
        )

    active = [m for m in members if m.is_active]
    if len(active) != 19:
        raise ValueError(f"宽基 ETF 代表池必须包含恰好 19 只活跃 ETF，当前为 {len(active)} 只")

    families = {m.index_family for m in active}
    missing_fam = REQUIRED_INDEX_FAMILIES - families
    if missing_fam:
        raise ValueError(f"宽基 ETF 代表池缺少必要宽基指数家族: {sorted(missing_fam)}")

    params = raw.get("calibration_params") or {}
    return EtfPoolConfig(
        schema_version=str(raw.get("schema_version", "1.0")),
        calibrated_version=str(raw.get("calibrated_version", "draft_v0")),
        calibrated_at=str(raw.get("calibrated_at", "")),
        calibration_period=str(raw.get("calibration_period", "")),
        smooth_window=int(params.get("smooth_window", 20)),
        band_sigma=float(params.get("band_sigma", 1.5)),
        band_lookback_days=int(params.get("band_lookback_days", 250)),
        split_ratio_tol=float(params.get("split_ratio_tol", 0.02)),
        jump_anomaly_threshold=float(params.get("jump_anomaly_threshold", 0.35)),
        weighting_scheme=str(params.get("weighting_scheme", "family_balanced")),
        members=tuple(members),
    )


def sync_etf_pool_from_yaml(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    yaml_path: Path | None = None,
) -> EtfPoolConfig:
    """将 `config/etf_pool_19.yaml` 幂等同步至 `ref_etf_pool`。"""
    cfg = config or load_config()
    path = yaml_path or cfg.etf_pool_path
    pool_cfg = load_etf_pool_yaml(path)

    active_codes = {m.thscode for m in pool_cfg.members if m.is_active}
    db.conn.execute("BEGIN TRANSACTION")
    try:
        existing = [r[0] for r in db.conn.execute("SELECT thscode FROM ref_etf_pool").fetchall()]
        for old_code in existing:
            if old_code not in active_codes:
                db.conn.execute("UPDATE ref_etf_pool SET is_active = FALSE WHERE thscode = ?", [old_code])
        for m in pool_cfg.members:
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
                [m.thscode, m.name, m.index_family, m.weight, m.is_active, pool_cfg.calibrated_version],
            )
        db.conn.execute("COMMIT")
    except Exception:
        db.conn.execute("ROLLBACK")
        raise
    return pool_cfg


# ----------------------------------------------------------------------
# 纯函数：前瞻收益/回撤计算、清洗前后速率对比与网格标定
# ----------------------------------------------------------------------


def compute_forward_benchmark_stats(
    index_dates: list[date],
    index_closes: list[float],
) -> dict[date, ForwardStats]:
    """为基准指数每个交易日计算严格前瞻 60D / 120D 收益率与期间最大回撤（纯函数）。"""
    n = len(index_dates)
    out: dict[date, ForwardStats] = {}
    for i in range(n):
        c0 = index_closes[i]
        if c0 <= 0:
            continue

        def _horizon(h: int) -> tuple[float | None, float | None]:
            if i + h >= n:
                return None, None
            fwd_ret = index_closes[i + h] / c0 - 1.0
            peak = c0
            max_dd = 0.0
            for k in range(i + 1, i + h + 1):
                ck = index_closes[k]
                if ck > peak:
                    peak = ck
                dd = ck / peak - 1.0
                if dd < max_dd:
                    max_dd = dd
            return fwd_ret, max_dd

        r60, dd60 = _horizon(60)
        r120, dd120 = _horizon(120)
        out[index_dates[i]] = ForwardStats(r60, dd60, r120, dd120)
    return out


def _align_forward_stats(
    signal_date: date,
    bench_dates: list[date],
    bench_map: dict[date, ForwardStats],
) -> ForwardStats | None:
    """将信号日对齐到当日或之后最近一个基准交易日（最大允许 5 个自然日跨休市）。"""
    pos = bisect_left(bench_dates, signal_date)
    if pos >= len(bench_dates):
        return None
    aligned_dt = bench_dates[pos]
    if (aligned_dt - signal_date).days > 5:
        return None
    return bench_map.get(aligned_dt)


def _decluster_episode_dates(signal_dates: list[date], min_gap_days: int = 28) -> list[date]:
    """将连续触发的信号日去聚簇为独立波段事件（相邻事件起点至少间隔 28 自然日 ≈ 20 交易日）。"""
    episodes: list[date] = []
    for d in sorted(signal_dates):
        if not episodes or (d - episodes[-1]).days >= min_gap_days:
            episodes.append(d)
    return episodes


def build_etf_pool_signal_series(
    raw_by_code: dict[str, list[EtfShareRawRow]],
    weights: dict[str, float],
    *,
    clean: bool = True,
    smooth_window: int = 20,
    band_sigma: float = 1.5,
    band_lookback: int = 250,
    min_band_history: int = 40,
    split_ratio_tol: float = 0.02,
    jump_anomaly_threshold: float = 0.35,
) -> tuple[list[tuple[date, float, str]], dict[str, int]]:
    """计算池加权平滑份额变化速率及严格因果上下轨突破信号（对比清洗前 vs 清洗后）。

    返回 `(signals, anom_stats)`，其中每条 signal 为 `(trade_date, smooth_rate, band_status)`。
    """
    by_date_terms: dict[date, list[tuple[float, float]]] = {}
    split_cnt = 0
    jump_cnt = 0
    max_raw_jump_abs = 0.0

    for code, rows in raw_by_code.items():
        if code not in weights:
            continue
        w = weights[code]
        ordered = sorted(
            (r for r in rows if r.raw_shares is not None and math.isfinite(r.raw_shares) and r.raw_shares > 0),
            key=lambda r: r.trade_date,
        )
        if len(ordered) < 2:
            continue

        if clean:
            cleaned = clean_etf_shares_series(
                ordered,
                split_ratio_tol=split_ratio_tol,
                jump_anomaly_threshold=jump_anomaly_threshold,
            )
            for idx, c in enumerate(cleaned):
                if c.is_anomaly_flagged:
                    if c.anomaly_reason and c.anomaly_reason.startswith("split_event"):
                        split_cnt += 1
                    else:
                        jump_cnt += 1
                    if idx > 0 and ordered[idx - 1].raw_shares > 0:
                        raw_chg = abs(ordered[idx].raw_shares / ordered[idx - 1].raw_shares - 1.0)
                        if raw_chg > max_raw_jump_abs:
                            max_raw_jump_abs = raw_chg
                if c.daily_change_rate is None or c.exclude_from_pool_rate:
                    continue
                by_date_terms.setdefault(c.trade_date, []).append((w, c.daily_change_rate))
        else:
            # 未清洗对照基线：直接按原始份额计算相邻日变动（会暴露拆分与联接跳变失真）
            for i in range(1, len(ordered)):
                prev_s = ordered[i - 1].raw_shares
                curr_s = ordered[i].raw_shares
                if prev_s > 0:
                    chg = curr_s / prev_s - 1.0
                    by_date_terms.setdefault(ordered[i].trade_date, []).append((w, chg))

    sorted_dates = sorted(by_date_terms.keys())
    daily_rates: list[tuple[date, float]] = []
    for d in sorted_dates:
        terms = by_date_terms[d]
        w_sum = sum(w for w, _ in terms)
        if w_sum > 0:
            daily_rates.append((d, sum(w * r for w, r in terms) / w_sum))

    signals: list[tuple[date, float, str]] = []
    smooth_hist: list[float] = []
    min_smooth_obs = max(3, smooth_window // 2)

    for i, (d, _) in enumerate(daily_rates):
        if i + 1 < min_smooth_obs:
            continue
        start_i = max(0, i - smooth_window + 1)
        s_rate = sum(daily_rates[j][1] for j in range(start_i, i + 1))
        smooth_hist.append(s_rate)

        if len(smooth_hist) < min_band_history:
            signals.append((d, s_rate, "insufficient_history"))
            continue

        # 严格因果：仅使用截至当日的近 band_lookback 条平滑速率构建均值与标准差
        win = smooth_hist[-band_lookback:]
        mu = statistics.fmean(win)
        sd = statistics.stdev(win) if len(win) >= 2 else 0.0
        if sd <= 1e-9:
            signals.append((d, s_rate, "within_bands"))
            continue

        upper = mu + band_sigma * sd
        lower = mu - band_sigma * sd
        if s_rate > upper:
            status = "above_upper"
        elif s_rate < lower:
            status = "below_lower"
        else:
            status = "within_bands"
        signals.append((d, s_rate, status))

    return signals, {
        "anomalies": split_cnt + jump_cnt,
        "splits": split_cnt,
        "jumps": jump_cnt,
        "max_raw_jump_bps": int(round(max_raw_jump_abs * 10000)),
    }


def evaluate_calibration_grid(
    raw_by_code: dict[str, list[EtfShareRawRow]],
    pool_cfg: EtfPoolConfig,
    bench_dates: list[date],
    bench_closes: list[float],
    *,
    smooth_windows: tuple[int, ...] = (5, 10, 20),
    band_sigmas: tuple[float, ...] = (1.0, 1.5, 2.0),
    band_lookback: int = 250,
    min_band_history: int = 40,
) -> tuple[list[CalibrationGridRow], CalibrationGridRow | None, CalibrationGridRow | None]:
    """在清洗前/清洗后 × 等权/家族均衡 × 平滑窗口 × 轨道倍数网格上评估逆向指示效度。"""
    bench_map = compute_forward_benchmark_stats(bench_dates, bench_closes)
    grid_rows: list[CalibrationGridRow] = []

    for clean_flag, mode_name in ((False, "raw_uncleaned"), (True, "cleaned")):
        for scheme in ("equal", "family_balanced"):
            weights = pool_cfg.active_weights(scheme)
            for sw in smooth_windows:
                for sigma in band_sigmas:
                    sigs, astats = build_etf_pool_signal_series(
                        raw_by_code,
                        weights,
                        clean=clean_flag,
                        smooth_window=sw,
                        band_sigma=sigma,
                        band_lookback=band_lookback,
                        min_band_history=min_band_history,
                        split_ratio_tol=pool_cfg.split_ratio_tol,
                        jump_anomaly_threshold=pool_cfg.jump_anomaly_threshold,
                    )

                    valid_sigs = [s for s in sigs if s[2] != "insufficient_history"]
                    up_dates = [d for d, _, st in valid_sigs if st == "above_upper"]
                    lo_dates = [d for d, _, st in valid_sigs if st == "below_lower"]
                    up_eps = _decluster_episode_dates(up_dates)
                    lo_eps = _decluster_episode_dates(lo_dates)

                    def _agg(dts: list[date], *, positive_is_win: bool) -> tuple[float | None, float | None, float | None, float | None, float | None]:
                        r60s, mdd60s, r120s = [], [], []
                        for dt in dts:
                            fs = _align_forward_stats(dt, bench_dates, bench_map)
                            if fs is None:
                                continue
                            if fs.fwd_60d_ret is not None:
                                r60s.append(fs.fwd_60d_ret)
                            if fs.fwd_60d_mdd is not None:
                                mdd60s.append(fs.fwd_60d_mdd)
                            if fs.fwd_120d_ret is not None:
                                r120s.append(fs.fwd_120d_ret)
                        m60 = statistics.fmean(r60s) if r60s else None
                        w60 = (
                            sum(1 for v in r60s if (v > 0 if positive_is_win else v < 0)) / float(len(r60s))
                            if r60s
                            else None
                        )
                        dd60 = statistics.fmean(mdd60s) if mdd60s else None
                        m120 = statistics.fmean(r120s) if r120s else None
                        w120 = (
                            sum(1 for v in r120s if (v > 0 if positive_is_win else v < 0)) / float(len(r120s))
                            if r120s
                            else None
                        )
                        return m60, w60, dd60, m120, w120

                    u_m60, u_w60, u_dd60, u_m120, u_w120 = _agg(up_dates, positive_is_win=True)
                    l_m60, l_w60, l_dd60, l_m120, l_w120 = _agg(lo_dates, positive_is_win=False)

                    ue_m60, _, _, _, _ = _agg(up_eps, positive_is_win=True)
                    le_m60, _, _, _, _ = _agg(lo_eps, positive_is_win=False)

                    sp60 = (u_m60 - l_m60) if (u_m60 is not None and l_m60 is not None) else None
                    sp120 = (u_m120 - l_m120) if (u_m120 is not None and l_m120 is not None) else None
                    ep_sp60 = (ue_m60 - le_m60) if (ue_m60 is not None and le_m60 is not None) else None

                    grid_rows.append(
                        CalibrationGridRow(
                            cleaning_mode=mode_name,
                            weighting_scheme=scheme,
                            smooth_window=sw,
                            band_sigma=sigma,
                            valid_days=len(valid_sigs),
                            anomalies_detected=astats["anomalies"],
                            split_events_detected=astats["splits"],
                            jump_events_detected=astats["jumps"],
                            upper_signal_days=len(up_dates),
                            upper_episodes=len(up_eps),
                            upper_fwd_60d_mean=u_m60,
                            upper_fwd_60d_win_rate=u_w60,
                            upper_fwd_60d_mdd_mean=u_dd60,
                            upper_fwd_120d_mean=u_m120,
                            upper_fwd_120d_win_rate=u_w120,
                            lower_signal_days=len(lo_dates),
                            lower_episodes=len(lo_eps),
                            lower_fwd_60d_mean=l_m60,
                            lower_fwd_60d_win_rate=l_w60,
                            lower_fwd_60d_mdd_mean=l_dd60,
                            lower_fwd_120d_mean=l_m120,
                            lower_fwd_120d_win_rate=l_w120,
                            contrarian_spread_60d=sp60,
                            contrarian_spread_120d=sp120,
                            episode_spread_60d=ep_sp60,
                        )
                    )

    # 在清洗后组中择优选定推荐参数：要求上下轨均至少触发 2 个独立波段，优先最大化 60D+120D 综合逆向利差
    cleaned_rows = [r for r in grid_rows if r.cleaning_mode == "cleaned"]
    eligible = [
        r
        for r in cleaned_rows
        if r.upper_episodes >= 2
        and r.lower_episodes >= 2
        and r.contrarian_spread_60d is not None
    ]
    if not eligible:
        eligible = [r for r in cleaned_rows if r.contrarian_spread_60d is not None]

    recommended: CalibrationGridRow | None = None
    if eligible:
        def _rank_key(r: CalibrationGridRow) -> float:
            s60 = r.contrarian_spread_60d or 0.0
            s120 = r.contrarian_spread_120d if r.contrarian_spread_120d is not None else s60
            ep = r.episode_spread_60d if r.episode_spread_60d is not None else s60
            return 0.45 * s60 + 0.35 * s120 + 0.20 * ep

        recommended = max(eligible, key=_rank_key)

    raw_matched: CalibrationGridRow | None = None
    if recommended is not None:
        raw_matched = next(
            (
                r
                for r in grid_rows
                if r.cleaning_mode == "raw_uncleaned"
                and r.weighting_scheme == recommended.weighting_scheme
                and r.smooth_window == recommended.smooth_window
                and abs(r.band_sigma - recommended.band_sigma) < 1e-9
            ),
            None,
        )

    return grid_rows, recommended, raw_matched


# ----------------------------------------------------------------------
# 主编排：读取 DB 历史 → 网格标定 → 导出报告 & 可选写回 YAML
# ----------------------------------------------------------------------


def _fmt_pct(v: float | None, signed: bool = True) -> str:
    if v is None:
        return "N/A"
    return f"{v * 100:+.2f}%" if signed else f"{v * 100:.1f}%"


def _render_calibration_markdown(
    summary: EtfCalibrationSummary,
    pool_cfg: EtfPoolConfig,
    anomaly_samples: list[tuple[str, date, float, float, str]],
) -> str:
    rec = summary.recommended
    raw_m = summary.raw_baseline_matched
    lines: list[str] = [
        "# Bruce Observer · 19 只宽基 ETF 代表池与份额变化速率历史标定报告（Slice 3.1）",
        "",
        f"> **样本区间**：`{summary.sample_start} ~ {summary.sample_end}`（有效交易日 `{summary.total_trading_days:,}` 天，覆盖 `{summary.total_etfs_with_data}/19` 只宽基 ETF）",
        "> **基准标的**：沪深 300 指数（`000300.SH`）前瞻 60 交易日（3M）与 120 交易日（6M）收益及最大回撤",
        "> **核心纪律**：坚决不看成交量，仅跟踪清洗后份额变化速率；**“接近历史低/高位区 ≠ 已经见底/顶”**；**状态描述 ≠ 择时指令，不构成任何投资建议**。",
        "",
        "## 1. 数据清洗前后对比（拆分与联接基金跳变隔离）",
        "",
        f"* **检测到异常事件总数**：`{summary.anomalies_detected}` 起（其中疑似份额拆分/合并事件 `{summary.split_events_detected}` 起、联接转换/单日极端跳变 `{summary.jump_events_detected}` 起）；",
        f"* **单日最大原始份额跳变幅度（清洗前失真）**：`{summary.max_raw_single_day_distortion_pct:.1f}%`。",
        "",
    ]

    if rec is not None:
        lines.extend(
            [
                "### 推荐参数下的清洗前 vs 清洗后逆向指示效度对比",
                "",
                "| 对比口径 | 权重方案 | 平滑窗口 | 轨道倍数 | 上轨流入事件(天/独立波段) | 上轨前瞻60D均收益(胜率) | 下轨流出事件(天/独立波段) | 下轨前瞻60D均收益(跌率) | 60D逆向利差(上-下) | 120D逆向利差(上-下) |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for lbl, row in (("清洗后（推荐）", rec), ("清洗前（原始对照）", raw_m)):
            if row is None:
                continue
            lines.append(
                f"| **{lbl}** | `{row.weighting_scheme}` | `{row.smooth_window}D` | `±{row.band_sigma:.1f}σ` | "
                f"{row.upper_signal_days}d / {row.upper_episodes}次 | {_fmt_pct(row.upper_fwd_60d_mean)} ({_fmt_pct(row.upper_fwd_60d_win_rate, False)}) | "
                f"{row.lower_signal_days}d / {row.lower_episodes}次 | {_fmt_pct(row.lower_fwd_60d_mean)} ({_fmt_pct(row.lower_fwd_60d_win_rate, False)}) | "
                f"**{_fmt_pct(row.contrarian_spread_60d)}** | **{_fmt_pct(row.contrarian_spread_120d)}** |"
            )
        lines.append("")

    if anomaly_samples:
        lines.extend(
            [
                "### 典型已拦截/折算异常样本（前 15 条）",
                "",
                "| ETF 代码 | 日期 | 前一日原始份额(亿) | 当日原始份额(亿) | 清洗分类与原因 |",
                "| :--- | :---: | :---: | :---: | :--- |",
            ]
        )
        for code, dt, prev_s, curr_s, reason in anomaly_samples[:15]:
            lines.append(f"| `{code}` | `{dt}` | {prev_s / 1e8:.2f} | {curr_s / 1e8:.2f} | `{reason}` |")
        lines.append("")

    lines.extend(
        [
            "## 2. 参数网格全量实证矩阵（2021–2026）",
            "",
            "| 模式 | 权重 | 窗口 | 轨道 | 上轨天/波段 | 上轨60D均值 | 上轨120D均值 | 下轨天/波段 | 下轨60D均值 | 下轨120D均值 | 60D逆向利差 | 120D逆向利差 |",
            "| :--- | :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |",
        ]
    )
    for r in summary.grid_rows:
        lines.append(
            f"| `{r.cleaning_mode}` | `{r.weighting_scheme}` | `{r.smooth_window}D` | `±{r.band_sigma:.1f}σ` | "
            f"{r.upper_signal_days}/{r.upper_episodes} | {_fmt_pct(r.upper_fwd_60d_mean)} | {_fmt_pct(r.upper_fwd_120d_mean)} | "
            f"{r.lower_signal_days}/{r.lower_episodes} | {_fmt_pct(r.lower_fwd_60d_mean)} | {_fmt_pct(r.lower_fwd_120d_mean)} | "
            f"{_fmt_pct(r.contrarian_spread_60d)} | {_fmt_pct(r.contrarian_spread_120d)} |"
        )

    lines.extend(
        [
            "",
            "## 3. 19 只旗舰宽基 ETF 代表池清单（7 大宽基指数家族）",
            "",
            "| 指数家族 | 代码 | 名称 | 家族均衡权重 | 说明 |",
            "| :--- | :--- | :--- | :---: | :--- |",
        ]
    )
    for m in pool_cfg.members:
        if m.is_active:
            lines.append(f"| `{m.index_family}` | `{m.thscode}` | {m.name} | {m.weight * 100:.1f}% | {m.note} |")

    lines.extend(
        [
            "",
            "---",
            "*免责声明：历史实证统计仅反映过往样本期内的分布特征，不代表未来表现，状态描述 ≠ 择时指令，不构成任何投资建议。*",
        ]
    )
    return "\n".join(lines) + "\n"


def _apply_calibrated_params_to_yaml(
    yaml_path: Path,
    recommended: CalibrationGridRow,
    *,
    calibration_period: str,
    calibrated_at: str,
) -> None:
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    raw["calibrated_version"] = "calibrated_v1"
    raw["calibrated_at"] = calibrated_at
    raw["calibration_period"] = calibration_period
    params = raw.get("calibration_params") or {}
    params["smooth_window"] = int(recommended.smooth_window)
    params["band_sigma"] = float(recommended.band_sigma)
    params["weighting_scheme"] = str(recommended.weighting_scheme)
    raw["calibration_params"] = params
    yaml_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def run_etf_pool_calibration(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    start_date: date = date(2021, 1, 1),
    end_date: date | None = None,
    yaml_path: Path | None = None,
    output_dir: Path | None = None,
    apply_to_yaml: bool = False,
) -> EtfCalibrationSummary:
    """在本地 `raw_etf_shares_daily` + `raw_index_daily(000300.SH)` 上执行 Slice 3.1 历史标定并导出报告。"""
    cfg = config or load_config()
    eff_yaml = yaml_path or cfg.etf_pool_path
    pool_cfg = sync_etf_pool_from_yaml(db, cfg, yaml_path=eff_yaml)

    active_codes = [m.thscode for m in pool_cfg.members if m.is_active]
    placeholders = ", ".join("?" for _ in active_codes)
    sql = f"""
        SELECT thscode, trade_date, raw_shares, COALESCE(split_adj_factor, 1.0), nav
        FROM raw_etf_shares_daily
        WHERE thscode IN ({placeholders})
          AND raw_shares IS NOT NULL AND raw_shares > 0
          AND trade_date >= ?
    """
    params: list[Any] = [*active_codes, start_date]
    if end_date is not None:
        sql += " AND trade_date <= ?"
        params.append(end_date)
    sql += " ORDER BY thscode, trade_date ASC"

    rows_etf = db.conn.execute(sql, params).fetchall()
    raw_by_code: dict[str, list[EtfShareRawRow]] = {}
    all_dates: set[date] = set()
    for code, td, r_sh, fac, nav in rows_etf:
        s_code = str(code)
        all_dates.add(td)
        raw_by_code.setdefault(s_code, []).append(
            EtfShareRawRow(
                thscode=s_code,
                trade_date=td,
                raw_shares=float(r_sh),
                split_adj_factor=float(fac),
                nav=float(nav) if nav is not None else None,
            )
        )

    # 收集清洗异常明细样本用于报告
    anomaly_samples: list[tuple[str, date, float, float, str]] = []
    max_raw_jump_pct = 0.0
    total_splits = 0
    total_jumps = 0
    for code, series in sorted(raw_by_code.items()):
        ordered = sorted(series, key=lambda r: r.trade_date)
        cleaned = clean_etf_shares_series(
            ordered,
            split_ratio_tol=pool_cfg.split_ratio_tol,
            jump_anomaly_threshold=pool_cfg.jump_anomaly_threshold,
        )
        for i, c in enumerate(cleaned):
            if c.is_anomaly_flagged and i > 0:
                prev_r = ordered[i - 1].raw_shares
                curr_r = ordered[i].raw_shares
                pct = abs(curr_r / prev_r - 1.0) * 100.0 if prev_r > 0 else 0.0
                if pct > max_raw_jump_pct:
                    max_raw_jump_pct = pct
                reason = c.anomaly_reason or "anomaly"
                if reason.startswith("split_event"):
                    total_splits += 1
                else:
                    total_jumps += 1
                anomaly_samples.append((code, c.trade_date, prev_r, curr_r, reason))

    anomaly_samples.sort(key=lambda x: abs(x[3] / max(x[2], 1.0) - 1.0), reverse=True)

    # 读取沪深 300 基准日线
    bench_rows = db.conn.execute(
        """
        SELECT trade_date, close
        FROM raw_index_daily
        WHERE thscode = '000300.SH' AND close IS NOT NULL AND close > 0
          AND trade_date >= ?
        ORDER BY trade_date ASC
        """,
        [start_date],
    ).fetchall()
    bench_dates = [r[0] for r in bench_rows]
    bench_closes = [float(r[1]) for r in bench_rows]

    grid_rows, recommended, raw_matched = evaluate_calibration_grid(
        raw_by_code,
        pool_cfg,
        bench_dates,
        bench_closes,
        band_lookback=pool_cfg.band_lookback_days,
    )

    sample_start = min(all_dates) if all_dates else None
    sample_end = max(all_dates) if all_dates else None

    out_dir = output_dir or (cfg.output_dir / "research")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "etf_pool_19_calibration_report.md"
    csv_path = out_dir / "etf_pool_19_calibration_grid.csv"

    applied = False
    if apply_to_yaml and recommended is not None:
        today_str = datetime.now(ZoneInfo(cfg.timezone)).date().isoformat()
        period_str = f"{sample_start} ~ {sample_end}" if sample_start and sample_end else pool_cfg.calibration_period
        _apply_calibrated_params_to_yaml(
            eff_yaml,
            recommended,
            calibration_period=period_str,
            calibrated_at=today_str,
        )
        pool_cfg = sync_etf_pool_from_yaml(db, cfg, yaml_path=eff_yaml)
        # 按标定后的最优窗口与轨道参数重算 calc_l2_etf_flow_daily
        tuned_l2 = L2Settings(
            valuation_high_pct=cfg.l2.valuation_high_pct,
            valuation_low_pct=cfg.l2.valuation_low_pct,
            erp_window_years=cfg.l2.erp_window_years,
            erp_band_sigma=cfg.l2.erp_band_sigma,
            erp_min_coverage_ratio=cfg.l2.erp_min_coverage_ratio,
            national_team_change_threshold_pct=cfg.l2.national_team_change_threshold_pct,
            national_team_min_consecutive_quarters=cfg.l2.national_team_min_consecutive_quarters,
            national_team_coverage_drop_ratio=cfg.l2.national_team_coverage_drop_ratio,
            etf_smooth_short_window=min(5, recommended.smooth_window),
            etf_smooth_long_window=recommended.smooth_window,
            etf_band_sigma=recommended.band_sigma,
            etf_min_band_history_days=cfg.l2.etf_min_band_history_days,
            etf_split_ratio_tol=cfg.l2.etf_split_ratio_tol,
            etf_jump_anomaly_threshold=cfg.l2.etf_jump_anomaly_threshold,
            hk_ma_short=cfg.l2.hk_ma_short,
            hk_ma_long=cfg.l2.hk_ma_long,
            hk_breakout_window=cfg.l2.hk_breakout_window,
        )
        compute_l2_etf_flow(db, cfg, l2_settings=tuned_l2)
        applied = True

    summary = EtfCalibrationSummary(
        sample_start=sample_start,
        sample_end=sample_end,
        total_trading_days=len(all_dates),
        total_etfs_with_data=len(raw_by_code),
        anomalies_detected=total_splits + total_jumps,
        split_events_detected=total_splits,
        jump_events_detected=total_jumps,
        max_raw_single_day_distortion_pct=max_raw_jump_pct,
        grid_rows=tuple(grid_rows),
        recommended=recommended,
        raw_baseline_matched=raw_matched,
        report_path=report_path,
        csv_path=csv_path,
        applied=applied,
    )

    # 写出 Markdown 报告与 CSV 网格明细
    report_path.write_text(_render_calibration_markdown(summary, pool_cfg, anomaly_samples), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "cleaning_mode", "weighting_scheme", "smooth_window", "band_sigma",
                "valid_days", "anomalies_detected", "split_events", "jump_events",
                "upper_days", "upper_episodes", "upper_fwd_60d_mean", "upper_fwd_60d_win_rate",
                "upper_fwd_60d_mdd_mean", "upper_fwd_120d_mean", "upper_fwd_120d_win_rate",
                "lower_days", "lower_episodes", "lower_fwd_60d_mean", "lower_fwd_60d_win_rate",
                "lower_fwd_60d_mdd_mean", "lower_fwd_120d_mean", "lower_fwd_120d_win_rate",
                "contrarian_spread_60d", "contrarian_spread_120d", "episode_spread_60d",
            ]
        )
        for r in grid_rows:
            writer.writerow(
                [
                    r.cleaning_mode, r.weighting_scheme, r.smooth_window, r.band_sigma,
                    r.valid_days, r.anomalies_detected, r.split_events_detected, r.jump_events_detected,
                    r.upper_signal_days, r.upper_episodes, r.upper_fwd_60d_mean, r.upper_fwd_60d_win_rate,
                    r.upper_fwd_60d_mdd_mean, r.upper_fwd_120d_mean, r.upper_fwd_120d_win_rate,
                    r.lower_signal_days, r.lower_episodes, r.lower_fwd_60d_mean, r.lower_fwd_60d_win_rate,
                    r.lower_fwd_60d_mdd_mean, r.lower_fwd_120d_mean, r.lower_fwd_120d_win_rate,
                    r.contrarian_spread_60d, r.contrarian_spread_120d, r.episode_spread_60d,
                ]
            )

    return summary
