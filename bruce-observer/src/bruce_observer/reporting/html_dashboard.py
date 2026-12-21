"""单文件离线 HTML 看板生成器（零外部 CDN 依赖 + 内联 SVG + 防泄露断言）。

架构红线（docs/ARCHITECTURE.md 第 8.2 节）：
1. 零外部网络依赖：严禁引入任何 http/https 外链 JS/CSS/字体/CDN；
2. 凭据零泄露：写入前强制正则校验，禁止出现 `sk-fuyao-` 或运行态 Key 明文；
3. 三层视觉隔离：
   - 第一层（环境层）：Phase 1 清晰标灰 `N/A（Phase 2 待接入）`；
   - 第二层（结构层）：严禁打分制，固定 4 列体检表 + 覆盖率 `X/6` + 截面跨度 + 四句话审计区块，Phase 1 点亮【验证一】IF 年化基差率；
   - 第三层（波动层）：显式将广度/额价差/TRIN 合并在单一独立维度卡片中；量比独立卡片含放量×广度四象限；300 vs 500 期权 PCR 与 Volume vs OI PCR 严格分图隔离并标注交割周阴影；
   - 折叠研究面板：L89 十年分布直方图与极端切片。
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
from bruce_observer.config import AppConfig, contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l1_environment import PolicyRateAnchor, load_policy_anchors_from_db, lookup_policy_anchor
from bruce_observer.engines.l2_checkup import (
    build_checkup_snapshot_from_db,
    format_four_sentences,
    list_audit_records,
)

_EXTERNAL_RESOURCE_RE = re.compile(
    r"""(?:<script[^>]+src\s*=\s*['"]https?://|<link[^>]+href\s*=\s*['"]https?://|<img[^>]+src\s*=\s*['"]https?://|@import\s+url\(['"]?https?://|url\(['"]?https?://)""",
    re.IGNORECASE,
)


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


def render_l3_breadth_spread_svg(df: pd.DataFrame, *, width: int = 760, height: int = 320) -> str:
    """绘制近 N 日双联图：上方广度（含 80%/20% 线），下方额价差柱状图（红正蓝负）。"""
    if df.empty:
        return _empty_svg(width, height, "暂无 L3 微观结构数据，请先运行 bruce calc --layer l3")

    sub = df.tail(90).reset_index(drop=True)
    n = len(sub)
    ml, mr, mt, mb = 48, 18, 22, 28
    gap = 28
    plot_w = width - ml - mr
    top_h = 122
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

    # X 轴抽样刻度（最多 6 个日期）
    tick_indices = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1}) if n > 1 else [0]
    ticks_svg = []
    for idx in tick_indices:
        dt_txt = _fmt_date_short(pd.to_datetime(sub.loc[idx, "trade_date"]).date())
        ticks_svg.append(
            f'<text x="{x_at(idx):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">{dt_txt}</text>'
        )

    last_row = sub.iloc[-1]
    last_x = x_at(n - 1)
    last_by = y_breadth(last_row["breadth"]) if pd.notna(last_row["breadth"]) else mt + top_h / 2

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="广度与额价差近90日趋势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{top_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{top_h * 0.20:.1f}" fill="#1c7c54" opacity="0.06"/>
  <rect x="{ml}" y="{mt + top_h * 0.80:.1f}" width="{plot_w}" height="{top_h * 0.20:.1f}" fill="#c23b2b" opacity="0.06"/>
  <line x1="{ml}" y1="{y_breadth(0.8):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.8):.1f}" stroke="#1c7c54" stroke-dasharray="4 3" stroke-width="1" opacity="0.7"/>
  <line x1="{ml}" y1="{y_breadth(0.5):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.5):.1f}" stroke="#d1cfc7" stroke-dasharray="2 3" stroke-width="1"/>
  <line x1="{ml}" y1="{y_breadth(0.2):.1f}" x2="{ml + plot_w}" y2="{y_breadth(0.2):.1f}" stroke="#c23b2b" stroke-dasharray="4 3" stroke-width="1" opacity="0.7"/>
  <text x="{ml - 6}" y="{y_breadth(0.8) + 3:.1f}" text-anchor="end" fill="#1c7c54" font-size="10">80%</text>
  <text x="{ml - 6}" y="{y_breadth(0.5) + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">50%</text>
  <text x="{ml - 6}" y="{y_breadth(0.2) + 3:.1f}" text-anchor="end" fill="#c23b2b" font-size="10">20%</text>
  <text x="{ml + 6}" y="{mt + 13}" fill="#374151" font-size="11" font-weight="600">全市场广度 Breadth（近 {n} 交易日）</text>
  <polygon points="{b_area}" fill="#1f5ea8" opacity="0.10"/>
  <polyline points="{b_poly}" fill="none" stroke="#1f5ea8" stroke-width="1.8" stroke-linejoin="round"/>
  <circle cx="{last_x:.1f}" cy="{last_by:.1f}" r="3.5" fill="#1f5ea8" stroke="#ffffff" stroke-width="1.5"/>

  <rect x="{ml}" y="{bot_y0}" width="{plot_w}" height="{bot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{ml}" y1="{zero_y:.1f}" x2="{ml + plot_w}" y2="{zero_y:.1f}" stroke="#9ca3af" stroke-width="1"/>
  <text x="{ml - 6}" y="{bot_y0 + 10}" text-anchor="end" fill="#c23b2b" font-size="10">+{max_abs*100:.0f}pp</text>
  <text x="{ml - 6}" y="{zero_y + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">0</text>
  <text x="{ml - 6}" y="{bot_y0 + bot_h - 2}" text-anchor="end" fill="#1f5ea8" font-size="10">-{max_abs*100:.0f}pp</text>
  <text x="{ml + 6}" y="{bot_y0 + 13}" fill="#374151" font-size="11" font-weight="600">额价差 Spread（红=大票吸金/假红 · 蓝=中小票占优/大票失血）</text>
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
  <line x1="{x_mid:.1f}" y1="{mt}" x2="{x_mid:.1f}" y2="{mt + plot_h}" stroke="#b7791f" stroke-dasharray="3 3"/>
  <line x1="{ml}" y1="{y_mid:.1f}" x2="{ml + plot_w}" y2="{y_mid:.1f}" stroke="#9ca3af" stroke-dasharray="3 3"/>
  <text x="{ml + 4}" y="{mt - 7}" fill="#374151" font-size="11" font-weight="600">放量 × 广度四象限（近 {n} 日 · 红点为最新）</text>
  <text x="{ml + plot_w - 4}" y="{mt + 13}" text-anchor="end" fill="#1c7c54" font-size="9.5" font-weight="600">放量+高广度：真参与</text>
  <text x="{ml + plot_w - 4}" y="{mt + plot_h - 6}" text-anchor="end" fill="#c23b2b" font-size="9.5" font-weight="600">放量+窄广度：权重局部换手</text>
  <text x="{ml + 4}" y="{mt + 13}" fill="#4b5563" font-size="9.5">缩量+高广度</text>
  <text x="{ml + 4}" y="{mt + plot_h - 6}" fill="#4b5563" font-size="9.5">缩量+窄广度</text>
  <text x="{ml - 5}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="9.5">100%</text>
  <text x="{ml - 5}" y="{y_mid + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">50%</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">0%</text>
  <text x="{x_mid:.1f}" y="{height - 8}" text-anchor="middle" fill="#b7791f" font-size="9.5">量比 1.0x</text>
  {"".join(dots)}
