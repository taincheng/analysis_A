"""Phase 2 Slice 2.1 公开免费数据源适配器与 Fail-Closed 隔离单测。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bruce_observer.adapters.base import PublicSourceError, call_with_timeout_and_retry
from bruce_observer.adapters.hithink_rest import HithinkRestAdapter
from bruce_observer.adapters.macro_public import (
    MacroObsRow,
    PbcOmoOperation,
    compute_omo_net_injection_series,
    parse_pbc_omo_bulletin_html,
    run_macro_series_job,
)
from bruce_observer.adapters.structure_public import (
    aggregate_national_team_records,
    compute_gdp_ttm_from_cumulative,
    compute_harmonic_cap_weighted_pe,
    fetch_full_a_pe_cap_and_mktcap,
    fetch_hs300_pe_ttm,
    statutory_disclosure_deadline,
)
from bruce_observer.config import load_config
from bruce_observer.db import BruceDB


def test_gdp_cumulative_to_rolling_ttm_and_published_lag() -> None:
    # 2024 单季：100, 110, 120, 130 (合计 460)
    # 2025 单季：105, 115 -> 2025Q1 TTM = 110+120+130+105 = 465；2025Q2 TTM = 120+130+105+115 = 470
    cum = [
        ("2025年第1-2季度", 220.0),
        ("2025年第1季度", 105.0),
        ("2024年第1-4季度", 460.0),
        ("2024年第1-3季度", 330.0),
        ("2024年第1-2季度", 210.0),
        ("2024年第1季度", 100.0),
    ]
    rows = compute_gdp_ttm_from_cumulative(cum)
    by_dt = {r.obs_date: r for r in rows}

    assert date(2024, 12, 31) in by_dt
    assert by_dt[date(2024, 12, 31)].value == pytest.approx(460.0)
    assert by_dt[date(2024, 12, 31)].published_at.date() == date(2025, 1, 18)

    assert by_dt[date(2025, 3, 31)].value == pytest.approx(465.0)
    assert by_dt[date(2025, 6, 30)].value == pytest.approx(470.0)
    # 不满 4 个连续季度的早期季度不得输出虚假 TTM
    assert date(2024, 9, 30) not in by_dt


def test_harmonic_cap_weighted_pe_exact_math() -> None:
    # 沪市总市值 600, PE 15 -> 盈利 40；深市总市值 400, PE 20 -> 盈利 20；合计总市值 1000 / 总盈利 60 = 16.6667
    pe = compute_harmonic_cap_weighted_pe(600.0, 15.0, 400.0, 20.0)
    assert pe == pytest.approx(1000.0 / 60.0)
    assert compute_harmonic_cap_weighted_pe(600.0, 0.0, 400.0, 20.0) is None
    assert compute_harmonic_cap_weighted_pe(-10.0, 15.0, 400.0, 20.0) is None


def test_national_team_statutory_deadline_and_share_count_aggregation() -> None:
    assert statutory_disclosure_deadline(date(2026, 3, 31)) == date(2026, 4, 30)
    assert statutory_disclosure_deadline(date(2026, 6, 30)) == date(2026, 8, 31)
    assert statutory_disclosure_deadline(date(2026, 9, 30)) == date(2026, 10, 31)
    assert statutory_disclosure_deadline(date(2025, 12, 31)) == date(2026, 4, 30)
    assert statutory_disclosure_deadline(date(2026, 10, 23)) is None  # 非标准季报日自动过滤

    # 中央汇金投资 + 汇金资管同时持有中国银行 -> 按持股股数严格加总
    raw = [
        {
            "report_period": "2026-09-30 00:00:00",
            "holder_group": "huijin",
            "thscode": "601988.SH",
            "shares_held": 1800000000,
            "pct_total_shares": 60.0,
        },
        {
            "report_period": "2026-09-30 00:00:00",
            "holder_group": "huijin",
            "thscode": "601988.SH",
            "shares_held": 10000000,
            "pct_total_shares": 0.56,
        },
        {
            "report_period": "2026-10-23 00:00:00",  # 非标准季报日，必须剔除
            "holder_group": "huijin",
            "thscode": "601995.SH",
            "shares_held": 500000,
            "pct_total_shares": 24.0,
        },
    ]
    agg = aggregate_national_team_records(raw)
    assert len(agg) == 1
    rp, deadline, grp, code, shares, pct, _, _ = agg[0]
    assert rp == date(2026, 9, 30)
    assert deadline == date(2026, 10, 31)
    assert grp == "huijin" and code == "601988.SH"
    assert shares == 1810000000
    assert pct == pytest.approx(60.56)


def test_fail_closed_isolation_writes_failed_etl_run_without_blocking_others(tmp_path: Path) -> None:
    cfg = load_config()
    test_db = tmp_path / "fail_closed_public.duckdb"

    def _broken_source() -> list[MacroObsRow]:
        raise PublicSourceError("upstream HTTP 503 unavailable")

    def _healthy_source() -> list[MacroObsRow]:
        return [MacroObsRow("dr007", date(2026, 12, 18), 1.33, "pct", "mock_cfets")]

    with BruceDB(cfg, bruce_db_path=test_db, attach_market=False, auto_migrate=True) as db:
        rep_fail = run_macro_series_job(
            db, series_id="omo_net_injection", layer="l1", fetcher=_broken_source, write_db=True
        )
        rep_ok = run_macro_series_job(
            db, series_id="dr007", layer="l1", fetcher=_healthy_source, write_db=True
        )

        assert not rep_fail.ok and rep_fail.status == "failed"
        assert rep_ok.ok and rep_ok.rows_written == 1

        # 失败序列在 raw_macro_series 中不得写入任何 0 或伪造值
        cnt_omo = db.conn.execute(
            "SELECT COUNT(*) FROM raw_macro_series WHERE series_id = 'omo_net_injection'"
        ).fetchone()[0]
        assert cnt_omo == 0

        # 成功序列正常落盘
        val_dr = db.conn.execute(
            "SELECT value FROM raw_macro_series WHERE series_id = 'dr007' AND obs_date = DATE '2026-12-18'"
        ).fetchone()[0]
        assert val_dr == pytest.approx(1.33)

        # etl_runs 中分别留下 failed 与 success 两条独立审计记录
        runs = dict(
            db.conn.execute("SELECT job_name, status FROM etl_runs").fetchall()
        )
        assert runs["sync_public_omo_net_injection"] == "failed"
        assert runs["sync_public_dr007"] == "success"


def test_timeout_helper_and_hithink_valuation_chunking(tmp_path: Path) -> None:
    # 1. 重试直至成功
    calls = {"n": 0}

    def _flaky() -> int:
        calls["n"] += 1
        if calls["n"] < 2:
            raise ConnectionError("transient reset")
        return 42

    assert call_with_timeout_and_retry(_flaky, timeout_seconds=5.0, max_retries=2, sleep_fn=lambda _: None) == 42
    assert calls["n"] == 2

    # 2. 同花顺估值快照超过 100 只代码自动分批（105 -> 2 批）
    cfg = load_config()
    cred_file = tmp_path / "credentials.env"
    cred_file.write_text("HITHINK_FINANCE_API_KEY=sk-fuyao-mockvalkey123456\n", encoding="utf-8")
    custom_cfg = type(cfg)(**{**cfg.__dict__, "credentials_env_path": cred_file})

    resp = MagicMock(status_code=200, headers={})
    resp.json.return_value = {
        "code": 0,
        "data": {"timestamp": 1797436800000, "item": [{"thscode": "600519.SH", "pe_ttm": 22.5}]},
    }
    mock_sess = MagicMock()
    mock_sess.get.return_value = resp

    adapter = HithinkRestAdapter(custom_cfg, session=mock_sess, cache_dir=tmp_path / "cache")
    codes = [f"{600000 + i:06d}.SH" for i in range(105)]
    res = adapter.get_a_share_valuations_snapshot(codes)
    assert res.ok
    assert res.meta["batches"] == 2
    assert mock_sess.get.call_count == 2


def test_pbc_omo_bulletin_parser_and_net_injection_rollover() -> None:
    # 1. 含空格拆字的隔夜公告解析
    html_on = """
    <div id="zoom">
      <p>2026年12月18日中国人民银行以固定利率、数量招标方式开展了2465亿元隔夜逆回购操作。</p>
      <table>
        <tr><td>期限</td><td>操作 利率</td><td>投标量</td><td>中标量</td></tr>
        <tr><td>隔夜</td><td>1. 25 %</td><td>2465 亿元</td><td>2465 亿元</td></tr>
      </table>
    </div>
    """
    dt_on, ops_on = parse_pbc_omo_bulletin_html(html_on)
    assert dt_on == date(2026, 12, 18)
    assert len(ops_on) == 1
    assert ops_on[0] == PbcOmoOperation(date(2026, 12, 18), "reverse_repo", 1, 2465.0, 1.25)

    # 2. 同日多期限（7天 + 14天）公告解析
    html_multi = """
    <div id="zoom">
      <p>2026年09月25日中国人民银行开展了逆回购操作。</p>
      <table>
        <tr><td>期限</td><td>操作利率</td><td>中标量</td></tr>
        <tr><td>7 天</td><td>1. 40 %</td><td>1200 亿元</td></tr>
        <tr><td>14 天</td><td>1. 55 %</td><td>800 亿元</td></tr>
      </table>
    </div>
    """
    dt_m, ops_m = parse_pbc_omo_bulletin_html(html_multi)
    assert dt_m == date(2026, 9, 25)
    assert len(ops_m) == 2
    assert (ops_m[0].tenor_days, ops_m[0].amount_yi) == (7, 1200.0)
    assert (ops_m[1].tenor_days, ops_m[1].amount_yi) == (14, 800.0)

    # 3. 周末顺延到期与每日净投放精确轧差 + 预热窗口剔除
    # 12-11(周五) 投放 2560(隔夜 -> 周六顺延至 12-14 周一到期)
    # 12-14(周一) 投放 3190 -> 净投放 = 3190 - 2560 = +630
    # 12-15(周二) 投放 1815 -> 净投放 = 1815 - 3190 = -1375
    daily = {
        date(2026, 12, 11): [PbcOmoOperation(date(2026, 12, 11), "reverse_repo", 1, 2560.0, 1.25)],
        date(2026, 12, 14): [PbcOmoOperation(date(2026, 12, 14), "reverse_repo", 1, 3190.0, 1.25)],
        date(2026, 12, 15): [PbcOmoOperation(date(2026, 12, 15), "reverse_repo", 1, 1815.0, 1.25)],
    }
    series = compute_omo_net_injection_series(daily, warmup_days=2)
    by_dt = {r.obs_date: r.value for r in series}
    assert date(2026, 12, 11) not in by_dt  # 处于预热窗口被 Fail-Closed 剔除
    assert by_dt[date(2026, 12, 14)] == pytest.approx(630.0)
    assert by_dt[date(2026, 12, 15)] == pytest.approx(-1375.0)


def test_pe_fetchers_preserve_single_methodology_without_csi_overwrite(monkeypatch: pytest.MonkeyPatch) -> None:
    import pandas as pd
    import bruce_observer.adapters.structure_public as sp

    # 1. hs300_pe_ttm：乐咕乐股成功时绝不被中证静态市盈率1覆盖
    lg_df = pd.DataFrame(
        [
            {"日期": "2026-10-30", "滚动市盈率": 12.17},
            {"日期": "2026-11-30", "滚动市盈率": 12.91},
            {"日期": "2026-12-21", "滚动市盈率": 12.69},
        ]
    )
    csi_called = {"n": 0}

    def _fake_csi(*args, **kwargs):
        csi_called["n"] += 1
        return pd.DataFrame([{"日期": "2026-11-30", "市盈率1": 14.07}, {"日期": "2026-12-18", "市盈率1": 14.07}])

    monkeypatch.setattr(sp.ak, "stock_index_pe_lg", lambda symbol="沪深300": lg_df)
    monkeypatch.setattr(sp.ak, "index_value_csindex", _fake_csi)

    hs_rows = fetch_hs300_pe_ttm()
    assert csi_called["n"] == 0
    assert [(r.obs_date, r.value) for r in hs_rows] == [
        (date(2026, 10, 30), pytest.approx(12.17)),
        (date(2026, 11, 30), pytest.approx(12.91)),
        (date(2026, 12, 21), pytest.approx(12.69)),
    ]
    assert all(r.source.startswith("乐咕乐股") for r in hs_rows)

    # 2. full_a_pe_cap：历史月报 + 最新上深日频总市值同口径调和加权，绝不混入中证000985市盈率1
    mc_df = pd.DataFrame([{"数据日期": "2026年11月份", "市价总值-上海": 600.0, "市价总值-深圳": 400.0}])
    sse_df = pd.DataFrame([{"项目": "总市值", "股票": 620.0}, {"项目": "报告时间", "股票": "2026-12-21"}])
    szse_df = pd.DataFrame([{"证券类别": "股票", "总市值": 380.0e8}])
    sh_pe_df = pd.DataFrame([{"日期": "2026-11-30", "平均市盈率": 15.0}, {"日期": "2026-12-18", "平均市盈率": 15.5}])
    sz_pe_df = pd.DataFrame([{"日期": "2026-11-30", "平均市盈率": 20.0}, {"日期": "2026-12-21", "平均市盈率": 25.0}])

    monkeypatch.setattr(sp.ak, "macro_china_stock_market_cap", lambda: mc_df)
    monkeypatch.setattr(sp.ak, "stock_summary_sse", lambda: sse_df)
    monkeypatch.setattr(sp.ak, "stock_summary_szse", lambda date="": szse_df)
    monkeypatch.setattr(sp.ak, "stock_market_pe_lg", lambda symbol="上证": sh_pe_df if symbol == "上证" else sz_pe_df)

    res_mc = fetch_full_a_pe_cap_and_mktcap()
    assert csi_called["n"] == 0
    pe_by_dt = {r.obs_date: r for r in res_mc["full_a_pe_cap"]}
    assert date(2026, 11, 30) in pe_by_dt
    assert date(2026, 12, 21) in pe_by_dt
    assert pe_by_dt[date(2026, 11, 30)].value == pytest.approx(compute_harmonic_cap_weighted_pe(600.0, 15.0, 400.0, 20.0))
    assert pe_by_dt[date(2026, 12, 21)].value == pytest.approx(compute_harmonic_cap_weighted_pe(620.0, 15.5, 380.0, 25.0))
    assert all(r.source.startswith("上深官方PE") for r in res_mc["full_a_pe_cap"])
