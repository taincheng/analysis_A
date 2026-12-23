"""Bruce Observer CLI 入口（Typer + Rich）。"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import duckdb
import typer
from rich.console import Console
from rich.table import Table

from bruce_observer import __version__
from bruce_observer.adapters.base import SeriesProbeReport
from bruce_observer.adapters.hithink_cli import HithinkCliAdapter
from bruce_observer.adapters.hithink_rest import HithinkRestAdapter
from bruce_observer.adapters.macro_public import sync_l1_public_macro
from bruce_observer.adapters.sector_radar_source import (
    SectorSyncReport,
    sync_sector_all,
    sync_sector_backfill,
    sync_sector_etf_holdings,
    sync_sector_evening,
    sync_sector_preopen,
    sync_sector_t0,
)
from bruce_observer.adapters.structure_public import (
    backfill_etf_shares_history,
    sync_csi300_long_history,
    sync_l2_daily_validators,
    sync_l2_public_structure,
)
from bruce_observer.config import load_config
from bruce_observer.db import BruceDB, publish_serving_snapshot
from bruce_observer.engines.backtest import VALID_STRATEGIES, run_multilayer_backtest
from bruce_observer.engines.etf_calibration import run_etf_pool_calibration
from bruce_observer.engines.l1_environment import compute_l1_environment, load_policy_anchors_from_db, lookup_policy_anchor
from bruce_observer.engines.l2_checkup import (
    AuditRecord,
    CheckupSnapshot,
    InvalidationTransition,
    build_checkup_snapshot_from_db,
    check_and_update_active_audits,
    list_audit_records,
    run_l2_checkup,
)
from bruce_observer.engines.l2_futures_basis import compute_l2_if_basis, sync_futures_if_data
from bruce_observer.engines.l2_structure import compute_l2_structure_all
from bruce_observer.engines.l3_microstructure import compute_l3_market_microstructure
from bruce_observer.engines.l3_options_pcr import compute_l3_options_pcr, sync_options_pcr_data
from bruce_observer.engines.research import run_l89_empirical_validation
from bruce_observer.engines.sector_radar import compute_sector_radar, resolve_target_trade_date
from bruce_observer.ops.scheduler import (
    LAUNCHD_LABELS,
    RUNNABLE_TIERS,
    VALID_TIERS,
    collect_system_health,
    export_launchd_plists,
    run_tiered_pipeline,
)

app = typer.Typer(
    name="bruce",
    help="Bruce Observer — 三层资金追踪、市场状态体检与实证研究系统（状态描述 ≠ 择时指令）",
    no_args_is_help=True,
)
audit_app = typer.Typer(
    name="audit",
    help="L2 四句话标准审计记录查询与自动失效状态检查",
    no_args_is_help=True,
)
schedule_app = typer.Typer(
    name="schedule",
    help="生成与管理三层分级定时调度配置（macOS launchd，非侵入默认不改宿主目录）",
    no_args_is_help=True,
)
app.add_typer(audit_app, name="audit")
app.add_typer(schedule_app, name="schedule")
console = Console()


@app.callback()
def main() -> None:
    """Bruce Observer 命令行工具（状态描述 ≠ 择时指令）。"""


def _check_market_duckdb_readonly(market_db_path: Path) -> tuple[bool, str]:
    """通过 DuckDB 只读模式验证上游 10 年全市场 A 股库连通性。"""
    if not market_db_path.exists():
        return False, f"文件不存在: {market_db_path}"
    conn = None
    try:
        conn = duckdb.connect(":memory:")
        escaped = str(market_db_path).replace("'", "''")
        conn.execute(f"ATTACH '{escaped}' AS fuyao_raw (READ_ONLY)")
        sym_count = conn.execute("SELECT COUNT(*) FROM fuyao_raw.v_symbol").fetchone()[0]
        row_count, min_dt, max_dt = conn.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM fuyao_raw.v_daily"
        ).fetchone()
        return (
            True,
            f"READ_ONLY 连通 | {sym_count:,} 只标的 | {row_count:,} 行 | {min_dt} ~ {max_dt}",
        )
    except Exception as exc:
        return False, f"只读挂载失败: {type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()


def _check_bruce_duckdb_status(bruce_db_path: Path) -> tuple[bool, str]:
    """检查独立业务库路径及迁移状态。"""
    parent = bruce_db_path.parent
    if not bruce_db_path.exists():
        writable = parent.exists() or parent.parent.exists()
        return (
            writable,
            f"尚未初始化（将建于 {bruce_db_path}）",
        )
    conn = None
    try:
        conn = duckdb.connect(str(bruce_db_path), read_only=True)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        if "_schema_migrations" in tables:
            versions = [
                row[0]
                for row in conn.execute(
                    "SELECT version FROM _schema_migrations ORDER BY version"
                ).fetchall()
            ]
            return True, f"已就绪 | 已执行迁移: {', '.join(versions) or '无'}"
        return True, f"库文件存在（{len(tables)} 张表，尚未记录迁移版本）"
    except Exception as exc:
        return False, f"检查失败: {type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()


@app.command("doctor")
def doctor() -> None:
    """运行环境、上游只读库、独立库与凭据安全自检（严禁输出任何密钥片段）。"""
    cfg = load_config()
    table = Table(
        title=f"Bruce Observer v{__version__} 系统自检 (bruce doctor)",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("检查项", style="bold")
    table.add_column("状态", justify="center")
    table.add_column("详情")

    all_ok = True

    def add_row(name: str, ok: bool, detail: str) -> None:
        nonlocal all_ok
        if not ok:
            all_ok = False
        badge = "[bold green]PASS[/bold green]" if ok else "[bold red]FAIL[/bold red]"
        table.add_row(name, badge, detail)

    # 1. Python >= 3.11
    py_ok = sys.version_info >= (3, 11)
    add_row(
        "Python 解释器",
        py_ok,
        f"{sys.version.split()[0]} ({sys.executable})",
    )

    # 2. Node 24 & hithink-finance CLI
    cli_adapter = HithinkCliAdapter(cfg)
    ver_res = cli_adapter.get_version()
    cli_ok = ver_res.ok and bool(ver_res.stdout)
    cli_detail = (
        f"hithink-finance v{ver_res.stdout} ({cli_adapter.cli_path})"
        if cli_ok
        else f"执行失败 (code={ver_res.returncode}): {ver_res.stderr}"
    )
    add_row("Node 24 CLI", cli_ok, cli_detail)

    # 3. 上游 market.duckdb 只读连通
    mdb_ok, mdb_detail = _check_market_duckdb_readonly(cfg.market_duckdb_path)
    add_row("上游 market.duckdb", mdb_ok, mdb_detail)

    # 4. 独立业务库 bruce.duckdb
    bdb_ok, bdb_detail = _check_bruce_duckdb_status(cfg.bruce_duckdb_path)
    add_row("独立 bruce.duckdb", bdb_ok, bdb_detail)

    # 5. credentials.env 权限与存在性（绝不输出任何 Key 片段）
    cred = cfg.check_credentials_file()
    cred_ok = cred.exists and cred.is_secure_mode and cred.key_present
    if cred_ok:
        cred_detail = f"权限 {cred.mode_octal} | API Key 已配置（已脱敏） | {cred.path}"
    else:
        cred_detail = f"{cred.error or '检查未通过'} | 权限 {cred.mode_octal or 'N/A'} | {cred.path}"
    add_row("凭据安全 (0600)", cred_ok, cred_detail)

    console.print(table)
    console.print(
        "[dim]免责声明：本系统仅提供市场状态描述与统计检验，状态描述 ≠ 择时指令，不构成投资建议。[/dim]"
    )

    if not all_ok:
        raise typer.Exit(code=1)


def _render_probe_reports_table(reports: list[SeriesProbeReport], title: str) -> None:
    tbl = Table(title=title, show_header=True, header_style="bold cyan")
    tbl.add_column("层级", justify="center")
    tbl.add_column("序列 / 数据集", style="bold")
    tbl.add_column("状态", justify="center")
    tbl.add_column("抓取/落盘", justify="right")
    tbl.add_column("数据区间")
    tbl.add_column("耗时", justify="right")
    tbl.add_column("数据源 / 错误说明")

    for r in reports:
        badge = "[bold green]PASS[/bold green]" if r.ok else "[bold red]FAIL[/bold red]"
        dt_span = f"{r.min_date} ~ {r.max_date}" if r.min_date and r.max_date else "N/A"
        info = r.source if r.ok else f"[red]{r.error or '采集失败'}[/red]"
        tbl.add_row(
            r.layer.upper(),
            r.series_id,
            badge,
            f"{r.rows_fetched:,} / {r.rows_written:,}",
            dt_span,
            f"{r.elapsed_seconds:.2f}s",
            info,
        )
    console.print(tbl)


@app.command("probe")
def probe(
    layer: str = typer.Option(
        "all",
        "--layer",
        "-l",
        help="探测层级：l1 | l2 | all",
    ),
    write_db: bool = typer.Option(
        True,
        "--write-db/--no-write",
        help="是否将探针拉取结果落盘至 bruce.duckdb 并记录 etl_runs",
    ),
) -> None:
    """运行 Phase 2 公开免费数据源 Fail-Closed 连通性探针（单条失败不阻断其余序列）。"""
    layer_norm = layer.strip().lower()
    if layer_norm not in ("l1", "l2", "all"):
        console.print(f"[bold red]不支持的层级: {layer}[/bold red]，可选：l1 / l2 / all")
        raise typer.Exit(code=2)

    cfg = load_config()
    reports: list[SeriesProbeReport] = []
    with BruceDB(cfg) as db:
        if layer_norm in ("l1", "all"):
            reports.extend(sync_l1_public_macro(db, cfg, write_db=write_db))
        if layer_norm in ("l2", "all"):
            reports.extend(sync_l2_public_structure(db, cfg, write_db=write_db))

    _render_probe_reports_table(reports, f"Phase 2 公开数据源探针报告（write_db={write_db}）")
    ok_cnt = sum(1 for r in reports if r.ok)
    fail_cnt = len(reports) - ok_cnt
    console.print(
        f"[bold]汇总[/bold]：共 {len(reports)} 条序列 | [green]PASS {ok_cnt}[/green] | "
        f"[yellow]FAIL(Fail-Closed 保留 NULL) {fail_cnt}[/yellow]"
    )
    if ok_cnt == 0:
        raise typer.Exit(code=1)


@app.command("sync")
def sync(
    scope: str = typer.Option(
        ...,
        "--scope",
        "-s",
        help="同步范围（支持逗号分隔）：l3 | futures | options | l1 | l2 | l2_daily | sector_t0 | sector_evening | sector_preopen | sector_holdings | sector_backfill | all",
    ),
    days: int = typer.Option(
        120,
        "--days",
        "-d",
        help="期货/期权/行业ETF回溯自然日天数",
    ),
    etf_days: int = typer.Option(
        20,
        "--etf-days",
        help="L2 同步时上交所宽基 ETF 公开份额回补交易日数（已入库日期自动增量跳过）",
    ),
    force_refresh: bool = typer.Option(
        False,
        "--force-refresh",
        help="忽略本地 API 缓存强制重新请求",
    ),
    scratch_db: str | None = typer.Option(
        None,
        "--scratch-db",
        help="仅 sector_backfill 可用：导入已有三年回测 DuckDB 减少重复抓取",
    ),
) -> None:
    """分层同步数据：l3 调同花顺 CLI；futures/options 走 HithinkRestAdapter；l1/l2/sector_* 走独立数据源。"""
    scopes = [part.strip().lower() for part in scope.split(",") if part.strip()]
    valid_scopes = {
        "l3",
        "futures",
        "options",
        "l1",
        "l2",
        "l2_daily",
        "sector_t0",
        "sector_evening",
        "sector_preopen",
        "sector_holdings",
        "sector_all",
        "sector_backfill",
        "all",
    }
    invalid = [s for s in scopes if s not in valid_scopes]
    if not scopes or invalid:
        console.print(
            f"[bold red]不支持的 scope: {', '.join(invalid)}[/bold red]，可选：{' / '.join(sorted(valid_scopes))}"
        )
        raise typer.Exit(code=2)

    if "all" in scopes:
        scopes = ["l3", "futures", "options", "l1", "l2"]

    cfg = load_config()
    if "l3" in scopes:
        console.print("[cyan]正在调用 hithink-finance data sync 更新上游本地 10Y A 股库...[/cyan]")
        res = HithinkCliAdapter(cfg).data_sync()
        if res.ok:
            console.print(f"[bold green]L3 上游库同步完成[/bold green]\n{res.stdout}")
        else:
            console.print(f"[bold red]L3 上游库同步失败 (code={res.returncode})[/bold red]\n{res.stderr}")
            raise typer.Exit(code=1)

    if "futures" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            fsum = sync_futures_if_data(db, adapter, cfg, days=days, force_refresh=force_refresh)
        console.print(
            f"[bold green]IF 期货与 000300.SH 同步完成[/bold green] | "
            f"目录 {fsum.contracts_upserted:,} 条 | IF 合约 {fsum.if_contracts_synced} 只 | "
            f"指数日线 {fsum.index_rows_upserted:,} 行 | 期货日线 {fsum.futures_daily_rows_upserted:,} 行 | "
            f"基差快照 {fsum.basis_rows_upserted:,} 行 | 最新日期 {fsum.as_of_date}"
        )
        if fsum.failed_contracts:
            console.print(f"[yellow]以下合约拉取失败（已按 Fail-Closed 跳过）: {', '.join(fsum.failed_contracts)}[/yellow]")

    if "options" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            osum = sync_options_pcr_data(db, adapter, cfg, days=days, force_refresh=force_refresh)
        cov_pct = (
            (osum.active_contracts_fetched / osum.active_contracts_targeted * 100.0)
            if osum.active_contracts_targeted > 0
            else 0.0
        )
        console.print(
            f"[bold green]300/500 期权量仓同步完成[/bold green] | "
            f"品种: {', '.join(osum.varieties)} | 合约目录 {osum.contracts_upserted:,} 条 "
            f"（detail 兜底 {osum.detail_api_fallbacks} 次） | "
            f"活跃合约拉取 {osum.active_contracts_fetched}/{osum.active_contracts_targeted} ({cov_pct:.1f}%) | "
            f"日线 {osum.daily_rows_upserted:,} 行 | 最新日期 {osum.as_of_date}"
        )
        if osum.failed_contracts:
            console.print(
                f"[yellow]以下 {len(osum.failed_contracts)} 只期权合约拉取失败（已按 Fail-Closed 跳过）: "
                f"{', '.join(osum.failed_contracts[:10])}[/yellow]"
            )

    if "l1" in scopes:
        with BruceDB(cfg) as db:
            l1_reports = sync_l1_public_macro(db, cfg, write_db=True)
        _render_probe_reports_table(l1_reports, "L1 环境层公开宏观数据源同步结果")

    if "l2" in scopes:
        with BruceDB(cfg) as db:
            l2_reports = sync_l2_public_structure(
                db,
                cfg,
                write_db=True,
                etf_sse_days=etf_days,
                force_refresh_etf=force_refresh,
            )
        _render_probe_reports_table(l2_reports, "L2 结构层公开数据源同步结果")
    elif "l2_daily" in scopes:
        with BruceDB(cfg) as db:
            l2d_reports = sync_l2_daily_validators(
                db,
                cfg,
                write_db=True,
                etf_sse_days=etf_days,
                force_refresh_etf=force_refresh,
            )
        _render_probe_reports_table(l2d_reports, "L2 日频验证项（宽基 ETF 份额 + 港股指数）同步结果")

    def _print_sector_reports(reps: list[SectorSyncReport], title: str) -> None:
        tbl = Table(title=title, show_header=True, header_style="bold cyan")
        tbl.add_column("任务", style="bold")
        tbl.add_column("状态", justify="center")
        tbl.add_column("写入行数", justify="right")
        tbl.add_column("最新日期")
        tbl.add_column("耗时", justify="right")
        tbl.add_column("说明")
        for rep in reps:
            badge = "[bold green]PASS[/bold green]" if rep.ok else "[bold red]FAIL[/bold red]"
            info = f"{rep.detail}" + (f" [yellow]({rep.error})[/yellow]" if rep.error else "")
            tbl.add_row(
                rep.job_name,
                badge,
                f"{rep.rows_written:,}",
                str(rep.as_of_date or "N/A"),
                f"{rep.elapsed_seconds:.2f}s",
                info,
            )
        console.print(tbl)

    if "sector_t0" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            s_reps = sync_sector_t0(db, adapter, cfg, days=min(days, 30), force_refresh=force_refresh)
        _print_sector_reports(s_reps, "L3.5 行业 ETF 雷达 · 16:30 盘后同步结果")

    if "sector_evening" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            s_reps = sync_sector_evening(db, adapter, cfg, lookback_days=5, force_refresh=force_refresh)
        _print_sector_reports(s_reps, "L3.5 行业 ETF 雷达 · 21:30 晚间清算同步结果")

    if "sector_preopen" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            s_reps = sync_sector_preopen(db, adapter, cfg, lookback_days=5, force_refresh=force_refresh)
        _print_sector_reports(s_reps, "L3.5 行业 ETF 雷达 · 08:50 盘前终审同步结果")

    if "sector_holdings" in scopes:
        with BruceDB(cfg) as db:
            s_rep = sync_sector_etf_holdings(db, cfg)
        _print_sector_reports([s_rep], "L3.5 行业 ETF 雷达 · 季报前十重仓同步结果")

    if "sector_all" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            s_reps = sync_sector_all(db, adapter, cfg, days=min(days, 30), lookback_days=5, force_refresh=force_refresh)
        _print_sector_reports(s_reps, "L3.5 行业 ETF 雷达 · 全量增量同步结果")

    if "sector_backfill" in scopes:
        adapter = HithinkRestAdapter(cfg)
        with BruceDB(cfg) as db:
            s_reps = sync_sector_backfill(
                db,
                adapter,
                cfg,
                start_date=date(2024, 1, 1),
                scratch_db_path=scratch_db,
            )
        _print_sector_reports(s_reps, "L3.5 行业 ETF 雷达 · 三年历史底座回填结果")


@app.command("calc")
def calc(
    layer: str = typer.Option(
        "l3",
        "--layer",
        "-l",
        help="计算层级：l3 | l2 | l1 | sector_radar | all",
    ),
    stage: str = typer.Option(
        "auto",
        "--stage",
        help="仅 sector_radar 使用：auto | t0_close | t0_evening | t1_preopen",
    ),
    days: int = typer.Option(
        0,
        "--days",
        help="仅 sector_radar 使用：增量重算最近 N 个自然日（0=自动：空表全量，否则最近30日）",
    ),
) -> None:
    """从本地原始表与只读挂载的 fuyao_raw 计算派生指标表。"""
    layer_norm = layer.strip().lower()
    if layer_norm not in ("l1", "l2", "l3", "sector_radar", "all"):
        console.print(f"[bold red]不支持的层级: {layer}[/bold red]，可选值：l1 / l2 / l3 / sector_radar / all")
        raise typer.Exit(code=2)

    cfg = load_config()
    with BruceDB(cfg) as db:
        if layer_norm in ("l3", "all"):
            summary = compute_l3_market_microstructure(db, cfg)
            console.print(
                f"[bold green]L3 微观结构计算完成[/bold green] | "
                f"落盘 {summary.rows_written:,} 行（口径: {', '.join(summary.universes)}） | "
                f"区间: {summary.min_date} ~ {summary.max_date} | "
                f"TRIN 零分母 N/A 日数: {summary.zero_denom_days} | "
                f"耗时: {summary.elapsed_seconds:.2f}s"
            )
            latest = db.conn.execute(
                """
                SELECT trade_date, universe, n_total, breadth, amount_price_spread,
                       trin, trin_status, vol_ratio_20d, breadth_spread_trin_regime
                FROM calc_l3_market_daily
                WHERE trade_date = (SELECT MAX(trade_date) FROM calc_l3_market_daily)
                ORDER BY universe
                """
            ).fetchall()
            if latest:
                tbl = Table(title="最新交易日 L3 波动层微观结构（广度+额价差+TRIN 合并为 1 维）")
                tbl.add_column("日期")
                tbl.add_column("口径")
                tbl.add_column("有效家数", justify="right")
                tbl.add_column("广度", justify="right")
                tbl.add_column("额价差", justify="right")
                tbl.add_column("TRIN", justify="right")
                tbl.add_column("20日量比", justify="right")
                tbl.add_column("单维结构状态")
                for row in latest:
                    dt, univ, n_tot, br, sp, tr, tr_st, vr20, reg = row
                    tr_txt = f"{tr:.3f}" if tr is not None else "N/A"
                    vr_txt = f"{vr20:.2f}x" if vr20 is not None else "N/A"
                    tbl.add_row(
                        str(dt),
                        univ,
                        f"{n_tot:,}",
                        f"{br * 100:.1f}%" if br is not None else "N/A",
                        f"{sp * 100:+.2f}pp" if sp is not None else "N/A",
                        tr_txt,
                        vr_txt,
                        reg or "N/A",
                    )
                console.print(tbl)

            # 若已同步期权原始数据，同步计算 300/500 隔离的期权 PCR
            raw_opt_count = db.conn.execute("SELECT COUNT(*) FROM raw_options_daily").fetchone()[0]
            if raw_opt_count > 0:
                psum = compute_l3_options_pcr(db, cfg)
                console.print(
                    f"[bold green]L3 指标五（300/500 期权 PCR）计算完成[/bold green] | "
                    f"落盘 {psum.rows_written:,} 行（品种: {', '.join(psum.varieties)}） | "
                    f"区间: {psum.min_date} ~ {psum.max_date} | 低覆盖率告警行数: {psum.low_coverage_rows}"
                )
                latest_pcr = db.conn.execute(
                    """
                    SELECT trade_date, variety_code, underlying_group,
                           active_contracts_fetched, active_contracts_total, coverage_ratio,
                           volume_pcr, volume_pcr_ma5, oi_pcr, oi_pcr_ma5, is_expiry_week
                    FROM calc_l3_options_pcr_daily
                    WHERE (variety_code, trade_date) IN (
                        SELECT variety_code, MAX(trade_date)
                        FROM calc_l3_options_pcr_daily
                        GROUP BY variety_code
                    )
                    ORDER BY underlying_group, variety_code
                    """
                ).fetchall()
                if latest_pcr:
                    tbl_pcr = Table(title="最新交易日期权 PCR（300 vs 500 严格隔离 | Volume vs OI 严格隔离）")
                    tbl_pcr.add_column("日期")
                    tbl_pcr.add_column("品种")
                    tbl_pcr.add_column("标的组")
                    tbl_pcr.add_column("合约覆盖率", justify="right")
                    tbl_pcr.add_column("Vol PCR", justify="right")
                    tbl_pcr.add_column("Vol MA5", justify="right")
                    tbl_pcr.add_column("OI PCR", justify="right")
                    tbl_pcr.add_column("OI MA5", justify="right")
                    tbl_pcr.add_column("交割周")
                    for r in latest_pcr:
                        dt, vc, grp, f_n, t_n, cov, vpcr, vma5, opcr, oma5, exp_w = r
                        tbl_pcr.add_row(
                            str(dt),
                            vc,
                            grp,
                            f"{f_n}/{t_n} ({cov * 100:.1f}%)",
                            f"{vpcr:.3f}" if vpcr is not None else "N/A",
                            f"{vma5:.3f}" if vma5 is not None else "N/A",
                            f"{opcr:.3f}" if opcr is not None else "N/A",
                            f"{oma5:.3f}" if oma5 is not None else "N/A",
                            "是(注意噪声)" if exp_w else "否",
                        )
                    console.print(tbl_pcr)

        if layer_norm in ("l2", "all"):
            l2sum = compute_l2_structure_all(db, cfg)
            bsum = l2sum.if_basis
            console.print(
                f"[bold green]L2 结构层三锚+三验证全部计算完成[/bold green] | "
                f"锚一估值 {l2sum.valuation.rows_written:,} 行 | 锚二ERP {l2sum.erp.rows_written:,} 行 | "
                f"锚三国家队 {l2sum.national_team.rows_written:,} 季 | 验证一IF基差 {bsum.rows_written:,} 行 | "
                f"验证二ETF速率 {l2sum.etf_flow.rows_written:,} 行 | 验证三港股趋势 {l2sum.hk_trend.rows_written:,} 行 | "
                f"耗时: {l2sum.elapsed_seconds:.2f}s"
            )
            tbl_l2 = Table(title="最新 L2 结构层三锚 + 三验证摘要（严禁打分制，仅 4 枚举状态）")
            tbl_l2.add_column("观察项", style="bold")
            tbl_l2.add_column("最新日期")
            tbl_l2.add_column("状态", justify="center")
            tbl_l2.add_column("核心口径与判读依据")

            def _badge(rating: str | None) -> str:
                r = rating or "N/A"
                if r == "偏高":
                    return "[bold red]偏高[/bold red]"
                if r == "偏低":
                    return "[bold blue]偏低[/bold blue]"
                if r == "中性":
                    return "[bold yellow]中性[/bold yellow]"
                return "[dim]N/A[/dim]"

            for label, psum in (
                ("【锚一】全市场估值位置", l2sum.valuation),
                ("【锚二】股债利差 ERP (双因子)", l2sum.erp),
                ("【锚三】国家队稳定资金持仓", l2sum.national_team),
                ("【验证二】宽基 ETF 清洗份额速率", l2sum.etf_flow),
                ("【验证三】恒生指数 & 恒生科技", l2sum.hk_trend),
            ):
                tbl_l2.add_row(
                    label,
                    str(psum.max_date) if psum.max_date else "N/A",
                    _badge(psum.latest_rating),
                    psum.latest_summary or "尚无数据，请先运行 bruce sync --scope l2",
                )
            console.print(tbl_l2)

            latest_if = db.conn.execute(
                """
                SELECT trade_date, thscode, contract_role, spot_close, futures_close,
                       dte_calendar_days, raw_discount_rate, annualized_discount_rate,
                       is_dividend_season, is_near_expiry, data_quality_note
                FROM calc_l2_if_basis_daily
                WHERE trade_date = (SELECT MAX(trade_date) FROM calc_l2_if_basis_daily)
                ORDER BY dte_calendar_days ASC
                """
            ).fetchall()
            if latest_if:
                tbl_if = Table(title="【验证一】最新交易日 IF 股指期货年化基差率（贴水为正，来源：同花顺金融数据 API）")
                tbl_if.add_column("日期")
                tbl_if.add_column("合约")
                tbl_if.add_column("角色")
                tbl_if.add_column("现货(000300)", justify="right")
                tbl_if.add_column("期货收盘", justify="right")
                tbl_if.add_column("DTE", justify="right")
                tbl_if.add_column("贴水率", justify="right")
                tbl_if.add_column("年化基差率", justify="right")
                tbl_if.add_column("风险标注")
                for r in latest_if:
                    dt, code, role, s_px, f_px, dte, raw_d, ann_d, div_f, near_f, note = r
                    raw_txt = f"{raw_d * 100:+.2f}%" if raw_d is not None else "N/A"
                    ann_txt = f"{ann_d * 100:+.2f}%" if ann_d is not None else "N/A"
                    flags = []
                    if div_f:
                        flags.append("5-8月分红期")
                    if near_f:
                        flags.append("临近交割")
                    tbl_if.add_row(
                        str(dt),
                        code,
                        role,
                        f"{s_px:.2f}",
                        f"{f_px:.2f}",
                        f"{dte}d" if dte is not None else "N/A",
                        raw_txt,
                        ann_txt,
                        " / ".join(flags) if flags else "正常",
                    )
                console.print(tbl_if)
            else:
                console.print("[yellow]尚未同步 IF 期货原始数据，请先运行 `bruce sync --scope futures`。[/yellow]")

            # 每次重算 L2 后顺带评估现有 active 审计记录是否触发自动失效
            fresh_snap = build_checkup_snapshot_from_db(db, cfg)
            auto_trs = check_and_update_active_audits(db, fresh_snap, config=cfg)
            if auto_trs:
                console.print("[bold red]⚠ 检测到 L2 指标更新触发以下四句话审计记录自动失效：[/bold red]")
                for tr in auto_trs:
                    console.print(f"  - {tr.record_id} ({tr.previous_state} → {tr.new_state}): {tr.reason}")
        if layer_norm in ("l1", "all"):
            l1sum = compute_l1_environment(db, cfg)
            console.print(
                f"[bold green]L1 环境层计算完成[/bold green] | "
                f"政策锚版本 {l1sum.anchors_loaded} 条 | 落盘 {l1sum.rows_written:,} 行 | "
                f"区间: {l1sum.min_date} ~ {l1sum.max_date} | "
                f"最新定性: [bold]{l1sum.latest_regime or 'N/A'}[/bold] | "
                f"耗时: {l1sum.elapsed_seconds:.2f}s"
            )
            latest_l1 = db.conn.execute(
                """
                SELECT as_of_date, hs300_pe, hs300_pe_pct_5y, hs300_pe_pct_10y,
                       cn_10y_cgb, cn_10y_trend_60d, dr007, dr007_20d_avg,
                       omo_7d_anchor, dr007_spread_bp, corridor_ceiling_touch_20d,
                       ncd_1y_aaa, cn_us_10y_spread_bp, usdcnh, cnh_hibor_1w,
                       fx_regime_shift_flag, overall_regime, rationale
                FROM calc_l1_environment
                ORDER BY as_of_date DESC
                LIMIT 1
                """
            ).fetchone()
            if latest_l1:
                (
                    l1_dt, pe, pe5, pe10, cgb, trend60, dr, dr20, anc_rate,
                    dr_sp, touches, ncd, cn_us_sp, fx, hibor1w, fx_shift,
                    regime, rationale,
                ) = latest_l1
                anchors = load_policy_anchors_from_db(db)
                active_anc = lookup_policy_anchor(anchors, l1_dt)
                omo_5d_row = db.conn.execute(
                    """
                    SELECT SUM(value), MAX(obs_date)
                    FROM (
                        SELECT obs_date, value
                        FROM raw_macro_series
                        WHERE series_id = 'omo_net_injection' AND obs_date <= ?
                        ORDER BY obs_date DESC
                        LIMIT 5
                    )
                    """,
                    [l1_dt],
                ).fetchone()
                omo_5d_val = omo_5d_row[0] if omo_5d_row and omo_5d_row[0] is not None else None

                tbl_l1 = Table(title=f"最新 L1 环境层状态总览（截点: {l1_dt} | 状态描述 ≠ 择时指令）")
                tbl_l1.add_column("宏观维度", style="bold")
                tbl_l1.add_column("当前读数与结构切片")
                tbl_l1.add_row(
                    "① 沪深300 PE 历史分位",
                    f"PE={pe:.2f}"
                    + (f" | 5Y分位 {pe5 * 100:.1f}%" if pe5 is not None else " | 5Y分位 N/A")
                    + (f" | 10Y分位 {pe10 * 100:.1f}%" if pe10 is not None else " | 10Y分位 N/A")
                    if pe is not None
                    else "N/A",
                )
                trend_map = {"down": "下行 (down)", "flat": "走平 (flat)", "up": "上行 (up)", "na": "N/A"}
                tbl_l1.add_row(
                    "② 中债 10Y 收益率",
                    f"{cgb:.4f}% | 60D趋势: {trend_map.get(trend60 or 'na', 'N/A')}"
                    if cgb is not None
                    else "N/A",
                )
                if active_anc is not None and active_anc.corridor_floor_rate is not None:
                    anc_desc = (
                        f"{active_anc.tool_label} {anc_rate:.2f}% ({active_anc.anchor_regime}, "
                        f"生效 {active_anc.effective_date}, 走廊 [{active_anc.corridor_floor_rate:.2f}%, {active_anc.corridor_ceiling_rate:.2f}%])"
                    )
                elif anc_rate is not None:
                    anc_desc = f"{anc_rate:.2f}% (无窄走廊)"
                else:
                    anc_desc = "N/A"
                tbl_l1.add_row(
                    "③ 银行资金价 (DR007 / 锚 / NCD / OMO)",
                    f"DR007={dr:.2f}% (20D均 {dr20:.2f}%) | 相对锚 {dr_sp:+.1f}bp | "
                    f"近20D触上限 {touches if touches is not None else 'N/A'} 次\n"
                    f"当期锚: {anc_desc}\n"
                    f"1Y AAA NCD={f'{ncd:.4f}%' if ncd is not None else 'N/A'} | "
                    f"近5D OMO净投放={f'{omo_5d_val:+.0f} 亿元' if omo_5d_val is not None else 'N/A'}"
                    if dr is not None and dr20 is not None and dr_sp is not None
                    else f"DR007 暂缺(N/A) | 当期锚: {anc_desc}",
                )
                fx_shift_txt = (
                    "[bold yellow]是（2025-04+ 顺差结汇主导范式，切忌按老利差范式机械研判汇率）[/bold yellow]"
                    if fx_shift is True
                    else ("否" if fx_shift is False else "N/A")
                )
                tbl_l1.add_row(
                    "④ 汇率与美元息差",
                    f"中美10Y利差={f'{cn_us_sp:+.1f}bp' if cn_us_sp is not None else 'N/A'} | "
                    f"USDCNH={f'{fx:.4f}' if fx is not None else 'N/A'} | "
                    f"CNH HIBOR 1W={f'{hibor1w:.2f}%' if hibor1w is not None else 'N/A'}\n"
                    f"范式切换标记 (fx_regime_shift_flag): {fx_shift_txt}",
                )
                regime_style = {
                    "偏松": "bold green",
                    "紧平衡": "bold yellow",
                    "偏紧": "bold red",
                    "数据不足": "dim",
                }.get(regime, "bold")
                tbl_l1.add_row("综合环境定性", f"[{regime_style}]{regime}[/{regime_style}]")
                console.print(tbl_l1)
                console.print(f"[dim]判读依据：{rationale}[/dim]")
            else:
                console.print("[yellow]尚无 L1 公开宏观数据，请先运行 `bruce sync --scope l1`。[/yellow]")

        if layer_norm in ("sector_radar", "all"):
            from datetime import timedelta

            stage_norm = stage.strip().lower()
            target_dt = resolve_target_trade_date(db, stage_norm, config=cfg) if stage_norm != "auto" else None
            if stage_norm in ("t0_close", "t0_evening") and target_dt is None:
                console.print(f"[yellow]今日非 A 股交易日或行情尚未入库，已按 Fail-Closed 安全跳过 sector_radar ({stage_norm})。[/yellow]")
            else:
                existing_cnt = db.conn.execute("SELECT COUNT(*) FROM calc_sector_radar_daily").fetchone()[0]
                eff_end_dt = target_dt
                if days > 0:
                    ref_end = eff_end_dt or db.conn.execute("SELECT MAX(trade_date) FROM raw_sector_etf_prices_daily").fetchone()[0]
                    eff_start_dt = (ref_end - timedelta(days=days)) if ref_end else date(2024, 4, 1)
                elif existing_cnt > 0 and stage_norm != "auto":
                    ref_end = eff_end_dt or db.conn.execute("SELECT MAX(trade_date) FROM raw_sector_etf_prices_daily").fetchone()[0]
                    eff_start_dt = (ref_end - timedelta(days=20)) if ref_end else date(2024, 4, 1)
                else:
                    eff_start_dt = date(2024, 4, 1)

                sr = compute_sector_radar(
                    db,
                    cfg,
                    start_date=eff_start_dt,
                    end_date=eff_end_dt,
                    stage=stage_norm,
                )
                console.print(
                    f"[bold green]L3.5 行业 ETF 拥挤度与脆性雷达计算完成[/bold green] | "
                    f"落盘 {sr.rows_written:,} 行（跌股Top50 {sr.decliner_rows_written:,} 行，{sr.etf_count} 只ETF） | "
                    f"区间: {sr.min_date} ~ {sr.max_date} | 阶段: {sr.latest_stage} ({sr.latest_completeness}) | "
                    f"门控: {sr.latest_macro_gate} | 耗时: {sr.elapsed_seconds:.2f}s"
                )


@app.command("calibrate-etf")
def calibrate_etf(
    start_date: str = typer.Option(
        "2021-01-01",
        "--start",
        help="历史标定起始日期（YYYY-MM-DD，默认 2021-01-01）",
    ),
    backfill: bool = typer.Option(
        True,
        "--backfill/--no-backfill",
        help="标定前是否增量回补上深交所 ETF 历史份额与沪深 300 长期日线",
    ),
    sse_step_days: int = typer.Option(
        1,
        "--sse-step",
        help="上交所历史回补步长（1=全量日频，5=每周采样快速模式）",
    ),
    apply_params: bool = typer.Option(
        False,
        "--apply",
        help="将标定最优窗口与轨道参数写回 config/etf_pool_19.yaml 并重算 calc_l2_etf_flow_daily",
    ),
) -> None:
    """Phase 3 Slice 3.1：在 2021–2026 历史数据上标定 19 只宽基 ETF 池清洗前后逆向效度与最优参数。"""
    try:
        parsed_start = date.fromisoformat(start_date.strip())
    except ValueError:
        console.print(f"[bold red]无效起始日期格式: {start_date}[/bold red]，请使用 YYYY-MM-DD")
        raise typer.Exit(code=2)

    cfg = load_config()
    with BruceDB(cfg) as db:
        if backfill:
            console.print(f"[cyan]正在补齐 2015+ 沪深 300 基准日线并增量回补 {parsed_start} 至今 19 只宽基 ETF 官方份额...[/cyan]")
            idx_n = sync_csi300_long_history(db, cfg)
            bf = backfill_etf_shares_history(
                db,
                cfg,
                start_date=parsed_start,
                sse_step_days=max(1, sse_step_days),
            )
            console.print(
                f"[bold green]历史回补完成[/bold green] | 000300.SH +{idx_n:,} 行 | "
                f"深交所 +{bf['szse_rows_written']:,} 行 | 上交所 +{bf['sse_rows_written']:,} 行 "
                f"（抓取 {bf['sse_days_fetched']} 日，失败 {bf['sse_days_failed']} 日） | "
                f"池累计 {bf['total_pool_rows']:,} 行 / {bf['total_dates']:,} 交易日 ({bf['min_date']} ~ {bf['max_date']})"
            )

        summary = run_etf_pool_calibration(
            db,
            cfg,
            start_date=parsed_start,
            apply_to_yaml=apply_params,
        )

    tbl = Table(title="Phase 3 Slice 3.1 · 19 只宽基 ETF 份额变化速率历史标定摘要")
    tbl.add_column("项目", style="bold")
    tbl.add_column("结果")
    tbl.add_row("样本区间", f"{summary.sample_start} ~ {summary.sample_end}（{summary.total_trading_days:,} 交易日，{summary.total_etfs_with_data}/19 只 ETF）")
    tbl.add_row(
        "清洗异常拦截",
        f"共 {summary.anomalies_detected} 起（疑似拆分 {summary.split_events_detected} 起 / 联接跳变 {summary.jump_events_detected} 起；"
        f"清洗前最大单日原始跳变 {summary.max_raw_single_day_distortion_pct:.1f}%）",
    )
    if summary.recommended:
        rec = summary.recommended
        raw_m = summary.raw_baseline_matched
        tbl.add_row(
            "推荐标定参数",
            f"权重={rec.weighting_scheme} | 平滑窗口={rec.smooth_window}D | 上下轨=±{rec.band_sigma:.1f}σ（250D因果滚窗）",
        )
        tbl.add_row(
            "清洗后逆向效度",
            f"上轨流入({rec.upper_episodes}波段): 前瞻60D {(rec.upper_fwd_60d_mean or 0)*100:+.2f}% / 120D {(rec.upper_fwd_120d_mean or 0)*100:+.2f}% | "
            f"下轨流出({rec.lower_episodes}波段): 前瞻60D {(rec.lower_fwd_60d_mean or 0)*100:+.2f}% | "
            f"60D逆向利差 {(rec.contrarian_spread_60d or 0)*100:+.2f}%",
        )
        if raw_m is not None:
            tbl.add_row(
                "清洗前对照效度",
                f"上轨({raw_m.upper_episodes}波段) 60D {(raw_m.upper_fwd_60d_mean or 0)*100:+.2f}% | "
                f"下轨({raw_m.lower_episodes}波段) 60D {(raw_m.lower_fwd_60d_mean or 0)*100:+.2f}% | "
                f"60D逆向利差 {(raw_m.contrarian_spread_60d or 0)*100:+.2f}%",
            )
    tbl.add_row("标定报告", str(summary.report_path))
    tbl.add_row("参数网格 CSV", str(summary.csv_path))
    tbl.add_row("写回配置状态", "已写回 config/etf_pool_19.yaml (calibrated_v1) 并重算验证二" if summary.applied else "只读研究模式（加 --apply 写回）")
    console.print(tbl)
    console.print("[dim]免责声明：历史标定结论仅用于参数透明化与统计检验，接近区间 ≠ 已见底/顶，状态描述 ≠ 择时指令。[/dim]")


@app.command("backtest")
def backtest(
    strategy: str = typer.Option(
        "all",
        "--strategy",
        "-s",
        help="回测预设：all | l1_l2_loose_low | l1_l2_tight_high | l3_fake_red",
    ),
    start_date: str = typer.Option(
        "2016-01-01",
        "--start",
        help="回测起始日期（YYYY-MM-DD，默认 2016-01-01）",
    ),
    end_date: str | None = typer.Option(
        None,
        "--end",
        help="回测截止日期（YYYY-MM-DD，默认至最新）",
    ),
    universe: str = typer.Option(
        "sh_sz",
        "--universe",
        "-u",
        help="L3 极端假红统计口径：sh_sz（沪深10年可比）或 all_a（含北交所）",
    ),
) -> None:
    """Phase 3 Slice 3.2：运行严格无前视偏差的十年多层级前瞻收益与最大回撤实证回测。"""
    strat = strategy.strip().lower()
    if strat not in VALID_STRATEGIES:
        console.print(f"[bold red]不支持的策略预设: {strategy}[/bold red]，可选：{', '.join(VALID_STRATEGIES)}")
        raise typer.Exit(code=2)
    try:
        parsed_start = date.fromisoformat(start_date.strip())
        parsed_end = date.fromisoformat(end_date.strip()) if end_date else None
    except ValueError as exc:
        console.print(f"[bold red]无效日期格式: {exc}[/bold red]，请使用 YYYY-MM-DD")
        raise typer.Exit(code=2)

    cfg = load_config()
    with BruceDB(cfg) as db:
        res = run_multilayer_backtest(
            db,
            cfg,
            strategy=strat,
            start_date=parsed_start,
            end_date=parsed_end,
            universe=universe,
        )

    console.print(
        f"[bold green]十年多层级前瞻回测完成[/bold green] | 区间: {res.start_date} ~ {res.end_date} "
        f"（{res.total_trading_days:,} 交易日） | 预设: {res.strategy} | 耗时: {res.elapsed_seconds:.2f}s"
    )

    def _p(v: float | None, signed: bool = True) -> str:
        if v is None:
            return "N/A"
        return f"{v * 100:+.2f}%" if signed else f"{v * 100:.1f}%"

    med = [c for c in res.cohorts if c.category != "l3_fake_red"]
    if med:
        t1 = Table(title="L1 × L2 多层级组合前瞻 60D(3M) / 120D(6M) 收益与最大回撤（基准：000300.SH）")
        t1.add_column("观察组合", style="bold")
        t1.add_column("触发日/波段", justify="right")
        t1.add_column("60D 均收益", justify="right")
        t1.add_column("60D 胜率", justify="right")
        t1.add_column("60D 均回撤", justify="right")
        t1.add_column("120D 均收益", justify="right")
        t1.add_column("120D 胜率", justify="right")
        t1.add_column("120D 均回撤", justify="right")
        for c in med:
            h60, h120 = c.primary_horizons[0], c.primary_horizons[1]
            t1.add_row(
                c.label,
                f"{c.signal_days}d / {c.episodes}次",
                _p(h60.mean_ret),
                _p(h60.win_rate, False),
                _p(h60.mean_mdd),
                _p(h120.mean_ret),
                _p(h120.win_rate, False),
                _p(h120.mean_mdd),
            )
        console.print(t1)

    l3c = [c for c in res.cohorts if c.category == "l3_fake_red"]
    if l3c:
        t2 = Table(title=f"L3 极端假红 5–10 交易日均值回归与 L1 相位拆解（口径：{res.universe}）")
        t2.add_column("假红切片", style="bold")
        t2.add_column("触发日/波段", justify="right")
        t2.add_column("5D 均收益", justify="right")
        t2.add_column("5D 下跌率", justify="right")
        t2.add_column("10D 均收益", justify="right")
        t2.add_column("5D 额价差回归", justify="right")
        t2.add_column("5D 广度回归", justify="right")
        for c in l3c:
            h5, h10 = c.primary_horizons[0], c.primary_horizons[1]
            ex = c.extra_metrics
            sr5 = f"{ex['spread_rev_5d']*100:+.2f}pp" if ex.get("spread_rev_5d") is not None else "N/A"
            br5 = f"{ex['breadth_rev_5d']*100:+.2f}pp" if ex.get("breadth_rev_5d") is not None else "N/A"
            t2.add_row(
                c.label,
                f"{c.signal_days}d / {c.episodes}次",
                _p(h5.mean_ret),
                _p(h5.neg_rate, False),
                _p(h10.mean_ret),
                sr5,
                br5,
            )
        console.print(t2)

    console.print(f"[dim]报告已导出：{res.report_path} | 汇总 CSV：{res.summary_csv_path} | 事件 CSV：{res.events_csv_path}[/dim]")
    console.print("[dim]免责声明：历史回测仅用于方法论压力测试与统计检验，状态描述 ≠ 择时指令，不构成投资建议。[/dim]")


@app.command("verify-l89")
def verify_l89(
    universe: str = typer.Option(
        "sh_sz",
        "--universe",
        "-u",
        help="实证口径：sh_sz（沪深 10 年可比）或 all_a（含北交所）",
    ),
) -> None:
    """执行 L89 额价差假说与 TRIN 共线性十年实证校验并导出报告。"""
    cfg = load_config()
    with BruceDB(cfg) as db:
        res = run_l89_empirical_validation(db, cfg, universe=universe)

    tbl = Table(title=f"L89 额价差十年实证摘要（口径: {res.universe}）")
    tbl.add_column("检验维度", style="bold")
    tbl.add_column("实证结果")
    tbl.add_row("样本区间", f"{res.min_date} ~ {res.max_date}（{res.sample_days:,} 个交易日）")
    tbl.add_row(
        "额价差分位 (P5 / P50 / P95)",
        f"{res.quantiles['P5']*100:+.2f}pp / {res.quantiles['P50']*100:+.2f}pp / {res.quantiles['P95']*100:+.2f}pp",
    )
    tbl.add_row(
        "Bottom 5%（极端负额价差）",
        f"大盘前10%涨比 {res.bottom5_summary['large_up_ratio']*100:.1f}% (均涨 {res.bottom5_summary['large_avg_ret']*100:+.2f}%) vs "
        f"中小盘后70%涨比 {res.bottom5_summary['small_up_ratio']*100:.1f}% (均涨 {res.bottom5_summary['small_avg_ret']*100:+.2f}%)",
    )
    tbl.add_row(
        "Top 5%（极端正额价差）",
        f"大盘前10%涨比 {res.top5_summary['large_up_ratio']*100:.1f}% (均涨 {res.top5_summary['large_avg_ret']*100:+.2f}%) vs "
        f"中小盘后70%涨比 {res.top5_summary['small_up_ratio']*100:.1f}% (均涨 {res.top5_summary['small_avg_ret']*100:+.2f}%)",
    )
    tbl.add_row(
        "共线性一致率 (Spread>0 <=> TRIN<1)",
        f"去平盘 {res.collinearity_ex_flat_match_rate*100:.2f}% | 含平盘 {res.collinearity_raw_match_rate*100:.2f}% | Spearman = {res.spearman_spread_vs_trin:.4f}",
    )
    tbl.add_row("报告路径", str(res.report_path))
    tbl.add_row("极端日 CSV", str(res.csv_path))
    console.print(tbl)
    console.print(f"\n[bold cyan]实证结论：[/bold cyan]{res.verdict}")
    console.print("[dim]免责声明：历史统计检验结果不构成投资建议，状态描述 ≠ 择时指令。[/dim]")


def _render_checkup_snapshot(snapshot: CheckupSnapshot) -> None:
    """在终端渲染严格禁打分的 L2 四列体检表。"""
    hf_span = snapshot.high_freq_span_days
    if snapshot.cross_section_span_days is not None:
        if snapshot.is_quarterly_lag_only:
            span_txt = (
                f"高频5项 {hf_span} 天 ({snapshot.high_freq_min_date} ~ {snapshot.high_freq_max_date}) | "
                f"全6项 {snapshot.cross_section_span_days} 天 (含锚三季报滞后)"
            )
            span_style = "green" if (hf_span or 0) < 7 else "yellow"
        else:
            hf_part = f" / 高频5项 {hf_span} 天" if hf_span is not None and hf_span != snapshot.cross_section_span_days else ""
            span_txt = (
                f"{snapshot.cross_section_span_days} 天 ({snapshot.min_item_as_of_date} ~ {snapshot.max_item_as_of_date}){hf_part}"
            )
            span_style = "bold red" if snapshot.has_abnormal_cross_section_gap else ("yellow" if (hf_span or 0) >= 7 else "green")
    else:
        span_txt = "N/A"
        span_style = "dim"
    cons_style = {
        "多数一致(偏高)": "bold red",
        "多数一致(偏低)": "bold blue",
        "多数一致(中性)": "bold yellow",
        "分歧": "bold magenta",
        "仅观察(覆盖不足)": "dim",
    }.get(snapshot.consensus_status, "bold")

    tbl = Table(
        title=f"L2 结构层禁打分体检表（检查日: {snapshot.checkup_date} | 严禁打分制）",
        show_header=True,
        header_style="bold cyan",
    )
    tbl.add_column("观察点（3锚+3验证）", style="bold")
    tbl.add_column("区间枚举", justify="center")
    tbl.add_column("一句话依据（严禁加权打分）")
    tbl.add_column("数据截点日期", justify="center")

    for it in snapshot.items:
        badge = {
            "偏高": "[bold red]偏高[/bold red]",
            "中性": "[bold yellow]中性[/bold yellow]",
            "偏低": "[bold blue]偏低[/bold blue]",
        }.get(it.rating, "[dim]N/A[/dim]")
        tbl.add_row(
            f"【{it.role}】{it.name}",
            badge,
            it.summary,
            str(it.as_of_date) if it.as_of_date else "—",
        )
    console.print(tbl)
    console.print(
        f"[bold]覆盖率[/bold]：{snapshot.valid_count}/6（偏低 {snapshot.low_count} / 中性 {snapshot.neutral_count} / "
        f"偏高 {snapshot.high_count} / N/A {snapshot.na_count}） | "
        f"[bold]横截面跨度[/bold]：[{span_style}]{span_txt}[/{span_style}] | "
        f"[bold]一致性状态[/bold]：[{cons_style}]{snapshot.consensus_status}[/{cons_style}]"
    )


def _render_transitions(transitions: tuple[InvalidationTransition, ...] | list[InvalidationTransition]) -> None:
    if not transitions:
        return
    console.print("\n[bold red]⚠ 自动失效状态机触发以下状态迁移：[/bold red]")
    for tr in transitions:
        console.print(
            f"  • [bold]{tr.record_id}[/bold]：{tr.previous_state} → [bold red]{tr.new_state}[/bold red] | "
            f"原因：{tr.reason}"
        )


def _render_audit_table(records: list[AuditRecord], title: str) -> None:
    if not records:
        console.print("[yellow]尚无四句话审计记录。可运行 `bruce checkup --commit-audit` 签发首条记录。[/yellow]")
        return
    tbl = Table(title=title, show_header=True, header_style="bold cyan")
    tbl.add_column("记录 ID", style="bold")
    tbl.add_column("签发日")
    tbl.add_column("状态", justify="center")
    tbl.add_column("期限窗口")
    tbl.add_column("【状态】与【依据】摘要")
    tbl.add_column("失效/归档说明")

    for rec in records:
        st_badge = {
            "active": "[bold green]active[/bold green]",
            "invalidated": "[bold red]invalidated[/bold red]",
            "expired": "[dim]expired[/dim]",
        }.get(rec.lifecycle_state, rec.lifecycle_state)
        summary_txt = f"{rec.sentence_1_status}\n{rec.sentence_3_evidence}"
        inv_txt = rec.invalidation_reason or ("—" if rec.lifecycle_state == "active" else "已归档")
        if rec.superseded_by_record_id:
            inv_txt += f"\n(由 {rec.superseded_by_record_id} 替代)"
        tbl.add_row(
            rec.record_id,
            str(rec.created_date),
            st_badge,
            f"{rec.horizon_days_min}-{rec.horizon_days_max}d",
            summary_txt,
            inv_txt,
        )
    console.print(tbl)


@app.command("checkup")
def checkup(
    checkup_date: str | None = typer.Option(
        None,
        "--date",
        help="体检截点日期（YYYY-MM-DD，默认取最新有效截点）",
    ),
    commit_audit: bool = typer.Option(
        False,
        "--commit-audit",
        help="将本次体检快照按四句话标准协议正式签发写入 l2_audit_records",
    ),
) -> None:
    """生成 L2 禁打分体检表，自动检查活跃审计记录是否失效，可选签发新四句话记录。"""
    parsed_date: date | None = None
    if checkup_date:
        try:
            parsed_date = date.fromisoformat(checkup_date.strip())
        except ValueError:
            console.print(f"[bold red]无效日期格式: {checkup_date}[/bold red]，请使用 YYYY-MM-DD")
            raise typer.Exit(code=2)

    cfg = load_config()
    with BruceDB(cfg) as db:
        res = run_l2_checkup(db, cfg, checkup_date=parsed_date, commit_audit=commit_audit)

    _render_checkup_snapshot(res.snapshot)
    _render_transitions(res.transitions)

    if res.committed_record is not None:
        rec = res.committed_record
        console.print(f"\n[bold green]✔ 已签发四句话标准审计记录：{rec.record_id}（lifecycle=active）[/bold green]")
        console.print(f"  1. {rec.sentence_1_status}")
        console.print(f"  2. {rec.sentence_2_horizon}")
        console.print(f"  3. {rec.sentence_3_evidence}")
        console.print(f"  4. {rec.sentence_4_invalidation}")
    else:
        console.print("\n[bold cyan]四句话标准审计记录预览（附加 --commit-audit 即可正式落库签发）：[/bold cyan]")
        for i, line in enumerate(res.preview_sentences, start=1):
            console.print(f"  {i}. {line}")
        if res.active_records:
            console.print(
                f"[dim]当前生效中的审计记录：{', '.join(r.record_id for r in res.active_records)}[/dim]"
            )
    console.print("[dim]免责声明：本表仅说明记录质量与当前位置状态，不构成任何投资建议或买卖依据。[/dim]")


@audit_app.command("list")
def audit_list(
    limit: int = typer.Option(20, "--limit", "-n", help="最多展示条数"),
    active_only: bool = typer.Option(False, "--active", help="仅查看当前 active 记录"),
) -> None:
    """查看历史 L2 四句话审计记录与失效/到期状态。"""
    cfg = load_config()
    with BruceDB(cfg) as db:
        records = list_audit_records(db, only_active=active_only, limit=limit)
    _render_audit_table(records, "L2 四句话标准审计记录台账 (l2_audit_records)")


@audit_app.command("check")
def audit_check(
    check_date: str | None = typer.Option(
        None,
        "--date",
        help="用于失效校验的评估日期（YYYY-MM-DD，默认取最新截点）",
    ),
) -> None:
    """针对最新 L2 体检快照逐条评估所有 active 审计记录是否触发自动失效或到期。"""
    parsed_date: date | None = None
    if check_date:
        try:
            parsed_date = date.fromisoformat(check_date.strip())
        except ValueError:
            console.print(f"[bold red]无效日期格式: {check_date}[/bold red]，请使用 YYYY-MM-DD")
            raise typer.Exit(code=2)

    cfg = load_config()
    with BruceDB(cfg) as db:
        snap = build_checkup_snapshot_from_db(db, cfg, checkup_date=parsed_date)
        transitions = check_and_update_active_audits(
            db,
            snap,
            current_date=parsed_date or snap.checkup_date,
            config=cfg,
        )
        active = list_audit_records(db, only_active=True, limit=20)

    if transitions:
        _render_transitions(transitions)
    else:
        console.print(
            f"[bold green]所有 active 审计记录均未触发失效或到期条件[/bold green]（当前活跃 {len(active)} 条，评估日 {parsed_date or snap.checkup_date}）。"
        )
    if active:
        _render_audit_table(active, "当前仍生效的审计记录 (active)")


@app.command("health")
def health(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="以脱敏 JSON 格式输出系统健康与可观测性指标",
    ),
) -> None:
    """查看三层数据时效 SLA、L2 审计生命周期、近期 ETL 失败与定时调度状态。"""
    cfg = load_config()
    with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
        rep = collect_system_health(db, cfg)

    if as_json:
        console.print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))
        return

    st_style = {"healthy": "bold green", "warn": "bold yellow", "degraded": "bold red"}.get(
        rep.overall_status, "bold"
    )
    console.print(
        f"[bold cyan]Bruce Observer 系统健康与可观测性面板[/bold cyan] | "
        f"综合状态: [{st_style}]{rep.overall_status.upper()}[/{st_style}] | "
        f"巡检时间: {rep.checked_at}"
    )

    tbl = Table(title="三层派生数据时效 SLA 巡检", show_header=True, header_style="bold cyan")
    tbl.add_column("层级", justify="center")
    tbl.add_column("数据集", style="bold")
    tbl.add_column("状态", justify="center")
    tbl.add_column("最新日期")
    tbl.add_column("滞后 / SLA", justify="right")
    tbl.add_column("累计行数", justify="right")
    for f in rep.freshness:
        badge = {
            "ok": "[bold green]OK[/bold green]",
            "stale": "[bold yellow]STALE[/bold yellow]",
            "missing": "[bold red]MISSING[/bold red]",
        }.get(f.status, f.status)
        age_txt = f"{f.age_days}d / ≤{f.sla_max_days}d" if f.age_days is not None else f"N/A / ≤{f.sla_max_days}d"
        tbl.add_row(f.layer, f.dataset, badge, str(f.latest_date or "N/A"), age_txt, f"{f.row_count:,}")
    console.print(tbl)

    aud_line = (
        f"[bold green]生效中 ({rep.active_audit_id}，距 180d 到期剩余 {rep.active_audit_days_remaining} 天)[/bold green]"
        if rep.active_audit_count > 0 and not rep.audit_attention_needed
        else f"[bold yellow]⚠ 需人工关注：{rep.audit_attention_reason}[/bold yellow]"
    )
    console.print(f"[bold]L2 四句话审计状态[/bold]：{aud_line}")
    serve_txt = (
        f"{rep.serving_db_path}（距今 {rep.serving_db_age_hours:.1f}h）"
        if rep.serving_db_ready and rep.serving_db_age_hours is not None
        else (rep.serving_db_path if rep.serving_db_ready else "未发布（请运行 `bruce publish-web`）")
    )
    console.print(
        f"[bold]近期 ETL 审计（近 {rep.recent_etl_total} 次）[/bold]："
        f"失败 {rep.recent_etl_failed} 次 | Web 只读展示库：{serve_txt}"
    )
    if rep.recent_etl_failures:
        for fail in rep.recent_etl_failures:
            console.print(f"  [red]• {fail['started_at']} {fail['job_name']}: {fail['error_message']}[/red]")

    sched_parts = []
    for tier, info in rep.launchd_plists.items():
        ex = "已导出" if info["exported"] else "未导出"
        ins = "已安装LaunchAgents" if info["installed"] else "未安装(非侵入)"
        sched_parts.append(f"{tier}({ex}/{ins})")
    console.print(f"[bold]分级定时调度 (launchd)[/bold]：{' | '.join(sched_parts)}")


@app.command("run-pipeline")
def run_pipeline(
    tier: str = typer.Option(
        ...,
        "--tier",
        "-t",
        help="调度层级：daily（工作日16:30）| weekly（周六10:00）| biweekly（双周/月末10:30）",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="仅打印与记录步骤清单，不实际执行采集与写库",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="忽略周末跳过保护强制执行 daily 流水线",
    ),
) -> None:
    """运行带互斥锁与脱敏 JSONL 审计日志的三层分级调度流水线。"""
    t_norm = tier.strip().lower()
    if t_norm not in RUNNABLE_TIERS:
        console.print(f"[bold red]不支持的 tier: {tier}[/bold red]，可选：{', '.join(RUNNABLE_TIERS)}")
        raise typer.Exit(code=2)

    cfg = load_config()
    summary = run_tiered_pipeline(t_norm, cfg, dry_run=dry_run, force=force)

    tbl = Table(title=f"分级流水线执行摘要（tier={summary.tier} | status={summary.status}）")
    tbl.add_column("步骤", style="bold")
    tbl.add_column("状态", justify="center")
    tbl.add_column("退出码", justify="right")
    tbl.add_column("耗时", justify="right")
    tbl.add_column("命令")
    for s in summary.steps:
        badge = {
            "ok": "[bold green]OK[/bold green]",
            "dry_run": "[cyan]DRY_RUN[/cyan]",
            "failed": "[bold red]FAIL[/bold red]",
        }.get(s.status, s.status)
        tbl.add_row(s.name, badge, str(s.returncode), f"{s.elapsed_seconds:.2f}s", s.command)
    console.print(tbl)
    console.print(f"[dim]结构化脱敏日志已追加至：{summary.log_file}[/dim]")

    if summary.audit_alert_required:
        console.print(f"\n[bold red]⚠ ACTION_REQUIRED（四句话审计复核提醒）：{summary.audit_alert_message}[/bold red]")

    if summary.status == "failed":
        raise typer.Exit(code=1)


@schedule_app.command("export")
def schedule_export(
    out_dir: str | None = typer.Option(
        None,
        "--out-dir",
        help="launchd plist 导出目录（默认 bruce-observer/scripts/launchd）",
    ),
    install: bool = typer.Option(
        False,
        "--install",
        help="额外复制到 ~/Library/LaunchAgents/（默认关闭，保持非侵入）",
    ),
) -> None:
    """生成日频/周频/双周三套零密钥 macOS launchd 定时任务配置。"""
    cfg = load_config()
    dest = Path(out_dir).expanduser().resolve() if out_dir else None
    written = export_launchd_plists(cfg, out_dir=dest, install_to_user_agents=install)

    tbl = Table(title="macOS launchd 分级定时任务配置清单（零密钥嵌入）")
    tbl.add_column("周期层级", style="bold")
    tbl.add_column("Label")
    tbl.add_column("触发计划")
    tbl.add_column("导出文件路径")
    schedules_cn = {
        "daily": "周一至周五 16:30（日频盘面 + 行业雷达盘后初筛）",
        "sector_evening": "周一至周五 21:30（行业ETF份额 + 净值 + 港股晚间清算）",
        "sector_preopen": "周一至周五 08:50（重仓两融 + 补漏份额盘前终审）",
        "weekly": "每周六 10:00",
        "biweekly": "每月 1 / 15 / 28 日 10:30",
    }
    for tier in VALID_TIERS:
        tbl.add_row(tier, LAUNCHD_LABELS[tier], schedules_cn[tier], str(written[tier]))
    console.print(tbl)

    if install:
        console.print("[bold green]已复制到 ~/Library/LaunchAgents/。可使用以下 macOS 命令按需启用或停用：[/bold green]")
        for tier in VALID_TIERS:
            lbl = LAUNCHD_LABELS[tier]
            console.print(f"  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{lbl}.plist")
    else:
        console.print(
            "[dim]当前采用非侵入导出模式（未写入 ~/Library/LaunchAgents/）。确认配置无误后可加 `--install` 复制，或使用 `/schedule` 托管。[/dim]"
        )


@app.command("etf-report")
def etf_report(
    report_date: str | None = typer.Option(
        None,
        "--date",
        help="指定报表截面日期（YYYY-MM-DD，默认取库内最新有效份额日期）",
    ),
    sort_by: str = typer.Option(
        "flow_5d",
        "--sort",
        help="排序口径：flow_5d(默认) | flow_1d | flow_20d | rate_5d | rate_20d | aum",
    ),
    output_dir: Path | None = typer.Option(
        None,
        "--output-dir",
        help="固定报表导出目录（默认输出至 output/etf_reports/）",
    ),
    no_write: bool = typer.Option(
        False,
        "--no-write",
        help="仅在终端打印表格，不写入 Markdown/CSV 文件",
    ),
) -> None:
    """生成 19 只宽基 ETF 资金流向固定报表（支持终端查看 + 落盘 Markdown/CSV 归档）。"""
    from bruce_observer.db import resolve_serving_db_path
    from bruce_observer.reporting.etf_report import (
        SORT_LABELS,
        compute_etf_flow_report,
        export_etf_report_files,
        normalize_sort_key,
    )

    cfg = load_config()
    eff_dt: date | None = None
    if report_date:
        try:
            eff_dt = date.fromisoformat(report_date.strip())
        except ValueError:
            console.print(f"[bold red]无效日期格式: {report_date}，请使用 YYYY-MM-DD[/bold red]")
            raise typer.Exit(code=2)

    sk = normalize_sort_key(sort_by)
    db_path = cfg.bruce_duckdb_path if cfg.bruce_duckdb_path.exists() else resolve_serving_db_path(cfg)
    if not db_path.exists():
        console.print(f"[bold red]未找到数据库文件: {db_path}[/bold red]")
        raise typer.Exit(code=1)

    with BruceDB(cfg, bruce_db_path=db_path, read_only=True, attach_market=False, auto_migrate=False) as db:
        if no_write:
            rep = compute_etf_flow_report(db, report_date=eff_dt, sort_by=sk)
            written_files = None
        else:
            exported = export_etf_report_files(db, cfg, report_date=eff_dt, output_dir=output_dir, sort_by=sk)
            rep = exported["report"]
            written_files = exported["files"]

    totals = rep["totals"]
    as_of = rep.get("as_of_date") or "—"
    tbl = Table(
        title=f"19 只宽基 ETF 资金流向固定报表（截至 {as_of} · 按{SORT_LABELS[sk]}排序）"
    )
    tbl.add_column("#", justify="right", style="dim")
    tbl.add_column("代码", style="cyan")
    tbl.add_column("名称", style="bold")
    tbl.add_column("板块")
    tbl.add_column("规模(亿)", justify="right")
    tbl.add_column("近5日(亿)", justify="right")
    tbl.add_column("近5日增速", justify="right")
    tbl.add_column("近1日(亿)", justify="right")
    tbl.add_column("近20日(亿)", justify="right")

    def _c_signed(v: float | None, suffix: str = "") -> str:
        if v is None:
            return "—"
        txt = f"{v:+.2f}{suffix}"
        if v > 0:
            return f"[red]{txt}[/red]"
        if v < 0:
            return f"[green]{txt}[/green]"
        return txt

    for m in rep["members"]:
        if m.get("is_stale"):
            tbl.add_row(
                "—",
                m["thscode"],
                f"[dim]{m['name']} (停更)[/dim]",
                m["family_label"],
                f"{m['aum_yi']:,.1f}" if m.get("aum_yi") is not None else "—",
                "[dim]未计入[/dim]",
                f"[dim]{m['rate_5d_pct']:+.2f}%[/dim]" if m.get("rate_5d_pct") is not None else "—",
                "[dim]未计入[/dim]",
                "[dim]未计入[/dim]",
            )
        else:
            tbl.add_row(
                str(m["rank"]),
                m["thscode"],
                m["name"],
                m["family_label"],
                f"{m['aum_yi']:,.1f}" if m.get("aum_yi") is not None else "—",
                _c_signed(m.get("flow_5d_yi")),
                _c_signed(m.get("rate_5d_pct"), "%"),
                _c_signed(m.get("flow_1d_yi")),
                _c_signed(m.get("flow_20d_yi")),
            )
    console.print(tbl)
    f5 = totals.get("flow_5d_yi")
    f1 = totals.get("flow_1d_yi")
    f20 = totals.get("flow_20d_yi")
    console.print(
        f"合计（{totals['fresh_count']}/{totals['pool_size']} 只有效）："
        f"近5日 {f'{f5:+.2f}亿' if f5 is not None else '—'}（{totals['inflow_count_5d']}进/{totals['outflow_count_5d']}出） | "
        f"近1日 {f'{f1:+.2f}亿' if f1 is not None else '—'} | "
        f"近20日 {f'{f20:+.2f}亿' if f20 is not None else '—'}"
    )
    if written_files:
        console.print(f"[bold green]已导出固定报表：[/bold green]")
        console.print(f"  Markdown: {written_files['markdown_dated']}（同步更新 {written_files['markdown_latest'].name}）")
        console.print(f"  CSV     : {written_files['csv_dated']}（同步更新 {written_files['csv_latest'].name}）")


@app.command("sector-radar")
def sector_radar_cmd(
    report_date: str | None = typer.Option(
        None,
        "--date",
        help="指定截点日期（YYYY-MM-DD，默认取最新交易日）",
    ),
) -> None:
    """查看 18 只行业/主题 ETF 的三阶段拥挤度与脆弱性雷达快照（状态预警 ≠ 自动买卖指令）。"""
    from bruce_observer.db import resolve_serving_db_path
    from bruce_observer.reporting.dashboard_service import get_sector_radar_payload

    cfg = load_config()
    eff_dt: date | None = None
    if report_date:
        try:
            eff_dt = date.fromisoformat(report_date.strip())
        except ValueError:
            console.print(f"[bold red]无效日期格式: {report_date}，请使用 YYYY-MM-DD[/bold red]")
            raise typer.Exit(code=2)

    db_path = cfg.bruce_duckdb_path if cfg.bruce_duckdb_path.exists() else resolve_serving_db_path(cfg)
    with BruceDB(cfg, bruce_db_path=db_path, read_only=True, attach_market=False, auto_migrate=False) as db:
        payload = get_sector_radar_payload(db, cfg, report_date=eff_dt)

    mg = payload["macro_gate"]
    console.print(
        f"[bold cyan]L3.5 板块拥挤雷达[/bold cyan] | 日期: [bold]{payload['report_date']}[/bold] | "
        f"阶段: {payload['stage_label']}（{payload['completeness_label']}） | "
        f"宏观门控: [bold]{mg['label']}[/bold]（{mg['plain_note']}）"
    )
    tbl = Table(title="18 只行业/主题 ETF 拥挤度与脆性扫描（状态预警 ≠ 自动买卖指令）")
    tbl.add_column("代码", style="cyan", no_wrap=True)
    tbl.add_column("名称", style="bold", no_wrap=True)
    tbl.add_column("组别", no_wrap=True)
    tbl.add_column("涨跌", justify="right", no_wrap=True)
    tbl.add_column("量比", justify="right", no_wrap=True)
    tbl.add_column("1D/5D份额", justify="right", no_wrap=True)
    tbl.add_column("两融Z", justify="right", no_wrap=True)
    tbl.add_column("晚拥挤", justify="center", no_wrap=True)
    tbl.add_column("综合Z", justify="right", no_wrap=True)
    tbl.add_column("脆性", justify="center", no_wrap=True)
    tbl.add_column("状态", justify="center", no_wrap=True)

    grp_short = {"tech": "科技", "growth": "制造", "fin_cyc": "金周红"}
    lvl_style = {
        "red_blackswan": "bold white on red",
        "red_crowd": "bold red",
        "orange_crowd": "bold dark_orange",
        "yellow_vol": "bold yellow",
        "yellow_watch": "yellow",
        "pullback_release": "bold cyan",
        "low_crowd_uptrend": "bold green",
        "green": "dim",
    }
    for e in payload["etfs"]:
        st = lvl_style.get(e["alert_level"], "")
        sh_txt = (
            f"{e['sh_chg_1d']:+.2f}%/{e['sh_chg_5d']:+.2f}%"
            if (e["sh_chg_1d"] is not None and e["sh_chg_5d"] is not None)
            else (f"{e['sh_chg_1d']:+.2f}%/—" if e["sh_chg_1d"] is not None else "待披露")
        )
        tbl.add_row(
            e["thscode"],
            e["name"],
            grp_short.get(e["sector_group"], e["sector_group"]),
            f"{e['ret_1d']:+.2f}%" if e["ret_1d"] is not None else "—",
            f"{e['vr20']:.2f}x" if e["vr20"] is not None else "—",
            sh_txt,
            f"{e['top4_rz_bal_z']:+.2f}" if e["top4_rz_bal_z"] is not None else "待披露",
            f"{e['crowd_no_rz_score']}/3",
            f"{e['crowd_z']:+.2f}" if e["crowd_z"] is not None else "—",
            f"{e['score_preopen']}/6" if e["data_completeness"] == "full_complete" else f"{e['score_t0']}/4",
            f"[{st}]{e['alert_label']}[/{st}]" if st else e["alert_label"],
        )
    console.print(tbl)
    console.print("[dim]免责声明：本模块基于历史统计特征做拥挤度与结构脆性预警，状态预警 ≠ 自动买卖指令，不构成投资建议。[/dim]")


@app.command("publish-web")
def publish_web() -> None:
    """将业务分析库原子发布为只读展示副本（bruce_serve.duckdb），供网页服务零锁冲突读取。"""
    cfg = load_config()
    if not cfg.bruce_duckdb_path.exists():
        console.print(f"[bold red]源分析库不存在: {cfg.bruce_duckdb_path}[/bold red]")
        raise typer.Exit(code=1)
    dst = publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path)
    size_mb = dst.stat().st_size / (1024 * 1024)
    console.print(f"[bold green]已发布只读展示副本:[/bold green] {dst} ({size_mb:.2f} MB)")


@app.command("serve")
def serve(
    host: str | None = typer.Option(None, "--host", help="监听地址（默认读取配置，一般为 127.0.0.1 或 0.0.0.0）"),
    port: int | None = typer.Option(None, "--port", help="监听端口（默认 8000）"),
    reload: bool = typer.Option(False, "--reload", help="开发模式自动热重载"),
) -> None:
    """启动 Bruce Observer FastAPI 交互式网页看板服务。"""
    import uvicorn

    cfg = load_config()
    if cfg.bruce_duckdb_path.exists() and not cfg.serve_duckdb_path.exists():
        try:
            publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path)
            console.print(f"[dim]首次启动：已自动生成只读展示副本 {cfg.serve_duckdb_path}[/dim]")
        except Exception as exc:
            console.print(f"[yellow]生成展示副本失败，将只读回退主库: {exc}[/yellow]")

    bind_host = host or cfg.web.host
    bind_port = port or cfg.web.port
    auth_mode = "已开启密码保护 (BRUCE_WEB_PASSWORD)" if cfg.load_web_password() else "本地开发免登录模式"
    auto_sched_on = bool(cfg.web.auto_schedule_enabled and cfg.web.allow_manual_sync)
    sched_mode = (
        "已开启（工作日 08:50 / 16:30 / 21:30 · 周六 10:00 · 每月1/15/28日 10:30）"
        if auto_sched_on
        else "未开启（由外部 cron/launchd 托管或只读模式）"
    )
    console.print(
        f"[bold cyan]Bruce Observer Web v{__version__}[/bold cyan] 启动中 → http://{bind_host}:{bind_port} | {auth_mode}"
    )
    console.print(f"[dim]服务端内置定时自动同步：{sched_mode}[/dim]")
    uvicorn.run(
        "bruce_observer.web.app:app",
        host=bind_host,
        port=bind_port,
        reload=reload,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    app()