</svg>"""


def render_if_basis_svg(df_if: pd.DataFrame, *, width: int = 760, height: int = 220) -> str:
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
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">'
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
    width: int = 760,
    height: int = 230,
) -> str:
    """绘制近 1 年 DR007 相对动态政策利率锚及临时正/逆回购走廊（-20bp/+50bp）内联 SVG。"""
    if df_l1.empty:
        return _empty_svg(width, height, "暂无 L1 DR007 与政策利率走廊数据，请运行 bruce calc --layer l1")
    sub = df_l1[df_l1["dr007"].notna()].tail(260).reset_index(drop=True)
    if len(sub) < 2:
        return _empty_svg(width, height, "DR007 样本不足 2 日，暂无法绘制利率走廊图")

    n = len(sub)
    ml, mr, mt, mb = 48, 18, 26, 28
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
        ticks += f'<text x="{x_at(pos):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">{str(dates_list[pos])[2:]}</text>'

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="DR007与政策利率走廊">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {band_poly}
  <polyline points="{" ".join(anc_pts)}" fill="none" stroke="#181a1f" stroke-width="1.6" stroke-linejoin="miter"/>
  <polyline points="{" ".join(dr_pts)}" fill="none" stroke="#1f5ea8" stroke-width="1.9" stroke-linejoin="round"/>
  {"".join(touch_dots)}
  <text x="{ml - 6}" y="{mt + 8}" text-anchor="end" fill="#6b7280" font-size="10">{y_max:.2f}%</text>
  <text x="{ml - 6}" y="{y_at(y_mid) + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="10">{y_mid:.2f}%</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="10">{y_min:.2f}%</text>
  <line x1="{ml + 4}" y1="{mt - 12}" x2="{ml + 18}" y2="{mt - 12}" stroke="#1f5ea8" stroke-width="2"/>
  <text x="{ml + 22}" y="{mt - 8}" fill="#374151" font-size="10.5">DR007</text>
  <line x1="{ml + 70}" y1="{mt - 12}" x2="{ml + 84}" y2="{mt - 12}" stroke="#181a1f" stroke-width="1.8"/>
  <text x="{ml + 88}" y="{mt - 8}" fill="#374151" font-size="10.5">政策利率锚（含2026-11-02切换隔夜1.25%）</text>
  <line x1="{ml + 325}" y1="{mt - 12}" x2="{ml + 339}" y2="{mt - 12}" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 343}" y="{mt - 8}" fill="#c23b2b" font-size="10">临时逆回购上限(+50bp)</text>
  <line x1="{ml + 478}" y1="{mt - 12}" x2="{ml + 492}" y2="{mt - 12}" stroke="#1c7c54" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 496}" y="{mt - 8}" fill="#1c7c54" font-size="10">临时正回购下限(-20bp)</text>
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
        ticks += f'<text x="{x_at(pos):.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="10">{str(dates_list[pos])[:7]}</text>'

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

        latest_rec: dict[str, Any] | None = None
        if not df_u.empty:
            last = df_u.iloc[-1]
            dt_val = pd.to_datetime(last["trade_date"]).date()
            if l3_as_of is None or dt_val > l3_as_of:
                l3_as_of = dt_val
            vr20 = None if pd.isna(last["vol_ratio_20d"]) else float(last["vol_ratio_20d"])
            br = None if pd.isna(last["breadth"]) else float(last["breadth"])
            latest_rec = {
                "trade_date": dt_val,
                "n_total": int(last["n_total"]),
                "n_up": int(last["n_up"]),
                "n_down": int(last["n_down"]),
                "n_flat": int(last["n_flat"]),
                "total_amount_yi": float(last["total_amount"]) / 1e8,
                "breadth_pct": f"{br * 100:.1f}%" if br is not None else "N/A",
                "spread_pp": (
                    f"{float(last['amount_price_spread']) * 100:+.2f} pp"
                    if pd.notna(last["amount_price_spread"])
                    else "N/A"
                ),
                "spread_positive": bool(pd.notna(last["amount_price_spread"]) and float(last["amount_price_spread"]) >= 0),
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
    l1_corridor_svg = _empty_svg(760, 230, "暂无 L1 环境层数据，请运行 bruce sync --scope l1 && bruce calc --layer l1")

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
            l1_data = {
                "as_of_date": str(l1_as_of),
                "overall_regime": str(last_l1["overall_regime"]),
                "hs300_pe": f"{float(last_l1['hs300_pe']):.2f}" if pd.notna(last_l1["hs300_pe"]) else "N/A",
                "hs300_pe_pct_5y": f"{float(last_l1['hs300_pe_pct_5y']) * 100:.1f}%" if pd.notna(last_l1["hs300_pe_pct_5y"]) else "N/A",
                "hs300_pe_pct_10y": f"{float(last_l1['hs300_pe_pct_10y']) * 100:.1f}%" if pd.notna(last_l1["hs300_pe_pct_10y"]) else "N/A",
                "cn_10y_cgb": f"{float(last_l1['cn_10y_cgb']):.2f}%" if pd.notna(last_l1["cn_10y_cgb"]) else "N/A",
                "cn_10y_trend_60d": trend_cn.get(str(last_l1["cn_10y_trend_60d"] or "na"), "N/A"),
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
                "rationale": str(last_l1["rationale"]),
            }
            l1_corridor_svg = render_l1_corridor_svg(df_l1, anchors)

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

    # 全 6 项禁打分体检表（严格复用 l2_checkup.py 唯一口径）
    has_l2_derived = (
        db.conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name='calc_l2_erp_daily'"
        ).fetchone()[0]
        > 0
    )
    erp_svg = _empty_svg(760, 235, "暂无股债利差 ERP 数据，请运行 bruce calc --layer l2")
    erp_latest: dict[str, Any] | None = None
    if has_l2_derived:
        sql_erp = "SELECT * FROM calc_l2_erp_daily"
        params_erp: list[Any] = []
        if report_date is not None:
            sql_erp += " WHERE as_of_date <= ?"
            params_erp.append(report_date)
        sql_erp += " ORDER BY as_of_date ASC"
        df_erp = db.conn.execute(sql_erp, params_erp).df()
        if not df_erp.empty:
            erp_svg = render_l2_erp_svg(df_erp)
            last_e = df_erp.iloc[-1]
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

    # 确定报告截点日期
    candidate_dates = [d for d in (report_date, l1_as_of, if_as_of, pcr_as_of, l3_as_of) if d is not None]
    eff_report_date = report_date or (max(candidate_dates) if candidate_dates else now_sh.date())

    # 渲染 Jinja2 模板
    templates_dir = Path(__file__).resolve().parent / "templates"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(templates_dir)),
        autoescape=jinja2.select_autoescape(["html", "xml"]),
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
        l1=l1_data,
        l1_corridor_svg=l1_corridor_svg,
        l3_panels=l3_panels,
        checkup_items=checkup_items,
        valid_count=valid_count,
        consensus_status=consensus_status,
        span_days=span_days,
        span_range_txt=span_range_txt,
        l2_counts={
            "high": snapshot.high_count,
            "neutral": snapshot.neutral_count,
            "low": snapshot.low_count,
            "na": snapshot.na_count,
        },
        erp_svg=erp_svg,
        erp_latest=erp_latest,
        audit_display=audit_display,
        audit_history=audit_history_rows,
        latest_if_rows=latest_if_rows,
        if_basis_svg=if_basis_svg,
        pcr_cards=pcr_cards,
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
    )
