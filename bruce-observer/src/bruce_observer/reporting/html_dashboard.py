"""单文件离线 HTML 看板生成器（零外部 CDN 依赖 + 内联 SVG + 防泄露断言）。

架构红线（docs/ARCHITECTURE.md 第 8.2 节）：
1. 零外部网络依赖：严禁引入任何 http/https 外链 JS/CSS/字体/CDN；
2. 凭据零泄露：写入前强制正则校验，禁止出现 `sk-fuyao-` 或运行态 Key 明文；
3. 三层视觉隔离：
   - 第一层（环境层）：动态估值×利率状态标签 + DR007 政策锚走廊 + 汇率范式切换提醒；
   - 第二层（结构层）：严禁打分制，固定 4 列体检表 + 覆盖率 `X/6` + 区分季报滞后与高频 5 项的横截面跨度 + 四句话审计区块；
   - 第三层（波动层）：显式将广度/额价差/TRIN 合并在单一独立维度卡片中；量比独立卡片含放量×广度四象限；300 vs 500 期权 PCR 与 Volume vs OI PCR 严格分图隔离并标注交割周阴影；
   - 折叠研究面板：L89 十年分布直方图与极端切片；
   - 顶栏可观测性：内嵌 9 张核心派生表 SLA 新鲜度与截点滞后告警。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import jinja2
import pandas as pd

from bruce_observer import __version__
from bruce_observer.config import AppConfig, contains_secret_leak, load_config, sanitize_text
from bruce_observer.db import BruceDB
from bruce_observer.engines.l1_environment import PolicyRateAnchor, load_policy_anchors_from_db, lookup_policy_anchor
from bruce_observer.engines.l2_checkup import (
    HIGH_FREQ_SPAN_CAUTION_DAYS,
    build_checkup_snapshot_from_db,
    format_four_sentences,
    list_audit_records,
)
from bruce_observer.ops.scheduler import collect_system_health
from bruce_observer.reporting.cockpit_analytics import (
    build_benchmark_strip,
    build_cross_layer_insights,
    build_l2_trigger_proximity,
    compute_etf_family_flows,
    compute_l1_deltas_and_streak,
    load_research_baselines,
)
from bruce_observer.reporting.svg_charts import (
    render_etf_family_bars_svg,
    render_l1_fx_spread_svg,
    render_l1_regime_ribbon_svg,
    render_l2_erp_drivers_svg,
    render_l2_etf_flow_svg,
    render_l2_hk_trend_svgs,
    render_l2_national_team_svg,
    render_l2_valuation_dispersion_svg,
)

_EXTERNAL_RESOURCE_RE = re.compile(
    r"""(?:<script[^>]+src\s*=\s*['"]https?://|<link[^>]+href\s*=\s*['"]https?://|<img[^>]+src\s*=\s*['"]https?://|@import\s+url\(['"]?https?://|url\(['"]?https?://)""",
    re.IGNORECASE,
)
_INLINE_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _sanitize_offline_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """脱敏凭据并剥离明文 URL，确保离线 HTML 绝对零外链与零密钥泄露。"""
    cleaned = sanitize_text(text, extra_secrets)
    return _INLINE_URL_RE.sub("[已省略外部链接]", cleaned)


def _classify_l1_val_rate_badge(
    pe_pct_5y: float | None,
    pe_pct_10y: float | None,
    cn_10y_trend_60d: str | None,
) -> tuple[str, str]:
    """按 L1 第一组（估值×利率）规则动态输出卡片状态标签与样式类，杜绝硬编码误导。"""
    pe_ref = pe_pct_5y if pe_pct_5y is not None else pe_pct_10y
    trend = str(cn_10y_trend_60d or "na")
    if trend == "na" or pe_ref is None:
        return "数据不足", "badge-na"
    pe_low = pe_ref <= 0.35
    pe_high = pe_ref >= 0.70
    if trend == "down":
        if pe_high:
            return "估值高位 · 注意钝化", "badge-neutral"
        return "分母友好 · 左侧背景", "badge-ok"
    if trend == "up":
        if pe_high or pe_ref >= 0.50:
            return "估值×利率双紧", "badge-high"
        return "利率抬升 · 估值缓冲", "badge-neutral"
    # flat
    if pe_low:
        return "低估企稳 · 左侧背景", "badge-ok"
    if pe_high:
        return "估值高位 · 利率走平", "badge-neutral"
    return "估值×利率中性", "badge-neutral"


def _compute_lag_meta(
    as_of: date | None,
    ref_date: date,
    *,
    warn_days: int = 1,
    danger_days: int = 3,
) -> dict[str, Any]:
    """计算截点日期相对报告截点的滞后天数与告警级别。"""
    if as_of is None:
        return {"lag_days": None, "level": "missing", "label": "缺失"}
    lag = max(0, (ref_date - as_of).days)
    if lag >= danger_days:
        return {"lag_days": lag, "level": "danger", "label": f"滞后 {lag}d"}
    if lag >= warn_days:
        return {"lag_days": lag, "level": "warn", "label": f"滞后 {lag}d"}
    return {"lag_days": 0, "level": "ok", "label": "同步"}


@dataclass(frozen=True)
class DashboardBuildResult:
    report_date: date
    output_path: Path
    size_bytes: int
    l3_as_of: date | None
    if_as_of: date | None
    pcr_as_of: date | None
    l1_as_of: date | None = None
    l2_valid_count: int = 0
    l2_consensus: str = "仅观察(覆盖不足)"
    l2_span_days: int | None = None
    l2_high_freq_span_days: int | None = None


# ----------------------------------------------------------------------
# 纯内联 SVG 图表渲染工具（零第三方 JS 依赖，双击离线即开）
# ----------------------------------------------------------------------


def _empty_svg(width: int, height: int, message: str) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(message)}">'
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="#f7f6f2" stroke="#e4e2dc"/>'
        f'<text x="{width/2:.1f}" y="{height/2:.1f}" text-anchor="middle" dominant-baseline="middle" '
        f'fill="#7a7d85" font-size="13">{escape(message)}</text></svg>'
    )


def _fmt_date_short(d: Any) -> str:
    s = str(d)
    return s[5:10] if len(s) >= 10 else s


