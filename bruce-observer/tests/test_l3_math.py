"""Slice 1.3 L3 波动层微观结构数学与边界条件单测。

验证覆盖：
1. 除权除息日（v_daily 原价下跌但 v_daily_hfq 上涨/真实涨跌）不产生假跌；
2. 忽略平盘时 `amount_price_spread > 0 <=> trin < 1` 严格数学等价；
3. 全涨日、全跌日等零分母边界：`trin is None` 且 `trin_status == 'na_zero_denom'`；
4. 平盘浮点精度容差 `1e-9 * prev_hfq_close` 正确归为 flat；
5. 双口径隔离（`all_a` 含 `.BJ`，`sh_sz` 剔除 `.BJ`）及停牌/IPO 首日剔除。
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l3_microstructure import (
    classify_breadth_spread_trin_regime,
    compute_l3_market_microstructure,
)


def _create_synthetic_market_db(path: Path, rows: list[tuple]) -> None:
    """构造与上游 CLI market.duckdb 一致的最小合成库（含 v_daily 与 v_daily_hfq）。"""
    conn = duckdb.connect(str(path))
    conn.execute(
        """
        CREATE TABLE raw_kline_daily (
            thscode VARCHAR NOT NULL,
            date DATE NOT NULL,
            open DOUBLE NOT NULL,
            high DOUBLE NOT NULL,
            low DOUBLE NOT NULL,
            close DOUBLE NOT NULL,
            prev_close DOUBLE,
            volume DOUBLE NOT NULL,
            amount DOUBLE NOT NULL
        );
        CREATE TABLE calc_adjust_factor_daily (
            thscode VARCHAR NOT NULL,
            date DATE NOT NULL,
            backward_factor DOUBLE NOT NULL
        );
        CREATE VIEW v_daily AS
        SELECT thscode, date, open, high, low, close, prev_close, volume, amount
        FROM raw_kline_daily;
        CREATE VIEW v_daily_hfq AS
        SELECT
            d.thscode,
            d.date,
            d.open * COALESCE(f.backward_factor, 1.0) AS open,
            d.high * COALESCE(f.backward_factor, 1.0) AS high,
            d.low * COALESCE(f.backward_factor, 1.0) AS low,
            d.close * COALESCE(f.backward_factor, 1.0) AS close,
            d.volume,
            d.amount
        FROM raw_kline_daily d
        LEFT JOIN calc_adjust_factor_daily f USING (thscode, date);
        """
    )
    for thscode, dt, raw_close, bfactor, vol, amt in rows:
        conn.execute(
            "INSERT INTO raw_kline_daily VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            [thscode, dt, raw_close, raw_close, raw_close, raw_close, vol, amt],
        )
        conn.execute(
            "INSERT INTO calc_adjust_factor_daily VALUES (?, ?, ?)",
            [thscode, dt, bfactor],
        )
    conn.close()


def test_ex_dividend_no_false_drop_and_float_flat_tolerance(tmp_path: Path) -> None:
    d1 = date(2026, 6, 25)
    d2 = date(2026, 6, 26)
    # 600519.SH 除权日：原价从 1500 跌到 1480（看似跌），但后复权因子由 1.0 变为 1.03 -> 复权价 1524.4 > 1500（真实上涨！）
    # 000001.SZ 平盘浮点尾差：10.0 * 1.3 vs (10.0 + 1e-12) * 1.3 -> 应在 1e-9 容差内判为 flat
    # 000002.SZ 正常下跌
    # 300001.SZ d2 停牌（volume=0, amount=0），应被剔除
    # 688001.SH d2 IPO 首日（无前收），应被剔除
    # 830001.BJ 北交所上涨，仅应计入 all_a 不计入 sh_sz
    rows = [
        ("600519.SH", d1, 1500.0, 1.0, 1000.0, 500.0),
        ("600519.SH", d2, 1480.0, 1.03, 1000.0, 600.0),
        ("000001.SZ", d1, 10.0, 1.3, 1000.0, 200.0),
        ("000001.SZ", d2, 10.0 + 1e-12, 1.3, 1000.0, 100.0),
        ("000002.SZ", d1, 20.0, 1.0, 1000.0, 300.0),
        ("000002.SZ", d2, 19.0, 1.0, 1000.0, 300.0),
        ("300001.SZ", d1, 15.0, 1.0, 1000.0, 100.0),
        ("300001.SZ", d2, 15.0, 1.0, 0.0, 0.0),
        ("688001.SH", d2, 50.0, 1.0, 1000.0, 400.0),
        ("830001.BJ", d1, 8.0, 1.0, 500.0, 50.0),
        ("830001.BJ", d2, 9.0, 1.0, 500.0, 50.0),
    ]
    market_db = tmp_path / "syn_market.duckdb"
    bruce_db = tmp_path / "syn_bruce.duckdb"
    _create_synthetic_market_db(market_db, rows)

    cfg = load_config()
    with BruceDB(cfg, bruce_db_path=bruce_db, market_db_path=market_db) as db:
        summary = compute_l3_market_microstructure(db, cfg)
        assert summary.rows_written == 2  # d1 无前收自然跳过，仅 d2 有 all_a 和 sh_sz

        sh_sz = db.conn.execute(
            """
            SELECT n_total, n_up, n_down, n_flat, total_amount, up_amount, down_amount,
                   flat_amount, breadth, amount_price_spread, trin, trin_status
            FROM calc_l3_market_daily
            WHERE trade_date = ? AND universe = 'sh_sz'
            """,
            [d2],
        ).fetchone()
        assert sh_sz[:4] == (3, 1, 1, 1)  # 600519 up, 000002 down, 000001 flat
        assert sh_sz[4:8] == pytest.approx((1000.0, 600.0, 300.0, 100.0))
        assert sh_sz[8] == pytest.approx(1 / 3)
        assert sh_sz[9] == pytest.approx(0.6 - 1 / 3)
        # TRIN = (1/1) / (600/300) = 0.5
        assert sh_sz[10] == pytest.approx(0.5)
        assert sh_sz[11] == "ok"

        all_a = db.conn.execute(
            "SELECT n_total, n_up, n_down, n_flat FROM calc_l3_market_daily WHERE trade_date = ? AND universe = 'all_a'",
            [d2],
        ).fetchone()
        assert all_a == (4, 2, 1, 1)  # 多了 830001.BJ 上涨


def test_zero_denom_trin_is_null_and_collinearity_holds(tmp_path: Path) -> None:
    base_dt = date(2026, 1, 5)
    days = [base_dt + timedelta(days=i) for i in range(8)]
    # 构造 4 只股票，无平盘，测试：
    # day 1: 1大票涨(800), 3小票跌(各100) -> Spread > 0, TRIN < 1
    # day 2: 1大票跌(800), 3小票涨(各100) -> Spread < 0, TRIN > 1
    # day 3: 全涨 (n_down = 0) -> TRIN MUST BE NULL, trin_status = 'na_zero_denom'
    # day 4: 全跌 (up_amount = 0) -> TRIN MUST BE NULL, trin_status = 'na_zero_denom'
    # day 5..7: 常规交易日，测试 5 日量比在有满 5 日前值后准确计算
    prices_and_amts = {
        "600001.SH": [
            (10.0, 100), (11.0, 800), (10.0, 800), (11.0, 200), (10.0, 200),
            (11.0, 500), (10.5, 400), (11.5, 1000),
        ],
        "600002.SH": [
            (10.0, 100), (9.0, 100), (10.0, 100), (11.0, 100), (10.0, 100),
            (10.5, 100), (10.0, 100), (10.5, 200),
        ],
        "000001.SZ": [
            (10.0, 100), (9.0, 100), (10.0, 100), (11.0, 100), (10.0, 100),
            (9.5, 100), (10.5, 100), (10.0, 200),
        ],
        "000002.SZ": [
            (10.0, 100), (9.0, 100), (10.0, 100), (11.0, 100), (10.0, 100),
            (9.5, 100), (9.0, 100), (9.5, 200),
        ],
    }
    rows = []
    for sym, series in prices_and_amts.items():
        for dt, (px, amt) in zip(days, series):
            rows.append((sym, dt, px, 1.0, 1000.0, float(amt)))

    market_db = tmp_path / "col_market.duckdb"
    bruce_db = tmp_path / "col_bruce.duckdb"
    _create_synthetic_market_db(market_db, rows)

    cfg = load_config()
    with BruceDB(cfg, bruce_db_path=bruce_db, market_db_path=market_db) as db:
        compute_l3_market_microstructure(db, cfg)
        res = db.conn.execute(
            """
            SELECT trade_date, n_up, n_down, amount_price_spread, trin, trin_status, vol_ratio_5d, total_amount
            FROM calc_l3_market_daily
            WHERE universe = 'sh_sz'
            ORDER BY trade_date
            """
        ).fetchall()

    by_date = {r[0]: r for r in res}

    # Day 1 (index 1): 大票涨吸金 -> Spread > 0 <=> TRIN < 1
    _, n_up, n_down, sp1, tr1, st1, vr1, _ = by_date[days[1]]
    assert (n_up, n_down) == (1, 3)
    assert sp1 > 0 and tr1 < 1 and st1 == "ok"
    assert vr1 is None  # 不满 5 日前值必须为 NULL

    # Day 2 (index 2): 大票跌、小票涨 -> Spread < 0 <=> TRIN > 1
    _, n_up, n_down, sp2, tr2, st2, _, _ = by_date[days[2]]
    assert (n_up, n_down) == (3, 1)
    assert sp2 < 0 and tr2 > 1 and st2 == "ok"

    # Day 3 (index 3): 全涨 (n_down=0) -> TRIN 必须为 NULL
    _, n_up, n_down, _, tr3, st3, _, _ = by_date[days[3]]
    assert (n_up, n_down) == (4, 0)
    assert tr3 is None and st3 == "na_zero_denom"

    # Day 4 (index 4): 全跌 (up_amount=0) -> TRIN 必须为 NULL
    _, n_up, n_down, _, tr4, st4, _, _ = by_date[days[4]]
    assert (n_up, n_down) == (0, 4)
    assert tr4 is None and st4 == "na_zero_denom"

    # 所有非平盘且有效 TRIN 的交易日，严格满足 (Spread > 0) == (TRIN < 1)
    for dt_k, row in by_date.items():
        sp, tr, st = row[3], row[4], row[5]
        if st == "ok" and sp != 0 and tr != 1:
            assert (sp > 0) == (tr < 1), f"共线性恒等式违背于 {dt_k}: sp={sp}, tr={tr}"

    # Day 6 (index 6，第 6 个有前收的交易日，前 5 日总成交额均值 = (1100+1100+500+500+800)/5 = 800；当日 700 -> vr=700/800)
    _, _, _, _, _, _, vr6, tot6 = by_date[days[6]]
    assert tot6 == pytest.approx(700.0)
    assert vr6 == pytest.approx(700.0 / 800.0)


def test_regime_label_merges_into_single_dimension_without_timing_advice() -> None:
    lbl_fake_red = classify_breadth_spread_trin_regime(0.35, 0.15)
    assert "假红" in lbl_fake_red
    assert classify_breadth_spread_trin_regime(0.85, 0.01) == "普涨·均衡参与"
    assert classify_breadth_spread_trin_regime(0.15, -0.08) == "普跌·大票领跌失血"
    assert classify_breadth_spread_trin_regime(None, 0.05) == "数据不足"
    for bad_word in ("买入", "卖出", "抄底", "逃顶", "加仓", "清仓"):
        assert bad_word not in lbl_fake_red
