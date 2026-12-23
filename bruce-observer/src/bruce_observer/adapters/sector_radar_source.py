"""L3.5 行业 ETF 拥挤度与脆性雷达（sector_radar）独立数据源适配器。

架构红线：
1. 物理隔离：仅读写 `ref_sector_etf_pool`、`raw_sector_etf_*` 与 `raw_stock_margin_daily`，
   严禁向 L2 宽基 19 ETF 表（`ref_etf_pool`、`raw_etf_shares_daily`）写入任何记录；
2. 零前视偏差：季报重仓股强制附加保守法定披露生效日 `effective_date`
   （Q1 03-31→05-01，Q2 06-30→08-01，Q3 09-30→11-01，Q4 12-31→次年02-01）；
3. 份额拆合股自动清洗与 Fail-Closed：用未复权 `unit_nav` 与前复权 `close` 反推 `implied_split`，
   剥离拆合股假跳变并对残余 >30% 异常跳变置 `is_anomaly=TRUE` 且 `adj_sh_chg_1d=NULL`；
4. 所有错误信息强制脱敏，绝不泄露任何 API Key。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import akshare as ak
import numpy as np
import pandas as pd
import yaml

from bruce_observer.adapters.base import PublicSourceError, call_with_timeout_and_retry
from bruce_observer.adapters.hithink_cli import HithinkCliAdapter
from bruce_observer.adapters.hithink_rest import (
    HITHINK_SOURCE_NAME,
    HithinkRestAdapter,
    ms_to_shanghai_date,
)
from bruce_observer.adapters.macro_public import _to_date, _to_float, upsert_macro_series_rows
from bruce_observer.adapters.structure_public import fetch_hk_index
from bruce_observer.config import AppConfig, load_config, sanitize_text
from bruce_observer.db import BruceDB

SECTOR_RADAR_DEFAULT_PARAMS: dict[str, float] = {
    "crowd_z_orange": 1.0,
    "crowd_z_red": 1.3,
    "vr20_thresh": 1.5,
    "sh5d_pct_thresh": 2.0,
    "sh5d_z_thresh": 0.8,
    "prem_chg_thresh": 0.15,
    "rz_bal_z_thresh": 1.0,
    "split_jump_thresh": 0.25,
    "anomaly_jump_thresh": 0.30,
}


@dataclass(frozen=True)
class SectorSyncReport:
    job_name: str
    ok: bool
    rows_written: int
    as_of_date: date | None
    elapsed_seconds: float
    detail: str
    error: str | None = None


def effective_date_for_quarter(q_end: date) -> date:
    """保守法定季报披露生效日（彻底杜绝回测与实盘前视偏差）。"""
    md = (q_end.month, q_end.day)
    if md == (3, 31):
        return date(q_end.year, 5, 1)
    if md == (6, 30):
        return date(q_end.year, 8, 1)
    if md == (9, 30):
        return date(q_end.year, 11, 1)
    if md == (12, 31):
        return date(q_end.year + 1, 2, 1)
    return q_end + timedelta(days=31)


def load_sector_etf_pool_config(
    config: AppConfig | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float], str]:
    """读取 `config/sector_etf_pool.yaml`，返回 `(etfs, params, calibrated_version)`。"""
    cfg = config or load_config()
    params = dict(SECTOR_RADAR_DEFAULT_PARAMS)
    if not cfg.sector_etf_pool_path.exists():
        return [], params, "sector_radar_v1"

    raw = yaml.safe_load(cfg.sector_etf_pool_path.read_text(encoding="utf-8")) or {}
    cal_ver = str(raw.get("calibrated_version") or "sector_radar_v1")
    raw_params = raw.get("params") or {}
    for k, v in raw_params.items():
        if v is not None:
            params[str(k)] = float(v)

    etfs: list[dict[str, Any]] = []
    for item in raw.get("etfs") or []:
        code = str(item.get("thscode") or "").strip().upper()
        if not code:
            continue
        exchange = str(item.get("exchange") or ("SH" if code.endswith(".SH") else "SZ")).strip().upper()
        etfs.append(
            {
                "thscode": code,
                "name": str(item.get("name") or code).strip(),
                "sector_group": str(item.get("sector_group") or "tech").strip(),
                "exchange": exchange,
                "is_active": bool(item.get("is_active", True)),
                "calibrated_version": cal_ver,
                "note": str(item.get("note") or "").strip() or None,
            }
        )
    return etfs, params, cal_ver


def seed_sector_etf_pool(db: BruceDB, config: AppConfig | None = None) -> int:
    """幂等同步 18 只行业/主题 ETF 标的池至 `ref_sector_etf_pool`（停用已移除标的但不删历史）。"""
    cfg = config or load_config()
    etfs, _, _ = load_sector_etf_pool_config(cfg)
    if not etfs:
        return 0

    active_codes = {e["thscode"] for e in etfs if e["is_active"]}
    db.conn.execute("BEGIN TRANSACTION")
    try:
        existing = [r[0] for r in db.conn.execute("SELECT thscode FROM ref_sector_etf_pool").fetchall()]
        for old_code in existing:
            if old_code not in active_codes:
                db.conn.execute("UPDATE ref_sector_etf_pool SET is_active = FALSE WHERE thscode = ?", [old_code])
        for item in etfs:
            db.conn.execute(
                """
                INSERT INTO ref_sector_etf_pool (
                    thscode, name, sector_group, exchange, is_active, calibrated_version, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (thscode) DO UPDATE SET
                    name = EXCLUDED.name,
                    sector_group = EXCLUDED.sector_group,
                    exchange = EXCLUDED.exchange,
                    is_active = EXCLUDED.is_active,
                    calibrated_version = EXCLUDED.calibrated_version,
                    note = EXCLUDED.note
                """,
                [
                    item["thscode"],
                    item["name"],
                    item["sector_group"],
                    item["exchange"],
                    item["is_active"],
                    item["calibrated_version"],
                    item["note"],
                ],
            )
        db.conn.execute("COMMIT")
    except Exception:
        db.conn.execute("ROLLBACK")
        raise
    return len(active_codes)


def get_active_sector_etf_codes(db: BruceDB, config: AppConfig | None = None) -> list[str]:
    """返回当前活跃行业 ETF 代码列表（若表为空则先自动从 YAML 种子化）。"""
    rows = db.conn.execute(
        "SELECT thscode FROM ref_sector_etf_pool WHERE is_active = TRUE ORDER BY sector_group, thscode"
    ).fetchall()
    if not rows:
        seed_sector_etf_pool(db, config)
        rows = db.conn.execute(
            "SELECT thscode FROM ref_sector_etf_pool WHERE is_active = TRUE ORDER BY sector_group, thscode"
        ).fetchall()
    return [str(r[0]) for r in rows]


def _get_trading_calendar(
    db: BruceDB,
    start_date: date,
    end_date: date,
) -> list[date]:
    """优先从只读 `fuyao_raw.v_daily` 获取精确 A 股交易日历，未挂载时回退工作日。"""
    if db.market_attached:
        rows = db.conn.execute(
            """
            SELECT DISTINCT date
            FROM fuyao_raw.v_daily
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC
            """,
            [start_date, end_date],
        ).fetchall()
        if rows:
            return [r[0] for r in rows]
    out: list[date] = []
    cur = start_date
    while cur <= end_date:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _get_recent_trading_dates(db: BruceDB, lookback_days: int, ref_date: date) -> list[date]:
    if db.market_attached:
        rows = db.conn.execute(
            """
            SELECT DISTINCT date
            FROM fuyao_raw.v_daily
            WHERE date <= ?
            ORDER BY date DESC
            LIMIT ?
            """,
            [ref_date, max(1, int(lookback_days))],
        ).fetchall()
        if rows:
            return sorted(r[0] for r in rows)
    out: list[date] = []
    cur = ref_date
    while len(out) < max(1, int(lookback_days)):
        if cur.weekday() < 5:
            out.append(cur)
        cur -= timedelta(days=1)
    return sorted(out)


# ----------------------------------------------------------------------
# 纯函数：ETF 份额拆合股清洗与异常隔离（供单测与刷新复用）
# ----------------------------------------------------------------------


def compute_cleaned_share_changes(
    shares_df: pd.DataFrame,
    nav_df: pd.DataFrame,
    prices_df: pd.DataFrame,
    *,
    split_jump_thresh: float = 0.25,
    anomaly_jump_thresh: float = 0.30,
) -> pd.DataFrame:
    """按单只 ETF 时序计算 `implied_split`、`adj_sh_chg_1d`（小数比例）与 `is_anomaly`。

    规则：
    - `raw_sh_chg = raw_shares(t) / raw_shares(t-1) - 1`
    - `implied_split = (unit_nav(t-1) * (close(t) / close(t-1))) / unit_nav(t)`
    - 若 `|raw_sh_chg| > split_jump_thresh` 且 `implied_split` 有效且 `|implied_split - 1| > 0.15`，
      按拆合股因子修正份额变化：`(raw_shares(t) / implied_split) / raw_shares(t-1) - 1`；
    - 修正后若仍超过 `anomaly_jump_thresh`（如联接基金巨额申赎/数据错漏），按 Fail-Closed 置
      `is_anomaly = True` 且 `adj_sh_chg_1d = NaN`。
    """
    if shares_df.empty:
        return pd.DataFrame(
            columns=["thscode", "trade_date", "raw_shares", "implied_split", "adj_sh_chg_1d", "is_anomaly"]
        )

    sh = shares_df[["thscode", "trade_date", "raw_shares"]].copy()
    sh["trade_date"] = pd.to_datetime(sh["trade_date"])

    if not nav_df.empty:
        nv = nav_df[["thscode", "trade_date", "unit_nav"]].copy()
        nv["trade_date"] = pd.to_datetime(nv["trade_date"])
        sh = sh.merge(nv, on=["thscode", "trade_date"], how="left")
    else:
        sh["unit_nav"] = np.nan

    if not prices_df.empty:
        px = prices_df[["thscode", "trade_date", "close"]].copy()
        px["trade_date"] = pd.to_datetime(px["trade_date"])
        sh = sh.merge(px, on=["thscode", "trade_date"], how="left")
    else:
        sh["close"] = np.nan

    parts: list[pd.DataFrame] = []
    for _, grp in sh.sort_values(["thscode", "trade_date"]).groupby("thscode", sort=False):
        g = grp.copy().reset_index(drop=True)
        raw_sh = g["raw_shares"].astype(float)
        prev_sh = raw_sh.shift(1)
        raw_chg = np.where((prev_sh > 0) & raw_sh.notna(), raw_sh / prev_sh - 1.0, np.nan)

        prev_nav = g["unit_nav"].shift(1)
        prev_cls = g["close"].shift(1)
        valid_split_inputs = (
            prev_nav.notna()
            & (prev_nav > 0)
            & g["unit_nav"].notna()
            & (g["unit_nav"] > 0)
            & prev_cls.notna()
            & (prev_cls > 0)
            & g["close"].notna()
            & (g["close"] > 0)
        )
        raw_implied = np.where(
            valid_split_inputs,
            (prev_nav * (g["close"] / prev_cls)) / g["unit_nav"],
            1.0,
        )

        is_split = (
            pd.notna(raw_chg)
            & (np.abs(raw_chg) > split_jump_thresh)
            & valid_split_inputs
            & (np.abs(raw_implied - 1.0) > 0.15)
            & (raw_implied > 0.05)
            & (raw_implied < 20.0)
        )
        eff_split = np.where(is_split, raw_implied, 1.0)
        adj_chg = np.where(
            is_split & (prev_sh > 0),
            (raw_sh / eff_split) / prev_sh - 1.0,
            raw_chg,
        )
        is_anom = pd.notna(adj_chg) & (np.abs(adj_chg) > anomaly_jump_thresh)
        final_chg = np.where(is_anom, np.nan, adj_chg)

        g["implied_split"] = eff_split.astype(float)
        g["adj_sh_chg_1d"] = final_chg
        g["is_anomaly"] = is_anom.astype(bool)
        parts.append(g[["thscode", "trade_date", "raw_shares", "implied_split", "adj_sh_chg_1d", "is_anomaly"]])

    out = pd.concat(parts, ignore_index=True)
    out["trade_date"] = out["trade_date"].dt.date
    return out


def refresh_sector_shares_cleaning(db: BruceDB, config: AppConfig | None = None) -> int:
    """结合 `raw_sector_etf_nav_daily` 与 `raw_sector_etf_prices_daily` 刷新份额拆合股清洗列。"""
    cfg = config or load_config()
    _, params, _ = load_sector_etf_pool_config(cfg)
    split_th = float(params.get("split_jump_thresh", cfg.sector_radar.split_jump_thresh))
    anom_th = float(params.get("anomaly_jump_thresh", cfg.sector_radar.anomaly_jump_thresh))

    sh_df = db.conn.execute(
        "SELECT thscode, trade_date, raw_shares FROM raw_sector_etf_shares_daily ORDER BY thscode, trade_date"
    ).fetchdf()
    if sh_df.empty:
        return 0
    nv_df = db.conn.execute(
        "SELECT thscode, trade_date, unit_nav FROM raw_sector_etf_nav_daily ORDER BY thscode, trade_date"
    ).fetchdf()
    px_df = db.conn.execute(
        "SELECT thscode, trade_date, close FROM raw_sector_etf_prices_daily ORDER BY thscode, trade_date"
    ).fetchdf()

    cleaned = compute_cleaned_share_changes(
        sh_df,
        nv_df,
        px_df,
        split_jump_thresh=split_th,
        anomaly_jump_thresh=anom_th,
    )
    if cleaned.empty:
        return 0

    update_rows = [
        (
            float(r["implied_split"]),
            float(r["adj_sh_chg_1d"]) if pd.notna(r["adj_sh_chg_1d"]) else None,
            bool(r["is_anomaly"]),
            str(r["thscode"]),
            r["trade_date"],
        )
        for _, r in cleaned.iterrows()
    ]
    db.conn.execute("BEGIN TRANSACTION")
    try:
        db.conn.executemany(
            """
            UPDATE raw_sector_etf_shares_daily
            SET implied_split = ?, adj_sh_chg_1d = ?, is_anomaly = ?
            WHERE thscode = ? AND trade_date = ?
            """,
            update_rows,
        )
        db.conn.execute("COMMIT")
    except Exception:
        db.conn.execute("ROLLBACK")
        raise
    return len(update_rows)


# ----------------------------------------------------------------------
# 分项数据同步函数
# ----------------------------------------------------------------------


def sync_sector_etf_prices(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    days: int = 15,
    start_date: date | None = None,
    end_date: date | None = None,
    target_codes: list[str] | None = None,
    force_refresh: bool = False,
) -> SectorSyncReport:
    """同步行业 ETF 前复权日线至 `raw_sector_etf_prices_daily`（18 只 = 2 次批量 REST 请求）。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    codes = target_codes or get_active_sector_etf_codes(db, cfg)
    tz = ZoneInfo(cfg.timezone)
    eff_end = end_date or datetime.now(tz).date()
    eff_start = start_date or (eff_end - timedelta(days=max(days, 5)))

    run_id = db.start_etl_run("sync_sector_etf_prices", HITHINK_SOURCE_NAME)
    try:
        res = rest_adapter.get_fund_daily_batch(
            codes,
            start_date=eff_start,
            end_date=eff_end,
            batch_size=10,
            force_refresh=force_refresh,
            ttl_hours=2.0,
        )
        rows = [
            (
                r["thscode"],
                r["trade_date"],
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r["volume"],
                r["turnover"],
                "forward",
                f"{HITHINK_SOURCE_NAME} (fund/market/historical-batch)",
            )
            for r in res.rows
        ]
        if rows:
            db.conn.execute("BEGIN TRANSACTION")
            try:
                db.conn.executemany(
                    """
                    INSERT INTO raw_sector_etf_prices_daily (
                        thscode, trade_date, open, high, low, close, volume, turnover,
                        adjust_mode, source, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT (thscode, trade_date) DO UPDATE SET
                        open = EXCLUDED.open,
                        high = EXCLUDED.high,
                        low = EXCLUDED.low,
                        close = EXCLUDED.close,
                        volume = EXCLUDED.volume,
                        turnover = EXCLUDED.turnover,
                        source = EXCLUDED.source,
                        ingested_at = EXCLUDED.ingested_at
                    """,
                    rows,
                )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise

        max_dt = max((r[1] for r in rows), default=res.as_of_date)
        db.finish_etl_run(run_id, status="success", rows_affected=len(rows), as_of_date=max_dt)
        return SectorSyncReport(
            job_name="sync_sector_etf_prices",
            ok=True,
            rows_written=len(rows),
            as_of_date=max_dt,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"{len(codes)}只ETF ({eff_start}~{eff_end})",
        )
    except Exception as exc:
        err = sanitize_text(f"{type(exc).__name__}: {exc}")
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err)
        return SectorSyncReport(
            job_name="sync_sector_etf_prices",
            ok=False,
            rows_written=0,
            as_of_date=None,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail="行业ETF日线同步失败",
            error=err,
        )


