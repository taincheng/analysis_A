"""FastAPI Web 看板接口、只读副本隔离、个人密码鉴权与防黑话单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB, publish_serving_snapshot
from bruce_observer.web.app import create_app


def test_publish_serving_snapshot_atomic_copy(tmp_path: Path) -> None:
    cfg = load_config()
    target = tmp_path / "bruce_serve.duckdb"
    dst = publish_serving_snapshot(cfg.bruce_duckdb_path, target, checkpoint=False)
    assert dst == target.resolve()
    assert dst.exists()
    assert dst.stat().st_size > 0
    with BruceDB(cfg, bruce_db_path=dst, attach_market=False, auto_migrate=False, read_only=True) as db:
        cnt = db.conn.execute("SELECT COUNT(*) FROM calc_l1_environment").fetchone()[0]
    assert cnt > 0


def test_web_api_endpoints_plain_language_zero_score_and_zero_leak(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config()
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    app = create_app(cfg)
    client = TestClient(app)

    # 1. 健康检查与免登录状态
    r_hz = client.get("/api/v1/healthz")
    assert r_hz.status_code == 200
    hz = r_hz.json()
    assert hz["status"] == "ok"
    assert hz["db_ready"] is True
    assert hz["serving_isolated"] is True
    assert r_hz.headers["x-content-type-options"] == "nosniff"
    assert r_hz.headers["x-frame-options"] == "DENY"

    r_as = client.get("/api/v1/auth/status")
    assert r_as.status_code == 200
    assert r_as.json() == {"auth_enabled": False, "authenticated": True}

    # 2. 日期列表与总览接口
    r_dates = client.get("/api/v1/meta/dates")
    assert r_dates.status_code == 200
    dates_data = r_dates.json()
    assert dates_data["total_count"] > 100
    assert dates_data["latest_date"] is not None

    r_ov = client.get("/api/v1/overview")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["compliance"]["source"].startswith("同花顺金融数据 API")
    assert ov["compliance"]["principle"] == "状态描述 ≠ 择时指令"
    assert "不构成任何投资建议" in ov["compliance"]["disclaimer"]
    assert ov["checkup"]["valid_count"] >= 5
    assert "score" not in ov["checkup"]
    for item in ov["checkup"]["items"]:
        assert "score" not in item
        assert item["rating_hint"] and item["summary"]
        assert item["semantic_label"] and item["compact_reading"]
    assert "briefing" in ov and "score" not in ov["briefing"]
    assert len(ov["briefing"]["layers"]) == 3
    assert len(ov["briefing"]["scenario_cards"]) == 4
    assert len(ov["briefing"]["delta_events"]) >= 1
    assert len(ov["briefing"]["watch_triggers"]) >= 1
    assert ov["briefing"]["history_anchor"]["available"] is True
    for pillar in ov["plain_summary"]["pillars"]:
        assert pillar["title"] and pillar["status_label"] and pillar["badge_class"]
    assert "大资金动向上，19 只宽基 ETF" in ov["plain_summary"]["lead_paragraph"]
    assert len(ov["plain_summary"]["lead_points"]) >= 3
    for lp in ov["plain_summary"]["lead_points"]:
        assert lp["label"] and lp["text"]
    assert ov["is_historical"] is False
    assert len(ov["audit"]["memo"]["rows"]) == 4
    assert ov["audit"]["memo"]["status_badge_class"]
    for pt in ov["macro_summary"]["points"]:
        assert pt["title"] and pt["text"]

    # 历史日期严格回看隔离（含总览结论、行情、体检、观察纪要、数据新鲜度、图表均不泄露未来日期）
    hist_date = "2026-11-25" if "2026-11-25" in dates_data["dates"] else dates_data["dates"][min(15, len(dates_data["dates"]) - 1)]
    r_ov_hist = client.get(f"/api/v1/overview?date={hist_date}")
    assert r_ov_hist.status_code == 200
    ov_h = r_ov_hist.json()
    assert ov_h["report_date"] == hist_date
    assert ov_h["is_historical"] is True
    assert f"截至 {hist_date}" in ov_h["plain_summary"]["headline"]
    assert f"截至 {hist_date}" in ov_h["briefing"]["headline"]
    assert ov_h["plain_summary"]["headline"] != ov["plain_summary"]["headline"]
    assert ov_h["audit"]["memo"]["created_date"] <= hist_date
    for card in ov_h["benchmark_strip"]:
        assert card["as_of"] <= hist_date
    for item in ov_h["checkup"]["items"]:
        if item["as_of_date"] != "—":
            assert item["as_of_date"] <= hist_date
    for frow in ov_h["health"]["freshness"]:
        if frow["latest_date"] != "—":
            assert frow["latest_date"] <= hist_date

    r_ops_hist = client.get(f"/api/v1/ops/status?date={hist_date}")
    assert r_ops_hist.status_code == 200
    ops_h = r_ops_hist.json()
    assert ops_h["is_historical"] is True
    assert ops_h["audit"]["memo"]["created_date"] <= hist_date
    for frow in ops_h["health"]["freshness"]:
        if frow["latest_date"] != "—":
            assert frow["latest_date"] <= hist_date

    # 非法日期校验
    assert client.get("/api/v1/overview?date=not-a-date").status_code == 400

    # 3. 各图表与运维接口
    r_val = client.get("/api/v1/charts/valuation?range=1y")
    assert r_val.status_code == 200
    val_data = r_val.json()
    assert len(val_data["valuation_dispersion"]["items"]) >= 3
    assert len(val_data["erp"]["dates"]) >= 12
    assert len(val_data["erp"]["hs300_close"]) == len(val_data["erp"]["dates"])
    assert any(v is not None for v in val_data["erp"]["hs300_close"])
    assert len(val_data["etf_flow"]["hs300_close"]) == len(val_data["etf_flow"]["dates"])
    assert len(val_data["if_basis"]["hs300_close"]) == len(val_data["if_basis"]["dates"])
    assert val_data["erp"]["latest"]["mean_pct"] and val_data["erp"]["latest"]["dev_pct"]
    assert len(val_data["etf_flow"]["families"]) == 7
    # 5 日脉冲线与 20 日平滑节奏线绝不完全重叠
    paired_etf = [
        (a, b)
        for a, b in zip(val_data["etf_flow"]["rate_5d"], val_data["etf_flow"]["rate_20d"])
        if a is not None and b is not None
    ]
    assert len(paired_etf) > 20
    assert any(abs(a - b) >= 0.05 for a, b in paired_etf)
    assert len(val_data["etf_flow"]["rate_20d_cum"]) == len(val_data["etf_flow"]["dates"])
    assert len(val_data["national_team"]["disclosure_deadlines"]) == len(val_data["national_team"]["periods"])
    assert len(val_data["hk_trend"]["dates"]) > 20
    assert len(val_data["if_basis"]["latest_contracts"]) >= 2

    # 历史日期图表严禁泄露未来日期
    r_val_hist = client.get(f"/api/v1/charts/valuation?date={hist_date}&range=1y")
    assert r_val_hist.status_code == 200
    val_h = r_val_hist.json()
    assert val_h["is_historical"] is True
    for series_dates in (
        val_h["erp"]["dates"],
        val_h["etf_flow"]["dates"],
        val_h["hk_trend"]["dates"],
        val_h["if_basis"]["dates"],
    ):
        assert series_dates and max(series_dates) <= hist_date
    for ms_list in (
        val_h["erp"]["milestones"],
        val_h["etf_flow"]["milestones"],
        val_h["if_basis"]["milestones"],
    ):
        for ms in ms_list:
            assert ms["date"] <= hist_date and ms["orig_date"] <= hist_date

    r_mac = client.get("/api/v1/charts/macro?range=1y")
    assert r_mac.status_code == 200
    mac_data = r_mac.json()
    assert len(mac_data["corridor"]["dates"]) > 20
    assert len(mac_data["corridor"]["hs300_close"]) == len(mac_data["corridor"]["dates"])
    assert any(v is not None for v in mac_data["corridor"]["hs300_close"])
    assert len(mac_data["fx"]["cn_us_spread_pct"]) == len(mac_data["corridor"]["dates"])

    for univ in ("sh_sz", "all_a"):
        r_tape = client.get(f"/api/v1/charts/tape?range=90d&universe={univ}")
        assert r_tape.status_code == 200
        tape_data = r_tape.json()
        assert tape_data["universe"] == univ
        assert len(tape_data["series"]["dates"]) > 10
        assert len(tape_data["series"]["hs300_close"]) == len(tape_data["series"]["dates"])
        assert any(v is not None for v in tape_data["series"]["hs300_close"])
        assert len(tape_data["pcr"]) == 3
        assert {p["variety_code"] for p in tape_data["pcr"]} == {"IO", "510300O", "510500O"}

    r_ops = client.get("/api/v1/ops/status")
    assert r_ops.status_code == 200
    ops_data = r_ops.json()
    assert ops_data["storage"]["serving_isolated"] is True
    assert ops_data["sync_job"]["running"] is False

    # 4. 全部响应零密钥泄露 + 零黑话回流
    combined = json.dumps([ov, val_data, mac_data, ops_data], ensure_ascii=False)
    extra_secrets: tuple[str, ...] = ()
    try:
        kv = cfg.load_api_key().get_secret_value()
        if kv:
            extra_secrets = (kv,)
    except (RuntimeError, OSError):
        pass
    assert not contains_secret_leak(combined, extra_secrets)
    for jargon in ("晨会驾驶舱", "第一层", "第二层", "第三层", "Trigger Proximity", "SLA 巡检", "锚一", "验证一"):
        assert jargon not in combined, f"API 载荷中发现内部黑话: {jargon}"


def test_web_api_auth_cookie_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("BRUCE_WEB_PASSWORD", "BruceTest#2026")
    monkeypatch.setenv("BRUCE_WEB_SESSION_SECRET", "unit-test-secret-key-0123456789")
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config()
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    app = create_app(cfg)
    client = TestClient(app)

    # 探活接口公开，业务接口 401
    assert client.get("/api/v1/healthz").status_code == 200
    assert client.get("/api/v1/auth/status").json() == {"auth_enabled": True, "authenticated": False}
    assert client.get("/api/v1/overview").status_code == 401

    # 错误密码失败
    assert client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code == 401

    # 正确密码登录并签发 Cookie
    r_login = client.post("/api/v1/auth/login", json={"password": "BruceTest#2026"})
    assert r_login.status_code == 200
    assert r_login.json() == {"authenticated": True, "auth_enabled": True}
    assert "bruce_session" in r_login.cookies

    # 登录后可访问业务接口
    assert client.get("/api/v1/auth/status").json() == {"auth_enabled": True, "authenticated": True}
    assert client.get("/api/v1/overview").status_code == 200

    # 登出后失效
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/overview").status_code == 401

    # 连续错误 8 次触发 429 防爆破限流
    for _ in range(8):
        assert client.post("/api/v1/auth/login", json={"password": "bad"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"password": "BruceTest#2026"}).status_code == 429


def test_web_api_sync_disabled_returns_403(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_WEB_ALLOW_SYNC", "false")
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config()
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    app = create_app(cfg)
    client = TestClient(app)
    r = client.post("/api/v1/ops/sync", json={"tier": "daily"})
    assert r.status_code == 403


def test_web_app_serves_built_spa_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config()
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    app = create_app(cfg)
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "A 股市场状态与数据结论看板" in r_root.text
    assert "/assets/" in r_root.text
    assert client.get("/api/v1/nonexistent").status_code == 404


def test_web_embedded_auto_scheduler_and_sync_all_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from bruce_observer.ops.scheduler import PipelineRunSummary
    import bruce_observer.web.app as web_app_mod

    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_WEB_ALLOW_SYNC", "true")
    monkeypatch.setenv("BRUCE_WEB_AUTO_SCHEDULE", "true")
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config()
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    triggered_tiers: list[str] = []

    def _fake_pipeline(tier: str, _cfg=None, *, force: bool = False, **_kwargs):
        triggered_tiers.append(tier)
        return PipelineRunSummary(
            run_id=f"fake_{tier}",
            tier=tier,
            started_at="2026-12-23T10:30:00+08:00",
            finished_at="2026-12-23T10:30:01+08:00",
            status="success",
            audit_alert_required=False,
            audit_alert_message=None,
            steps=(),
            log_file=tmp_path / "pipeline_runs.jsonl",
        )

    monkeypatch.setattr(web_app_mod, "run_tiered_pipeline", _fake_pipeline)

    app = create_app(cfg, enable_scheduler=True)
    with TestClient(app) as client:
        # 1. 服务启动后内置定时调度器默认进入 running 状态
        r_st = client.get("/api/v1/ops/sync/status")
        assert r_st.status_code == 200
        st = r_st.json()
        assert st["allow_manual_sync"] is True
        assert st["scheduler"]["enabled"] is True
        assert st["scheduler"]["running"] is True
        assert st["scheduler"]["mode"] == "embedded_server"
        assert len(st["scheduler"]["jobs"]) == 5
        assert st["scheduler"]["next_run"] is not None

        # 2. 验证服务端定时调度器到点自动触发且同分钟严格去重
        tz = ZoneInfo(cfg.timezone)
        sched = app.state.auto_scheduler
        due_dt = datetime(2026, 12, 23, 16, 30, 5, tzinfo=tz)
        fired_first = sched.tick(due_dt)
        assert fired_first == ["daily"]
        # 同分钟重复 tick 绝不重复触发
        assert sched.tick(datetime(2026, 12, 23, 16, 30, 45, tzinfo=tz)) == []

        # 等待后台线程完成
        import time

        for _ in range(50):
            if not client.get("/api/v1/ops/sync/status").json()["sync_job"]["running"]:
                break
            time.sleep(0.02)

        # 3. 顶栏「一键全部同步」接口（tier="all"）正常接收并执行
        r_all = client.post("/api/v1/ops/sync", json={"tier": "all", "force_weekend": True})
        assert r_all.status_code == 202
        assert r_all.json()["accepted"] is True

        for _ in range(50):
            if not client.get("/api/v1/ops/sync/status").json()["sync_job"]["running"]:
                break
            time.sleep(0.02)

        final_st = client.get("/api/v1/ops/sync/status").json()
        assert final_st["sync_job"]["last_result"]["tier"] == "all"
        assert final_st["sync_job"]["last_result"]["status"] == "success"
        assert "daily" in triggered_tiers and "all" in triggered_tiers

    # 退出 lifespan 后定时线程干净停止
    assert app.state.auto_scheduler.is_running is False

