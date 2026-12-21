"""Phase 3 Slice 3.1：19 只宽基 ETF 代表池配置校验与清洗前后标定引擎单元测试。"""

from __future__ import annotations

import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.etf_calibration import (
    REQUIRED_INDEX_FAMILIES,
    build_etf_pool_signal_series,
    compute_forward_benchmark_stats,
    evaluate_calibration_grid,
    load_etf_pool_yaml,
    run_etf_pool_calibration,
    sync_etf_pool_from_yaml,
)
from bruce_observer.engines.l2_structure import EtfShareRawRow

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_POOL_YAML = PROJECT_ROOT / "config" / "etf_pool_19.yaml"


def _make_isolated_db(tmp_path: Path) -> BruceDB:
    cfg = load_config(project_root=PROJECT_ROOT)
    return BruceDB(
        cfg,
        bruce_db_path=tmp_path / "test_etf_cal.duckdb",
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


def test_etf_pool_19_yaml_structure_and_sync(tmp_path: Path) -> None:
    pool_cfg = load_etf_pool_yaml(REAL_POOL_YAML)
    active = [m for m in pool_cfg.members if m.is_active]
    assert len(active) == 19
    assert {m.index_family for m in active} == REQUIRED_INDEX_FAMILIES
    assert sum(m.weight for m in active) == pytest.approx(1.0, abs=1e-6)

    with _make_isolated_db(tmp_path) as db:
        # 模拟旧版小规模 510710.SH 仍在库中，同步新 YAML 后必须被置为 is_active=FALSE 且激活 19 只新池
        db.conn.execute(
            """
            INSERT INTO ref_etf_pool (thscode, name, index_family, weight, is_active, calibrated_version)
            VALUES ('510710.SH', '博时上证50ETF', 'sse50', 1.0, TRUE, 'draft_v0')
            """
        )
        sync_etf_pool_from_yaml(db, yaml_path=REAL_POOL_YAML)
        active_cnt = db.conn.execute("SELECT COUNT(*) FROM ref_etf_pool WHERE is_active = TRUE").fetchone()[0]
        assert active_cnt == 19
        old_active = db.conn.execute("SELECT is_active FROM ref_etf_pool WHERE thscode = '510710.SH'").fetchone()[0]
        assert old_active is False


def test_forward_benchmark_return_and_max_drawdown() -> None:
    days = _business_days(date(2024, 1, 2), 130)
    # 前 30 日上涨至 120，随后第 50 日回撤至 90（峰谷回撤 -25%），第 60 日收 110（+10%），第 120 日收 125（+25%）
    closes = [100.0] * 130
    for i in range(1, 130):
        if i <= 30:
            closes[i] = 100.0 + (20.0 * i / 30.0)
        elif i <= 50:
            closes[i] = 120.0 - (30.0 * (i - 30) / 20.0)
        elif i <= 60:
            closes[i] = 90.0 + (20.0 * (i - 50) / 10.0)
        else:
            closes[i] = 110.0 + (15.0 * (i - 60) / 60.0)

    stats = compute_forward_benchmark_stats(days, closes)
    s0 = stats[days[0]]
    assert s0.fwd_60d_ret == pytest.approx(0.10, abs=1e-6)
    assert s0.fwd_60d_mdd == pytest.approx(90.0 / 120.0 - 1.0, abs=1e-6)
    assert s0.fwd_120d_ret == pytest.approx(0.25, abs=1e-6)
    # 末尾不足 60 日必须为 None（Fail-Closed 零前视）
    assert stats[days[-1]].fwd_60d_ret is None


def test_cleaning_eliminates_false_split_and_feeder_signals_at_peaks(tmp_path: Path) -> None:
    """构造含市场顶部 1 拆 2 与联接跳变的数据集，验证清洗后显著提升逆向效度且拦截虚假信号。"""
    days = _business_days(date(2022, 1, 4), 420)
    # 构造周期性基准指数：低谷在 idx=120 & idx=280（随后 60D 大涨），高峰在 idx=200 & idx=360（随后 60D 大跌）
    import math

    closes = [4000.0 * (1.0 - 0.16 * math.sin(2.0 * math.pi * (i - 80) / 160.0)) for i in range(len(days))]

    pool_cfg = load_etf_pool_yaml(REAL_POOL_YAML)
    etf_codes = [m.thscode for m in pool_cfg.members if m.is_active]

    raw_by_code: dict[str, list[EtfShareRawRow]] = {}
    for c_idx, code in enumerate(etf_codes):
        sh = 100.0e8
        series: list[EtfShareRawRow] = []
        for i, d in enumerate(days):
            # 真实逆向行为：在低谷期（110..125, 270..285）缓慢持续流入 +1.2%/日；在高峰期（190..205, 330..345）持续流出 -1.2%/日
            if (110 <= i <= 125) or (270 <= i <= 285):
                sh *= 1.012
            elif (190 <= i <= 205) or (330 <= i <= 345):
                sh *= 0.988
            else:
                sh *= 1.0 + (0.001 if (i + c_idx) % 2 == 0 else -0.001)

            # 在市场顶部附近（i=198 与 i=338）人为注入 1 拆 2 拆分（份额翻倍）和 +70% 联接基金跳变，
            # 检验未清洗基线是否误报虚假“流入低位信号”，而清洗后将其完美剔除！
            if i == 198 and c_idx < 6:
                sh *= 2.0  # 1 拆 2
            if i == 338 and c_idx < 6:
                sh *= 1.70  # 联接转换单日异常跳变

            series.append(EtfShareRawRow(code, d, sh, 1.0))
        raw_by_code[code] = series

    sigs_raw, _ = build_etf_pool_signal_series(raw_by_code, pool_cfg.active_weights(), clean=False, smooth_window=10, band_sigma=1.5)
    sigs_clean, astats = build_etf_pool_signal_series(raw_by_code, pool_cfg.active_weights(), clean=True, smooth_window=10, band_sigma=1.5)

    assert astats["splits"] == 6
    assert astats["jumps"] == 6

    # 顶部拆分组 i=198 附近，清洗后绝不误触发 above_upper（虚假低位流入）
    clean_map = {d: st for d, _, st in sigs_clean}
    raw_map = {d: st for d, _, st in sigs_raw}
    assert raw_map[days[198]] == "above_upper"  # 未清洗被 1 拆 2 骗出假信号！
    assert clean_map[days[198]] != "above_upper"  # 清洗后免疫！

    grid, rec, raw_m = evaluate_calibration_grid(
        raw_by_code,
        pool_cfg,
        days,
        closes,
        smooth_windows=(10, 20),
        band_sigmas=(1.5,),
    )
    assert len(grid) == 8
    assert rec is not None and raw_m is not None
    assert rec.contrarian_spread_60d is not None and rec.contrarian_spread_60d > 0.10
    assert raw_m.contrarian_spread_60d is not None
    # 清洗后的逆向 60D 利差必须严格优于未清洗基线
    assert rec.contrarian_spread_60d > raw_m.contrarian_spread_60d


def test_run_etf_calibration_report_and_apply_to_temp_yaml(tmp_path: Path) -> None:
    tmp_yaml = tmp_path / "etf_pool_19.yaml"
    shutil.copyfile(REAL_POOL_YAML, tmp_yaml)
    days = _business_days(date(2023, 1, 3), 260)

    with _make_isolated_db(tmp_path) as db:
        # 写入 2 只代表 ETF + 基准指数 000300.SH，验证落盘报告、CSV 与 --apply 写回闭环
        idx_rows = [("000300.SH", d, 3500.0 + (i % 60) * 10.0, "test") for i, d in enumerate(days)]
        db.conn.executemany(
            "INSERT INTO raw_index_daily (thscode, trade_date, close, source) VALUES (?, ?, ?, ?)",
            idx_rows,
        )
        etf_rows = []
        for code in ("510300.SH", "159915.SZ"):
            sh = 50.0e8
            for i, d in enumerate(days):
                if i % 60 < 15:
                    sh *= 1.008
                elif i % 60 > 45:
                    sh *= 0.992
                etf_rows.append((code, d, sh, 1.0, sh, 4.0, False, None, "test"))
        db.conn.executemany(
            """
            INSERT INTO raw_etf_shares_daily (
                thscode, trade_date, raw_shares, split_adj_factor, adjusted_shares,
                nav, is_anomaly_flagged, anomaly_reason, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            etf_rows,
        )

        res = run_etf_pool_calibration(
            db,
            start_date=date(2023, 1, 1),
            yaml_path=tmp_yaml,
            output_dir=tmp_path / "research",
            apply_to_yaml=True,
        )
        assert res.report_path.exists()
        assert res.csv_path.exists()
        assert res.applied is True
        reloaded = load_etf_pool_yaml(tmp_yaml)
        assert reloaded.calibrated_version == "calibrated_v1"
        report_txt = res.report_path.read_text(encoding="utf-8")
        assert "接近历史低/高位区 ≠ 已经见底/顶" in report_txt
        assert "状态描述 ≠ 择时指令" in report_txt
