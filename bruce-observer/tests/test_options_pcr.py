"""Slice 1.5 期权 PCR 模块单测：Call/Put 解析、商品隔离、300/500 隔离、Volume/OI 隔离、除零 N/A。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l3_options_pcr import (
    compute_l3_options_pcr,
    compute_safe_pcr,
    is_matching_equity_option,
    parse_option_metadata,
)


def test_parse_option_metadata_covers_cffex_sse_szse_and_conflicts() -> None:
    # 中金所 300 股指期权
    assert parse_option_metadata("IO2612-C-4000.CFE", "IO2612-C-4000", "沪深300 2612购4000") == (
        "call",
        4000.0,
        "rule",
    )
    assert parse_option_metadata("IO2612-P-3850.CFE", "IO2612-P-3850", "沪深300 2612沽3850") == (
        "put",
        3850.0,
        "rule",
    )

    # 上交所 300ETF / 500ETF 期权（含除权调整 A 合约）
    ot, strike, by = parse_option_metadata("10011443.SH", "510300C2612M04400", "300ETF购12月4400")
    assert (ot, by) == ("call", "rule")
    assert strike == pytest.approx(4.4)

    ot2, strike2, by2 = parse_option_metadata("10011461.SH", "510500P2612A07500", "500ETF沽12月7367A")
    assert (ot2, by2) == ("put", "rule")
    assert strike2 == pytest.approx(7.367)

    # 深交所 300ETF / 500ETF 期权
    ot3, strike3, by3 = parse_option_metadata("90007429.SZ", "159919C2612M004600", "沪深300ETF购12月4600")
    assert (ot3, by3) == ("call", "rule")
    assert strike3 == pytest.approx(4.6)

    # 仅名称可辨识时兜底
    assert parse_option_metadata("X001.SH", "UNKNOWN", "某期权沽12月3000")[0] == "put"

    # 代码与名称冲突时必须保守返回 None（交给 detail API）
    assert parse_option_metadata("IO2612-C-4000.CFE", "IO2612-C-4000", "错误名称沽4000") == (
        None,
        None,
        None,
    )
    # 完全未知时返回 None
    assert parse_option_metadata("999999.SH", "XYZ123", "神秘合约") == (None, None, None)


def test_commodity_io_and_mo_are_strictly_rejected() -> None:
    targets = {"IO", "510300O", "510500O", "MO"}

    # 大商所铁矿石期权（variety_code 也叫 IO）必须被彻底拦截！
    dce_iron_ore = {
        "thscode": "I2702-C-580.DCE",
        "variety_code": "IO",
        "exchange_code": "DCE",
    }
    assert is_matching_equity_option(dce_iron_ore, targets) is None

    # 大商所豆粕期权（variety_code 也叫 MO）必须被彻底拦截！
    dce_meal = {
        "thscode": "M2703-C-2600.DCE",
        "variety_code": "MO",
        "exchange_code": "DCE",
    }
    assert is_matching_equity_option(dce_meal, targets) is None

    # 中金所 300 股指期权合法通过
    cffex_io = {
        "thscode": "IO2612-C-4000.CFE",
        "variety_code": "IO",
        "exchange_code": "CFFEX",
    }
    spec = is_matching_equity_option(cffex_io, targets)
    assert spec is not None and spec.underlying_group == "hs300_idx"


def test_pcr_strict_isolation_and_zero_denom_fail_closed(tmp_path: Path) -> None:
    assert compute_safe_pcr(100.0, 0.0) is None
    assert compute_safe_pcr(100.0, -1.0) is None
    assert compute_safe_pcr(None, 100.0) is None
    assert compute_safe_pcr(150.0, 100.0) == pytest.approx(1.5)

    cfg = load_config()
    bruce_db = tmp_path / "pcr_isolation.duckdb"

    with BruceDB(cfg, bruce_db_path=bruce_db, attach_market=False, auto_migrate=True) as db:
        # 写入 300 (510300O)、500 (510500O)、IO (CFFEX) 以及故意混入的 DCE 铁矿石 IO
        db.conn.execute(
            """
            INSERT INTO dim_options_contract (
                thscode, ticker, name, exchange_code, variety_code, underlying_group,
                option_type, strike_price, list_date, last_trade_date, parsed_by
            ) VALUES
                ('10001.SH', '510300C2612M04000', '300ETF购12月4000', 'SSE', '510300O', 'hs300_etf', 'call', 4.0, DATE '2026-11-01', DATE '2026-12-23', 'rule'),
                ('10002.SH', '510300P2612M04000', '300ETF沽12月4000', 'SSE', '510300O', 'hs300_etf', 'put',  4.0, DATE '2026-11-01', DATE '2026-12-23', 'rule'),
                ('20001.SH', '510500C2612M06000', '500ETF购12月6000', 'SSE', '510500O', 'csi500_etf', 'call', 6.0, DATE '2026-11-01', DATE '2026-12-23', 'rule'),
                ('20002.SH', '510500P2612M06000', '500ETF沽12月6000', 'SSE', '510500O', 'csi500_etf', 'put',  6.0, DATE '2026-11-01', DATE '2026-12-23', 'rule'),
                ('IO2612-C-4000.CFE', 'IO2612-C-4000', '沪深300 2612购4000', 'CFFEX', 'IO', 'hs300_idx', 'call', 4000.0, DATE '2026-11-01', DATE '2026-12-18', 'rule'),
                ('IO2612-P-4000.CFE', 'IO2612-P-4000', '沪深300 2612沽4000', 'CFFEX', 'IO', 'hs300_idx', 'put',  4000.0, DATE '2026-11-01', DATE '2026-12-18', 'rule'),
                ('I2702-C-580.DCE', 'I2702-C-580', '铁矿石2702购580', 'DCE', 'IO', 'other', 'call', 580.0, DATE '2026-11-01', DATE '2027-01-19', 'rule')
            """
        )

        # 构造 6 个交易日（12-11 ~ 12-18），验证：
        # - 510300O: Vol PCR = 200/100 = 2.0, OI PCR = 250/500 = 0.5（严格隔离 Volume 与 OI）
        # - 510500O: Vol PCR = 60/100 = 0.6, OI PCR = 900/300 = 3.0（与 300 完全隔离）
        # - IO: 第 6 日设 call_volume = 0 -> volume_pcr 必须为 NULL，但 oi_pcr 正常；且铁矿石超大成交量 999999 绝不得污染 IO！
        days = [date(2026, 12, 11) + timedelta(days=i) for i in range(6)]
        for idx, d in enumerate(days):
            db.conn.executemany(
                "INSERT INTO raw_options_daily (thscode, trade_date, volume, open_interest) VALUES (?, ?, ?, ?)",
                [
                    ("10001.SH", d, 100.0, 500.0),
                    ("10002.SH", d, 200.0, 250.0),
                    ("20001.SH", d, 100.0, 300.0),
                    ("20002.SH", d, 60.0, 900.0),
                    ("IO2612-C-4000.CFE", d, 0.0 if idx == 5 else 100.0, 400.0),
                    ("IO2612-P-4000.CFE", d, 80.0, 480.0),
                    ("I2702-C-580.DCE", d, 999999.0, 999999.0),
                ],
            )

        summary = compute_l3_options_pcr(db, cfg, varieties=("IO", "510300O", "510500O"))
        assert summary.rows_written == 18
        assert summary.varieties == ("510300O", "510500O", "IO")

        # 1. 验证 510300O 与 510500O 绝不混算，Volume 与 OI 绝不混算
        r300 = db.conn.execute(
            """
            SELECT volume_pcr, oi_pcr, volume_pcr_ma5, oi_pcr_ma5, coverage_ratio, is_expiry_week
            FROM calc_l3_options_pcr_daily
            WHERE variety_code = '510300O' AND trade_date = ?
            """,
            [days[4]],  # 2026-12-15，距 12-23 到期还有 8 天 -> is_expiry_week=False
        ).fetchone()
        assert r300[0] == pytest.approx(2.0)
        assert r300[1] == pytest.approx(0.5)
        assert r300[2] == pytest.approx(2.0)
        assert r300[3] == pytest.approx(0.5)
        assert r300[4] == pytest.approx(1.0)
        assert r300[5] is False

        r500 = db.conn.execute(
            "SELECT volume_pcr, oi_pcr FROM calc_l3_options_pcr_daily WHERE variety_code = '510500O' AND trade_date = ?",
            [days[4]],
        ).fetchone()
        assert r500[0] == pytest.approx(0.6)
        assert r500[1] == pytest.approx(3.0)

        # 2. 验证 IO 未受铁矿石 999999 污染，且第 6 天 call_volume=0 时 volume_pcr 为 NULL、交割周为 True
        rio_normal = db.conn.execute(
            "SELECT volume_pcr, oi_pcr, is_expiry_week FROM calc_l3_options_pcr_daily WHERE variety_code = 'IO' AND trade_date = ?",
            [days[0]],  # 12-11，距 12-18 剩 7 天 -> False
        ).fetchone()
        assert rio_normal[0] == pytest.approx(0.8)  # 80 / 100（绝非 80 / 1000099）
        assert rio_normal[1] == pytest.approx(1.2)  # 480 / 400
        assert rio_normal[2] is False

        rio_zero = db.conn.execute(
            "SELECT volume_pcr, oi_pcr, is_expiry_week FROM calc_l3_options_pcr_daily WHERE variety_code = 'IO' AND trade_date = ?",
            [days[5]],  # 12-16，距 12-18 剩 2 天 -> True
        ).fetchone()
        assert rio_zero[0] is None
        assert rio_zero[1] == pytest.approx(1.2)
        assert rio_zero[2] is True
