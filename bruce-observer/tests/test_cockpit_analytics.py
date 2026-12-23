"""Web 看板大白话分析、跨层洞察、临界预警与空库降级单测。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import CANONICAL_L2_ITEMS, CheckupItem, evaluate_checkup_snapshot
from bruce_observer.reporting.cockpit_analytics import (
    _classify_l1_val_rate_badge,
    _sanitize_offline_text,
    build_cross_layer_insights,
    build_investor_briefing,
    build_l2_trigger_proximity,
    build_plain_checkup_items,
)
from bruce_observer.reporting.dashboard_service import get_overview_payload

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_overview_payload_empty_db_graceful_fallback(tmp_path: Path) -> None:
    """在无数据的空库上生成 Web 总览载荷时应优雅降级为 0/6 仅观察，绝不崩溃或伪造数据。"""
    cfg = load_config(project_root=PROJECT_ROOT)
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "empty_web.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        ov = get_overview_payload(db, cfg)

    assert ov["checkup"]["valid_count"] == 0
    assert ov["checkup"]["consensus_label"] == "数据不足·先观望"
    assert ov["briefing"]["phase_code"] == "insufficient"
    assert len(ov["briefing"]["scenario_cards"]) == 4
    assert ov["compliance"]["principle"] == "状态描述 ≠ 择时指令"
    assert "不构成任何投资建议" in ov["compliance"]["disclaimer"]


def test_l1_val_rate_dynamic_badge_and_text_sanitization() -> None:
    assert _classify_l1_val_rate_badge(0.983, 0.90, "down") == ("估值高位 · 注意钝化", "badge-neutral")
    assert _classify_l1_val_rate_badge(0.20, 0.25, "down") == ("分母友好 · 左侧背景", "badge-ok")
    assert _classify_l1_val_rate_badge(0.75, 0.64, "down") == ("利率下行 · 估值居中", "badge-neutral")
    assert _classify_l1_val_rate_badge(0.80, 0.75, "up") == ("估值×利率双紧", "badge-high")
    assert _classify_l1_val_rate_badge(0.25, 0.30, "flat") == ("低估企稳 · 左侧背景", "badge-ok")
    assert _classify_l1_val_rate_badge(None, None, "na") == ("数据不足", "badge-na")

    cleaned = _sanitize_offline_text("请求 https://fuyao.aicubes.cn/api/test 失败 key=sk-fuyao-secret123456")
    assert "https://" not in cleaned and "http://" not in cleaned
    assert "sk-fuyao-" not in cleaned


def test_cockpit_cross_layer_insights_and_trigger_proximity() -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    items = [
        CheckupItem(k, role, name, rat, date(2026, 12, 18), "依据", "读数", "窗口")
        for (k, role, name), rat in zip(
            CANONICAL_L2_ITEMS,
            ("中性", "中性", "中性", "中性", "中性", "偏低"),
        )
    ]
    snap = evaluate_checkup_snapshot(items, checkup_date=date(2026, 12, 18))

    insights = build_cross_layer_insights(
        l1_raw={"overall_regime": "紧平衡", "hs300_pe_pct_10y": 0.90},
        val_row={"full_a_pe_median_pct_10y": 0.325},
        erp_row={"dominant_driver": "bond_yield", "ey_contribution_pp": 0.17, "bond_contribution_pp": 1.24},
        snapshot=snap,
        l3_sh_raw={"amount_price_spread": 0.14, "breadth": 0.32, "vol_ratio_20d": 1.25},
    )
    tags = {i["tag"] for i in insights}
    assert "大盘贵、个股不贵" in tags
    assert "低利率撑高性价比" in tags
    assert "内外市场有温差" in tags
    assert "权重硬拉·多数股跌" in tags

    prox = build_l2_trigger_proximity(
        snap,
        val_row={"mktcap_to_gdp_pct_10y": 0.567, "full_a_pe_equal_pct_10y": 0.650},
        erp_row={"erp_pct": 4.21, "erp_zscore": 1.21},
        nt_row={"report_period": "2026-09-30", "common_shares_qoq_pct": 0.0, "consecutive_increase_quarters": 0, "consecutive_decrease_quarters": 0},
        if_primary={"thscode": "IF2703.CFE", "annualized_discount_rate": 0.0638, "is_dividend_season": False},
        etf_row={"rate_20d_smooth": 0.0635, "rate_5d_smooth": 0.0635, "upper_band": 0.1696, "lower_band": -0.1779},
        hk_row={"hsi_close": 22006.6, "hsi_ma60": 23360.9, "hstech_close": 3552.7, "hstech_ma60": 3847.8},
        cfg=cfg,
    )
    assert "处于中间位置" in prox["headline"]
    assert len(prox["rows"]) == 6
    if_row = next(r for r in prox["rows"] if r["key"] == "validator_1_if_basis")
    assert if_row["closeness"] == "near"
    assert "1.62 个百分点" in if_row["distance"]
    # 严禁任何 score 键
    for r in prox["rows"]:
        assert all("score" not in k.lower() for k in r)


def test_investor_briefing_semantic_badges_pulse_bounce_and_sweet_spot() -> None:
    """验证今日总览 2.0 语义标签消歧、缩量普反做 T 提醒以及高胜率共振分支。"""
    cfg = load_config(project_root=PROJECT_ROOT)
    items = [
        CheckupItem(k, role, name, rat, date(2026, 12, 21), "依据", "读数", "窗口")
        for (k, role, name), rat in zip(
            CANONICAL_L2_ITEMS,
            ("中性", "中性", "N/A", "中性", "中性", "偏低"),
        )
    ]
    snap = evaluate_checkup_snapshot(items, checkup_date=date(2026, 12, 21))
    prox = build_l2_trigger_proximity(
        snap,
        val_row={"mktcap_to_gdp_pct_10y": 0.62, "full_a_pe_equal_pct_10y": 0.65},
        erp_row={"erp_pct": 3.94, "erp_zscore": 0.98},
        nt_row={"report_period": "2026-09-30", "total_stock_count": 43, "coverage_drop_warning": True},
        if_primary={"thscode": "IF2703.CFE", "annualized_discount_rate": 0.0693, "is_dividend_season": False},
        etf_row={"rate_20d_smooth": 0.0635, "rate_5d_smooth": 0.0635, "upper_band": 0.1696, "lower_band": -0.1779},
        hk_row={"hsi_close": 22006.6, "hsi_ma60": 23360.9, "hstech_close": 3552.7, "hstech_ma60": 3847.8},
        cfg=cfg,
    )
    plain_items = build_plain_checkup_items(
        snap,
        val_row={"mktcap_to_gdp": 0.686, "mktcap_to_gdp_pct_10y": 0.62, "full_a_pe_equal": 52.6, "full_a_pe_equal_pct_10y": 0.65, "full_a_pe_median": 32.2, "full_a_pe_median_pct_10y": 0.32},
        erp_row={"erp_pct": 3.94, "earnings_yield_pct": 5.44, "cn_10y_cgb_pct": 1.51, "ey_contribution_pp": -0.10, "bond_contribution_pp": 1.24, "dominant_driver": "bond_yield"},
        nt_row={"report_period": "2026-09-30", "total_shares_yi": "6,345.7 亿股", "total_stock_count": 43, "coverage_drop_warning": True},
        latest_if_rows=[{"contract_role": "near_2", "annualized_discount_rate": 0.0693, "dte_calendar_days": 88, "is_dividend_season": False}],
        etf_row={"rate_5d_smooth": 0.0635, "rate_20d_smooth": 0.0635, "smooth_window": 5, "active_etf_count": 18, "pool_size": 19},
        hk_row={"hsi_close": 22006.6, "hsi_ma60": 23360.9, "hsi_structure": "downtrend", "hstech_close": 3552.7, "hstech_ma60": 3847.8, "hstech_structure": "downtrend"},
        l2_proximity=prox,
    )
    by_key = {it["key"]: it for it in plain_items}
    assert by_key["validator_3_hk_trend"]["semantic_label"] == "外部偏冷"
    assert by_key["validator_3_hk_trend"]["semantic_badge_class"] == "badge-info"
    assert by_key["anchor_3_national_team"]["semantic_label"] == "样本断层·暂弃"
    assert by_key["anchor_1_valuation"]["closeness"] == "near"

    brief = build_investor_briefing(
        l1_data={"overall_regime": "紧平衡", "regime_streak_days": 24, "dr007": "1.33%", "omo_anchor": "1.25%", "cn_us_spread_pct": "-3.47%", "usdcnh": "6.7109", "fx_regime_shift": True},
        l1_raw={"overall_regime": "紧平衡", "hs300_pe_pct_5y": 0.75, "hs300_pe_pct_10y": 0.64},
        snapshot=snap,
        checkup_plain_items=plain_items,
        l2_proximity=prox,
        val_row={"full_a_pe_median_pct_10y": 0.32},
        erp_row={"erp_pct": 3.94, "cn_10y_cgb_pct": 1.51, "ey_contribution_pp": -0.10, "bond_contribution_pp": 1.24, "dominant_driver": "bond_yield"},
        nt_row={"coverage_drop_warning": True},
        if_primary={"annualized_discount_rate": 0.0693},
        etf_row={"rate_5d_smooth": 0.0635},
        etf_family_rows=[
            {"family": "csi500", "label": "中证500", "rate_5d": 0.189, "rate_20d": 0.306},
            {"family": "csi1000", "label": "中证1000", "rate_5d": 0.139, "rate_20d": 0.262},
            {"family": "a500", "label": "中证A500", "rate_5d": -0.019, "rate_20d": -0.061},
        ],
        hk_row={"hsi_close": 22006.6, "hsi_ma60": 23360.9},
        l3_sh_summary={"vol_compare_text": "缩量约 16%", "regime_plain": "普涨行情 · 中小盘领涨"},
        l3_sh_raw={"breadth": 0.842, "prev_breadth": 0.304, "breadth_d1": 0.538, "amount_price_spread": -0.113, "spread_d1": -0.148, "vol_ratio_20d": 0.84, "total_amount_yi": 13597.1, "avg_amount_20d_yi": 16187.0},
        pcr_latest_cards=[{"variety_code": "IO", "latest": {"oi_pcr": 0.71, "oi_pcr_ma5": 0.63}}],
        audit_history_rows=[
            {"created_date": "2026-12-21", "lifecycle_state": "active", "invalidation_reason": "正常生效中"},
            {"created_date": "2026-12-18", "lifecycle_state": "invalidated", "invalidation_reason": "核心指标更新后状态发生变化：股指期货情绪(2026-12-18→2026-12-21: 偏低→正常)"},
        ],
        research_baselines={"l1_l2_rows": [{"cohort_id": "benchmark_unconditional", "label": "基准", "days_ep": "2603天", "h1_win": "53.2%", "h1_mean": "+1.01%", "h1_median": "+0.58%", "h1_mdd": "-8.46%", "is_match": True}]},
        report_date=date(2026, 12, 21),
    )
    assert brief["phase_code"] == "neutral_chop"
    assert len(brief["layers"]) == 3
    assert len(brief["scenario_cards"]) == 4
    assert {c["id"] for c in brief["scenario_cards"]} == {"allocation", "rotation", "t_rhythm", "cash_traps"}
    t_card = next(c for c in brief["scenario_cards"] if c["id"] == "t_rhythm")
    assert "忌次日追高" in t_card["stance_label"]
    assert any(ev["kind"] == "中期翻牌" for ev in brief["delta_events"])
    assert any(ev["kind"] == "情绪剧震" for ev in brief["delta_events"])
    assert "暂不计入 1" in brief["counts_plain"]
    assert all("score" not in k.lower() for k in brief)

    # 高胜率左侧共振分支验证
    sweet_items = [
        CheckupItem(k, role, name, rat, date(2024, 9, 24), "依据", "读数", "窗口")
        for (k, role, name), rat in zip(
            CANONICAL_L2_ITEMS,
            ("偏低", "偏低", "中性", "偏低", "偏低", "中性"),
        )
    ]
    sweet_snap = evaluate_checkup_snapshot(sweet_items, checkup_date=date(2024, 9, 24))
    sweet_brief = build_investor_briefing(
        l1_data={"overall_regime": "偏松", "regime_streak_days": 15, "dr007": "1.60%", "omo_anchor": "1.70%", "cn_us_spread_pct": "-1.60%", "usdcnh": "7.0500", "fx_regime_shift": False},
        l1_raw={"overall_regime": "偏松", "hs300_pe_pct_5y": 0.22, "hs300_pe_pct_10y": 0.20},
        snapshot=sweet_snap,
        checkup_plain_items=[],
        l2_proximity={"headline": "", "rows": []},
        val_row=None,
        erp_row=None,
        nt_row=None,
        if_primary=None,
        etf_row=None,
        etf_family_rows=None,
        hk_row=None,
        l3_sh_summary={"vol_compare_text": "放量约 40%", "regime_plain": "全面普涨 · 大小盘齐升"},
        l3_sh_raw={"breadth": 0.92, "prev_breadth": 0.55, "breadth_d1": 0.37, "amount_price_spread": 0.01, "spread_d1": 0.0, "vol_ratio_20d": 1.40, "total_amount_yi": 9700.0, "avg_amount_20d_yi": 6900.0},
        pcr_latest_cards=None,
        audit_history_rows=None,
        research_baselines=None,
        report_date=date(2024, 9, 24),
        is_historical=True,
    )
    assert sweet_brief["phase_code"] == "sweet_spot"
    assert sweet_brief["headline"].startswith("截至 2024-09-24：")
