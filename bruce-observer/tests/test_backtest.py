"""Phase 3 Slice 3.2：无前视偏差研究视图与多层级前瞻收益/回撤回测单元测试。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.backtest import (
    compute_multi_horizon_forward_map,
    decluster_dates,
    run_multilayer_backtest,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_isolated_db(tmp_path: Path) -> BruceDB:
    cfg = load_config(project_root=PROJECT_ROOT)
    return BruceDB(
        cfg,
        bruce_db_path=tmp_path / "test_backtest.duckdb",
        attach_market=False,
        auto_migrate=True,
    )


def _business_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def test_multilayer_view_enforces_disclosure_deadline_zero_lookahead(tmp_path: Path) -> None:
    """严格防前视偏差检验：国家队三季报(09-30，披露截止 10-31) 绝不可在 10-15 被回测视图提前看到！"""
    with _make_isolated_db(tmp_path) as db:
        days = _business_days(date(2025, 10, 1), 30)
        db.conn.executemany(
            "INSERT INTO raw_index_daily (thscode, trade_date, close, source) VALUES ('000300.SH', ?, ?, 'test')",
            [(d, 4000.0 + i) for i, d in enumerate(days)],
        )
        db.conn.execute(
            """
            INSERT INTO calc_l2_national_team_quarterly (
                report_period, disclosure_deadline, huijin_shares, csf_shares, total_shares,
                huijin_stock_count, csf_stock_count, total_stock_count,
                consecutive_increase_quarters, consecutive_decrease_quarters,
                coverage_drop_warning, rating, rationale
            ) VALUES (
                DATE '2025-09-30', DATE '2025-10-31', 100, 50, 150, 5, 5, 10, 2, 0, FALSE, '偏低', 'test'
            )
            """
        )

        # 2025-10-15 早于法定披露截止日 2025-10-31 → 必须为 N/A，绝不偷看！
        before = db.conn.execute(
            "SELECT l2_anchor3_rating FROM v_research_multilayer_daily WHERE trade_date = DATE '2025-10-15'"
        ).fetchone()
        assert before == ("N/A",)

        # 2025-10-31 当日及之后 → 正式生效为 偏低
        on_deadline = db.conn.execute(
            "SELECT l2_anchor3_rating FROM v_research_multilayer_daily WHERE trade_date = DATE '2025-10-31'"
        ).fetchone()
        assert on_deadline == ("偏低",)


def test_forward_horizon_map_and_decluster() -> None:
    days = _business_days(date(2024, 1, 2), 140)
    closes = [100.0] * 140
    # 前 5 日下跌至 95 (-5%)，第 10 日反弹至 102 (+2%)，第 60 日涨至 120 (+20%)，第 120 日涨至 130 (+30%)
    for i in range(1, 140):
        if i <= 5:
            closes[i] = 100.0 - i * 1.0
        elif i <= 10:
            closes[i] = 95.0 + (i - 5) * 1.4
        elif i <= 60:
            closes[i] = 102.0 + (i - 10) * 0.36
        else:
            closes[i] = 120.0 + (i - 60) * 0.1666667

    fmap = compute_multi_horizon_forward_map(days, closes, horizons=(5, 10, 60, 120))
    r5, dd5 = fmap[days[0]][5]
    r10, dd10 = fmap[days[0]][10]
    r60, dd60 = fmap[days[0]][60]
    assert r5 == pytest.approx(-0.05, abs=1e-6)
    assert dd5 == pytest.approx(-0.05, abs=1e-6)
    assert r10 == pytest.approx(0.02, abs=1e-6)
    assert dd10 == pytest.approx(-0.05, abs=1e-6)
    assert r60 == pytest.approx(0.20, abs=1e-6)
    assert dd60 == pytest.approx(-0.05, abs=1e-6)

    # 去聚簇：相邻 3 天的连续触发合并为 1 个波段，间隔 40 天计为第 2 个波段
    eps = decluster_dates([date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 2, 15)], min_gap_calendar_days=30)
    assert eps == [date(2024, 1, 2), date(2024, 2, 15)]


def test_end_to_end_multilayer_and_l3_fake_red_backtest(tmp_path: Path) -> None:
    """端到端校验严格 4/6 L1+L2 组合与 L3 极端假红 5–10D 均值回归计算及报告落盘。"""
    with _make_isolated_db(tmp_path) as db:
        days = _business_days(date(2024, 1, 2), 260)

        # 构造走势：days[0..29] 底部筑底（随后 60D 上涨 +20%）；days[90..119] 高位见顶（随后 60D 下跌 -15%）
        closes: list[float] = []
        for i in range(len(days)):
            if i < 30:
                closes.append(3000.0)
            elif i < 90:
                closes.append(3000.0 + (i - 30) * 10.0)  # 涨至 3600 (+20%)
            elif i < 120:
                closes.append(3600.0)
            elif i < 180:
                closes.append(3600.0 - (i - 120) * 9.0)  # 跌至 3060 (-15%)
            else:
                closes.append(3060.0)

        db.conn.executemany(
            "INSERT INTO raw_index_daily (thscode, trade_date, close, source) VALUES ('000300.SH', ?, ?, 'test')",
            list(zip(days, closes)),
        )

        # 写入 L1：底部段为 偏松，高位段为 偏紧，其余为 紧平衡
        l1_rows = []
        for i, d in enumerate(days):
            reg = "偏松" if i < 30 else ("偏紧" if 90 <= i < 120 else "紧平衡")
            l1_rows.append((d, reg, "unit_test"))
        db.conn.executemany(
            "INSERT INTO calc_l1_environment (as_of_date, overall_regime, rationale) VALUES (?, ?, ?)",
            l1_rows,
        )

        # 写入 4 个 L2 派生表使底部段满足严格 4/6 多数一致(偏低)，高位段满足严格 4/6 多数一致(偏高)
        for i, d in enumerate(days):
            rat = "偏低" if i < 30 else ("偏高" if 90 <= i < 120 else "中性")
            db.conn.execute(
                "INSERT INTO calc_l2_valuation_position (as_of_date, rating, window_label, rationale) VALUES (?, ?, '10Y', 't')",
                [d, rat],
            )
            db.conn.execute(
                "INSERT INTO calc_l2_erp_daily (as_of_date, rolling_window_years, dominant_driver, band_position, rating, rationale) VALUES (?, 10, 'balanced', 'within_bands', ?, 't')",
                [d, rat],
            )
            db.conn.execute(
                "INSERT INTO calc_l2_etf_flow_daily (trade_date, active_etf_count, pool_size, coverage_ratio, band_status, rating, rationale) VALUES (?, 19, 19, 1.0, 'within_bands', ?, 't')",
                [d, rat],
            )
            db.conn.execute(
                "INSERT INTO calc_l2_hk_trend_daily (trade_date, hsi_structure, hstech_structure, rating, rationale) VALUES (?, 'consolidation', 'consolidation', ?, 't')",
                [d, rat],
            )

        # 写入 L3 序列：在 i=100, 101 注入极端假红（额价差 +15pp、广度 28%、量比 1.5x），5D 后广度恢复至 60%、额价差回归至 +1pp
        l3_rows = []
        for i, d in enumerate(days):
            if i in (100, 101):
                br, sp, vr = 0.28, 0.15, 1.50
            else:
                br, sp, vr = 0.60, 0.01, 0.95
            l3_rows.append((d, "sh_sz", 5000, int(5000 * br), int(5000 * (1 - br)), 0, 1e12, 5e11, 5e11, 0.0, br, br + sp, sp, 1.0, "ok", vr, vr, vr, "test"))
        db.conn.executemany(
            """
            INSERT INTO calc_l3_market_daily (
                trade_date, universe, n_total, n_up, n_down, n_flat,
                total_amount, up_amount, down_amount, flat_amount,
                breadth, up_amount_ratio, amount_price_spread, trin, trin_status,
                vol_ratio_5d, vol_ratio_20d, vol_ratio_60d, breadth_spread_trin_regime
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            l3_rows,
        )

        res = run_multilayer_backtest(
            db,
            strategy="all",
            start_date=date(2024, 1, 1),
            output_dir=tmp_path / "research",
        )

        by_id = {c.cohort_id: c for c in res.cohorts}
        # 1. 严格 4/6 L1 偏松 + L2 多数一致(偏低) 全部前瞻 60D 正收益
        c_low = by_id["l1_loose_l2_strict_low"]
        assert c_low.signal_days == 30
        assert c_low.primary_horizons[0].mean_ret is not None and c_low.primary_horizons[0].mean_ret > 0.10
        assert c_low.primary_horizons[0].win_rate == pytest.approx(1.0)

        # 2. 严格 4/6 L1 偏紧 + L2 多数一致(偏高) 全部前瞻 60D 负收益且存在明显回撤
        c_hi = by_id["l1_tight_l2_strict_high"]
        assert c_hi.signal_days == 30
        assert c_hi.primary_horizons[0].mean_ret is not None and c_hi.primary_horizons[0].mean_ret < -0.05
        assert c_hi.primary_horizons[0].mean_mdd is not None and c_hi.primary_horizons[0].mean_mdd < -0.05

        # 3. L3 极端假红 5D 后额价差显著向 0 均值回归（-14pp）、广度显著扩张（+32pp）
        c_fr = by_id["l3_fake_red_strict"]
        assert c_fr.signal_days == 2
        assert c_fr.episodes == 1
        assert c_fr.extra_metrics["spread_rev_5d"] == pytest.approx(-0.14, abs=1e-6)
        assert c_fr.extra_metrics["breadth_rev_5d"] == pytest.approx(+0.32, abs=1e-6)

        # 4. 产物落盘与零择时合规声明校验
        assert res.report_path.exists()
        assert res.summary_csv_path.exists()
        assert res.events_csv_path.exists()
        md = res.report_path.read_text(encoding="utf-8")
        assert "状态描述 ≠ 择时指令" in md
        assert "不构成任何投资建议" in md
        for bad in ("建议买入", "建议卖出", "目标点位", "满仓", "空仓"):
            assert bad not in md
