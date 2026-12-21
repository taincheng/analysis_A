"""第二批存量数据可视化纯内联 SVG 图表库（零外部 CDN/JS 依赖）。

所有图表严守以下工程契约：
1. 零外部资源引用（纯 SVG 字符串，离线双击即渲染）；
2. 全站色彩语义统一：
   - 偏高/过热/偏紧/警示/流出下轨：珊瑚红 `#c23b2b`；
   - 中性/紧平衡/提醒/分红/交割：琥珀 `#a86b15` / `#d69e2e`；
   - 偏低/便宜/流入上轨/冷偏：深蓝 `#1f5ea8`；
   - 偏松/健康/正常：青绿 `#1c7c54`；
3. 对缺失、样本不足或全 NaN 场景严格 Fail-Closed 返回占位提示 SVG，绝不抛出除零或造假数据。
"""

from __future__ import annotations

from html import escape
from typing import Any

import pandas as pd


def empty_svg(width: int, height: int, message: str) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(message)}">'
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="#f7f6f2" stroke="#e4e2dc"/>'
        f'<text x="{width/2:.1f}" y="{height/2:.1f}" text-anchor="middle" dominant-baseline="middle" '
        f'fill="#7a7d85" font-size="13">{escape(message)}</text></svg>'
    )


def _fmt_date_short(d: Any) -> str:
    s = str(d)
    return s[5:10] if len(s) >= 10 else s


def _fmt_date_ym(d: Any) -> str:
    s = str(d)
    return s[2:10] if len(s) >= 10 else s


def _fmt_quarter_lbl(d: Any) -> str:
    dt = pd.to_datetime(d).date()
    q = (dt.month - 1) // 3 + 1
    return f"{str(dt.year)[2:]}Q{q}"


# ----------------------------------------------------------------------
# 1. L1 环境层：近 1 年综合水位色带（Regime Ribbon）
# ----------------------------------------------------------------------


