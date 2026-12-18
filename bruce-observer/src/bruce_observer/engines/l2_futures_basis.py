"""L2 结构层验证一：IF 沪深 300 股指期货年化基差率引擎（贴水为正）。

核心红线：
1. 同花顺上游 `close_basis` 口径为 `F - S`（贴水为负），本模块派生指标严格采用布鲁斯公式：
   `raw_discount_rate = (S - F) / S`（贴水为正）
   `annualized_discount_rate = ((S - F) / S) * (365.0 / dte)`
   验算基准：DTE=5 贴水 0.3% -> +21.9%；DTE=90 贴水 0.9% -> +3.65%；
2. `dte_calendar_days <= 0` 或 `spot_close <= 0` 时，`annualized_discount_rate` 必须为 `NULL`；
3. 5–8 月集中分红期打标 `is_dividend_season = TRUE`；`dte <= 5` 打标 `is_near_expiry = TRUE`；
4. 同步追踪当月(`near_1`)/次月(`near_2`)/季月(`quarter_1`/`quarter_2`)，优先以次月/季月观察减少临近交割噪声。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from bruce_observer.adapters.hithink_rest import (
    HITHINK_SOURCE_NAME,
    HithinkApiError,
    HithinkRestAdapter,
    ms_to_shanghai_date,
    parse_iso_date,
)
from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB

# 标准中金所月度期货合约代码：如 IF2612.CFE / IF2703.CFE
IF_SPECIFIC_CONTRACT_RE = re.compile(r"^IF\d{4}\.[A-Z]+$")


@dataclass(frozen=True)
class FuturesSyncSummary:
    contracts_upserted: int
    if_contracts_synced: int
    index_rows_upserted: int
    futures_daily_rows_upserted: int
    basis_rows_upserted: int
    failed_contracts: tuple[str, ...]
    as_of_date: date | None


@dataclass(frozen=True)
class FuturesBasisCalcSummary:
    rows_written: int
    contracts_covered: int
    min_date: date | None
    max_date: date | None


def compute_annualized_discount_rate(
    spot_close: float | None,
    futures_close: float | None,
    dte_calendar_days: int | None,
) -> tuple[float | None, float | None]:
    """计算贴水率 `(S - F) / S` 与年化基差率 `((S - F) / S) * (365 / DTE)`（贴水为正）。"""
    if spot_close is None or futures_close is None or spot_close <= 0:
        return None, None
    raw_discount = (spot_close - futures_close) / spot_close
    if dte_calendar_days is None or dte_calendar_days <= 0:
        return raw_discount, None
    annualized = raw_discount * (365.0 / float(dte_calendar_days))
    return raw_discount, annualized


def is_dividend_season(trade_date: date, dividend_months: tuple[int, ...] = (5, 6, 7, 8)) -> bool:
    """5–8 月为 A 股分红高峰，IF 贴水中包含潜在分红贴水，必须显式打标提示。"""
    return trade_date.month in dividend_months


def is_near_expiry(dte_calendar_days: int | None, threshold: int = 5) -> bool:
    """剩余自然日 <= 5 天时年化乘数 (365/DTE) 极度放大噪声，必须打标提示。"""
    return dte_calendar_days is not None and dte_calendar_days <= threshold


def assign_contract_roles(contracts_with_expiry: list[tuple[str, date]]) -> dict[str, str]:
    """按最后交易日升序为当日活跃的 IF 合约分配角色：near_1 / near_2 / quarter_1 / quarter_2。"""
    role_names = ("near_1", "near_2", "quarter_1", "quarter_2")
    ordered = sorted(contracts_with_expiry, key=lambda x: (x[1], x[0]))
    mapping: dict[str, str] = {}
    for idx, (code, _) in enumerate(ordered):
        mapping[code] = role_names[idx] if idx < len(role_names) else f"far_{idx + 1}"
    return mapping


def _build_quality_note(
    dte: int | None,
    dividend_flag: bool,
    near_expiry_flag: bool,
) -> str | None:
    notes: list[str] = []
    if dte is None:
        notes.append("缺少最后交易日，年化基差率置 NULL")
    elif dte <= 0:
        notes.append("到期当日或已到期(DTE<=0)，年化基差率置 NULL")
    elif near_expiry_flag:
        notes.append(f"临近交割日(DTE={dte}<=5)，年化口径噪声显著放大")
    if dividend_flag:
        notes.append("5-8月集中分红期，贴水含潜在分红失真")
    return "；".join(notes) if notes else None


def sync_futures_if_data(
    db: BruceDB,
    adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    days: int = 120,
    force_refresh: bool = False,
) -> FuturesSyncSummary:
    """同步期货合约目录、`000300.SH` 指数日线、近期活跃 IF 合约日线及基差原始表。"""
    cfg = config or load_config()
    today_sh = datetime.now(ZoneInfo(cfg.timezone)).date()
    start_dt = today_sh - timedelta(days=max(days, 30))
    spot_code = cfg.futures.spot_index_code
    target_variety = cfg.futures.target_variety.upper()

    run_id = db.start_etl_run("sync_futures_if", HITHINK_SOURCE_NAME)
    failed_contracts: list[str] = []
    contracts_upserted = 0
    index_rows_upserted = 0
    futures_rows_upserted = 0
    basis_rows_upserted = 0
    max_as_of: date | None = None

    try:
        # 1. 拉取全量期货合约目录并落盘 dim_futures_contract
        cat_res = adapter.list_futures_contracts(force_refresh=force_refresh)
        if cat_res.rows:
            db.conn.execute("BEGIN TRANSACTION")
            for row in cat_res.rows:
                code = str(row.get("thscode") or "").strip().upper()
                variety = str(row.get("variety_code") or "").strip().upper()
                if not code or not variety:
                    continue
                db.conn.execute(
                    """
                    INSERT OR REPLACE INTO dim_futures_contract (
                        thscode, ticker, name, exchange_code, variety_code,
                        list_date, end_date, last_trade_date, last_delivery_date, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    [
                        code,
                        row.get("ticker"),
                        row.get("name"),
                        row.get("exchange_code"),
                        variety,
                        parse_iso_date(row.get("list_date")),
                        parse_iso_date(row.get("end_date")),
                        parse_iso_date(row.get("last_trade_date")),
                        parse_iso_date(row.get("last_delivery_date")),
                    ],
                )
                contracts_upserted += 1
            db.conn.execute("COMMIT")

        # 2. 筛选近期及当前活跃的 IF 具体合约（同时覆盖过去 days 内到期与当前未到期合约）
        if_contracts = db.conn.execute(
            """
            SELECT thscode, list_date, last_trade_date
            FROM dim_futures_contract
            WHERE UPPER(variety_code) = ?
              AND last_trade_date IS NOT NULL
              AND last_trade_date >= ?
              AND (list_date IS NULL OR list_date <= ?)
            ORDER BY last_trade_date ASC
            """,
            [target_variety, start_dt, today_sh],
        ).fetchall()

        # 仅保留标准月份合约（如 IF2612.CFE），排除非标准组合码
        selected_if = [
            (code, ldt, ltd)
            for code, ldt, ltd in if_contracts
            if IF_SPECIFIC_CONTRACT_RE.match(code)
        ]
        # 若正则过滤为空（防上游代码风格变动），回退至全部带 last_trade_date 的 IF 合约
        if not selected_if:
            selected_if = list(if_contracts)

        # 3. 拉取现货指数 000300.SH 日线（多取 180 天缓冲确保全覆盖）
        idx_start = min(start_dt, today_sh - timedelta(days=max(days, 240)))
        idx_res = adapter.get_index_daily(
            spot_code,
            start_date=idx_start,
            end_date=today_sh,
            force_refresh=force_refresh,
        )
        if idx_res.rows:
            db.conn.execute("BEGIN TRANSACTION")
            for bar in idx_res.rows:
                td = ms_to_shanghai_date(bar.get("date_ms") or bar.get("timestamp"), cfg.timezone)
                if td is None:
                    continue
                if max_as_of is None or td > max_as_of:
                    max_as_of = td
                db.conn.execute(
                    """
                    INSERT OR REPLACE INTO raw_index_daily (
                        thscode, trade_date, open, high, low, close, volume, amount, source, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    [
                        spot_code,
                        td,
                        bar.get("open_price"),
                        bar.get("high_price"),
                        bar.get("low_price"),
                        bar.get("close_price"),
                        bar.get("volume"),
                        bar.get("turnover"),
                        HITHINK_SOURCE_NAME,
                    ],
                )
                index_rows_upserted += 1
            db.conn.execute("COMMIT")

        # 4. 拉取最新主连基差快照（保留 IF 原始 F-S 基差用于对照）
        try:
            latest_basis = adapter.get_futures_basis_latest(force_refresh=force_refresh)
            if latest_basis.rows:
                db.conn.execute("BEGIN TRANSACTION")
                for row in latest_basis.rows:
                    code = str(row.get("thscode") or "").strip().upper()
                    ticker = str(row.get("ticker") or "").strip().upper()
                    if not (code.startswith(target_variety) or ticker == target_variety):
                        continue
                    td = parse_iso_date(row.get("spot_publish_date")) or parse_iso_date(row.get("updated_at"))
                    if td is None:
                        continue
                    db.conn.execute(
                        """
                        INSERT OR REPLACE INTO raw_futures_basis (
                            thscode, trade_date, spot_price, converted_spot_price,
                            close_price, settle_price, raw_basis_f_minus_s,
                            settle_basis_f_minus_s, source, ingested_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                        """,
                        [
                            code,
                            td,
                            row.get("spot_price"),
                            row.get("converted_spot_price"),
                            row.get("close_price"),
                            row.get("settle_price"),
                            row.get("close_basis"),
                            row.get("settle_basis"),
                            HITHINK_SOURCE_NAME,
                        ],
                    )
                    basis_rows_upserted += 1
                db.conn.execute("COMMIT")
        except HithinkApiError:
            # 主连基差仅作补充对照，单点失败不中断具体合约同步
            pass

        # 5. 逐合约拉取 IF 日线（及可选历史基差）
        synced_count = 0
        for code, _, _ in selected_if:
            try:
                daily_res = adapter.get_futures_daily(
                    code,
                    start_date=start_dt,
                    end_date=today_sh,
                    force_refresh=force_refresh,
                )
                if daily_res.rows:
                    db.conn.execute("BEGIN TRANSACTION")
                    for bar in daily_res.rows:
                        td = ms_to_shanghai_date(bar.get("timestamp"), cfg.timezone)
                        if td is None:
                            continue
                        if max_as_of is None or td > max_as_of:
                            max_as_of = td
                        db.conn.execute(
                            """
                            INSERT OR REPLACE INTO raw_futures_daily (
                                thscode, trade_date, open, high, low, close, settle,
                                volume, amount, open_interest, source, ingested_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                            """,
                            [
                                code,
                                td,
                                bar.get("open_price"),
                                bar.get("high_price"),
                                bar.get("low_price"),
                                bar.get("close_price"),
                                bar.get("settle_price"),
                                bar.get("volume"),
                                bar.get("turnover"),
                                bar.get("open_interest"),
                                HITHINK_SOURCE_NAME,
                            ],
                        )
                        futures_rows_upserted += 1
                    db.conn.execute("COMMIT")
                synced_count += 1
            except HithinkApiError:
                failed_contracts.append(code)
                continue

            # 历史基差接口按合约尽力补全（部分未配置现货指标的合约可能返回空列表或 3001）
            try:
                hist_res = adapter.get_futures_basis_history(code, force_refresh=force_refresh)
                if hist_res.rows:
                    db.conn.execute("BEGIN TRANSACTION")
                    for b in hist_res.rows:
                        td = parse_iso_date(b.get("date"))
                        if td is None:
                            continue
                        db.conn.execute(
                            """
                            INSERT OR REPLACE INTO raw_futures_basis (
                                thscode, trade_date, spot_price, converted_spot_price,
                                close_price, settle_price, raw_basis_f_minus_s,
                                settle_basis_f_minus_s, source, ingested_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                            """,
                            [
                                code,
                                td,
                                b.get("spot_price"),
                                b.get("converted_spot_price"),
                                b.get("close_price"),
                                b.get("settle_price"),
                                b.get("close_basis"),
                                b.get("settle_basis"),
                                HITHINK_SOURCE_NAME,
                            ],
                        )
                        basis_rows_upserted += 1
                    db.conn.execute("COMMIT")
            except HithinkApiError:
                pass

        total_rows = contracts_upserted + index_rows_upserted + futures_rows_upserted + basis_rows_upserted
        status = "partial" if failed_contracts else "success"
        db.finish_etl_run(
            run_id,
            status=status,
            rows_affected=total_rows,
            as_of_date=max_as_of,
            error_message=f"部分合约同步失败: {', '.join(failed_contracts)}" if failed_contracts else None,
        )
        return FuturesSyncSummary(
            contracts_upserted=contracts_upserted,
            if_contracts_synced=synced_count,
            index_rows_upserted=index_rows_upserted,
            futures_daily_rows_upserted=futures_rows_upserted,
            basis_rows_upserted=basis_rows_upserted,
            failed_contracts=tuple(failed_contracts),
            as_of_date=max_as_of,
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        db.finish_etl_run(run_id, status="failed", error_message=f"{type(exc).__name__}: {exc}")
        raise


def compute_l2_if_basis(
    db: BruceDB,
    config: AppConfig | None = None,
) -> FuturesBasisCalcSummary:
    """从 raw_futures_daily + raw_index_daily + dim_futures_contract 重算 `calc_l2_if_basis_daily`。"""
    cfg = config or load_config()
    target_variety = cfg.futures.target_variety.upper()
    spot_code = cfg.futures.spot_index_code
    div_months = cfg.futures.dividend_months
    near_days = cfg.futures.near_expiry_days

    run_id = db.start_etl_run("calc_l2_if_basis_daily", "local bruce.duckdb (raw_futures_daily + raw_index_daily)")
    try:
        rows = db.conn.execute(
            """
            SELECT
                f.trade_date,
                f.thscode,
                idx.close AS spot_close,
                f.close AS futures_close,
                COALESCE(f.settle, b.settle_price) AS futures_settle,
                c.last_trade_date
            FROM raw_futures_daily f
            INNER JOIN dim_futures_contract c ON f.thscode = c.thscode
            INNER JOIN raw_index_daily idx
                ON idx.trade_date = f.trade_date AND idx.thscode = ?
            LEFT JOIN raw_futures_basis b
                ON b.thscode = f.thscode AND b.trade_date = f.trade_date
            WHERE UPPER(c.variety_code) = ?
              AND c.last_trade_date IS NOT NULL
              AND f.close IS NOT NULL
              AND idx.close IS NOT NULL
              AND idx.close > 0
              AND f.trade_date <= c.last_trade_date
            ORDER BY f.trade_date ASC, c.last_trade_date ASC, f.thscode ASC
            """,
            [spot_code, target_variety],
        ).fetchall()

        # 按交易日分组以准确分配当月/次月/当季/隔季合约角色
        by_date: dict[date, list[tuple]] = {}
        for rec in rows:
            by_date.setdefault(rec[0], []).append(rec)

        insert_records: list[tuple] = []
        contracts_seen: set[str] = set()
        for td, day_recs in sorted(by_date.items()):
            role_map = assign_contract_roles([(r[1], r[5]) for r in day_recs])
            div_flag = is_dividend_season(td, div_months)
            for trade_dt, thscode, spot_px, fut_px, fut_settle, ltd in day_recs:
                dte = (ltd - trade_dt).days
                raw_disc, ann_disc = compute_annualized_discount_rate(spot_px, fut_px, dte)
                near_flag = is_near_expiry(dte, near_days)
                note = _build_quality_note(dte, div_flag, near_flag)
                insert_records.append(
                    (
                        trade_dt,
                        thscode,
                        role_map[thscode],
                        float(spot_px),
                        float(fut_px),
                        float(fut_settle) if fut_settle is not None else None,
                        ltd,
                        int(dte),
                        raw_disc,
                        ann_disc,
                        div_flag,
                        near_flag,
                        note,
                    )
                )
                contracts_seen.add(thscode)

        db.conn.execute("BEGIN TRANSACTION")
        db.conn.execute("DELETE FROM calc_l2_if_basis_daily")
        if insert_records:
            db.conn.executemany(
                """
                INSERT INTO calc_l2_if_basis_daily (
                    trade_date, thscode, contract_role, spot_close, futures_close,
                    futures_settle, last_trade_date, dte_calendar_days,
                    raw_discount_rate, annualized_discount_rate,
                    is_dividend_season, is_near_expiry, data_quality_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                insert_records,
            )
        db.conn.execute("COMMIT")

        min_dt = min(by_date.keys()) if by_date else None
        max_dt = max(by_date.keys()) if by_date else None
        db.finish_etl_run(
            run_id,
            status="success",
            rows_affected=len(insert_records),
            as_of_date=max_dt,
        )
        return FuturesBasisCalcSummary(
            rows_written=len(insert_records),
            contracts_covered=len(contracts_seen),
            min_date=min_dt,
            max_date=max_dt,
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        db.finish_etl_run(run_id, status="failed", error_message=f"{type(exc).__name__}: {exc}")
        raise
