"""Phase 2 Slice 2.2：L1 环境层引擎与央行政策利率锚版本表单元测试。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l1_environment import (
    PolicyRateAnchor,
    classify_cn10y_trend_60d,
    compute_dr007_window_metrics,
    compute_hibor_zscore,
    compute_l1_environment,
    compute_rolling_pe_percentile,
    detect_fx_regime_shift,
    load_policy_anchors_yaml,
    lookup_policy_anchor,
    sync_policy_rate_anchors,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_ANCHORS_YAML = PROJECT_ROOT / "config" / "policy_rate_anchors.yaml"


def _make_isolated_db(tmp_path: Path) -> BruceDB:
    cfg = load_config(project_root=PROJECT_ROOT)
    return BruceDB(
        cfg,
        bruce_db_path=tmp_path / "test_l1.duckdb",
        attach_market=False,
        auto_migrate=True,
    )


def _insert_series(
    db: BruceDB,
    series_id: str,
    points: list[tuple[date, float]],
    unit: str = "pct",
    source: str = "unit_test",
) -> None:
    db.conn.executemany(
        """
        INSERT OR REPLACE INTO raw_macro_series
            (series_id, obs_date, value, unit, source, published_at)
        VALUES (?, ?, ?, ?, ?, NULL)
        """,
        [(series_id, d, float(v), unit, source) for d, v in points],
    )


def _business_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


# ----------------------------------------------------------------------
# 1. 政策利率锚 YAML 解析、走廊方向校验与历史切换点精确匹配
# ----------------------------------------------------------------------


def test_policy_anchors_yaml_and_regime_transitions(tmp_path: Path) -> None:
    anchors = load_policy_anchors_yaml(REAL_ANCHORS_YAML)
    assert len(anchors) == 11
    assert anchors[0].effective_date == date(2020, 2, 3)
    assert anchors[-1].effective_date == date(2026, 11, 2)

    # 早于版本表起点 → Fail-Closed None
    assert lookup_policy_anchor(anchors, date(2019, 12, 31)) is None

    # 2024-07-08 走廊创设前后精确切分
    before_corridor = lookup_policy_anchor(anchors, date(2024, 7, 7))
    assert before_corridor is not None
    assert before_corridor.omo_7d_rate == pytest.approx(1.80)
    assert before_corridor.anchor_regime == "mlf_dual"
    assert before_corridor.corridor_floor_rate is None
    assert before_corridor.corridor_ceiling_rate is None

    on_corridor = lookup_policy_anchor(anchors, date(2024, 7, 8))
    assert on_corridor is not None
    assert on_corridor.omo_7d_rate == pytest.approx(1.80)
    assert on_corridor.anchor_regime == "omo_7d_corridor"
    assert on_corridor.corridor_floor_rate == pytest.approx(1.60)
    assert on_corridor.corridor_ceiling_rate == pytest.approx(2.30)

    # 2025-05-08 降息至 1.40%，走廊 [1.20%, 1.90%]
    may_2025 = lookup_policy_anchor(anchors, date(2025, 5, 8))
    assert may_2025 is not None
    assert may_2025.omo_7d_rate == pytest.approx(1.40)
    assert may_2025.corridor_floor_rate == pytest.approx(1.20)
    assert may_2025.corridor_ceiling_rate == pytest.approx(1.90)

    # 2026-11-01 仍适用 7D OMO 1.40%；2026-11-02 起（［2026］第13号）切换为隔夜 1.25% [1.05%, 1.75%]
    pre_switch = lookup_policy_anchor(anchors, date(2026, 11, 1))
    assert pre_switch is not None
    assert pre_switch.omo_7d_rate == pytest.approx(1.40)
    assert pre_switch.anchor_regime == "omo_7d_corridor"

    post_switch = lookup_policy_anchor(anchors, date(2026, 11, 2))
    assert post_switch is not None
    assert post_switch.omo_7d_rate == pytest.approx(1.25)
    assert post_switch.anchor_regime == "omo_on_corridor"
    assert post_switch.corridor_floor_rate == pytest.approx(1.05)
    assert post_switch.corridor_ceiling_rate == pytest.approx(1.75)
    assert post_switch.tool_label == "隔夜OMO"

    # 走廊方向写反（把正回购当上限）必须抛 ValueError 拦截
    bad_yaml = tmp_path / "bad_anchors.yaml"
    bad_yaml.write_text(
        """
anchors:
  - effective_date: "2024-07-08"
    omo_7d_rate: 1.80
    corridor_floor_bp: 50.0
    corridor_ceiling_bp: -20.0
    anchor_regime: "omo_7d_corridor"
    note: "方向颠倒测试"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="走廊方向非法"):
        load_policy_anchors_yaml(bad_yaml)


