"""Phase 1/2 单文件离线 HTML 看板安全、合规与三层视觉结构契约单测。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import CANONICAL_L2_ITEMS, CheckupItem, evaluate_checkup_snapshot
from bruce_observer.reporting.cockpit_analytics import (
    build_cross_layer_insights,
    build_l2_trigger_proximity,
)
from bruce_observer.reporting.html_dashboard import (
    _assert_dashboard_safe,
    _classify_l1_val_rate_badge,
    _sanitize_offline_text,
    build_offline_dashboard,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_offline_dashboard_live_three_layers_zero_cdn_and_zero_leak(tmp_path: Path) -> None:
    cfg = load_config()
    with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
        res = build_offline_dashboard(db, cfg, output_dir=tmp_path)

    assert res.output_path.exists()
    assert res.output_path.name.startswith("bruce_dashboard_")
    assert res.output_path.suffix == ".html"
    assert res.l1_as_of is not None
    assert res.l2_valid_count == 6
    assert res.l2_span_days is not None and res.l2_span_days >= 0

    html = res.output_path.read_text(encoding="utf-8")

    # 1. 零外部 CDN / 网络依赖
    assert not re.search(r"<script[^>]+src\s*=\s*['\"]https?://", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href\s*=\s*['\"]https?://", html, re.IGNORECASE)
    assert "http://" not in html and "https://" not in html

    # 2. 凭据零泄露
    secret = cfg.load_api_key().get_secret_value()
    assert not contains_secret_leak(html, (secret,))
    assert secret[:8] not in html
    assert secret[-6:] not in html

    # 3. 品牌署名与免责声明
    assert "同花顺金融数据 API" in html
    assert "状态描述 ≠ 择时指令" in html
    assert "不构成任何投资建议" in html

    # 4. 完整三层视觉呈现：L1 环境层 + L2 禁打分 6/6 体检表与四句话审计 + L3 合并单维 & PCR 隔离
    assert "DR007 相对动态政策利率锚" in html
    assert "6 / 6" in html
    assert "股债利差 ERP" in html
    assert "四句话标准审计记录区块" in html
    assert "合并计 1 个独立维度" in html
    assert "Volume PCR" in html and "OI PCR" in html
    assert "IO" in html and "510300O" in html and "510500O" in html
    assert "<svg" in html

    # 5. 第一批口径与显示修复回归校验
    # (a) 清理研发阶段残留文案
    assert "Phase 2 三层全框架" not in html
    assert "Phase 1 全量就绪" not in html
    # (b) 实盘沪深300 PE 5Y分位 98.3% 不应再硬编码“极度左侧背景”
    assert "极度左侧背景" not in html
    assert "估值高位 · 注意钝化" in html
    # (c) 验证二同步展示实际标定窗口 5D 与版本 calibrated_v1（不再硬编码 draft_v0）
    assert "calibrated_v1" in html
    assert "draft_v0" not in html
    # (d) 横截面跨度拆分季报滞后与高频 5 项
    assert res.l2_high_freq_span_days is not None and res.l2_high_freq_span_days <= 5
    assert "制度性季频滞后" in html
    # (e) Jinja2 自动转义对 .j2 生效（DTE<=0 必须转义为 DTE&lt;=0）
    assert "DTE<=0" not in html
    if "DTE&lt;=0" in html:
        assert "DTE&lt;=0" in html
    # (f) 顶栏接入数据健康度 SLA 巡检面板与滞后高亮
    assert "系统数据健康度与 SLA 巡检" in html
    assert "数据健康：" in html
    # (g) L3 广度图配色语义统一（红>80%普涨高热 / 蓝<20%普跌冰点）
    assert "红&gt;80%普涨高热" in html
    assert "蓝&lt;20%普跌冰点" in html

    # 6. 第二批存量数据可视化升级回归校验
    # (a) 顶部快捷锚点与首屏 30 秒晨会驾驶舱 + 基准行情条
    assert "晨会总览驾驶舱" in html
    assert "沪深 300" in html and "恒生指数" in html and "中债 10Y" in html and "离岸人民币" in html
    assert "快捷导航" in html
    # (b) L1 近 1 年综合水位色带 + 中美利差 vs USDCNH 双轴图
    assert "L1近1年综合水位色带" in html
    assert "中美10Y利差与USDCNH汇率双轴走势" in html
    # (c) L2 全 6 项可视化全部上屏（估值劈叉/ERP双因子/国家队/IF/ETF轨道与7家族/港股双联）
    assert "全市场大中小盘估值分位劈叉对比" in html
    assert "ERP盈利与利率双因子贡献拆解" in html
    assert "国家队季报同标的持股趋势" in html
    assert "19只宽基ETF清洗份额变化速率与轨道" in html
    assert "7大宽基ETF家族份额资金流向拆解" in html
    assert "恒生指数 (HSI)中期趋势" in html
    assert "恒生科技 (HSTECH)中期趋势" in html
    # (d) L2 审计临界距离雷达（严禁打分）
    assert "L2 审计临界距离雷达" in html
    assert "Trigger Proximity" in html
    # (e) Slice 3.2 十年多层级实证基线与 ETF 清洗前后标定对照
    assert "2016–2026 十年多层级实证基线与尾部回撤参照" in html
    assert "当前参照" in html
    assert "清洗后 (calibrated_v1)" in html


def test_offline_dashboard_empty_db_graceful_fallback(tmp_path: Path) -> None:
    """在无 L1/L2 数据的空库上渲染时应优雅降级为 0/6 仅观察，绝不崩溃或伪造数据。"""
    cfg = load_config(project_root=PROJECT_ROOT)
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "empty_dash.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        res = build_offline_dashboard(db, cfg, output_dir=tmp_path / "out")

    assert res.l1_as_of is None
    assert res.l2_valid_count == 0
    assert res.l2_consensus == "仅观察(覆盖不足)"
    html = res.output_path.read_text(encoding="utf-8")
    assert "仅观察(覆盖不足)" in html
    assert "0 / 6" in html
    assert "http://" not in html and "https://" not in html


def test_dashboard_security_guard_blocks_leaks_and_cdn() -> None:
    cfg = load_config()
    good_base = "同花顺金融数据 API 状态描述 ≠ 择时指令 不构成任何投资建议"

    with pytest.raises(RuntimeError, match="API Key"):
        _assert_dashboard_safe(good_base + " sk-fuyao-leaktest123456", cfg)

    with pytest.raises(RuntimeError, match="外部网络资源"):
        _assert_dashboard_safe(good_base + '<script src="https://cdn.example.com/chart.js"></script>', cfg)


def test_l1_val_rate_dynamic_badge_and_offline_url_strip() -> None:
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
    assert "估值结构劈叉" in tags
    assert "ERP 分母驱动" in tags
    assert "跨市场风偏分歧" in tags
    assert "L3 极端假红命中" in tags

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
    assert "多数一致(中性)" in prox["headline"]
    assert len(prox["rows"]) == 6
    # 验证一 IF 距 +8% 仅差 1.62pp，应被标记为 near
    if_row = next(r for r in prox["rows"] if r["role"] == "验证一")
    assert if_row["closeness"] == "near"
    assert "1.62pp" in if_row["distance"]
    # 严禁任何 score 键
    for r in prox["rows"]:
        assert all("score" not in k.lower() for k in r)
