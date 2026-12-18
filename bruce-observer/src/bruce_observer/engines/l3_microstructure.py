"""L3 波动层：全市场微观结构计算引擎（广度 / 额价差 / TRIN / 成交额量比）。

架构红线：
1. 严禁读取 `fuyao_raw.v_daily.prev_close`（全量 NULL），统一基于 `fuyao_raw.v_daily_hfq`；
2. 同时计算并落盘 `all_a`（含北交所）与 `sh_sz`（仅沪深，保障 10 年历史横截面可比）双口径；
3. `N_down == 0` 或 `V_up <= 0` 或 `V_down <= 0` 时，TRIN 必须为 `NULL` 且 `trin_status = 'na_zero_denom'`；
4. 广度、额价差、TRIN 底层共线，汇总输出单一独立维度 `breadth_spread_trin_regime`，严禁重复计为 3 维。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB


@dataclass(frozen=True)
class L3CalcSummary:
    rows_written: int
    universes: tuple[str, ...]
    min_date: date | None
    max_date: date | None
    elapsed_seconds: float
    zero_denom_days: int


def classify_breadth_spread_trin_regime(
    breadth: float | None,
    amount_price_spread: float | None,
) -> str:
    """将共线的广度、额价差与 TRIN 合并为单一独立维度状态标签（不含任何买卖指令）。"""
    if breadth is None or amount_price_spread is None:
        return "数据不足"
    if breadth > 0.80:
        if amount_price_spread > 0.05:
            return "普涨·大票领涨吸金"
        if amount_price_spread < -0.05:
            return "普涨·中小票占优"
        return "普涨·均衡参与"
    if breadth < 0.20:
        if amount_price_spread > 0.05:
            return "普跌·权重局部护盘"
        if amount_price_spread < -0.05:
            return "普跌·大票领跌失血"
        return "普跌·均衡走弱"
    if amount_price_spread >= 0.10:
        return "分化·显著假红（大票吸金）"
    if amount_price_spread >= 0.05:
        return "分化·上涨侧偏大票"
    if amount_price_spread <= -0.10:
        return "分化·大票显著失血（小票偏强）"
    if amount_price_spread <= -0.05:
        return "分化·下跌侧占额偏高"
    return "分化·额价均衡"


def compute_l3_market_microstructure(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    query_path: Path | None = None,
) -> L3CalcSummary:
    """从只读挂载的 `fuyao_raw.v_daily_hfq` 全量重算并落盘 `calc_l3_market_daily`。"""
    cfg = config or load_config()
    sql_path = query_path or (cfg.queries_dir / "l3_market_microstructure.sql")
    if not sql_path.exists():
        raise FileNotFoundError(f"缺少 L3 计算 SQL 文件: {sql_path}")

    select_sql = sql_path.read_text(encoding="utf-8").strip().rstrip(";")
    started = time.perf_counter()
    run_id = db.start_etl_run("calc_l3_market_daily", "同花顺本地 10Y DuckDB (fuyao_raw.v_daily_hfq)")

    try:
        db.conn.execute("BEGIN TRANSACTION")
        db.conn.execute("DELETE FROM calc_l3_market_daily")
        db.conn.execute(
            f"""
            INSERT INTO calc_l3_market_daily (
                trade_date,
                universe,
                n_total,
                n_up,
                n_down,
                n_flat,
                total_amount,
                up_amount,
                down_amount,
                flat_amount,
                breadth,
                up_amount_ratio,
                amount_price_spread,
                trin,
                trin_status,
                vol_ratio_5d,
                vol_ratio_20d,
                vol_ratio_60d,
                breadth_spread_trin_regime,
                calc_version
            )
            SELECT
                trade_date,
                universe,
                n_total,
                n_up,
                n_down,
                n_flat,
                total_amount,
                up_amount,
                down_amount,
                flat_amount,
                breadth,
                up_amount_ratio,
                amount_price_spread,
                trin,
                trin_status,
                vol_ratio_5d,
                vol_ratio_20d,
                vol_ratio_60d,
                breadth_spread_trin_regime,
                'v1' AS calc_version
            FROM ({select_sql}) AS l3_src
            """
        )
        db.conn.execute("COMMIT")

        rows_written, min_dt, max_dt, zero_denom = db.conn.execute(
            """
            SELECT
                COUNT(*)::BIGINT,
                MIN(trade_date),
                MAX(trade_date),
                COUNT(*) FILTER (WHERE trin_status = 'na_zero_denom')::BIGINT
            FROM calc_l3_market_daily
            """
        ).fetchone()
        universes = tuple(
            r[0]
            for r in db.conn.execute(
                "SELECT DISTINCT universe FROM calc_l3_market_daily ORDER BY universe"
            ).fetchall()
        )
        elapsed = time.perf_counter() - started
        db.finish_etl_run(
            run_id,
            status="success",
            rows_affected=int(rows_written),
            as_of_date=max_dt,
        )
        return L3CalcSummary(
            rows_written=int(rows_written),
            universes=universes,
            min_date=min_dt,
            max_date=max_dt,
            elapsed_seconds=elapsed,
            zero_denom_days=int(zero_denom),
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        db.finish_etl_run(run_id, status="failed", error_message=f"{type(exc).__name__}: {exc}")
        raise