def test_sync_policy_anchors_idempotent(tmp_path: Path) -> None:
    with _make_isolated_db(tmp_path) as db:
        s1 = sync_policy_rate_anchors(db, yaml_path=REAL_ANCHORS_YAML)
        s2 = sync_policy_rate_anchors(db, yaml_path=REAL_ANCHORS_YAML)
        assert s1.rows_loaded == 11
        assert s2.rows_loaded == 11
        cnt = db.conn.execute("SELECT COUNT(*) FROM ref_policy_rate_anchors").fetchone()[0]
        assert cnt == 11
        row = db.conn.execute(
            """
            SELECT omo_7d_rate, corridor_floor_rate, corridor_ceiling_rate, anchor_regime
            FROM ref_policy_rate_anchors
            WHERE effective_date = DATE '2026-11-02'
            """
        ).fetchone()
        assert row == (1.25, 1.05, 1.75, "omo_on_corridor")


# ----------------------------------------------------------------------
# 2. 沪深 300 PE 滚动分位（混频去偏 & 样本不足 Fail-Closed）
# ----------------------------------------------------------------------


def test_rolling_pe_percentile_mixed_frequency_debias_and_fail_closed() -> None:
    # 构造 5 年月频历史（2021-12 ~ 2026-10，共 59 个月，PE 线性分布在 10.0 ~ 12.9）
    dates: list[date] = []
    values: list[float] = []
    yr, mo = 2021, 12
    for i in range(59):
        dates.append(date(yr, mo, 28))
        values.append(10.0 + i * 0.05)  # max = 12.90
        mo += 1
        if mo > 12:
            mo = 1
            yr += 1

    # 2026-11 与 2026-12 突然转为日频（共 20 天，值均在 13.8 ~ 14.0）
    # 若不做月频去偏，14.0 之前的 19 个日频点都会落在 13.8~14.0 之间，但 13.85 就会被严重拉低分位
    tail_days = _business_days(date(2026, 11, 20), 20)
    for j, d in enumerate(tail_days):
        dates.append(d)
        # 2026-12 最后一个值设为 13.85（严格高于前 59 个历史月，仅略低于本月某日 14.05）
        values.append(14.05 if j < 19 else 13.85)

    as_of = tail_days[-1]
    pct_5y = compute_rolling_pe_percentile(dates, values, as_of, years=5)
    assert pct_5y is not None
    # 经自然月归并后，61 个月里 2026-12 取最新值 13.85，仅低于 2026-11 的 14.05，分位应为 59/60 = 0.9833
    assert pct_5y == pytest.approx(59.0 / 60.0, abs=1e-4)

    # 10Y 窗口覆盖不足（仅 5 年历史 < 80% * 10Y）必须返回 None（Fail-Closed）
    pct_10y = compute_rolling_pe_percentile(dates, values, as_of, years=10)
    assert pct_10y is None


# ----------------------------------------------------------------------
# 3. 10Y 国债 60D 趋势与 DR007 跨锚点走廊触顶计数
# ----------------------------------------------------------------------


def test_cn10y_trend_classification() -> None:
    assert classify_cn10y_trend_60d(1.50, 1.65, flat_threshold_bp=10.0) == "down"
    assert classify_cn10y_trend_60d(1.75, 1.60, flat_threshold_bp=10.0) == "up"
    assert classify_cn10y_trend_60d(1.62, 1.60, flat_threshold_bp=10.0) == "flat"
    assert classify_cn10y_trend_60d(1.60, None) == "na"
    assert classify_cn10y_trend_60d(None, 1.60) == "na"


def test_dr007_corridor_touches_respect_historical_anchor_switch() -> None:
    anchors = load_policy_anchors_yaml(REAL_ANCHORS_YAML)

    # 场景 A：2024-07-08 走廊创设之前 → corridor_ceiling_touch_20d 必为 None
    pre_corridor = [
        (date(2024, 6, 20), 1.90),
        (date(2024, 6, 21), 2.10),
        (date(2024, 6, 24), 2.35),
    ]
    avg_pre, sp_pre, touch_pre = compute_dr007_window_metrics(pre_corridor, anchors)
    assert avg_pre == pytest.approx((1.90 + 2.10 + 2.35) / 3.0)
    assert sp_pre is not None
    assert touch_pre is None

    # 场景 B：跨越 2026-11-02 政策锚切换（旧上限 1.90% → 新上限 1.75%，buffer=5bp）
    # 10-30 的 1.73% 远低于旧上限 1.90%（不触顶）；11-03 的 1.72% 逼近新上限 1.75%（>= 1.70%，计为 1 次触顶）
    # 11-04 的 1.78% 突破新上限 1.75%（计为第 2 次触顶）
    cross_switch = [
        (date(2026, 10, 30), 1.73),  # 锚 1.40, 上限 1.90 → spread +33bp, 未触顶
        (date(2026, 11, 2), 1.35),   # 锚 1.25, 上限 1.75 → spread +10bp, 未触顶
        (date(2026, 11, 3), 1.72),   # 锚 1.25, 上限 1.75 → spread +47bp, 触顶 #1
        (date(2026, 11, 4), 1.78),   # 锚 1.25, 上限 1.75 → spread +53bp, 触顶 #2
    ]
    _, avg_sp, touches = compute_dr007_window_metrics(cross_switch, anchors, touch_buffer_bp=5.0)
    assert touches == 2
    assert avg_sp == pytest.approx((33.0 + 10.0 + 47.0 + 53.0) / 4.0, abs=1e-4)