def render_l3_breadth_spread_svg(df: pd.DataFrame, *, width: int = 760, height: int = 346) -> str:
    """绘制近 N 日双联图：上方广度（含 80%/20% 线），下方额价差柱状图（红正蓝负）。"""
    if df.empty:
        return _empty_svg(width, height, "暂无 L3 微观结构数据，请先运行 bruce calc --layer l3")

    sub = df.tail(90).reset_index(drop=True)
    n = len(sub)
    ml, mr, mt, mb = 48, 18, 26, 28
    gap = 36
    plot_w = width - ml - mr
    top_h = 126
    bot_y0 = mt + top_h + gap
    bot_h = height - bot_y0 - mb

    def x_at(i: int) -> float:
        if n <= 1:
            return ml + plot_w / 2.0
        return ml + (i / (n - 1)) * plot_w

    # 上图：广度 0% ~ 100%
    def y_breadth(v: float) -> float:
        clamped = max(0.0, min(1.0, float(v)))
        return mt + top_h * (1.0 - clamped)

    b_pts = []
    for i, row in sub.iterrows():
        if pd.notna(row["breadth"]):
            b_pts.append(f"{x_at(i):.1f},{y_breadth(row['breadth']):.1f}")
    b_poly = " ".join(b_pts)
    b_area = f"{ml:.1f},{mt + top_h:.1f} {b_poly} {x_at(n - 1):.1f},{mt + top_h:.1f}" if b_pts else ""

    # 下图：额价差（百分点，对称量程）
    spreads = sub["amount_price_spread"].dropna()
    max_abs = max(0.15, float(spreads.abs().max()) * 1.15) if not spreads.empty else 0.25

    def y_spread(v: float) -> float:
        return bot_y0 + bot_h / 2.0 - (float(v) / max_abs) * (bot_h / 2.0)

    zero_y = y_spread(0.0)
    bar_w = max(2.2, min(8.0, (plot_w / max(n, 1)) * 0.72))
    bars_svg = []
    for i, row in sub.iterrows():
        sp = row["amount_price_spread"]
        if pd.isna(sp):
            continue
        cx = x_at(i)
        y_val = y_spread(sp)
        top_rect = min(zero_y, y_val)
        rect_h = max(1.0, abs(y_val - zero_y))
        color = "#c23b2b" if sp >= 0 else "#1f5ea8"
        dt_lbl = str(pd.to_datetime(row["trade_date"]).date())
        br_lbl = f"{row['breadth']*100:.1f}%" if pd.notna(row["breadth"]) else "N/A"
        bars_svg.append(
            f'<rect x="{cx - bar_w/2:.1f}" y="{top_rect:.1f}" width="{bar_w:.1f}" height="{rect_h:.1f}" '
            f'fill="{color}" opacity="0.86"><title>{dt_lbl} | 广度 {br_lbl} | 额价差 {sp*100:+.2f}pp</title></rect>'
        )

    # X 轴抽样刻度（最多 6 个日期，首末对齐绘图区边界防裁切）
    tick_indices = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1}) if n > 1 else [0]
    ticks_svg = []
    for idx in tick_indices:
        dt_txt = _fmt_date_short(pd.to_datetime(sub.loc[idx, "trade_date"]).date())
        anchor = "start" if idx == 0 else ("end" if idx == n - 1 else "middle")
        ticks_svg.append(
            f'<text x="{x_at(idx):.1f}" y="{height - 8}" text-anchor="{anchor}" fill="#6b7280" font-size="10">{dt_txt}</text>'
        )

    last_row = sub.iloc[-1]
    last_x = x_at(n - 1)
    last_by = y_breadth(last_row["breadth"]) if pd.notna(last_row["breadth"]) else mt + top_h / 2

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="广度与额价差近90日趋势">
  <text x="{ml}" y="{mt - 8}" fill="#374151" font-size="11" font-weight="600">全市场广度 Breadth（近 {n} 交易日 · 红&gt;80%普涨高热 · 蓝&lt;20%普跌冰点）</text>
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{top_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{top_h * 0.20:.1f}" fill="#c23b2b" opacity="0.06"/>
  <rect x="{ml}" y="{mt + top_h * 0.80:.1f}" width="{plot_w}" height="{top_h * 0.20:.1f}" fill="#1f5ea8" opacity="0.06"/>
  <line x1="{ml}" y1="{y_breadth(0.8):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.8):.1f}" stroke="#c23b2b" stroke-dasharray="4 3" stroke-width="1" opacity="0.72"/>
  <line x1="{ml}" y1="{y_breadth(0.5):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.5):.1f}" stroke="#d1cfc7" stroke-dasharray="2 3" stroke-width="1"/>
  <line x1="{ml}" y1="{y_breadth(0.2):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.2):.1f}" stroke="#1f5ea8" stroke-dasharray="4 3" stroke-width="1" opacity="0.72"/>
  <text x="{ml - 6}" y="{y_breadth(0.8) + 3:.1f}" text-anchor="end" fill="#c23b2b" font-size="10">80%</text>
  <text x="{ml - 6}" y="{y_breadth(0.5) + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">50%</text>
  <text x="{ml - 6}" y="{y_breadth(0.2) + 3:.1f}" text-anchor="end" fill="#1f5ea8" font-size="10">20%</text>
  <polygon points="{b_area}" fill="#1f5ea8" opacity="0.10"/>
  <polyline points="{b_poly}" fill="none" stroke="#1f5ea8" stroke-width="1.8" stroke-linejoin="round"/>
  <circle cx="{last_x:.1f}" cy="{last_by:.1f}" r="3.5" fill="#1f5ea8" stroke="#ffffff" stroke-width="1.5"/>

  <text x="{ml}" y="{bot_y0 - 8}" fill="#374151" font-size="11" font-weight="600">额价差 Spread（红=正值/大票吸金假红 · 蓝=负值/中小票占优大票失血）</text>
  <rect x="{ml}" y="{bot_y0}" width="{plot_w}" height="{bot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{ml}" y1="{zero_y:.1f}" x2="{ml + plot_w}" y2="{zero_y:.1f}" stroke="#9ca3af" stroke-width="1"/>
  <text x="{ml - 6}" y="{bot_y0 + 10}" text-anchor="end" fill="#c23b2b" font-size="10">+{max_abs*100:.0f}pp</text>
  <text x="{ml - 6}" y="{zero_y + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">0</text>
  <text x="{ml - 6}" y="{bot_y0 + bot_h - 2}" text-anchor="end" fill="#1f5ea8" font-size="10">-{max_abs*100:.0f}pp</text>
  {"".join(bars_svg)}
  {"".join(ticks_svg)}
</svg>"""


def render_vol_ratio_svg(df: pd.DataFrame, *, width: int = 430, height: int = 230) -> str:
    """绘制近 90 日 20 日量比与 5 日量比走势（含 1.0x 基准线）。"""
    sub = df.dropna(subset=["vol_ratio_20d"]).tail(90).reset_index(drop=True)
    if sub.empty:
        return _empty_svg(width, height, "暂无足够滚动窗口计算量比")

    n = len(sub)
    ml, mr, mt, mb = 42, 16, 24, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    vals = pd.concat([sub["vol_ratio_20d"].dropna(), sub["vol_ratio_5d"].dropna()])
    y_min = min(0.5, float(vals.min()) * 0.9)
    y_max = max(1.6, float(vals.max()) * 1.08)

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (float(v) - y_min) / max(y_max - y_min, 1e-6))

    p20 = " ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(sub["vol_ratio_20d"]) if pd.notna(v))
    p5 = " ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(sub["vol_ratio_5d"]) if pd.notna(v))
    y1 = y_at(1.0)

    ticks = sorted({0, n // 2, n - 1}) if n > 1 else [0]
    ticks_svg = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">'
        f'{_fmt_date_short(pd.to_datetime(sub.loc[i, "trade_date"]).date())}</text>'
        for i in ticks
    )

    last_v20 = float(sub["vol_ratio_20d"].iloc[-1])
    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="成交额量比趋势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{ml}" y1="{y1:.1f}" x2="{ml + plot_w}" y2="{y1:.1f}" stroke="#b7791f" stroke-dasharray="4 3" stroke-width="1.1"/>
  <text x="{ml - 6}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="10">{y_max:.1f}x</text>
  <text x="{ml - 6}" y="{y1 + 3:.1f}" text-anchor="end" fill="#b7791f" font-size="10">1.0x</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="10">{y_min:.1f}x</text>
  <text x="{ml + 6}" y="{mt - 7}" fill="#374151" font-size="11" font-weight="600">成交额量比（实线 20D · 虚线 5D）</text>
  <polyline points="{p5}" fill="none" stroke="#9ca3af" stroke-width="1.2" stroke-dasharray="3 2"/>
  <polyline points="{p20}" fill="none" stroke="#181a1f" stroke-width="2.0" stroke-linejoin="round"/>
  <circle cx="{x_at(n - 1):.1f}" cy="{y_at(last_v20):.1f}" r="3.8" fill="#c23b2b" stroke="#ffffff" stroke-width="1.5"/>
  {ticks_svg}
</svg>"""


def render_volume_breadth_quadrant_svg(df: pd.DataFrame, *, width: int = 330, height: int = 230) -> str:
    """绘制「放量 × 广度」四象限散点图（近 60 日，最新日高亮）。"""
    sub = df.dropna(subset=["vol_ratio_20d", "breadth"]).tail(60).reset_index(drop=True)
    if sub.empty:
        return _empty_svg(width, height, "暂无四象限散点数据")

    ml, mr, mt, mb = 38, 14, 24, 28
    plot_w = width - ml - mr
    plot_h = height - mt - mb
    x_min = min(0.5, float(sub["vol_ratio_20d"].min()) * 0.92)
    x_max = max(1.6, float(sub["vol_ratio_20d"].max()) * 1.05)

    def x_at(v: float) -> float:
        return ml + ((float(v) - x_min) / max(x_max - x_min, 1e-6)) * plot_w

    def y_at(b: float) -> float:
        return mt + plot_h * (1.0 - max(0.0, min(1.0, float(b))))

    x_mid = x_at(1.0)
    y_mid = y_at(0.5)

    dots = []
    n = len(sub)
    for i, row in sub.iterrows():
        cx = x_at(row["vol_ratio_20d"])
        cy = y_at(row["breadth"])
        is_last = i == n - 1
        dt_str = str(pd.to_datetime(row["trade_date"]).date())
        if is_last:
            dots.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" fill="#c23b2b" opacity="0.22"/>'
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.0" fill="#c23b2b" stroke="#fff" stroke-width="1.4">'
                f'<title>最新 {dt_str} | 20D量比 {row["vol_ratio_20d"]:.2f}x | 广度 {row["breadth"]*100:.1f}%</title></circle>'
            )
        else:
            alpha = 0.25 + 0.50 * (i / max(n - 1, 1))
            dots.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.7" fill="#1f5ea8" opacity="{alpha:.2f}">'
                f'<title>{dt_str} | 20D量比 {row["vol_ratio_20d"]:.2f}x | 广度 {row["breadth"]*100:.1f}%</title></circle>'
            )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="放量与广度四象限">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <rect x="{x_mid:.1f}" y="{mt}" width="{ml + plot_w - x_mid:.1f}" height="{y_mid - mt:.1f}" fill="#1c7c54" opacity="0.06"/>
  <rect x="{x_mid:.1f}" y="{y_mid:.1f}" width="{ml + plot_w - x_mid:.1f}" height="{mt + plot_h - y_mid:.1f}" fill="#c23b2b" opacity="0.06"/>
  <rect x="{ml}" y="{y_mid:.1f}" width="{x_mid - ml:.1f}" height="{mt + plot_h - y_mid:.1f}" fill="#1f5ea8" opacity="0.05"/>
  <line x1="{x_mid:.1f}" y1="{mt}" x2="{x_mid:.1f}" y2="{mt + plot_h}" stroke="#b7791f" stroke-dasharray="3 3"/>
  <line x1="{ml}" y1="{y_mid:.1f}" x2="{ml + plot_w}" y2="{y_mid:.1f}" stroke="#9ca3af" stroke-dasharray="3 3"/>
  <text x="{ml + 4}" y="{mt - 7}" fill="#374151" font-size="11" font-weight="600">放量 × 广度四象限（近 {n} 日 · 红点为最新）</text>
  <text x="{ml + plot_w - 4}" y="{mt + 13}" text-anchor="end" fill="#1c7c54" font-size="9.5" font-weight="600">放量+宽广度：健康真参与</text>
  <text x="{ml + plot_w - 4}" y="{mt + plot_h - 6}" text-anchor="end" fill="#c23b2b" font-size="9.5" font-weight="600">放量+窄广度：权重局部换手警示</text>
  <text x="{ml + 4}" y="{mt + 13}" fill="#4b5563" font-size="9.5">缩量+宽广度：温和普涨</text>
  <text x="{ml + 4}" y="{mt + plot_h - 6}" fill="#1f5ea8" font-size="9.5">缩量+窄广度：交投冷清偏弱</text>
  <text x="{ml - 5}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="9.5">100%</text>
  <text x="{ml - 5}" y="{y_mid + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">50%</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">0%</text>
  <text x="{x_mid:.1f}" y="{height - 8}" text-anchor="middle" fill="#b7791f" font-size="9.5">量比 1.0x</text>
  {"".join(dots)}
</svg>"""


def render_if_basis_svg(df_if: pd.DataFrame, *, width: int = 760, height: int = 240) -> str:
    """绘制 IF 次月/当季/隔季合约年化基差率走势（贴水为正），标注 5–8 月分红季阴影。"""
    if df_if.empty:
        return _empty_svg(width, height, "暂无 IF 年化基差率数据，请先运行 bruce sync --scope futures && bruce calc --layer l2")

    # 优先展示次月/当季/隔季（避开当月临近交割日 DTE<=5 极值扭曲坐标轴）
    sub = df_if[
        df_if["contract_role"].isin(["near_2", "quarter_1", "quarter_2"])
        & df_if["annualized_discount_rate"].notna()
    ].copy()
    if sub.empty:
        sub = df_if[df_if["annualized_discount_rate"].notna()].copy()
    if sub.empty:
        return _empty_svg(width, height, "IF 合约年化基差率全为空（可能均已到期）")

    dates = sorted(sub["trade_date"].unique())[-90:]
    sub = sub[sub["trade_date"].isin(dates)]
    date_to_idx = {d: i for i, d in enumerate(dates)}
    n = len(dates)

    ml, mr, mt, mb = 52, 18, 26, 28
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    y_min = min(-0.02, float(sub["annualized_discount_rate"].min()) - 0.015)
    y_max = max(0.06, float(sub["annualized_discount_rate"].max()) + 0.015)
    # 防止 0.0% 与底部 y_min 刻度过密（确保 0% 以下至少占 14% 垂直高度）
    y_span = max(y_max - y_min, 0.08)
    if -y_min < 0.14 * y_span:
        y_min = -0.14 * y_span

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (float(v) - y_min) / max(y_max - y_min, 1e-6))

    # 5-8 月分红季背景阴影
    div_bands = []
    step_w = plot_w / max(n - 1, 1)
    for i, d in enumerate(dates):
        dt_obj = pd.to_datetime(d).date()
        if dt_obj.month in (5, 6, 7, 8):
            bx = max(ml, x_at(i) - step_w / 2.0)
            bw = min(ml + plot_w - bx, step_w)
            div_bands.append(
                f'<rect x="{bx:.1f}" y="{mt}" width="{bw:.1f}" height="{plot_h}" fill="#b7791f" opacity="0.10"/>'
            )

    role_styles = [
        ("near_2", "次月 (near_2)", "#1f5ea8", "2.0", ""),
        ("quarter_1", "季月1 (quarter_1)", "#c23b2b", "1.8", ""),
        ("quarter_2", "季月2 (quarter_2)", "#1c7c54", "1.6", "4 2"),
    ]
    lines_svg = []
    legend_x = ml + 6
    legend_svg = []
    for role, label, color, sw, dash in role_styles:
        r_df = sub[sub["contract_role"] == role].sort_values("trade_date")
        if r_df.empty:
            continue
        pts = " ".join(
            f"{x_at(date_to_idx[r['trade_date']]):.1f},{y_at(r['annualized_discount_rate']):.1f}"
            for _, r in r_df.iterrows()
        )
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        lines_svg.append(
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{sw}"{dash_attr} stroke-linejoin="round"/>'
        )
        legend_svg.append(
            f'<line x1="{legend_x}" y1="{mt - 10}" x2="{legend_x + 14}" y2="{mt - 10}" stroke="{color}" stroke-width="{sw}"{dash_attr}/>'
            f'<text x="{legend_x + 18}" y="{mt - 7}" fill="#374151" font-size="10.5">{label}</text>'
        )
        legend_x += 135

    zero_y = y_at(0.0)
    ticks = sorted({0, n // 3, (2 * n) // 3, n - 1}) if n > 1 else [0]
    ticks_svg = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="{"start" if i == 0 else "end" if i == n - 1 else "middle"}" fill="#6b7280" font-size="10">'
        f'{_fmt_date_short(pd.to_datetime(dates[i]).date())}</text>'
        for i in ticks
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="IF 年化基差率走势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {"".join(div_bands)}
  <line x1="{ml}" y1="{zero_y:.1f}" x2="{ml + plot_w}" y2="{zero_y:.1f}" stroke="#9ca3af" stroke-dasharray="3 3"/>
  <text x="{ml - 6}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="10">{y_max*100:+.1f}%</text>
  <text x="{ml - 6}" y="{zero_y + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">0.0%</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="10">{y_min*100:+.1f}%</text>
  {"".join(legend_svg)}
  <text x="{ml + plot_w}" y="{mt - 7}" text-anchor="end" fill="#b7791f" font-size="10">浅黄阴影=5-8月分红季 · 贴水为正</text>
  {"".join(lines_svg)}
  {ticks_svg}
</svg>"""


