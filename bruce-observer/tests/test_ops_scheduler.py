"""Phase 3 Slice 3.3：分级定时调度、macOS launchd 配置与系统可观测性单测。"""

from __future__ import annotations

import json
import plistlib
import subprocess
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.ops.scheduler import (
    AUTO_SCHEDULE_RULES,
    LAUNCHD_LABELS,
    RUNNABLE_TIERS,
    VALID_TIERS,
    collect_system_health,
    compute_next_run_at,
    export_launchd_plists,
    get_due_schedule_tiers,
    get_tier_steps,
    run_tiered_pipeline,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_launchd_plists_valid_xml_schedules_and_zero_secrets(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    out_dir = tmp_path / "launchd"
    written = export_launchd_plists(cfg, out_dir=out_dir, install_to_user_agents=False)
    assert set(written.keys()) == set(VALID_TIERS)

    secret = cfg.load_api_key().get_secret_value()

    for tier, path in written.items():
        assert path.exists()
        raw_text = path.read_text(encoding="utf-8")
        assert not contains_secret_leak(raw_text, (secret,))
        assert "HITHINK_FINANCE_API_KEY" not in raw_text

        parsed = plistlib.loads(path.read_bytes())
        assert parsed["Label"] == LAUNCHD_LABELS[tier]
        assert parsed["ProgramArguments"][-2:] == ["--tier", tier]
        assert str(cfg.node24_bin_dir) in parsed["EnvironmentVariables"]["PATH"]
        assert parsed["RunAtLoad"] is False

        cal = parsed["StartCalendarInterval"]
        if tier == "daily":
            assert len(cal) == 5
            assert {c["Weekday"] for c in cal} == {1, 2, 3, 4, 5}
            assert all(c["Hour"] == 16 and c["Minute"] == 30 for c in cal)
        elif tier == "sector_evening":
            assert len(cal) == 5
            assert {c["Weekday"] for c in cal} == {1, 2, 3, 4, 5}
            assert all(c["Hour"] == 21 and c["Minute"] == 30 for c in cal)
        elif tier == "sector_preopen":
            assert len(cal) == 5
            assert {c["Weekday"] for c in cal} == {1, 2, 3, 4, 5}
            assert all(c["Hour"] == 8 and c["Minute"] == 50 for c in cal)
        elif tier == "weekly":
            assert cal == [{"Weekday": 6, "Hour": 10, "Minute": 0}]
        elif tier == "biweekly":
            assert [c["Day"] for c in cal] == [1, 15, 28]
            assert all(c["Hour"] == 10 and c["Minute"] == 30 for c in cal)


def test_tiered_pipeline_dry_run_weekend_guard_and_log_sanitization(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    log_dir = tmp_path / "logs"
    tz = ZoneInfo(cfg.timezone)

    # 1. 周六运行工作日流水线（daily / sector_evening / sector_preopen）且不传 force → 自动安全跳过
    sat = datetime(2026, 12, 19, 16, 30, tzinfo=tz)
    for wd_tier in ("daily", "sector_evening", "sector_preopen"):
        res_skip = run_tiered_pipeline(wd_tier, cfg, dry_run=True, force=False, now_dt=sat, log_dir=log_dir)
        assert res_skip.status == "skipped_weekend"
        assert res_skip.steps == ()

    # 2. 周一运行全部 5 个层级 dry-run → 记录完整步骤至脱敏 JSONL
    mon = datetime(2026, 12, 21, 16, 30, tzinfo=tz)
    for tier in VALID_TIERS:
        res = run_tiered_pipeline(tier, cfg, dry_run=True, force=False, now_dt=mon, log_dir=log_dir)
        assert res.status == "dry_run"
        assert len(res.steps) == len(get_tier_steps(tier))
        assert all(s.status == "dry_run" for s in res.steps)

    jsonl_file = log_dir / "pipeline_runs.jsonl"
    lines = [json.loads(line) for line in jsonl_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 3 + len(VALID_TIERS)
    assert [r["tier"] for r in lines] == ["daily", "sector_evening", "sector_preopen", *VALID_TIERS]
    assert not contains_secret_leak(jsonl_file.read_text(encoding="utf-8"))


def test_tier_steps_align_with_daily_sla_and_explicit_publish_web() -> None:
    daily_steps = get_tier_steps("daily")
    assert any("l2_daily" in " ".join(s.args) for s in daily_steps)
    for tier in RUNNABLE_TIERS:
        steps = get_tier_steps(tier)
        assert all(s.name != "build_report" and s.args != ("report",) for s in steps)
        assert steps[-1].name == "publish_web"
        assert steps[-1].args == ("publish-web",)
    all_steps = get_tier_steps("all")
    assert any("sector_all" in " ".join(s.args) for s in all_steps)


def test_auto_schedule_rules_matching_and_next_run_calculation(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    tz = ZoneInfo(cfg.timezone)

    # 工作日三个精确时点
    assert get_due_schedule_tiers(datetime(2026, 12, 23, 8, 50, tzinfo=tz)) == ["sector_preopen"]
    assert get_due_schedule_tiers(datetime(2026, 12, 23, 16, 30, tzinfo=tz)) == ["daily"]
    assert get_due_schedule_tiers(datetime(2026, 12, 23, 21, 30, tzinfo=tz)) == ["sector_evening"]
    # 周六不触发工作日任务，但 10:00 触发 weekly
    assert get_due_schedule_tiers(datetime(2026, 12, 26, 8, 50, tzinfo=tz)) == []
    assert get_due_schedule_tiers(datetime(2026, 12, 26, 10, 0, tzinfo=tz)) == ["weekly"]
    # 每月 1 / 15 / 28 日 10:30 触发 biweekly
    assert get_due_schedule_tiers(datetime(2026, 12, 28, 10, 30, tzinfo=tz)) == ["biweekly"]

    # 周五 22:00 之后，盘前终审下次触发应跳过周末落在下周一 08:50
    preopen_rule = next(r for r in AUTO_SCHEDULE_RULES if r.tier == "sector_preopen")
    fri_night = datetime(2026, 12, 25, 22, 0, tzinfo=tz)
    nxt = compute_next_run_at(preopen_rule, fri_night)
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2026, 12, 28, 8, 50)

    # 手动一键全量同步（all）在周六也不应被周末保护跳过
    sat = datetime(2026, 12, 26, 12, 0, tzinfo=tz)
    res_all = run_tiered_pipeline("all", cfg, dry_run=True, force=False, now_dt=sat, log_dir=tmp_path / "logs")
    assert res_all.status == "dry_run"
    assert len(res_all.steps) == len(get_tier_steps("all"))


def test_docker_scheduler_entrypoint_cron_syntax_and_no_duplicate_crontab() -> None:
    script = PROJECT_ROOT / "deploy" / "scheduler_entrypoint.sh"
    assert script.exists()
    content = script.read_text(encoding="utf-8")
    assert "/etc/cron.d/bruce-observer" in content
    # 严禁对 6 字段的 /etc/cron.d 文件再执行 crontab（会造成重复触发并把 root 当成命令报错）
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            assert not stripped.startswith("crontab "), f"不应执行 crontab 安装 /etc/cron.d 文件: {stripped}"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_collect_system_health_on_live_db_and_empty_db(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)

    # 1. 空库 → degraded（缺失 9 项派生表 & 无审计记录）
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "empty_health.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        rep_empty = collect_system_health(db, cfg, log_dir=tmp_path / "logs", user_agents_dir=tmp_path / "agents")
        assert rep_empty.overall_status == "degraded"
        assert all(f.status == "missing" for f in rep_empty.freshness)
        assert rep_empty.audit_attention_needed is True

    # 2. 实盘 bruce.duckdb → 10 项派生表全部非空，审计状态满足活跃/失效告警不变量，序列化 JSON 零密钥泄露
    with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
        rep_live = collect_system_health(db, cfg, reference_date=date(2026, 12, 21))
        assert len(rep_live.freshness) == 10
        assert all(f.status != "missing" for f in rep_live.freshness)
        total_audit_rows = db.conn.execute("SELECT COUNT(*) FROM l2_audit_records").fetchone()[0]
        assert total_audit_rows >= 1
        if rep_live.active_audit_count >= 1:
            assert rep_live.active_audit_id is not None
            assert rep_live.active_audit_days_remaining is not None
        else:
            # 若最新数据已触发四句话自动失效待人工复核，健康巡检必须显式拉响审计关注告警
            assert rep_live.audit_attention_needed is True
            assert rep_live.audit_attention_reason is not None
            assert rep_live.overall_status in ("warn", "degraded")
        dumped = json.dumps(rep_live.to_dict(), ensure_ascii=False)
        secret = cfg.load_api_key().get_secret_value()
        assert not contains_secret_leak(dumped, (secret,))
