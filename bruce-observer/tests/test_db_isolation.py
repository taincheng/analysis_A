"""Slice 1.2 双 DuckDB 架构初始化、迁移幂等性与上游只读隔离单测。"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB


EXPECTED_CORE_TABLES = {
    "_schema_migrations",
    "etl_runs",
    "dim_futures_contract",
    "raw_futures_daily",
    "raw_futures_basis",
    "raw_index_daily",
    "dim_options_contract",
    "raw_options_daily",
    "calc_l3_market_daily",
    "calc_l2_if_basis_daily",
    "calc_l3_options_pcr_daily",
    "ref_policy_rate_anchors",
    "raw_macro_series",
    "raw_national_team_holdings",
    "ref_etf_pool",
    "raw_etf_shares_daily",
    "raw_etf_prices_daily",
    "calc_l1_environment",
    "l2_checkup_snapshots",
    "l2_audit_records",
    "calc_l2_valuation_position",
    "calc_l2_erp_daily",
    "calc_l2_national_team_quarterly",
    "calc_l2_etf_flow_daily",
    "calc_l2_hk_trend_daily",
}


def test_migrations_idempotent_and_core_tables_created(tmp_path: Path) -> None:
    cfg = load_config()
    test_bruce_db = tmp_path / "bruce_test.duckdb"

    with BruceDB(cfg, bruce_db_path=test_bruce_db, attach_market=True, auto_migrate=True) as db:
        assert db.market_attached
        assert db.applied_migrations() == [
            "001_init_core",
            "002_l1_l2_schema",
            "003_l2_derived_tables",
            "004_research_views",
            "005_etf_prices_daily",
            "006_sector_radar",
        ]

        tables = {
            row[0]
            for row in db.conn.execute(
                """
                SELECT table_name FROM information_schema.tables
                WHERE table_catalog = current_database() AND table_schema = 'main'
                """
            ).fetchall()
        }
        assert EXPECTED_CORE_TABLES.issubset(tables)

        # 再次执行 migrate() 必须严格幂等不报错
        second_run = db.migrate()
        assert second_run == []
        assert db.applied_migrations() == [
            "001_init_core",
            "002_l1_l2_schema",
            "003_l2_derived_tables",
            "004_research_views",
            "005_etf_prices_daily",
            "006_sector_radar",
        ]

    # 重新打开同一库文件依然幂等
    with BruceDB(cfg, bruce_db_path=test_bruce_db, attach_market=True, auto_migrate=True) as db:
        assert db.applied_migrations() == [
            "001_init_core",
            "002_l1_l2_schema",
            "003_l2_derived_tables",
            "004_research_views",
            "005_etf_prices_daily",
            "006_sector_radar",
        ]


def test_fuyao_raw_is_strictly_read_only(tmp_path: Path) -> None:
    cfg = load_config()
    test_bruce_db = tmp_path / "bruce_ro_guard.duckdb"

    with BruceDB(cfg, bruce_db_path=test_bruce_db, attach_market=True, auto_migrate=True) as db:
        # 1. 上游库必须可读且返回真实 10 年全市场数据
        sym_count = db.conn.execute("SELECT COUNT(*) FROM fuyao_raw.v_symbol").fetchone()[0]
        assert sym_count >= 5000

        # 2. 严禁写入上游 market.duckdb（INSERT / DELETE / CREATE 均应抛出 DuckDB 只读异常）
        with pytest.raises(duckdb.Error) as exc_info:
            db.conn.execute(
                """
                INSERT INTO fuyao_raw.raw_kline_daily
                (thscode, date, open, high, low, close, prev_close, volume, amount, batch_id)
                VALUES ('999999.SH', DATE '2099-01-01', 1, 1, 1, 1, NULL, 100, 100, 'forbidden')
                """
            )
        err_msg = str(exc_info.value).lower()
        assert "read-only" in err_msg or "read only" in err_msg

        with pytest.raises(duckdb.Error):
            db.conn.execute("CREATE TABLE fuyao_raw._forbidden_test (id INTEGER)")

        # 3. 写入独立的 bruce.duckdb 必须正常工作，且不影响上游库
        run_id = db.start_etl_run("test_isolation", "unit_test")
        db.finish_etl_run(run_id, status="success", rows_affected=1)
        stored = db.conn.execute(
            "SELECT status, rows_affected FROM etl_runs WHERE run_id = ?", [run_id]
        ).fetchone()
        assert stored == ("success", 1)
