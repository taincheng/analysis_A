"""Phase 2 Slice 2.3：L2 三锚 + 三验证管线与核心防坑单测。

强制覆盖 IMPLEMENTATION_PLAN.md Slice 2.3 规定的三大核心防坑验收：
1. 国家队单测验证“股价翻倍但持股不变 -> 变动为 0”（并验证挤出前十大不产生伪减仓）；
2. ERP 单测验证“轨内（-2σ <= ERP <= +2σ）强制输出 中性”及盈利/利率双因子精确拆解恒等式；
3. ETF 份额清洗单测验证“1 拆 2 拆分日份额翻倍不产生虚假净流入”（显式因子与自动识别双重覆盖）。
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_structure import (
    EtfShareRawRow,
    NationalTeamHoldingRecord,
    VALID_L2_RATINGS,
    classify_hk_index_structure,
    clean_etf_shares_series,
    compute_l2_erp,
    compute_l2_etf_flow,
    compute_l2_hk_trend,
    compute_l2_national_team,
    compute_l2_valuation_position,
    evaluate_erp_point,
    evaluate_hk_trend_rating,
    evaluate_national_team_series,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_isolated_db(tmp_path: Path) -> BruceDB:
    cfg = load_config(project_root=PROJECT_ROOT)
    return BruceDB(
        cfg,
        bruce_db_path=tmp_path / "test_l2.duckdb",
        attach_market=False,
        auto_migrate=True,
    )


def _business_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


# ----------------------------------------------------------------------
# 1. 【核心防坑 1】国家队：股价翻倍但持股不变 -> 变动严格为 0；挤出前十大抗失真
# ----------------------------------------------------------------------


def test_national_team_price_doubles_unchanged_shares_is_zero(tmp_path: Path) -> None:
    """验证股价翻倍导致持仓市值翻倍、但持股数量不变时，所有持股变动指标严格为 0。"""
    with _make_isolated_db(tmp_path) as db:
        rows = [
            # Q1: 市值 100 亿 & 20 亿
            (date(2025, 3, 31), date(2025, 4, 30), "huijin", "601398.SH", 100_000_000, 35.0, 10_000_000_000.0, "test"),
            (date(2025, 3, 31), date(2025, 4, 30), "csf", "601398.SH", 20_000_000, 0.7, 2_000_000_000.0, "test"),
            (date(2025, 3, 31), date(2025, 4, 30), "huijin", "601988.SH", 80_000_000, 59.0, 8_000_000_000.0, "test"),
            # Q2: 股价翻倍（市值直接翻倍至 200 亿 / 40 亿 / 160 亿），但持股股数与占总股本比例完全不变！
            (date(2025, 6, 30), date(2025, 8, 31), "huijin", "601398.SH", 100_000_000, 35.0, 20_000_000_000.0, "test"),
            (date(2025, 6, 30), date(2025, 8, 31), "csf", "601398.SH", 20_000_000, 0.7, 4_000_000_000.0, "test"),
            (date(2025, 6, 30), date(2025, 8, 31), "huijin", "601988.SH", 80_000_000, 59.0, 16_000_000_000.0, "test"),
            # Q3: 601988.SH 被其他大股东挤出前十大（家数由 3 骤降至 1），唯一保留标的股数仍一动未动
            (date(2025, 9, 30), date(2025, 10, 31), "huijin", "601398.SH", 100_000_000, 35.0, 30_000_000_000.0, "test"),
        ]
        db.conn.executemany(
            """
            INSERT INTO raw_national_team_holdings (
                report_period, disclosure_deadline, holder_group, thscode,
                shares_held, pct_total_shares, market_value_cny, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

        res = compute_l2_national_team(db)
        assert res.rows_written == 3

        q2 = db.conn.execute(
            """
            SELECT total_shares, common_shares_qoq_pct, total_shares_qoq_pct,
                   coverage_drop_warning, rating
            FROM calc_l2_national_team_quarterly
            WHERE report_period = DATE '2025-06-30'
            """
        ).fetchone()
        assert q2[0] == 200_000_000
        assert q2[1] == pytest.approx(0.0, abs=1e-12)
        assert q2[2] == pytest.approx(0.0, abs=1e-12)
        assert q2[3] is False
        assert q2[4] == "中性"

        # Q3 即使家数由 3 骤降到 1（挤出前十大），同标的交集环比依然严格为 0.0，且触发 coverage_drop_warning，绝不误判减持偏高
        q3 = db.conn.execute(
            """
            SELECT common_shares_qoq_pct, coverage_drop_warning, rating
            FROM calc_l2_national_team_quarterly
            WHERE report_period = DATE '2025-09-30'
            """
        ).fetchone()
        assert q3[0] == pytest.approx(0.0, abs=1e-12)
        assert q3[1] is True
        assert q3[2] == "中性"


def test_national_team_consecutive_multi_quarter_trends() -> None:
    """连续两季真实增持股数 → 偏低；连续两季真实减持股数 → 偏高。"""
    recs = [
        NationalTeamHoldingRecord(date(2024, 3, 31), date(2024, 4, 30), "huijin", "601398.SH", 1000, 35.0),
        NationalTeamHoldingRecord(date(2024, 6, 30), date(2024, 8, 31), "huijin", "601398.SH", 1030, 36.0),  # +3%
        NationalTeamHoldingRecord(date(2024, 9, 30), date(2024, 10, 31), "huijin", "601398.SH", 1065, 37.2),  # +3.4%
        NationalTeamHoldingRecord(date(2024, 12, 31), date(2025, 4, 30), "huijin", "601398.SH", 1020, 35.6),  # -4.2%
        NationalTeamHoldingRecord(date(2025, 3, 31), date(2025, 4, 30), "huijin", "601398.SH", 970, 33.9),   # -4.9%
    ]
    out = evaluate_national_team_series(recs)
    assert out[0].rating == "N/A"
    assert out[1].rating == "中性"  # 单季增持不足以定性
    assert out[2].rating == "偏低"  # 连续 2 季增持 → 偏低
    assert out[2].consecutive_increase_quarters == 2
    assert out[3].rating == "中性"  # 单季减持不足以定性
    assert out[4].rating == "偏高"  # 连续 2 季减持 → 偏高
    assert out[4].consecutive_decrease_quarters == 2


def test_national_team_large_baseline_coverage_collapse_fails_closed() -> None:
    """大样本基线（>=20条）发生腰斩级覆盖断层且次季维持低位时，两季均须持续告警并 Fail-Closed 降级为 N/A。"""
    recs: list[NationalTeamHoldingRecord] = []
    # Q1 & Q2: 25 只持仓稳定
    for rp, dl in ((date(2025, 12, 31), date(2026, 4, 30)), (date(2026, 3, 31), date(2026, 4, 30))):
        for i in range(25):
            recs.append(NationalTeamHoldingRecord(rp, dl, "huijin", f"60{i:04d}.SH", 10_000_000, 10.0))
    # Q3 & Q4: 仅余 5 只核心控股仓（相对近4季峰值 25 骤降 80%），剩余 5 只股数不变
    for rp, dl in ((date(2026, 6, 30), date(2026, 8, 31)), (date(2026, 9, 30), date(2026, 10, 31))):
        for i in range(5):
            recs.append(NationalTeamHoldingRecord(rp, dl, "huijin", f"60{i:04d}.SH", 10_000_000, 10.0))

    out = evaluate_national_team_series(recs)
    assert len(out) == 4
    assert out[1].rating == "中性" and out[1].coverage_drop_warning is False
    # Q3（25 -> 5）与 Q4（5 -> 5，仍远低于近4季峰值 25）均必须保持预警并 Fail-Closed 为 N/A
    for q_res in (out[2], out[3]):
        assert q_res.coverage_drop_warning is True
        assert q_res.common_shares_qoq_pct == pytest.approx(0.0, abs=1e-12)
        assert q_res.rating == "N/A"
        assert "Fail-Closed" in q_res.rationale


# ----------------------------------------------------------------------
# 2. 【核心防坑 2】ERP：轨内 [-2σ, +2σ] 强制输出 中性 + 双因子精确拆解恒等式
# ----------------------------------------------------------------------


def test_erp_within_2sigma_forced_neutral_and_dual_factor_identity() -> None:
    """验证 -2σ <= ERP <= +2σ 强制输出 中性，且 ey_contrib + bond_contrib == erp - mean。"""
    # 构造均值=3.0%、标准差=0.5% 的 24 期历史样本（EY 在 5.0%~6.0% 波动，10Y 恒定 2.5%）
    base_erps = [3.0 + (0.5 if i % 2 == 0 else -0.5) for i in range(24)]
    # 精确计算样本均值与标准差
    mu = statistics.fmean(base_erps)
    sd = statistics.stdev(base_erps)
    samples = [(e + 2.5, 2.5, e) for e in base_erps]

    # 1. 轨内上沿（+1.95σ）→ 强制 中性
    target_in_hi = mu + 1.95 * sd
    pe_in_hi = 100.0 / (target_in_hi + 2.5)
    ev_hi = evaluate_erp_point(full_a_pe_cap=pe_in_hi, cn_10y_cgb_pct=2.5, window_samples=samples, rolling_window_years=10)
    assert ev_hi.band_position == "within_bands"
    assert ev_hi.rating == "中性"
    assert ev_hi.ey_contribution_pp + ev_hi.bond_contribution_pp == pytest.approx(ev_hi.erp_pct - ev_hi.erp_mean_pct, abs=1e-9)

    # 2. 轨内下沿（-1.95σ）→ 强制 中性
    target_in_lo = mu - 1.95 * sd
    pe_in_lo = 100.0 / (target_in_lo + 2.5)
    ev_lo = evaluate_erp_point(full_a_pe_cap=pe_in_lo, cn_10y_cgb_pct=2.5, window_samples=samples, rolling_window_years=10)
    assert ev_lo.band_position == "within_bands"
    assert ev_lo.rating == "中性"

    # 3. 严格上穿 +2σ（+2.10σ）且主要由低国债利率（分母）拉升 → 偏低 + 标记 bond_yield 分母失真提醒
    target_above = mu + 2.10 * sd
    # 保持 EY 等于历史均值 5.50%，全部偏离来自 10Y 国债收益率大幅下行
    bond_low = 5.50 - target_above
    ev_above = evaluate_erp_point(full_a_pe_cap=100.0 / 5.50, cn_10y_cgb_pct=bond_low, window_samples=samples, rolling_window_years=10)
    assert ev_above.band_position == "above_upper_2sigma"
    assert ev_above.rating == "偏低"
    assert ev_above.dominant_driver == "bond_yield"
    assert "分母失真" in ev_above.rationale
    assert ev_above.ey_contribution_pp == pytest.approx(0.0, abs=1e-9)
    assert ev_above.bond_contribution_pp == pytest.approx(target_above - mu, abs=1e-9)

    # 4. 严格跌穿 -2σ（-2.10σ）→ 偏高（债券更具吸引力，股票相对偏贵）
    target_below = mu - 2.10 * sd
    pe_expensive = 100.0 / (target_below + 2.5)
    ev_below = evaluate_erp_point(full_a_pe_cap=pe_expensive, cn_10y_cgb_pct=2.5, window_samples=samples, rolling_window_years=10)
    assert ev_below.band_position == "below_lower_2sigma"
    assert ev_below.rating == "偏高"
    assert ev_below.dominant_driver == "earnings_yield"
    assert ev_below.ey_contribution_pp + ev_below.bond_contribution_pp == pytest.approx(ev_below.erp_pct - ev_below.erp_mean_pct, abs=1e-9)


# ----------------------------------------------------------------------
# 3. 【核心防坑 3】ETF 份额清洗：1 拆 2 拆分日份额翻倍不产生虚假净流入
# ----------------------------------------------------------------------


def test_etf_shares_1_for_2_split_produces_zero_false_inflow() -> None:
    """验证显式 split_adj_factor=0.5 与未标注自动检测 1 拆 2 均产生严格 0 虚假净流入。"""
    days = _business_days(date(2026, 11, 2), 5)

    # 场景 A：显式标注 split_adj_factor = 0.5（1 拆 2，原始份额由 10 亿翻倍为 20 亿）
    explicit_rows = [
        EtfShareRawRow("510300.SH", days[0], 10.0e8, 1.0),
        EtfShareRawRow("510300.SH", days[1], 10.0e8, 1.0),
        EtfShareRawRow("510300.SH", days[2], 20.0e8, 0.5),  # 1 拆 2 拆分日
        EtfShareRawRow("510300.SH", days[3], 20.2e8, 0.5),  # 次日真实净流入 +1%
    ]
    cleaned_a = clean_etf_shares_series(explicit_rows)
    assert cleaned_a[2].adjusted_shares == pytest.approx(10.0e8)
    assert cleaned_a[2].daily_change_rate == pytest.approx(0.0, abs=1e-12)
    assert cleaned_a[2].is_anomaly_flagged is True
    assert cleaned_a[3].daily_change_rate == pytest.approx(0.01, abs=1e-9)

    # 场景 B：未标注拆分因子（split_adj_factor 全为 1.0），自动检测到 2.0x 拆分比并累乘修正因子 0.5
    auto_rows = [
        EtfShareRawRow("510500.SH", days[0], 10.0e8, 1.0),
        EtfShareRawRow("510500.SH", days[1], 10.0e8, 1.0),
        EtfShareRawRow("510500.SH", days[2], 20.0e8, 1.0),  # 未标注的 1 拆 2
        EtfShareRawRow("510500.SH", days[3], 20.2e8, 1.0),  # 次日真实净流入 +1%
    ]
    cleaned_b = clean_etf_shares_series(auto_rows)
    assert cleaned_b[2].split_adj_factor == pytest.approx(0.5)
    assert cleaned_b[2].adjusted_shares == pytest.approx(10.0e8)
    assert cleaned_b[2].daily_change_rate == pytest.approx(0.0, abs=1e-12)
    assert cleaned_b[2].is_anomaly_flagged is True
    assert cleaned_b[2].anomaly_reason == "split_event(auto_2x)"
    assert cleaned_b[3].split_adj_factor == pytest.approx(0.5)
    assert cleaned_b[3].adjusted_shares == pytest.approx(10.1e8)
    assert cleaned_b[3].daily_change_rate == pytest.approx(0.01, abs=1e-9)

    # 场景 C：非拆分比例的单日 +62% 异常跳变（如联接基金转换）必须被隔离，不污染池加权速率
    jump_rows = [
        EtfShareRawRow("560010.SH", days[0], 10.0e8, 1.0),
        EtfShareRawRow("560010.SH", days[1], 16.2e8, 1.0),  # +62%，非整数拆分比
    ]
    cleaned_c = clean_etf_shares_series(jump_rows)
    assert cleaned_c[1].is_anomaly_flagged is True
    assert cleaned_c[1].anomaly_reason == "feeder_conversion_jump"
    assert cleaned_c[1].exclude_from_pool_rate is True

    # 场景 D：历史已带拆分因子（如 0.5），次日增量新行默认填 1.0 且原始份额平稳变化，必须继承 0.5 严禁误判反向拆分
    inc_rows = [
        EtfShareRawRow("159922.SZ", days[0], 60.0e8, 0.5),
        EtfShareRawRow("159922.SZ", days[1], 61.2e8, 1.0),  # 增量新行默认 1.0，实际仅 +2%
        EtfShareRawRow("159922.SZ", days[2], 62.424e8, 1.0),  # 连续次日亦为默认 1.0，实际 +2%
    ]
    cleaned_d = clean_etf_shares_series(inc_rows)
    assert cleaned_d[1].split_adj_factor == pytest.approx(0.5)
    assert cleaned_d[1].is_anomaly_flagged is False
    assert cleaned_d[1].daily_change_rate == pytest.approx(0.02, abs=1e-9)
    assert cleaned_d[2].split_adj_factor == pytest.approx(0.5)
    assert cleaned_d[2].daily_change_rate == pytest.approx(0.02, abs=1e-9)


def test_compute_l2_etf_flow_end_to_end_and_wording_discipline(tmp_path: Path) -> None:
    """端到端校验 ETF 份额速率计算：拆分日不产生虚假流入、破上轨文案严守“接近区间≠已见底”。"""
    with _make_isolated_db(tmp_path) as db:
        db.conn.execute(
            """
            INSERT INTO ref_etf_pool (thscode, name, index_family, weight, is_active, calibrated_version)
            VALUES ('510300.SH', '测试300ETF', 'hs300', 1.0, TRUE, 'draft_v0')
            """
        )
        days = _business_days(date(2026, 9, 1), 40)
        shares = 100.0e8
        rows = []
        for idx, d in enumerate(days):
            if idx == 15:
                # 1 拆 2 拆分日：原始份额翻倍，绝不可触发虚假上轨突破！
                shares *= 2.0
            elif idx >= 35:
                # 末尾 5 日持续真实净申购（每日 +2.5%），推升 5D 速率突破上轨
                shares *= 1.025
            else:
                shares *= 1.0 + (0.001 if idx % 2 == 0 else -0.001)
            rows.append(("510300.SH", d, shares, 1.0, shares, 4.0, False, None, "unit_test"))

        db.conn.executemany(
            """
            INSERT INTO raw_etf_shares_daily (
                thscode, trade_date, raw_shares, split_adj_factor, adjusted_shares,
                nav, is_anomaly_flagged, anomaly_reason, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

        res = compute_l2_etf_flow(db)
        assert res.rows_written == 40

        # 拆分当日（days[15]）的加权日份额变化率必须严格为 0.0
        split_row = db.conn.execute(
            "SELECT weighted_daily_rate, anomaly_count FROM calc_l2_etf_flow_daily WHERE trade_date = ?",
            [days[15]],
        ).fetchone()
        assert split_row[0] == pytest.approx(0.0, abs=1e-12)
        assert split_row[1] == 1

        # 末尾真实持续流入日升破上轨 → rating == '偏低'，且文案必须严格强调“接近历史低位区（接近区间≠已经见底）”
        latest = db.conn.execute(
            "SELECT band_status, rating, rationale FROM calc_l2_etf_flow_daily ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        assert latest[0] == "above_upper"
        assert latest[1] == "偏低"
        assert "接近历史低位区" in latest[2]
        assert "接近区间≠已经见底" in latest[2]


# ----------------------------------------------------------------------
# 4. 【锚一】全市场估值位置：严格按 published_at 对齐 GDP 防前视偏差
# ----------------------------------------------------------------------


def test_valuation_position_gdp_published_at_alignment(tmp_path: Path) -> None:
    with _make_isolated_db(tmp_path) as db:
        # 写入 Q2 与 Q3 GDP：Q3（09-30）于 10-18 才公布，故 10-10 严禁前视偷看 Q3 GDP！
        db.conn.executemany(
            """
            INSERT INTO raw_macro_series (series_id, obs_date, value, unit, source, published_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("cn_gdp_ttm_yi", date(2026, 6, 30), 1_000_000.0, "cny_yi", "test", datetime(2026, 7, 18)),
                ("cn_gdp_ttm_yi", date(2026, 9, 30), 2_000_000.0, "cny_yi", "test", datetime(2026, 10, 18)),
                ("full_a_total_mktcap_yi", date(2026, 10, 10), 800_000.0, "cny_yi", "test", None),
                ("full_a_total_mktcap_yi", date(2026, 10, 20), 800_000.0, "cny_yi", "test", None),
            ],
        )
        compute_l2_valuation_position(db)

        r_before = db.conn.execute(
            "SELECT gdp_obs_date, mktcap_to_gdp FROM calc_l2_valuation_position WHERE as_of_date = DATE '2026-10-10'"
        ).fetchone()
        assert r_before == (date(2026, 6, 30), pytest.approx(0.80))

        r_after = db.conn.execute(
            "SELECT gdp_obs_date, mktcap_to_gdp FROM calc_l2_valuation_position WHERE as_of_date = DATE '2026-10-20'"
        ).fetchone()
        assert r_after == (date(2026, 9, 30), pytest.approx(0.40))


# ----------------------------------------------------------------------
# 5. 【验证三】恒生指数 & 恒生科技中期趋势（只看香港；验证器非因果）
# ----------------------------------------------------------------------


def test_hk_trend_structure_and_non_causal_rationale(tmp_path: Path) -> None:
    assert classify_hk_index_structure(19000.0, 20500.0, 21000.0, 22000.0, 19500.0) == "breakdown"
    assert classify_hk_index_structure(23000.0, 21500.0, 20500.0, 22500.0, 19500.0) == "uptrend"

    _, _, r_weak, text_weak = evaluate_hk_trend_rating(
        hsi_close=19000.0, hsi_ma60=20500.0, hsi_ma120=21000.0, hsi_high_60d=22000.0, hsi_low_60d=19500.0,
        hstech_close=3200.0, hstech_ma60=3600.0, hstech_ma120=3800.0, hstech_high_60d=4100.0, hstech_low_60d=3300.0,
    )
    assert r_weak == "偏低"
    assert "验证器而非因果" in text_weak

    _, _, r_hot, _ = evaluate_hk_trend_rating(
        hsi_close=23000.0, hsi_ma60=21500.0, hsi_ma120=20500.0, hsi_high_60d=22500.0, hsi_low_60d=19500.0,
        hstech_close=4600.0, hstech_ma60=4200.0, hstech_ma120=4000.0, hstech_high_60d=4500.0, hstech_low_60d=3800.0,
    )
    assert r_hot == "偏高"

    # 端到端写入 calc_l2_hk_trend_daily
    with _make_isolated_db(tmp_path) as db:
        days = _business_days(date(2026, 1, 2), 140)
        db.conn.executemany(
            "INSERT INTO raw_macro_series (series_id, obs_date, value, unit, source) VALUES (?, ?, ?, 'points', 'test')",
            [("hsi_close", d, 22000.0 - i * 20.0) for i, d in enumerate(days)]
            + [("hstech_close", d, 4200.0 - i * 6.0) for i, d in enumerate(days)],
        )
        hk_sum = compute_l2_hk_trend(db)
        assert hk_sum.rows_written == 140
        assert hk_sum.latest_rating == "偏低"


# ----------------------------------------------------------------------
# 6. 架构红线校验：L2 所有派生表严禁出现任何打分字段，评级仅限 4 枚举
# ----------------------------------------------------------------------


def test_l2_derived_tables_no_scoring_column_and_strict_enum(tmp_path: Path) -> None:
    with _make_isolated_db(tmp_path) as db:
        cols = db.conn.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'main'
              AND table_name LIKE 'calc_l2_%'
            """
        ).fetchall()
        for tbl, col in cols:
            # 仅允许统计轨道 Z-score (`erp_zscore`)，严禁任何体检打分字段（如 score / total_score / rating_score）
            if col != "erp_zscore":
                assert "score" not in col.lower(), f"L2 派生表 {tbl} 禁止包含打分列 {col}"
        assert VALID_L2_RATINGS == {"偏高", "中性", "偏低", "N/A"}