# ----------------------------------------------------------------------
# 4. CNH HIBOR Z-score 飙升检测 & 2025-04+ 汇率范式切换标记
# ----------------------------------------------------------------------


def test_hibor_zscore_and_fx_regime_shift() -> None:
    calm_hist = [1.45 + (i % 5) * 0.03 for i in range(60)]
    z_normal = compute_hibor_zscore(1.50, calm_hist)
    z_spike = compute_hibor_zscore(5.40, calm_hist)
    assert z_normal is not None and abs(z_normal) < 2.0
    assert z_spike is not None and z_spike > 2.5

    # 2025-01 强干预/贬值老范式：深度倒挂 + HIBOR 飙升 + 人民币走弱 → False
    assert (
        detect_fx_regime_shift(
            cn_us_10y_spread_bp=-310.0,
            usdcnh=7.36,
            usdcnh_chg_60d_pct=+3.2,
            usdcnh_chg_120d_pct=+1.4,
            cnh_hibor_1w=5.40,
            hibor_spike=True,
        )
        is False
    )

    # 2025-12 / 2026 顺差结汇新范式：深度倒挂 + HIBOR 宽松 + 人民币走强 → True
    assert (
        detect_fx_regime_shift(
            cn_us_10y_spread_bp=-340.0,
            usdcnh=6.71,
            usdcnh_chg_60d_pct=-0.05,
            usdcnh_chg_120d_pct=-1.15,
            cnh_hibor_1w=1.46,
            hibor_spike=False,
        )
        is True
    )

    # 任一关键字段缺失 → Fail-Closed None
    assert (
        detect_fx_regime_shift(
            cn_us_10y_spread_bp=None,
            usdcnh=6.71,
            usdcnh_chg_60d_pct=-1.0,
            usdcnh_chg_120d_pct=-2.0,
            cnh_hibor_1w=1.46,
            hibor_spike=False,
        )
        is None
    )


# ----------------------------------------------------------------------
# 5. 端到端 compute_l1_environment：覆盖不足、偏松、偏紧、紧平衡与零择时红线
# ----------------------------------------------------------------------


def test_compute_l1_environment_fail_closed_insufficient_data(tmp_path: Path) -> None:
    with _make_isolated_db(tmp_path) as db:
        # 仅写入 1 条孤独序列（无利率趋势、无 DR007、无汇率息差）→ 有效维度 0/3 → 数据不足
        _insert_series(
            db,
            "hs300_pe_ttm",
            [(date(2026, 12, 17), 14.0)],
            unit="multiple",
        )
        res = compute_l1_environment(db, yaml_path=REAL_ANCHORS_YAML)
        assert res.anchors_loaded == 11
        assert res.rows_written == 1
        assert res.latest_regime == "数据不足"

        row = db.conn.execute(
            "SELECT overall_regime, hs300_pe_pct_5y, dr007, fx_regime_shift_flag FROM calc_l1_environment"
        ).fetchone()
        assert row == ("数据不足", None, None, None)


