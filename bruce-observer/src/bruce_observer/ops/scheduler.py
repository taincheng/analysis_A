"""Phase 3 Slice 3.3：三层分级定时调度、macOS launchd 模板与系统可观测性模块。

核心工程契约：
1. 三层周期解耦（严格对齐布鲁斯观察法慢/中/快三层节奏与 7 天日频 SLA，纯 Web 展示副本架构）：
   - `daily`（交易日 16:30）：`sync --scope l3,futures,options,l2_daily` → `calc --layer l3` → `calc --layer l2` → `publish-web`
   - `weekly`（每周六 10:00）：`sync --scope l1` → `calc --layer l1` → `publish-web`
   - `biweekly`（每月 1/15/28 日 10:30）：`sync --scope l2` → `calc --layer l2` → `checkup`（检测旧审计失效告警） → `publish-web`
2. 并发互斥与安全脱敏：
   - 使用 `fcntl.flock` 对 `data/logs/.bruce_pipeline.lock` 加非阻塞/超时文件锁，避免 DuckDB 并发写锁冲突；
   - 所有结构化 JSONL 日志（`data/logs/pipeline_runs.jsonl`）及健康输出强制经 `sanitize_text` 脱敏，
     且 `launchd` plist 绝不嵌入任何 API Key 或凭据明文。
3. 非侵入默认行为：
   - `export_launchd_plists` 默认仅输出至项目内 `scripts/launchd/` 供审阅，只有显式传 `install=True`
     才会复制到 `~/Library/LaunchAgents/`，绝不静默篡改宿主定时服务。
"""

from __future__ import annotations

import fcntl
import json
import os
import plistlib
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from bruce_observer.config import AppConfig, contains_secret_leak, load_config, sanitize_text
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import list_audit_records

VALID_TIERS: tuple[str, ...] = ("daily", "sector_evening", "sector_preopen", "weekly", "biweekly")
RUNNABLE_TIERS: tuple[str, ...] = (*VALID_TIERS, "all")

LAUNCHD_LABELS: dict[str, str] = {
    "daily": "com.bruceobserver.daily",
    "sector_evening": "com.bruceobserver.sector_evening",
    "sector_preopen": "com.bruceobserver.sector_preopen",
    "weekly": "com.bruceobserver.weekly",
    "biweekly": "com.bruceobserver.biweekly",
}


@dataclass(frozen=True)
class ScheduleRule:
    tier: str
    label: str
    schedule_text: str
    hour: int
    minute: int
    weekdays: tuple[int, ...] | None = None  # Python weekday(): Mon=0..Sun=6
    month_days: tuple[int, ...] | None = None


AUTO_SCHEDULE_RULES: tuple[ScheduleRule, ...] = (
    ScheduleRule(
        tier="sector_preopen",
        label="盘前终审（重仓两融+份额补漏）",
        schedule_text="工作日 08:50",
        hour=8,
        minute=50,
        weekdays=(0, 1, 2, 3, 4),
    ),
    ScheduleRule(
        tier="daily",
        label="盘后主同步（全市场+行业雷达初筛）",
        schedule_text="工作日 16:30",
        hour=16,
        minute=30,
        weekdays=(0, 1, 2, 3, 4),
    ),
    ScheduleRule(
        tier="sector_evening",
        label="晚间清算（ETF份额+净值+港股）",
        schedule_text="工作日 21:30",
        hour=21,
        minute=30,
        weekdays=(0, 1, 2, 3, 4),
    ),
    ScheduleRule(
        tier="weekly",
        label="周度宏观（资金面+利率+汇率）",
        schedule_text="每周六 10:00",
        hour=10,
        minute=0,
        weekdays=(5,),
    ),
    ScheduleRule(
        tier="biweekly",
        label="双周结构（估值+宽基ETF+国家队+季报重仓）",
        schedule_text="每月 1 / 15 / 28 日 10:30",
        hour=10,
        minute=30,
        month_days=(1, 15, 28),
    ),
)