def render_l1_regime_ribbon_svg(df_l1: pd.DataFrame, *, width: int = 760, height: int = 64) -> str:
    """绘制近 1 年 L1 综合水位（偏松/紧平衡/偏紧）色带时间轴。"""
    if df_l1.empty or "overall_regime" not in df_l1.columns:
        return empty_svg(width, height, "暂无 L1 环境水位历史序列")

    sub = df_l1.dropna(subset=["as_of_date", "overall_regime"]).tail(260).reset_index(drop=True)
    if sub.empty:
        return empty_svg(width, height, "暂无 L1 环境水位历史序列")

    n = len(sub)
    ml, mr, mt = 48, 18, 22
    bar_h = 20
    plot_w = width - ml - mr

    color_map = {
        "偏松": "#1c7c54",
        "紧平衡": "#d69e2e",
        "偏紧": "#c23b2b",
        "数据不足": "#cbd5e1",
    }

    # 合并连续同状态段以减少 SVG 节点并生成精准区间 tooltip
    segments: list[tuple[int, int, str, str, str]] = []
    start_i = 0
    cur_reg = str(sub.loc[0, "overall_regime"])
    for i in range(1, n):
        reg = str(sub.loc[i, "overall_regime"])
        if reg != cur_reg:
            d0 = str(pd.to_datetime(sub.loc[start_i, "as_of_date"]).date())
            d1 = str(pd.to_datetime(sub.loc[i - 1, "as_of_date"]).date())
            segments.append((start_i, i, cur_reg, d0, d1))
            start_i = i
            cur_reg = reg
    d0 = str(pd.to_datetime(sub.loc[start_i, "as_of_date"]).date())
    d1 = str(pd.to_datetime(sub.loc[n - 1, "as_of_date"]).date())
    segments.append((start_i, n, cur_reg, d0, d1))

    rects: list[str] = []
    for s_i, e_i, reg, d_start, d_end in segments:
        x0 = ml + (s_i / n) * plot_w
        w = max(1.2, ((e_i - s_i) / n) * plot_w)
        col = color_map.get(reg, "#9ca3af")
        cnt_d = e_i - s_i
        rects.append(
            f'<rect x="{x0:.1f}" y="{mt}" width="{w:.1f}" height="{bar_h}" fill="{col}" opacity="0.86">'
            f"<title>{escape(d_start)} ~ {escape(d_end)} | L1 水位：{escape(reg)}（连续 {cnt_d} 个观测日）</title></rect>"
        )

    last_seg = segments[-1]
    streak_days = last_seg[1] - last_seg[0]
    ticks_idx = sorted({0, n // 3, (2 * n) // 3, n - 1}) if n > 1 else [0]
    ticks_parts: list[str] = []
    for idx in ticks_idx:
        tx = ml + (idx / max(n - 1, 1)) * plot_w
        anchor = "start" if idx == 0 else ("end" if idx == n - 1 else "middle")
        ticks_parts.append(
            f'<text x="{tx:.1f}" y="{height - 5}" text-anchor="{anchor}" '
            f'fill="#6b7280" font-size="9.5">{_fmt_date_ym(pd.to_datetime(sub.loc[idx, "as_of_date"]).date())}</text>'
        )
    ticks = "".join(ticks_parts)

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="L1近1年综合水位色带">
  <text x="{ml}" y="14" fill="#374151" font-size="11" font-weight="600">近 1 年 L1 综合水位演化色带（最新「{escape(last_seg[2])}」已持续 {streak_days} 观测日）</text>
  <rect x="{width - mr - 196}" y="5" width="9" height="9" rx="2" fill="#1c7c54" opacity="0.86"/><text x="{width - mr - 183}" y="13" fill="#4b5563" font-size="9.5">偏松</text>
  <rect x="{width - mr - 148}" y="5" width="9" height="9" rx="2" fill="#d69e2e" opacity="0.86"/><text x="{width - mr - 135}" y="13" fill="#4b5563" font-size="9.5">紧平衡</text>
  <rect x="{width - mr - 90}" y="5" width="9" height="9" rx="2" fill="#c23b2b" opacity="0.86"/><text x="{width - mr - 77}" y="13" fill="#4b5563" font-size="9.5">偏紧</text>
  <rect x="{width - mr - 46}" y="5" width="9" height="9" rx="2" fill="#cbd5e1"/><text x="{width - mr - 33}" y="13" fill="#4b5563" font-size="9.5">不足</text>
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{bar_h}" rx="3" fill="#f1f2f4" stroke="#e3e0d7"/>
  {"".join(rects)}
  {ticks}
</svg>"""


# ----------------------------------------------------------------------
# 2. L1 环境层：中美 10Y 利差 vs USDCNH 双轴图（2025-04+ 汇率范式直观化）
# ----------------------------------------------------------------------


def render_l1_fx_spread_svg(df_l1: pd.DataFrame, *, width: int = 560, height: int = 240) -> str:
    """绘制近 1 年中美 10Y 利差（左轴 bp）vs USDCNH（右轴）双轴图，标注范式切换阴影与 HIBOR 异动点。"""
    if df_l1.empty:
        return empty_svg(width, height, "暂无 L1 汇率与中美利差历史序列")

    sub = df_l1.dropna(subset=["cn_us_10y_spread_bp", "usdcnh"]).tail(260).reset_index(drop=True)
    if len(sub) < 2:
        return empty_svg(width, height, "中美利差与汇率样本不足 2 日")

    n = len(sub)
    ml, mr, mt, mb = 50, 46, 38, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    sp_vals = [float(v) for v in sub["cn_us_10y_spread_bp"]]
    fx_vals = [float(v) for v in sub["usdcnh"]]
    sp_min, sp_max = min(sp_vals) - 20.0, max(sp_vals) + 20.0
    if sp_max - sp_min < 60.0:
        mid = (sp_min + sp_max) / 2.0
        sp_min, sp_max = mid - 30.0, mid + 30.0
    fx_min, fx_max = min(fx_vals) - 0.06, max(fx_vals) + 0.06
    if fx_max - fx_min < 0.20:
        mid = (fx_min + fx_max) / 2.0
        fx_min, fx_max = mid - 0.10, mid + 0.10

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_sp(v: float) -> float:
        return mt + plot_h * (1.0 - (v - sp_min) / max(sp_max - sp_min, 1e-6))

    def y_fx(v: float) -> float:
        return mt + plot_h * (1.0 - (v - fx_min) / max(fx_max - fx_min, 1e-6))

    # 范式切换阴影区间（合并连续段）
    shift_bands: list[str] = []
    step_w = plot_w / max(n - 1, 1)
    in_seg = False
    seg_s = 0
    for i, row in sub.iterrows():
        flag = bool(row["fx_regime_shift_flag"]) if pd.notna(row.get("fx_regime_shift_flag")) else False
        if flag and not in_seg:
            in_seg = True
            seg_s = i
        elif not flag and in_seg:
            bx = max(ml, x_at(seg_s) - step_w / 2.0)
            bw = min(ml + plot_w - bx, x_at(i - 1) - bx + step_w / 2.0)
            shift_bands.append(f'<rect x="{bx:.1f}" y="{mt}" width="{max(1.5, bw):.1f}" height="{plot_h}" fill="#1f5ea8" opacity="0.08"/>')
            in_seg = False
    if in_seg:
        bx = max(ml, x_at(seg_s) - step_w / 2.0)
        bw = ml + plot_w - bx
        shift_bands.append(f'<rect x="{bx:.1f}" y="{mt}" width="{max(1.5, bw):.1f}" height="{plot_h}" fill="#1f5ea8" opacity="0.08"/>')

    sp_pts = " ".join(f"{x_at(i):.1f},{y_sp(v):.1f}" for i, v in enumerate(sp_vals))
    fx_pts = " ".join(f"{x_at(i):.1f},{y_fx(v):.1f}" for i, v in enumerate(fx_vals))

    # 标记 CNH HIBOR 1W 异动飙高点（>= 3.5%）
    hibor_dots: list[str] = []
    if "cnh_hibor_1w" in sub.columns:
        for i, row in sub.iterrows():
            hv = row["cnh_hibor_1w"]
            if pd.notna(hv) and float(hv) >= 3.5:
                dt_s = str(pd.to_datetime(row["as_of_date"]).date())
                hibor_dots.append(
                    f'<circle cx="{x_at(i):.1f}" cy="{y_fx(fx_vals[i]):.1f}" r="3.4" fill="#a86b15" stroke="#fff" stroke-width="1">'
                    f"<title>{dt_s} | HIBOR 1W={float(hv):.2f}% 偏紧 | USDCNH={fx_vals[i]:.4f} | 利差={sp_vals[i]:+.0f}bp</title></circle>"
                )

    ticks_idx = sorted({0, n // 3, (2 * n) // 3, n - 1})
    ticks = "".join(
        f'<text x="{x_at(idx):.1f}" y="{height - 8}" text-anchor="{"start" if idx == 0 else "end" if idx == n - 1 else "middle"}" fill="#6b7280" font-size="9.5">'
        f'{_fmt_date_ym(pd.to_datetime(sub.loc[idx, "as_of_date"]).date())}</text>'
        for idx in ticks_idx
    )

    sp_mid = (sp_min + sp_max) / 2.0
    fx_mid = (fx_min + fx_max) / 2.0
    last_sp, last_fx = sp_vals[-1], fx_vals[-1]

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="中美10Y利差与USDCNH汇率双轴走势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {"".join(shift_bands)}
  <line x1="{ml}" y1="{y_sp(sp_mid):.1f}" x2="{ml + plot_w}" y2="{y_sp(sp_mid):.1f}" stroke="#e5e3dc" stroke-dasharray="2 3"/>
  <polyline points="{sp_pts}" fill="none" stroke="#1f5ea8" stroke-width="1.9" stroke-linejoin="round"/>
  <polyline points="{fx_pts}" fill="none" stroke="#c23b2b" stroke-width="1.9" stroke-linejoin="round"/>
  {"".join(hibor_dots)}
  <circle cx="{x_at(n - 1):.1f}" cy="{y_sp(last_sp):.1f}" r="3.4" fill="#1f5ea8" stroke="#fff" stroke-width="1.2">
    <title>最新中美利差 {last_sp:+.0f}bp</title>
  </circle>
  <circle cx="{x_at(n - 1):.1f}" cy="{y_fx(last_fx):.1f}" r="3.4" fill="#c23b2b" stroke="#fff" stroke-width="1.2">
    <title>最新 USDCNH {last_fx:.4f}</title>
  </circle>
  <text x="{ml - 5}" y="{mt + 9}" text-anchor="end" fill="#1f5ea8" font-size="9.5">{sp_max:+.0f}bp</text>
  <text x="{ml - 5}" y="{y_sp(sp_mid) + 3:.1f}" text-anchor="end" fill="#1f5ea8" font-size="9.5">{sp_mid:+.0f}bp</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#1f5ea8" font-size="9.5">{sp_min:+.0f}bp</text>
  <text x="{ml + plot_w + 5}" y="{mt + 9}" text-anchor="start" fill="#c23b2b" font-size="9.5">{fx_max:.2f}</text>
  <text x="{ml + plot_w + 5}" y="{y_fx(fx_mid) + 3:.1f}" text-anchor="start" fill="#c23b2b" font-size="9.5">{fx_mid:.2f}</text>
  <text x="{ml + plot_w + 5}" y="{mt + plot_h}" text-anchor="start" fill="#c23b2b" font-size="9.5">{fx_min:.2f}</text>
  <line x1="{ml + 2}" y1="11" x2="{ml + 16}" y2="11" stroke="#1f5ea8" stroke-width="2"/>
  <text x="{ml + 20}" y="14" fill="#1f5ea8" font-size="10">中美10Y利差(左轴 bp)</text>
  <line x1="{ml + 148}" y1="11" x2="{ml + 162}" y2="11" stroke="#c23b2b" stroke-width="2"/>
  <text x="{ml + 166}" y="14" fill="#c23b2b" font-size="10">USDCNH(右轴·向下=人民币升值)</text>
  <rect x="{ml + 2}" y="21" width="10" height="8" rx="1.5" fill="#1f5ea8" opacity="0.22"/>
  <text x="{ml + 16}" y="28" fill="#1f5ea8" font-size="9.5">浅蓝阴影=2025-04+顺差结汇范式切换</text>
  <text x="{ml + plot_w}" y="28" text-anchor="end" fill="#a86b15" font-size="9.5">橙点=HIBOR≥3.5%</text>
  {ticks}
</svg>"""


# ----------------------------------------------------------------------
# 3. L2 锚一：全市场估值劈叉对比标尺（大盘 vs 全A等权 vs 中位 vs 巴菲特指标）
# ----------------------------------------------------------------------


def render_l2_valuation_dispersion_svg(
    items: list[dict[str, Any]],
    *,
    width: int = 760,
    height: int = 192,
) -> str:
    """绘制大中小盘估值分位同轴对比标尺（0%–100%，含 30%/70% 阈值带与 5Y/10Y 双点）。"""
    valid = [it for it in items if it.get("pct_10y") is not None or it.get("pct_5y") is not None]
    if not valid:
        return empty_svg(width, height, "暂无估值分位对比数据")

    ml, mr, mt, mb = 148, 138, 28, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb
    row_h = plot_h / max(len(items), 1)

    def x_pct(p: float) -> float:
        clamped = max(0.0, min(1.0, float(p)))
        return ml + clamped * plot_w

    rows_svg: list[str] = []
    for idx, it in enumerate(items):
        cy = mt + (idx + 0.5) * row_h
        lbl = escape(str(it["label"]))
        val_txt = escape(str(it["value_text"]))
        p10 = it.get("pct_10y")
        p5 = it.get("pct_5y")

        # 轨道底条
        rows_svg.append(
            f'<text x="{ml - 10}" y="{cy + 4:.1f}" text-anchor="end" fill="#181a1f" font-size="11.5" font-weight="600">{lbl}</text>'
            f'<line x1="{ml}" y1="{cy:.1f}" x2="{ml + plot_w}" y2="{cy:.1f}" stroke="#e3e0d7" stroke-width="5" stroke-linecap="round"/>'
        )
        # 5Y 与 10Y 之间连线（直观暴露窗口分歧）
        if p10 is not None and p5 is not None:
            x10, x5 = x_pct(p10), x_pct(p5)
            rows_svg.append(
                f'<line x1="{min(x10, x5):.1f}" y1="{cy:.1f}" x2="{max(x10, x5):.1f}" y2="{cy:.1f}" '
                f'stroke="#a86b15" stroke-width="3" opacity="0.75"/>'
            )

        if p10 is not None:
            x10 = x_pct(p10)
            col10 = "#c23b2b" if p10 >= 0.70 else ("#1f5ea8" if p10 <= 0.30 else "#181a1f")
            rows_svg.append(
                f'<line x1="{ml}" y1="{cy:.1f}" x2="{x10:.1f}" y2="{cy:.1f}" stroke="{col10}" stroke-width="5" stroke-linecap="round" opacity="0.32"/>'
                f'<circle cx="{x10:.1f}" cy="{cy:.1f}" r="5.5" fill="{col10}" stroke="#fff" stroke-width="1.5">'
                f"<title>{lbl} | 当前 {val_txt} | 10Y分位 {p10*100:.1f}%</title></circle>"
            )
        if p5 is not None:
            x5 = x_pct(p5)
            rows_svg.append(
                f'<polygon points="{x5:.1f},{cy-5.2:.1f} {x5+5.2:.1f},{cy:.1f} {x5:.1f},{cy+5.2:.1f} {x5-5.2:.1f},{cy:.1f}" '
                f'fill="#ffffff" stroke="#a86b15" stroke-width="1.8">'
                f"<title>{lbl} | 当前 {val_txt} | 5Y分位 {p5*100:.1f}%</title></polygon>"
            )

        p10_s = f"{p10*100:.0f}%" if p10 is not None else "N/A"
        p5_s = f"{p5*100:.0f}%" if p5 is not None else "N/A"
        rows_svg.append(
            f'<text x="{ml + plot_w + 10}" y="{cy - 1:.1f}" fill="#181a1f" font-size="11" font-weight="700" class="num">{val_txt}</text>'
            f'<text x="{ml + plot_w + 10}" y="{cy + 12:.1f}" fill="#6b7280" font-size="9.5" class="num">10Y {p10_s} · 5Y {p5_s}</text>'
        )

    x30 = x_pct(0.30)
    x50 = x_pct(0.50)
    x70 = x_pct(0.70)
    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="全市场大中小盘估值分位劈叉对比">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <rect x="{ml}" y="{mt}" width="{x30 - ml:.1f}" height="{plot_h}" fill="#1f5ea8" opacity="0.06"/>
  <rect x="{x70:.1f}" y="{mt}" width="{ml + plot_w - x70:.1f}" height="{plot_h}" fill="#c23b2b" opacity="0.06"/>
  <line x1="{x30:.1f}" y1="{mt}" x2="{x30:.1f}" y2="{mt + plot_h}" stroke="#1f5ea8" stroke-dasharray="3 3"/>
  <line x1="{x50:.1f}" y1="{mt}" x2="{x50:.1f}" y2="{mt + plot_h}" stroke="#d1cfc7" stroke-dasharray="2 3"/>
  <line x1="{x70:.1f}" y1="{mt}" x2="{x70:.1f}" y2="{mt + plot_h}" stroke="#c23b2b" stroke-dasharray="3 3"/>
  <circle cx="{ml + 6}" cy="13" r="4" fill="#181a1f"/><text x="{ml + 14}" y="16" fill="#374151" font-size="10">实心圆=10Y分位</text>
  <polygon points="{ml + 108},9 {ml + 112},13 {ml + 108},17 {ml + 104},13" fill="#fff" stroke="#a86b15" stroke-width="1.6"/>
  <text x="{ml + 117}" y="16" fill="#a86b15" font-size="10">菱形=5Y分位</text>
  <text x="{ml + plot_w}" y="16" text-anchor="end" fill="#6b7280" font-size="10">蓝区≤30%(偏低) · 红区≥70%(偏高)</text>
  {"".join(rows_svg)}
  <text x="{ml}" y="{height - 8}" fill="#6b7280" font-size="9.5">0%</text>
  <text x="{x30:.1f}" y="{height - 8}" text-anchor="middle" fill="#1f5ea8" font-size="9.5">30%</text>
  <text x="{x50:.1f}" y="{height - 8}" text-anchor="middle" fill="#6b7280" font-size="9.5">50%</text>
  <text x="{x70:.1f}" y="{height - 8}" text-anchor="middle" fill="#c23b2b" font-size="9.5">70%</text>
  <text x="{ml + plot_w}" y="{height - 8}" text-anchor="end" fill="#6b7280" font-size="9.5">100%</text>
</svg>"""


# ----------------------------------------------------------------------
# 4. L2 锚二：ERP 盈利 vs 利率双因子贡献拆解图
# ----------------------------------------------------------------------


def render_l2_erp_drivers_svg(df_erp: pd.DataFrame, *, width: int = 760, height: int = 165) -> str:
    """绘制 ERP 偏离均值双因子拆解（左：历史盈利 vs 利率贡献轨迹；右：最新截点双因子柱对比）。"""
    if df_erp.empty or "ey_contribution_pp" not in df_erp.columns:
        return empty_svg(width, height, "暂无 ERP 双因子拆解历史")

    sub = df_erp.dropna(subset=["ey_contribution_pp", "bond_contribution_pp"]).reset_index(drop=True)
    if len(sub) < 2:
        return empty_svg(width, height, "ERP 双因子有效点数不足")

    n = len(sub)
    ml, mt, mb = 48, 26, 26
    left_w = 475
    right_x0 = ml + left_w + 34
    right_w = width - right_x0 - 16
    plot_h = height - mt - mb

    ey_vals = [float(v) for v in sub["ey_contribution_pp"]]
    bd_vals = [float(v) for v in sub["bond_contribution_pp"]]
    tot_vals = [a + b for a, b in zip(ey_vals, bd_vals)]
    all_v = ey_vals + bd_vals + tot_vals + [0.0]
    y_min = min(all_v) - 0.35
    y_max = max(all_v) + 0.35

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * left_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (v - y_min) / max(y_max - y_min, 1e-6))

    y0 = y_at(0.0)
    ey_pts = " ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(ey_vals))
    bd_pts = " ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(bd_vals))

    # 右侧最新截点三柱对比（盈利贡献 / 利率贡献 / 合计偏离）
    last_ey = ey_vals[-1]
    last_bd = bd_vals[-1]
    last_tot = last_ey + last_bd
    max_bar = max(1.0, abs(last_ey), abs(last_bd), abs(last_tot)) * 1.25

    def y_bar(v: float) -> float:
        return mt + plot_h / 2.0 - (v / max_bar) * (plot_h / 2.0 - 8)

    bar_zero = y_bar(0.0)
    bar_specs = [
        ("盈利(分子)", last_ey, "#1c7c54"),
        ("利率(分母)", last_bd, "#a86b15"),
        ("总偏离", last_tot, "#181a1f"),
    ]
    bars_svg: list[str] = []
    bw = 36
    gap_b = (right_w - bw * 3) / 4.0
    for idx, (lbl, val, col) in enumerate(bar_specs):
        bx = right_x0 + gap_b + idx * (bw + gap_b)
        yv = y_bar(val)
        ty = min(bar_zero, yv)
        bh = max(2.0, abs(yv - bar_zero))
        val_y = ty - 4 if val >= 0 else ty + bh + 10
        bars_svg.append(
            f'<rect x="{bx:.1f}" y="{ty:.1f}" width="{bw}" height="{bh:.1f}" rx="3" fill="{col}" opacity="0.86">'
            f"<title>{lbl}: {val:+.2f}pp</title></rect>"
            f'<text x="{bx + bw/2:.1f}" y="{val_y:.1f}" text-anchor="middle" fill="{col}" font-size="9.5" font-weight="700">{val:+.2f}</text>'
            f'<text x="{bx + bw/2:.1f}" y="{height - 8}" text-anchor="middle" fill="#4b5563" font-size="9.5">{lbl}</text>'
        )

    denom_share = (abs(last_bd) / (abs(last_ey) + abs(last_bd)) * 100.0) if (abs(last_ey) + abs(last_bd)) > 1e-6 else 0.0
    dates_list = [pd.to_datetime(d).date() for d in sub["as_of_date"]]
    ticks_idx = sorted({0, n // 2, n - 1})
    ticks = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="{"start" if i == 0 else "end" if i == n - 1 else "middle"}" fill="#6b7280" font-size="9.5">{str(dates_list[i])[:7]}</text>'
        for i in ticks_idx
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="ERP盈利与利率双因子贡献拆解">
  <rect x="{ml}" y="{mt}" width="{left_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{ml}" y1="{y0:.1f}" x2="{ml + left_w}" y2="{y0:.1f}" stroke="#9ca3af" stroke-dasharray="3 3"/>
  <polyline points="{ey_pts}" fill="none" stroke="#1c7c54" stroke-width="1.8" stroke-linejoin="round"/>
  <polyline points="{bd_pts}" fill="none" stroke="#a86b15" stroke-width="1.9" stroke-linejoin="round"/>
  <text x="{ml - 6}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_max:+.1f}pp</text>
  <text x="{ml - 6}" y="{y0 + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">0</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_min:+.1f}pp</text>
  <line x1="{ml + 4}" y1="{mt - 11}" x2="{ml + 18}" y2="{mt - 11}" stroke="#1c7c54" stroke-width="2"/>
  <text x="{ml + 22}" y="{mt - 8}" fill="#1c7c54" font-size="10">分子：盈利收益率贡献(EY−均值)</text>
  <line x1="{ml + 195}" y1="{mt - 11}" x2="{ml + 209}" y2="{mt - 11}" stroke="#a86b15" stroke-width="2"/>
  <text x="{ml + 213}" y="{mt - 8}" fill="#a86b15" font-size="10">分母：国债利率贡献(−Δ10Y)</text>
  {ticks}

  <rect x="{right_x0}" y="{mt}" width="{right_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{right_x0}" y1="{bar_zero:.1f}" x2="{right_x0 + right_w}" y2="{bar_zero:.1f}" stroke="#9ca3af"/>
  <text x="{right_x0 + right_w/2:.1f}" y="{mt - 8}" text-anchor="middle" fill="#374151" font-size="10" font-weight="600">最新拆解(利率权重 {denom_share:.0f}%)</text>
  {"".join(bars_svg)}
</svg>"""


# ----------------------------------------------------------------------
# 5. L2 锚三：国家队近 12–16 季同标的交集持股变化趋势
# ----------------------------------------------------------------------


def render_l2_national_team_svg(df_nt: pd.DataFrame, *, width: int = 760, height: int = 195) -> str:
    """绘制中央汇金+中证金融同标的交集股数环比柱图 + 4季累计变动折线（严禁按市值或家数）。"""
    if df_nt.empty or "common_shares_qoq_pct" not in df_nt.columns:
        return empty_svg(width, height, "暂无国家队季报持仓趋势数据")

    sub = df_nt.dropna(subset=["report_period"]).tail(16).reset_index(drop=True)
    vals = pd.concat([sub["common_shares_qoq_pct"].dropna(), sub["common_shares_4q_pct"].dropna()])
    if vals.empty:
        return empty_svg(width, height, "国家队季报环比历史不足 2 季")

    n = len(sub)
    ml, mr, mt, mb = 50, 18, 28, 30
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    max_abs = max(1.5, float(vals.abs().max()) * 1.25)

    def x_at(i: int) -> float:
        return ml + ((i + 0.5) / max(n, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h / 2.0 - (float(v) / max_abs) * (plot_h / 2.0)

    y0 = y_at(0.0)
    y_pos1 = y_at(1.0)
    y_neg1 = y_at(-1.0)
    bw = max(10.0, min(28.0, (plot_w / max(n, 1)) * 0.52))

    bars: list[str] = []
    line4q_pts: list[str] = []
    ticks: list[str] = []

    for i, row in sub.iterrows():
        cx = x_at(i)
        q_lbl = _fmt_quarter_lbl(row["report_period"])
        rp_s = str(pd.to_datetime(row["report_period"]).date())
        qoq = row["common_shares_qoq_pct"]
        y4 = row["common_shares_4q_pct"]
        cov_warn = bool(row.get("coverage_drop_warning", False))
        tot_yi = float(row["total_shares"]) / 1e8 if pd.notna(row.get("total_shares")) else 0.0

        if pd.notna(qoq):
            qv = float(qoq)
            yv = y_at(qv)
            ty = min(y0, yv)
            bh = max(1.5, abs(yv - y0))
            # 增持托底=偏低(蓝)，减持退出=偏高(红)
            col = "#1f5ea8" if qv >= 0 else "#c23b2b"
            warn_note = " | ⚠前十大覆盖骤降已交集校正" if cov_warn else ""
            bars.append(
                f'<rect x="{cx - bw/2:.1f}" y="{ty:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="2" fill="{col}" opacity="0.82">'
                f"<title>{rp_s} ({q_lbl}) | 交集环比 {qv:+.2f}% | 合计 {tot_yi:.1f}亿股{warn_note}</title></rect>"
            )
            if cov_warn:
                bars.append(
                    f'<text x="{cx:.1f}" y="{mt + 12}" text-anchor="middle" fill="#a86b15" font-size="11" font-weight="700">⚠<title>{q_lbl} 披露家数骤降，已用同标的交集校正</title></text>'
                )

        if pd.notna(y4):
            line4q_pts.append(f"{cx:.1f},{y_at(float(y4)):.1f}")
            bars.append(
                f'<circle cx="{cx:.1f}" cy="{y_at(float(y4)):.1f}" r="3.0" fill="#181a1f" stroke="#fff" stroke-width="1">'
                f"<title>{rp_s} ({q_lbl}) | 同标的 4 季滚动变动 {float(y4):+.2f}%</title></circle>"
            )

        if n <= 10 or i % 2 == 0 or i == n - 1:
            ticks.append(
                f'<text x="{cx:.1f}" y="{height - 9}" text-anchor="middle" fill="#6b7280" font-size="9.5">{q_lbl}</text>'
            )

    line_svg = (
        f'<polyline points="{" ".join(line4q_pts)}" fill="none" stroke="#181a1f" stroke-width="1.8" stroke-linejoin="round"/>'
        if len(line4q_pts) >= 2
        else ""
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="国家队季报同标的持股趋势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{ml}" y1="{y_pos1:.1f}" x2="{ml + plot_w}" y2="{y_pos1:.1f}" stroke="#1f5ea8" stroke-dasharray="3 3" opacity="0.6"/>
  <line x1="{ml}" y1="{y0:.1f}" x2="{ml + plot_w}" y2="{y0:.1f}" stroke="#9ca3af"/>
  <line x1="{ml}" y1="{y_neg1:.1f}" x2="{ml + plot_w}" y2="{y_neg1:.1f}" stroke="#c23b2b" stroke-dasharray="3 3" opacity="0.6"/>
  {"".join(bars)}
  {line_svg}
  <text x="{ml - 6}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="9.5">+{max_abs:.1f}%</text>
  <text x="{ml - 6}" y="{y0 + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">0%</text>
  <text x="{ml - 6}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">-{max_abs:.1f}%</text>
  <rect x="{ml + 4}" y="{mt - 15}" width="10" height="9" rx="2" fill="#1f5ea8" opacity="0.82"/>
  <text x="{ml + 18}" y="{mt - 7}" fill="#374151" font-size="10">同标的环比(蓝增/红减 · 虚线±1%)</text>
  <line x1="{ml + 215}" y1="{mt - 11}" x2="{ml + 230}" y2="{mt - 11}" stroke="#181a1f" stroke-width="2"/>
  <text x="{ml + 234}" y="{mt - 7}" fill="#181a1f" font-size="10">4季滚动变动折线</text>
  <text x="{ml + plot_w}" y="{mt - 7}" text-anchor="end" fill="#a86b15" font-size="9.5">⚠=覆盖骤降已交集校验 · 严禁按市值</text>
  {"".join(ticks)}
</svg>"""


# ----------------------------------------------------------------------
# 6. L2 验证二：19 只宽基 ETF 清洗份额速率轨道 + 7 大家族资金流向拆解
# ----------------------------------------------------------------------


def render_l2_etf_flow_svg(
    df_etf: pd.DataFrame,
    *,
    smooth_window: int = 5,
    band_sigma: float = 2.0,
    cal_version: str = "calibrated_v1",
    width: int = 560,
    height: int = 242,
) -> str:
    """绘制近 180 日 19 只宽基 ETF 清洗份额平滑速率及 ±2σ 轨道，标注清洗拦截异常日。"""
    if df_etf.empty:
        return empty_svg(width, height, "暂无 19 只宽基 ETF 清洗份额速率数据")

    val_col = "rate_20d_smooth" if df_etf["rate_20d_smooth"].notna().any() else "rate_5d_smooth"
    sub = df_etf.dropna(subset=[val_col]).tail(180).reset_index(drop=True)
    if len(sub) < 2:
        return empty_svg(width, height, "宽基 ETF 份额速率有效样本不足")

    n = len(sub)
    ml, mr, mt, mb = 48, 14, 38, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    all_nums: list[float] = [float(v) for v in sub[val_col].dropna()]
    for c in ("upper_band", "lower_band", "rate_mean"):
        if c in sub.columns:
            all_nums.extend(float(v) for v in sub[c].dropna())
    all_nums.append(0.0)
    y_min = min(all_nums) - 0.02
    y_max = max(all_nums) + 0.02

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (float(v) - y_min) / max(y_max - y_min, 1e-6))

    rate_pts: list[str] = []
    up_pts: list[str] = []
    lo_pts: list[str] = []
    mean_pts: list[str] = []
    anom_marks: list[str] = []

    for i, row in sub.iterrows():
        xi = x_at(i)
        rv = float(row[val_col])
        rate_pts.append(f"{xi:.1f},{y_at(rv):.1f}")
        if pd.notna(row.get("upper_band")) and pd.notna(row.get("lower_band")):
            up_pts.append(f"{xi:.1f},{y_at(float(row['upper_band'])):.1f}")
            lo_pts.append(f"{xi:.1f},{y_at(float(row['lower_band'])):.1f}")
        if pd.notna(row.get("rate_mean")):
            mean_pts.append(f"{xi:.1f},{y_at(float(row['rate_mean'])):.1f}")
        anom = int(row["anomaly_count"]) if pd.notna(row.get("anomaly_count")) else 0
        if anom > 0:
            dt_s = str(pd.to_datetime(row["trade_date"]).date())
            yc = y_at(rv)
            anom_marks.append(
                f'<polygon points="{xi:.1f},{yc-6:.1f} {xi-4:.1f},{yc+2:.1f} {xi+4:.1f},{yc+2:.1f}" fill="#a86b15" stroke="#fff" stroke-width="0.8">'
                f"<title>{dt_s} | 已清洗/隔离 {anom} 只拆分或跳变异常 | 速率 {rv*100:+.2f}%</title></polygon>"
            )

    band_svg = ""
    if len(up_pts) >= 2:
        poly_coords = " ".join(up_pts + list(reversed(lo_pts)))
        band_svg = (
            f'<polygon points="{poly_coords}" fill="#a86b15" opacity="0.07"/>'
            f'<polyline points="{" ".join(up_pts)}" fill="none" stroke="#1f5ea8" stroke-width="1.3" stroke-dasharray="4 3"/>'
            f'<polyline points="{" ".join(lo_pts)}" fill="none" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>'
            f'<polyline points="{" ".join(mean_pts)}" fill="none" stroke="#9ca3af" stroke-width="1.1" stroke-dasharray="2 3"/>'
        )

    y0 = y_at(0.0)
    last_v = float(sub[val_col].iloc[-1])
    last_dt = str(pd.to_datetime(sub["trade_date"].iloc[-1]).date())
    ticks_idx = sorted({0, n // 3, (2 * n) // 3, n - 1})
    ticks = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 8}" text-anchor="{"start" if i == 0 else "end" if i == n - 1 else "middle"}" fill="#6b7280" font-size="9.5">'
        f'{_fmt_date_ym(pd.to_datetime(sub.loc[i, "trade_date"]).date())}</text>'
        for i in ticks_idx
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="19只宽基ETF清洗份额变化速率与轨道">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  {band_svg}
  <line x1="{ml}" y1="{y0:.1f}" x2="{ml + plot_w}" y2="{y0:.1f}" stroke="#cbd5e1" stroke-width="1"/>
  <polyline points="{" ".join(rate_pts)}" fill="none" stroke="#181a1f" stroke-width="1.9" stroke-linejoin="round"/>
  {"".join(anom_marks)}
  <circle cx="{x_at(n - 1):.1f}" cy="{y_at(last_v):.1f}" r="3.8" fill="#1f5ea8" stroke="#fff" stroke-width="1.4">
    <title>最新 {last_dt} | {smooth_window}D速率 {last_v*100:+.2f}%</title>
  </circle>
  <text x="{ml - 5}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_max*100:+.1f}%</text>
  <text x="{ml - 5}" y="{y0 + 3:.1f}" text-anchor="end" fill="#6b7280" font-size="9.5">0.0%</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_min*100:+.1f}%</text>
  <line x1="{ml + 2}" y1="11" x2="{ml + 16}" y2="11" stroke="#181a1f" stroke-width="2"/>
  <text x="{ml + 20}" y="14" fill="#374151" font-size="10" font-weight="600">{smooth_window}D平滑速率 ({escape(cal_version)})</text>
  <text x="{ml + plot_w}" y="14" text-anchor="end" fill="#a86b15" font-size="9.5">▲=异常清洗拦截日</text>
  <line x1="{ml + 2}" y1="26" x2="{ml + 16}" y2="26" stroke="#1f5ea8" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 20}" y="29" fill="#1f5ea8" font-size="9.5">+{band_sigma:g}σ上轨(流入→接近低位)</text>
  <line x1="{ml + 178}" y1="26" x2="{ml + 192}" y2="26" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 3"/>
  <text x="{ml + 196}" y="29" fill="#c23b2b" font-size="9.5">-{band_sigma:g}σ下轨(撤离→接近高位)</text>
  {ticks}
</svg>"""


def render_etf_family_bars_svg(
    family_rows: list[dict[str, Any]],
    *,
    width: int = 560,
    height: int = 242,
) -> str:
    """绘制 7 大宽基家族近 5D 与 20D 清洗份额变动率横向对比条（风格资金流向透视）。"""
    if not family_rows:
        return empty_svg(width, height, "暂无 7 大宽基家族份额流向拆解数据")

    ml, mr, mt, mb = 84, 148, 32, 24
    plot_w = width - ml - mr
    plot_h = height - mt - mb
    row_h = plot_h / max(len(family_rows), 1)

    nums = [
        abs(float(r[k]))
        for r in family_rows
        for k in ("rate_5d", "rate_20d")
        if r.get(k) is not None
    ]
    max_abs = max(0.03, max(nums) * 1.20) if nums else 0.05

    def x_at(v: float) -> float:
        return ml + plot_w / 2.0 + (float(v) / max_abs) * (plot_w / 2.0)

    x0 = x_at(0.0)
    rows_svg: list[str] = []
    for idx, r in enumerate(family_rows):
        cy = mt + (idx + 0.5) * row_h
        lbl = escape(str(r["label"]))
        r5 = r.get("rate_5d")
        r20 = r.get("rate_20d")
        etf_cnt = r.get("etf_count", 0)
        w_pct = r.get("weight_pct", "")

        rows_svg.append(
            f'<text x="{ml - 8}" y="{cy + 1:.1f}" text-anchor="end" fill="#181a1f" font-size="10.5" font-weight="600">{lbl}</text>'
        )
        # 20D 浅条（上方/背景）
        if r20 is not None:
            x20 = x_at(r20)
            col20 = "#1f5ea8" if r20 >= 0 else "#c23b2b"
            rows_svg.append(
                f'<rect x="{min(x0, x20):.1f}" y="{cy - 8.5:.1f}" width="{max(1.5, abs(x20 - x0)):.1f}" height="7" rx="2" fill="{col20}" opacity="0.32">'
                f"<title>{lbl} | 近20D清洗份额变动 {r20*100:+.2f}% ({etf_cnt}只)</title></rect>"
            )
        # 5D 实条（主视觉）
        if r5 is not None:
            x5 = x_at(r5)
            col5 = "#1f5ea8" if r5 >= 0 else "#c23b2b"
            rows_svg.append(
                f'<rect x="{min(x0, x5):.1f}" y="{cy + 0.5:.1f}" width="{max(1.5, abs(x5 - x0)):.1f}" height="7.5" rx="2" fill="{col5}" opacity="0.88">'
                f"<title>{lbl} | 近5D清洗份额变动 {r5*100:+.2f}% ({etf_cnt}只)</title></rect>"
            )

        s5 = f"{r5*100:+.1f}%" if r5 is not None else "N/A"
        s20 = f"{r20*100:+.1f}%" if r20 is not None else "N/A"
        rows_svg.append(
            f'<text x="{width - 6}" y="{cy + 3:.1f}" text-anchor="end" fill="#374151" font-size="9.5" class="num">5D {s5} / 20D {s20}</text>'
        )
        if w_pct:
            rows_svg.append(
                f'<text x="{ml - 8}" y="{cy + 11.5:.1f}" text-anchor="end" fill="#7a7d85" font-size="8.5">{escape(w_pct)} · {etf_cnt}只</text>'
            )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="7大宽基ETF家族份额资金流向拆解">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <line x1="{x0:.1f}" y1="{mt}" x2="{x0:.1f}" y2="{mt + plot_h}" stroke="#9ca3af"/>
  <rect x="{ml}" y="12" width="11" height="7" rx="1.5" fill="#1f5ea8" opacity="0.88"/>
  <text x="{ml + 15}" y="19" fill="#374151" font-size="9.5">深条=5D(蓝入/红出)</text>
  <rect x="{ml + 124}" y="12" width="11" height="7" rx="1.5" fill="#1f5ea8" opacity="0.32"/>
  <text x="{ml + 139}" y="19" fill="#6b7280" font-size="9.5">浅条=20D</text>
  <text x="{width - 6}" y="19" text-anchor="end" fill="#6b7280" font-size="9.5">已剔除拆分与联接跳变</text>
  {"".join(rows_svg)}
  <text x="{ml}" y="{height - 7}" text-anchor="start" fill="#c23b2b" font-size="9.5">-{max_abs*100:.1f}%</text>
  <text x="{x0:.1f}" y="{height - 7}" text-anchor="middle" fill="#6b7280" font-size="9.5">0%</text>
  <text x="{ml + plot_w}" y="{height - 7}" text-anchor="end" fill="#1f5ea8" font-size="9.5">+{max_abs*100:.1f}%</text>
</svg>"""


# ----------------------------------------------------------------------
# 7. L2 验证三：恒生指数 & 恒生科技中期趋势（收盘 + MA60 + MA120 + 60D前低/前高）
# ----------------------------------------------------------------------


def _render_single_hk_panel(
    sub: pd.DataFrame,
    *,
    title: str,
    close_col: str,
    ma60_col: str,
    ma120_col: str,
    hi_col: str,
    lo_col: str,
    struct_col: str,
    width: int = 372,
    height: int = 225,
) -> str:
    df_p = sub.dropna(subset=[close_col]).reset_index(drop=True)
    if len(df_p) < 2:
        return empty_svg(width, height, f"{title} 暂无数据")

    n = len(df_p)
    ml, mr, mt, mb = 48, 14, 30, 26
    plot_w = width - ml - mr
    plot_h = height - mt - mb

    nums: list[float] = []
    for c in (close_col, ma60_col, ma120_col):
        nums.extend(float(v) for v in df_p[c].dropna())
    last_r = df_p.iloc[-1]
    hi60 = float(last_r[hi_col]) if pd.notna(last_r.get(hi_col)) else None
    lo60 = float(last_r[lo_col]) if pd.notna(last_r.get(lo_col)) else None
    if hi60 is not None:
        nums.append(hi60)
    if lo60 is not None:
        nums.append(lo60)

    y_min = min(nums) * 0.975
    y_max = max(nums) * 1.025

    def x_at(i: int) -> float:
        return ml + (i / max(n - 1, 1)) * plot_w

    def y_at(v: float) -> float:
        return mt + plot_h * (1.0 - (float(v) - y_min) / max(y_max - y_min, 1e-6))

    c_pts = " ".join(f"{x_at(i):.1f},{y_at(r[close_col]):.1f}" for i, r in df_p.iterrows() if pd.notna(r[close_col]))
    m60_pts = " ".join(f"{x_at(i):.1f},{y_at(r[ma60_col]):.1f}" for i, r in df_p.iterrows() if pd.notna(r[ma60_col]))
    m120_pts = " ".join(f"{x_at(i):.1f},{y_at(r[ma120_col]):.1f}" for i, r in df_p.iterrows() if pd.notna(r[ma120_col]))

    levels_svg = ""
    halo_attr = 'paint-order="stroke" stroke="#fbfaf7" stroke-width="3.5" stroke-linejoin="round"'
    if hi60 is not None:
        yh = y_at(hi60)
        hi_txt_y = yh + 10 if yh < mt + 13 else yh - 3
        levels_svg += (
            f'<line x1="{ml}" y1="{yh:.1f}" x2="{ml + plot_w}" y2="{yh:.1f}" stroke="#c23b2b" stroke-dasharray="2 3" opacity="0.55"/>'
            f'<text x="{ml + plot_w - 4}" y="{hi_txt_y:.1f}" text-anchor="end" fill="#c23b2b" font-size="8.5" font-weight="600" {halo_attr}>60D高 {hi60:.0f}</text>'
        )
    if lo60 is not None:
        yl = y_at(lo60)
        lo_txt_y = yl - 4 if yl > mt + plot_h - 14 else yl + 10
        levels_svg += (
            f'<line x1="{ml}" y1="{yl:.1f}" x2="{ml + plot_w}" y2="{yl:.1f}" stroke="#1f5ea8" stroke-dasharray="2 3" opacity="0.65"/>'
            f'<text x="{ml + plot_w - 4}" y="{lo_txt_y:.1f}" text-anchor="end" fill="#1f5ea8" font-size="8.5" font-weight="600" {halo_attr}>60D低 {lo60:.0f}</text>'
        )

    st_map = {"uptrend": "多头趋势", "consolidation": "震荡整固", "downtrend": "均线下方偏弱", "breakdown": "跌破60D前低", "na": "N/A"}
    st_raw = str(last_r.get(struct_col, "na"))
    st_cn = st_map.get(st_raw, st_raw)
    last_c = float(last_r[close_col])
    ma60_v = float(last_r[ma60_col]) if pd.notna(last_r.get(ma60_col)) else None
    dev_txt = f" ({(last_c / ma60_v - 1.0) * 100:+.1f}% vs MA60)" if ma60_v else ""

    ticks_idx = sorted({0, n // 2, n - 1})
    ticks = "".join(
        f'<text x="{x_at(i):.1f}" y="{height - 7}" text-anchor="{"start" if i == 0 else "end" if i == n - 1 else "middle"}" fill="#6b7280" font-size="9.5">'
        f'{_fmt_date_short(pd.to_datetime(df_p.loc[i, "trade_date"]).date())}</text>'
        for i in ticks_idx
    )

    return f"""<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(title)}中期趋势">
  <rect x="{ml}" y="{mt}" width="{plot_w}" height="{plot_h}" fill="#fbfaf7" stroke="#eceae3"/>
  <polyline points="{m120_pts}" fill="none" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 2"/>
  <polyline points="{m60_pts}" fill="none" stroke="#1f5ea8" stroke-width="1.4" stroke-dasharray="3 2"/>
  <polyline points="{c_pts}" fill="none" stroke="#181a1f" stroke-width="1.9" stroke-linejoin="round"/>
  {levels_svg}
  <circle cx="{x_at(n - 1):.1f}" cy="{y_at(last_c):.1f}" r="3.4" fill="#181a1f" stroke="#fff" stroke-width="1.2">
    <title>{escape(title)} 最新 {last_c:.1f} | {st_cn}{dev_txt}</title>
  </circle>
  <text x="{ml - 5}" y="{mt + 9}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_max:.0f}</text>
  <text x="{ml - 5}" y="{mt + plot_h}" text-anchor="end" fill="#6b7280" font-size="9.5">{y_min:.0f}</text>
  <text x="{ml}" y="12" fill="#181a1f" font-size="11" font-weight="700">{escape(title)} · {last_c:.0f} ({escape(st_cn)})</text>
  <text x="{ml + plot_w}" y="12" text-anchor="end" fill="#6b7280" font-size="9.5">{escape(dev_txt.strip())}</text>
  <line x1="{ml + 4}" y1="{mt - 6}" x2="{ml + 16}" y2="{mt - 6}" stroke="#181a1f" stroke-width="1.8"/><text x="{ml + 19}" y="{mt - 3}" fill="#4b5563" font-size="9">收盘</text>
  <line x1="{ml + 50}" y1="{mt - 6}" x2="{ml + 62}" y2="{mt - 6}" stroke="#1f5ea8" stroke-width="1.4" stroke-dasharray="3 2"/><text x="{ml + 65}" y="{mt - 3}" fill="#1f5ea8" font-size="9">MA60</text>
  <line x1="{ml + 105}" y1="{mt - 6}" x2="{ml + 117}" y2="{mt - 6}" stroke="#c23b2b" stroke-width="1.3" stroke-dasharray="4 2"/><text x="{ml + 120}" y="{mt - 3}" fill="#c23b2b" font-size="9">MA120</text>
  {ticks}
</svg>"""


def render_l2_hk_trend_svgs(df_hk: pd.DataFrame) -> tuple[str, str]:
    """返回 `(恒生指数 SVG, 恒生科技 SVG)` 双联中期趋势图。"""
    if df_hk.empty:
        msg = "暂无港股中期趋势数据，请运行 bruce calc --layer l2"
        return empty_svg(372, 225, msg), empty_svg(372, 225, msg)

    sub = df_hk.sort_values("trade_date").tail(180).reset_index(drop=True)
    hsi_svg = _render_single_hk_panel(
        sub,
        title="恒生指数 (HSI)",
        close_col="hsi_close",
        ma60_col="hsi_ma60",
        ma120_col="hsi_ma120",
        hi_col="hsi_high_60d",
        lo_col="hsi_low_60d",
        struct_col="hsi_structure",
    )
    hstech_svg = _render_single_hk_panel(
        sub,
        title="恒生科技 (HSTECH)",
        close_col="hstech_close",
        ma60_col="hstech_ma60",
        ma120_col="hstech_ma120",
        hi_col="hstech_high_60d",
        lo_col="hstech_low_60d",
        struct_col="hstech_structure",
    )
    return hsi_svg, hstech_svg
