"""L1 环境层引擎与央行政策利率锚版本表装载模块。

核心职责与架构红线（docs/ARCHITECTURE.md 第 5.3、6.1 节）：
1. 动态政策利率锚装载：从 `config/policy_rate_anchors.yaml` 幂等同步至 `ref_policy_rate_anchors`，
   按 `as_of_date >= effective_date` 动态匹配当期锚与临时正/逆回购走廊（`-20bp / +50bp`），
   涵盖 `2024-07-08` 走廊创设、`2025-05-08` 1.40% 及 `2026-11-02`（［2026］第13号）
   日常逆回购切换为隔夜 1.25%（走廊 `[1.05%, 1.75%]`）；严禁跨年硬编码固定基准。
2. 明确走廊方向：临时**正**回购（-20bp）是流动性回收下限，临时**逆**回购（+50bp）才是上限。
3. 三组宏观慢变量独立评估（严禁打分制、严禁择时/买卖指令）：
   - 第一组（权益估值 × 无风险利率）：沪深 300 PE 5Y/10Y 滚动分位（自动处理月频历史+日频近期混频去偏）
     × 中债 10Y 收益率 60D 趋势（`down` / `flat` / `up` / `na`）；
   - 第二组（银行体系资金价格）：DR007 及 20D 均值相对当期政策锚 bp、近 20 日触及/逼近临时逆回购上限天数、
     1Y AAA NCD 与央行 OMO 净投放参考；
   - 第三组（汇率与美元息差）：中美 10Y 利差 bp、USDCNH 中期趋势、CNH HIBOR 1W 突发飙升检测（Z-score > 2.5）
     及 2025-04+ 汇率范式切换标记（`fx_regime_shift_flag`：深度倒挂 + HIBOR 宽松 + 人民币走强 → 顺差结汇驱动）。
4. Fail-Closed 诚实原则：缺失、样本覆盖不足或跨期断档时保持 `NULL` / `na` / `数据不足`，严禁填 0 或伪造补齐。
"""

from __future__ import annotations

import math
import statistics
import time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from bruce_observer.config import AppConfig, L1Settings, load_config
from bruce_observer.db import BruceDB

VALID_ANCHOR_REGIMES: frozenset[str] = frozenset(
    {"mlf_dual", "omo_7d_corridor", "omo_on_corridor"}
)
VALID_L1_OVERALL_REGIMES: frozenset[str] = frozenset(
    {"偏松", "紧平衡", "偏紧", "数据不足"}
)
VALID_CN10Y_TRENDS: frozenset[str] = frozenset({"down", "flat", "up", "na"})

L1_PRIMARY_SERIES: tuple[str, ...] = (
    "hs300_pe_ttm",
    "cn_10y_cgb",
    "us_10y_ust",
    "dr007",
    "ncd_1y_aaa",
    "usdcnh",
    "cnh_hibor_1w",
    "cnh_hibor_on",
    "omo_net_injection",
)


@dataclass(frozen=True)
class PolicyRateAnchor:
    """单条央行政策利率锚与临时正逆回购走廊版本记录。"""

    effective_date: date
    anchor_tool: str
    omo_7d_rate: float
    corridor_floor_bp: float | None
    corridor_ceiling_bp: float | None
    corridor_floor_rate: float | None
    corridor_ceiling_rate: float | None
    anchor_regime: str
    note: str

    @property
    def tool_label(self) -> str:
        if self.anchor_regime == "omo_on_corridor" or self.anchor_tool.upper() == "ON_OMO":
            return "隔夜OMO"
        return "7D OMO"


@dataclass(frozen=True)
class PolicyAnchorSyncSummary:
    rows_loaded: int
    min_effective_date: date | None
    max_effective_date: date | None
    latest_anchor: PolicyRateAnchor | None


@dataclass(frozen=True)
class L1CalcSummary:
    anchors_loaded: int
    rows_written: int
    min_date: date | None
    max_date: date | None
    latest_regime: str | None
    latest_fx_regime_shift: bool | None
    elapsed_seconds: float


class _SeriesIndex:
    """单个时间序列的有序只读索引，提供 O(log N) 截点回溯与滚动切片。"""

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
        # 按日期去重保留最后一条
        dedup_dates: list[date] = []
        dedup_vals: list[float] = []
        for d, v in cleaned:
            if dedup_dates and dedup_dates[-1] == d:
                dedup_vals[-1] = v
            else:
                dedup_dates.append(d)
                dedup_vals.append(v)
        self.dates = dedup_dates
        self.values = dedup_vals

    def __len__(self) -> int:
        return len(self.dates)

    def latest_as_of(
        self,
        as_of_date: date,
        max_carry_days: int,
    ) -> tuple[date, float, int] | None:
        """返回不晚于 as_of_date 且距其不超过 max_carry_days 自然日的最新观测。"""
        if not self.dates:
            return None
        idx = bisect_right(self.dates, as_of_date) - 1
        if idx < 0:
            return None
        obs_dt = self.dates[idx]
        if (as_of_date - obs_dt).days > max_carry_days:
            return None
        return obs_dt, self.values[idx], idx

    def lag_value(self, idx: int, lag_obs: int) -> float | None:
        """返回索引 idx 之前第 lag_obs 个观测值（越界返回 None）。"""
        target = idx - lag_obs
        if target < 0 or target >= len(self.values):
            return None
        return self.values[target]

    def trailing_pairs(self, idx: int, window: int) -> list[tuple[date, float]]:
        """返回含 idx 在内的最近最多 window 个观测对。"""
        start = max(0, idx - window + 1)
        return [(self.dates[i], self.values[i]) for i in range(start, idx + 1)]

    def preceding_values(self, idx: int, window: int) -> list[float]:
        """返回严格早于 idx 的最近最多 window 个观测值（不含 idx 当日）。"""
        start = max(0, idx - window)
        return self.values[start:idx]