def render_options_pcr_svg(df_pcr: pd.DataFrame, title: str, *, width: int = 370, height: int = 215) -> str:
    """绘制单一期权品种的 Volume PCR 与 OI PCR 独立双曲线图（标注交割周阴影）。"""
    if df_pcr.empty or "trade_date" not in df_pcr.columns:
        return _empty_svg(width, height, f"{title} 暂无数据")
    sub = df_pcr.sort_values("trade_date").tail(45).reset_index(drop=True)

    n = len(sub)
    ml, mr, mt, mb = 42, 14, 28, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    vals = pd.concat([sub["volume_pcr"].dropna(), sub["oi_pcr"].dropna()])
    if vals.empty:
        return _empty_svg(width, height, f"{title} PCR 全为 N/A")

    y_min = max(0.0, float(vals.min()) - 0.12)
    y_max = max(1.15, float(vals.max()) + 0.12)

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (float(v) - y_min) / max(y_max - y_min, 1e-6))

    # 交割周阴影
    exp_bands = []
    step_w = plot_w / max(n - 1, 1)
    for i, row in sub.iterrows():
        if bool(row["is_expiry_week"]):
            bx = max(ml, x_at(i) - step_w / 2.0)
            bw = min(ml + plot_w - bx, step_w)
            exp_bands.append(
                f'<rect x="{bx:.1f}" y="{mt}" width="{bw:.1f}" height="{plot_h}" fill="#b7791f" opacity="0.14"/>'
            )

    vol_pts = " ".join(
        f"{x_at(i):.1f},{y_at(r['volume_pcr']):.1f}"
        for i, r in sub.iterrows()
        if pd.notna(r["volume_pcr"])
    )
    oi_pts = " ".join(
        f"{x_at(i):.1f},{y_at(r['oi_pcr']):.1f}"
        for i, r in sub.iterrows()
        if pd.notna(r["oi_pcr"])
    )
    y_one = y_at(1.0)
    ticks = sorted({0, n // 2, n - 1}) if n > 1 else [0]
    ticks_svg = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="9.5">'
        f'{_fmt_date_short(pd.to_datetime(sub.loc[i, "trade_date"]).date())}</text>'
        for i in ticks
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(title)} PCR 曲线">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {"".join(exp_bands)}
  <line x1="{ml}" y1="{y_one:.1f}" x2="{ml + plot_w}" y2="{y_one:.1f}" stroke="#9ca3af" stroke-dasharray="3 3"/>
  <text x="{ml - 5}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_max:.2f}</text>
  <text x="{ml - 5}" y="{y_one + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">1.00</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_min:.2f}</text>
  <line x1="{ml + 4}" y1="{mt - 11}" x2="{ml + 18}" y2="{mt - 11}" stroke="#c23b2b" stroke-width="2"/>
  <text x="{ml + 22}" y="{mt - 8}" fill="#374151" font-size="10">Volume PCR</text>
  <line x1="{ml + 95}" y1="{mt - 11}" x2="{ml + 109}" y2="{mt - 11}" stroke="#1f5ea8" stroke-width="2" stroke-dasharray="4 2"/>
  <text x="{ml + 113}" y="{mt - 8}" fill="#374151" font-size="10">OI PCR</text>
  <text x="{ml + plot_w}" y="{mt - 8}" text-anchor="end" fill="#b7791f" font-size="9.5">阴影=交割周</text>
  <polyline points="{vol_pts}" fill="none" stroke="#c23b2b" stroke-width="1.9" stroke-linejoin="round"/>
  <polyline points="{oi_pts}" fill="none" stroke="#1f5ea8" stroke-width="1.9" stroke-dasharray="4 2" stroke-linejoin="round"/>
  {ticks_svg}
</svg>"""


def render_l89_histogram_svg(spreads: pd.Series, *, width: int = 720, height: int = 195) -> str:
    """绘制 10 年额价差分布直方图（含 P5 / P50 / P95 分位线）。"""
    clean = spreads.dropna()
    if clean.empty:
        return _empty_svg(width, height, "暂无 10 年额价差样本")

    ml, mr, mt, mb = 42, 18, 24, 28
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    lo = max(-0.35, float(clean.min()) - 0.01)
    hi = min(0.45, float(clean.max()) + 0.01)
    bins = 36
    step = (hi - lo) / bins
    counts = [0] * bins
    for val in clean:
        idx = int((float(val) - lo) / step)
        idx = max(0, min(bins - 1, idx))
        counts[idx] += 1
    max_c = max(counts) or 1

    def x_val(v: float) -> float:
        return ml + ((float(v) - lo) / max(hi - lo, 1e-6)) * plot_w

    bars = []
    bw = plot_w / bins
    for i, c in enumerate(counts):
        center = lo + (i + 0.5) * step
        bh = (c / max_c) * plot_h
        color = "#c23b2b" if center >= 0 else "#1f5ea8"
        bars.append(
            f'<rect x="{ml + i * bw + 0.6:.1f}" y="{mt + plot_h - bh:.1f}" width="{max(1.0, bw - 1.2):.1f}" '
            f'height="{bh:.1f}" fill="{color}" opacity="0.72"/>'
        )

    p5 = float(clean.quantile(0.05))
    p50 = float(clean.quantile(0.50))
    p95 = float(clean.quantile(0.95))
    markers = ""
    for val, lbl, col in [
        (p5, f"P5 {p5*100:+.1f}pp", "#1f5ea8"),
        (p50, f"P50 {p50*100:+.1f}pp", "#181a1f"),
        (p95, f"P95 {p95*100:+.1f}pp", "#c23b2b"),
    ]:
        xm = x_val(val)
        markers += (
            f'<line x1="{xm:.1f}" y1="{mt}" x2="{xm:.1f}" y2="{mt + plot_h}" stroke="{col}" stroke-dasharray="3 2" stroke-width="1.2"/>'
            f'<text x="{xm:.1f}" y="{mt - 6}" text-anchor="middle" fill="{col}" font-size="10" font-weight="600">{lbl}</text>'
        )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="10年额价差分布直方图">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {"".join(bars)}
  {markers}
  <line x1="{x_val(0.0):.1f}" y1="{mt}" x2="{x_val(0.0):.1f}" y2="{mt + plot_h}" stroke="#6b7280" stroke-width="1"/>
  <text x="{ml}" y="{height - 8}" fill="#6b7280" font-size="10">{lo*100:+.0f}pp</text>
  <text x="{x_val(0.0):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">0pp</text>
  <text x="{ml + plot_w}" y="{height - 8}" text-anchor="end" fill="#6b7280" font-size="10">{hi*100:+.0f}pp</text>
</svg>"""