def sync_sector_etf_nav(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    mode: str = "snapshot",
    target_codes: list[str] | None = None,
    since_date: date = date(2023, 9, 1),
    max_workers: int = 4,
) -> SectorSyncReport:
    """同步行业 ETF 单位净值与复权净值（`snapshot` 走 1 次 CLI 批量快照，`fyear` 拉近 5 年历史）。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    codes = target_codes or get_active_sector_etf_codes(db, cfg)
    cli = HithinkCliAdapter(cfg)
    src = f"{HITHINK_SOURCE_NAME} (fund nav-{mode})"
    run_id = db.start_etl_run(f"sync_sector_etf_nav_{mode}", src)

    rows: list[tuple[Any, ...]] = []
    try:
        if mode == "snapshot":
            for i in range(0, len(codes), 20):
                chunk = codes[i : i + 20]
                body = cli.run_json(["fund", "nav-snapshot", "--thscodes", ",".join(chunk)], timeout=45.0)
                if not body.get("ok"):
                    continue
                for it in (body.get("data") or {}).get("item") or []:
                    ec = str(it.get("thscode") or "").strip().upper()
                    dt = ms_to_shanghai_date(it.get("nav_date"), cfg.timezone)
                    u_nav = _to_float(it.get("unit_nav"))
                    a_nav = _to_float(it.get("adj_nav"))
                    if ec and dt and (u_nav or a_nav):
                        rows.append((ec, dt, u_nav, a_nav, src))
        else:
            range_arg = "fyear" if mode in ("fyear", "history") else mode

            def _fetch_one(code: str) -> list[tuple[Any, ...]]:
                body = cli.run_json(["fund", "nav", "--thscode", code, "--range", range_arg], timeout=45.0)
                out: list[tuple[Any, ...]] = []
                if body.get("ok"):
                    for it in (body.get("data") or {}).get("item") or []:
                        dt = ms_to_shanghai_date(it.get("nav_date"), cfg.timezone)
                        if dt is None or dt < since_date:
                            continue
                        u_nav = _to_float(it.get("unit_nav"))
                        a_nav = _to_float(it.get("adj_nav"))
                        if u_nav or a_nav:
                            out.append((code, dt, u_nav, a_nav, src))
                return out

            with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
                for sub_rows in pool.map(_fetch_one, codes):
                    rows.extend(sub_rows)

        if rows:
            db.conn.execute("BEGIN TRANSACTION")
            try:
                db.conn.executemany(
                    """
                    INSERT INTO raw_sector_etf_nav_daily (
                        thscode, trade_date, unit_nav, adj_nav, source, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT (thscode, trade_date) DO UPDATE SET
                        unit_nav = COALESCE(EXCLUDED.unit_nav, raw_sector_etf_nav_daily.unit_nav),
                        adj_nav = COALESCE(EXCLUDED.adj_nav, raw_sector_etf_nav_daily.adj_nav),
                        source = EXCLUDED.source,
                        ingested_at = EXCLUDED.ingested_at
                    """,
                    rows,
                )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise

        max_dt = max((r[1] for r in rows), default=None)
        db.finish_etl_run(run_id, status="success" if rows else "partial", rows_affected=len(rows), as_of_date=max_dt)
        return SectorSyncReport(
            job_name=f"sync_sector_etf_nav_{mode}",
            ok=len(rows) > 0,
            rows_written=len(rows),
            as_of_date=max_dt,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"mode={mode}, {len(codes)}只ETF",
            error=None if rows else "未获取到有效净值记录",
        )
    except Exception as exc:
        err = sanitize_text(f"{type(exc).__name__}: {exc}")
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err)
        return SectorSyncReport(
            job_name=f"sync_sector_etf_nav_{mode}",
            ok=False,
            rows_written=0,
            as_of_date=None,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"mode={mode} 净值拉取失败",
            error=err,
        )


def _recent_quarter_ends(ref_date: date, count: int = 2) -> list[str]:
    """返回截至 `ref_date` 之前最近的 `count` 个标准季末日期字符串。"""
    candidates: list[date] = []
    for yr in range(ref_date.year - 2, ref_date.year + 1):
        for mo, dy in ((3, 31), (6, 30), (9, 30), (12, 31)):
            d = date(yr, mo, dy)
            if d < ref_date:
                candidates.append(d)
    candidates.sort()
    return [d.isoformat() for d in candidates[-count:]]


def _quarter_ends_between(start_date: date, end_date: date) -> list[str]:
    """返回覆盖 `start_date..end_date`（含前溯 1 个基准季末）的全部季末日期字符串。"""
    start_yr = start_date.year - 1
    out: list[date] = []
    for yr in range(start_yr, end_date.year + 1):
        for mo, dy in ((3, 31), (6, 30), (9, 30), (12, 31)):
            d = date(yr, mo, dy)
            if d >= (start_date - timedelta(days=120)) and d < end_date:
                out.append(d)
    return [d.isoformat() for d in sorted(out)]


def _load_ticker_to_thscode_map(db: BruceDB) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if db.market_attached:
        for tk, ths in db.conn.execute("SELECT ticker, thscode FROM fuyao_raw.v_symbol").fetchall():
            if tk and ths:
                mapping[str(tk).strip()] = str(ths).strip().upper()
    return mapping


def _resolve_stock_thscode(raw_ticker: str, ticker_map: dict[str, str]) -> str:
    clean = str(raw_ticker).strip().upper()
    if "." in clean:
        tk_part = clean.split(".")[0].strip()
        if tk_part in ticker_map:
            return ticker_map[tk_part]
        return clean
    if clean in ticker_map:
        return ticker_map[clean]
    if clean.startswith(("6", "9")):
        return f"{clean}.SH"
    if clean.startswith(("0", "3")):
        return f"{clean}.SZ"
    return f"{clean}.BJ"


def sync_sector_etf_holdings(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    quarters: list[str] | None = None,
    target_codes: list[str] | None = None,
    max_workers: int = 4,
) -> SectorSyncReport:
    """同步行业 ETF 季报前十大重仓股（零前视 `effective_date` 强制落库）。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    codes = target_codes or get_active_sector_etf_codes(db, cfg)
    tz = ZoneInfo(cfg.timezone)
    q_list = quarters or _recent_quarter_ends(datetime.now(tz).date(), count=2)
    ticker_map = _load_ticker_to_thscode_map(db)
    cli = HithinkCliAdapter(cfg)
    src = f"{HITHINK_SOURCE_NAME} (fund stock-history)"
    run_id = db.start_etl_run("sync_sector_etf_holdings", src)

    def _fetch_one(task: tuple[str, str]) -> list[tuple[Any, ...]]:
        ec, qd = task
        body = cli.run_json(
            ["fund", "stock-history", "--thscode", ec, "--report-type", "quarter", "--end-date", qd],
            timeout=45.0,
        )
        if not body.get("ok"):
            return []
        q_dt = date.fromisoformat(qd)
        eff_dt = effective_date_for_quarter(q_dt)
        raw_items = (body.get("data") or {}).get("item") or []
        stocks = [x for x in raw_items if x.get("asset_type") == "stock"]
        ranked = [x for x in stocks if x.get("rank") is not None and int(x.get("rank")) <= 10]
        if not ranked:
            stocks.sort(key=lambda x: float(x.get("hold_ratio") or 0.0), reverse=True)
            ranked = stocks[:10]
            for idx, item in enumerate(ranked, 1):
                item["rank"] = idx
        out: list[tuple[Any, ...]] = []
        for x in ranked:
            raw_tk = str(x.get("ticker") or x.get("thscode") or "").strip()
            if not raw_tk:
                continue
            full_code = _resolve_stock_thscode(raw_tk, ticker_map)
            ratio = _to_float(x.get("hold_ratio"))
            if ratio is None or ratio <= 0:
                continue
            out.append(
                (
                    ec,
                    q_dt,
                    eff_dt,
                    full_code,
                    str(x.get("name") or "").strip() or None,
                    ratio,
                    _to_float(x.get("market_value")),
                    int(x.get("rank") or 99),
                    src,
                )
            )
        return out

    try:
        tasks = [(ec, qd) for ec in codes for qd in q_list]
        rows: list[tuple[Any, ...]] = []
        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            for sub_rows in pool.map(_fetch_one, tasks):
                rows.extend(sub_rows)

        if rows:
            db.conn.execute("BEGIN TRANSACTION")
            try:
                db.conn.executemany(
                    """
                    INSERT INTO raw_sector_etf_holdings_q (
                        etf_code, report_end, effective_date, stock_code, stock_name,
                        hold_ratio, market_value, rank, source, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT (etf_code, report_end, stock_code) DO UPDATE SET
                        effective_date = EXCLUDED.effective_date,
                        stock_name = COALESCE(EXCLUDED.stock_name, raw_sector_etf_holdings_q.stock_name),
                        hold_ratio = EXCLUDED.hold_ratio,
                        market_value = EXCLUDED.market_value,
                        rank = EXCLUDED.rank,
                        source = EXCLUDED.source,
                        ingested_at = EXCLUDED.ingested_at
                    """,
                    rows,
                )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise

        max_q = max((r[1] for r in rows), default=None)
        db.finish_etl_run(run_id, status="success" if rows else "partial", rows_affected=len(rows), as_of_date=max_q)
        return SectorSyncReport(
            job_name="sync_sector_etf_holdings",
            ok=len(rows) > 0,
            rows_written=len(rows),
            as_of_date=max_q,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"{len(codes)}只ETF × {len(q_list)}季 ({q_list[0]}~{q_list[-1]})" if q_list else "无目标季报",
            error=None if rows else "未获取到季报重仓股记录",
        )
    except Exception as exc:
        err = sanitize_text(f"{type(exc).__name__}: {exc}")
        db.finish_etl_run(run_id, status="failed", rows_affected=0, error_message=err)
        return SectorSyncReport(
            job_name="sync_sector_etf_holdings",
            ok=False,
            rows_written=0,
            as_of_date=None,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail="季报持仓同步失败",
            error=err,
        )


def sync_sector_etf_shares(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    target_dates: list[date] | None = None,
    lookback_days: int = 5,
    start_date: date | None = None,
    end_date: date | None = None,
    target_codes: list[str] | None = None,
    max_workers: int = 8,
    force_refresh: bool = False,
) -> SectorSyncReport:
    """同步行业 ETF 上交所+深交所官方日频份额，并自动执行拆合股与异常跳变清洗。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    codes = target_codes or get_active_sector_etf_codes(db, cfg)
    sse_tickers = {c.split(".")[0]: c for c in codes if c.endswith(".SH")}
    szse_tickers = {c.split(".")[0]: c for c in codes if c.endswith(".SZ")}

    tz = ZoneInfo(cfg.timezone)
    today_sh = datetime.now(tz).date()
    if target_dates is not None:
        cal_dates = sorted(set(target_dates))
    elif start_date is not None:
        cal_dates = _get_trading_calendar(db, start_date, end_date or today_sh)
    else:
        cal_dates = _get_recent_trading_dates(db, lookback_days, end_date or today_sh)

    src = "上交所(fund_etf_scale_sse) + 深交所(fund_scale_daily_szse)"
    run_id = db.start_etl_run("sync_sector_etf_shares", src)
    if not cal_dates:
        db.finish_etl_run(run_id, status="success", rows_affected=0)
        return SectorSyncReport("sync_sector_etf_shares", True, 0, None, 0.0, "无待同步交易日")

    def _upsert_rows(batch: list[tuple[Any, ...]]) -> int:
        if not batch:
            return 0
        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.executemany(
                """
                INSERT INTO raw_sector_etf_shares_daily (
                    thscode, trade_date, raw_shares, implied_split, adj_sh_chg_1d, is_anomaly,
                    source, ingested_at
                ) VALUES (?, ?, ?, 1.0, NULL, FALSE, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (thscode, trade_date) DO UPDATE SET
                    raw_shares = EXCLUDED.raw_shares,
                    source = EXCLUDED.source,
                    ingested_at = EXCLUDED.ingested_at
                """,
                batch,
            )
            db.conn.execute("COMMIT")
            return len(batch)
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

    total_written = 0
    sse_failed = 0
    szse_failed = 0
    try:
        # 1. 深交所 ETF（支持 150 天区间批量查询，按缺失区间拉取）
        if szse_tickers:
            ph = ",".join("?" for _ in szse_tickers)
            sz_counts = dict(
                db.conn.execute(
                    f"""
                    SELECT trade_date, COUNT(DISTINCT thscode)
                    FROM raw_sector_etf_shares_daily
                    WHERE thscode IN ({ph}) AND trade_date BETWEEN ? AND ?
                    GROUP BY trade_date
                    """,
                    [*szse_tickers.values(), cal_dates[0], cal_dates[-1]],
                ).fetchall()
            )
            missing_sz_dates = (
                list(cal_dates)
                if force_refresh
                else [d for d in cal_dates if sz_counts.get(d, 0) < len(szse_tickers)]
            )
            if missing_sz_dates:
                cur_s = missing_sz_dates[0]
                max_sz_d = missing_sz_dates[-1]
                while cur_s <= max_sz_d:
                    cur_e = min(max_sz_d, cur_s + timedelta(days=150))
                    # 仅当此区间包含缺失日期时才发请求
                    if any(cur_s <= d <= cur_e for d in missing_sz_dates):
                        s_str = cur_s.strftime("%Y%m%d")
                        e_str = cur_e.strftime("%Y%m%d")
                        try:
                            df_sz = call_with_timeout_and_retry(
                                lambda a=s_str, b=e_str: ak.fund_scale_daily_szse(
                                    start_date=a, end_date=b, symbol="ETF"
                                ),
                                timeout_seconds=35.0,
                                max_retries=2,
                            )
                            if df_sz is not None and not df_sz.empty and "基金代码" in df_sz.columns:
                                sub = df_sz[df_sz["基金代码"].astype(str).str.strip().isin(szse_tickers.keys())]
                                chunk_rows: list[tuple[Any, ...]] = []
                                for _, r in sub.iterrows():
                                    tk = str(r["基金代码"]).strip()
                                    td = _to_date(r.get("日期"))
                                    sh = _to_float(r.get("基金份额"))
                                    if td is not None and sh is not None and sh > 0:
                                        chunk_rows.append(
                                            (
                                                szse_tickers[tk],
                                                td,
                                                sh,
                                                "深圳证券交易所公开份额 (fund_scale_daily_szse)",
                                            )
                                        )
                                total_written += _upsert_rows(chunk_rows)
                        except PublicSourceError:
                            szse_failed += 1
                    cur_s = cur_e + timedelta(days=1)

        # 2. 上交所 ETF（按交易日并发拉取缺失日期，分批落盘）
        if sse_tickers:
            ph = ",".join("?" for _ in sse_tickers)
            sh_counts = dict(
                db.conn.execute(
                    f"""
                    SELECT trade_date, COUNT(DISTINCT thscode)
                    FROM raw_sector_etf_shares_daily
                    WHERE thscode IN ({ph}) AND trade_date BETWEEN ? AND ?
                    GROUP BY trade_date
                    """,
                    [*sse_tickers.values(), cal_dates[0], cal_dates[-1]],
                ).fetchall()
            )
            missing_sh_dates = (
                list(cal_dates)
                if force_refresh
                else [d for d in cal_dates if sh_counts.get(d, 0) < len(sse_tickers)]
            )

            def _fetch_sh_day(dt: date) -> tuple[list[tuple[Any, ...]], bool]:
                ds = dt.strftime("%Y%m%d")
                try:
                    df_sh = call_with_timeout_and_retry(
                        lambda s=ds: ak.fund_etf_scale_sse(date=s),
                        timeout_seconds=18.0,
                        max_retries=2,
                    )
                    if df_sh is None or df_sh.empty or "基金代码" not in df_sh.columns:
                        return [], True
                    sub = df_sh[df_sh["基金代码"].astype(str).str.strip().isin(sse_tickers.keys())]
                    out: list[tuple[Any, ...]] = []
                    for _, r in sub.iterrows():
                        tk = str(r["基金代码"]).strip()
                        td = _to_date(r.get("统计日期")) or dt
                        sh = _to_float(r.get("基金份额"))
                        if sh is not None and sh > 0:
                            out.append(
                                (
                                    sse_tickers[tk],
                                    td,
                                    sh,
                                    "上海证券交易所公开份额 (fund_etf_scale_sse)",
                                )
                            )
                    return out, True
                except PublicSourceError:
                    return [], False

            for b_start in range(0, len(missing_sh_dates), 60):
                chunk_dates = missing_sh_dates[b_start : b_start + 60]
                pending: list[tuple[Any, ...]] = []
                with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
                    futs = [pool.submit(_fetch_sh_day, d) for d in chunk_dates]
                    for fut in as_completed(futs):
                        d_rows, ok = fut.result()
                        if ok:
                            pending.extend(d_rows)
                        else:
                            sse_failed += 1
                total_written += _upsert_rows(pending)

        # 3. 刷新全表拆合股清洗与 Fail-Closed 异常隔离
        refresh_sector_shares_cleaning(db, cfg)

        max_dt = db.conn.execute("SELECT MAX(trade_date) FROM raw_sector_etf_shares_daily").fetchone()[0]
        status = "success" if (sse_failed == 0 and szse_failed == 0) else "partial"
        err_msg = (
            f"sse_failed={sse_failed}, szse_failed={szse_failed}"
            if (sse_failed or szse_failed)
            else None
        )
        db.finish_etl_run(run_id, status=status, rows_affected=total_written, as_of_date=max_dt, error_message=err_msg)
        return SectorSyncReport(
            job_name="sync_sector_etf_shares",
            ok=True,
            rows_written=total_written,
            as_of_date=max_dt,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"新增/更新 {total_written} 行 (目标 {len(codes)}只 × {len(cal_dates)}日)",
            error=err_msg,
        )
    except Exception as exc:
        err = sanitize_text(f"{type(exc).__name__}: {exc}")
        db.finish_etl_run(run_id, status="failed", rows_affected=total_written, error_message=err)
        return SectorSyncReport(
            job_name="sync_sector_etf_shares",
            ok=False,
            rows_written=total_written,
            as_of_date=None,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail="ETF份额同步失败",
            error=err,
        )


def sync_stock_margin_daily(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    target_dates: list[date] | None = None,
    lookback_days: int = 5,
    start_date: date | None = None,
    end_date: date | None = None,
    stock_codes: list[str] | None = None,
    max_workers: int = 8,
    force_refresh: bool = False,
) -> SectorSyncReport:
    """同步行业 ETF 季报重仓股的沪深交易所每日融资融券明细至 `raw_stock_margin_daily`。"""
    t0 = time.perf_counter()
    cfg = config or load_config()
    if stock_codes is not None:
        universe = sorted({c.strip().upper() for c in stock_codes if c.strip()})
    else:
        universe = [
            str(r[0])
            for r in db.conn.execute(
                """
                SELECT DISTINCT stock_code
                FROM raw_sector_etf_holdings_q
                WHERE etf_code IN (SELECT thscode FROM ref_sector_etf_pool WHERE is_active = TRUE)
                ORDER BY stock_code
                """
            ).fetchall()
        ]
    sh_map = {c.split(".")[0]: c for c in universe if c.endswith(".SH")}
    sz_map = {c.split(".")[0]: c for c in universe if c.endswith(".SZ")}

    tz = ZoneInfo(cfg.timezone)
    today_sh = datetime.now(tz).date()
    if target_dates is not None:
        cal_dates = sorted(set(target_dates))
    elif start_date is not None:
        cal_dates = _get_trading_calendar(db, start_date, end_date or today_sh)
    else:
        cal_dates = _get_recent_trading_dates(db, lookback_days, end_date or today_sh)

    src = "上交所(stock_margin_detail_sse) + 深交所(stock_margin_detail_szse)"
    run_id = db.start_etl_run("sync_stock_margin_daily", src)
    if not universe or not cal_dates:
        db.finish_etl_run(run_id, status="success", rows_affected=0)
        return SectorSyncReport("sync_stock_margin_daily", True, 0, None, 0.0, "无待同步重仓股或交易日")

    def _upsert_batch(batch: list[tuple[Any, ...]]) -> int:
        if not batch:
            return 0
        db.conn.execute("BEGIN TRANSACTION")
        try:
            db.conn.executemany(
                """
                INSERT INTO raw_stock_margin_daily (
                    thscode, trade_date, rzye, rzmre, rzche, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT (thscode, trade_date) DO UPDATE SET
                    rzye = EXCLUDED.rzye,
                    rzmre = EXCLUDED.rzmre,
                    rzche = COALESCE(EXCLUDED.rzche, raw_stock_margin_daily.rzche),
                    source = EXCLUDED.source,
                    ingested_at = EXCLUDED.ingested_at
                """,
                batch,
            )
            db.conn.execute("COMMIT")
            return len(batch)
        except Exception:
            db.conn.execute("ROLLBACK")
            raise

    total_written = 0
    sh_failed = 0
    sz_failed = 0
    try:
        # 1. 上交所融资明细
        if sh_map:
            ph = ",".join("?" for _ in sh_map)
            sh_counts = dict(
                db.conn.execute(
                    f"""
                    SELECT trade_date, COUNT(DISTINCT thscode)
                    FROM raw_stock_margin_daily
                    WHERE thscode IN ({ph}) AND trade_date BETWEEN ? AND ?
                    GROUP BY trade_date
                    """,
                    [*sh_map.values(), cal_dates[0], cal_dates[-1]],
                ).fetchall()
            )
            # 两融标的不一定涵盖全部重仓股（约 70%-95% 覆盖率）；若完全缺失或覆盖偏低则拉取
            min_sh_cov = max(1, int(len(sh_map) * 0.45))
            todo_sh = list(cal_dates) if force_refresh else [d for d in cal_dates if sh_counts.get(d, 0) < min_sh_cov]

            def _fetch_m_sh(dt: date) -> tuple[list[tuple[Any, ...]], bool]:
                ds = dt.strftime("%Y%m%d")
                try:
                    df = call_with_timeout_and_retry(
                        lambda s=ds: ak.stock_margin_detail_sse(date=s),
                        timeout_seconds=20.0,
                        max_retries=2,
                    )
                    if df is None or df.empty or "标的证券代码" not in df.columns:
                        return [], True
                    sub = df[df["标的证券代码"].astype(str).str.strip().isin(sh_map.keys())]
                    out: list[tuple[Any, ...]] = []
                    for _, r in sub.iterrows():
                        tk = str(r["标的证券代码"]).strip()
                        out.append(
                            (
                                sh_map[tk],
                                dt,
                                _to_float(r.get("融资余额")),
                                _to_float(r.get("融资买入额")),
                                _to_float(r.get("融资偿还额")),
                                "上海证券交易所融资明细 (stock_margin_detail_sse)",
                            )
                        )
                    return out, True
                except PublicSourceError:
                    return [], False

            for b_start in range(0, len(todo_sh), 60):
                chunk = todo_sh[b_start : b_start + 60]
                pending: list[tuple[Any, ...]] = []
                with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
                    futs = [pool.submit(_fetch_m_sh, d) for d in chunk]
                    for fut in as_completed(futs):
                        d_rows, ok = fut.result()
                        if ok:
                            pending.extend(d_rows)
                        else:
                            sh_failed += 1
                total_written += _upsert_batch(pending)

        # 2. 深交所融资明细
        if sz_map:
            ph = ",".join("?" for _ in sz_map)
            sz_counts = dict(
                db.conn.execute(
                    f"""
                    SELECT trade_date, COUNT(DISTINCT thscode)
                    FROM raw_stock_margin_daily
                    WHERE thscode IN ({ph}) AND trade_date BETWEEN ? AND ?
                    GROUP BY trade_date
                    """,
                    [*sz_map.values(), cal_dates[0], cal_dates[-1]],
                ).fetchall()
            )
            min_sz_cov = max(1, int(len(sz_map) * 0.45))
            todo_sz = list(cal_dates) if force_refresh else [d for d in cal_dates if sz_counts.get(d, 0) < min_sz_cov]

            def _fetch_m_sz(dt: date) -> tuple[list[tuple[Any, ...]], bool]:
                ds = dt.strftime("%Y%m%d")
                try:
                    df = call_with_timeout_and_retry(
                        lambda s=ds: ak.stock_margin_detail_szse(date=s),
                        timeout_seconds=20.0,
                        max_retries=2,
                    )
                    if df is None or df.empty or "证券代码" not in df.columns:
                        return [], True
                    codes_col = df["证券代码"].astype(str).str.strip().str.zfill(6)
                    sub = df[codes_col.isin(sz_map.keys())]
                    out: list[tuple[Any, ...]] = []
                    for _, r in sub.iterrows():
                        tk = str(r["证券代码"]).strip().zfill(6)
                        out.append(
                            (
                                sz_map[tk],
                                dt,
                                _to_float(r.get("融资余额")),
                                _to_float(r.get("融资买入额")),
                                None,
                                "深圳证券交易所融资明细 (stock_margin_detail_szse)",
                            )
                        )
                    return out, True
                except PublicSourceError:
                    return [], False

            for b_start in range(0, len(todo_sz), 60):
                chunk = todo_sz[b_start : b_start + 60]
                pending: list[tuple[Any, ...]] = []
                with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
                    futs = [pool.submit(_fetch_m_sz, d) for d in chunk]
                    for fut in as_completed(futs):
                        d_rows, ok = fut.result()
                        if ok:
                            pending.extend(d_rows)
                        else:
                            sz_failed += 1
                total_written += _upsert_batch(pending)

        max_dt = db.conn.execute("SELECT MAX(trade_date) FROM raw_stock_margin_daily").fetchone()[0]
        status = "success" if (sh_failed == 0 and sz_failed == 0) else "partial"
        err_msg = f"sh_failed={sh_failed}, sz_failed={sz_failed}" if (sh_failed or sz_failed) else None
        db.finish_etl_run(run_id, status=status, rows_affected=total_written, as_of_date=max_dt, error_message=err_msg)
        return SectorSyncReport(
            job_name="sync_stock_margin_daily",
            ok=True,
            rows_written=total_written,
            as_of_date=max_dt,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail=f"新增/更新 {total_written} 行 (重仓池 {len(universe)}只 × {len(cal_dates)}日)",
            error=err_msg,
        )
    except Exception as exc:
        err = sanitize_text(f"{type(exc).__name__}: {exc}")
        db.finish_etl_run(run_id, status="failed", rows_affected=total_written, error_message=err)
        return SectorSyncReport(
            job_name="sync_stock_margin_daily",
            ok=False,
            rows_written=total_written,
            as_of_date=None,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            detail="重仓股两融明细同步失败",
            error=err,
        )


def _sync_hk_indices_light(db: BruceDB) -> SectorSyncReport:
    """晚间轻量刷新恒生指数与恒生科技收盘，供 L2 港股结构趋势与宏观门控使用。"""
    t0 = time.perf_counter()
    written = 0
    max_dt: date | None = None
    errs: list[str] = []
    for sym in ("HSI", "HSTECH"):
        try:
            obs = fetch_hk_index(sym, timeout_seconds=20.0)
            written += upsert_macro_series_rows(db, obs)
            if obs:
                d_last = max(o.obs_date for o in obs)
                if max_dt is None or d_last > max_dt:
                    max_dt = d_last
        except Exception as exc:
            errs.append(f"{sym}:{type(exc).__name__}")
    return SectorSyncReport(
        job_name="sync_hk_indices_light",
        ok=written > 0,
        rows_written=written,
        as_of_date=max_dt,
        elapsed_seconds=round(time.perf_counter() - t0, 2),
        detail="HSI + HSTECH 港股收盘刷新",
        error="; ".join(errs) if errs else None,
    )


# ----------------------------------------------------------------------
# 冷启动一次性复用回测库（零重复抓取）
# ----------------------------------------------------------------------


def import_from_backtest_duckdb(
    db: BruceDB,
    scratch_db_path: Path | str,
    config: AppConfig | None = None,
) -> dict[str, int]:
    """将已验证的三年回测库（`step0_bt.duckdb`）只读导入至独立 `raw_sector_etf_*` 与 `raw_stock_margin_daily`。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    src_path = Path(scratch_db_path).expanduser().resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"回测库不存在: {src_path}")

    alias = "bt_import_src"
    escaped = str(src_path).replace("'", "''")
    counts: dict[str, int] = {}
    db.conn.execute(f"ATTACH '{escaped}' AS {alias} (READ_ONLY)")
    try:
        db.conn.execute("BEGIN TRANSACTION")
        try:
            # 1. etf_daily -> raw_sector_etf_prices_daily
            c_before = db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_prices_daily").fetchone()[0]
            db.conn.execute(
                f"""
                INSERT OR IGNORE INTO raw_sector_etf_prices_daily (
                    thscode, trade_date, open, high, low, close, volume, turnover,
                    adjust_mode, source, ingested_at
                )
                SELECT thscode, trade_date, open, high, low, close, volume, turnover,
                       'forward', '{HITHINK_SOURCE_NAME} (3Y历史回填导入)', CURRENT_TIMESTAMP
                FROM {alias}.etf_daily
                WHERE close IS NOT NULL AND close > 0
                """
            )
            counts["prices"] = int(db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_prices_daily").fetchone()[0] - c_before)

            # 2. etf_nav -> raw_sector_etf_nav_daily
            c_before = db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_nav_daily").fetchone()[0]
            db.conn.execute(
                f"""
                INSERT OR IGNORE INTO raw_sector_etf_nav_daily (
                    thscode, trade_date, unit_nav, adj_nav, source, ingested_at
                )
                SELECT thscode, trade_date, unit_nav, adj_nav,
                       '{HITHINK_SOURCE_NAME} (3Y历史回填导入)', CURRENT_TIMESTAMP
                FROM {alias}.etf_nav
                """
            )
            counts["nav"] = int(db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_nav_daily").fetchone()[0] - c_before)

            # 3. etf_holdings_q -> raw_sector_etf_holdings_q
            c_before = db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_holdings_q").fetchone()[0]
            db.conn.execute(
                f"""
                INSERT OR IGNORE INTO raw_sector_etf_holdings_q (
                    etf_code, report_end, effective_date, stock_code, stock_name,
                    hold_ratio, market_value, rank, source, ingested_at
                )
                SELECT etf_code, report_end, effective_date, stock_code, stock_name,
                       hold_ratio, market_value, rank,
                       '{HITHINK_SOURCE_NAME} (3Y历史回填导入)', CURRENT_TIMESTAMP
                FROM {alias}.etf_holdings_q
                """
            )
            counts["holdings"] = int(db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_holdings_q").fetchone()[0] - c_before)

            # 4. etf_shares -> raw_sector_etf_shares_daily
            c_before = db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_shares_daily").fetchone()[0]
            db.conn.execute(
                f"""
                INSERT OR IGNORE INTO raw_sector_etf_shares_daily (
                    thscode, trade_date, raw_shares, implied_split, adj_sh_chg_1d, is_anomaly,
                    source, ingested_at
                )
                SELECT thscode, trade_date, shares, 1.0, NULL, FALSE,
                       '上深交易所公开份额 (3Y历史回填导入)', CURRENT_TIMESTAMP
                FROM {alias}.etf_shares
                WHERE shares IS NOT NULL AND shares > 0
                """
            )
            counts["shares"] = int(db.conn.execute("SELECT COUNT(*) FROM raw_sector_etf_shares_daily").fetchone()[0] - c_before)

            # 5. stock_margin -> raw_stock_margin_daily
            c_before = db.conn.execute("SELECT COUNT(*) FROM raw_stock_margin_daily").fetchone()[0]
            db.conn.execute(
                f"""
                INSERT OR IGNORE INTO raw_stock_margin_daily (
                    thscode, trade_date, rzye, rzmre, rzche, source, ingested_at
                )
                SELECT thscode, trade_date, rzye, rzmre, rzche,
                       '上深交易所两融明细 (3Y历史回填导入)', CURRENT_TIMESTAMP
                FROM {alias}.stock_margin
                """
            )
            counts["margin"] = int(db.conn.execute("SELECT COUNT(*) FROM raw_stock_margin_daily").fetchone()[0] - c_before)

            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise
    finally:
        db.conn.execute(f"DETACH {alias}")

    refresh_sector_shares_cleaning(db, cfg)
    return counts


# ----------------------------------------------------------------------
# 三阶段调度便捷编排入口（16:30 / 21:30 / 08:50 / 双周 / 历史回填）
# ----------------------------------------------------------------------


def sync_sector_t0(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    days: int = 15,
    force_refresh: bool = False,
) -> list[SectorSyncReport]:
    """Stage 1（16:30 盘后）：同步 18 只行业 ETF 最新前复权日线。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    return [
        sync_sector_etf_prices(db, rest_adapter, cfg, days=days, force_refresh=force_refresh),
    ]


def sync_sector_evening(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    lookback_days: int = 5,
    force_refresh: bool = False,
) -> list[SectorSyncReport]:
    """Stage 2（21:30 晚间清算）：补刷 ETF 行情、净值快照、上深交所官方份额与港股收盘。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    return [
        sync_sector_etf_prices(db, rest_adapter, cfg, days=max(lookback_days + 5, 10), force_refresh=force_refresh),
        sync_sector_etf_nav(db, cfg, mode="snapshot"),
        sync_sector_etf_shares(db, cfg, lookback_days=lookback_days, force_refresh=force_refresh),
        _sync_hk_indices_light(db),
    ]


def sync_sector_preopen(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    lookback_days: int = 5,
    force_refresh: bool = False,
) -> list[SectorSyncReport]:
    """Stage 3（08:50 盘前终审）：补全晚间未出齐的份额/净值，并同步重仓股两融明细。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    return [
        sync_sector_etf_nav(db, cfg, mode="snapshot"),
        sync_sector_etf_shares(db, cfg, lookback_days=lookback_days, force_refresh=force_refresh),
        sync_stock_margin_daily(db, cfg, lookback_days=lookback_days, force_refresh=force_refresh),
    ]


def sync_sector_all(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    days: int = 15,
    lookback_days: int = 5,
    force_refresh: bool = False,
) -> list[SectorSyncReport]:
    """一键全量同步行业 ETF 雷达全部上游数据（行情+净值+份额+重仓两融+近2季重仓+港股），无重复请求。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    return [
        sync_sector_etf_prices(db, rest_adapter, cfg, days=days, force_refresh=force_refresh),
        sync_sector_etf_nav(db, cfg, mode="snapshot"),
        sync_sector_etf_shares(db, cfg, lookback_days=lookback_days, force_refresh=force_refresh),
        sync_stock_margin_daily(db, cfg, lookback_days=lookback_days, force_refresh=force_refresh),
        sync_sector_etf_holdings(db, cfg),
        _sync_hk_indices_light(db),
    ]


def sync_sector_backfill(
    db: BruceDB,
    rest_adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    start_date: date = date(2024, 1, 1),
    end_date: date | None = None,
    scratch_db_path: Path | str | None = None,
    max_workers: int = 8,
) -> list[SectorSyncReport]:
    """一次性全量/增量回填行业 ETF 雷达历史底座（支持先从回测库复用，仅补新加 ETF 与最新缺口）。"""
    cfg = config or load_config()
    seed_sector_etf_pool(db, cfg)
    tz = ZoneInfo(cfg.timezone)
    eff_end = end_date or datetime.now(tz).date()
    warmup_start = start_date - timedelta(days=120)
    reports: list[SectorSyncReport] = []

    if scratch_db_path is not None and Path(scratch_db_path).expanduser().exists():
        t0 = time.perf_counter()
        imp = import_from_backtest_duckdb(db, scratch_db_path, cfg)
        reports.append(
            SectorSyncReport(
                job_name="import_from_backtest_duckdb",
                ok=True,
                rows_written=sum(imp.values()),
                as_of_date=eff_end,
                elapsed_seconds=round(time.perf_counter() - t0, 2),
                detail=", ".join(f"{k}=+{v}" for k, v in imp.items()),
            )
        )

    active_codes = get_active_sector_etf_codes(db, cfg)

    # 1. 补齐全部 18 只 ETF 行情（18只仅 2 次批量 REST）
    reports.append(
        sync_sector_etf_prices(
            db, rest_adapter, cfg, start_date=warmup_start, end_date=eff_end, target_codes=active_codes
        )
    )

    # 2. 对缺少历史净值的 ETF 拉取 fyear 历史净值，再对全池拉取最新快照
    nav_counts = dict(
        db.conn.execute(
            "SELECT thscode, COUNT(*) FROM raw_sector_etf_nav_daily WHERE trade_date >= ? GROUP BY thscode",
            [start_date],
        ).fetchall()
    )
    need_hist_nav = [c for c in active_codes if nav_counts.get(c, 0) < 200]
    if need_hist_nav:
        reports.append(
            sync_sector_etf_nav(db, cfg, mode="fyear", target_codes=need_hist_nav, since_date=warmup_start)
        )
    reports.append(sync_sector_etf_nav(db, cfg, mode="snapshot", target_codes=active_codes))

    # 3. 补齐缺少历史季报重仓股的 ETF
    all_quarters = _quarter_ends_between(start_date, eff_end)
    hold_q_counts = dict(
        db.conn.execute(
            "SELECT etf_code, COUNT(DISTINCT report_end) FROM raw_sector_etf_holdings_q GROUP BY etf_code"
        ).fetchall()
    )
    need_hist_hold = [c for c in active_codes if hold_q_counts.get(c, 0) < max(1, len(all_quarters) - 1)]
    if need_hist_hold:
        reports.append(
            sync_sector_etf_holdings(db, cfg, quarters=all_quarters, target_codes=need_hist_hold)
        )
    else:
        reports.append(sync_sector_etf_holdings(db, cfg, quarters=all_quarters[-2:], target_codes=active_codes))

    # 4. 补齐缺失份额（已完整入库的日期自动跳过；新加入的 ETF 与最新缺口日期自动补齐）
    reports.append(
        sync_sector_etf_shares(
            db, cfg, start_date=start_date, end_date=eff_end, target_codes=active_codes, max_workers=max_workers
        )
    )

    # 5. 补齐重仓股两融明细：对已有 3 年历史的股票跳过旧日，仅对新增重仓股补 3 年 + 全池补近 5 日
    all_stocks = [
        str(r[0])
        for r in db.conn.execute(
            """
            SELECT DISTINCT stock_code
            FROM raw_sector_etf_holdings_q
            WHERE etf_code IN (SELECT thscode FROM ref_sector_etf_pool WHERE is_active = TRUE)
            ORDER BY stock_code
            """
        ).fetchall()
    ]
    margin_counts = dict(
        db.conn.execute(
            "SELECT thscode, COUNT(*) FROM raw_stock_margin_daily WHERE trade_date >= ? GROUP BY thscode",
            [start_date],
        ).fetchall()
    )
    new_stocks = [s for s in all_stocks if margin_counts.get(s, 0) < 30]
    if new_stocks:
        reports.append(
            sync_stock_margin_daily(
                db,
                cfg,
                start_date=start_date,
                end_date=eff_end,
                stock_codes=new_stocks,
                max_workers=max_workers,
            )
        )
    reports.append(
        sync_stock_margin_daily(
            db,
            cfg,
            lookback_days=5,
            end_date=eff_end,
            stock_codes=all_stocks,
            max_workers=max_workers,
        )
    )

    # 6. 补刷港股收盘，确保 L2 港股结构趋势与宏观门控齐备
    reports.append(_sync_hk_indices_light(db))
    return reports
