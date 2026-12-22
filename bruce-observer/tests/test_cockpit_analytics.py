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
    build_l2_trigger_proximity,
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
    assert ov["compliance"]["principle"] == "状态描述 ≠ 择时指令"
    assert "不构成任何投资建议" in ov["compliance"]["disclaimer"]


def test_l1_val_rate_dynamic_badge_and_text_sanitization() -> None:
    assert _classify_l1_val_rate_badge(0.983, 0.90, "down") == ("估值高位 · 注意钝化", "badge-neutral")
    assert _classify_l1_val_rate_badge(0.20, 0.25, "down") == ("分母友好 · 左侧背景", "badge-ok")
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