def render_l1_corridor_svg(
    df_l1: pd.DataFrame,
    anchors: list[PolicyRateAnchor],
    *,
    width: int = 560,
    height: int = 240,
) -> str:
    """绘制近 1 年 DR007 相对动态政策利率锚及临时正/逆回购走廊（-20bp/+50bp）内联 SVG。"""
    if df_l1.empty:
        return _empty_svg(width, height, "暂无 L1 DR007 与政策利率走廊数据，请运行 bruce calc --layer l1")
    sub = df_l1[df_l1["dr007"].notna()].tail(260).reset_index(drop=True)
    if len(sub) < 2:
        return _empty_svg(width, height, "DR007 样本不足 2 日，暂无法绘制利率走廊图")

    n = len(sub)
    ml, mr, mt, mb = 44, 14, 38, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    dates_list = [pd.to_datetime(d).date() for d in sub["as_of_date"]]
    dr_vals = [float(v) for v in sub["dr007"]]
    anc_vals: list[float | None] = []
    flr_vals: list[float | None] = []
    ceil_vals: list[float | None] = []
    all_nums: list[float] = list(dr_vals)

    for d in dates_list:
        anc = lookup_policy_anchor(anchors, d)
        if anc is not None:
            anc_vals.append(anc.omo_7d_rate)
            flr_vals.append(anc.corridor_floor_rate)
            ceil_vals.append(anc.corridor_ceiling_rate)
            all_nums.append(anc.omo_7d_rate)
            if anc.corridor_floor_rate is not None:
                all_nums.append(anc.corridor_floor_rate)
            if anc.corridor_ceiling_rate is not None:
                all_nums.append(anc.corridor_ceiling_rate)
        else:
            anc_vals.append(None)
            flr_vals.append(None)
            ceil_vals.append(None)

    y_min = min(all_nums) - 0.12
    y_max = max(all_nums) + 0.12
    if y_max - y_min < 0.4:
        mid = (y_max + y_min) / 2.0
        y_min, y_max = mid - 0.25, mid + 0.25

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (v - y_min) / (y_max - y_min))

    # 走廊阴影多边形（上限从左到右 + 下限从右到左）
    upper_pts: list[str] = []
    lower_pts: list[str] = []
    anc_pts: list[str] = []
    dr_pts: list[str] = []
    touch_dots: list[str] = []

    for i in range(n):
        xi = x_at(i)
        dr_pts.append(f"{xi:.1f},{y_at(dr_vals[i]):.1f}")
        if anc_vals[i] is not None:
            anc_pts.append(f"{xi:.1f},{y_at(anc_vals[i]):.1f}")
        if ceil_vals[i] is not None and flr_vals[i] is not None:
            upper_pts.append(f"{xi:.1f},{y_at(ceil_vals[i]):.1f}")
            lower_pts.append(f"{xi:.1f},{y_at(flr_vals[i]):.1f}")
            if dr_vals[i] >= ceil_vals[i] - 0.05:
                touch_dots.append(
                    f'<circle cx="{xi:.1f}" cy="{y_at(dr_vals[i]):.1f}" r="3.2" fill="#c23b2b" stroke="#ffffff" stroke-width="0.9"/>'
                )

    band_poly = ""
    if len(upper_pts) >= 2:
        poly_coords = " ".join(upper_pts + list(reversed(lower_pts)))
        band_poly = (
            f'<polygon points="{poly_coords}" fill="#1f5ea8" opacity="0.08"/>'
            f'<polyline points="{" ".join(upper_pts)}" fill="none" stroke="#c23b2b" stroke-width="1.2" stroke-dasharray="4 3"/>'
            f'<polyline points="{" ".join(lower_pts)}" fill="none" stroke="#1c7c54" stroke-width="1.2" stroke-dasharray="4 3"/>'
        )

    y_mid = (y_min + y_max) / 2.0
    ticks = ""
    for pos in sorted({0, n // 3, (2 * n) // 3, n - 1}):
        anchor = "start" if pos == 0 else ("end" if pos == n - 1 else "middle")
        ticks += f'<text x="{x_at(pos):.1f}" y="{height - 8}" text-anchor="{anchor}" fill="#6b7280" font-size="9.5">{str(dates_list[pos])[2:]}</text>'

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="DR007与政策利率走廊">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {band_poly}
  <polyline points="{" ".join(anc_pts)}" fill="none" stroke="#181a1f" stroke-width="1.6" stroke-linejoin="miter"/>
  <polyline points="{" ".join(dr_pts)}" fill="none" stroke="#1f5ea8" stroke-width="1.9" stroke-linejoin="round"/>
  {"".join(touch_dots)}
  <text x="{ml - 5}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_max:.2f}%</text>
  <text x="{ml - 5}" y="{y_at(y_mid) + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_mid:.2f}%</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_min:.2f}%</text>
  <line x1="{ml + 2}" y1="11" x2="{ml + 16}" y2="11" stroke="#1f5ea8" stroke-width="2"/>
  <text x="{ml + 20}" y="14" fill="#374151" font-size="10">DR007</text>
  <line x1="{ml + 68}" y1="11" x2="{ml + 82}" y2="11" stroke="#181a1f" stroke-width="1.8"/>
  <text x="{ml + 86}" y="14" fill="#374151" font-size="10">政策利率锚(含2026-11-02切换隔夜1.25%)</text>
  <line x1="{ml + 2}" y1="26" x2="{ml + 16}" y2="26" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 20}" y="29" fill="#c23b2b" font-size="9.5">临时逆回购上限(+50bp)</text>
  <line x1="{ml + 158}" y1="26" x2="{ml + 172}" y2="26" stroke="#1c7c54" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 176}" y="29" fill="#1c7c54" font-size="9.5">临时正回购下限(-20bp)</text>
  {ticks}
</svg>"""


def render_l2_erp_svg(df_erp: pd.DataFrame, *, width: int = 760, height: int = 235) -> str:
    """绘制【锚二】股债利差 ERP 与滚动均值 ±2σ 轨道内联 SVG。"""
    if df_erp.empty:
        return _empty_svg(width, height, "暂无 L2 股债利差 ERP 数据，请运行 bruce calc --layer l2")
    sub = df_erp[df_erp["erp_mean_pct"].notna()].reset_index(drop=True)
    if len(sub) < 2:
        sub = df_erp.reset_index(drop=True)
    if len(sub) < 2:
        return _empty_svg(width, height, "股债利差 ERP 有效点数不足")

    n = len(sub)
    ml, mr, mt, mb = 48, 18, 26, 28
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    dates_list = [pd.to_datetime(d).date() for d in sub["as_of_date"]]
    all_nums: list[float] = []
    for col in ("erp_pct", "erp_upper_2sigma_pct", "erp_lower_2sigma_pct"):
        if col in sub.columns:
            all_nums.extend(float(v) for v in sub[col].dropna())
    y_min = min(all_nums) - 0.35
    y_max = max(all_nums) + 0.35

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (v - y_min) / max(y_max - y_min, 1e-6))

    erp_pts: list[str] = []
    mean_pts: list[str] = []
    up_pts: list[str] = []
    lo_pts: list[str] = []

    for i, row in sub.iterrows():
        xi = x_at(i)
        if pd.notna(row["erp_pct"]):
            erp_pts.append(f"{xi:.1f},{y_at(float(row['erp_pct'])):.1f}")
        if pd.notna(row["erp_mean_pct"]):
            mean_pts.append(f"{xi:.1f},{y_at(float(row['erp_mean_pct'])):.1f}")
        if pd.notna(row["erp_upper_2sigma_pct"]) and pd.notna(row["erp_lower_2sigma_pct"]):
            up_pts.append(f"{xi:.1f},{y_at(float(row['erp_upper_2sigma_pct'])):.1f}")
            lo_pts.append(f"{xi:.1f},{y_at(float(row['erp_lower_2sigma_pct'])):.1f}")

    band_svg = ""
    if len(up_pts) >= 2:
        poly_coords = " ".join(up_pts + list(reversed(lo_pts)))
        band_svg = (
            f'<polygon points="{poly_coords}" fill="#a86b15" opacity="0.08"/>'
            f'<polyline points="{" ".join(up_pts)}" fill="none" stroke="#1f5ea8" stroke-width="1.3" stroke-dasharray="4 3"/>'
            f'<polyline points="{" ".join(lo_pts)}" fill="none" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>'
            f'<polyline points="{" ".join(mean_pts)}" fill="none" stroke="#6b7280" stroke-width="1.1" stroke-dasharray="2 3"/>'
        )

    y_mid = (y_min + y_max) / 2.0
    ticks = ""
    for pos in sorted({0, n // 3, (2 * n) // 3, n - 1}):
        anchor = "start" if pos == 0 else ("end" if pos == n - 1 else "middle")
        ticks += f'<text x="{x_at(pos):.1f}" y="{height - 8}" text-anchor="{anchor}" fill="#6b7280" font-size="10">{str(dates_list[pos])[:7]}</text>'

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="股债利差ERP与均值正负2倍标准差轨道">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {band_svg}
  <polyline points="{" ".join(erp_pts)}" fill="none" stroke="#181a1f" stroke-width="2.0" stroke-linejoin="round"/>
  <text x="{ml - 6}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="10">{y_max:.1f}%</text>
  <text x="{ml - 6}" y="{y_at(y_mid) + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">{y_mid:.1f}%</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="10">{y_min:.1f}%</text>
  <line x1="{ml + 4}" y1="{mt - 12}" x2="{ml + 18}" y2="{mt - 12}" stroke="#181a1f" stroke-width="2"/>
  <text x="{ml + 22}" y="{mt - 8}" fill="#374151" font-size="10.5">股债利差 ERP</text>
  <line x1="{ml + 115}" y1="{mt - 12}" x2="{ml + 129}" y2="{mt - 12}" stroke="#1f5ea8" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 133}" y="{mt - 8}" fill="#1f5ea8" font-size="10">+2σ上轨(股票便宜→偏低)</text>
  <line x1="{ml + 275}" y1="{mt - 12}" x2="{ml + 289}" y2="{mt - 12}" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 293}" y="{mt - 8}" fill="#c23b2b" font-size="10">-2σ下轨(股票贵→偏高)</text>
  <text x="{ml + plot_w}" y="{mt - 8}" text-anchor="end" fill="#a86b15" font-size="10">阴影=轨内噪音区(强制中性)</text>
  {ticks}
</svg>"""


# ----------------------------------------------------------------------
# 数据装配与看板构建
# ----------------------------------------------------------------------


def _describe_vol_breadth_quadrant(vol_ratio_20d: float | None, breadth: float | None) -> str:
    if vol_ratio_20d is None or breadth is None:
        return "数据不足"
    high_vol = vol_ratio_20d >= 1.0
    high_br = breadth >= 0.5
    if high_vol and high_br:
        return "放量 + 宽广度（全市场广泛参与）"
    if high_vol and not high_br:
        return "放量 + 窄广度（权重或局部换手加大）"
    if not high_vol and high_br:
        return "缩量 + 宽广度（温和普涨、交投偏轻）"
    return "缩量 + 窄广度（交投冷清、结构偏弱）"


def _evaluate_if_basis_provisional(latest_if_rows: list[dict[str, Any]]) -> tuple[str, str, date | None]:
    """基于最新交易日 IF 次月/季月合约生成验证一状态枚举（绝不打分）。"""
    if not latest_if_rows:
        return "N/A", "尚未同步 IF 期货数据，请运行 bruce sync --scope futures && bruce calc --layer l2", None

    # 优先选取次月 (near_2) 或当季 (quarter_1) 作为观测主合约，避开临近交割日噪声
    preferred = [
        r for r in latest_if_rows
        if r["contract_role"] in ("near_2", "quarter_1", "quarter_2")
        and r["annualized_discount_rate"] is not None
    ]
    if not preferred:
        preferred = [r for r in latest_if_rows if r["annualized_discount_rate"] is not None]

    as_of = latest_if_rows[0]["trade_date"]
    if not preferred:
        return "N/A", "当日全部活跃 IF 合约 DTE<=0，年化基差率置 N/A", as_of

    primary = preferred[0]
    ann = float(primary["annualized_discount_rate"])
    div_flag = bool(primary["is_dividend_season"])

    # 贴水为正：非分红季深度贴水（>=8%）反映期货端对冲压制强/定价偏弱；显著升水（<=-2%）反映情绪偏暖
    if div_flag:
        if ann >= 0.12:
            rating = "偏低"
        elif ann <= -0.02:
            rating = "偏高"
        else:
            rating = "中性"
    else:
        if ann >= 0.08:
            rating = "偏低"
        elif ann <= -0.02:
            rating = "偏高"
        else:
            rating = "中性"

    parts = [
        f"{r['thscode']}({r['contract_role']}, DTE {r['dte_calendar_days']}d) 年化 {r['annualized_discount_rate']*100:+.2f}%"
        for r in preferred[:2]
    ]
    div_note = "；当前处 5-8 月分红期需警惕分红失真" if div_flag else ""
    summary = " / ".join(parts) + f"（贴水为正{div_note}；Phase 1 仅验证一就绪，覆盖率 1/6 仅观察）"
    return rating, summary, as_of