def rule_matches_minute(rule: ScheduleRule, dt: datetime) -> bool:
    """判断给定本地时间（精确到分钟）是否命中定时规则。"""
    if dt.hour != rule.hour or dt.minute != rule.minute:
        return False
    if rule.weekdays is not None and dt.weekday() not in rule.weekdays:
        return False
    if rule.month_days is not None and dt.day not in rule.month_days:
        return False
    return True


def get_due_schedule_tiers(now_dt: datetime) -> list[str]:
    """返回当前时刻（精确到分钟）应自动触发的所有定时层级列表。"""
    return [rule.tier for rule in AUTO_SCHEDULE_RULES if rule_matches_minute(rule, now_dt)]


def compute_next_run_at(rule: ScheduleRule, now_dt: datetime) -> datetime:
    """计算指定规则在 `now_dt` 之后的下一次严格触发时间（保留原时区）。"""
    base_day = now_dt.date()
    for offset in range(0, 40):
        cand_date = base_day + timedelta(days=offset)
        if rule.weekdays is not None and cand_date.weekday() not in rule.weekdays:
            continue
        if rule.month_days is not None and cand_date.day not in rule.month_days:
            continue
        cand_dt = datetime(
            cand_date.year,
            cand_date.month,
            cand_date.day,
            rule.hour,
            rule.minute,
            0,
            tzinfo=now_dt.tzinfo,
        )
        if cand_dt > now_dt:
            return cand_dt
    return now_dt + timedelta(days=1)


@dataclass(frozen=True)
class PipelineStepSpec:
    name: str
    args: tuple[str, ...]
    critical: bool = False


@dataclass(frozen=True)
class PipelineStepResult:
    name: str
    command: str
    status: str                  # ok | failed | dry_run
    returncode: int
    elapsed_seconds: float
    stdout_tail: str
    stderr_tail: str


@dataclass(frozen=True)
class PipelineRunSummary:
    run_id: str
    tier: str
    started_at: str
    finished_at: str
    status: str                  # success | partial | failed | skipped_weekend | dry_run | locked
    audit_alert_required: bool
    audit_alert_message: str | None
    steps: tuple[PipelineStepResult, ...]
    log_file: Path


@dataclass(frozen=True)
class FreshnessCheckItem:
    layer: str
    dataset: str
    latest_date: date | None
    age_days: int | None
    sla_max_days: int
    status: str                  # ok | stale | missing
    row_count: int


@dataclass(frozen=True)
class SystemHealthReport:
    checked_at: str
    reference_date: date
    overall_status: str          # healthy | warn | degraded
    freshness: tuple[FreshnessCheckItem, ...]
    active_audit_count: int
    active_audit_id: str | None
    active_audit_days_remaining: int | None
    audit_attention_needed: bool
    audit_attention_reason: str | None
    recent_etl_total: int
    recent_etl_failed: int
    recent_etl_failures: tuple[dict[str, Any], ...]
    recent_pipeline_runs: tuple[dict[str, Any], ...]
    serving_db_ready: bool
    serving_db_path: str | None
    serving_db_age_hours: float | None
    launchd_plists: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "reference_date": self.reference_date.isoformat(),
            "overall_status": self.overall_status,
            "freshness": [
                {
                    "layer": f.layer,
                    "dataset": f.dataset,
                    "latest_date": f.latest_date.isoformat() if f.latest_date else None,
                    "age_days": f.age_days,
                    "sla_max_days": f.sla_max_days,
                    "status": f.status,
                    "row_count": f.row_count,
                }
                for f in self.freshness
            ],
            "active_audit_count": self.active_audit_count,
            "active_audit_id": self.active_audit_id,
            "active_audit_days_remaining": self.active_audit_days_remaining,
            "audit_attention_needed": self.audit_attention_needed,
            "audit_attention_reason": self.audit_attention_reason,
            "recent_etl_total": self.recent_etl_total,
            "recent_etl_failed": self.recent_etl_failed,
            "recent_etl_failures": list(self.recent_etl_failures),
            "recent_pipeline_runs": list(self.recent_pipeline_runs),
            "serving_db_ready": self.serving_db_ready,
            "serving_db_path": self.serving_db_path,
            "serving_db_age_hours": self.serving_db_age_hours,
            "launchd_plists": self.launchd_plists,
        }