# ----------------------------------------------------------------------
# 政策利率锚 YAML 解析、校验、入库与历史匹配
# ----------------------------------------------------------------------


def load_policy_anchors_yaml(yaml_path: Path) -> list[PolicyRateAnchor]:
    """解析并校验 `config/policy_rate_anchors.yaml`，返回按生效日升序排列的锚列表。"""
    if not yaml_path.exists():
        raise FileNotFoundError(f"政策利率锚配置文件不存在: {yaml_path}")

    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("anchors"), list):
        raise ValueError(f"政策利率锚配置格式非法（缺少 anchors 列表）: {yaml_path}")

    anchors_raw = raw["anchors"]
    if not anchors_raw:
        raise ValueError(f"政策利率锚配置为空: {yaml_path}")

    parsed: list[PolicyRateAnchor] = []
    seen_dates: set[date] = set()

    for idx, item in enumerate(anchors_raw):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx + 1} 条锚配置不是映射对象")

        eff_raw = item.get("effective_date")
        if isinstance(eff_raw, date) and not isinstance(eff_raw, datetime):
            eff_date = eff_raw
        else:
            eff_date = date.fromisoformat(str(eff_raw).strip())

        if eff_date in seen_dates:
            raise ValueError(f"政策利率锚存在重复生效日期: {eff_date}")
        seen_dates.add(eff_date)

        rate = float(item["omo_7d_rate"])
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"政策利率锚 {eff_date} 的基准利率非法: {rate}")

        floor_bp_raw = item.get("corridor_floor_bp")
        ceil_bp_raw = item.get("corridor_ceiling_bp")
        floor_bp = float(floor_bp_raw) if floor_bp_raw is not None else None
        ceil_bp = float(ceil_bp_raw) if ceil_bp_raw is not None else None

        if (floor_bp is None) != (ceil_bp is None):
            raise ValueError(f"政策利率锚 {eff_date} 走廊上下限必须同时配置或同时为空")

        floor_rate: float | None = None
        ceil_rate: float | None = None
        if floor_bp is not None and ceil_bp is not None:
            if not (floor_bp < 0 < ceil_bp):
                raise ValueError(
                    f"政策利率锚 {eff_date} 走廊方向非法：下限(临时正回购)应 < 0 < 上限(临时逆回购)，"
                    f"实际 floor={floor_bp}bp, ceiling={ceil_bp}bp"
                )
            floor_rate = round(rate + floor_bp / 100.0, 6)
            ceil_rate = round(rate + ceil_bp / 100.0, 6)

        regime = str(item.get("anchor_regime", "")).strip()
        if regime not in VALID_ANCHOR_REGIMES:
            raise ValueError(
                f"政策利率锚 {eff_date} 的 anchor_regime={regime!r} 不在允许集合 {sorted(VALID_ANCHOR_REGIMES)} 内"
            )

        tool = str(item.get("anchor_tool") or ("ON_OMO" if regime == "omo_on_corridor" else "7D_OMO")).strip()
        note = str(item.get("note", "")).strip()

        parsed.append(
            PolicyRateAnchor(
                effective_date=eff_date,
                anchor_tool=tool,
                omo_7d_rate=rate,
                corridor_floor_bp=floor_bp,
                corridor_ceiling_bp=ceil_bp,
                corridor_floor_rate=floor_rate,
                corridor_ceiling_rate=ceil_rate,
                anchor_regime=regime,
                note=note,
            )
        )

    parsed.sort(key=lambda a: a.effective_date)
    return parsed