def _assert_dashboard_safe(html: str, cfg: AppConfig) -> None:
    """落盘前安全与架构契约断言：零密钥泄露、零外链 CDN、必含署名与免责声明。"""
    extra_secrets: tuple[str, ...] = ()
    try:
        key_val = cfg.load_api_key().get_secret_value()
        if key_val:
            extra_secrets = (key_val,)
    except RuntimeError:
        pass

    if contains_secret_leak(html, extra_secrets):
        raise RuntimeError("安全拦截：生成的 HTML 中检测到疑似 API Key 泄露，已中止写盘！")

    match = _EXTERNAL_RESOURCE_RE.search(html)
    if match:
        raise RuntimeError(f"离线契约拦截：HTML 包含外部网络资源引用: {match.group(0)}")

    for required in ("同花顺金融数据 API", "状态描述 ≠ 择时指令", "不构成任何投资建议"):
        if required not in html:
            raise RuntimeError(f"合规契约拦截：HTML 缺少必要文案 {required!r}")


def build_offline_dashboard(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    report_date: date | None = None,
    output_dir: Path | None = None,
) -> DashboardBuildResult:
    """读取 `bruce.duckdb` 派生表并渲染单文件离线 HTML 看板。"""
    cfg = config or load_config()
    tz = ZoneInfo(cfg.timezone)
    now_sh = datetime.now(tz)

    # 1. 加载 L3 双口径全市场数据
    l3_panels: dict[str, dict[str, Any]] = {}
    l3_as_of: date | None = None
    l89_spread_series = pd.Series(dtype=float)
    df_l3_sh = pd.DataFrame()
    l3_sh_raw: dict[str, Any] | None = None

    for univ in ("sh_sz", "all_a"):
        sql_l3 = "SELECT * FROM calc_l3_market_daily WHERE universe = ?"
        params_l3: list[Any] = [univ]
        if report_date is not None:
            sql_l3 += " AND trade_date <= ?"
            params_l3.append(report_date)
        sql_l3 += " ORDER BY trade_date ASC"
        df_u = db.conn.execute(sql_l3, params_l3).df()
        if univ == "sh_sz" and not df_u.empty:
            l89_spread_series = df_u["amount_price_spread"]
            df_l3_sh = df_u

        latest_rec: dict[str, Any] | None = None
        if not df_u.empty:
            last = df_u.iloc[-1]
            prev = df_u.iloc[-2] if len(df_u) >= 2 else None
            dt_val = pd.to_datetime(last["trade_date"]).date()
            if l3_as_of is None or dt_val > l3_as_of:
                l3_as_of = dt_val
            vr20 = None if pd.isna(last["vol_ratio_20d"]) else float(last["vol_ratio_20d"])
            br = None if pd.isna(last["breadth"]) else float(last["breadth"])
            sp_val = None if pd.isna(last["amount_price_spread"]) else float(last["amount_price_spread"])
            amt_yi = float(last["total_amount"]) / 1e8

            br_d1 = (
                f"{(br - float(prev['breadth'])) * 100:+.1f}pp"
                if (prev is not None and br is not None and pd.notna(prev["breadth"]))
                else "—"
            )
            sp_d1 = (
                f"{(sp_val - float(prev['amount_price_spread'])) * 100:+.2f}pp"
                if (prev is not None and sp_val is not None and pd.notna(prev["amount_price_spread"]))
                else "—"
            )
            amt_d1 = (
                f"{(amt_yi / (float(prev['total_amount']) / 1e8) - 1.0) * 100:+.1f}%"
                if (prev is not None and pd.notna(prev["total_amount"]) and float(prev["total_amount"]) > 0)
                else "—"
            )
            if univ == "sh_sz":
                l3_sh_raw = {
                    "trade_date": dt_val,
                    "breadth": br,
                    "amount_price_spread": sp_val,
                    "vol_ratio_20d": vr20,
                    "total_amount_yi": amt_yi,
                    "regime": str(last["breadth_spread_trin_regime"]),
                    "quadrant": _describe_vol_breadth_quadrant(vr20, br),
                }

            latest_rec = {
                "trade_date": dt_val,
                "n_total": int(last["n_total"]),
                "n_up": int(last["n_up"]),
                "n_down": int(last["n_down"]),
                "n_flat": int(last["n_flat"]),
                "total_amount_yi": amt_yi,
                "amount_d1_pct": amt_d1,
                "breadth_pct": f"{br * 100:.1f}%" if br is not None else "N/A",
                "breadth_d1_pp": br_d1,
                "spread_pp": (
                    f"{sp_val * 100:+.2f} pp"
                    if sp_val is not None
                    else "N/A"
                ),
                "spread_d1_pp": sp_d1,
                "spread_positive": bool(sp_val is not None and sp_val >= 0),
                "trin": f"{float(last['trin']):.3f}" if pd.notna(last["trin"]) else "N/A",
                "trin_status": str(last["trin_status"]),
                "vol_ratio_5d": f"{float(last['vol_ratio_5d']):.2f}x" if pd.notna(last["vol_ratio_5d"]) else "N/A",
                "vol_ratio_20d": f"{vr20:.2f}x" if vr20 is not None else "N/A",
                "vol_ratio_60d": f"{float(last['vol_ratio_60d']):.2f}x" if pd.notna(last["vol_ratio_60d"]) else "N/A",
                "regime": str(last["breadth_spread_trin_regime"]),
                "quadrant": _describe_vol_breadth_quadrant(vr20, br),
            }

        l3_panels[univ] = {
            "universe": univ,
            "label": "沪深 10 年可比 (sh_sz)" if univ == "sh_sz" else "全 A 含北交所 (all_a)",
            "latest": latest_rec,
            "sample_days": len(df_u),
            "breadth_spread_svg": render_l3_breadth_spread_svg(df_u),
            "vol_ratio_svg": render_vol_ratio_svg(df_u),
            "quadrant_svg": render_volume_breadth_quadrant_svg(df_u),
        }

    # 1.5 加载 L1 环境层（若尚未计算则优雅降级为 N/A）
    l1_as_of: date | None = None
    l1_data: dict[str, Any] | None = None
    l1_raw_latest: dict[str, Any] | None = None
    df_l1 = pd.DataFrame()
    l1_corridor_svg = _empty_svg(760, 230, "暂无 L1 环境层数据，请运行 bruce sync --scope l1 && bruce calc --layer l1")
    l1_ribbon_svg = _empty_svg(760, 64, "暂无 L1 环境水位历史序列")
    l1_fx_svg = _empty_svg(760, 225, "暂无中美利差与离岸汇率历史序列")

    has_l1_table = (
        db.conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name='calc_l1_environment'"
        ).fetchone()[0]
        > 0
    )
    if has_l1_table:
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
            omo_5d_row = db.conn.execute(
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
            omo_5d = float(omo_5d_row[0]) if omo_5d_row and omo_5d_row[0] is not None else None
            trend_cn = {"down": "下行 (down)", "flat": "走平 (flat)", "up": "上行 (up)", "na": "N/A"}
            pe_5y_raw = float(last_l1["hs300_pe_pct_5y"]) if pd.notna(last_l1["hs300_pe_pct_5y"]) else None
            pe_10y_raw = float(last_l1["hs300_pe_pct_10y"]) if pd.notna(last_l1["hs300_pe_pct_10y"]) else None
            trend_raw = str(last_l1["cn_10y_trend_60d"] or "na")
            val_rate_label, val_rate_badge_cls = _classify_l1_val_rate_badge(pe_5y_raw, pe_10y_raw, trend_raw)
            rationale_raw = str(last_l1["rationale"])
            rationale_items = [seg.strip() for seg in rationale_raw.split(" | ") if seg.strip()]
            l1_deltas = compute_l1_deltas_and_streak(df_l1)
            l1_raw_latest = {
                "overall_regime": str(last_l1["overall_regime"]),
                "hs300_pe": float(last_l1["hs300_pe"]) if pd.notna(last_l1["hs300_pe"]) else None,
                "hs300_pe_pct_5y": pe_5y_raw,
                "hs300_pe_pct_10y": pe_10y_raw,
                "cn_10y_cgb": float(last_l1["cn_10y_cgb"]) if pd.notna(last_l1["cn_10y_cgb"]) else None,
                "dr007_spread_bp": float(last_l1["dr007_spread_bp"]) if pd.notna(last_l1["dr007_spread_bp"]) else None,
                "cn_us_10y_spread_bp": float(last_l1["cn_us_10y_spread_bp"]) if pd.notna(last_l1["cn_us_10y_spread_bp"]) else None,
                "usdcnh": float(last_l1["usdcnh"]) if pd.notna(last_l1["usdcnh"]) else None,
                "regime_streak_days": l1_deltas["regime_streak_days"],
            }
            l1_data = {
                "as_of_date": str(l1_as_of),
                "overall_regime": str(last_l1["overall_regime"]),
                "regime_streak_days": l1_deltas["regime_streak_days"],
                "dr007_spread_d5": l1_deltas["dr007_spread_d5_txt"],
                "cn10y_d20": l1_deltas["cn10y_d20_txt"],
                "cn_us_d20": l1_deltas["cn_us_d20_txt"],
                "usdcnh_d60": l1_deltas["usdcnh_d60_txt"],
                "val_rate_badge_label": val_rate_label,
                "val_rate_badge_class": val_rate_badge_cls,
                "hs300_pe": f"{float(last_l1['hs300_pe']):.2f}" if pd.notna(last_l1["hs300_pe"]) else "N/A",
                "hs300_pe_pct_5y": f"{pe_5y_raw * 100:.1f}%" if pe_5y_raw is not None else "N/A",
                "hs300_pe_pct_10y": f"{pe_10y_raw * 100:.1f}%" if pe_10y_raw is not None else "N/A",
                "cn_10y_cgb": f"{float(last_l1['cn_10y_cgb']):.2f}%" if pd.notna(last_l1["cn_10y_cgb"]) else "N/A",
                "cn_10y_trend_60d": trend_cn.get(trend_raw, "N/A"),
                "dr007": f"{float(last_l1['dr007']):.2f}%" if pd.notna(last_l1["dr007"]) else "N/A",
                "dr007_20d_avg": f"{float(last_l1['dr007_20d_avg']):.2f}%" if pd.notna(last_l1["dr007_20d_avg"]) else "N/A",
                "omo_anchor": f"{float(last_l1['omo_7d_anchor']):.2f}%" if pd.notna(last_l1["omo_7d_anchor"]) else "N/A",
                "anchor_tool": active_anc.tool_label if active_anc is not None else "政策锚",
                "anchor_regime": active_anc.anchor_regime if active_anc is not None else "N/A",
                "anchor_effective": str(active_anc.effective_date) if active_anc is not None else "—",
                "corridor_range": (
                    f"[{active_anc.corridor_floor_rate:.2f}%, {active_anc.corridor_ceiling_rate:.2f}%]"
                    if active_anc is not None and active_anc.corridor_floor_rate is not None
                    else "无窄走廊"
                ),
                "dr007_spread_bp": f"{float(last_l1['dr007_spread_bp']):+.1f}bp" if pd.notna(last_l1["dr007_spread_bp"]) else "N/A",
                "ceiling_touches": int(last_l1["corridor_ceiling_touch_20d"]) if pd.notna(last_l1["corridor_ceiling_touch_20d"]) else "N/A",
                "ncd_1y_aaa": f"{float(last_l1['ncd_1y_aaa']):.2f}%" if pd.notna(last_l1["ncd_1y_aaa"]) else "N/A",
                "omo_net_5d": f"{omo_5d:+.0f} 亿" if omo_5d is not None else "N/A",
                "cn_us_spread_bp": f"{float(last_l1['cn_us_10y_spread_bp']):+.0f}bp" if pd.notna(last_l1["cn_us_10y_spread_bp"]) else "N/A",
                "usdcnh": f"{float(last_l1['usdcnh']):.4f}" if pd.notna(last_l1["usdcnh"]) else "N/A",
                "cnh_hibor_1w": f"{float(last_l1['cnh_hibor_1w']):.2f}%" if pd.notna(last_l1["cnh_hibor_1w"]) else "N/A",
                "fx_regime_shift": bool(last_l1["fx_regime_shift_flag"]) if pd.notna(last_l1["fx_regime_shift_flag"]) else False,
                "rationale": rationale_raw,
                "rationale_items": rationale_items,
            }
            l1_corridor_svg = render_l1_corridor_svg(df_l1, anchors)
            l1_ribbon_svg = render_l1_regime_ribbon_svg(df_l1)
            l1_fx_svg = render_l1_fx_spread_svg(df_l1)

    # 2. 加载 L2 验证一：IF 年化基差率 + 全 6 项禁打分体检表 + ERP 双因子图 + 四句话审计台账
    sql_if = "SELECT * FROM calc_l2_if_basis_daily"
    params_if: list[Any] = []
    if report_date is not None:
        sql_if += " WHERE trade_date <= ?"
        params_if.append(report_date)
    sql_if += " ORDER BY trade_date ASC, dte_calendar_days ASC"
    df_if = db.conn.execute(sql_if, params_if).df()

    if_as_of: date | None = None
    latest_if_rows: list[dict[str, Any]] = []
    if not df_if.empty:
        max_if_dt = pd.to_datetime(df_if["trade_date"].max()).date()
        if_as_of = max_if_dt
        day_if = df_if[pd.to_datetime(df_if["trade_date"]).dt.date == max_if_dt].sort_values("dte_calendar_days")
        for _, r in day_if.iterrows():
            latest_if_rows.append(
                {
                    "trade_date": max_if_dt,
                    "thscode": str(r["thscode"]),
                    "contract_role": str(r["contract_role"]),
                    "spot_close": float(r["spot_close"]),
                    "futures_close": float(r["futures_close"]),
                    "dte_calendar_days": int(r["dte_calendar_days"]) if pd.notna(r["dte_calendar_days"]) else None,
                    "raw_discount_rate": float(r["raw_discount_rate"]) if pd.notna(r["raw_discount_rate"]) else None,
                    "annualized_discount_rate": (
                        float(r["annualized_discount_rate"]) if pd.notna(r["annualized_discount_rate"]) else None
                    ),
                    "is_dividend_season": bool(r["is_dividend_season"]),
                    "is_near_expiry": bool(r["is_near_expiry"]),
                    "data_quality_note": str(r["data_quality_note"]) if pd.notna(r["data_quality_note"]) else "",
                }
            )
    if_basis_svg = render_if_basis_svg(df_if)

    # 全 6 项禁打分体检表与全部 6 项存量可视化装配（严格复用 l2_checkup.py 唯一口径）
    existing_l2_tables = {
        str(r[0])
        for r in db.conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main' AND table_name LIKE 'calc_l2_%'"
        ).fetchall()
    }
    erp_svg = _empty_svg(760, 235, "暂无股债利差 ERP 数据，请运行 bruce calc --layer l2")
    erp_drivers_svg = _empty_svg(760, 165, "暂无 ERP 双因子拆解历史")
    erp_latest: dict[str, Any] | None = None
    erp_raw_latest: dict[str, Any] | None = None
    if "calc_l2_erp_daily" in existing_l2_tables:
        sql_erp = "SELECT * FROM calc_l2_erp_daily"
        params_erp: list[Any] = []
        if report_date is not None:
            sql_erp += " WHERE as_of_date <= ?"
            params_erp.append(report_date)
        sql_erp += " ORDER BY as_of_date ASC"
        df_erp = db.conn.execute(sql_erp, params_erp).df()
        if not df_erp.empty:
            erp_svg = render_l2_erp_svg(df_erp)
            erp_drivers_svg = render_l2_erp_drivers_svg(df_erp)
            last_e = df_erp.iloc[-1]
            erp_raw_latest = {
                "erp_pct": float(last_e["erp_pct"]) if pd.notna(last_e["erp_pct"]) else None,
                "erp_zscore": float(last_e["erp_zscore"]) if pd.notna(last_e["erp_zscore"]) else None,
                "ey_contribution_pp": float(last_e["ey_contribution_pp"]) if pd.notna(last_e["ey_contribution_pp"]) else None,
                "bond_contribution_pp": float(last_e["bond_contribution_pp"]) if pd.notna(last_e["bond_contribution_pp"]) else None,
                "dominant_driver": str(last_e["dominant_driver"]),
            }
            erp_latest = {
                "as_of_date": str(pd.to_datetime(last_e["as_of_date"]).date()),
                "erp_pct": f"{float(last_e['erp_pct']):.2f}%",
                "ey_pct": f"{float(last_e['earnings_yield_pct']):.2f}%",
                "cgb_pct": f"{float(last_e['cn_10y_cgb_pct']):.2f}%",
                "zscore": f"{float(last_e['erp_zscore']):+.2f}σ" if pd.notna(last_e["erp_zscore"]) else "N/A",
                "ey_contrib": f"{float(last_e['ey_contribution_pp']):+.2f}pp" if pd.notna(last_e["ey_contribution_pp"]) else "N/A",
                "bond_contrib": f"{float(last_e['bond_contribution_pp']):+.2f}pp" if pd.notna(last_e["bond_contribution_pp"]) else "N/A",
                "dominant_driver": str(last_e["dominant_driver"]),
                "rating": str(last_e["rating"]),
            }

    # 锚一：估值劈叉对比标尺
    val_raw_latest: dict[str, Any] | None = None
    val_dispersion_items: list[dict[str, Any]] = []
    if l1_raw_latest and l1_raw_latest.get("hs300_pe") is not None:
        val_dispersion_items.append(
            {
                "label": "沪深300 PE (L1大盘)",
                "value_text": f"{l1_raw_latest['hs300_pe']:.2f}x",
                "pct_10y": l1_raw_latest.get("hs300_pe_pct_10y"),
                "pct_5y": l1_raw_latest.get("hs300_pe_pct_5y"),
            }
        )
    if "calc_l2_valuation_position" in existing_l2_tables:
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
                "as_of_date": str(pd.to_datetime(lv["as_of_date"]).date()),
                "mktcap_to_gdp": float(lv["mktcap_to_gdp"]) if pd.notna(lv["mktcap_to_gdp"]) else None,
                "mktcap_to_gdp_pct_5y": float(lv["mktcap_to_gdp_pct_5y"]) if pd.notna(lv["mktcap_to_gdp_pct_5y"]) else None,
                "mktcap_to_gdp_pct_10y": float(lv["mktcap_to_gdp_pct_10y"]) if pd.notna(lv["mktcap_to_gdp_pct_10y"]) else None,
                "full_a_pe_equal": float(lv["full_a_pe_equal"]) if pd.notna(lv["full_a_pe_equal"]) else None,
                "full_a_pe_equal_pct_5y": float(lv["full_a_pe_equal_pct_5y"]) if pd.notna(lv["full_a_pe_equal_pct_5y"]) else None,
                "full_a_pe_equal_pct_10y": float(lv["full_a_pe_equal_pct_10y"]) if pd.notna(lv["full_a_pe_equal_pct_10y"]) else None,
                "full_a_pe_median": float(lv["full_a_pe_median"]) if pd.notna(lv["full_a_pe_median"]) else None,
                "full_a_pe_median_pct_5y": float(lv["full_a_pe_median_pct_5y"]) if pd.notna(lv["full_a_pe_median_pct_5y"]) else None,
                "full_a_pe_median_pct_10y": float(lv["full_a_pe_median_pct_10y"]) if pd.notna(lv["full_a_pe_median_pct_10y"]) else None,
            }
            if val_raw_latest["full_a_pe_equal"] is not None:
                val_dispersion_items.append(
                    {
                        "label": "全A等权 PE (锚一)",
                        "value_text": f"{val_raw_latest['full_a_pe_equal']:.2f}x",
                        "pct_10y": val_raw_latest["full_a_pe_equal_pct_10y"],
                        "pct_5y": val_raw_latest["full_a_pe_equal_pct_5y"],
                    }
                )
            if val_raw_latest["full_a_pe_median"] is not None:
                val_dispersion_items.append(
                    {
                        "label": "全A中位 PE (锚一)",
                        "value_text": f"{val_raw_latest['full_a_pe_median']:.2f}x",
                        "pct_10y": val_raw_latest["full_a_pe_median_pct_10y"],
                        "pct_5y": val_raw_latest["full_a_pe_median_pct_5y"],
                    }
                )
            if val_raw_latest["mktcap_to_gdp"] is not None:
                val_dispersion_items.append(
                    {
                        "label": "总市值/GDP (巴菲特)",
                        "value_text": f"{val_raw_latest['mktcap_to_gdp']*100:.1f}%",
                        "pct_10y": val_raw_latest["mktcap_to_gdp_pct_10y"],
                        "pct_5y": val_raw_latest["mktcap_to_gdp_pct_5y"],
                    }
                )
    val_dispersion_svg = render_l2_valuation_dispersion_svg(val_dispersion_items)

    # 锚三：国家队季报股数趋势图
    nt_raw_latest: dict[str, Any] | None = None
    nt_svg = _empty_svg(760, 195, "暂无国家队季报持仓趋势数据")
    if "calc_l2_national_team_quarterly" in existing_l2_tables:
        sql_nt = "SELECT * FROM calc_l2_national_team_quarterly"
        params_nt: list[Any] = []
        if report_date is not None:
            sql_nt += " WHERE disclosure_deadline <= ?"
            params_nt.append(report_date)
        sql_nt += " ORDER BY report_period ASC"
        df_nt = db.conn.execute(sql_nt, params_nt).df()
        if not df_nt.empty:
            nt_svg = render_l2_national_team_svg(df_nt)
            last_nt = df_nt.iloc[-1]
            nt_raw_latest = {
                "report_period": str(pd.to_datetime(last_nt["report_period"]).date()),
                "disclosure_deadline": str(pd.to_datetime(last_nt["disclosure_deadline"]).date()),
                "total_shares_yi": f"{float(last_nt['total_shares']) / 1e8:,.1f} 亿股",
                "common_shares_qoq_pct": float(last_nt["common_shares_qoq_pct"]) if pd.notna(last_nt["common_shares_qoq_pct"]) else None,
                "common_shares_4q_pct": float(last_nt["common_shares_4q_pct"]) if pd.notna(last_nt["common_shares_4q_pct"]) else None,
                "consecutive_increase_quarters": int(last_nt["consecutive_increase_quarters"]),
                "consecutive_decrease_quarters": int(last_nt["consecutive_decrease_quarters"]),
            }

    # 验证二：19 只宽基 ETF 清洗速率轨道图 + 7 大家族资金流向拆解条
    etf_raw_latest: dict[str, Any] | None = None
    etf_flow_svg = _empty_svg(760, 225, "暂无 19 只宽基 ETF 清洗份额速率数据")
    etf_cal_ver = "draft_v0"
    try:
        v_row = db.conn.execute(
            "SELECT DISTINCT calibrated_version FROM ref_etf_pool WHERE is_active = TRUE AND calibrated_version IS NOT NULL ORDER BY calibrated_version LIMIT 1"
        ).fetchone()
        if v_row and v_row[0]:
            etf_cal_ver = str(v_row[0])
    except Exception:
        pass
    if "calc_l2_etf_flow_daily" in existing_l2_tables:
        sql_etf = "SELECT * FROM calc_l2_etf_flow_daily"
        params_etf: list[Any] = []
        if report_date is not None:
            sql_etf += " WHERE trade_date <= ?"
            params_etf.append(report_date)
        sql_etf += " ORDER BY trade_date ASC"
        df_etf = db.conn.execute(sql_etf, params_etf).df()
        if not df_etf.empty:
            etf_flow_svg = render_l2_etf_flow_svg(
                df_etf,
                smooth_window=int(cfg.l2.etf_smooth_long_window),
                band_sigma=float(cfg.l2.etf_band_sigma),
                cal_version=etf_cal_ver,
            )
            last_etf = df_etf.iloc[-1]
            etf_raw_latest = {
                "trade_date": str(pd.to_datetime(last_etf["trade_date"]).date()),
                "active_etf_count": int(last_etf["active_etf_count"]),
                "pool_size": int(last_etf["pool_size"]),
                "rate_5d_smooth": float(last_etf["rate_5d_smooth"]) if pd.notna(last_etf["rate_5d_smooth"]) else None,
                "rate_20d_smooth": float(last_etf["rate_20d_smooth"]) if pd.notna(last_etf["rate_20d_smooth"]) else None,
                "upper_band": float(last_etf["upper_band"]) if pd.notna(last_etf["upper_band"]) else None,
                "lower_band": float(last_etf["lower_band"]) if pd.notna(last_etf["lower_band"]) else None,
                "band_status": str(last_etf["band_status"]),
                "cal_version": etf_cal_ver,
                "smooth_window": int(cfg.l2.etf_smooth_long_window),
                "band_sigma": float(cfg.l2.etf_band_sigma),
            }
    etf_family_rows = compute_etf_family_flows(db, report_date=report_date)
    etf_family_svg = render_etf_family_bars_svg(etf_family_rows)

    # 验证三：恒生指数 & 恒生科技中期趋势双联图
    df_hk = pd.DataFrame()
    hk_raw_latest: dict[str, Any] | None = None
    hsi_svg, hstech_svg = render_l2_hk_trend_svgs(df_hk)
    if "calc_l2_hk_trend_daily" in existing_l2_tables:
        sql_hk = "SELECT * FROM calc_l2_hk_trend_daily"
        params_hk: list[Any] = []
        if report_date is not None:
            sql_hk += " WHERE trade_date <= ?"
            params_hk.append(report_date)
        sql_hk += " ORDER BY trade_date ASC"
        df_hk = db.conn.execute(sql_hk, params_hk).df()
        if not df_hk.empty:
            hsi_svg, hstech_svg = render_l2_hk_trend_svgs(df_hk)
            last_hk = df_hk.iloc[-1]
            hk_raw_latest = {
                "trade_date": str(pd.to_datetime(last_hk["trade_date"]).date()),
                "hsi_close": float(last_hk["hsi_close"]) if pd.notna(last_hk["hsi_close"]) else None,
                "hsi_ma60": float(last_hk["hsi_ma60"]) if pd.notna(last_hk["hsi_ma60"]) else None,
                "hsi_structure": str(last_hk["hsi_structure"]),
                "hstech_close": float(last_hk["hstech_close"]) if pd.notna(last_hk["hstech_close"]) else None,
                "hstech_ma60": float(last_hk["hstech_ma60"]) if pd.notna(last_hk["hstech_ma60"]) else None,
                "hstech_structure": str(last_hk["hstech_structure"]),
            }

    snapshot = build_checkup_snapshot_from_db(db, cfg, checkup_date=report_date)
    checkup_items = [
        {
            "key": it.key,
            "role": it.role,
            "name": it.name,
            "rating": it.rating,
            "summary": it.summary,
            "metric_value": it.metric_value,
            "window": it.window,
            "as_of_date": it.as_of_date.isoformat() if it.as_of_date else "—",
            "phase_pending": it.rating == "N/A",
        }
        for it in snapshot.items
    ]
    valid_count = snapshot.valid_count
    consensus_status = snapshot.consensus_status
    span_days = snapshot.cross_section_span_days
    span_range_txt = (
        f"{snapshot.min_item_as_of_date} ~ {snapshot.max_item_as_of_date}"
        if snapshot.min_item_as_of_date and snapshot.max_item_as_of_date
        else "—"
    )
    hf_span_days = snapshot.high_freq_span_days
    hf_span_range_txt = (
        f"{snapshot.high_freq_min_date} ~ {snapshot.high_freq_max_date}"
        if snapshot.high_freq_min_date and snapshot.high_freq_max_date
        else "—"
    )
    l2_span_meta = {
        "total_days": span_days,
        "total_range": span_range_txt,
        "hf_days": hf_span_days,
        "hf_range": hf_span_range_txt,
        "is_quarterly_lag_only": snapshot.is_quarterly_lag_only,
        "has_abnormal_gap": snapshot.has_abnormal_cross_section_gap,
        "hf_level": (
            "danger"
            if snapshot.has_abnormal_cross_section_gap
            else ("warn" if (hf_span_days is not None and hf_span_days >= HIGH_FREQ_SPAN_CAUTION_DAYS) else "ok")
        ),
    }

    # 读取四句话审计记录（优先展示当前 active 记录，无则展示实时预览）
    audit_history = list_audit_records(db, limit=6)
    active_audit = next((r for r in audit_history if r.lifecycle_state == "active"), None)
    if active_audit is not None:
        audit_display = {
            "is_committed": True,
            "record_id": active_audit.record_id,
            "created_date": str(active_audit.created_date),
            "lifecycle_state": active_audit.lifecycle_state,
            "sentences": [
                active_audit.sentence_1_status,
                active_audit.sentence_2_horizon,
                active_audit.sentence_3_evidence,
                active_audit.sentence_4_invalidation,
            ],
        }
    else:
        audit_display = {
            "is_committed": False,
            "record_id": "待签发预览（运行 bruce checkup --commit-audit 正式落库）",
            "created_date": str(snapshot.checkup_date),
            "lifecycle_state": "preview",
            "sentences": list(format_four_sentences(snapshot)),
        }
    audit_history_rows = [
        {
            "record_id": r.record_id,
            "created_date": str(r.created_date),
            "lifecycle_state": r.lifecycle_state,
            "status_sentence": r.sentence_1_status,
            "invalidation_reason": r.invalidation_reason or "—",
        }
        for r in audit_history
    ]

    # 3. 加载 L3 指标五：期权 PCR（300 vs 500 严格隔离，Volume vs OI 严格隔离）
    sql_pcr = "SELECT * FROM calc_l3_options_pcr_daily"
    params_pcr: list[Any] = []
    if report_date is not None:
        sql_pcr += " WHERE trade_date <= ?"
        params_pcr.append(report_date)
    sql_pcr += " ORDER BY variety_code ASC, trade_date ASC"
    df_pcr_all = db.conn.execute(sql_pcr, params_pcr).df()

    pcr_as_of: date | None = None
    pcr_cards: list[dict[str, Any]] = []
    pcr_meta_order = [
        ("IO", "300 体系 · 沪深 300 股指期权 (IO · CFFEX)", "hs300"),
        ("510300O", "300 体系 · 上交所 300ETF 期权 (510300O · SSE)", "hs300"),
        ("510500O", "500 体系 · 上交所 500ETF 期权 (510500O · SSE)", "csi500"),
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
                "trade_date": dt_p,
                "coverage_pct": f"{float(last_p['coverage_ratio']) * 100:.1f}%",
                "coverage_ok": float(last_p["coverage_ratio"]) >= cfg.options.coverage_warn_threshold,
                "contracts_txt": f"{int(last_p['active_contracts_fetched'])}/{int(last_p['active_contracts_total'])}",
                "volume_pcr": f"{float(last_p['volume_pcr']):.3f}" if pd.notna(last_p["volume_pcr"]) else "N/A",
                "volume_pcr_ma5": f"{float(last_p['volume_pcr_ma5']):.3f}" if pd.notna(last_p["volume_pcr_ma5"]) else "N/A",
                "oi_pcr": f"{float(last_p['oi_pcr']):.3f}" if pd.notna(last_p["oi_pcr"]) else "N/A",
                "oi_pcr_ma5": f"{float(last_p['oi_pcr_ma5']):.3f}" if pd.notna(last_p["oi_pcr_ma5"]) else "N/A",
                "is_expiry_week": bool(last_p["is_expiry_week"]),
            }
        pcr_cards.append(
            {
                "variety_code": vc,
                "title": label,
                "group_tag": group_tag,
                "latest": latest_p,
                "svg": render_options_pcr_svg(sub_p, label),
            }
        )

    # 4. 装配 L89 十年分布与极端切片折叠面板数据
    l89_info: dict[str, Any] = {
        "has_data": not l89_spread_series.empty,
        "histogram_svg": render_l89_histogram_svg(l89_spread_series),
        "sample_days": int(l89_spread_series.dropna().shape[0]),
        "extreme_neg": [],
        "extreme_pos": [],
        "stats": None,
    }
    if not l89_spread_series.empty:
        clean_s = l89_spread_series.dropna()
        df_sh = db.conn.execute(
            """
            SELECT amount_price_spread, trin,
                   CASE WHEN (n_up + n_down) = 0 OR (up_amount + down_amount) <= 0 THEN NULL
                        ELSE (up_amount / (up_amount + down_amount)) - (n_up::DOUBLE / (n_up + n_down)::DOUBLE)
                   END AS spread_ex_flat
            FROM calc_l3_market_daily
            WHERE universe = 'sh_sz' AND trin IS NOT NULL
            """
        ).df()
        ex_rate = float(((df_sh["spread_ex_flat"] > 0) == (df_sh["trin"] < 1.0)).mean()) if not df_sh.empty else float("nan")
        spearman = (
            float(df_sh["amount_price_spread"].rank().corr(df_sh["trin"].rank()))
            if len(df_sh) > 2
            else float("nan")
        )
        l89_info["stats"] = {
            "mean": f"{float(clean_s.mean())*100:+.2f} pp",
            "p5": f"{float(clean_s.quantile(0.05))*100:+.2f} pp",
            "p50": f"{float(clean_s.quantile(0.50))*100:+.2f} pp",
            "p95": f"{float(clean_s.quantile(0.95))*100:+.2f} pp",
            "ex_flat_match": f"{ex_rate*100:.2f}%" if not math.isnan(ex_rate) else "N/A",
            "spearman": f"{spearman:.4f}" if not math.isnan(spearman) else "N/A",
        }

    csv_path = cfg.output_dir / "research" / "l89_extreme_days.csv"
    if csv_path.exists():
        try:
            ext_df = pd.read_csv(csv_path)
            for slice_key, target_list in [
                ("extreme_negative_top20", l89_info["extreme_neg"]),
                ("extreme_positive_top20", l89_info["extreme_pos"]),
            ]:
                sub_e = ext_df[ext_df["slice_type"] == slice_key].head(8)
                for _, er in sub_e.iterrows():
                    target_list.append(
                        {
                            "trade_date": str(er["trade_date"])[:10],
                            "breadth": f"{float(er['breadth'])*100:.1f}%",
                            "spread": f"{float(er['amount_price_spread'])*100:+.2f}pp",
                            "trin": f"{float(er['trin']):.2f}" if pd.notna(er["trin"]) else "N/A",
                            "large_up": f"{float(er['large_up_ratio'])*100:.1f}%",
                            "large_ret": f"{float(er['large_avg_ret'])*100:+.2f}%",
                            "small_up": f"{float(er['small_up_ratio'])*100:.1f}%",
                            "small_ret": f"{float(er['small_avg_ret'])*100:+.2f}%",
                        }
                    )
        except Exception:
            pass

    # 确定报告截点日期与各层滞后告警、系统健康度 SLA 巡检
    candidate_dates = [d for d in (report_date, l1_as_of, if_as_of, pcr_as_of, l3_as_of) if d is not None]
    eff_report_date = report_date or (max(candidate_dates) if candidate_dates else now_sh.date())

    # 装配首屏 30 秒晨会驾驶舱（基准行情条、跨层张力/背离、审计临界距离雷达、Slice 3.2 实证基线）
    benchmark_strip = build_benchmark_strip(
        db,
        report_date=report_date,
        df_l1=df_l1,
        df_hk=df_hk,
        df_l3_sh=df_l3_sh,
    )
    if_preferred = [
        r
        for r in latest_if_rows
        if r["contract_role"] in ("near_2", "quarter_1", "quarter_2")
        and r["annualized_discount_rate"] is not None
    ] or [r for r in latest_if_rows if r["annualized_discount_rate"] is not None]
    if_primary = if_preferred[0] if if_preferred else None

    l2_proximity = build_l2_trigger_proximity(
        snapshot,
        val_row=val_raw_latest,
        erp_row=erp_raw_latest,
        nt_row=nt_raw_latest,
        if_primary=if_primary,
        etf_row=etf_raw_latest,
        hk_row=hk_raw_latest,
        cfg=cfg,
    )
    cross_layer_insights = build_cross_layer_insights(
        l1_raw=l1_raw_latest,
        val_row=val_raw_latest,
        erp_row=erp_raw_latest,
        snapshot=snapshot,
        l3_sh_raw=l3_sh_raw,
    )
    research_baselines = load_research_baselines(
        cfg,
        l1_regime=l1_raw_latest["overall_regime"] if l1_raw_latest else None,
        snapshot=snapshot,
        l3_sh_raw=l3_sh_raw,
    )

    as_of_lags = {
        "l1": _compute_lag_meta(l1_as_of, eff_report_date, warn_days=7, danger_days=12),
        "l3": _compute_lag_meta(l3_as_of, eff_report_date, warn_days=1, danger_days=4),
        "if": _compute_lag_meta(if_as_of, eff_report_date, warn_days=1, danger_days=4),
        "pcr": _compute_lag_meta(pcr_as_of, eff_report_date, warn_days=1, danger_days=4),
    }

    extra_secrets_for_health: tuple[str, ...] = ()
    try:
        kv = cfg.load_api_key().get_secret_value()
        if kv:
            extra_secrets_for_health = (kv,)
    except RuntimeError:
        pass

    health_view: dict[str, Any] | None = None
    try:
        h_rep = collect_system_health(db, cfg, reference_date=eff_report_date)
        st_cn_map = {"healthy": "正常 (healthy)", "warn": "需关注 (warn)", "degraded": "异常降级 (degraded)"}
        st_cls_map = {"healthy": "badge-ok", "warn": "badge-neutral", "degraded": "badge-high"}
        stale_or_missing = [f for f in h_rep.freshness if f.status != "ok"]
        lagged_pills = [k.upper() for k, m in as_of_lags.items() if m["level"] in ("warn", "danger")]
        eff_overall = h_rep.overall_status
        if eff_overall == "healthy" and lagged_pills:
            eff_overall = "warn"
        issue_parts: list[str] = []
        if lagged_pills:
            issue_parts.append(f"高频截点滞后({', '.join(lagged_pills)})")
        if stale_or_missing:
            issue_parts.append(f"表 SLA 异常 {len(stale_or_missing)} 项")
        if h_rep.audit_attention_needed:
            issue_parts.append("审计需复核")
        if h_rep.recent_etl_failed > 0:
            issue_parts.append(f"近期 ETL 失败 {h_rep.recent_etl_failed} 次")

        health_view = {
            "overall_status": eff_overall,
            "overall_label": st_cn_map.get(eff_overall, eff_overall),
            "overall_badge_class": st_cls_map.get(eff_overall, "badge-na"),
            "summary_note": " · ".join(issue_parts) if issue_parts else "全部 9 张核心派生表在 SLA 内且审计记录生效",
            "reference_date": str(h_rep.reference_date),
            "active_audit_id": h_rep.active_audit_id or "无生效记录",
            "active_audit_days_remaining": h_rep.active_audit_days_remaining,
            "audit_attention_needed": h_rep.audit_attention_needed,
            "audit_attention_reason": (
                _sanitize_offline_text(h_rep.audit_attention_reason, extra_secrets_for_health)
                if h_rep.audit_attention_reason
                else None
            ),
            "recent_etl_total": h_rep.recent_etl_total,
            "recent_etl_failed": h_rep.recent_etl_failed,
            "recent_etl_failures": [
                {
                    "job_name": f["job_name"],
                    "started_at": str(f["started_at"])[:19],
                    "error_message": _sanitize_offline_text(str(f["error_message"]), extra_secrets_for_health)[:160],
                }
                for f in h_rep.recent_etl_failures
            ],
            "freshness": [
                {
                    "layer": f.layer,
                    "dataset": f.dataset,
                    "latest_date": str(f.latest_date) if f.latest_date else "—",
                    "age_txt": f"{f.age_days}d / {f.sla_max_days}d" if f.age_days is not None else f"— / {f.sla_max_days}d",
                    "status": f.status,
                    "status_label": {"ok": "正常", "stale": "超期", "missing": "缺失"}.get(f.status, f.status),
                    "status_class": {"ok": "badge-ok", "stale": "badge-neutral", "missing": "badge-high"}.get(f.status, "badge-na"),
                    "row_count": f.row_count,
                }
                for f in h_rep.freshness
            ],
        }
    except Exception:
        health_view = None

    # 渲染 Jinja2 模板（显式包含 .j2 后缀确保自动 HTML 转义生效，防止 DTE<=0 等字符未转义）
    templates_dir = Path(__file__).resolve().parent / "templates"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(templates_dir)),
        autoescape=jinja2.select_autoescape(["html", "xml", "j2"]),
    )
    template = env.get_template("dashboard.html.j2")
    html = template.render(
        version=__version__,
        generated_at=now_sh.strftime("%Y-%m-%d %H:%M:%S %Z"),
        report_date=str(eff_report_date),
        l1_as_of=str(l1_as_of) if l1_as_of else "N/A",
        l3_as_of=str(l3_as_of) if l3_as_of else "N/A",
        if_as_of=str(if_as_of) if if_as_of else "N/A",
        pcr_as_of=str(pcr_as_of) if pcr_as_of else "N/A",
        as_of_lags=as_of_lags,
        health=health_view,
        benchmark_strip=benchmark_strip,
        cross_layer_insights=cross_layer_insights,
        l1=l1_data,
        l1_corridor_svg=l1_corridor_svg,
        l1_ribbon_svg=l1_ribbon_svg,
        l1_fx_svg=l1_fx_svg,
        l3_panels=l3_panels,
        l3_sh_summary=l3_panels.get("sh_sz", {}).get("latest"),
        checkup_items=checkup_items,
        valid_count=valid_count,
        consensus_status=consensus_status,
        span_days=span_days,
        span_range_txt=span_range_txt,
        l2_span_meta=l2_span_meta,
        l2_counts={
            "high": snapshot.high_count,
            "neutral": snapshot.neutral_count,
            "low": snapshot.low_count,
            "na": snapshot.na_count,
        },
        l2_proximity=l2_proximity,
        val_dispersion_svg=val_dispersion_svg,
        erp_svg=erp_svg,
        erp_drivers_svg=erp_drivers_svg,
        erp_latest=erp_latest,
        nt_svg=nt_svg,
        nt_latest=nt_raw_latest,
        etf_flow_svg=etf_flow_svg,
        etf_family_svg=etf_family_svg,
        etf_latest=etf_raw_latest,
        hsi_svg=hsi_svg,
        hstech_svg=hstech_svg,
        hk_latest=hk_raw_latest,
        audit_display=audit_display,
        audit_history=audit_history_rows,
        latest_if_rows=latest_if_rows,
        if_basis_svg=if_basis_svg,
        pcr_cards=pcr_cards,
        research_baselines=research_baselines,
        l89=l89_info,
    )

    # 写盘前执行严格安全与合规断言
    _assert_dashboard_safe(html, cfg)

    out_dir = output_dir or (cfg.output_dir / "reports")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"bruce_dashboard_{eff_report_date.isoformat()}.html"
    out_path.write_text(html, encoding="utf-8")

    return DashboardBuildResult(
        report_date=eff_report_date,
        output_path=out_path,
        size_bytes=out_path.stat().st_size,
        l3_as_of=l3_as_of,
        if_as_of=if_as_of,
        pcr_as_of=pcr_as_of,
        l1_as_of=l1_as_of,
        l2_valid_count=valid_count,
        l2_consensus=consensus_status,
        l2_span_days=span_days,
        l2_high_freq_span_days=hf_span_days,
    )