# ----------------------------------------------------------------------
# 三层分级流水线步骤定义与执行器
# ----------------------------------------------------------------------


def get_tier_steps(tier: str) -> tuple[PipelineStepSpec, ...]:
    """返回指定调度周期的标准化命令序列（均以显式 publish-web 收尾，失败可观测不静默）。"""
    t = tier.strip().lower()
    if t == "daily":
        return (
            PipelineStepSpec(
                "sync_daily_l3_derivs",
                ("sync", "--scope", "l3,futures,options,l2_daily,sector_t0", "--days", "30", "--etf-days", "5"),
            ),
            PipelineStepSpec("calc_l3", ("calc", "--layer", "l3")),
            PipelineStepSpec("calc_l2_if", ("calc", "--layer", "l2")),
            PipelineStepSpec(
                "calc_sector_t0",
                ("calc", "--layer", "sector_radar", "--stage", "t0_close", "--days", "15"),
            ),
            PipelineStepSpec("export_etf_report", ("etf-report",)),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    if t == "sector_evening":
        return (
            PipelineStepSpec("sync_sector_evening", ("sync", "--scope", "sector_evening")),
            PipelineStepSpec("calc_l2_hk", ("calc", "--layer", "l2")),
            PipelineStepSpec(
                "calc_sector_evening",
                ("calc", "--layer", "sector_radar", "--stage", "t0_evening", "--days", "15"),
            ),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    if t == "sector_preopen":
        return (
            PipelineStepSpec("sync_sector_preopen", ("sync", "--scope", "sector_preopen")),
            PipelineStepSpec(
                "calc_sector_preopen",
                ("calc", "--layer", "sector_radar", "--stage", "t1_preopen", "--days", "15"),
            ),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    if t == "weekly":
        return (
            PipelineStepSpec("sync_l1_macro", ("sync", "--scope", "l1")),
            PipelineStepSpec("calc_l1", ("calc", "--layer", "l1")),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    if t == "biweekly":
        return (
            PipelineStepSpec("sync_l2_structure", ("sync", "--scope", "l2,sector_holdings", "--etf-days", "20")),
            PipelineStepSpec("calc_l2", ("calc", "--layer", "l2")),
            PipelineStepSpec("l2_checkup", ("checkup",)),
            PipelineStepSpec("export_etf_report", ("etf-report",)),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    if t == "all":
        return (
            PipelineStepSpec(
                "sync_all_sources",
                ("sync", "--scope", "l3,futures,options,l1,l2,sector_all", "--days", "30", "--etf-days", "10"),
            ),
            PipelineStepSpec("calc_l1", ("calc", "--layer", "l1")),
            PipelineStepSpec("calc_l2", ("calc", "--layer", "l2")),
            PipelineStepSpec("calc_l3", ("calc", "--layer", "l3")),
            PipelineStepSpec(
                "calc_sector_radar",
                ("calc", "--layer", "sector_radar", "--stage", "auto", "--days", "20"),
            ),
            PipelineStepSpec("l2_checkup", ("checkup",)),
            PipelineStepSpec("export_etf_report", ("etf-report",)),
            PipelineStepSpec("publish_web", ("publish-web",)),
        )
    raise ValueError(f"不支持的调度层级: {tier!r}，可选：{RUNNABLE_TIERS}")


def _resolve_bruce_bin(cfg: AppConfig) -> Path:
    venv_bin = cfg.project_root / ".venv" / "bin" / "bruce"
    if venv_bin.exists():
        return venv_bin
    candidate = Path(sys.executable).parent / "bruce"
    if candidate.exists():
        return candidate
    return venv_bin


def _build_safe_env(cfg: AppConfig) -> dict[str, str]:
    env = dict(os.environ)
    node_bin = str(cfg.node24_bin_dir)
    venv_bin = str((cfg.project_root / ".venv" / "bin").resolve())
    orig_path = env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env["PATH"] = f"{venv_bin}:{node_bin}:{orig_path}"
    env["BRUCE_OBSERVER_ROOT"] = str(cfg.project_root)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _append_jsonl_log(log_path: Path, payload: dict[str, Any], extra_secrets: tuple[str, ...] = ()) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    raw_line = json.dumps(payload, ensure_ascii=False)
    safe_line = sanitize_text(raw_line, extra_secrets)
    if contains_secret_leak(safe_line, extra_secrets):
        raise RuntimeError("安全拦截：拒绝将疑似密钥内容写入流水线日志")
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(safe_line + "\n")


def _check_audit_attention_from_db(db: BruceDB) -> tuple[bool, str | None]:
    """检查是否存在需要人工复核重签的四句话审计记录（无 active 或近期失效未替代）。"""
    records = list_audit_records(db, only_active=False, limit=10)
    if not records:
        return True, "尚未签发任何四句话审计记录，建议人工复核后运行 `bruce checkup --commit-audit`"
    active = [r for r in records if r.lifecycle_state == "active"]
    if not active:
        latest = records[0]
        return (
            True,
            f"当前无生效中的四句话审计记录（最近记录 {latest.record_id} 已 {latest.lifecycle_state}：{latest.invalidation_reason or '到期/失效'}），请人工复核并运行 `bruce checkup --commit-audit` 重签",
        )
    return False, None


def run_tiered_pipeline(
    tier: str,
    config: AppConfig | None = None,
    *,
    dry_run: bool = False,
    force: bool = False,
    now_dt: datetime | None = None,
    log_dir: Path | None = None,
    extra_secrets: tuple[str, ...] = (),
) -> PipelineRunSummary:
    """带互斥文件锁与结构化 JSONL 审计日志的分级调度流水线执行器。"""
    t_norm = tier.strip().lower()
    steps_spec = get_tier_steps(t_norm)
    cfg = config or load_config()
    tz = ZoneInfo(cfg.timezone)
    started = now_dt or datetime.now(tz)
    run_id = f"pipe_{t_norm}_{started.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    eff_log_dir = log_dir or (cfg.bruce_duckdb_path.parent / "logs")
    eff_log_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = eff_log_dir / "pipeline_runs.jsonl"
    lock_path = eff_log_dir / ".bruce_pipeline.lock"

    # 工作日流水线（16:30/21:30/08:50）在周末自动跳过（除非 --force）
    if t_norm in ("daily", "sector_evening", "sector_preopen") and started.weekday() >= 5 and not force:
        finished = datetime.now(tz)
        summary = PipelineRunSummary(
            run_id=run_id,
            tier=t_norm,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            status="skipped_weekend",
            audit_alert_required=False,
            audit_alert_message=None,
            steps=(),
            log_file=jsonl_path,
        )
        _append_jsonl_log(
            jsonl_path,
            {
                "run_id": run_id,
                "tier": t_norm,
                "started_at": summary.started_at,
                "finished_at": summary.finished_at,
                "status": summary.status,
                "audit_alert_required": False,
                "steps": [],
            },
            extra_secrets=extra_secrets,
        )
        return summary

    # 互斥锁：防止日频/周频/双周任务同时写 DuckDB 冲突
    lock_fh = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            finished = datetime.now(tz)
            summary = PipelineRunSummary(
                run_id=run_id,
                tier=t_norm,
                started_at=started.isoformat(),
                finished_at=finished.isoformat(),
                status="locked",
                audit_alert_required=False,
                audit_alert_message="另一 Bruce 调度任务正在执行，本次运行已安全跳过以保护 DuckDB",
                steps=(),
                log_file=jsonl_path,
            )
            _append_jsonl_log(
                jsonl_path,
                {
                    "run_id": run_id,
                    "tier": t_norm,
                    "started_at": summary.started_at,
                    "finished_at": summary.finished_at,
                    "status": "locked",
                    "steps": [],
                },
                extra_secrets=extra_secrets,
            )
            return summary

        bruce_bin = _resolve_bruce_bin(cfg)
        env = _build_safe_env(cfg)
        step_results: list[PipelineStepResult] = []
        audit_alert = False
        audit_msg: str | None = None

        for spec in steps_spec:
            cmd = [str(bruce_bin), *spec.args]
            cmd_str = " ".join(cmd)
            if dry_run:
                step_results.append(
                    PipelineStepResult(
                        name=spec.name,
                        command=cmd_str,
                        status="dry_run",
                        returncode=0,
                        elapsed_seconds=0.0,
                        stdout_tail="[dry-run] skipped execution",
                        stderr_tail="",
                    )
                )
                continue

            t0 = time.perf_counter()
            proc = subprocess.run(
                cmd,
                cwd=str(cfg.project_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            elapsed = time.perf_counter() - t0
            out_tail = sanitize_text((proc.stdout or "")[-800:], extra_secrets)
            err_tail = sanitize_text((proc.stderr or "")[-800:], extra_secrets)
            ok = proc.returncode == 0
            step_results.append(
                PipelineStepResult(
                    name=spec.name,
                    command=cmd_str,
                    status="ok" if ok else "failed",
                    returncode=proc.returncode,
                    elapsed_seconds=round(elapsed, 2),
                    stdout_tail=out_tail,
                    stderr_tail=err_tail,
                )
            )
            if "自动失效" in out_tail or "invalidated" in out_tail:
                audit_alert = True
                audit_msg = "本轮更新检测到 L2 四句话审计记录触发自动失效，请人工复核后运行 `bruce checkup --commit-audit` 重签"

        # 若为双周/日频/全量实跑，顺带核验当前 DB 中是否有待人工复核重签的审计缺口
        if not dry_run and cfg.bruce_duckdb_path.exists() and t_norm in ("biweekly", "daily", "all"):
            try:
                with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
                    need_att, att_reason = _check_audit_attention_from_db(db)
                    if need_att:
                        audit_alert = True
                        audit_msg = att_reason
            except Exception:
                pass

        if dry_run:
            overall = "dry_run"
        else:
            n_ok = sum(1 for r in step_results if r.status == "ok")
            if n_ok == len(step_results):
                overall = "success"
            elif n_ok > 0:
                overall = "partial"
            else:
                overall = "failed"

        finished = datetime.now(tz)
        summary = PipelineRunSummary(
            run_id=run_id,
            tier=t_norm,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            status=overall,
            audit_alert_required=audit_alert,
            audit_alert_message=audit_msg,
            steps=tuple(step_results),
            log_file=jsonl_path,
        )
        _append_jsonl_log(
            jsonl_path,
            {
                "run_id": run_id,
                "tier": t_norm,
                "started_at": summary.started_at,
                "finished_at": summary.finished_at,
                "status": summary.status,
                "audit_alert_required": summary.audit_alert_required,
                "audit_alert_message": summary.audit_alert_message,
                "steps": [
                    {
                        "name": s.name,
                        "status": s.status,
                        "returncode": s.returncode,
                        "elapsed_seconds": s.elapsed_seconds,
                        "stderr_tail": s.stderr_tail[:240],
                    }
                    for s in step_results
                ],
            },
            extra_secrets=extra_secrets,
        )
        return summary
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fh.close()


# ----------------------------------------------------------------------
# macOS launchd plist 生成器（非侵入，零密钥嵌入）
# ----------------------------------------------------------------------


def build_launchd_plist_dict(tier: str, config: AppConfig | None = None) -> dict[str, Any]:
    """构造指定周期的 macOS launchd plist 字典（绝不包含任何密钥明文）。"""
    t = tier.strip().lower()
    if t not in LAUNCHD_LABELS:
        raise ValueError(f"不支持的 launchd 层级: {tier!r}，可选：{VALID_TIERS}")

    cfg = config or load_config()
    label = LAUNCHD_LABELS[t]
    bruce_bin = str(_resolve_bruce_bin(cfg))
    log_dir = cfg.bruce_duckdb_path.parent / "logs"

    if t == "daily":
        # 每个工作日（周一 1 ~ 周五 5）16:30
        intervals: list[dict[str, int]] = [
            {"Weekday": wd, "Hour": 16, "Minute": 30} for wd in (1, 2, 3, 4, 5)
        ]
    elif t == "sector_evening":
        # 每个工作日（周一 1 ~ 周五 5）21:30 晚间清算（份额+净值+港股）
        intervals = [{"Weekday": wd, "Hour": 21, "Minute": 30} for wd in (1, 2, 3, 4, 5)]
    elif t == "sector_preopen":
        # 每个工作日（周一 1 ~ 周五 5）08:50 盘前终审（两融+补漏份额）
        intervals = [{"Weekday": wd, "Hour": 8, "Minute": 50} for wd in (1, 2, 3, 4, 5)]
    elif t == "weekly":
        # 每周六（Weekday=6）10:00
        intervals = [{"Weekday": 6, "Hour": 10, "Minute": 0}]
    else:
        # 双周/月末（每月 1 日、15 日、28 日 10:30）
        intervals = [{"Day": d, "Hour": 10, "Minute": 30} for d in (1, 15, 28)]

    venv_bin = str((cfg.project_root / ".venv" / "bin").resolve())
    node_bin = str(cfg.node24_bin_dir)

    return {
        "Label": label,
        "ProgramArguments": [bruce_bin, "run-pipeline", "--tier", t],
        "WorkingDirectory": str(cfg.project_root),
        "EnvironmentVariables": {
            "PATH": f"{venv_bin}:{node_bin}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "BRUCE_OBSERVER_ROOT": str(cfg.project_root),
            "PYTHONIOENCODING": "utf-8",
            "TZ": cfg.timezone,
        },
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(log_dir / f"launchd_{t}.out.log"),
        "StandardErrorPath": str(log_dir / f"launchd_{t}.err.log"),
        "RunAtLoad": False,
        "Nice": 5,
    }


def export_launchd_plists(
    config: AppConfig | None = None,
    *,
    out_dir: Path | None = None,
    install_to_user_agents: bool = False,
    user_agents_dir: Path | None = None,
) -> dict[str, Path]:
    """导出全部 3 个 macOS launchd plist 文件并执行零密钥安全校验。"""
    cfg = config or load_config()
    target_dir = out_dir or (cfg.project_root / "scripts" / "launchd")
    target_dir.mkdir(parents=True, exist_ok=True)

    extra_secrets: tuple[str, ...] = ()
    try:
        key_val = cfg.load_api_key().get_secret_value()
        if key_val:
            extra_secrets = (key_val,)
    except (RuntimeError, OSError):
        pass

    written: dict[str, Path] = {}
    for tier in VALID_TIERS:
        payload = build_launchd_plist_dict(tier, cfg)
        xml_bytes = plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)
        xml_text = xml_bytes.decode("utf-8")
        if contains_secret_leak(xml_text, extra_secrets):
            raise RuntimeError(f"安全拦截：{tier} plist 中检测到疑似密钥泄露，已中止写入")

        fname = f"{LAUNCHD_LABELS[tier]}.plist"
        dest = target_dir / fname
        dest.write_bytes(xml_bytes)
        written[tier] = dest

        if install_to_user_agents:
            agents_dir = user_agents_dir or (Path.home() / "Library" / "LaunchAgents")
            agents_dir.mkdir(parents=True, exist_ok=True)
            (agents_dir / fname).write_bytes(xml_bytes)

    return written


# ----------------------------------------------------------------------
# 系统健康与可观测性巡检（`bruce health`）
# ----------------------------------------------------------------------


def _read_recent_pipeline_runs(log_path: Path, limit: int = 8) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8").splitlines()
    out: list[dict[str, Any]] = []
    for raw in reversed(lines[-limit * 2 :]):
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
        if len(out) >= limit:
            break
    return out


def collect_system_health(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    reference_date: date | None = None,
    as_of_cutoff: bool = False,
    log_dir: Path | None = None,
    user_agents_dir: Path | None = None,
) -> SystemHealthReport:
    """汇总三层数据时效 SLA、审计记录生命周期、近期 ETL 失败与定时任务状态。

    当 `as_of_cutoff=True` 且指定 `reference_date` 时，各派生表的新鲜度与行数均严格截断至
    `<= reference_date`（国家队季报按法定披露截止日 `disclosure_deadline <= reference_date`），
    避免历史日期回看时泄露未来数据。
    """
    cfg = config or load_config()
    tz = ZoneInfo(cfg.timezone)
    now_sh = datetime.now(tz)
    ref_dt = reference_date or now_sh.date()

    # 1. 各核心派生表数据时效与 SLA 检查：(layer, label, tbl, dt_col, cutoff_col, sla_days)
    checks_spec: list[tuple[str, str, str, str, str, int]] = [
        ("L1", "calc_l1_environment", "calc_l1_environment", "as_of_date", "as_of_date", 12),
        ("L2", "锚一·估值位置", "calc_l2_valuation_position", "as_of_date", "as_of_date", 40),
        ("L2", "锚二·股债利差ERP", "calc_l2_erp_daily", "as_of_date", "as_of_date", 40),
        ("L2", "锚三·国家队季报", "calc_l2_national_team_quarterly", "report_period", "disclosure_deadline", 150),
        ("L2", "验证一·IF年化基差", "calc_l2_if_basis_daily", "trade_date", "trade_date", 7),
        ("L2", "验证二·19ETF份额速率", "calc_l2_etf_flow_daily", "trade_date", "trade_date", 7),
        ("L2", "验证三·恒指恒科趋势", "calc_l2_hk_trend_daily", "trade_date", "trade_date", 7),
        ("L3", "全市场微观结构", "calc_l3_market_daily", "trade_date", "trade_date", 7),
        ("L3", "300/500期权PCR", "calc_l3_options_pcr_daily", "trade_date", "trade_date", 7),
        ("L3.5", "行业ETF拥挤雷达", "calc_sector_radar_daily", "trade_date", "trade_date", 7),
    ]

    existing_tables = {
        r[0]
        for r in db.conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()
    }

    freshness_items: list[FreshnessCheckItem] = []
    for layer, label, tbl, dt_col, cutoff_col, sla_days in checks_spec:
        if tbl not in existing_tables:
            freshness_items.append(FreshnessCheckItem(layer, label, None, None, sla_days, "missing", 0))
            continue
        if as_of_cutoff and reference_date is not None:
            cnt, max_dt = db.conn.execute(
                f"SELECT COUNT(*), MAX({dt_col}) FROM {tbl} WHERE {cutoff_col} <= ?",
                [ref_dt],
            ).fetchone()
        else:
            cnt, max_dt = db.conn.execute(f"SELECT COUNT(*), MAX({dt_col}) FROM {tbl}").fetchone()
        if not cnt or max_dt is None:
            freshness_items.append(FreshnessCheckItem(layer, label, None, None, sla_days, "missing", 0))
        else:
            age = max(0, (ref_dt - max_dt).days)
            st = "ok" if age <= sla_days else "stale"
            freshness_items.append(FreshnessCheckItem(layer, label, max_dt, age, sla_days, st, int(cnt)))

    # 2. L2 四句话审计状态
    active_records = list_audit_records(db, only_active=True, limit=10)
    active_cnt = len(active_records)
    active_id = active_records[0].record_id if active_records else None
    days_rem = (
        active_records[0].horizon_days_max - (ref_dt - active_records[0].created_date).days
        if active_records
        else None
    )
    need_att, att_reason = _check_audit_attention_from_db(db)
    if not need_att and days_rem is not None and days_rem <= 15:
        need_att = True
        att_reason = f"当前活跃审计记录 {active_id} 将在 {days_rem} 天内到期，建议安排复核重签"

    # 3. 近期 etl_runs 可观测性（最近 25 条）
    etl_rows = db.conn.execute(
        """
        SELECT job_name, status, rows_affected, as_of_date, started_at, error_message
        FROM etl_runs
        ORDER BY started_at DESC
        LIMIT 25
        """
    ).fetchall()
    failed_etls = [
        {
            "job_name": str(r[0]),
            "status": str(r[1]),
            "started_at": str(r[4]),
            "error_message": sanitize_text(str(r[5] or "")),
        }
        for r in etl_rows
        if str(r[1]) == "failed"
    ]

    # 4. Web 只读展示副本（bruce_serve.duckdb）状态巡检
    serve_db = cfg.serve_duckdb_path
    serving_ready = serve_db.exists()
    serving_path: str | None = str(serve_db) if serving_ready else None
    serving_age_hours: float | None = None
    if serving_ready:
        try:
            age_sec = max(0.0, time.time() - serve_db.stat().st_mtime)
            serving_age_hours = round(age_sec / 3600.0, 2)
        except OSError:
            serving_age_hours = None

    # 5. 近期分级流水线运行日志与 launchd 配置状态
    eff_log_dir = log_dir or (cfg.bruce_duckdb_path.parent / "logs")
    recent_pipes = _read_recent_pipeline_runs(eff_log_dir / "pipeline_runs.jsonl", limit=8)

    repo_launchd_dir = cfg.project_root / "scripts" / "launchd"
    agents_dir = user_agents_dir or (Path.home() / "Library" / "LaunchAgents")
    launchd_status: dict[str, dict[str, Any]] = {}
    for tier, label in LAUNCHD_LABELS.items():
        fname = f"{label}.plist"
        launchd_status[tier] = {
            "label": label,
            "exported": (repo_launchd_dir / fname).exists(),
            "installed": (agents_dir / fname).exists(),
        }

    # 综合健康判定
    missing_cnt = sum(1 for f in freshness_items if f.status == "missing")
    stale_cnt = sum(1 for f in freshness_items if f.status == "stale")
    if missing_cnt > 0 or len(failed_etls) >= 5:
        overall = "degraded"
    elif stale_cnt > 0 or need_att or len(failed_etls) > 0:
        overall = "warn"
    else:
        overall = "healthy"

    return SystemHealthReport(
        checked_at=now_sh.strftime("%Y-%m-%d %H:%M:%S %Z"),
        reference_date=ref_dt,
        overall_status=overall,
        freshness=tuple(freshness_items),
        active_audit_count=active_cnt,
        active_audit_id=active_id,
        active_audit_days_remaining=days_rem,
        audit_attention_needed=need_att,
        audit_attention_reason=att_reason,
        recent_etl_total=len(etl_rows),
        recent_etl_failed=len(failed_etls),
        recent_etl_failures=tuple(failed_etls[:5]),
        recent_pipeline_runs=tuple(recent_pipes),
        serving_db_ready=serving_ready,
        serving_db_path=serving_path,
        serving_db_age_hours=serving_age_hours,
        launchd_plists=launchd_status,
    )
