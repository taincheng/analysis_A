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
    """按估值与无风险利率规则动态输出状态标签与样式类，杜绝硬编码误导。"""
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

    fam_terms_5: dict[str, list[tuple[float, float]]] = {}
    fam_terms_20: dict[str, list[tuple[float, float]]] = {}
    fam_etf_cnt: dict[str, int] = {}
    fam_weights: dict[str, float] = {}

    for code, (fam, w) in code_meta.items():
        fam_weights[fam] = fam_weights.get(fam, 0.0) + w
        series = by_code.get(code, [])
        if len(series) < 2:
            continue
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


def build_plain_checkup_items(
    snapshot: CheckupSnapshot,
    *,
    val_row: dict[str, Any] | None,
    erp_row: dict[str, Any] | None,
    nt_row: dict[str, Any] | None,
    latest_if_rows: list[dict[str, Any]],
    etf_row: dict[str, Any] | None,
    hk_row: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """将 6 项中长期体检转为通俗易懂的大白话表格行（严格保持 0 打分）。"""
    rating_hint = {
        "偏高": "偏贵 / 偏热",
        "中性": "正常中间",
        "偏低": "偏便宜 / 偏弱",
        "N/A": "暂无数据",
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

        item_hint = rating_hint.get(it.rating, "")

        if it.rating == "N/A":
            if it.key == "anchor_3_national_team" and nt_row and nt_row.get("coverage_drop_warning"):
                rp = nt_row.get("report_period", "")
                tot = nt_row.get("total_shares_yi", "")
                cnt = nt_row.get("total_stock_count")
                cnt_s = f"仅余 {cnt} 条" if cnt is not None else "大幅减少"
                item_hint = "样本骤降·待核实"
                plain_text = (
                    f"截至 {rp} 季报，前十大股东口径{cnt_s}记录（较近一年峰值大幅减少，余下以四大行等长期控股仓为主，"
                    f"合计 {tot}），存在样本断层，暂不计入有效结论（建议结合宽基 ETF 申赎与下期季报交叉核实）。"
                )
            else:
                plain_text = "目前还没有这项数据，同步更新后会自动显示。"
        elif it.key == "anchor_1_valuation" and val_row:
            mg = val_row.get("mktcap_to_gdp")
            mg_p10 = val_row.get("mktcap_to_gdp_pct_10y")
            pe_eq = val_row.get("full_a_pe_equal")
            pe_eq_p10 = val_row.get("full_a_pe_equal_pct_10y")
            pe_med = val_row.get("full_a_pe_median")
            pe_med_p10 = val_row.get("full_a_pe_median_pct_10y")
            parts = []
            if mg is not None and mg_p10 is not None:
                parts.append(f"股市总市值占 GDP 为 {mg*100:.1f}%（处于近 10 年 {mg_p10*100:.0f}% 位置）")
            if pe_eq is not None and pe_eq_p10 is not None:
                parts.append(f"全市场平均市盈率 {pe_eq:.1f} 倍（近 10 年 {pe_eq_p10*100:.0f}% 位置）")
            if pe_med is not None and pe_med_p10 is not None:
                parts.append(f"普通个股中位数市盈率 {pe_med:.1f} 倍（近 10 年 {pe_med_p10*100:.0f}% 位置）")
            verdict = {
                "偏高": "整体估值偏贵。",
                "偏低": "整体估值偏便宜。",
                "中性": "整体处在历史中间位置，不贵也不算特别便宜。",
            }.get(it.rating, "")
            plain_text = "；".join(parts) + ("。" + verdict if parts else verdict)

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
            elif str(erp_row.get("dominant_driver")) == "earnings_yield":
                driver_s = "。当前性价比主要由股票盈利回报本身驱动。"
            else:
                driver_s = "。"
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
            else:
                rate_s = f"统计 {act}/{pool} 只主流宽基 ETF"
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
            if hc is not None:
                gap = f"（{'高于' if hc >= hm else '低于'}60日均线 {abs((hc/hm - 1)*100):.1f}%）" if hm else ""
                parts.append(f"恒生指数 {hc:,.0f} 点{gap}，{hs_cn}")
            if tc is not None:
                gap = f"（{'高于' if tc >= tm else '低于'}60日均线 {abs((tc/tm - 1)*100):.1f}%）" if tm else ""
                parts.append(f"恒生科技 {tc:,.0f} 点{gap}，{ht_cn}")
            verdict = {
                "偏低": "港股走势偏弱，说明海外和港股资金风险偏好谨慎。",
                "偏高": "港股处于多头偏强趋势，外部风险偏好较积极。",
                "中性": "港股处于震荡整理期，外部情绪中性。",
            }.get(it.rating, "")
            plain_text = "；".join(parts) + ("。" + verdict if parts else verdict)

        rows.append(
            {
                "key": it.key,
                "name": title,
                "short_name": short_name,
                "sub_desc": sub,
                "rating": it.rating,
                "rating_hint": item_hint,
                "summary": plain_text,
                "as_of_date": it.as_of_date.isoformat() if it.as_of_date else "—",
                "phase_pending": it.rating == "N/A",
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
