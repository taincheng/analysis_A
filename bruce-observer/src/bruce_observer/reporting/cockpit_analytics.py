"""看板大白话结论总结、行情速览、6项中长期解读、临界变化预警与历史统计转译模块。

核心原则：
1. 客观描述、不做买卖指令：所有总结与统计只说明当前市场状态与历史规律，不预测点位、不给买卖建议；
2. 中长期体检严禁打分：保持 6 项各自独立判断（偏高 / 中性 / 偏低 / 暂无数据），不做加权打分；
3. 通俗易懂、数据扎实：用日常中文解释真实数据与变化含义，空库或缺失数据时安全降级、绝不编造。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import pandas as pd

from bruce_observer.config import AppConfig, sanitize_text
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import CheckupSnapshot

_INLINE_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_HEALTH_LAYER_PLAIN: dict[str, str] = {
    "L1": "资金与利率",
    "L2": "中长期体检",
    "L3": "近期盘面",
    "L3.5": "板块雷达",
}

_HEALTH_DATASET_PLAIN: dict[str, str] = {
    "calc_l1_environment": "宏观资金与利率汇总",
    "锚一·估值位置": "A股整体估值",
    "锚二·股债利差ERP": "股票 vs 国债性价比",
    "锚三·国家队季报": "国家队季报持股",
    "验证一·IF年化基差": "沪深300股指期货折溢价",
    "验证二·19ETF份额速率": "19只宽基ETF资金流向",
    "验证三·恒指恒科趋势": "港股风向标趋势",
    "全市场微观结构": "每日涨跌分布与成交额",
    "300/500期权PCR": "期权避险情绪",
    "行业ETF拥挤雷达": "18只行业ETF拥挤雷达",
}


def _humanize_audit_reason(reason: str | None) -> str:
    """将数据库存档中的历史失效原因转为通俗中文，避免内部术语透出到页面。"""
    if not reason:
        return "正常生效中"
    text = str(reason)
    replacements = (
        ("锚一", "A股整体估值"),
        ("锚二", "股债性价比"),
        ("锚三", "国家队持股"),
        ("验证一", "股指期货情绪"),
        ("验证二", "宽基ETF资金"),
        ("验证三", "港股风向标"),
        ("多数一致(中性)", "处于中间位置"),
        ("多数一致(偏低)", "整体偏便宜"),
        ("多数一致(偏高)", "整体偏贵"),
        ("仅观察(覆盖不足)", "数据不足"),
        ("关键观察项数据截点更新且评级跳变", "核心指标更新后状态发生变化"),
        ("数据截点更新且评级跳变", "数据更新后状态变化"),
        ("新快照", "最新体检"),
        ("原状态为", "原先为"),
        ("→中性", "→正常"),
        ("中性→", "正常→"),
    )
    for src, dst in replacements:
        text = text.replace(src, dst)
    return text


def _sanitize_offline_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """脱敏凭据并剥离明文 URL，确保页面文案零密钥与零外部链接泄露。"""
    cleaned = sanitize_text(text, extra_secrets)
    return _INLINE_URL_RE.sub("[已省略外部链接]", cleaned)


def _classify_l1_val_rate_badge(
    pe_pct_5y: float | None,
    pe_pct_10y: float | None,
    cn_10y_trend_60d: str | None,
) -> tuple[str, str]:
    """按估值与无风险利率规则动态输出状态标签与样式类（优先近10年长周期主尺子，避免与中期估值打架）。"""
    pe_ref = pe_pct_10y if pe_pct_10y is not None else pe_pct_5y
    trend = str(cn_10y_trend_60d or "na")
    if trend == "na" or pe_ref is None:
        return "数据不足", "badge-na"
    pe_low = pe_ref <= 0.35
    pe_high = pe_ref >= 0.70
    if trend == "down":
        if pe_high:
            return "估值高位 · 注意钝化", "badge-neutral"
        if pe_low:
            return "分母友好 · 左侧背景", "badge-ok"
        return "利率下行 · 估值居中", "badge-neutral"
    if trend == "up":
        if pe_high or pe_ref >= 0.50:
            return "估值×利率双紧", "badge-high"
        return "利率抬升 · 估值缓冲", "badge-neutral"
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
    """计算数据截点相对报告日期的滞后天数与提示级别。"""
    if as_of is None:
        return {"lag_days": None, "level": "missing", "label": "缺失"}
    lag = max(0, (ref_date - as_of).days)
    if lag >= danger_days:
        return {"lag_days": lag, "level": "danger", "label": f"晚 {lag} 天"}
    if lag >= warn_days:
        return {"lag_days": lag, "level": "warn", "label": f"晚 {lag} 天"}
    return {"lag_days": 0, "level": "ok", "label": "最新"}


def _describe_vol_breadth_quadrant(vol_ratio_20d: float | None, breadth: float | None) -> str:
    if vol_ratio_20d is None or breadth is None:
        return "暂无足够数据"
    high_vol = vol_ratio_20d >= 1.0
    high_br = breadth >= 0.5
    if high_vol and high_br:
        return "放量普涨（资金广泛进场，盘面活跃）"
    if high_vol and not high_br:
        return "放量但少数股涨（资金扎堆权重或局部热点）"
    if not high_vol and high_br:
        return "缩量普涨（多数股反弹，但追高资金偏轻）"
    return "缩量偏冷（上涨股少、成交清淡，观望为主）"


def _describe_spread_plain(sp_val: float | None) -> str:
    if sp_val is None:
        return "暂无数据"
    if sp_val >= 0.10:
        return "资金明显扎堆大盘股（注意指数掩护个股下跌）"
    if sp_val >= 0.04:
        return "资金略偏向大盘权重股"
    if sp_val <= -0.10:
        return "大盘股走弱，资金明显活跃在中小盘股"
    if sp_val <= -0.04:
        return "资金略偏向中小盘股"
    return "大盘股与中小盘股资金基本均衡"


def _describe_trin_plain(trin: float | None) -> str:
    if trin is None:
        return "暂无数据"
    if trin < 0.90:
        return "资金更愿意流向红盘上涨股"
    if trin > 1.15:
        return "下跌股成交占比偏高，抛压略重"
    return "涨跌两侧资金相对均衡"

ETF_FAMILY_META: tuple[tuple[str, str], ...] = (
    ("hs300", "沪深300"),
    ("sse50", "上证50"),
    ("a500", "中证A500"),
    ("csi500", "中证500"),
    ("csi1000", "中证1000"),
    ("chinext", "创业板"),
    ("star50", "科创50"),
)

CONTRACT_ROLE_CN: dict[str, str] = {
    "near_1": "当月合约",
    "near_2": "次月合约",
    "quarter_1": "当季合约",
    "quarter_2": "隔季合约",
}

CONSENSUS_PLAIN_MAP: dict[str, tuple[str, str]] = {
    "多数一致(偏低)": ("整体偏便宜", "badge-low"),
    "多数一致(中性)": ("处于中间位置", "badge-neutral"),
    "多数一致(偏高)": ("整体偏贵", "badge-high"),
    "分歧": ("各项指标有分歧", "badge-neutral"),
    "仅观察(覆盖不足)": ("数据不足·先观望", "badge-na"),
}

FUNDING_REGIME_PLAIN_MAP: dict[str, tuple[str, str]] = {
    "偏松": ("资金偏宽松", "badge-ok"),
    "紧平衡": ("不松不紧", "badge-neutral"),
    "偏紧": ("资金偏紧", "badge-high"),
    "数据不足": ("暂无数据", "badge-na"),
}

VAL_RATE_PLAIN_MAP: dict[str, str] = {
    "估值高位 · 注意钝化": "大盘偏贵 · 降息利好易钝化",
    "分母友好 · 左侧背景": "低利率 + 低估值 · 环境友好",
    "利率下行 · 估值居中": "利率走低 · 估值居中",
    "估值×利率双紧": "大盘偏贵且利率上行 · 环境偏紧",
    "利率抬升 · 估值缓冲": "利率回升 · 低估值有一定缓冲",
    "低估企稳 · 左侧背景": "估值偏低 · 利率平稳",
    "估值高位 · 利率走平": "大盘偏贵 · 利率平稳",
    "估值×利率中性": "估值与利率均居中",
    "数据不足": "暂无足够数据",
}

TAPE_REGIME_PLAIN_MAP: dict[str, str] = {
    "普涨·大票领涨吸金": "普涨行情 · 大盘股领涨",
    "普涨·中小票占优": "普涨行情 · 中小盘领涨",
    "普涨·均衡参与": "全面普涨 · 大小盘齐升",
    "普跌·权重局部护盘": "普遍回调 · 权重股相对抗跌",
    "普跌·大票领跌失血": "普遍回调 · 大盘股领跌",
    "普跌·均衡走弱": "普遍下跌 · 情绪偏冷",
    "分化·显著假红（大票吸金）": "权重拉指数 · 多数个股下跌",
    "分化·上涨侧偏大票": "涨跌分化 · 资金偏向大盘股",
    "分化·大票显著失血（小票偏强）": "大盘股走弱 · 中小盘更活跃",
    "分化·下跌侧占额偏高": "涨跌分化 · 下跌股抛压偏重",
    "分化·额价均衡": "涨跌分化 · 大小盘资金均衡",
    "数据不足": "暂无足够数据",
}

HK_STRUCT_PLAIN_MAP: dict[str, str] = {
    "uptrend": "均线上方偏强",
    "consolidation": "震荡整理",
    "downtrend": "均线下方偏弱",
    "breakdown": "跌破近3月低点",
    "na": "暂无数据",
}

BACKTEST_COHORT_PLAIN_MAP: dict[str, str] = {
    "l1_loose_l2_strict_low": "资金宽松 + 中长期多数偏便宜（严格共振）",
    "l1_loose_l2_res_low": "资金宽松 + 多项中长期指标偏便宜",
    "l1_loose_only": "仅资金面宽松（不看中长期估值结构）",
    "l1_tight_l2_strict_high": "资金偏紧 + 中长期多数偏贵（严格共振）",
    "l1_tight_l2_res_high": "资金偏紧 + 多项中长期指标偏贵",
    "l1_tight_only": "仅资金面偏紧（不看中长期估值结构）",
    "benchmark_unconditional": "沪深 300 过去 10 年平时平均表现（参照基准）",
    "l3_fake_red_strict": "权重硬拉指数、多数个股下跌（严格标准）",
    "l3_fake_red_broad": "大盘股偏强、多数个股下跌（宽松标准）",
    "l3_fake_red_in_l1_loose": "权重硬拉、多数下跌（发生在资金宽松期）",
    "l3_fake_red_in_l1_non_loose": "权重硬拉、多数下跌（发生在资金不松期）",
}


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


def _fmt_rate_diff_pct(bp_val: float | None, digits: int = 2) -> str:
    """将基点(bp)差值转为大众更易懂的百分点(%)表示，如 -8.1bp -> -0.08%。"""
    if bp_val is None or pd.isna(bp_val):
        return "—"
    pct = float(bp_val) / 100.0
    v = 0.0 if abs(pct) < 0.5 * (10.0 ** (-digits)) else pct
    return f"{v:+.{digits}f}%"


def _fmt_vol_compare(vr: float | None) -> str:
    """把成交量倍数转为白话说明，如 0.83 -> 缩量17%，1.24 -> 放量24%。"""
    if vr is None or pd.isna(vr):
        return "暂无对比"
    diff_pct = (float(vr) - 1.0) * 100.0
    if abs(diff_pct) < 3.0:
        return "与平时基本持平"
    if diff_pct > 0:
        return f"放量约 {diff_pct:.0f}%"
    return f"缩量约 {abs(diff_pct):.0f}%"


def translate_tape_regime(raw_regime: str | None) -> str:
    if not raw_regime:
        return "暂无数据"
    return TAPE_REGIME_PLAIN_MAP.get(raw_regime, raw_regime)


def translate_val_rate_label(raw_label: str | None) -> str:
    if not raw_label:
        return "暂无足够数据"
    return VAL_RATE_PLAIN_MAP.get(raw_label, raw_label)


def translate_contract_role(role: str | None) -> str:
    if not role:
        return "主力合约"
    return CONTRACT_ROLE_CN.get(str(role), str(role))


# ----------------------------------------------------------------------
# 1. 今日主要行情一览（沪深300 / 恒指 / 恒科 / 10年国债 / 人民币汇率 / 两市成交额）
# ----------------------------------------------------------------------


def build_benchmark_strip(
    db: BruceDB,
    *,
    report_date: date | None = None,
    df_l1: pd.DataFrame | None = None,
    df_hk: pd.DataFrame | None = None,
    df_l3_sh: pd.DataFrame | None = None,
) -> list[dict[str, Any]]:
    """构造首屏核心行情卡片（当前点位 + 较前日 / 近1周 / 近1月 / 近3月变动）。"""
    cards: list[dict[str, Any]] = []

    # 1. 沪深 300 指数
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
                    "sub_role": "A股大盘代表",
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
        for col, name, sub_role, code in (
            ("hsi_close", "恒生指数", "港股大盘", "HSI"),
            ("hstech_close", "恒生科技", "港股科技", "HSTECH"),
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
                        "sub_role": sub_role,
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

    # 4 & 5. 10 年国债利率 & 离岸人民币汇率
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
                    "name": "10年国债利率",
                    "sub_role": "无风险利率标杆",
                    "code": "CN10Y",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:.2f}%",
                    "d1_val": d1,
                    "d1_txt": _fmt_rate_diff_pct(d1),
                    "d5_txt": _fmt_rate_diff_pct(d5),
                    "d20_txt": _fmt_rate_diff_pct(d20),
                    "d60_txt": _fmt_rate_diff_pct(d60),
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
                    "sub_role": "数值越低越升值",
                    "code": "USDCNH",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:.4f}",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_pct(d1),
                    "d5_txt": _fmt_signed_pct(d5, 1),
                    "d20_txt": _fmt_signed_pct(d20, 1),
                    "d60_txt": _fmt_signed_pct(d60, 1),
                    "invert_color": True,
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
            vr20_f = float(vr20) if pd.notna(vr20) else None
            cards.append(
                {
                    "name": "沪深成交额",
                    "sub_role": _fmt_vol_compare(vr20_f),
                    "code": "sh_sz",
                    "as_of": dt_s,
                    "value": f"{vals[-1]:,.0f} 亿",
                    "d1_val": d1,
                    "d1_txt": _fmt_signed_pct(d1, 1),
                    "d5_txt": f"近1周 {float(vr5):.2f}倍" if pd.notna(vr5) else "—",
                    "d20_txt": f"近1月 {vr20_f:.2f}倍" if vr20_f is not None else "—",
                    "d60_txt": "",
                    "is_amount_card": True,
                    "invert_color": False,
                }
            )

    return cards


# ----------------------------------------------------------------------
# 2. 资金与利率持续天数与近期变动
# ----------------------------------------------------------------------


def compute_l1_deltas_and_streak(df_l1: pd.DataFrame) -> dict[str, Any]:
    """计算最新资金松紧状态已持续天数及核心宏观指标近期变动。"""
    if df_l1.empty:
        return {
            "regime_streak_days": 0,
            "dr007_spread_d5_txt": "—",
            "cn10y_d20_txt": "—",
            "cn_us_d20_txt": "—",
            "usdcnh_d60_txt": "—",
            "cn10y_d20_bp": None,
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

    dr_d5 = _diff_lag(dr_sp, 5, 1.0)
    cgb_d20 = _diff_lag(cgb, 20, 100.0)
    cn_us_d20 = _diff_lag(cn_us, 20, 1.0)
    fx_d60 = _pct_change_lag(fx, 60)

    return {
        "regime_streak_days": streak,
        "dr007_spread_d5_txt": _fmt_rate_diff_pct(dr_d5),
        "cn10y_d20_txt": _fmt_rate_diff_pct(cgb_d20),
        "cn_us_d20_txt": _fmt_rate_diff_pct(cn_us_d20),
        "usdcnh_d60_txt": _fmt_signed_pct(fx_d60, 2),
        "cn10y_d20_bp": cgb_d20,
    }


# ----------------------------------------------------------------------
# 3. 7 大宽基 ETF 板块近 1 周 / 近 1 月真实份额变动拆解
# ----------------------------------------------------------------------


def compute_etf_family_flows(
    db: BruceDB,
    *,
    report_date: date | None = None,
) -> list[dict[str, Any]]:
    """按 7 大主流指数板块汇总近 5 日 / 20 日真实份额变动率（已剔除拆分与跳变干扰）。"""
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

    # 确定全池最新有效截面日；滞后超过 7 个自然日的断更 ETF 自动隔离，避免旧数据混入当期板块均值
    latest_dates = [s[-1][0] for s in by_code.values() if s]
    ref_max_date = max(latest_dates) if latest_dates else None

    fam_terms_5: dict[str, list[tuple[float, float]]] = {}
    fam_terms_20: dict[str, list[tuple[float, float]]] = {}
    fam_etf_cnt: dict[str, int] = {}
    fam_weights: dict[str, float] = {}

    for code, (fam, w) in code_meta.items():
        series = by_code.get(code, [])
        if len(series) < 2:
            continue
        if ref_max_date is not None and (ref_max_date - series[-1][0]).days > 7:
            continue
        fam_weights[fam] = fam_weights.get(fam, 0.0) + w
        tail = series[-35:]
        daily_rates: list[float] = []
        for idx in range(1, len(tail)):
            _, prev_sh, _, _ = tail[idx - 1]
            _, curr_sh, is_anom, reason = tail[idx]
            if prev_sh <= 0:
                continue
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
# 4. 哪项指标最接近状态变化（零打分，纯客观门槛距离）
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
    """用大白话说明 6 项中长期指标分别离状态翻牌门槛还有多远（严禁打分）。"""
    plain_consensus = CONSENSUS_PLAIN_MAP.get(snapshot.consensus_status, (snapshot.consensus_status, "badge-na"))[0]
    if snapshot.consensus_status == "仅观察(覆盖不足)":
        need = max(0, 4 - snapshot.valid_count)
        headline = f"目前只有 {snapshot.valid_count}/6 项有数据，还差 {need} 项才能形成整体判断。"
    elif snapshot.consensus_status.startswith("多数一致("):
        dom_cnt = max(snapshot.high_count, snapshot.neutral_count, snapshot.low_count)
        margin = dom_cnt - 3
        headline = (
            f"当前 6 项里有 {dom_cnt} 项一致指向「{plain_consensus}」："
            f"再有 {margin} 项离开当前区间，整体格局就会变成「指标分歧」；下面列出每项离变盘线的距离。"
        )
    else:
        best_dir, best_cnt = max(
            (("偏低", snapshot.low_count), ("中性", snapshot.neutral_count), ("偏高", snapshot.high_count)),
            key=lambda x: x[1],
        )
        need = max(1, 4 - best_cnt)
        headline = (
            f"当前 6 项信号不统一（偏低 {snapshot.low_count} / 正常 {snapshot.neutral_count} / 偏高 {snapshot.high_count}），"
            f"距离形成「多数{best_dir}」还差 {need} 项。"
        )

    item_map = snapshot.item_map()
    rows: list[dict[str, Any]] = []

    # 1. A 股整体估值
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
                    dist_txt = f"离「偏贵」线（70%）还差 {d_hi:.1f} 个百分点（当前较高项在 {mx*100:.1f}%）"
                    close = "near" if abs(d_hi) <= 8.0 else "mid"
                else:
                    dist_txt = f"离「偏便宜」线（30%）还差 {d_lo:.1f} 个百分点（当前较低项在 {mn*100:.1f}%）"
                    close = "near" if abs(d_lo) <= 8.0 else "mid"
            elif it1.rating == "偏高":
                dist_txt = f"已超过 70% 偏贵线，回落到 70% 以下会恢复正常"
                close = "near" if (mn - hi_th) * 100.0 <= 6.0 else "mid"
            else:
                dist_txt = f"已低于 30% 偏便宜线，回升到 30% 以上会恢复正常"
                close = "near" if (lo_th - mx) * 100.0 <= 6.0 else "mid"
            cur_txt = (
                f"市值/GDP 处近10年 {p_mkt*100:.0f}% · 等权市盈率 {p_eq*100:.0f}%"
                if (p_mkt is not None and p_eq is not None)
                else f"近10年 {mx*100:.0f}% 位置"
            )
            rows.append(
                {
                    "key": "anchor_1_valuation",
                    "name": "A 股整体估值",
                    "rating": it1.rating,
                    "current": cur_txt,
                    "threshold": "近10年 ≤30%偏低 / ≥70%偏高",
                    "distance": dist_txt,
                    "closeness": close,
                }
            )

    # 2. 股债性价比
    it2 = item_map.get("anchor_2_erp")
    if erp_row and it2 and it2.rating != "N/A" and erp_row.get("erp_zscore") is not None:
        z = float(erp_row["erp_zscore"])
        sig = float(cfg.l2.erp_band_sigma)
        erp_pct = float(erp_row["erp_pct"])
        d_up = sig - z
        d_lo = z - (-sig)
        if it2.rating == "中性":
            if d_up <= d_lo:
                dist_txt = f"处在正常波动区偏上方，离「股票很划算」门槛还有 {d_up:.2f} 倍波动幅度"
                close = "near" if d_up <= 0.6 else ("mid" if d_up <= 1.1 else "far")
            else:
                dist_txt = f"处在正常波动区偏下方，离「股票偏贵」门槛还有 {d_lo:.2f} 倍波动幅度"
                close = "near" if d_lo <= 0.6 else ("mid" if d_lo <= 1.1 else "far")
        elif it2.rating == "偏低":
            dist_txt = f"已突破「股票很划算」上限，回到正常区间内则恢复中性"
            close = "near" if (z - sig) <= 0.35 else "mid"
        else:
            dist_txt = f"已跌破「股票偏贵」下限，回到正常区间内则恢复中性"
            close = "near" if (-sig - z) <= 0.35 else "mid"
        rows.append(
            {
                "key": "anchor_2_erp",
                "name": "股票 vs 国债性价比",
                "rating": it2.rating,
                "current": f"股票比国债高 {erp_pct:.2f}%",
                "threshold": "突破过去10年极端波动线才变盘",
                "distance": dist_txt,
                "closeness": close,
            }
        )

    # 3. 国家队持股
    it3 = item_map.get("anchor_3_national_team")
    if nt_row and it3 and it3.rating != "N/A":
        qoq = nt_row.get("common_shares_qoq_pct")
        th = cfg.l2.national_team_change_threshold_pct
        qoq_s = f"{float(qoq):+.2f}%" if qoq is not None and pd.notna(qoq) else "暂无"
        inc_s = int(nt_row.get("consecutive_increase_quarters") or 0)
        dec_s = int(nt_row.get("consecutive_decrease_quarters") or 0)
        if inc_s >= 1 or dec_s >= 1:
            action = "加仓" if inc_s >= dec_s else "减仓"
            dist_txt = f"已连续 {max(inc_s, dec_s)} 个季度明显{action}（≥{th:g}%），需等下份季报确认趋势"
            close = "mid"
        else:
            dist_txt = f"上季持股基本没动（{qoq_s}），季报更新慢，短期不易变盘"
            close = "far"
        rows.append(
            {
                "key": "anchor_3_national_team",
                "name": "国家队季报持股",
                "rating": it3.rating,
                "current": f"单季变动 {qoq_s}（{nt_row['report_period']} 季报）",
                "threshold": f"连续 ≥{cfg.l2.national_team_min_consecutive_quarters} 季增减超 {th:g}%",
                "distance": dist_txt,
                "closeness": close,
            }
        )
    elif nt_row and it3 and it3.rating == "N/A" and nt_row.get("coverage_drop_warning"):
        cnt = nt_row.get("total_stock_count")
        cnt_s = f"仅余 {cnt} 条记录" if cnt is not None else "覆盖条数骤降"
        rows.append(
            {
                "key": "anchor_3_national_team",
                "name": "国家队季报持股",
                "rating": "N/A",
                "current": f"前十大股东{cnt_s}（{nt_row['report_period']} 季报）",
                "threshold": "前十大样本覆盖恢复至近一年峰值 50% 以上",
                "distance": "前十大持仓条数较近一年峰值骤降超半数，存在样本断层，暂不计入有效统计",
                "closeness": "far",
            }
        )

    # 4. 股指期货折溢价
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
                dist_txt = f"离「偏低」线（年化折价 {low_th:.0f}%）只差 {d_low:.2f} 个百分点"
                close = "near" if d_low <= 2.5 else ("mid" if d_low <= 4.5 else "far")
            else:
                dist_txt = f"离「偏高」线（年化溢价 2%）还差 {d_high:.2f} 个百分点"
                close = "near" if d_high <= 2.5 else "mid"
        elif it4.rating == "偏低":
            dist_txt = f"年化折价已超过 {low_th:.0f}%，收窄回 {low_th:.0f}% 以内会恢复正常"
            close = "near" if (ann_pp - low_th) <= 2.0 else "mid"
        else:
            dist_txt = f"期货显著溢价（超过 2%），回落到正常范围后恢复中性"
            close = "near" if (high_th - ann_pp) <= 1.5 else "mid"
        cur_label = f"年化折价 {ann_pp:.2f}%" if ann_pp >= 0 else f"年化溢价 {abs(ann_pp):.2f}%"
        rows.append(
            {
                "key": "validator_1_if_basis",
                "name": "沪深 300 股指期货情绪",
                "rating": it4.rating,
                "current": cur_label,
                "threshold": f"折价≥{low_th:.0f}%偏低 / 溢价≥2%偏高",
                "distance": dist_txt,
                "closeness": close,
            }
        )

    # 5. 19 只宽基 ETF 资金流向
    it5 = item_map.get("validator_2_etf_flow")
    if etf_row and it5 and it5.rating != "N/A":
        sig_v = etf_row.get("rate_20d_smooth")
        if sig_v is None or pd.isna(sig_v):
            sig_v = etf_row.get("rate_5d_smooth")
        up_b = etf_row.get("upper_band")
        lo_b = etf_row.get("lower_band")
        if (
            sig_v is not None
            and pd.notna(sig_v)
            and up_b is not None
            and pd.notna(up_b)
            and lo_b is not None
            and pd.notna(lo_b)
        ):
            sv, ub, lb = float(sig_v) * 100.0, float(up_b) * 100.0, float(lo_b) * 100.0
            d_up = ub - sv
            d_lo = sv - lb
            if it5.rating == "中性":
                if d_up <= d_lo:
                    dist_txt = f"离「大幅抄底流入」门槛（{ub:+.1f}%）还差 {d_up:.1f} 个百分点"
                    close = "near" if d_up <= 4.0 else ("mid" if d_up <= 10.0 else "far")
                else:
                    dist_txt = f"离「大幅撤离流出」门槛（{lb:+.1f}%）还差 {d_lo:.1f} 个百分点"
                    close = "near" if d_lo <= 4.0 else ("mid" if d_lo <= 10.0 else "far")
            elif it5.rating == "偏低":
                dist_txt = f"资金持续大举流入（超上限 {sv - ub:.1f} 个百分点），回落轨内后恢复正常"
                close = "near" if (sv - ub) <= 3.0 else "mid"
            else:
                dist_txt = f"资金持续大举流出（破下限 {lb - sv:.1f} 个百分点），回升轨内后恢复正常"
                close = "near" if (lb - sv) <= 3.0 else "mid"
            win_d = int(cfg.l2.etf_smooth_long_window)
            rows.append(
                {
                    "key": "validator_2_etf_flow",
                    "name": "宽基 ETF 资金流向",
                    "rating": it5.rating,
                    "current": f"近{win_d}日份额 {sv:+.2f}%",
                    "threshold": f"正常区间 {lb:+.1f}% ~ {ub:+.1f}%",
                    "distance": dist_txt,
                    "closeness": close,
                }
            )

    # 6. 港股趋势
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
            h_s = f"恒指{'高于' if h_gap >= 0 else '低于'}60日均线 {abs(h_gap):.1f}%" if h_gap is not None else ""
            t_s = f"恒科{'高于' if t_gap >= 0 else '低于'}60日均线 {abs(t_gap):.1f}%" if t_gap is not None else ""
            dist_txt = "，".join(x for x in (h_s, t_s) if x)
            close = "near" if nearest_g <= 2.5 else ("mid" if nearest_g <= 6.5 else "far")
            rows.append(
                {
                    "key": "validator_3_hk_trend",
                    "name": "港股风向标趋势",
                    "rating": it6.rating,
                    "current": f"恒指 {float(hc):,.0f} · 恒科 {float(tc):,.0f}",
                    "threshold": "站上/跌破 60日与120日均线",
                    "distance": dist_txt,
                    "closeness": close,
                }
            )

    return {"headline": headline, "rows": rows}


# ----------------------------------------------------------------------
# 5. 当前最值得留意的几件事（大白话跨维度提炼，严禁给买卖指令）
# ----------------------------------------------------------------------


def _summarize_etf_flows_plain(
    etf_row: dict[str, Any] | None,
    etf_family_rows: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """将 19 只宽基 ETF 整体速率与 7 大板块流向提炼为首屏大白话结论。"""
    if not etf_row and not etf_family_rows:
        return None

    win_d = int((etf_row or {}).get("smooth_window") or 5)
    sig_v = (etf_row or {}).get("rate_20d_smooth")
    if sig_v is None or pd.isna(sig_v):
        sig_v = (etf_row or {}).get("rate_5d_smooth")
    overall_txt = ""
    overall_short = ""
    if sig_v is not None and not pd.isna(sig_v):
        rv = float(sig_v) * 100.0
        direction = "净流入" if rv >= 0 else "净流出"
        overall_txt = f"19 只宽基 ETF 近 {win_d} 天真实份额{direction} {abs(rv):.2f}%"
        overall_short = f"宽基 ETF 近 {win_d} 日{direction} {rv:+.2f}%"

    fams = [r for r in (etf_family_rows or []) if r.get("rate_5d") is not None]
    inflows = sorted((r for r in fams if float(r["rate_5d"]) >= 0.01), key=lambda x: float(x["rate_5d"]), reverse=True)
    outflows = sorted((r for r in fams if float(r["rate_5d"]) <= -0.005), key=lambda x: float(x["rate_5d"]))

    if not overall_txt and not fams:
        return None

    # 1. 首屏大白话总结句
    detail_parts: list[str] = []
    if inflows:
        top_in = "、".join(f"{r['label']}（{float(r['rate_5d'])*100:+.1f}%）" for r in inflows[:3])
        detail_parts.append(f"增量主要流向{top_in}")
    if outflows:
        top_out = "、".join(f"{r['label']}（{float(r['rate_5d'])*100:+.1f}%）" for r in outflows[:2])
        detail_parts.append(f"{top_out}小幅流出")

    if overall_txt and detail_parts:
        lead_sentence = f"大资金动向上，{overall_txt}，{'，'.join(detail_parts)}。"
    elif overall_txt:
        lead_sentence = f"大资金动向上，{overall_txt}，各宽基板块进出较为均衡。"
    elif detail_parts:
        lead_sentence = f"大资金宽基 ETF 动向上，{'，'.join(detail_parts)}。"
    else:
        lead_sentence = ""

    # 2. 卡片简短要点
    if overall_short and inflows:
        names = "/".join(r["label"] for r in inflows[:2])
        pillar_bullet = f"{overall_short}（资金偏向{names}）"
    elif overall_short and outflows:
        names = "/".join(r["label"] for r in outflows[:2])
        pillar_bullet = f"{overall_short}（{names}偏流出）"
    elif overall_short:
        pillar_bullet = overall_short
    else:
        pillar_bullet = ""

    # 3. 重点看点卡片（含近 1 周 + 近 1 月拆解）
    takeaway_bits: list[str] = []
    if inflows:
        in_items = []
        for r in inflows[:3]:
            r5_s = f"{float(r['rate_5d'])*100:+.1f}%"
            r20_v = r.get("rate_20d")
            r20_s = f" / 1月 {float(r20_v)*100:+.1f}%" if r20_v is not None else ""
            in_items.append(f"{r['label']}（1周 {r5_s}{r20_s}）")
        takeaway_bits.append("流入居前：" + "、".join(in_items))
    if outflows:
        out_items = []
        for r in outflows[:2]:
            r5_s = f"{float(r['rate_5d'])*100:+.1f}%"
            r20_v = r.get("rate_20d")
            r20_s = f" / 1月 {float(r20_v)*100:+.1f}%" if r20_v is not None else ""
            out_items.append(f"{r['label']}（1周 {r5_s}{r20_s}）")
        takeaway_bits.append("偏流出：" + "、".join(out_items))

    takeaway_text = ""
    if overall_txt and takeaway_bits:
        takeaway_text = f"{overall_txt}，分板块看资金分化明显——{'；'.join(takeaway_bits)}。"
    elif takeaway_bits:
        takeaway_text = f"主流宽基 ETF 资金分化——{'；'.join(takeaway_bits)}。"

    return {
        "lead_sentence": lead_sentence,
        "pillar_bullet": pillar_bullet,
        "takeaway": {"level": "info", "tag": "宽基 ETF 资金流向", "text": takeaway_text} if takeaway_text else None,
    }


def build_cross_layer_insights(
    *,
    l1_raw: dict[str, Any] | None,
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    snapshot: CheckupSnapshot,
    l3_sh_raw: dict[str, Any] | None,
    etf_row: dict[str, Any] | None = None,
    etf_family_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """自动提炼当前市场最值得注意的结构反差与信号共振（纯大白话、绝不做交易指导）。"""
    insights: list[dict[str, str]] = []
    item_map = snapshot.item_map()

    # 1. 大盘贵、普通个股不贵
    hs300_p10 = l1_raw.get("hs300_pe_pct_10y") if l1_raw else None
    med_p10 = val_row.get("full_a_pe_median_pct_10y") if val_row else None
    if hs300_p10 is not None and med_p10 is not None and (hs300_p10 - med_p10) >= 0.35:
        insights.append(
            {
                "level": "warn",
                "tag": "大盘贵、个股不贵",
                "text": (
                    f"沪深 300 估值处在近 10 年 {hs300_p10*100:.1f}% 的高位，但全市场普通个股的中位数估值只在 "
                    f"{med_p10*100:.1f}% 的偏低位置（相差 {(hs300_p10 - med_p10)*100:.0f} 个百分点）。"
                    f"权重蓝筹偏贵，大多数普通股票并不贵，看大盘指数容易被“带偏”。"
                ),
            }
        )

    # 2. 股债性价比高主要是国债利率低撑出来的
    if erp_row and str(erp_row.get("dominant_driver")) == "bond_yield":
        ey_c = float(erp_row.get("ey_contribution_pp") or 0.0)
        bd_c = float(erp_row.get("bond_contribution_pp") or 0.0)
        denom_pct = (abs(bd_c) / (abs(ey_c) + abs(bd_c)) * 100.0) if (abs(ey_c) + abs(bd_c)) > 1e-6 else 0.0
        insights.append(
            {
                "level": "warn",
                "tag": "低利率撑高性价比",
                "text": (
                    f"股票相对国债显得划算，其中约 {denom_pct:.0f}% 是国债利率降到低位撑出来的（贡献 {bd_c:+.2f}%），"
                    f"企业盈利本身贡献很小（仅 {ey_c:+.2f}%）。要留心低利率带来的“看起来便宜”错觉。"
                ),
            }
        )

    # 3. A 股大盘高估值 vs 港股/期货偏弱
    hk_rat = item_map["validator_3_hk_trend"].rating if "validator_3_hk_trend" in item_map else "N/A"
    if_rat = item_map["validator_1_if_basis"].rating if "validator_1_if_basis" in item_map else "N/A"
    if hs300_p10 is not None and hs300_p10 >= 0.70 and (hk_rat == "偏低" or if_rat == "偏低"):
        weak_sides = []
        if hk_rat == "偏低":
            weak_sides.append("港股恒生指数和恒生科技仍在均线下方走弱")
        if if_rat == "偏低":
            weak_sides.append("沪深 300 股指期货大幅折价、对冲情绪偏谨慎")
        insights.append(
            {
                "level": "info",
                "tag": "内外市场有温差",
                "text": f"A 股大盘估值已在近 10 年高位，但{'且'.join(weak_sides)}，说明境内大盘股和海外/期货市场的乐观程度并不同步。",
            }
        )

    # 4. 资金面 × 中长期位置共振
    l1_reg = str(l1_raw.get("overall_regime")) if l1_raw else None
    if l1_reg == "偏松" and snapshot.consensus_status == "多数一致(偏低)":
        insights.append(
            {
                "level": "ok",
                "tag": "宽松 + 整体偏便宜",
                "text": "当前同时满足「资金面宽松」和「中长期指标多数偏低」（至少 4 项一致），历史规律可对照页面底部的 10 年数据参考。",
            }
        )
    elif l1_reg == "偏松" and snapshot.low_count >= 2 and snapshot.high_count == 0:
        insights.append(
            {
                "level": "ok",
                "tag": "宽松 + 多项偏低",
                "text": f"当前资金面偏宽松，且中长期有 {snapshot.low_count} 项偏低、0 项偏高，整体位置相对偏低。",
            }
        )
    elif l1_reg == "偏紧" and snapshot.high_count >= 2 and snapshot.low_count == 0:
        insights.append(
            {
                "level": "danger",
                "tag": "资金紧 + 位置偏高",
                "text": f"当前资金面偏紧，同时中长期有 {snapshot.high_count} 项偏高、0 项偏低，宏观资金与估值位置同步承压。",
            }
        )

    # 5. 短期盘面极端情况检测
    if l3_sh_raw:
        sp = l3_sh_raw.get("amount_price_spread")
        br = l3_sh_raw.get("breadth")
        vr20 = l3_sh_raw.get("vol_ratio_20d")
        if sp is not None and br is not None and vr20 is not None:
            if sp >= 0.10 and br <= 0.40 and vr20 >= 1.10:
                insights.append(
                    {
                        "level": "danger",
                        "tag": "权重硬拉·多数股跌",
                        "text": (
                            f"最近一天成交放大（平时 {vr20:.2f} 倍），但只有 {br*100:.1f}% 股票上涨、"
                            f"大盘股明显吸金（偏向 {sp*100:+.1f}%），属于典型的“指数撑场面、多数个股亏钱”格局。"
                        ),
                    }
                )
            elif br >= 0.80:
                insights.append(
                    {
                        "level": "info",
                        "tag": "短期普涨偏热",
                        "text": f"最近一天高达 {br*100:.1f}% 的股票上涨（超 80% 普涨热区），成交为平时 {vr20:.2f} 倍，短期情绪偏热，需留意追高节奏。",
                    }
                )
            elif br <= 0.20:
                insights.append(
                    {
                        "level": "info",
                        "tag": "短期普跌偏冷",
                        "text": f"最近一天仅 {br*100:.1f}% 的股票上涨（低于 20% 冰点区），短期情绪明显偏冷，通常只反映几天到两周的短线波动。",
                    }
                )

    # 6. 宽基 ETF 板块资金流向亮点
    etf_summary = _summarize_etf_flows_plain(etf_row, etf_family_rows)
    if etf_summary and etf_summary.get("takeaway"):
        insights.append(etf_summary["takeaway"])

    if not insights:
        insights.append(
            {
                "level": "ok",
                "tag": "整体平稳",
                "text": "当前资金面、中长期估值和短期盘面都没有出现极端反差或过热过冷信号，整体处于常态观察期。",
            }
        )
    return insights[:5]


# ----------------------------------------------------------------------
# 6. 大白话核心结论总结器 & 各项通俗解读装配
# ----------------------------------------------------------------------


CHECKUP_SEMANTIC_META: dict[str, dict[str, tuple[str, str]]] = {
    "anchor_1_valuation": {
        "偏低": ("便宜区", "badge-low"),
        "中性": ("中性区", "badge-neutral"),
        "偏高": ("偏贵区", "badge-high"),
        "N/A": ("暂无数据", "badge-na"),
    },
    "anchor_2_erp": {
        "偏低": ("极划算区", "badge-low"),
        "中性": ("中性区", "badge-neutral"),
        "偏高": ("股票偏贵", "badge-high"),
        "N/A": ("暂无数据", "badge-na"),
    },
    "anchor_3_national_team": {
        "偏低": ("持续加仓", "badge-low"),
        "中性": ("持股平稳", "badge-neutral"),
        "偏高": ("持续减仓", "badge-high"),
        "N/A": ("暂无数据", "badge-na"),
    },
    "validator_1_if_basis": {
        "偏低": ("情绪偏冷", "badge-info"),
        "中性": ("情绪中性", "badge-neutral"),
        "偏高": ("情绪偏热", "badge-high"),
        "N/A": ("暂无数据", "badge-na"),
    },
    "validator_2_etf_flow": {
        "偏低": ("大举抄底", "badge-low"),
        "中性": ("资金中性", "badge-neutral"),
        "偏高": ("大举撤离", "badge-high"),
        "N/A": ("暂无数据", "badge-na"),
    },
    "validator_3_hk_trend": {
        "偏低": ("外部偏冷", "badge-info"),
        "中性": ("外部震荡", "badge-neutral"),
        "偏高": ("外部偏强", "badge-ok"),
        "N/A": ("暂无数据", "badge-na"),
    },
}

CHECKUP_JUMP_MAP: dict[str, tuple[str, str]] = {
    "anchor_1_valuation": ("valuation", "sec-val-dispersion"),
    "anchor_2_erp": ("valuation", "sec-val-erp-decomp"),
    "anchor_3_national_team": ("valuation", "sec-val-national-team"),
    "validator_1_if_basis": ("valuation", "sec-val-if-basis"),
    "validator_2_etf_flow": ("valuation", "sec-val-etf-flow"),
    "validator_3_hk_trend": ("valuation", "sec-val-hk-trend"),
}


def build_plain_checkup_items(
    snapshot: CheckupSnapshot,
    *,
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    nt_row: dict[str, Any] | None,
    latest_if_rows: list[dict[str, Any]],
    etf_row: dict[str, Any] | None,
    hk_row: dict[str, Any] | None,
    l2_proximity: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """将 6 项中长期体检转为通俗易懂的大白话表格行（严格保持 0 打分，附带清晰语义标签与变盘进度）。"""
    rating_hint = {
        "偏高": "偏贵 / 偏热",
        "中性": "正常中间",
        "偏低": "偏便宜 / 偏弱",
        "N/A": "暂无数据",
    }
    prox_by_key: dict[str, dict[str, Any]] = {
        str(r["key"]): r for r in (l2_proximity or {}).get("rows", []) if r.get("key")
    }
    preferred_if = [
        r
        for r in latest_if_rows
        if r["contract_role"] in ("near_2", "quarter_1", "quarter_2")
        and r["annualized_discount_rate"] is not None
    ] or [r for r in latest_if_rows if r["annualized_discount_rate"] is not None]

    meta_map: dict[str, tuple[str, str, str]] = {
        "anchor_1_valuation": ("A 股整体贵不贵", "A股整体估值", "全市场市值与市盈率"),
        "anchor_2_erp": ("股票比国债划算多少", "股债性价比", "盈利回报减10年国债利率"),
        "anchor_3_national_team": ("国家队近期动向", "国家队持股", "中央汇金+中证金融季报股数"),
        "validator_1_if_basis": ("股指期货情绪", "股指期货情绪", "沪深 300 期货折价/溢价"),
        "validator_2_etf_flow": ("大资金宽基 ETF 流向", "宽基ETF资金", "19 只主流宽基 ETF 申赎份额"),
        "validator_3_hk_trend": ("港股风向标强不强", "港股风向标", "恒生指数与恒生科技均线趋势"),
    }

    rows: list[dict[str, Any]] = []
    for it in snapshot.items:
        title, short_name, sub = meta_map.get(it.key, (it.name, it.name, ""))
        plain_text = it.summary
        compact_reading = it.summary

        item_hint = rating_hint.get(it.rating, "")
        sem_map = CHECKUP_SEMANTIC_META.get(it.key, {})
        sem_label, sem_badge_cls = sem_map.get(it.rating, (item_hint or it.rating, "badge-na"))

        if it.rating == "N/A":
            if it.key == "anchor_3_national_team" and nt_row and nt_row.get("coverage_drop_warning"):
                rp = nt_row.get("report_period", "")
                tot = nt_row.get("total_shares_yi", "")
                cnt = nt_row.get("total_stock_count")
                cnt_s = f"仅余 {cnt} 条" if cnt is not None else "大幅减少"
                item_hint = "样本骤降·待核实"
                sem_label, sem_badge_cls = "样本断层·暂弃", "badge-na"
                compact_reading = f"季报样本{cnt_s}，暂不计入 · 当前看宽基 ETF 替代"
                plain_text = (
                    f"截至 {rp} 季报，前十大股东口径{cnt_s}记录（较近一年峰值大幅减少，余下以四大行等长期控股仓为主，"
                    f"合计 {tot}），存在样本断层，暂不计入有效结论（建议结合宽基 ETF 申赎与下期季报交叉核实）。"
                )
            else:
                compact_reading = "暂无数据，同步更新后自动显示"
                plain_text = "目前还没有这项数据，同步更新后会自动显示。"
        elif it.key == "anchor_1_valuation" and val_row:
            mg = val_row.get("mktcap_to_gdp")
            mg_p10 = val_row.get("mktcap_to_gdp_pct_10y")
            pe_eq = val_row.get("full_a_pe_equal")
            pe_eq_p10 = val_row.get("full_a_pe_equal_pct_10y")
            pe_med = val_row.get("full_a_pe_median")
            pe_med_p10 = val_row.get("full_a_pe_median_pct_10y")
            parts = []
            c_parts = []
            if mg is not None and mg_p10 is not None:
                parts.append(f"股市总市值占 GDP 为 {mg*100:.1f}%（处于近 10 年 {mg_p10*100:.0f}% 位置）")
                c_parts.append(f"市值/GDP 近10年 {mg_p10*100:.0f}%")
            if pe_eq is not None and pe_eq_p10 is not None:
                parts.append(f"全市场平均市盈率 {pe_eq:.1f} 倍（近 10 年 {pe_eq_p10*100:.0f}% 位置）")
                c_parts.append(f"等权 PE {pe_eq_p10*100:.0f}%")
            if pe_med is not None and pe_med_p10 is not None:
                parts.append(f"普通个股中位数市盈率 {pe_med:.1f} 倍（近 10 年 {pe_med_p10*100:.0f}% 位置）")
                c_parts.append(f"普通股中位 {pe_med_p10*100:.0f}%")
            verdict = {
                "偏高": "整体估值偏贵。",
                "偏低": "整体估值偏便宜。",
                "中性": "整体处在历史中间位置，不贵也不算特别便宜。",
            }.get(it.rating, "")
            plain_text = "；".join(parts) + ("。" + verdict if parts else verdict)
            compact_reading = " · ".join(c_parts) if c_parts else verdict

        elif it.key == "anchor_2_erp" and erp_row and erp_row.get("erp_pct") is not None:
            erp_v = float(erp_row["erp_pct"])
            ey_v = erp_row.get("earnings_yield_pct")
            cgb_v = erp_row.get("cn_10y_cgb_pct")
            ey_c = float(erp_row.get("ey_contribution_pp") or 0.0)
            bd_c = float(erp_row.get("bond_contribution_pp") or 0.0)
            denom_share = (abs(bd_c) / (abs(ey_c) + abs(bd_c)) * 100.0) if (abs(ey_c) + abs(bd_c)) > 1e-6 else 0.0
            if ey_v is not None and cgb_v is not None:
                base_s = f"股票盈利回报（1÷市盈率）{float(ey_v):.2f}%，减去 10 年国债利率 {float(cgb_v):.2f}%，买股票比买国债每年多赚 {erp_v:.2f}%"
            else:
                base_s = f"买股票比买 10 年国债每年多赚 {erp_v:.2f}%"
            pos_s = {
                "偏低": "，已高于历史极端线（相对国债很划算）",
                "偏高": "，已低于历史极端线（相对国债不划算）",
                "中性": "，处在近 10 年正常波动区间内",
            }.get(it.rating, "")
            driver_s = ""
            if str(erp_row.get("dominant_driver")) == "bond_yield":
                driver_s = f"。注意：当前高出 10 年均值主要靠国债利率走低撑着（占 {denom_share:.0f}%），并非股票本身大跌或盈利大涨。"
                compact_reading = f"股票比国债多赚 {erp_v:.2f}%（约 {denom_share:.0f}% 靠低利率撑起）"
            elif str(erp_row.get("dominant_driver")) == "earnings_yield":
                driver_s = "。当前性价比主要由股票盈利回报本身驱动。"
                compact_reading = f"股票比国债多赚 {erp_v:.2f}%（盈利回报主导）"
            else:
                driver_s = "。"
                compact_reading = f"股票比国债多赚 {erp_v:.2f}%"
            plain_text = base_s + pos_s + driver_s

        elif it.key == "anchor_3_national_team" and nt_row:
            rp = nt_row.get("report_period", "")
            tot = nt_row.get("total_shares_yi", "")
            qoq = nt_row.get("common_shares_qoq_pct")
            y4 = nt_row.get("common_shares_4q_pct")
            qoq_s = f"{float(qoq):+.2f}%" if qoq is not None else "暂无"
            y4_s = f"，近一年累计变动 {float(y4):+.2f}%" if y4 is not None else ""
            verdict = {
                "偏低": "连续多季明显加仓托底。",
                "偏高": "连续多季明显减仓退出。",
                "中性": "持股数量总体稳定，没有连续加减仓动作。",
            }.get(it.rating, "")
            plain_text = f"截至 {rp} 季报，合计持股 {tot}；对比同一批股票，单季股数变动 {qoq_s}{y4_s}。{verdict}（按股数统计，不受股价涨跌影响）"
            compact_reading = f"单季股数 {qoq_s}（{rp} 季报，合计 {tot}）"

        elif it.key == "validator_1_if_basis" and preferred_if:
            p0 = preferred_if[0]
            ann0 = float(p0["annualized_discount_rate"]) * 100.0
            role0 = translate_contract_role(p0["contract_role"])
            dte0 = p0.get("dte_calendar_days")
            dir0 = f"年化折价 {ann0:.2f}%" if ann0 >= 0 else f"年化溢价 {abs(ann0):.2f}%"
            extra = ""
            if len(preferred_if) >= 2:
                p1 = preferred_if[1]
                ann1 = float(p1["annualized_discount_rate"]) * 100.0
                role1 = translate_contract_role(p1["contract_role"])
                dir1 = f"年化折价 {ann1:.2f}%" if ann1 >= 0 else f"年化溢价 {abs(ann1):.2f}%"
                extra = f"，{role1}{dir1}"
            div_s = "当前正处 5–8 月上市公司分红季，期货折价会偏高。" if p0.get("is_dividend_season") else ""
            verdict = {
                "偏低": "期货大幅折价，说明机构对冲/避险情绪很重，偏悲观。",
                "偏高": "期货出现明显溢价，说明短期看涨情绪偏热。",
                "中性": "处于正常折溢价区间，有一定套保压制但未到极端悲观。",
            }.get(it.rating, "")
            dte_txt = f"（{dte0} 天后到期）" if dte0 is not None else ""
            plain_text = f"{role0}{dte_txt}{dir0}{extra}。{div_s}{verdict}"
            compact_reading = f"{role0}{dir0}" + ("（分红季）" if p0.get("is_dividend_season") else "")

        elif it.key == "validator_2_etf_flow" and etf_row:
            r_val = etf_row.get("rate_20d_smooth")
            if r_val is None or pd.isna(r_val):
                r_val = etf_row.get("rate_5d_smooth")
            win_d = int(etf_row.get("smooth_window") or 5)
            act = etf_row.get("active_etf_count", 0)
            pool = etf_row.get("pool_size", 19)
            if r_val is not None:
                rv = float(r_val) * 100.0
                flow_word = "净流入" if rv >= 0 else "净流出"
                rate_s = f"近 {win_d} 天宽基 ETF 真实份额{flow_word} {abs(rv):.2f}%（统计 {act}/{pool} 只）"
                compact_reading = f"近 {win_d} 日真实份额{flow_word} {abs(rv):.2f}%（{act}/{pool} 只）"
            else:
                rate_s = f"统计 {act}/{pool} 只主流宽基 ETF"
                compact_reading = rate_s
            verdict = {
                "偏低": "资金大幅逆势申购抄底，常见于市场偏低区间。",
                "偏高": "资金大幅赎回撤离，常见于市场偏热区间。",
                "中性": "资金进出幅度在正常范围内，没有极端抄底或撤离（按真实份额算，已剔除拆分干扰）。",
            }.get(it.rating, "")
            plain_text = f"{rate_s}。{verdict}"

        elif it.key == "validator_3_hk_trend" and hk_row:
            hc = hk_row.get("hsi_close")
            hm = hk_row.get("hsi_ma60")
            tc = hk_row.get("hstech_close")
            tm = hk_row.get("hstech_ma60")
            hs_cn = HK_STRUCT_PLAIN_MAP.get(str(hk_row.get("hsi_structure")), "")
            ht_cn = HK_STRUCT_PLAIN_MAP.get(str(hk_row.get("hstech_structure")), "")
            parts = []
            c_parts = []
            if hc is not None:
                gap_v = ((hc / hm - 1) * 100) if hm else None
                gap = f"（{'高于' if hc >= hm else '低于'}60日均线 {abs(gap_v):.1f}%）" if gap_v is not None else ""
                parts.append(f"恒生指数 {hc:,.0f} 点{gap}，{hs_cn}")
                if gap_v is not None:
                    c_parts.append(f"恒指 {gap_v:+.1f}% 距60日线")
            if tc is not None:
                gap_v = ((tc / tm - 1) * 100) if tm else None
                gap = f"（{'高于' if tc >= tm else '低于'}60日均线 {abs(gap_v):.1f}%）" if gap_v is not None else ""
                parts.append(f"恒生科技 {tc:,.0f} 点{gap}，{ht_cn}")
                if gap_v is not None:
                    c_parts.append(f"恒科 {gap_v:+.1f}% 距60日线")
            verdict = {
                "偏低": "港股走势偏弱，说明海外和港股资金风险偏好谨慎。",
                "偏高": "港股处于多头偏强趋势，外部风险偏好较积极。",
                "中性": "港股处于震荡整理期，外部情绪中性。",
            }.get(it.rating, "")
            plain_text = "；".join(parts) + ("。" + verdict if parts else verdict)
            compact_reading = " · ".join(c_parts) if c_parts else verdict

        prox_row = prox_by_key.get(it.key)
        closeness = str(prox_row.get("closeness") or "na") if prox_row else "na"
        closeness_pct = {"near": 84, "mid": 56, "far": 26}.get(closeness, 0)
        if it.rating in ("偏高", "偏低"):
            closeness_pct = 94
        elif it.rating == "N/A":
            closeness_pct = 0
        jump_tab, jump_anchor = CHECKUP_JUMP_MAP.get(it.key, ("valuation", "sec-val-dispersion"))

        rows.append(
            {
                "key": it.key,
                "name": title,
                "short_name": short_name,
                "sub_desc": sub,
                "rating": it.rating,
                "rating_hint": item_hint,
                "semantic_label": sem_label,
                "semantic_badge_class": sem_badge_cls,
                "compact_reading": compact_reading,
                "summary": plain_text,
                "as_of_date": it.as_of_date.isoformat() if it.as_of_date else "—",
                "phase_pending": it.rating == "N/A",
                "closeness": closeness,
                "closeness_pct": closeness_pct,
                "proximity_note": str(prox_row["distance"]) if prox_row and prox_row.get("distance") else "",
                "threshold_note": str(prox_row["threshold"]) if prox_row and prox_row.get("threshold") else "",
                "jump_tab": jump_tab,
                "jump_anchor": jump_anchor,
            }
        )
    return rows


def build_plain_macro_points(l1_data: dict[str, Any] | None, l1_raw: dict[str, Any] | None) -> list[dict[str, str]]:
    """生成资金面与宏观环境的 3 条通俗白话说明（替代底层英文枚举 rationale）。"""
    if not l1_data or not l1_raw:
        return []

    points: list[dict[str, str]] = []

    # 1. 大盘估值与国债利率
    pe_val = l1_raw.get("hs300_pe")
    pe_p10 = l1_raw.get("hs300_pe_pct_10y")
    cgb = l1_raw.get("cn_10y_cgb")
    trend_raw = l1_raw.get("cn_10y_trend_60d", "na")
    trend_word = {"down": "继续走低", "up": "有所抬升", "flat": "保持平稳"}.get(str(trend_raw), "暂无趋势")
    pe_pos = "处于近 10 年偏高位置" if (pe_p10 is not None and pe_p10 >= 0.70) else (
        "处于近 10 年偏低位置" if (pe_p10 is not None and pe_p10 <= 0.30) else "处于近 10 年中等位置"
    )
    if pe_val is not None and cgb is not None:
        if pe_p10 is not None and pe_p10 >= 0.70 and trend_raw == "down":
            note = "虽然利率走低原本利好股市，但大盘估值已经不便宜，低利率的拉动效果容易钝化。"
        elif pe_p10 is not None and pe_p10 <= 0.35 and trend_raw in ("down", "flat"):
            note = "低估值叠加低利率，对中长期股市环境比较友好。"
        elif trend_raw == "up":
            note = "无风险利率回升，对高估值资产会形成一定压制。"
        else:
            note = "大盘估值与无风险利率大体匹配，环境居中。"
        p10_txt = f"（近 10 年 {pe_p10*100:.1f}% 位置，{pe_pos}）" if pe_p10 is not None else ""
        points.append(
            {
                "title": "大盘估值与国债利率",
                "text": f"沪深 300 市盈率 {pe_val:.2f} 倍{p10_txt}；10 年国债利率 {cgb:.2f}%，近 3 个月{trend_word}。{note}",
            }
        )

    # 2. 银行间资金松紧
    dr = l1_raw.get("dr007")
    sp_bp = l1_raw.get("dr007_spread_bp")
    touches = l1_raw.get("corridor_ceiling_touch_20d")
    if dr is not None:
        sp_txt = ""
        if sp_bp is not None:
            sp_pct = sp_bp / 100.0
            if abs(sp_pct) < 0.01:
                sp_txt = "，与央行基准基本持平"
            elif sp_pct > 0:
                sp_txt = f"，比央行政策基准（{l1_data['omo_anchor']}）高 {sp_pct:.2f}%"
            else:
                sp_txt = f"，比央行政策基准（{l1_data['omo_anchor']}）低 {abs(sp_pct):.2f}%"
        touch_txt = (
            "近一个月没有触碰过资金紧张上限"
            if (touches is not None and touches == 0)
            else (f"近一个月触及资金偏紧上限 {touches} 次" if touches is not None else "")
        )
        omo_txt = f"，近 5 天央行公开市场净投放 {l1_data['omo_net_5d']}" if l1_data.get("omo_net_5d") not in (None, "N/A") else ""
        points.append(
            {
                "title": "银行间借钱松不松",
                "text": f"银行间 7 天借款利率为 {dr:.2f}%{sp_txt}。{touch_txt}{omo_txt}，整体资金面{'偏紧' if l1_data['overall_regime'] == '偏紧' else '偏宽松' if l1_data['overall_regime'] == '偏松' else '总体平稳、不松不紧'}。",
            }
        )

    # 3. 中美利差与汇率
    cn_us = l1_raw.get("cn_us_10y_spread_bp")
    fx = l1_raw.get("usdcnh")
    hibor = l1_raw.get("cnh_hibor_1w")
    if cn_us is not None and fx is not None:
        gap_pct = abs(cn_us) / 100.0
        gap_desc = f"中国 10 年国债利率比美国低 {gap_pct:.2f}%" if cn_us < 0 else f"中国 10 年国债利率比美国高 {gap_pct:.2f}%"
        hibor_desc = f"，香港离岸人民币 1 周拆借利率 {hibor:.2f}%（{'资金宽松' if hibor <= 3.0 else '资金偏紧'}）" if hibor is not None else ""
        if l1_data.get("fx_regime_shift"):
            fx_note = "虽然中美利差倒挂很深，但人民币汇率依然坚挺，背后主要是出口顺差和企业结汇支撑——老经验（利差倒挂就看空汇率）目前并不适用。"
        else:
            fx_note = "外部汇率与利差处于常规联动区间。"
        points.append(
            {
                "title": "中美利差与人民币汇率",
                "text": f"{gap_desc}，离岸人民币汇率在 {fx:.4f} 附近{hibor_desc}。{fx_note}",
            }
        )

    return points


def build_plain_audit_memo(
    snapshot: CheckupSnapshot,
    checkup_plain_items: list[dict[str, Any]],
    *,
    is_committed: bool,
    created_date: str,
    horizon_days_max: int = 180,
) -> dict[str, Any]:
    """将四句话观察记录转为通俗易懂的「本期观察纪要」。"""
    plain_consensus, badge_cls = CONSENSUS_PLAIN_MAP.get(snapshot.consensus_status, (snapshot.consensus_status, "badge-na"))

    if snapshot.consensus_status == "仅观察(覆盖不足)":
        s_status = f"目前有效指标仅 {snapshot.valid_count}/6 项（不足 4 项），数据还不完整，暂不下结论、先继续观察。"
    elif snapshot.consensus_status == "分歧":
        s_status = f"6 项中长期指标方向不统一（偏低 {snapshot.low_count} 项 / 正常 {snapshot.neutral_count} 项 / 偏高 {snapshot.high_count} 项），暂时没有形成一边倒的趋势。"
    else:
        s_status = (
            f"6 项中长期指标已形成共识：整体「{plain_consensus}」（偏低 {snapshot.low_count} 项 / "
            f"正常 {snapshot.neutral_count} 项 / 偏高 {snapshot.high_count} 项）。这只说明当前市场所处的位置，不代表买卖指令。"
        )

    s_horizon = f"适用中期视角（约 2–3 个月，最长观察期不超过 {horizon_days_max} 天），用来把握市场大位置，不预测短期涨跌点位。"

    grouped: dict[str, list[str]] = {"偏低": [], "中性": [], "偏高": [], "N/A": []}
    for it in checkup_plain_items:
        grouped.setdefault(it["rating"], []).append(it.get("short_name", it["name"]))
    ev_parts = []
    if grouped["偏低"]:
        ev_parts.append(f"偏低/偏弱：{'、'.join(grouped['偏低'])}")
    if grouped["中性"]:
        ev_parts.append(f"正常中间：{'、'.join(grouped['中性'])}")
    if grouped["偏高"]:
        ev_parts.append(f"偏高/偏贵：{'、'.join(grouped['偏高'])}")
    if grouped["N/A"]:
        ev_parts.append(f"暂无数据：{'、'.join(grouped['N/A'])}")
    s_evidence = "；".join(ev_parts) + "。"

    if snapshot.consensus_status in ("仅观察(覆盖不足)", "分歧"):
        cond_1 = "数据更新后至少有 4 项指标指向同一方向"
    else:
        cond_1 = f"同方向指标跌破 4 项、打破当前「{plain_consensus}」格局"
    s_invalidation = f"如果出现以下任一情况，这份结论会自动失效并需重评：① {cond_1}；② 任意一项指标更新后评级发生变化；③ 超过 {horizon_days_max} 天最长观察期。"

    return {
        "is_committed": is_committed,
        "created_date": created_date,
        "status_label": plain_consensus,
        "status_badge_class": badge_cls,
        "rows": [
            {"label": "当前结论", "text": s_status},
            {"label": "适用周期", "text": s_horizon},
            {"label": "判断依据", "text": s_evidence},
            {"label": "何时重评", "text": s_invalidation},
        ],
    }


def build_plain_tape_sentence(
    panel_latest: dict[str, Any] | None,
    *,
    report_date: date | None = None,
) -> str:
    """用一句话大白话概括当日短期盘面（涨跌家数、成交冷热、大小盘分化）。"""
    if not panel_latest:
        return "暂时没有最新的每日盘面数据。"
    dt = panel_latest["trade_date"]
    n_up = panel_latest["n_up"]
    n_down = panel_latest["n_down"]
    br_pct = panel_latest["breadth_pct"]
    amt = panel_latest["total_amount_yi"]
    vol_desc = panel_latest["vol_compare_text"]
    regime_cn = panel_latest["regime_plain"]
    day_prefix = f"当日（{dt}）" if (report_date is not None and dt == report_date.isoformat()) else f"最近一个交易日（{dt}）"
    return (
        f"{day_prefix}有 {n_up:,} 只股票上涨、{n_down:,} 只下跌（上涨占比 {br_pct}），"
        f"两市成交 {amt:,.0f} 亿元（较近 20 天均量{vol_desc}），整体呈现「{regime_cn}」。"
    )


def build_plain_summary(
    *,
    l1_data: dict[str, Any] | None,
    l1_raw: dict[str, Any] | None,
    snapshot: CheckupSnapshot,
    checkup_plain_items: list[dict[str, Any]],
    l3_sh_summary: dict[str, Any] | None,
    l3_sh_raw: dict[str, Any] | None,
    l2_proximity: dict[str, Any],
    erp_latest: dict[str, Any] | None,
    report_date: date,
    l3_as_of: date | None,
    etf_latest: dict[str, Any] | None = None,
    etf_family_rows: list[dict[str, Any]] | None = None,
    is_historical: bool = False,
) -> dict[str, Any]:
    """生成首屏「今日核心结论总结」与三大通俗维度卡片（含分行要点 `lead_points`）。"""
    pos_label, pos_cls = CONSENSUS_PLAIN_MAP.get(snapshot.consensus_status, (snapshot.consensus_status, "badge-na"))
    fund_raw = l1_data["overall_regime"] if l1_data else "数据不足"
    fund_label, fund_cls = FUNDING_REGIME_PLAIN_MAP.get(fund_raw, (fund_raw, "badge-na"))
    etf_summary = _summarize_etf_flows_plain(etf_latest, etf_family_rows)

    # 短期盘面简短标签（区分普跌冰点 <=20% 与一般偏冷 <=35%）
    tape_label = "暂无盘面数据"
    tape_cls = "badge-na"
    tape_phrase = "盘面数据暂缺"
    day_word = "当日" if (l3_as_of is not None and l3_as_of == report_date) else "近期"
    if l3_sh_raw and l3_sh_raw.get("breadth") is not None:
        br = float(l3_sh_raw["breadth"])
        vr20 = l3_sh_raw.get("vol_ratio_20d")
        is_high_vol = vr20 is not None and float(vr20) >= 1.0
        is_low_vol = vr20 is not None and float(vr20) <= 0.90
        if br >= 0.80 and is_high_vol:
            tape_label, tape_cls = "放量全面普涨·极热", "badge-high"
            tape_phrase = f"{day_word}盘面放量普涨（{br * 100:.1f}% 个股上涨）"
        elif br >= 0.70 and is_high_vol:
            tape_label, tape_cls = "放量普涨·情绪热", "badge-high"
            tape_phrase = f"{day_word}盘面放量普涨、情绪偏热（{br * 100:.1f}% 上涨）"
        elif br >= 0.70:
            tape_label, tape_cls = "温和普涨·量偏轻", "badge-ok"
            tape_phrase = f"{day_word}多数股票上涨、但成交偏轻（{br * 100:.1f}% 上涨）"
        elif br <= 0.20 and is_high_vol:
            tape_label, tape_cls = "放量普跌·冰点", "badge-high"
            tape_phrase = f"{day_word}盘面放量普跌陷入冰点（仅 {br * 100:.1f}% 上涨）"
        elif br <= 0.20:
            tape_label, tape_cls = "缩量普跌·冰点", "badge-low"
            tape_phrase = f"{day_word}盘面跌入普跌冰点（仅 {br * 100:.1f}% 个股上涨）"
        elif br <= 0.35 and is_high_vol:
            tape_label, tape_cls = "放量回调·分歧大", "badge-high"
            tape_phrase = f"{day_word}盘面放量下跌、分歧偏大（{br * 100:.1f}% 上涨）"
        elif br <= 0.35:
            tape_label, tape_cls = "缩量偏冷·赚钱难", "badge-low"
            tape_phrase = f"{day_word}盘面缩量偏冷、赚钱效应较弱（{br * 100:.1f}% 上涨）"
        elif is_high_vol:
            tape_label, tape_cls = "放量分化·活跃", "badge-neutral"
            tape_phrase = f"{day_word}成交活跃、个股涨跌分化（{br * 100:.1f}% 上涨）"
        elif is_low_vol:
            tape_label, tape_cls = "缩量观望·分化", "badge-neutral"
            tape_phrase = f"{day_word}成交缩量、市场观望情绪较浓（{br * 100:.1f}% 上涨）"
        else:
            tape_label, tape_cls = "涨跌分化·平稳", "badge-neutral"
            tape_phrase = f"{day_word}盘面涨跌分化、交投平稳（{br * 100:.1f}% 上涨）"

    # 一句话总结论 + 结构化分行要点（每条对应一个核心维度，避免文字挤在一行）
    lead_points: list[dict[str, str]] = []
    if snapshot.valid_count < 4 and not l1_data and not l3_sh_summary:
        headline = (
            f"截至 {report_date}，市场数据尚不完整，暂无完整复盘结论。"
            if is_historical
            else "当前市场数据尚未同步完整，待更新后将自动生成完整结论。"
        )
        lead_paragraph = "目前本地数据库中尚无足够的行情与宏观指标记录。同步数据并重新计算后，本看板会自动汇总市场贵不贵、钱松不松、盘面热不热三大结论。"
        lead_points.append({"label": "数据提示", "tone": "na", "text": lead_paragraph})
    else:
        head_prefix = f"截至 {report_date}：" if is_historical else "当前市场"
        headline = f"{head_prefix}整体{pos_label}，资金面{fund_label}，{tape_phrase}。"
        lead_parts: list[str] = []
        if snapshot.valid_count >= 4:
            weak_names = [it.get("short_name", it["name"]) for it in checkup_plain_items if it["rating"] == "偏低"]
            high_names = [it.get("short_name", it["name"]) for it in checkup_plain_items if it["rating"] == "偏高"]
            detail_bits = []
            if weak_names:
                detail_bits.append(f"偏低/偏弱的是{'、'.join(weak_names)}")
            if high_names:
                detail_bits.append(f"偏高/偏贵的是{'、'.join(high_names)}")
            extra_s = f"（其中{'；'.join(detail_bits)}）" if detail_bits else ""
            if snapshot.consensus_status == "多数一致(中性)":
                meaning = "市场既不算极端便宜，也没有整体泡沫。"
            elif snapshot.consensus_status == "多数一致(偏低)":
                meaning = "多项中长期指标已落入历史偏低区间。"
            elif snapshot.consensus_status == "多数一致(偏高)":
                meaning = "多项中长期指标已处历史偏高区间，需留意风险。"
            else:
                meaning = "各项指标冷热不均，还没形成统一方向。"
            pos_sent = (
                f"6 项中长期体检中，{snapshot.neutral_count} 项在正常中间位置、{snapshot.low_count} 项偏低、"
                f"{snapshot.high_count} 项偏高{extra_s}，{meaning}"
            )
            lead_parts.append(pos_sent)
            lead_points.append({"label": "中长期位置", "tone": pos_cls, "text": pos_sent})
        else:
            pos_sent = f"中长期指标目前仅覆盖 {snapshot.valid_count}/6 项，暂不作整体高低定性。"
            lead_parts.append(pos_sent)
            lead_points.append({"label": "中长期位置", "tone": "badge-na", "text": pos_sent})

        if etf_summary and etf_summary.get("lead_sentence"):
            lead_parts.append(etf_summary["lead_sentence"])
            lead_points.append({"label": "宽基 ETF 资金", "tone": "badge-info", "text": etf_summary["lead_sentence"]})
        if l1_data and l1_raw:
            fund_sent = (
                f"资金方面，银行间借款利率（{l1_data['dr007']}）运行平稳，10 年国债利率为 {l1_data['cn_10y_cgb']}，"
                f"资金面已连续 {l1_data['regime_streak_days']} 天保持「{fund_label}」。"
            )
            lead_parts.append(fund_sent)
            lead_points.append({"label": "宏观资金面", "tone": fund_cls, "text": fund_sent})
        if l3_sh_summary and l3_sh_raw and l3_sh_raw.get("breadth") is not None:
            tape_day_txt = (
                f"当日（{l3_sh_summary['trade_date']}）"
                if l3_as_of == report_date
                else f"最近一个交易日（{l3_sh_summary['trade_date']}）"
            )
            tape_sent = (
                f"短期盘面上，{tape_day_txt}有 {l3_sh_summary['breadth_pct']} 的股票上涨，"
                f"两市成交 {l3_sh_summary['total_amount_yi']:,.0f} 亿元（较近 20 天均量{l3_sh_summary['vol_compare_text']}）。"
            )
            lead_parts.append(tape_sent)
            lead_points.append({"label": "短期盘面", "tone": tape_cls, "text": tape_sent})
        lead_paragraph = "\n".join(lead_parts)

    # 三大通俗维度卡片
    # Card 1: 市场贵不贵（中长期 6 项体检）
    pos_bullets: list[str] = []
    if snapshot.valid_count > 0:
        pos_bullets.append(
            f"6 项体检：{snapshot.neutral_count} 项正常、{snapshot.low_count} 项偏低、{snapshot.high_count} 项偏高（不打分）"
        )
        if etf_summary and etf_summary.get("pillar_bullet"):
            pos_bullets.append(etf_summary["pillar_bullet"])
        elif erp_latest:
            pos_bullets.append(f"股票比 10 年国债多赚 {erp_latest['erp_pct']}（处在历史正常区间）")
        near_rows = [r for r in l2_proximity.get("rows", []) if r.get("closeness") == "near"]
        if near_rows:
            pos_bullets.append(f"临近变盘提醒：{near_rows[0]['name']}最接近门槛")
        else:
            weak_names = [it.get("short_name", it["name"]) for it in checkup_plain_items if it["rating"] == "偏低"]
            if weak_names:
                pos_bullets.append(f"偏弱项：{'、'.join(weak_names)}")
    else:
        pos_bullets.append("尚未完成中长期 6 项指标计算")

    # Card 2: 钱松不松（资金与利率）
    fund_bullets: list[str] = []
    if l1_data and l1_raw:
        sp_bp = l1_raw.get("dr007_spread_bp")
        sp_desc = (
            f"比央行基准高 {sp_bp/100:.2f}%"
            if (sp_bp is not None and sp_bp > 0.5)
            else (f"比央行基准低 {abs(sp_bp)/100:.2f}%" if (sp_bp is not None and sp_bp < -0.5) else "贴近央行基准")
        )
        fund_bullets.append(f"银行间 7 天借款利率 {l1_data['dr007']}（{sp_desc}）")
        fund_bullets.append(f"10 年国债利率 {l1_data['cn_10y_cgb']}（近 1 月 {l1_data['cn10y_d20']}）")
        fund_bullets.append(f"大盘估值与利率：{l1_data['val_rate_plain_label']}")
    else:
        fund_bullets.append("尚未同步资金与利率数据")

    # Card 3: 盘面热不热（短期情绪）
    tape_bullets: list[str] = []
    if l3_sh_summary:
        tape_bullets.append(
            f"上涨股票占比 {l3_sh_summary['breadth_pct']}（{l3_sh_summary['n_up']:,} 涨 / {l3_sh_summary['n_down']:,} 跌）"
        )
        tape_bullets.append(
            f"沪深成交 {l3_sh_summary['total_amount_yi']:,.0f} 亿元（{l3_sh_summary['vol_compare_text']}）"
        )
        tape_bullets.append(f"资金结构：{l3_sh_summary['regime_plain']}")
    else:
        tape_bullets.append("尚未计算每日盘面涨跌与成交数据")

    pillars = [
        {
            "anchor": "#sec-position",
            "title": "市场贵不贵",
            "subtitle": "看中长期 2–6 个月大位置",
            "status_label": pos_label,
            "badge_class": pos_cls,
            "meta_pill": f"已检查 {snapshot.valid_count}/6 项",
            "bullets": pos_bullets,
        },
        {
            "anchor": "#sec-funding",
            "title": "钱松不松",
            "subtitle": "看利率、资金成本与汇率",
            "status_label": fund_label,
            "badge_class": fund_cls,
            "meta_pill": f"已持续 {l1_data['regime_streak_days']} 天" if l1_data else "待更新",
            "bullets": fund_bullets,
        },
        {
            "anchor": "#sec-tape",
            "title": "盘面热不热",
            "subtitle": "看近期涨跌、成交与期权",
            "status_label": tape_label,
            "badge_class": tape_cls,
            "meta_pill": f"数据日 {l3_sh_summary['trade_date']}" if l3_sh_summary else "待更新",
            "bullets": tape_bullets,
        },
    ]

    # 顶栏简洁数据新鲜度一句话
    if is_historical:
        if l3_as_of and l3_as_of < report_date:
            freshness_note = f"历史回看截点 {report_date}（当日个股盘面取至 {l3_as_of}，绝不含之后日期数据）"
        else:
            freshness_note = f"历史回看截点 {report_date}（全部结论与图表均严格还原至当日，不含未来数据）"
    elif l3_as_of and l3_as_of < report_date:
        freshness_note = f"核心数据截至 {report_date}（个股盘面数据截至上一交易日 {l3_as_of}）"
    else:
        freshness_note = f"各项市场数据已同步至 {report_date}"

    return {
        "headline": headline,
        "lead_paragraph": lead_paragraph,
        "lead_points": lead_points,
        "pillars": pillars,
        "freshness_note": freshness_note,
    }


# ----------------------------------------------------------------------
# 7. 过去 10 年历史统计基线装载（全中文大白话转译）
# ----------------------------------------------------------------------


def _fmt_ratio_pct(v: Any, signed: bool = True) -> str:
    if v is None or pd.isna(v):
        return "暂无"
    f = float(v) * 100.0
    return f"{f:+.2f}%" if signed else f"{f:.1f}%"


def load_research_baselines(
    cfg: AppConfig,
    *,
    l1_regime: str | None,
    snapshot: CheckupSnapshot,
    l3_sh_raw: dict[str, Any] | None,
) -> dict[str, Any]:
    """装载过去 10 年历史统计对照与 ETF 资金流数据清洗效果（缺失优雅降级）。"""
    out: dict[str, Any] = {
        "has_backtest": False,
        "l1_l2_rows": [],
        "l3_rows": [],
        "etf_cal_rows": [],
        "current_match_note": None,
    }

    plain_fund = FUNDING_REGIME_PLAIN_MAP.get(l1_regime or "", ("暂无", ""))[0]
    plain_pos = CONSENSUS_PLAIN_MAP.get(snapshot.consensus_status, (snapshot.consensus_status, ""))[0]

    match_ids: set[str] = set()
    if l1_regime == "偏松" and snapshot.consensus_status == "多数一致(偏低)":
        match_ids.update({"l1_loose_l2_strict_low", "l1_loose_l2_res_low"})
        out["current_match_note"] = "当前最接近历史「资金宽松 + 中长期多数偏便宜」情形"
    elif l1_regime == "偏松" and snapshot.low_count >= 2 and snapshot.high_count == 0:
        match_ids.add("l1_loose_l2_res_low")
        out["current_match_note"] = "当前最接近历史「资金宽松 + 多项指标偏便宜」情形"
    elif l1_regime == "偏松":
        match_ids.add("l1_loose_only")
        out["current_match_note"] = "当前对照历史「资金面宽松」平均表现"
    elif l1_regime == "偏紧" and snapshot.high_count >= 2 and snapshot.low_count == 0:
        match_ids.add("l1_tight_l2_res_high")
        out["current_match_note"] = "当前最接近历史「资金偏紧 + 多项指标偏贵」情形"
    elif l1_regime == "偏紧":
        match_ids.add("l1_tight_only")
        out["current_match_note"] = "当前对照历史「资金面偏紧」平均表现"
    else:
        match_ids.add("benchmark_unconditional")
        out["current_match_note"] = f"当前属于「{plain_fund} + {plain_pos}」，未到极端共振，参考过去 10 年平时平均表现"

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
                    raw_lbl = str(r.get("label", ""))
                    plain_lbl = BACKTEST_COHORT_PLAIN_MAP.get(cid, raw_lbl)
                    row_dict = {
                        "cohort_id": cid,
                        "category": cat,
                        "label": plain_lbl,
                        "days_ep": f"{int(r['signal_days'])}天 / {int(r['episodes'])}次" if pd.notna(r.get("signal_days")) else "—",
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
                        "mode_label": "剔除拆分干扰后（当前使用）" if mode == "cleaned" else "未剔除干扰（原始对照）",
                        "is_cleaned": mode == "cleaned",
                        "params": f"7大板块均衡 · 近{int(r['smooth_window'])}日平滑",
                        "upper_ep": f"{int(r['upper_days'])}天 / {int(r['upper_episodes'])}次",
                        "upper_60d": f"{_fmt_ratio_pct(r.get('upper_fwd_60d_mean'))}（胜率 {_fmt_ratio_pct(r.get('upper_fwd_60d_win_rate'), False)}）",
                        "lower_ep": f"{int(r['lower_days'])}天 / {int(r['lower_episodes'])}次",
                        "lower_60d": _fmt_ratio_pct(r.get("lower_fwd_60d_mean")),
                        "spread_60d": _fmt_ratio_pct(r.get("contrarian_spread_60d")),
                        "spread_120d": _fmt_ratio_pct(r.get("contrarian_spread_120d")),
                    }
                )
        except Exception:
            pass

    return out


# ----------------------------------------------------------------------
# 8. 今日总览 2.0：投资者决策备忘录（相位总判 + 边际变化 + 变盘开关 + B 档四情景）
# ----------------------------------------------------------------------


def _fmt_yi_or_wan_yi(amount_yi: float | None) -> str:
    if amount_yi is None or pd.isna(amount_yi) or amount_yi <= 0:
        return "—"
    if amount_yi >= 10000.0:
        return f"{amount_yi / 10000.0:.2f} 万亿"
    return f"{amount_yi:,.0f} 亿"


def _analyze_style_flow(
    etf_family_rows: list[dict[str, Any]] | None,
    l1_raw: dict[str, Any] | None,
    val_row: dict[str, Any] | None,
    l3_sh_raw: dict[str, Any] | None,
) -> dict[str, Any]:
    """综合 7 大宽基 ETF 流向、大小盘估值差与当日额价差，判定当前风格主线。"""
    fams = [r for r in (etf_family_rows or []) if r.get("rate_5d") is not None]
    large_keys = {"hs300", "sse50", "a500"}
    small_keys = {"csi500", "csi1000", "chinext", "star50"}

    large_fams = [r for r in fams if r.get("family") in large_keys]
    small_fams = [r for r in fams if r.get("family") in small_keys]
    large_avg = sum(float(r["rate_5d"]) for r in large_fams) / len(large_fams) if large_fams else 0.0
    small_avg = sum(float(r["rate_5d"]) for r in small_fams) / len(small_fams) if small_fams else 0.0

    top_in = sorted((r for r in fams if float(r["rate_5d"]) >= 0.01), key=lambda x: float(x["rate_5d"]), reverse=True)
    top_out = sorted((r for r in fams if float(r["rate_5d"]) <= -0.005), key=lambda x: float(x["rate_5d"]))

    hs300_p10 = l1_raw.get("hs300_pe_pct_10y") if l1_raw else None
    hs300_p5 = l1_raw.get("hs300_pe_pct_5y") if l1_raw else None
    med_p10 = val_row.get("full_a_pe_median_pct_10y") if val_row else None
    sp = l3_sh_raw.get("amount_price_spread") if l3_sh_raw else None

    val_gap_large_high = bool(
        (hs300_p10 is not None and med_p10 is not None and (hs300_p10 - med_p10) >= 0.25)
        or (hs300_p5 is not None and med_p10 is not None and hs300_p5 >= 0.70 and med_p10 <= 0.40)
    )

    if small_avg - large_avg >= 0.03 and small_avg >= 0.02:
        mode = "small_growth"
        headline_bit = "资金明显切向中小盘与成长"
        stance_label = "资金切向中小盘"
        stance_badge = "badge-info"
    elif large_avg - small_avg >= 0.03 and large_avg >= 0.02:
        mode = "large_bluechip"
        headline_bit = "大资金偏向大盘权重蓝筹"
        stance_label = "资金偏向大盘蓝筹"
        stance_badge = "badge-info"
    elif large_avg <= -0.02 and small_avg <= -0.02:
        mode = "broad_outflow"
        headline_bit = "主流宽基普遍小幅流出"
        stance_label = "宽基普遍偏流出"
        stance_badge = "badge-high"
    elif sp is not None and sp >= 0.08:
        mode = "tape_large_bias"
        headline_bit = "短线资金向大盘权重集中"
        stance_label = "短线偏大盘权重"
        stance_badge = "badge-neutral"
    elif sp is not None and sp <= -0.08:
        mode = "tape_small_bias"
        headline_bit = "盘面资金活跃在中小盘"
        stance_label = "盘面偏中小盘活跃"
        stance_badge = "badge-info"
    else:
        mode = "balanced"
        headline_bit = "大小盘风格相对均衡"
        stance_label = "大小盘相对均衡"
        stance_badge = "badge-neutral"

    return {
        "mode": mode,
        "headline_bit": headline_bit,
        "stance_label": stance_label,
        "stance_badge": stance_badge,
        "top_in": top_in,
        "top_out": top_out,
        "val_gap_large_high": val_gap_large_high,
        "hs300_p10": hs300_p10,
        "hs300_p5": hs300_p5,
        "med_p10": med_p10,
    }


def _classify_t_rhythm(
    l3_sh_raw: dict[str, Any] | None,
    l3_sh_summary: dict[str, Any] | None,
    phase_code: str,
) -> dict[str, Any]:
    """将当日盘面嵌套进中长期相位，输出控回撤与做 T 节奏定性（严禁买卖指令）。"""
    if not l3_sh_raw or not l3_sh_summary or l3_sh_raw.get("breadth") is None:
        return {
            "kind": "missing",
            "headline_bit": "盘面数据待同步",
            "layer_status": "盘面数据暂缺",
            "layer_tone": "badge-na",
            "layer_implication": "等待盘面数据更新",
            "stance_label": "等待盘面数据",
            "stance_badge": "badge-na",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }

    br = float(l3_sh_raw["breadth"])
    prev_br = l3_sh_raw.get("prev_breadth")
    br_d1 = l3_sh_raw.get("breadth_d1")
    sp = l3_sh_raw.get("amount_price_spread")
    vr20 = l3_sh_raw.get("vol_ratio_20d")
    amt_yi = l3_sh_raw.get("total_amount_yi")
    high_vol = vr20 is not None and float(vr20) >= 1.05
    low_vol = vr20 is not None and float(vr20) <= 0.92

    is_pulse_bounce = bool(
        br >= 0.72 and low_vol and prev_br is not None and float(prev_br) <= 0.45 and br_d1 is not None and float(br_d1) >= 0.25
    )
    is_fake_red = bool(
        sp is not None and float(sp) >= 0.10 and br <= 0.40 and vr20 is not None and float(vr20) >= 1.05
    )

    if is_fake_red:
        return {
            "kind": "fake_red",
            "headline_bit": "今日权重护盘个股失血，防“假红”错觉",
            "layer_status": f"权重假红（{br*100:.0f}% 涨 · 额价差 {sp*100:+.1f}%）",
            "layer_tone": "badge-high",
            "layer_implication": "指数掩护个股回调",
            "stance_label": "权重假红 · 防个股回撤",
            "stance_badge": "badge-high",
            "is_pulse_bounce": False,
            "is_fake_red": True,
        }
    if is_pulse_bounce:
        return {
            "kind": "pulse_bounce",
            "headline_bit": "今日属跌深后的缩量普反，别当成全面主升去追",
            "layer_status": f"缩量普反（{float(prev_br)*100:.0f}%→{br*100:.0f}% · 缩量）",
            "layer_tone": "badge-neutral",
            "layer_implication": "情绪单日修复，看明日放量",
            "stance_label": "缩量普反 · 忌次日追高",
            "stance_badge": "badge-neutral",
            "is_pulse_bounce": True,
            "is_fake_red": False,
        }
    if br >= 0.80 and high_vol:
        implication = "低位放量启动迹象" if phase_code in ("sweet_spot", "cheap_wait") else "短线过热，留意冲高分化"
        stance = "放量普涨 · 观察延续" if phase_code in ("sweet_spot", "cheap_wait") else "普涨偏热 · 防追高回踩"
        return {
            "kind": "hot_rally",
            "headline_bit": "今日放量普涨情绪偏热，注意节奏别上头追高",
            "layer_status": f"放量普涨（{br*100:.0f}% 涨 · {float(vr20):.2f}倍量）",
            "layer_tone": "badge-high",
            "layer_implication": implication,
            "stance_label": stance,
            "stance_badge": "badge-high" if phase_code not in ("sweet_spot", "cheap_wait") else "badge-ok",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    if br >= 0.72 and low_vol:
        return {
            "kind": "light_rally",
            "headline_bit": "今日缩量普涨、追高增量偏轻，警惕次日分化",
            "layer_status": f"缩量普涨（{br*100:.0f}% 涨 · {l3_sh_summary['vol_compare_text']}）",
            "layer_tone": "badge-neutral",
            "layer_implication": "涨面广但增量资金不足",
            "stance_label": "缩量普涨 · 看放量确认",
            "stance_badge": "badge-neutral",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    if br <= 0.20:
        implication = "极端情绪冰点，防恐慌杀跌" if phase_code != "overheat_danger" else "高位补跌冰点，先控回撤"
        return {
            "kind": "freeze",
            "headline_bit": "今日普跌进入情绪冰点，短线防恐慌误杀",
            "layer_status": f"普跌冰点（仅 {br*100:.0f}% 涨）",
            "layer_tone": "badge-info" if phase_code != "overheat_danger" else "badge-high",
            "layer_implication": implication,
            "stance_label": "情绪冰点 · 防恐慌杀跌",
            "stance_badge": "badge-info",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    if br <= 0.35 and high_vol:
        return {
            "kind": "vol_drop",
            "headline_bit": "今日放量回调、分歧加大，以控回撤为先",
            "layer_status": f"放量回调（{br*100:.0f}% 涨 · {float(vr20):.2f}倍量）",
            "layer_tone": "badge-high",
            "layer_implication": "筹码松动，切忌盲目接飞刀",
            "stance_label": "放量回调 · 控回撤优先",
            "stance_badge": "badge-high",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    if br <= 0.35:
        return {
            "kind": "cold_shrink",
            "headline_bit": "今日缩量偏冷、赚钱效应弱，减少频繁折腾",
            "layer_status": f"缩量偏冷（{br*100:.0f}% 涨 · {_fmt_yi_or_wan_yi(amt_yi)}）",
            "layer_tone": "badge-info",
            "layer_implication": "交投清淡，做 T 空间收窄",
            "stance_label": "缩量偏冷 · 少动多看",
            "stance_badge": "badge-info",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    if high_vol:
        return {
            "kind": "active_split",
            "headline_bit": "今日放量分化、结构活跃，重主线轻指数",
            "layer_status": f"放量分化（{br*100:.0f}% 涨 · {float(vr20):.2f}倍量）",
            "layer_tone": "badge-neutral",
            "layer_implication": "换手充分，结构机会为主",
            "stance_label": "放量分化 · 重结构轮动",
            "stance_badge": "badge-neutral",
            "is_pulse_bounce": False,
            "is_fake_red": False,
        }
    return {
        "kind": "calm_split",
        "headline_bit": "今日盘面温和分化、交投平稳，按既定纪律节奏应对",
        "layer_status": f"温和分化（{br*100:.0f}% 涨 · {l3_sh_summary['vol_compare_text']}）",
        "layer_tone": "badge-neutral",
        "layer_implication": "无极端脉冲，减少无效换手",
        "stance_label": "温和分化 · 减少无效做 T",
        "stance_badge": "badge-neutral",
        "is_pulse_bounce": False,
        "is_fake_red": False,
    }


def build_investor_briefing(
    *,
    l1_data: dict[str, Any] | None,
    l1_raw: dict[str, Any] | None,
    snapshot: CheckupSnapshot,
    checkup_plain_items: list[dict[str, Any]],
    l2_proximity: dict[str, Any],
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    nt_row: dict[str, Any] | None,
    if_primary: dict[str, Any] | None,
    etf_row: dict[str, Any] | None,
    etf_family_rows: list[dict[str, Any]] | None,
    hk_row: dict[str, Any] | None,
    l3_sh_summary: dict[str, Any] | None,
    l3_sh_raw: dict[str, Any] | None,
    pcr_latest_cards: list[dict[str, Any]] | None,
    audit_history_rows: list[dict[str, Any]] | None,
    research_baselines: dict[str, Any] | None,
    report_date: date,
    is_historical: bool = False,
) -> dict[str, Any]:
    """构建今日总览 2.0：面向中长线配置 + 偶尔轮动/控回撤/做 T 投资者的轻量决策备忘录（零打分、不做买卖指令）。"""
    l1_reg = str(l1_raw.get("overall_regime")) if l1_raw and l1_raw.get("overall_regime") else "数据不足"
    fund_label, fund_cls = FUNDING_REGIME_PLAIN_MAP.get(l1_reg, (l1_reg, "badge-na"))
    pos_label, pos_cls = CONSENSUS_PLAIN_MAP.get(snapshot.consensus_status, (snapshot.consensus_status, "badge-na"))

    # 1. 相位总定性（以 L1 + L2 为核心权重）
    if snapshot.valid_count < 4:
        phase_code = "insufficient"
        phase_tag = "数据待补齐 · 暂不下定论"
        phase_badge = "badge-na"
        phase_core_phrase = "中长期指标尚未补齐"
    elif l1_reg == "偏松" and (snapshot.consensus_status == "多数一致(偏低)" or (snapshot.low_count >= 2 and snapshot.high_count == 0)):
        phase_code = "sweet_spot"
        phase_tag = "高胜率左侧区 · 水位与位置共振"
        phase_badge = "badge-ok"
        phase_core_phrase = "资金偏松叠加多项指标偏低，进入高胜率左侧赔率区"
    elif snapshot.consensus_status == "多数一致(偏低)" or (snapshot.low_count >= 2 and snapshot.high_count == 0):
        phase_code = "cheap_wait"
        phase_tag = "偏低蓄势区 · 等资金面配合"
        phase_badge = "badge-low"
        phase_core_phrase = "多项中期指标已偏低，但宏观资金面尚未明显转松"
    elif l1_reg == "偏紧" and (snapshot.consensus_status == "多数一致(偏高)" or (snapshot.high_count >= 2 and snapshot.low_count == 0)):
        phase_code = "overheat_danger"
        phase_tag = "双紧警戒区 · 资金与估值同步承压"
        phase_badge = "badge-high"
        phase_core_phrase = "资金偏紧叠加多项指标偏贵，整体处于高风险防回撤区"
    elif snapshot.consensus_status == "多数一致(偏高)" or (snapshot.high_count >= 2 and snapshot.low_count == 0):
        phase_code = "high_caution"
        phase_tag = "高位警惕区 · 收缩进攻预期"
        phase_badge = "badge-high"
        phase_core_phrase = "中长期多项指标偏贵，大盘容错率收窄"
    elif snapshot.consensus_status == "分歧":
        phase_code = "divergent"
        phase_tag = "方向分歧期 · 多空信号拉扯"
        phase_badge = "badge-neutral"
        phase_core_phrase = "中长期冷热信号分化，暂未形成一边倒大趋势"
    else:
        phase_code = "neutral_chop"
        phase_tag = "常态拉锯期 · 中性噪音区"
        phase_badge = "badge-neutral"
        phase_core_phrase = "大盘在“抛硬币”的中间噪音区"

    style_info = _analyze_style_flow(etf_family_rows, l1_raw, val_row, l3_sh_raw)
    t_info = _classify_t_rhythm(l3_sh_raw, l3_sh_summary, phase_code)

    head_prefix = f"截至 {report_date}：" if is_historical else ""
    if phase_code == "insufficient" and not l1_data and not l3_sh_summary:
        headline = f"{head_prefix}市场数据尚未同步完整，待同步后自动生成相位结论与情景对照。"
    else:
        headline = f"{head_prefix}{phase_core_phrase}，{style_info['headline_bit']}；{t_info['headline_bit']}。"

    # 2. 提取 10 年历史赔率锚（优先匹配当前象限，附带高胜率共振对照）
    history_anchor: dict[str, Any] = {
        "available": False,
        "cohort_label": "",
        "win_rate_3m": "—",
        "mean_ret_3m": "—",
        "median_ret_3m": "—",
        "mean_mdd_3m": "—",
        "sample_note": "",
        "contrast_note": "",
        "jump_tab": "tape",
        "jump_anchor": "sec-tape-backtest",
    }
    bt_rows = (research_baselines or {}).get("l1_l2_rows") or []
    matched_bt = next((r for r in bt_rows if r.get("is_match")), None)
    sweet_bt = next((r for r in bt_rows if r.get("cohort_id") == "l1_loose_l2_res_low"), None)
    bench_bt = next((r for r in bt_rows if r.get("cohort_id") == "benchmark_unconditional"), None)
    if matched_bt:
        is_already_sweet = matched_bt.get("cohort_id") in ("l1_loose_l2_strict_low", "l1_loose_l2_res_low")
        if is_already_sweet and bench_bt:
            contrast = (
                f"显著优于平时 10 年均值（胜率 {bench_bt['h1_win']} / 后 3 月均值 {bench_bt['h1_mean']}），"
                "中长线赔率站在有利一侧"
            )
        elif sweet_bt:
            contrast = (
                f"对比历史高胜率共振区（资金偏松 + 多项偏低：后 3 月胜率 {sweet_bt['h1_win']} / "
                f"均值 {sweet_bt['h1_mean']}），当前尚非“闭眼捡肥肉”时刻"
            )
        else:
            contrast = "历史统计仅作赔率参照，不代表未来必然重复"
        history_anchor = {
            "available": True,
            "cohort_label": matched_bt["label"],
            "win_rate_3m": matched_bt["h1_win"],
            "mean_ret_3m": matched_bt["h1_mean"],
            "median_ret_3m": matched_bt["h1_median"],
            "mean_mdd_3m": matched_bt["h1_mdd"],
            "sample_note": matched_bt["days_ep"],
            "contrast_note": contrast,
            "jump_tab": "tape",
            "jump_anchor": "sec-tape-backtest",
        }

    # 一句话精炼解读
    if phase_code == "sweet_spot":
        one_liner = "宏观水位友好叠加中长期多项指标进入偏低区间，中长线赔率安全垫较厚，重点把握节奏与分批纪律。"
    elif phase_code == "overheat_danger":
        one_liner = "资金面收紧叠加中长期偏贵，市场容错率明显下降，重在控制回撤与防御泡沫回摆。"
    elif phase_code == "neutral_chop":
        one_liner = (
            "宏观与中长期均落在既不极端便宜、也无全面泡沫的中间区，指望大盘单边大行情的赔率不高，"
            "真正的看点在风格轮动与防范短线情绪误判。"
        )
    elif phase_code == "divergent":
        one_liner = "中长期各项指标冷热拉扯、尚未统一方向，适合重结构、轻指数，等待更多指标形成同向共识。"
    elif phase_code == "cheap_wait":
        one_liner = "中长期估值或资金已释放偏低信号，但宏观资金面尚未同步转松，适合耐心观察右侧确认与分批节奏。"
    elif phase_code == "high_caution":
        one_liner = "中长期估值位置偏高，安全垫变薄，新开进攻仓需提高标准、防止追高回撤。"
    else:
        one_liner = "基础数据仍在同步补齐阶段，待覆盖达到 4/6 项后将自动给出完整中期定性。"

    # 3. 三层嵌套进度条（宏观 → 中期 → 短线）
    streak_d = l1_data["regime_streak_days"] if l1_data else 0
    l1_imp = {
        "偏松": "分母友好，宏观环境偏顺风",
        "紧平衡": "既不踩刹车，也不猛放水",
        "偏紧": "资金偏紧，压制高估值容错率",
    }.get(l1_reg, "等待宏观利率数据更新")
    l1_strip_status = f"{fund_label}（持续 {streak_d} 天）" if l1_data else "暂无数据"

    na_cnt = snapshot.na_count
    l2_strip_status = (
        f"{pos_label}（{snapshot.valid_count}/6 有效）"
        if snapshot.valid_count > 0
        else "暂无体检数据"
    )
    l2_imp_map = {
        "sweet_spot": "赔率安全垫较厚，偏左侧友好",
        "cheap_wait": "位置偏低，等待资金面共振",
        "neutral_chop": "缺大安全垫，防中间区手痒",
        "divergent": "多空分歧，先重结构轻指数",
        "high_caution": "位置偏高，注意止盈防回撤",
        "overheat_danger": "高位承压，防御优先级最高",
        "insufficient": "覆盖不足 4 项，仅作观察",
    }
    layers = [
        {
            "step": "01",
            "horizon": "季 ~ 年 · 水池水位",
            "status": l1_strip_status,
            "tone": fund_cls,
            "implication": l1_imp,
            "jump_tab": "macro",
            "jump_anchor": "sec-macro-corridor",
        },
        {
            "step": "02",
            "horizon": "2 ~ 6 月 · 中期位置",
            "status": l2_strip_status,
            "tone": pos_cls,
            "implication": l2_imp_map.get(phase_code, "持续跟踪位置变化"),
            "jump_tab": "valuation",
            "jump_anchor": "sec-val-dispersion",
        },
        {
            "step": "03",
            "horizon": "几天 ~ 2 周 · 今日浪花",
            "status": t_info["layer_status"],
            "tone": t_info["layer_tone"],
            "implication": t_info["layer_implication"],
            "jump_tab": "tape",
            "jump_anchor": "sec-tape-breadth",
        },
    ]

    # 4. 昨日 -> 今日边际变化引擎（最多 3 条高信号变化）
    delta_events: list[dict[str, str]] = []
    report_dt_str = report_date.isoformat()

    if audit_history_rows:
        active_row = next((r for r in audit_history_rows if r.get("lifecycle_state") == "active"), None)
        flip_row = next(
            (
                r
                for r in audit_history_rows
                if r.get("lifecycle_state") == "invalidated"
                and "状态发生变化" in str(r.get("invalidation_reason") or "")
                and (
                    report_dt_str in str(r.get("invalidation_reason") or "")
                    or (active_row is not None and active_row.get("created_date") == report_dt_str)
                )
            ),
            None,
        )
        if active_row and active_row.get("created_date") == report_dt_str and flip_row:
            reason_txt = str(flip_row.get("invalidation_reason") or "")
            clean_title = reason_txt.replace("核心指标更新后状态发生变化：", "")
            flip_tab, flip_anc = "ops", "sec-ops-audit"
            if "股指期货" in clean_title:
                flip_tab, flip_anc = "valuation", "sec-val-if-basis"
                clean_title = clean_title.replace("偏低→正常", "情绪偏冷→情绪中性").replace("正常→偏低", "情绪中性→情绪偏冷")
            elif "宽基ETF" in clean_title:
                flip_tab, flip_anc = "valuation", "sec-val-etf-flow"
            elif "港股" in clean_title:
                flip_tab, flip_anc = "valuation", "sec-val-hk-trend"
                clean_title = clean_title.replace("偏低→正常", "外部偏冷→外部震荡").replace("正常→偏低", "外部震荡→外部偏冷")
            elif "估值" in clean_title:
                flip_tab, flip_anc = "valuation", "sec-val-dispersion"
            elif "股债" in clean_title:
                flip_tab, flip_anc = "valuation", "sec-val-erp-decomp"
            delta_events.append(
                {
                    "kind": "中期翻牌",
                    "tone": "badge-info",
                    "title": clean_title,
                    "detail": "已触发中长期观察纪要自动重评，建议留意该指标是否继续向同侧延伸。",
                    "jump_tab": flip_tab,
                    "jump_anchor": flip_anc,
                    "jump_label": "看变化图表",
                }
            )

    if l3_sh_raw and l3_sh_raw.get("breadth") is not None and l3_sh_raw.get("breadth_d1") is not None:
        br_now = float(l3_sh_raw["breadth"]) * 100.0
        br_prev = float(l3_sh_raw["prev_breadth"]) * 100.0 if l3_sh_raw.get("prev_breadth") is not None else None
        br_chg = float(l3_sh_raw["breadth_d1"]) * 100.0
        if abs(br_chg) >= 20.0 and br_prev is not None:
            amt_s = _fmt_yi_or_wan_yi(l3_sh_raw.get("total_amount_yi"))
            vol_cmp = l3_sh_summary["vol_compare_text"] if l3_sh_summary else ""
            if br_chg > 0:
                detail = f"两市成交 {amt_s}（较近 20 日均量{vol_cmp}），{'属缩量超跌修复，持续性待放量检验' if t_info['is_pulse_bounce'] else '短线情绪快速升温'}。"
            else:
                detail = f"两市成交 {amt_s}（较近 20 日均量{vol_cmp}），个股赚钱效应快速降温，短线注意防回撤。"
            delta_events.append(
                {
                    "kind": "情绪剧震",
                    "tone": "badge-neutral" if br_chg > 0 else "badge-high",
                    "title": f"上涨广度单日{'跃升' if br_chg > 0 else '骤降'}：{br_prev:.1f}% → {br_now:.1f}%（{br_chg:+.1f}%）",
                    "detail": detail,
                    "jump_tab": "tape",
                    "jump_anchor": "sec-tape-breadth",
                    "jump_label": "看广度走势",
                }
            )

    pcr_io = next((p for p in (pcr_latest_cards or []) if p.get("variety_code") == "IO" and p.get("latest")), None)
    pcr_500 = next((p for p in (pcr_latest_cards or []) if p.get("variety_code") == "510500O" and p.get("latest")), None)
    pcr_note_bits: list[str] = []
    if pcr_io:
        lp = pcr_io["latest"]
        if lp.get("oi_pcr") is not None and lp.get("oi_pcr_ma5") is not None:
            diff_io = float(lp["oi_pcr"]) - float(lp["oi_pcr_ma5"])
            if diff_io >= 0.06:
                pcr_note_bits.append(f"300 股指期权持仓 PCR 升至 {lp['oi_pcr']:.2f}（高于 5 日均 {lp['oi_pcr_ma5']:.2f}），大盘防守情绪抬升")
            elif diff_io <= -0.06:
                pcr_note_bits.append(f"300 股指期权持仓 PCR 降至 {lp['oi_pcr']:.2f}（低于 5 日均 {lp['oi_pcr_ma5']:.2f}），大盘进攻意愿增强")
    if pcr_500:
        lp5 = pcr_500["latest"]
        if lp5.get("oi_pcr") is not None and lp5.get("oi_pcr_ma5") is not None:
            diff_500 = float(lp5["oi_pcr"]) - float(lp5["oi_pcr_ma5"])
            if diff_500 >= 0.06:
                pcr_note_bits.append(f"中证 500 期权持仓 PCR 升至 {lp5['oi_pcr']:.2f}（高于 5 日均 {lp5['oi_pcr_ma5']:.2f}）")

    if l3_sh_raw and l3_sh_raw.get("spread_d1") is not None and abs(float(l3_sh_raw["spread_d1"])) >= 0.08 and len(delta_events) < 3:
        sp_now = float(l3_sh_raw["amount_price_spread"]) * 100.0
        sp_chg = float(l3_sh_raw["spread_d1"]) * 100.0
        dir_txt = "大盘权重吸金增强" if sp_chg > 0 else "资金明显从权重切向中小盘"
        extra_pcr = f"；同时{pcr_note_bits[0]}。" if pcr_note_bits else "。"
        delta_events.append(
            {
                "kind": "风格切换",
                "tone": "badge-info",
                "title": f"大小盘额价差变至 {sp_now:+.1f}%（较前日 {sp_chg:+.1f}%）",
                "detail": f"{dir_txt}{extra_pcr}",
                "jump_tab": "tape",
                "jump_anchor": "sec-tape-pcr" if pcr_note_bits else "sec-tape-breadth",
                "jump_label": "看资金与期权",
            }
        )
    elif pcr_note_bits and len(delta_events) < 3:
        delta_events.append(
            {
                "kind": "期权情绪",
                "tone": "badge-info",
                "title": "期权持仓避险情绪出现偏离",
                "detail": "；".join(pcr_note_bits) + "。",
                "jump_tab": "tape",
                "jump_anchor": "sec-tape-pcr",
                "jump_label": "看期权 PCR",
            }
        )

    if l1_data and streak_d in (1, 2) and len(delta_events) < 3:
        delta_events.append(
            {
                "kind": "水位切换",
                "tone": fund_cls,
                "title": f"宏观资金面刚切入「{fund_label}」（第 {streak_d} 天）",
                "detail": f"银行间 7 天利率 {l1_data['dr007']}（政策基准 {l1_data['omo_anchor']}），关注能否持续稳住。",
                "jump_tab": "macro",
                "jump_anchor": "sec-macro-corridor",
                "jump_label": "看资金走廊",
            }
        )

    if not delta_events:
        delta_events.append(
            {
                "kind": "状态延续",
                "tone": "badge-na",
                "title": "较前一交易日无明显状态翻牌或情绪剧震",
                "detail": "宏观水位、中长期体检评级与短线盘面均延续前日节奏，按既有观察纪律执行即可。",
                "jump_tab": "ops",
                "jump_anchor": "sec-ops-audit",
                "jump_label": "看观察纪要",
            }
        )

    # 5. 下一步只盯这 3~4 个开关（If-Then 观察剧本）
    watch_triggers: list[dict[str, str]] = []
    avg20_yi = l3_sh_raw.get("avg_amount_20d_yi") if l3_sh_raw else None
    avg20_txt = _fmt_yi_or_wan_yi(avg20_yi) if avg20_yi else "近 20 日均量"

    if t_info["kind"] in ("pulse_bounce", "light_rally"):
        watch_triggers.append(
            {
                "badge": "明日做 T / 强弱",
                "tone": "badge-neutral",
                "condition": f"明日成交额放回 {avg20_txt}以上（量比 ≥1.0）且上涨广度守住 50%",
                "outcome": "放量企稳才算修复升级；若继续缩量且广度回落，冲高易转为分化回踩。",
                "jump_tab": "tape",
                "jump_anchor": "sec-tape-quadrant",
            }
        )
    elif t_info["kind"] == "fake_red":
        watch_triggers.append(
            {
                "badge": "防假红开关",
                "tone": "badge-high",
                "condition": "后续上涨广度能否回升至 50% 以上、额价差回落至 +5% 以内",
                "outcome": "若继续权重单拉、多数股下跌，个股回撤风险仍未释放完。",
                "jump_tab": "tape",
                "jump_anchor": "sec-tape-breadth",
            }
        )
    elif t_info["kind"] == "freeze":
        watch_triggers.append(
            {
                "badge": "冰点修复开关",
                "tone": "badge-info",
                "condition": "次日下跌家数显著收窄（上涨广度回到 40%+）且恐慌抛压衰减",
                "outcome": "情绪冰点后常伴短线反抽，但反抽持续性仍取决于中长期相位与量能。",
                "jump_tab": "tape",
                "jump_anchor": "sec-tape-quadrant",
            }
        )

    near_prox = [r for r in (l2_proximity or {}).get("rows", []) if r.get("closeness") == "near"]
    for nr in near_prox[:2]:
        k = str(nr.get("key") or "")
        j_tab, j_anc = CHECKUP_JUMP_MAP.get(k, ("valuation", "sec-val-dispersion"))
        dist_clean = str(nr.get("distance") or "")
        if k == "validator_1_if_basis":
            badge_s = "近情绪开关"
            tone_s = "badge-info"
            dist_clean = dist_clean.replace("「偏低」线", "「情绪偏冷」线").replace("「偏高」线", "「情绪偏热」线")
            outcome_s = "若破线切入「情绪偏冷」，将加剧中期信号分歧、压制大盘蓝筹表现。"
        elif k == "anchor_1_valuation":
            badge_s = "近估值警戒"
            tone_s = "badge-high" if "偏贵" in dist_clean else "badge-low"
            outcome_s = "若触及门槛，整体估值将切换区间，需相应调整中期攻守预期。"
        else:
            badge_s = "临近变盘线"
            tone_s = "badge-neutral"
            outcome_s = "一旦突破该门槛，中长期 6 项共识格局将发生切换。"
        watch_triggers.append(
            {
                "badge": badge_s,
                "tone": tone_s,
                "condition": f"「{nr['name']}」当前 {nr['current']}，{dist_clean}",
                "outcome": outcome_s,
                "jump_tab": j_tab,
                "jump_anchor": j_anc,
            }
        )

    if phase_code != "sweet_spot" and len(watch_triggers) < 4:
        omo_s = l1_data["omo_anchor"] if l1_data else "政策基准"
        sweet_desc = (
            f"历史 10 年共振后 3 月胜率 {sweet_bt['h1_win']}、均值 {sweet_bt['h1_mean']}"
            if sweet_bt
            else "中长线赔率与胜率会显著抬升"
        )
        watch_triggers.append(
            {
                "badge": "高胜率大机会开关",
                "tone": "badge-ok",
                "condition": f"资金面转「偏松」（DR007 贴近或低于 {omo_s}）+ 中长期至少 2 项落入便宜/抄底区且 0 项偏贵",
                "outcome": f"{sweet_desc}；该灯亮起前，机动资金不必急于打光。",
                "jump_tab": "macro",
                "jump_anchor": "sec-macro-corridor",
            }
        )
    watch_triggers = watch_triggers[:4]

    # 6. B 档 4 大投资者持仓情景对照卡
    scenario_cards: list[dict[str, Any]] = []

    alloc_stance_map = {
        "sweet_spot": ("左侧友好 · 赔率占优", "badge-ok"),
        "cheap_wait": ("位置偏低 · 耐心磨底", "badge-low"),
        "neutral_chop": ("中性拉锯 · 抛硬币区", "badge-neutral"),
        "divergent": ("信号分歧 · 控仓观望", "badge-neutral"),
        "high_caution": ("位置偏贵 · 防守优先", "badge-high"),
        "overheat_danger": ("双紧承压 · 严控回撤", "badge-high"),
        "insufficient": ("数据待补 · 暂不定性", "badge-na"),
    }
    a_lbl, a_cls = alloc_stance_map.get(phase_code, ("中性观察", "badge-neutral"))
    odds_txt = (
        f"过去 10 年同类状态后 3 月胜率 {history_anchor['win_rate_3m']}、均值 {history_anchor['mean_ret_3m']}、"
        f"平均最大回撤 {history_anchor['mean_mdd_3m']}"
        if history_anchor["available"]
        else "历史统计基线待同步"
    )
    if phase_code == "sweet_spot":
        a_sum = f"宏观水位偏松叠加多项中期指标落入偏低区（{odds_txt}），几周到 3 个月维度处于高赔率左侧区。"
        a_checks = [
            {"label": "底仓节奏", "text": "已有底仓重在拿稳抗波动，新增配置宜分批而非赌单日最低点。"},
            {"label": "防坑边界", "text": "左侧信号往往提前数月出现，不代表明天立刻拉升，预留磨底耐心。"},
        ]
    elif phase_code in ("overheat_danger", "high_caution"):
        a_sum = f"中长期估值与容错率已处偏贵区间（{odds_txt}），大盘向上赔率变薄、回撤敏感度上升。"
        a_checks = [
            {"label": "仓位纪律", "text": "几周到 3 个月维度宜把控回撤放在进攻前面，避免在偏贵区追高加仓。"},
            {"label": "盯盘重点", "text": "留意估值与资金面是否进一步收紧，一旦放量滞涨更要守住盈利垫。"},
        ]
    elif phase_code == "cheap_wait":
        a_sum = f"中长期已出现多项偏低/偏冷信号，但宏观资金面为「{fund_label}」尚未同步转松（{odds_txt}）。"
        a_checks = [
            {"label": "配置耐心", "text": "低位区性价比正在积累，但缺资金面催化时容易反复磨底，切忌一次性梭哈。"},
            {"label": "确认信号", "text": "重点盯银行间利率能否回落至央行基准附近，形成资金与位置共振。"},
        ]
    elif phase_code == "divergent":
        a_sum = f"中长期 6 项指标冷热不均（{snapshot.low_count} 偏低 / {snapshot.neutral_count} 正常 / {snapshot.high_count} 偏高），{odds_txt}。"
        a_checks = [
            {"label": "配置原则", "text": "方向未统一前重结构、轻指数，不押注单边大趋势。"},
            {"label": "重评门槛", "text": "等至少 4 项指标指向同一侧，再决定是否调整中长线仓位中枢。"},
        ]
    else:
        a_sum = f"资金面「{fund_label}」已持续 {streak_d} 天，中长期落入中性噪音区（{odds_txt}）——既无闭眼捡钱的安全垫，也无全面泡沫。"
        a_checks = [
            {"label": "底仓纪律", "text": "几周到 3 个月维度缺乏指数单边肥肉，合理底仓按纪律持有，不适合靠大盘赌方向。"},
            {"label": "防手痒", "text": "中间区橡皮筋松垮，频繁大换仓易被来回打脸，大动作等变盘开关亮灯。"},
        ]
    scenario_cards.append(
        {
            "id": "allocation",
            "icon": "compass",
            "role_title": "中长线底仓配置",
            "horizon_pill": "几周 ~ 3 个月",
            "stance_label": a_lbl,
            "stance_badge_class": a_cls,
            "summary": a_sum,
            "checklist": a_checks,
            "jump_tab": "tape" if history_anchor["available"] else "valuation",
            "jump_anchor": "sec-tape-backtest" if history_anchor["available"] else "sec-val-dispersion",
            "jump_label": "看 10 年历史赔率" if history_anchor["available"] else "看估值分布",
        }
    )

    top_in = style_info["top_in"]
    top_out = style_info["top_out"]
    in_desc = (
        "、".join(
            f"{r['label']}（1周 {float(r['rate_5d'])*100:+.1f}%"
            + (f" / 1月 {float(r['rate_20d'])*100:+.1f}%" if r.get("rate_20d") is not None else "")
            + "）"
            for r in top_in[:3]
        )
        if top_in
        else ""
    )
    out_desc = (
        "、".join(f"{r['label']}（1周 {float(r['rate_5d'])*100:+.1f}%）" for r in top_out[:2])
        if top_out
        else ""
    )
    val_split_txt = ""
    if style_info["val_gap_large_high"] and style_info["med_p10"] is not None:
        hs_ref_txt = (
            f"近 5 年 {style_info['hs300_p5']*100:.0f}%（近 10 年 {style_info['hs300_p10']*100:.0f}%）"
            if (style_info["hs300_p5"] is not None and style_info["hs300_p10"] is not None)
            else f"近 10 年 {style_info['hs300_p10']*100:.0f}%"
        )
        val_split_txt = f"普通个股中位数 PE 仅在近 10 年 {style_info['med_p10']*100:.0f}% 分位，明显低于沪深 300（{hs_ref_txt}）。"

    hk_weak = any(it["key"] == "validator_3_hk_trend" and it["rating"] == "偏低" for it in checkup_plain_items)
    if_ann_pp = (
        float(if_primary["annualized_discount_rate"]) * 100.0
        if (if_primary and if_primary.get("annualized_discount_rate") is not None)
        else None
    )
    bluechip_drag = []
    if hk_weak:
        bluechip_drag.append("港股仍在 60 日线下偏弱")
    if if_ann_pp is not None and if_ann_pp >= 5.0:
        bluechip_drag.append(f"IF 期货年化折价 {if_ann_pp:.2f}% 对冲压制仍在")

    if style_info["mode"] == "small_growth":
        r_sum = f"宽基 ETF 增量高度集中在 {in_desc}" + (f"，而 {out_desc} 偏流出。" if out_desc else "。")
        r_checks = [
            {
                "label": "中小盘 / 成长",
                "text": (val_split_txt + "大资金与盘面合力偏中小盘，轮动重心在此，但短线大涨后注意别追高。").strip(),
            },
            {
                "label": "大盘 / 蓝筹",
                "text": (
                    f"{'，且 '.join(bluechip_drag)}，大盘权重暂缺右侧共振，切忌只看沪深 300 指数误判全市场体感。"
                    if bluechip_drag
                    else "权重端资金暂未成为主线，更多扮演稳指数压舱石角色。"
                ),
            },
        ]
    elif style_info["mode"] == "large_bluechip":
        r_sum = f"宽基 ETF 资金明显偏向 {in_desc}" + (f"，{out_desc} 相对偏弱。" if out_desc else "。")
        r_checks = [
            {"label": "大盘 / 蓝筹", "text": "主流大资金承接集中在权重宽基，风格偏向大盘稳健方向。"},
            {"label": "中小盘 / 成长", "text": "资金虹吸效应下中小盘弹性受限，轮动时需警惕流动性抽血。"},
        ]
    else:
        r_sum = (
            f"宽基 ETF 动向：{in_desc or '各宽基进出相对均衡'}"
            + (f"；{out_desc} 小幅流出。" if out_desc else "。")
            + (f" {val_split_txt}" if val_split_txt else "")
        )
        r_checks = [
            {
                "label": "轮动观察",
                "text": "当前未见极端单边风格抱团，轮动更看板块自身位置与量能承接。",
            },
            {
                "label": "外部参照",
                "text": (
                    f"{'且'.join(bluechip_drag)}，留意大盘权重端情绪是否拖累整体节奏。"
                    if bluechip_drag
                    else "港股与期货未现明显拖累，大小盘可按估值位置均衡对照。"
                ),
            },
        ]
    scenario_cards.append(
        {
            "id": "rotation",
            "icon": "repeat",
            "role_title": "风格轮动视角",
            "horizon_pill": "大盘蓝筹 vs 中小盘",
            "stance_label": style_info["stance_label"],
            "stance_badge_class": style_info["stance_badge"],
            "summary": r_sum,
            "checklist": r_checks,
            "jump_tab": "valuation",
            "jump_anchor": "sec-val-etf-flow",
            "jump_label": "看 7 大 ETF 流向",
        }
    )

    if l3_sh_raw and l3_sh_summary and l3_sh_raw.get("breadth") is not None:
        br_p = float(l3_sh_raw["breadth"]) * 100.0
        prev_br_p = float(l3_sh_raw["prev_breadth"]) * 100.0 if l3_sh_raw.get("prev_breadth") is not None else None
        amt_s = _fmt_yi_or_wan_yi(l3_sh_raw.get("total_amount_yi"))
        vol_cmp = l3_sh_summary["vol_compare_text"]
        pcr_tail = pcr_note_bits[0] if pcr_note_bits else "300 与 500 期权避险情绪整体平稳"
        if t_info["kind"] == "pulse_bounce" and prev_br_p is not None:
            t_sum = f"昨日仅 {prev_br_p:.1f}% 个股上涨 → 今日缩量一步拉到 {br_p:.1f}% 普涨（成交 {amt_s}，{vol_cmp}），属中性大势下的单日超跌情绪脉冲。"
            t_checks = [
                {
                    "label": "做 T 节奏",
                    "text": f"警惕次日早盘情绪惯性追高；若明日未能放量回 {avg20_txt}以上，冲高更偏高抛控回撤、等分歧再低接。",
                },
                {"label": "防守温度", "text": f"{pcr_tail}，短线切忌把单日修复当成趋势反转。"},
            ]
        elif t_info["kind"] == "fake_red":
            t_sum = f"两市放量成交 {amt_s}（{vol_cmp}），但仅 {br_p:.1f}% 股票上涨，资金高度扎堆少数权重股护盘。"
            t_checks = [
                {"label": "控回撤", "text": "典型“指数好看、个股亏钱”格局，别被指数红盘迷惑去追高弱势题材。"},
                {"label": "做 T 边界", "text": "弱势个股承接差，做 T 宁可少做、降低接飞刀频率，等广度止跌再看。"},
            ]
        elif t_info["kind"] == "freeze":
            t_sum = f"全市场仅 {br_p:.1f}% 股票上涨（跌入 20% 冰点区），成交 {amt_s}（{vol_cmp}），短线情绪明显宣泄。"
            t_checks = [
                {"label": "防误杀", "text": "普跌冰点往往处于短线情绪末端，盲目跟风割在地板的赔率通常较差。"},
                {"label": "做 T 观察", "text": f"{pcr_tail}，可等次日抛压衰竭、广度企稳再看修复窗口。"},
            ]
        elif t_info["kind"] == "hot_rally":
            t_sum = f"两市放量普涨（{br_p:.1f}% 上涨，成交 {amt_s}、{vol_cmp}），短线交投热络、赚钱效应高。"
            t_checks = [
                {"label": "节奏控制", "text": "普涨高潮后次日极易前排分化，做 T 宜逢冲高兑现浮盈、不追一致性高点。"},
                {"label": "持续性检验", "text": f"{pcr_tail}，看后两日量能是否维持以确认行情级别。"},
            ]
        elif t_info["kind"] == "light_rally":
            t_sum = f"当日 {br_p:.1f}% 个股普涨，但两市成交仅 {amt_s}（{vol_cmp}），场外增量资金跟进有限。"
            t_checks = [
                {"label": "做 T 节奏", "text": f"无量普涨易出次日分化，明日先看能否放量回 {avg20_txt} 以上，不急于追涨。"},
                {"label": "期权对照", "text": f"{pcr_tail}。"},
            ]
        else:
            t_sum = f"当日 {br_p:.1f}% 股票上涨，两市成交 {amt_s}（{vol_cmp}），整体呈「{l3_sh_summary['regime_plain']}」。"
            t_checks = [
                {"label": "做 T 纪律", "text": "盘面未出极端情绪脉冲，振幅与容错率一般，减少为做 T 而做 T 的无效磨损。"},
                {"label": "防守温度", "text": f"{pcr_tail}。"},
            ]
    else:
        t_sum = "每日涨跌广度与成交数据尚未同步，暂无法评估短线做 T 与回撤节奏。"
        t_checks = [
            {"label": "等待同步", "text": "同步当日盘面与期权数据后自动更新短线节奏提示。"},
        ]
    scenario_cards.append(
        {
            "id": "t_rhythm",
            "icon": "shield",
            "role_title": "控回撤 & 做 T 节奏",
            "horizon_pill": "1 ~ 5 个交易日",
            "stance_label": t_info["stance_label"],
            "stance_badge_class": t_info["stance_badge"],
            "summary": t_sum,
            "checklist": t_checks,
            "jump_tab": "tape",
            "jump_anchor": "sec-tape-breadth",
            "jump_label": "看盘面与期权 PCR",
        }
    )

    trap_checks: list[dict[str, str]] = []
    if erp_row and str(erp_row.get("dominant_driver")) == "bond_yield":
        ey_c = float(erp_row.get("ey_contribution_pp") or 0.0)
        bd_c = float(erp_row.get("bond_contribution_pp") or 0.0)
        denom_pct = (abs(bd_c) / (abs(ey_c) + abs(bd_c)) * 100.0) if (abs(ey_c) + abs(bd_c)) > 1e-6 else 0.0
        cgb_v = erp_row.get("cn_10y_cgb_pct")
        cgb_s = f"{float(cgb_v):.2f}%" if cgb_v is not None else "低位"
        trap_checks.append(
            {
                "label": "防“伪便宜”错觉",
                "text": f"股票比国债多赚 {float(erp_row['erp_pct']):.2f}% 中约 {denom_pct:.0f}% 是国债利率跌到 {cgb_s} 撑出来的，企业盈利未贡献（{ey_c:+.2f}%）。",
            }
        )
    if nt_row and nt_row.get("coverage_drop_warning"):
        trap_checks.append(
            {
                "label": "国家队口径提示",
                "text": "最新季报前十大样本骤降已暂不计入体检，当前观察大资金护盘以 19 只宽基 ETF 份额为准。",
            }
        )
    if l1_data and l1_data.get("fx_regime_shift") and len(trap_checks) < 2:
        trap_checks.append(
            {
                "label": "防汇率老经验坑",
                "text": f"中美利差仍倒挂 {l1_data['cn_us_spread_pct']}，但人民币稳在 {l1_data['usdcnh']}（结汇支撑），勿机械按利差看空。",
            }
        )
    if len(trap_checks) < 2:
        trap_checks.append(
            {
                "label": "保留机动弹药",
                "text": "中长线大机会靠极端赔率，平时留足机动现金，等高胜率共振开关亮灯再逐步释放。",
            }
        )

    if phase_code == "sweet_spot":
        c_lbl, c_cls = "高胜率窗口 · 可分批观察", "badge-ok"
        c_sum = "当前已触发「资金偏松 + 多项中长期偏低」共振区，场外机动资金可对照自身仓位纪律分批规划，但忌预期次日立刻暴涨。"
        c_tab, c_anc, c_jlabel = "valuation", "sec-val-erp-decomp", "看股债与估值"
    elif phase_code in ("overheat_danger", "high_caution"):
        c_lbl, c_cls = "捂紧现金 · 严防追高", "badge-high"
        c_sum = "市场已进入高位警戒区，场外资金追高赔率极低，现金本身就是最好的防御筹码。"
        c_tab, c_anc, c_jlabel = "valuation", "sec-val-dispersion", "看估值水位"
    else:
        c_lbl, c_cls = (
            "耐心留弹 · 防低利率伪便宜"
            if (erp_row and str(erp_row.get("dominant_driver")) == "bond_yield")
            else "耐心留弹 · 等开关亮灯"
        ), "badge-neutral"
        sweet_hint = (
            f"历史高胜率肥肉区（后 3 月胜率 {sweet_bt['h1_win']} / 均值 {sweet_bt['h1_mean']}）尚未触发，"
            if sweet_bt
            else "高胜率共振区尚未触发，"
        )
        c_sum = f"{sweet_hint}场外机动现金不必急于打光，先守住纪律、避开当下数据错觉。"
        c_tab, c_anc, c_jlabel = (
            ("valuation", "sec-val-erp-decomp", "看股债利率拆解")
            if (erp_row and str(erp_row.get("dominant_driver")) == "bond_yield")
            else ("ops", "sec-ops-audit", "看四句话观察纪要")
        )

    scenario_cards.append(
        {
            "id": "cash_traps",
            "icon": "wallet",
            "role_title": "场外现金 & 避坑清单",
            "horizon_pill": "等大机会 · 防数据错觉",
            "stance_label": c_lbl,
            "stance_badge_class": c_cls,
            "summary": c_sum,
            "checklist": trap_checks[:2],
            "jump_tab": c_tab,
            "jump_anchor": c_anc,
            "jump_label": c_jlabel,
        }
    )

    na_part = f" · 暂不计入 {na_cnt}" if na_cnt > 0 else ""
    counts_plain = (
        f"有效 {snapshot.valid_count}/6（中性 {snapshot.neutral_count} · 偏低/冷 {snapshot.low_count} · "
        f"偏高/热 {snapshot.high_count}{na_part}）"
    )

    return {
        "phase_code": phase_code,
        "phase_tag": phase_tag,
        "phase_badge_class": phase_badge,
        "headline": headline,
        "one_liner": one_liner,
        "layers": layers,
        "history_anchor": history_anchor,
        "delta_events": delta_events[:3],
        "watch_triggers": watch_triggers,
        "scenario_cards": scenario_cards,
        "counts_plain": counts_plain,
    }
