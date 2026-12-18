"""双 DuckDB 连接管理、只读挂载与幂等迁移引擎。

架构红线：
- 上游 `market.duckdb` 永远以 `ATTACH ... AS fuyao_raw (READ_ONLY)` 只读挂载；
- 所有新增原始表、派生表、审计表均写入独立的 `bruce-observer/data/bruce.duckdb`。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb

from bruce_observer.config import AppConfig, load_config, sanitize_text

FUYAO_CATALOG_ALIAS = "fuyao_raw"


class BruceDB:
    """独立分析库 `bruce.duckdb` 上下文管理器。"""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        bruce_db_path: Path | str | None = None,
        market_db_path: Path | str | None = None,
        migrations_dir: Path | str | None = None,
        attach_market: bool = True,
        auto_migrate: bool = True,
        read_only: bool = False,
    ) -> None:
        self._config = config or load_config()
        self.bruce_db_path = (
            Path(bruce_db_path).expanduser().resolve()
            if bruce_db_path is not None
            else self._config.bruce_duckdb_path
        )
        self.market_db_path = (
            Path(market_db_path).expanduser().resolve()
            if market_db_path is not None
            else self._config.market_duckdb_path
        )
        self.migrations_dir = (
            Path(migrations_dir).expanduser().resolve()
            if migrations_dir is not None
            else self._config.migrations_dir
        )
        self._attach_market = attach_market
        self._auto_migrate = auto_migrate and not read_only
        self._read_only = read_only
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._market_attached: bool = False
        self._tz = ZoneInfo(self._config.timezone)

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            raise RuntimeError("BruceDB 尚未连接，请使用 `with BruceDB(...) as db:` 或先调用 connect()")
        return self._conn

    @property
    def market_attached(self) -> bool:
        return self._market_attached

    def connect(self) -> BruceDB:
        if self._conn is not None:
            return self

        if not self._read_only:
            self.bruce_db_path.parent.mkdir(parents=True, exist_ok=True)

        self._conn = duckdb.connect(str(self.bruce_db_path), read_only=self._read_only)

        try:
            if self._attach_market:
                self._attach_market_readonly()
            if self._auto_migrate:
                self.migrate()
        except Exception:
            self.close()
            raise

        return self

    def _attach_market_readonly(self) -> None:
        if not self.market_db_path.exists():
            raise FileNotFoundError(f"上游只读库 market.duckdb 不存在: {self.market_db_path}")
        escaped = str(self.market_db_path).replace("'", "''")
        self.conn.execute(f"ATTACH '{escaped}' AS {FUYAO_CATALOG_ALIAS} (READ_ONLY)")
        self._market_attached = True

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
                self._market_attached = False

    def __enter__(self) -> BruceDB:
        return self.connect()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def applied_migrations(self) -> list[str]:
        """返回已应用的迁移版本号列表。"""
        exists = self.conn.execute(
            """
            SELECT COUNT(*) FROM information_schema.tables
            WHERE table_catalog = current_database()
              AND table_schema = 'main'
              AND table_name = '_schema_migrations'
            """
        ).fetchone()[0]
        if not exists:
            return []
        rows = self.conn.execute(
            "SELECT version FROM _schema_migrations ORDER BY version"
        ).fetchall()
        return [str(r[0]) for r in rows]

    def migrate(self) -> list[str]:
        """按文件名顺序幂等执行 `sql/migrations/*.sql`。"""
        if self._read_only:
            raise RuntimeError("只读连接不允许执行数据库迁移")

        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _schema_migrations (
                version VARCHAR PRIMARY KEY,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        applied = set(self.applied_migrations())
        newly_applied: list[str] = []

        if not self.migrations_dir.exists():
            return newly_applied

        for sql_file in sorted(self.migrations_dir.glob("*.sql")):
            version = sql_file.stem
            if version in applied:
                continue
            ddl = sql_file.read_text(encoding="utf-8")
            self.conn.execute("BEGIN TRANSACTION")
            try:
                self.conn.execute(ddl)
                self.conn.execute(
                    "INSERT INTO _schema_migrations (version) VALUES (?)",
                    [version],
                )
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
            newly_applied.append(version)

        return newly_applied

    def start_etl_run(self, job_name: str, source: str) -> str:
        """在 etl_runs 中登记一条运行记录，返回 run_id。"""
        run_id = uuid.uuid4().hex
        now_local = datetime.now(self._tz).replace(tzinfo=None)
        self.conn.execute(
            """
            INSERT INTO etl_runs (run_id, job_name, source, started_at, status, rows_affected)
            VALUES (?, ?, ?, ?, 'running', 0)
            """,
            [run_id, job_name, source, now_local],
        )
        return run_id

    def finish_etl_run(
        self,
        run_id: str,
        *,
        status: str,
        rows_affected: int = 0,
        as_of_date: date | None = None,
        error_message: str | None = None,
    ) -> None:
        """更新 etl_runs 记录状态（错误信息强制脱敏）。"""
        now_local = datetime.now(self._tz).replace(tzinfo=None)
        safe_err = sanitize_text(error_message) if error_message else None
        self.conn.execute(
            """
            UPDATE etl_runs
            SET finished_at = ?,
                status = ?,
                rows_affected = ?,
                as_of_date = ?,
                error_message = ?
            WHERE run_id = ?
            """,
            [now_local, status, int(rows_affected), as_of_date, safe_err, run_id],
        )