def sync_policy_rate_anchors(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    yaml_path: Path | None = None,
) -> PolicyAnchorSyncSummary:
    """幂等将 `config/policy_rate_anchors.yaml` 同步入库 `ref_policy_rate_anchors`。"""
    cfg = config or load_config()
    path = yaml_path or cfg.policy_anchors_path
    run_id = db.start_etl_run("sync_policy_rate_anchors", str(path.name))
    try:
        anchors = load_policy_anchors_yaml(path)
        rows = [
            (
                a.effective_date,
                a.omo_7d_rate,
                a.corridor_floor_bp,
                a.corridor_ceiling_bp,
                a.corridor_floor_rate,
                a.corridor_ceiling_rate,
                a.anchor_regime,
                a.note,
            )
            for a in anchors
        ]
        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM ref_policy_rate_anchors")
            db.conn.executemany(
                """
                INSERT INTO ref_policy_rate_anchors (
                    effective_date, omo_7d_rate, corridor_floor_bp, corridor_ceiling_bp,
                    corridor_floor_rate, corridor_ceiling_rate, anchor_regime, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        latest = anchors[-1] if anchors else None
        db.finish_etl_run(
            run_id,
            status="success",
            rows_affected=len(anchors),
            as_of_date=latest.effective_date if latest else None,
        )
        return PolicyAnchorSyncSummary(
            rows_loaded=len(anchors),
            min_effective_date=anchors[0].effective_date if anchors else None,
            max_effective_date=latest.effective_date if latest else None,
            latest_anchor=latest,
        )
    except Exception as exc:
        db.finish_etl_run(
            run_id,
            status="failed",
            rows_affected=0,
            error_message=f"{type(exc).__name__}: {exc}",
        )
        raise


def load_policy_anchors_from_db(db: BruceDB) -> list[PolicyRateAnchor]:
    """从 DuckDB `ref_policy_rate_anchors` 读取按生效日升序排列的政策利率锚。"""
    rows = db.conn.execute(
        """
        SELECT effective_date, omo_7d_rate, corridor_floor_bp, corridor_ceiling_bp,
               corridor_floor_rate, corridor_ceiling_rate, anchor_regime, note
        FROM ref_policy_rate_anchors
        ORDER BY effective_date ASC
        """
    ).fetchall()
    result: list[PolicyRateAnchor] = []
    for r in rows:
        regime = str(r[6])
        tool = "ON_OMO" if regime == "omo_on_corridor" else "7D_OMO"
        result.append(
            PolicyRateAnchor(
                effective_date=r[0],
                anchor_tool=tool,
                omo_7d_rate=float(r[1]),
                corridor_floor_bp=float(r[2]) if r[2] is not None else None,
                corridor_ceiling_bp=float(r[3]) if r[3] is not None else None,
                corridor_floor_rate=float(r[4]) if r[4] is not None else None,
                corridor_ceiling_rate=float(r[5]) if r[5] is not None else None,
                anchor_regime=regime,
                note=str(r[7] or ""),
            )
        )
    return result


def lookup_policy_anchor(
    anchors: list[PolicyRateAnchor],
    target_date: date,
) -> PolicyRateAnchor | None:
    """严格按 `effective_date <= target_date` 返回目标日期生效的政策利率锚（Fail-Closed）。"""
    if not anchors:
        return None
    eff_dates = [a.effective_date for a in anchors]
    idx = bisect_right(eff_dates, target_date) - 1
    if idx < 0:
        return None
    return anchors[idx]


# ----------------------------------------------------------------------
# 纯函数：L1 各分项数学计算与定性规则（可直接单测）
# ----------------------------------------------------------------------


def compute_rolling_pe_percentile(
    dates: list[date],
    values: list[float],
    as_of_date: date,
    years: int,
    *,
    min_coverage_ratio: float = 0.80,
    max_carry_days: int = 45,
) -> float | None:
    """计算沪深 300 PE 近 N 年滚动历史分位（返回值域 `[0.0, 1.0]`，含混频去偏）。

    混频去偏说明：
    实盘 `hs300_pe_ttm` 历史为月频（乐咕乐股）、近期约 20 日为日频（中证指数官网）。
    若直接对原始行算分位，近期日频样本会获得约 20 倍权重，严重扭曲历史分位。
    当窗口内中位观测间隔 `> 5` 天时，自动按自然月归并（每月取最晚一条观测），
    确保窗口内每个月份等权；若窗口本身为均匀日频，则保留全部日频样本。
    """
    if not dates or len(dates) != len(values):
        return None

    end_idx = bisect_right(dates, as_of_date) - 1
    if end_idx < 0:
        return None
    latest_dt = dates[end_idx]
    if (as_of_date - latest_dt).days > max_carry_days:
        return None
    current_val = values[end_idx]
    if not math.isfinite(current_val) or current_val <= 0:
        return None

    window_start = as_of_date - timedelta(days=round(years * 365.25))
    start_idx = bisect_right(dates, window_start - timedelta(days=1))
    win_dates = dates[start_idx : end_idx + 1]
    win_vals = values[start_idx : end_idx + 1]

    # 仅保留正有效值
    pairs = [(d, v) for d, v in zip(win_dates, win_vals) if math.isfinite(v) and v > 0]
    if len(pairs) < 12:
        return None

    min_required_span = int(years * 365 * min_coverage_ratio)
    if (as_of_date - pairs[0][0]).days < min_required_span:
        return None

    gaps = [
        (pairs[i][0] - pairs[i - 1][0]).days
        for i in range(1, len(pairs))
        if (pairs[i][0] - pairs[i - 1][0]).days > 0
    ]
    median_gap = statistics.median(gaps) if gaps else 0.0

    if median_gap > 5.0:
        # 历史为月频/低频（或月频+近期日频混频）：按 (year, month) 取该月最新观测，消除近期日频过采样偏差
        monthly_latest: dict[tuple[int, int], float] = {}
        for d, v in pairs:
            monthly_latest[(d.year, d.month)] = v
        sample = list(monthly_latest.values())
    else:
        sample = [v for _, v in pairs]

    n = len(sample)
    if n < 2:
        return None

    less = sum(1 for v in sample if v < current_val)
    equal = sum(1 for v in sample if v == current_val)
    pct = (less + 0.5 * max(equal - 1, 0)) / float(n - 1)
    return max(0.0, min(1.0, pct))


def classify_cn10y_trend_60d(
    current_val: float | None,
    prev_60d_val: float | None,
    *,
    flat_threshold_bp: float = 10.0,
) -> str:
    """判定 10Y 国债收益率 60 交易日趋势方向：`down` / `flat` / `up` / `na`。"""
    if current_val is None or prev_60d_val is None:
        return "na"
    delta_bp = (current_val - prev_60d_val) * 100.0
    if delta_bp <= -flat_threshold_bp:
        return "down"
    if delta_bp >= flat_threshold_bp:
        return "up"
    return "flat"


def compute_dr007_window_metrics(
    trailing_dr007: list[tuple[date, float]],
    anchors: list[PolicyRateAnchor],
    *,
    touch_buffer_bp: float = 5.0,
) -> tuple[float | None, float | None, int | None]:
    """计算近 N 日 DR007 均值、逐日锚定利差均值（bp）及触及/逼近临时逆回购上限天数。

    重要：逐日匹配该日真实生效的政策锚与走廊上限，防止跨调整日（如 2026-11-02）拿错基准。
    若窗口内所有日期均处于无走廊时期（2024-07-08 之前），`corridor_ceiling_touch_20d` 返回 `None`。
    """
    if not trailing_dr007:
        return None, None, None

    avg_dr007 = sum(v for _, v in trailing_dr007) / float(len(trailing_dr007))

    spreads: list[float] = []
    corridor_obs = 0
    touches = 0
    buffer_pct = touch_buffer_bp / 100.0

    for d, v in trailing_dr007:
        anc = lookup_policy_anchor(anchors, d)
        if anc is not None:
            spreads.append((v - anc.omo_7d_rate) * 100.0)
            if anc.corridor_ceiling_rate is not None:
                corridor_obs += 1
                if v >= anc.corridor_ceiling_rate - buffer_pct - 1e-12:
                    touches += 1

    avg_spread_bp = (sum(spreads) / float(len(spreads))) if spreads else None
    ceiling_touches = touches if corridor_obs > 0 else None
    return avg_dr007, avg_spread_bp, ceiling_touches


def compute_hibor_zscore(
    current_val: float | None,
    preceding_vals: list[float],
    *,
    min_obs: int = 20,
) -> float | None:
    """计算 CNH HIBOR 1W 相对前 N 日滚动分布的 Z-score（严格不含当日，防自污染）。"""
    if current_val is None or len(preceding_vals) < min_obs:
        return None
    mean_v = statistics.fmean(preceding_vals)
    std_v = statistics.stdev(preceding_vals)
    if std_v <= 1e-6:
        return None
    return (current_val - mean_v) / std_v


def detect_fx_regime_shift(
    *,
    cn_us_10y_spread_bp: float | None,
    usdcnh: float | None,
    usdcnh_chg_60d_pct: float | None,
    usdcnh_chg_120d_pct: float | None,
    cnh_hibor_1w: float | None,
    hibor_spike: bool,
    deep_inversion_bp: float = -180.0,
    hibor_loose_max_pct: float = 3.0,
) -> bool | None:
    """检测 2025-04+ 汇率范式切换（顺差结汇主导，老利差范式失效）。

    判定条件（三者同时满足）：
    1. 中美 10Y 利差深度倒挂（`<= deep_inversion_bp`，默认 `-180bp`）；
    2. 离岸 CNH HIBOR 1W 维持宽松（`<= 3.0%` 且无 Z-score 突发飙升，即非央行强抽流动性干预）；
    3. 人民币中期走强（USDCNH 近 60D 跌 >= 0.5%，或近 120D 跌 >= 1.0% 且近 60D 未显著走弱）。
    """
    if cn_us_10y_spread_bp is None or usdcnh is None or cnh_hibor_1w is None:
        return None
    if usdcnh_chg_60d_pct is None and usdcnh_chg_120d_pct is None:
        return None

    deep_inversion = cn_us_10y_spread_bp <= deep_inversion_bp
    hibor_loose = (cnh_hibor_1w <= hibor_loose_max_pct) and (not hibor_spike)
    rmb_strengthening = (
        (usdcnh_chg_60d_pct is not None and usdcnh_chg_60d_pct <= -0.5)
        or (
            usdcnh_chg_120d_pct is not None
            and usdcnh_chg_120d_pct <= -1.0
            and (usdcnh_chg_60d_pct is None or usdcnh_chg_60d_pct <= 0.5)
        )
    )
    return bool(deep_inversion and hibor_loose and rmb_strengthening)


def evaluate_l1_regime(
    *,
    hs300_pe: float | None,
    hs300_pe_pct_5y: float | None,
    hs300_pe_pct_10y: float | None,
    cn_10y_cgb: float | None,
    cn_10y_trend_60d: str,
    dr007: float | None,
    dr007_20d_avg: float | None,
    anchor: PolicyRateAnchor | None,
    dr007_spread_bp: float | None,
    dr007_20d_spread_bp: float | None,
    corridor_ceiling_touch_20d: int | None,
    ncd_1y_aaa: float | None,
    omo_net_5d_yi: float | None,
    cn_us_10y_spread_bp: float | None,
    usdcnh: float | None,
    usdcnh_chg_60d_pct: float | None,
    cnh_hibor_1w: float | None,
    hibor_zscore: float | None,
    hibor_spike: bool,
    fx_regime_shift_flag: bool | None,
) -> tuple[str, str]:
    """三组宏观状态规则综合（零打分、非择时），返回 `(overall_regime, rationale)`。

    返回枚举严格限定为：`偏松` | `紧平衡` | `偏紧` | `数据不足`。
    """
    rationale_parts: list[str] = []

    # ------------------------------------------------------------------
    # 第一组：权益估值水位 × 10Y 无风险利率趋势
    # ------------------------------------------------------------------
    pe_pct_ref = hs300_pe_pct_5y if hs300_pe_pct_5y is not None else hs300_pe_pct_10y
    g1_state: str = "na"
    if cn_10y_trend_60d != "na":
        pe_low = pe_pct_ref is not None and pe_pct_ref <= 0.35
        pe_high = pe_pct_ref is not None and pe_pct_ref >= 0.70
        if cn_10y_trend_60d == "down":
            g1_state = "balanced" if pe_high else "loose"
        elif cn_10y_trend_60d == "up":
            g1_state = "tight" if (pe_high or (pe_pct_ref is not None and pe_pct_ref >= 0.50)) else "balanced"
        else:  # flat
            g1_state = "loose" if pe_low else "balanced"

    if hs300_pe is not None or cn_10y_cgb is not None:
        pe_txt = (
            f"沪深300 PE={hs300_pe:.2f}"
            + (
                f"(5Y分位{hs300_pe_pct_5y * 100:.1f}%"
                + (f"/10Y分位{hs300_pe_pct_10y * 100:.1f}%)" if hs300_pe_pct_10y is not None else ")")
                if hs300_pe_pct_5y is not None
                else (f"(10Y分位{hs300_pe_pct_10y * 100:.1f}%)" if hs300_pe_pct_10y is not None else "(分位样本不足)")
            )
            if hs300_pe is not None
            else "沪深300 PE=N/A"
        )
        trend_cn = {"down": "下行", "flat": "走平", "up": "上行", "na": "N/A"}.get(cn_10y_trend_60d, "N/A")
        cgb_txt = f"中债10Y={cn_10y_cgb:.2f}%(60D趋势:{trend_cn})" if cn_10y_cgb is not None else "中债10Y=N/A"
        g1_note = ""
        if g1_state == "loose":
            g1_note = "→分母友好(极度左侧背景)"
        elif g1_state == "tight":
            g1_note = "→估值×利率偏紧"
        elif pe_pct_ref is not None and pe_pct_ref >= 0.70 and cn_10y_trend_60d == "down":
            g1_note = "→利率下行但估值分位已处高位(注意高分位钝化)"
        rationale_parts.append(f"[估值×利率] {pe_txt}，{cgb_txt}{g1_note}")
    else:
        rationale_parts.append("[估值×利率] 数据缺失(N/A)")

    # ------------------------------------------------------------------
    # 第二组：银行体系资金价格（DR007 相对动态政策锚 & 临时正逆回购走廊）
    # ------------------------------------------------------------------
    g2_state: str = "na"
    eff_spread_bp = dr007_20d_spread_bp if dr007_20d_spread_bp is not None else dr007_spread_bp
    if dr007 is not None and anchor is not None and eff_spread_bp is not None:
        touches = corridor_ceiling_touch_20d or 0
        if touches >= 2 or eff_spread_bp >= 25.0 or (touches == 1 and eff_spread_bp >= 15.0):
            g2_state = "tight"
        elif eff_spread_bp <= 5.0 and touches == 0:
            g2_state = "loose"
        else:
            g2_state = "balanced"

    if dr007 is not None and anchor is not None:
        corridor_txt = (
            f"走廊[{anchor.corridor_floor_rate:.2f}%,{anchor.corridor_ceiling_rate:.2f}%]"
            f"/近20D触上限{corridor_ceiling_touch_20d if corridor_ceiling_touch_20d is not None else 'N/A'}次"
            if anchor.corridor_ceiling_rate is not None and anchor.corridor_floor_rate is not None
            else "无窄走廊机制(mlf_dual期)"
        )
        avg_txt = f"20D均{dr007_20d_avg:.2f}%" if dr007_20d_avg is not None else "20D均N/A"
        sp_txt = f"{dr007_spread_bp:+.1f}bp" if dr007_spread_bp is not None else "N/A"
        ncd_txt = f"，1Y AAA NCD={ncd_1y_aaa:.2f}%" if ncd_1y_aaa is not None else ""
        omo_txt = f"，近5D OMO净投放={omo_net_5d_yi:+.0f}亿" if omo_net_5d_yi is not None else ""
        rationale_parts.append(
            f"[资金价] DR007={dr007:.2f}%({avg_txt}) vs {anchor.tool_label}锚{anchor.omo_7d_rate:.2f}%({sp_txt}，"
            f"{corridor_txt}){ncd_txt}{omo_txt}"
        )
    elif dr007 is not None:
        rationale_parts.append(f"[资金价] DR007={dr007:.2f}%，但该日期早于政策利率锚版本表起点(N/A)")
    else:
        ncd_only = f"（1Y AAA NCD={ncd_1y_aaa:.2f}%）" if ncd_1y_aaa is not None else ""
        rationale_parts.append(f"[资金价] DR007 暂缺(N/A){ncd_only}")

    # ------------------------------------------------------------------
    # 第三组：汇率与美元息差外部约束（含 HIBOR 飙升与 2025-04+ 范式切换）
    # ------------------------------------------------------------------
    g3_state: str = "na"
    if cn_us_10y_spread_bp is not None and usdcnh is not None and cnh_hibor_1w is not None:
        if hibor_spike or (
            cn_us_10y_spread_bp <= -150.0
            and not fx_regime_shift_flag
            and usdcnh_chg_60d_pct is not None
            and usdcnh_chg_60d_pct >= 1.5
        ):
            g3_state = "tight"
        elif fx_regime_shift_flag or (cn_us_10y_spread_bp > -100.0 and not hibor_spike):
            g3_state = "loose"
        else:
            g3_state = "balanced"

        fx_tags: list[str] = []
        if hibor_spike and hibor_zscore is not None:
            fx_tags.append(f"CNH HIBOR突发飙升(Z={hibor_zscore:.2f}>2.5，离岸流动性明显收紧)")
        if fx_regime_shift_flag:
            fx_tags.append("触发2025-04+范式切换(深度倒挂+HIBOR宽松+人民币走强，顺差结汇主导，老利差规律失效)")
        tag_suffix = f"；{'；'.join(fx_tags)}" if fx_tags else ""
        rationale_parts.append(
            f"[汇率息差] 中美10Y利差={cn_us_10y_spread_bp:+.0f}bp，USDCNH={usdcnh:.4f}，"
            f"CNH HIBOR 1W={cnh_hibor_1w:.2f}%{tag_suffix}"
        )
    else:
        rationale_parts.append("[汇率息差] 数据不完整(N/A)")

    # ------------------------------------------------------------------
    # 综合宏观环境定性（无数值打分，覆盖不足 <2/3 组强制 Fail-Closed `数据不足`）
    # ------------------------------------------------------------------
    states = [s for s in (g1_state, g2_state, g3_state) if s != "na"]
    n_valid = len(states)
    n_tight = sum(1 for s in states if s == "tight")
    n_loose = sum(1 for s in states if s == "loose")

    if n_valid < 2:
        overall = "数据不足"
        rationale_parts.append(f"[综合] 有效维度仅 {n_valid}/3（不足2组），按 Fail-Closed 记为数据不足")
    elif g2_state != "na":
        touches = corridor_ceiling_touch_20d or 0
        if n_tight >= 2 or (g2_state == "tight" and (touches >= 2 or n_loose == 0)):
            overall = "偏紧"
        elif g2_state == "loose" and n_tight == 0:
            overall = "偏松"
        else:
            overall = "紧平衡"
        rationale_parts.append(
            f"[综合] 三组状态({n_valid}/3有效)：估值利率={g1_state}/资金价={g2_state}/汇率息差={g3_state} → {overall}（状态描述≠择时指令）"
        )
    else:
        # 历史回溯段 DR007 暂缺，仅基于估值×利率 + 汇率息差 2/3 组评估并显式标注
        if n_tight >= 2 or (g1_state == "tight" and g3_state != "loose"):
            overall = "偏紧"
        elif g1_state == "loose" and g3_state != "tight":
            overall = "偏松"
        else:
            overall = "紧平衡"
        rationale_parts.append(
            f"[综合] 有效维度 2/3（DR007缺失）：估值利率={g1_state}/汇率息差={g3_state} → {overall}（状态描述≠择时指令）"
        )

    assert overall in VALID_L1_OVERALL_REGIMES
    return overall, " | ".join(rationale_parts)


# ----------------------------------------------------------------------
# 主编排入口：读取 raw_macro_series -> 计算并落盘 calc_l1_environment
# ----------------------------------------------------------------------


def _load_macro_series_indices(db: BruceDB) -> dict[str, _SeriesIndex]:
    placeholders = ", ".join("?" for _ in L1_PRIMARY_SERIES)
    rows = db.conn.execute(
        f"""
        SELECT series_id, obs_date, value
        FROM raw_macro_series
        WHERE series_id IN ({placeholders})
          AND value IS NOT NULL
        ORDER BY series_id, obs_date ASC
        """,
        list(L1_PRIMARY_SERIES),
    ).fetchall()

    grouped: dict[str, list[tuple[date, float]]] = {sid: [] for sid in L1_PRIMARY_SERIES}
    for sid, obs_dt, val in rows:
        grouped[str(sid)].append((obs_dt, float(val)))

    return {sid: _SeriesIndex(pairs) for sid, pairs in grouped.items()}


def _build_target_dates(indices: dict[str, _SeriesIndex]) -> list[date]:
    """构建 L1 评估日期序列：取核心日频宏观序列观测日的有序并集（无日频时回退至 PE 序列）。"""
    daily_keys = ("cn_10y_cgb", "dr007", "usdcnh", "cnh_hibor_1w", "ncd_1y_aaa", "us_10y_ust")
    date_set: set[date] = set()
    for k in daily_keys:
        date_set.update(indices[k].dates)
    if not date_set:
        date_set.update(indices["hs300_pe_ttm"].dates)
    return sorted(date_set)


def compute_l1_environment(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    yaml_path: Path | None = None,
    l1_settings: L1Settings | None = None,
) -> L1CalcSummary:
    """装载央行政策利率锚并计算全历史 `calc_l1_environment` 派生表。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    st = l1_settings or cfg.l1

    anchor_sum = sync_policy_rate_anchors(db, cfg, yaml_path=yaml_path)
    anchors = load_policy_anchors_from_db(db)

    run_id = db.start_etl_run("calc_l1_environment", "raw_macro_series + ref_policy_rate_anchors")
    try:
        indices = _load_macro_series_indices(db)
        target_dates = _build_target_dates(indices)

        pe_idx = indices["hs300_pe_ttm"]
        cgb_idx = indices["cn_10y_cgb"]
        ust_idx = indices["us_10y_ust"]
        dr_idx = indices["dr007"]
        ncd_idx = indices["ncd_1y_aaa"]
        fx_idx = indices["usdcnh"]
        hibor_idx = indices["cnh_hibor_1w"]
        omo_idx = indices["omo_net_injection"]

        now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)
        output_rows: list[tuple[Any, ...]] = []

        for dt in target_dates:
            # --- 第一组：沪深300 PE + 10Y国债 ---
            pe_hit = pe_idx.latest_as_of(dt, st.pe_carry_days)
            hs300_pe = pe_hit[1] if pe_hit is not None else None
            hs300_pe_pct_5y = (
                compute_rolling_pe_percentile(
                    pe_idx.dates,
                    pe_idx.values,
                    dt,
                    5,
                    min_coverage_ratio=st.pe_pct_min_coverage_ratio,
                    max_carry_days=st.pe_carry_days,
                )
                if hs300_pe is not None
                else None
            )
            hs300_pe_pct_10y = (
                compute_rolling_pe_percentile(
                    pe_idx.dates,
                    pe_idx.values,
                    dt,
                    10,
                    min_coverage_ratio=st.pe_pct_min_coverage_ratio,
                    max_carry_days=st.pe_carry_days,
                )
                if hs300_pe is not None
                else None
            )

            cgb_hit = cgb_idx.latest_as_of(dt, st.daily_carry_days)
            cn_10y_cgb = cgb_hit[1] if cgb_hit is not None else None
            cn_10y_prev60 = cgb_idx.lag_value(cgb_hit[2], st.cn10y_trend_window) if cgb_hit is not None else None
            cn_10y_trend_60d = classify_cn10y_trend_60d(
                cn_10y_cgb,
                cn_10y_prev60,
                flat_threshold_bp=st.cn10y_trend_flat_bp,
            )

            # --- 第二组：DR007 / 动态政策锚 / 临时正逆回购走廊 / NCD / OMO ---
            anchor = lookup_policy_anchor(anchors, dt)
            omo_anchor_rate = anchor.omo_7d_rate if anchor is not None else None

            dr_hit = dr_idx.latest_as_of(dt, st.daily_carry_days)
            dr007 = dr_hit[1] if dr_hit is not None else None
            dr007_spread_bp = (
                (dr007 - omo_anchor_rate) * 100.0
                if (dr007 is not None and omo_anchor_rate is not None)
                else None
            )
            if dr_hit is not None:
                trailing_dr = dr_idx.trailing_pairs(dr_hit[2], st.dr007_avg_window)
                dr007_20d_avg, dr007_20d_spread_bp, corridor_ceiling_touch_20d = (
                    compute_dr007_window_metrics(
                        trailing_dr,
                        anchors,
                        touch_buffer_bp=st.corridor_touch_buffer_bp,
                    )
                )
            else:
                dr007_20d_avg = None
                dr007_20d_spread_bp = None
                corridor_ceiling_touch_20d = None

            ncd_hit = ncd_idx.latest_as_of(dt, st.daily_carry_days)
            ncd_1y_aaa = ncd_hit[1] if ncd_hit is not None else None

            omo_hit = omo_idx.latest_as_of(dt, st.daily_carry_days)
            omo_net_5d_yi = (
                sum(v for _, v in omo_idx.trailing_pairs(omo_hit[2], 5))
                if omo_hit is not None
                else None
            )

            # --- 第三组：中美利差 / USDCNH / CNH HIBOR / 2025-04+ 范式切换 ---
            ust_hit = ust_idx.latest_as_of(dt, st.daily_carry_days)
            us_10y_ust = ust_hit[1] if ust_hit is not None else None
            cn_us_10y_spread_bp = (
                (cn_10y_cgb - us_10y_ust) * 100.0
                if (cn_10y_cgb is not None and us_10y_ust is not None)
                else None
            )

            fx_hit = fx_idx.latest_as_of(dt, st.daily_carry_days)
            usdcnh = fx_hit[1] if fx_hit is not None else None
            usdcnh_chg_60d_pct: float | None = None
            usdcnh_chg_120d_pct: float | None = None
            if fx_hit is not None:
                prev60 = fx_idx.lag_value(fx_hit[2], 60)
                if prev60 is not None and prev60 > 0:
                    usdcnh_chg_60d_pct = (usdcnh / prev60 - 1.0) * 100.0
                prev120 = fx_idx.lag_value(fx_hit[2], 120)
                if prev120 is not None and prev120 > 0:
                    usdcnh_chg_120d_pct = (usdcnh / prev120 - 1.0) * 100.0

            hibor_hit = hibor_idx.latest_as_of(dt, st.daily_carry_days)
            cnh_hibor_1w = hibor_hit[1] if hibor_hit is not None else None
            hibor_z: float | None = None
            hibor_spike = False
            if hibor_hit is not None:
                prev_hibor = hibor_idx.preceding_values(hibor_hit[2], st.hibor_zscore_window)
                hibor_z = compute_hibor_zscore(cnh_hibor_1w, prev_hibor, min_obs=20)
                hibor_spike = (
                    hibor_z is not None
                    and hibor_z > st.hibor_spike_zscore
                    and cnh_hibor_1w >= 2.5
                )

            fx_regime_shift_flag = detect_fx_regime_shift(
                cn_us_10y_spread_bp=cn_us_10y_spread_bp,
                usdcnh=usdcnh,
                usdcnh_chg_60d_pct=usdcnh_chg_60d_pct,
                usdcnh_chg_120d_pct=usdcnh_chg_120d_pct,
                cnh_hibor_1w=cnh_hibor_1w,
                hibor_spike=hibor_spike,
                deep_inversion_bp=st.fx_deep_inversion_bp,
                hibor_loose_max_pct=st.fx_hibor_loose_max_pct,
            )

            overall_regime, rationale = evaluate_l1_regime(
                hs300_pe=hs300_pe,
                hs300_pe_pct_5y=hs300_pe_pct_5y,
                hs300_pe_pct_10y=hs300_pe_pct_10y,
                cn_10y_cgb=cn_10y_cgb,
                cn_10y_trend_60d=cn_10y_trend_60d,
                dr007=dr007,
                dr007_20d_avg=dr007_20d_avg,
                anchor=anchor,
                dr007_spread_bp=dr007_spread_bp,
                dr007_20d_spread_bp=dr007_20d_spread_bp,
                corridor_ceiling_touch_20d=corridor_ceiling_touch_20d,
                ncd_1y_aaa=ncd_1y_aaa,
                omo_net_5d_yi=omo_net_5d_yi,
                cn_us_10y_spread_bp=cn_us_10y_spread_bp,
                usdcnh=usdcnh,
                usdcnh_chg_60d_pct=usdcnh_chg_60d_pct,
                cnh_hibor_1w=cnh_hibor_1w,
                hibor_zscore=hibor_z,
                hibor_spike=hibor_spike,
                fx_regime_shift_flag=fx_regime_shift_flag,
            )

            output_rows.append(
                (
                    dt,
                    hs300_pe,
                    hs300_pe_pct_5y,
                    hs300_pe_pct_10y,
                    cn_10y_cgb,
                    cn_10y_trend_60d,
                    dr007,
                    dr007_20d_avg,
                    omo_anchor_rate,
                    dr007_spread_bp,
                    corridor_ceiling_touch_20d,
                    ncd_1y_aaa,
                    cn_us_10y_spread_bp,
                    usdcnh,
                    cnh_hibor_1w,
                    fx_regime_shift_flag,
                    overall_regime,
                    rationale,
                    now_ts,
                )
            )

        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.execute("DELETE FROM calc_l1_environment")
            if output_rows:
                db.conn.executemany(
                    """
                    INSERT INTO calc_l1_environment (
                        as_of_date, hs300_pe, hs300_pe_pct_5y, hs300_pe_pct_10y,
                        cn_10y_cgb, cn_10y_trend_60d, dr007, dr007_20d_avg,
                        omo_7d_anchor, dr007_spread_bp, corridor_ceiling_touch_20d,
                        ncd_1y_aaa, cn_us_10y_spread_bp, usdcnh, cnh_hibor_1w,
                        fx_regime_shift_flag, overall_regime, rationale, calculated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    output_rows,
                )
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

        min_dt = output_rows[0][0] if output_rows else None
        max_dt = output_rows[-1][0] if output_rows else None
        latest_regime = str(output_rows[-1][16]) if output_rows else None
        latest_fx_shift = output_rows[-1][15] if output_rows else None

        db.finish_etl_run(
            run_id,
            status="success",
            rows_affected=len(output_rows),
            as_of_date=max_dt,
        )
        return L1CalcSummary(
            anchors_loaded=anchor_sum.rows_loaded,
            rows_written=len(output_rows),
            min_date=min_dt,
            max_date=max_dt,
            latest_regime=latest_regime,
            latest_fx_regime_shift=latest_fx_shift,
            elapsed_seconds=time.perf_counter() - t0,
        )
    except Exception as exc:
        db.finish_etl_run(
            run_id,
            status="failed",
            rows_affected=0,
            error_message=f"{type(exc).__name__}: {exc}",
        )
        raise
