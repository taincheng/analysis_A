"""L3 波动层指标五：300 / 500 期权 PCR 引擎（品种严格隔离 + Volume/OI 严格隔离）。

架构红线与实盘避坑：
1. 品种严格隔离：300 体系（`IO` 中金所沪深 300 股指期权、`510300O` 上交所 300ETF 期权）
   与 500 体系（`510500O` 上交所 500ETF 期权）严禁混算；
2. 交易所联合校验：同花顺目录中大商所铁矿石期权也叫 `IO`（`DCE`），豆粕也叫 `MO`（`DCE`），
   必须联合校验 `(variety_code, exchange_code)`，彻底杜绝商品期权污染股指期权 PCR；
3. 口径严格隔离：Volume PCR（成交量）与 OI PCR（持仓量）分列计算、分线展示，严禁混用；
4. 除零与缺失诚实：`call_volume <= 0` -> `volume_pcr = NULL`；`call_oi <= 0` -> `oi_pcr = NULL`；
5. Call/Put 先规则解析（`-C-`/`-P-`、ETF `C`/`P` 代码、`购`/`沽`），仅未知合约兜底调用 detail API 并持久化缓存。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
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


@dataclass(frozen=True)
class EquityOptionSpec:
    variety_code: str
    exchange_code: str
    thscode_suffix: str
    underlying_group: str
    display_name: str


# 仅收录权益指数 / 宽基 ETF 期权白名单（联合 exchange_code 彻底隔离 DCE 铁矿石 IO / 豆粕 MO）
EQUITY_OPTION_SPECS: dict[str, EquityOptionSpec] = {
    "IO": EquityOptionSpec("IO", "CFFEX", ".CFE", "hs300_idx", "沪深300股指期权 (IO)"),
    "510300O": EquityOptionSpec("510300O", "SSE", ".SH", "hs300_etf", "上交所300ETF期权 (510300O)"),
    "159919O": EquityOptionSpec("159919O", "SZSE", ".SZ", "hs300_etf", "深交所300ETF期权 (159919O)"),
    "510500O": EquityOptionSpec("510500O", "SSE", ".SH", "csi500_etf", "上交所500ETF期权 (510500O)"),
    "159922O": EquityOptionSpec("159922O", "SZSE", ".SZ", "csi500_etf", "深交所500ETF期权 (159922O)"),
    "HO": EquityOptionSpec("HO", "CFFEX", ".CFE", "sse50_idx", "上证50股指期权 (HO)"),
    "MO": EquityOptionSpec("MO", "CFFEX", ".CFE", "csi1000_idx", "中证1000股指期权 (MO)"),
    "510050O": EquityOptionSpec("510050O", "SSE", ".SH", "sse50_etf", "上交所50ETF期权 (510050O)"),
}

# 中金所股指期权：IO2612-C-4000 / IO2612-P-3850.CFE
_CFFEX_RE = re.compile(r"^[A-Z]+\d{4}-([CP])-(\d+(?:\.\d+)?)(?:\.[A-Z]+)?$", re.IGNORECASE)
# 上深交所 ETF 期权代码：510300C2612M04400 / 510500P2612A07500 / 159919C2612M004600
_ETF_TICKER_RE = re.compile(r"^\d{6}([CP])\d{4}[A-Z](\d+)$", re.IGNORECASE)
# 中文名称中的行权价尾数：300ETF购12月4400 / 500ETF沽12月7367A
_CN_STRIKE_RE = re.compile(r"[购沽]\d{1,2}月(\d+(?:\.\d+)?)[A-Z]?$")


@dataclass(frozen=True)
class OptionsSyncSummary:
    varieties: tuple[str, ...]
    contracts_upserted: int
    detail_api_fallbacks: int
    active_contracts_targeted: int
    active_contracts_fetched: int
    daily_rows_upserted: int
    failed_contracts: tuple[str, ...]
    as_of_date: date | None


@dataclass(frozen=True)
class OptionsPcrCalcSummary:
    rows_written: int
    varieties: tuple[str, ...]
    min_date: date | None
    max_date: date | None
    low_coverage_rows: int


def is_matching_equity_option(row: dict, target_varieties: set[str]) -> EquityOptionSpec | None:
    """严格联合校验 variety_code + exchange_code + thscode 后缀，防止商品期权混入。"""
    vc = str(row.get("variety_code") or "").strip().upper()
    if vc not in target_varieties:
        return None
    spec = EQUITY_OPTION_SPECS.get(vc)
    if spec is None:
        return None
    exch = str(row.get("exchange_code") or "").strip().upper()
    code = str(row.get("thscode") or "").strip().upper()
    if exch and exch != spec.exchange_code:
        return None
    if code and not code.endswith(spec.thscode_suffix):
        return None
    return spec


def parse_option_metadata(
    thscode: str | None,
    ticker: str | None,
    name: str | None,
) -> tuple[str | None, float | None, str | None]:
    """纯规则解析期权方向 (`call` / `put`) 与行权价。

    返回 `(option_type, strike_price, parsed_by)`；若规则冲突或无法识别则返回 `(None, None, None)`，
    交由 detail API 兜底解析。
    """
    code_s = str(thscode or "").strip().upper()
    ticker_s = str(ticker or "").strip().upper()
    name_s = str(name or "").strip()

    type_from_code: str | None = None
    strike: float | None = None

    # 1. CFFEX 格式 (-C- / -P-)
    m_cffex = _CFFEX_RE.match(ticker_s) or _CFFEX_RE.match(code_s)
    if m_cffex:
        type_from_code = "call" if m_cffex.group(1).upper() == "C" else "put"
        strike = float(m_cffex.group(2))
    else:
        # 2. 上深交所 ETF 期权 ticker 格式 (510300C2612M04400)
        m_etf = _ETF_TICKER_RE.match(ticker_s)
        if m_etf:
            type_from_code = "call" if m_etf.group(1).upper() == "C" else "put"
            raw_digits = m_etf.group(2)
            # 上交所 5 位或深交所 6 位编码，单位为千分之一元（如 04400 -> 4.400）
            strike = int(raw_digits) / 1000.0

    # 3. 中文名称校验（购 / 沽）
    has_call_cn = "购" in name_s
    has_put_cn = "沽" in name_s
    type_from_name: str | None = None
    if has_call_cn and not has_put_cn:
        type_from_name = "call"
    elif has_put_cn and not has_call_cn:
        type_from_name = "put"

    # 若代码与名称均命中但冲突，保守退回 None 交给 detail API 裁决
    if type_from_code and type_from_name and type_from_code != type_from_name:
        return None, None, None

    option_type = type_from_code or type_from_name
    if option_type is None:
        return None, None, None

    # 调整合约（A 结尾）的名称行权价更贴近除权后行权价，若存在则覆盖
    m_cn_strike = _CN_STRIKE_RE.search(name_s)
    if m_cn_strike and m_cffex is None:
        try:
            cn_val = float(m_cn_strike.group(1))
            strike = cn_val / 1000.0 if cn_val >= 100 else cn_val
        except ValueError:
            pass

    return option_type, strike, "rule"


def compute_safe_pcr(put_val: float | None, call_val: float | None) -> float | None:
    """安全计算 PCR = Put / Call；分母 <= 0 或缺失时严格返回 None（Fail-Closed）。"""
    if put_val is None or call_val is None or call_val <= 0:
        return None
    return float(put_val) / float(call_val)


def sync_options_pcr_data(
    db: BruceDB,
    adapter: HithinkRestAdapter,
    config: AppConfig | None = None,
    *,
    days: int = 30,
    varieties: tuple[str, ...] | None = None,
    force_refresh: bool = False,
    max_workers: int = 4,
) -> OptionsSyncSummary:
    """同步目标品种（默认 IO / 510300O / 510500O）的期权目录与近 N 日量仓日线。"""
    cfg = config or load_config()
    target_tuple = tuple(v.strip().upper() for v in (varieties or cfg.options.target_varieties))
    target_set = set(target_tuple)
    unknown = [v for v in target_tuple if v not in EQUITY_OPTION_SPECS]
    if unknown:
        raise ValueError(f"不支持的期权品种: {unknown}，支持列表: {sorted(EQUITY_OPTION_SPECS)}")

    today_sh = datetime.now(ZoneInfo(cfg.timezone)).date()
    start_dt = today_sh - timedelta(days=max(days, 7))
    run_id = db.start_etl_run("sync_options_pcr", HITHINK_SOURCE_NAME)

    contracts_upserted = 0
    detail_fallbacks = 0
    daily_rows_upserted = 0
    failed_contracts: list[str] = []
    max_as_of: date | None = None

    try:
        # 1. 拉取全量期权目录并在本地严格按 (variety_code, exchange_code) 过滤
        cat_res = adapter.list_options_contracts(force_refresh=force_refresh)

        # 读取已有已解析元数据，避免重复调用 detail API
        existing_meta: dict[str, tuple[str | None, float | None, str | None]] = {
            r[0]: (r[1], r[2], r[3])
            for r in db.conn.execute(
                "SELECT thscode, option_type, strike_price, parsed_by FROM dim_options_contract"
            ).fetchall()
        }

        matched_rows: list[tuple[dict, EquityOptionSpec]] = []
        for row in cat_res.rows:
            spec = is_matching_equity_option(row, target_set)
            if spec is not None:
                matched_rows.append((row, spec))

        db.conn.execute("BEGIN TRANSACTION")
        for row, spec in matched_rows:
            code = str(row.get("thscode") or "").strip().upper()
            if not code:
                continue
            ticker = row.get("ticker")
            name = row.get("name")
            opt_type, strike, parsed_by = parse_option_metadata(code, ticker, name)

            if opt_type is None and code in existing_meta and existing_meta[code][0] is not None:
                opt_type, strike, parsed_by = existing_meta[code]
            elif opt_type is None:
                # 仅对极少数无法规则解析的合约调用 detail API 兜底并缓存
                try:
                    det_res = adapter.get_options_contract_detail(code, force_refresh=force_refresh)
                    if det_res.rows:
                        det = det_res.rows[0]
                        raw_ot = str(det.get("option_type") or "").strip().lower()
                        if raw_ot in ("call", "put"):
                            opt_type = raw_ot
                            parsed_by = "detail_api"
                        if det.get("strike_price") is not None:
                            strike = float(det["strike_price"])
                    detail_fallbacks += 1
                except HithinkApiError:
                    pass

            db.conn.execute(
                """
                INSERT OR REPLACE INTO dim_options_contract (
                    thscode, ticker, name, exchange_code, variety_code, underlying_group,
                    option_type, strike_price, list_date, end_date, last_trade_date,
                    last_delivery_date, parsed_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                [
                    code,
                    ticker,
                    name,
                    spec.exchange_code,
                    spec.variety_code,
                    spec.underlying_group,
                    opt_type,
                    strike,
                    parse_iso_date(row.get("list_date")),
                    parse_iso_date(row.get("end_date")),
                    parse_iso_date(row.get("last_trade_date")),
                    parse_iso_date(row.get("last_delivery_date")),
                    parsed_by,
                ],
            )
            contracts_upserted += 1
        db.conn.execute("COMMIT")

        # 2. 选取窗口内活跃的目标合约（已确认 call/put 且在 [start_dt, today_sh] 内未过期）
        placeholders = ",".join("?" for _ in target_tuple)
        active_contracts = [
            r[0]
            for r in db.conn.execute(
                f"""
                SELECT thscode
                FROM dim_options_contract
                WHERE variety_code IN ({placeholders})
                  AND underlying_group IN ('hs300_idx', 'hs300_etf', 'csi500_etf', 'sse50_idx', 'sse50_etf', 'csi1000_idx')
                  AND option_type IN ('call', 'put')
                  AND (last_trade_date IS NULL OR last_trade_date >= ?)
                  AND (list_date IS NULL OR list_date <= ?)
                ORDER BY variety_code, thscode
                """,
                [*target_tuple, start_dt, today_sh],
            ).fetchall()
        ]

        # 3. 并发拉取日线（不传 start/end，单次返回近 100 根日 K，缓存键稳定），主线程分批事务写库
        def _fetch_one(code: str) -> tuple[str, list[dict] | None, str | None]:
            try:
                res = adapter.get_options_daily(code, force_refresh=force_refresh)
                return code, res.rows, None
            except HithinkApiError as exc:
                return code, None, str(exc)

        fetched_count = 0
        pending_inserts: list[tuple] = []

        def _flush_pending() -> None:
            nonlocal daily_rows_upserted
            if not pending_inserts:
                return
            db.conn.execute("BEGIN TRANSACTION")
            db.conn.executemany(
                """
                INSERT OR REPLACE INTO raw_options_daily (
                    thscode, trade_date, close, settle, volume, amount, open_interest, source, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                pending_inserts,
            )
            db.conn.execute("COMMIT")
            daily_rows_upserted += len(pending_inserts)
            pending_inserts.clear()

        workers = max(1, min(int(max_workers), 6))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_fetch_one, code): code for code in active_contracts}
            for fut in as_completed(futures):
                code, rows_list, err = fut.result()
                if err is not None or rows_list is None:
                    failed_contracts.append(code)
                    continue
                fetched_count += 1
                for bar in rows_list:
                    td = ms_to_shanghai_date(bar.get("timestamp"), cfg.timezone)
                    if td is None:
                        continue
                    if max_as_of is None or td > max_as_of:
                        max_as_of = td
                    pending_inserts.append(
                        (
                            code,
                            td,
                            bar.get("close_price"),
                            bar.get("settle_price"),
                            bar.get("volume"),
                            bar.get("turnover"),
                            bar.get("open_interest"),
                            HITHINK_SOURCE_NAME,
                        )
                    )
                if len(pending_inserts) >= 2500:
                    _flush_pending()

        _flush_pending()

        status = "partial" if failed_contracts else "success"
        db.finish_etl_run(
            run_id,
            status=status,
            rows_affected=contracts_upserted + daily_rows_upserted,
            as_of_date=max_as_of,
            error_message=(
                f"{len(failed_contracts)} 只期权合约拉取失败: {', '.join(failed_contracts[:10])}"
                if failed_contracts
                else None
            ),
        )
        return OptionsSyncSummary(
            varieties=target_tuple,
            contracts_upserted=contracts_upserted,
            detail_api_fallbacks=detail_fallbacks,
            active_contracts_targeted=len(active_contracts),
            active_contracts_fetched=fetched_count,
            daily_rows_upserted=daily_rows_upserted,
            failed_contracts=tuple(sorted(failed_contracts)),
            as_of_date=max_as_of,
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        db.finish_etl_run(run_id, status="failed", error_message=f"{type(exc).__name__}: {exc}")
        raise


def compute_l3_options_pcr(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    days: int | None = None,
    varieties: tuple[str, ...] | None = None,
) -> OptionsPcrCalcSummary:
    """按 `(trade_date, variety_code)` 隔离计算并落盘 `calc_l3_options_pcr_daily`。

    严禁将 300 与 500 混算，严禁将 Volume PCR 与 OI PCR 混算。
    """
    cfg = config or load_config()
    target_tuple = tuple(v.strip().upper() for v in (varieties or cfg.options.target_varieties))
    expiry_days = cfg.options.expiry_week_days
    warn_cov = cfg.options.coverage_warn_threshold

    run_id = db.start_etl_run("calc_l3_options_pcr_daily", "local bruce.duckdb (dim_options_contract + raw_options_daily)")
    try:
        placeholders = ",".join("?" for _ in target_tuple)

        # 读取目标权益期权元数据（显式按 variety_code + exchange_code 双重校验）
        allowed_pairs = [
            (EQUITY_OPTION_SPECS[v].variety_code, EQUITY_OPTION_SPECS[v].exchange_code)
            for v in target_tuple
            if v in EQUITY_OPTION_SPECS
        ]
        if not allowed_pairs:
            db.finish_etl_run(run_id, status="success", rows_affected=0)
            return OptionsPcrCalcSummary(0, (), None, None, 0)

        meta_rows = db.conn.execute(
            f"""
            SELECT thscode, variety_code, exchange_code, underlying_group, option_type, list_date, last_trade_date
            FROM dim_options_contract
            WHERE variety_code IN ({placeholders})
              AND option_type IN ('call', 'put')
            """,
            [*target_tuple],
        ).fetchall()

        # 过滤出严格匹配权益白名单的合约
        valid_meta: dict[str, tuple[str, str, str, date | None, date | None]] = {}
        by_variety: dict[str, list[tuple[str, str, str, date | None, date | None]]] = {}
        for code, vc, exch, ugrp, otype, ldt, ltd in meta_rows:
            spec = EQUITY_OPTION_SPECS.get(vc)
            if spec is None:
                continue
            if exch and exch.upper() != spec.exchange_code:
                continue
            if not code.upper().endswith(spec.thscode_suffix):
                continue
            item = (code, vc, ugrp, ldt, ltd)
            valid_meta[code] = item
            by_variety.setdefault(vc, []).append(item)

        if not valid_meta:
            db.finish_etl_run(run_id, status="success", rows_affected=0)
            return OptionsPcrCalcSummary(0, (), None, None, 0)

        # 查询已有日线中哪些合约成功同步过数据，以及逐日聚合的 Call/Put 量仓
        date_filter_sql = ""
        params: list = [*target_tuple]
        if days is not None and days > 0:
            max_td = db.conn.execute("SELECT MAX(trade_date) FROM raw_options_daily").fetchone()[0]
            if max_td is not None:
                cutoff_dt = max_td - timedelta(days=days)
                date_filter_sql = " AND r.trade_date >= ?"
                params.append(cutoff_dt)

        # 统计已拉取到日线的合约集合（用于衡量 API 同步覆盖率，排除零成交日造成误报）
        synced_codes = {
            r[0]
            for r in db.conn.execute("SELECT DISTINCT thscode FROM raw_options_daily").fetchall()
            if r[0] in valid_meta
        }

        daily_agg = db.conn.execute(
            f"""
            SELECT
                r.trade_date,
                c.variety_code,
                c.underlying_group,
                c.exchange_code,
                SUM(CASE WHEN c.option_type = 'call' THEN COALESCE(r.volume, 0.0) ELSE 0.0 END) AS call_volume,
                SUM(CASE WHEN c.option_type = 'put'  THEN COALESCE(r.volume, 0.0) ELSE 0.0 END) AS put_volume,
                SUM(CASE WHEN c.option_type = 'call' THEN COALESCE(r.open_interest, 0.0) ELSE 0.0 END) AS call_oi,
                SUM(CASE WHEN c.option_type = 'put'  THEN COALESCE(r.open_interest, 0.0) ELSE 0.0 END) AS put_oi,
                COUNT(DISTINCT r.thscode)::INTEGER AS bars_on_date
            FROM raw_options_daily r
            INNER JOIN dim_options_contract c ON r.thscode = c.thscode
            WHERE c.variety_code IN ({placeholders})
              AND c.option_type IN ('call', 'put')
              {date_filter_sql}
            GROUP BY r.trade_date, c.variety_code, c.underlying_group, c.exchange_code
            ORDER BY c.variety_code ASC, r.trade_date ASC
            """,
            params,
        ).fetchall()

        # 按 variety_code 分组并计算 coverage_ratio、PCR、5日均线与交割周标记
        records_by_variety: dict[str, list[dict]] = {}
        for td, vc, ugrp, exch, c_vol, p_vol, c_oi, p_oi, bars_n in daily_agg:
            spec = EQUITY_OPTION_SPECS.get(vc)
            if spec is None or (exch and exch.upper() != spec.exchange_code):
                continue

            # 当日处于存续期内的活跃合约（list_date <= td <= last_trade_date）
            active_on_day = [
                c_item
                for c_item in by_variety.get(vc, [])
                if (c_item[3] is None or c_item[3] <= td) and (c_item[4] is None or c_item[4] >= td)
            ]
            active_total = len(active_on_day)
            if active_total == 0:
                continue
            active_fetched = sum(1 for c_item in active_on_day if c_item[0] in synced_codes)
            cov_ratio = float(active_fetched) / float(active_total)

            # 距当月最近到期日的自然日数 <= expiry_days 判定为交割周
            expiries = [c_item[4] for c_item in active_on_day if c_item[4] is not None and c_item[4] >= td]
            nearest_expiry = min(expiries) if expiries else None
            expiry_week = (
                nearest_expiry is not None and (nearest_expiry - td).days <= expiry_days
            )

            vol_pcr = compute_safe_pcr(p_vol, c_vol)
            oi_pcr = compute_safe_pcr(p_oi, c_oi)

            records_by_variety.setdefault(vc, []).append(
                {
                    "trade_date": td,
                    "variety_code": vc,
                    "underlying_group": ugrp,
                    "active_contracts_total": active_total,
                    "active_contracts_fetched": active_fetched,
                    "coverage_ratio": cov_ratio,
                    "call_volume": float(c_vol) if c_vol is not None else None,
                    "put_volume": float(p_vol) if p_vol is not None else None,
                    "volume_pcr": vol_pcr,
                    "call_oi": float(c_oi) if c_oi is not None else None,
                    "put_oi": float(p_oi) if p_oi is not None else None,
                    "oi_pcr": oi_pcr,
                    "is_expiry_week": expiry_week,
                }
            )

        # 按各品种独立计算 5 日滚动均线（严禁跨品种滑动）
        insert_tuples: list[tuple] = []
        low_cov = 0
        all_dates: list[date] = []
        for vc, rows_list in sorted(records_by_variety.items()):
            rows_list.sort(key=lambda x: x["trade_date"])
            for idx, rec in enumerate(rows_list):
                win = rows_list[max(0, idx - 4) : idx + 1]
                vol_vals = [w["volume_pcr"] for w in win if w["volume_pcr"] is not None]
                oi_vals = [w["oi_pcr"] for w in win if w["oi_pcr"] is not None]
                vol_ma5 = sum(vol_vals) / len(vol_vals) if len(vol_vals) == 5 else None
                oi_ma5 = sum(oi_vals) / len(oi_vals) if len(oi_vals) == 5 else None
                if rec["coverage_ratio"] < warn_cov:
                    low_cov += 1
                all_dates.append(rec["trade_date"])
                insert_tuples.append(
                    (
                        rec["trade_date"],
                        rec["variety_code"],
                        rec["underlying_group"],
                        rec["active_contracts_total"],
                        rec["active_contracts_fetched"],
                        rec["coverage_ratio"],
                        rec["call_volume"],
                        rec["put_volume"],
                        rec["volume_pcr"],
                        rec["call_oi"],
                        rec["put_oi"],
                        rec["oi_pcr"],
                        vol_ma5,
                        oi_ma5,
                        rec["is_expiry_week"],
                    )
                )

        db.conn.execute("BEGIN TRANSACTION")
        db.conn.execute(
            f"DELETE FROM calc_l3_options_pcr_daily WHERE variety_code IN ({placeholders})",
            [*target_tuple],
        )
        if insert_tuples:
            db.conn.executemany(
                """
                INSERT INTO calc_l3_options_pcr_daily (
                    trade_date, variety_code, underlying_group,
                    active_contracts_total, active_contracts_fetched, coverage_ratio,
                    call_volume, put_volume, volume_pcr,
                    call_oi, put_oi, oi_pcr,
                    volume_pcr_ma5, oi_pcr_ma5, is_expiry_week
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                insert_tuples,
            )
        db.conn.execute("COMMIT")

        min_dt = min(all_dates) if all_dates else None
        max_dt = max(all_dates) if all_dates else None
        varieties_written = tuple(sorted(records_by_variety.keys()))
        db.finish_etl_run(
            run_id,
            status="success",
            rows_affected=len(insert_tuples),
            as_of_date=max_dt,
        )
        return OptionsPcrCalcSummary(
            rows_written=len(insert_tuples),
            varieties=varieties_written,
            min_date=min_dt,
            max_date=max_dt,
            low_coverage_rows=low_cov,
        )
    except Exception as exc:
        try:
            db.conn.execute("ROLLBACK")
        except Exception:
            pass
        db.finish_etl_run(run_id, status="failed", error_message=f"{type(exc).__name__}: {exc}")
        raise