def test_compute_l1_environment_end_to_end_regimes(tmp_path: Path) -> None:
    with _make_isolated_db(tmp_path) as db:
        # 构造 5 年月频 PE（10.0 ~ 16.0）便于覆盖 5Y 滚动分位
        pe_points: list[tuple[date, float]] = []
        yr, mo = 2021, 1
        for i in range(60):
            pe_points.append((date(yr, mo, 28), 10.0 + (i % 12) * 0.5))
            mo += 1
            if mo > 12:
                mo = 1
                yr += 1
        # 2026 年 11 月处于极低 PE（10.1），2026 年 12 月升至高位（15.6）
        days = _business_days(date(2026, 6, 1), 155)
        pe_points.extend([(d, 10.1) for d in days[:125]])
        pe_points.extend([(d, 15.6) for d in days[125:]])
        _insert_series(db, "hs300_pe_ttm", pe_points, unit="multiple")

        # 构造三段鲜明宏观阶段：
        # Phase A（days[0..124]，截至 ~2026-11-20）：利率下行 + 低 PE + DR007 贴近新锚 1.25% + 汇率范式切换 → 偏松
        # Phase B（days[125..144]，满 20 交易日）：利率走平 + 高 PE + DR007 +9bp(未触上限) + 汇率范式切换 → 紧平衡
        # Phase C（days[145..154]）：利率急升 + 高 PE + DR007 连续触及新上限 1.75% + HIBOR 飙升 → 偏紧
        cgb_pts: list[tuple[date, float]] = []
        ust_pts: list[tuple[date, float]] = []
        dr_pts: list[tuple[date, float]] = []
        ncd_pts: list[tuple[date, float]] = []
        fx_pts: list[tuple[date, float]] = []
        hibor_pts: list[tuple[date, float]] = []
        omo_pts: list[tuple[date, float]] = []

        for idx, d in enumerate(days):
            if idx < 125:
                cgb_pts.append((d, 1.85 - idx * 0.003))  # 持续下行 > 18bp
                ust_pts.append((d, 4.80))
                # 2026-11-02 前贴近 1.40，之后贴近 1.25
                dr_val = 1.38 if d < date(2026, 11, 2) else 1.24
                dr_pts.append((d, dr_val))
                ncd_pts.append((d, 1.42))
                fx_pts.append((d, 7.05 - idx * 0.003))  # 人民币持续走强
                hibor_pts.append((d, 1.45 + (idx % 3) * 0.04))
                omo_pts.append((d, 200.0))
            elif idx < 145:
                cgb_pts.append((d, 1.48))
                ust_pts.append((d, 4.90))
                dr_pts.append((d, 1.34))  # 相对 1.25 锚 +9bp（连续 20 日均处于紧平衡区间）
                ncd_pts.append((d, 1.45))
                fx_pts.append((d, 6.68))
                hibor_pts.append((d, 1.48))
                omo_pts.append((d, 50.0))
            else:
                # 利率急升至 1.88%（相对 60D 前明显上行），DR007 多次触及 1.75% 上限，HIBOR 飙升
                cgb_pts.append((d, 1.88))
                ust_pts.append((d, 4.90))
                dr_pts.append((d, 1.76))  # 突破 1.75% 上限！
                ncd_pts.append((d, 1.80))
                fx_pts.append((d, 7.15))  # 快速走弱
                hibor_pts.append((d, 5.20))  # 突发飙升
                omo_pts.append((d, -500.0))

        _insert_series(db, "cn_10y_cgb", cgb_pts)
        _insert_series(db, "us_10y_ust", ust_pts)
        _insert_series(db, "dr007", dr_pts)
        _insert_series(db, "ncd_1y_aaa", ncd_pts)
        _insert_series(db, "usdcnh", fx_pts, unit="ratio")
        _insert_series(db, "cnh_hibor_1w", hibor_pts)
        _insert_series(db, "omo_net_injection", omo_pts, unit="cny_yi")

        summary = compute_l1_environment(db, yaml_path=REAL_ANCHORS_YAML)
        assert summary.rows_written == len(days)
        assert summary.latest_regime == "偏紧"

        # 核验三个阶段的截点状态
        dt_loose = days[124]
        dt_bal = days[144]
        dt_tight = days[154]

        r_loose = db.conn.execute(
            """
            SELECT overall_regime, omo_7d_anchor, corridor_ceiling_touch_20d,
                   fx_regime_shift_flag, cn_10y_trend_60d, rationale
            FROM calc_l1_environment WHERE as_of_date = ?
            """,
            [dt_loose],
        ).fetchone()
        assert r_loose[0] == "偏松"
        assert r_loose[1] == pytest.approx(1.25)
        assert r_loose[2] == 0
        assert r_loose[3] is True
        assert r_loose[4] == "down"

        r_bal = db.conn.execute(
            "SELECT overall_regime, corridor_ceiling_touch_20d, rationale FROM calc_l1_environment WHERE as_of_date = ?",
            [dt_bal],
        ).fetchone()
        assert r_bal[0] == "紧平衡"
        assert r_bal[1] == 0

        r_tight = db.conn.execute(
            """
            SELECT overall_regime, omo_7d_anchor, corridor_ceiling_touch_20d,
                   fx_regime_shift_flag, cn_10y_trend_60d, rationale
            FROM calc_l1_environment WHERE as_of_date = ?
            """,
            [dt_tight],
        ).fetchone()
        assert r_tight[0] == "偏紧"
        assert r_tight[1] == pytest.approx(1.25)
        assert r_tight[2] >= 2
        assert r_tight[3] is False
        assert r_tight[4] == "up"

        # 合规红线：严禁出现买卖/择时/仓位指令词
        forbidden_words = ("建议买入", "建议卖出", "目标点位", "满仓", "空仓", "抄底", "逃顶")
        all_rationales = db.conn.execute("SELECT rationale FROM calc_l1_environment").fetchall()
        for (text,) in all_rationales:
            for w in forbidden_words:
                assert w not in text
