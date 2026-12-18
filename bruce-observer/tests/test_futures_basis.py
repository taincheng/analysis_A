"""Slice 1.4 IF 股指期货年化基差率与 HithinkRestAdapter 重试/缓存/脱敏单测。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bruce_observer.adapters.hithink_rest import HithinkApiError, HithinkRestAdapter
from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_futures_basis import (
    assign_contract_roles,
    compute_annualized_discount_rate,
    compute_l2_if_basis,
    is_dividend_season,
    is_near_expiry,
)


def test_methodology_textbook_examples() -> None:
    """严格锁定方法论原文两道验算例题（贴水为正）。"""
    # 例 1：DTE = 5 天，贴水 0.3% -> 年化基差率 +21.9%
    spot = 4000.0
    fut_5d = spot * (1.0 - 0.003)  # F < S 贴水 0.3%
    raw_5d, ann_5d = compute_annualized_discount_rate(spot, fut_5d, 5)
    assert raw_5d == pytest.approx(0.003, rel=1e-9)
    assert ann_5d == pytest.approx(0.219, rel=1e-9)  # +21.9%

    # 例 2：DTE = 90 天，贴水 0.9% -> 年化基差率 +3.65%
    fut_90d = spot * (1.0 - 0.009)  # F < S 贴水 0.9%
    raw_90d, ann_90d = compute_annualized_discount_rate(spot, fut_90d, 90)
    assert raw_90d == pytest.approx(0.009, rel=1e-9)
    assert ann_90d == pytest.approx(0.0365, rel=1e-9)  # +3.65%

    # 升水情形（F > S）：年化基差率为负
    fut_prem = spot * (1.0 + 0.005)
    raw_p, ann_p = compute_annualized_discount_rate(spot, fut_prem, 30)
    assert raw_p < 0 and ann_p < 0


def test_dte_zero_or_negative_returns_null_and_flags() -> None:
    raw_0, ann_0 = compute_annualized_discount_rate(4000.0, 3980.0, 0)
    assert raw_0 == pytest.approx(0.005)
    assert ann_0 is None

    raw_neg, ann_neg = compute_annualized_discount_rate(4000.0, 3980.0, -2)
    assert raw_neg == pytest.approx(0.005)
    assert ann_neg is None

    assert compute_annualized_discount_rate(0.0, 3980.0, 30) == (None, None)

    # 5-8 月集中分红期
    for m in range(1, 13):
        assert is_dividend_season(date(2026, m, 15)) == (m in (5, 6, 7, 8))

    assert is_near_expiry(5) is True
    assert is_near_expiry(1) is True
    assert is_near_expiry(6) is False
    assert is_near_expiry(None) is False


def test_contract_role_assignment_and_db_calc(tmp_path: Path) -> None:
    roles = assign_contract_roles(
        [
            ("IF2706.CFE", date(2027, 6, 18)),
            ("IF2612.CFE", date(2026, 12, 18)),
            ("IF2703.CFE", date(2027, 3, 19)),
            ("IF2701.CFE", date(2027, 1, 15)),
        ]
    )
    assert roles == {
        "IF2612.CFE": "near_1",
        "IF2701.CFE": "near_2",
        "IF2703.CFE": "quarter_1",
        "IF2706.CFE": "quarter_2",
    }

    cfg = load_config()
    bruce_db = tmp_path / "if_basis_test.duckdb"
    with BruceDB(cfg, bruce_db_path=bruce_db, attach_market=False, auto_migrate=True) as db:
        db.conn.execute(
            """
            INSERT INTO dim_futures_contract (thscode, ticker, name, exchange_code, variety_code, list_date, last_trade_date)
            VALUES
                ('IF2606.CFE', 'IF2606', 'IF2606', 'CFFEX', 'IF', DATE '2025-11-01', DATE '2026-06-19'),
                ('IF2609.CFE', 'IF2609', 'IF2609', 'CFFEX', 'IF', DATE '2026-01-20', DATE '2026-09-18')
            """
        )
        # 2026-06-14: 距离 IF2606 剩 5 天 (near_expiry=True, dividend_season=True); 距离 IF2609 剩 96 天
        # 2026-06-19: IF2606 到期日 DTE=0 -> annualized_discount_rate 必须为 NULL
        db.conn.execute(
            """
            INSERT INTO raw_index_daily (thscode, trade_date, close)
            VALUES
                ('000300.SH', DATE '2026-06-14', 4000.0),
                ('000300.SH', DATE '2026-06-19', 4000.0)
            """
        )
        db.conn.execute(
            """
            INSERT INTO raw_futures_daily (thscode, trade_date, close)
            VALUES
                ('IF2606.CFE', DATE '2026-06-14', 3988.0),
                ('IF2609.CFE', DATE '2026-06-14', 3960.0),
                ('IF2606.CFE', DATE '2026-06-19', 3996.0),
                ('IF2609.CFE', DATE '2026-06-19', 3964.0)
            """
        )

        summary = compute_l2_if_basis(db, cfg)
        assert summary.rows_written == 4
        assert summary.contracts_covered == 2

        r1 = db.conn.execute(
            """
            SELECT contract_role, dte_calendar_days, raw_discount_rate, annualized_discount_rate,
                   is_dividend_season, is_near_expiry
            FROM calc_l2_if_basis_daily
            WHERE trade_date = DATE '2026-06-14' AND thscode = 'IF2606.CFE'
            """
        ).fetchone()
        assert r1[0] == "near_1"
        assert r1[1] == 5
        assert r1[2] == pytest.approx(0.003)
        assert r1[3] == pytest.approx(0.219)
        assert r1[4] is True
        assert r1[5] is True

        r_exp = db.conn.execute(
            """
            SELECT dte_calendar_days, annualized_discount_rate
            FROM calc_l2_if_basis_daily
            WHERE trade_date = DATE '2026-06-19' AND thscode = 'IF2606.CFE'
            """
        ).fetchone()
        assert r_exp == (0, None)


def test_rest_adapter_retries_on_4001_and_caches_without_leaking_key(tmp_path: Path) -> None:
    cfg = load_config()
    fake_secret = "sk-fuyao-mocksecretkey987654321"
    cred_file = tmp_path / "credentials.env"
    cred_file.write_text(f"HITHINK_FINANCE_API_KEY={fake_secret}\n", encoding="utf-8")
    custom_cfg = type(cfg)(**{**cfg.__dict__, "credentials_env_path": cred_file})

    resp_4001 = MagicMock()
    resp_4001.status_code = 200
    resp_4001.headers = {}
    resp_4001.json.return_value = {"code": 4001, "message": "rate limit exceeded"}

    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.headers = {}
    resp_ok.json.return_value = {
        "code": 0,
        "message": "success",
        "data": {"timestamp": 1789036800000, "item": [{"thscode": "IF.L8", "close_basis": -10}]},
    }

    mock_session = MagicMock()
    mock_session.get.side_effect = [resp_4001, resp_ok]

    sleeps: list[float] = []
    adapter = HithinkRestAdapter(
        custom_cfg,
        session=mock_session,
        cache_dir=tmp_path / "cache",
        sleep_fn=sleeps.append,
    )

    # 第一次请求遇到 4001 后自动退避重试并成功
    res1 = adapter.get_futures_basis_latest()
    assert res1.status == "ok"
    assert len(res1.rows) == 1
    assert mock_session.get.call_count == 2
    assert len(sleeps) == 1

    # 第二次请求命中本地缓存，不再发 HTTP
    res2 = adapter.get_futures_basis_latest()
    assert res2.status == "cached"
    assert mock_session.get.call_count == 2

    # 缓存文件严禁包含 API Key
    for f in (tmp_path / "cache").glob("*.json"):
        txt = f.read_text(encoding="utf-8")
        assert fake_secret not in txt
        assert not contains_secret_leak(txt, (fake_secret,))

    # 不可重试错误（如 code=3001）不泄露 Key
    resp_err = MagicMock()
    resp_err.status_code = 200
    resp_err.headers = {}
    resp_err.json.return_value = {"code": 3001, "message": f"bad key {fake_secret}"}
    mock_session.get.side_effect = [resp_err]
    with pytest.raises(HithinkApiError) as exc_info:
        adapter.get_futures_basis_latest(force_refresh=True)
    assert fake_secret not in str(exc_info.value)


def test_rest_adapter_pagination_when_total_omitted(tmp_path: Path) -> None:
    """实盘接口省略 total 字段时，分页必须拉到最后一页（len < limit）。"""
    cfg = load_config()
    cred_file = tmp_path / "credentials.env"
    cred_file.write_text("HITHINK_FINANCE_API_KEY=sk-fuyao-mockpagekey123456\n", encoding="utf-8")
    custom_cfg = type(cfg)(**{**cfg.__dict__, "credentials_env_path": cred_file})

    p1 = MagicMock(status_code=200, headers={})
    p1.json.return_value = {
        "code": 0,
        "data": {"item": [{"thscode": f"OPT{i}.SH"} for i in range(2)]},
    }
    p2 = MagicMock(status_code=200, headers={})
    p2.json.return_value = {
        "code": 0,
        "data": {"item": [{"thscode": "OPT2.SH"}]},
    }
    mock_session = MagicMock()
    mock_session.get.side_effect = [p1, p2]

    adapter = HithinkRestAdapter(custom_cfg, session=mock_session, cache_dir=tmp_path / "cache")
    res = adapter.list_options_contracts(limit=2)
    assert len(res.rows) == 3
    assert mock_session.get.call_count == 2
