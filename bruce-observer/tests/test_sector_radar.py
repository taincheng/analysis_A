"""L3.5 行业 ETF 拥挤度与脆性雷达（sector_radar）单测与回归验证。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from bruce_observer.adapters.sector_radar_source import (
    compute_cleaned_share_changes,
    effective_date_for_quarter,
    seed_sector_etf_pool,
)
from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB, publish_serving_snapshot
from bruce_observer.engines.sector_radar import (
    _build_rationale,
    classify_sector_alert,
    compute_sector_radar,
    resolve_target_trade_date,
)
from bruce_observer.web.app import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_migration_006_and_pool_seeding_isolation(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "iso_sector.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        assert "006_sector_radar" in db.applied_migrations()
        n_seeded = seed_sector_etf_pool(db, cfg)
        assert n_seeded == 18

        codes = {
            r[0]
            for r in db.conn.execute(
                "SELECT thscode FROM ref_sector_etf_pool WHERE is_active = TRUE"
            ).fetchall()
        }
        assert len(codes) == 18
        assert "515880.SH" in codes
        assert "159732.SZ" in codes  # 消费电子ETF华夏
        assert "510880.SH" in codes  # 红利ETF华泰柏瑞

        # 物理隔离红线：严禁写入 L2 宽基 19 ETF 池
        l2_cnt = db.conn.execute("SELECT COUNT(*) FROM ref_etf_pool").fetchone()[0]
        assert l2_cnt == 0


def test_zero_lookahead_quarter_effective_date() -> None:
    assert effective_date_for_quarter(date(2026, 3, 31)) == date(2026, 5, 1)
    assert effective_date_for_quarter(date(2026, 6, 30)) == date(2026, 8, 1)
    assert effective_date_for_quarter(date(2026, 9, 30)) == date(2026, 11, 1)
    assert effective_date_for_quarter(date(2025, 12, 31)) == date(2026, 2, 1)


def test_share_split_adjustment_and_anomaly_fail_closed() -> None:
    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(5)]
    # Day 1: 正常 +2% 份额增长
    # Day 2: 1拆2 拆分（raw_shares 翻倍且 unit_nav 减半，前复权 close 平稳）→ implied_split ≈ 2.0，清洗后份额变化 ≈ 0
    # Day 3: 正常 -1%
    # Day 4: 无净值拆分的 +60% 异常跳变 → 必须触发 is_anomaly=True 且 adj_sh_chg_1d=NaN (Fail-Closed)
    shares_df = pd.DataFrame(
        {
            "thscode": ["515880.SH"] * 5,
            "trade_date": dates,
            "raw_shares": [1_000_000.0, 1_020_000.0, 2_040_000.0, 2_019_600.0, 3_231_360.0],
        }
    )
    nav_df = pd.DataFrame(
        {
            "thscode": ["515880.SH"] * 5,
            "trade_date": dates,
            "unit_nav": [2.00, 2.02, 1.01, 1.02, 1.03],
        }
    )
    prices_df = pd.DataFrame(
        {
            "thscode": ["515880.SH"] * 5,
            "trade_date": dates,
            "close": [1.00, 1.01, 1.01, 1.02, 1.03],
        }
    )

    cleaned = compute_cleaned_share_changes(shares_df, nav_df, prices_df)
    assert len(cleaned) == 5
    # Day 1: 正常 +2%
    assert cleaned.loc[1, "is_anomaly"] == False
    assert abs(float(cleaned.loc[1, "adj_sh_chg_1d"]) - 0.02) < 1e-6
    # Day 2: 1拆2 自动剥离
    assert cleaned.loc[2, "is_anomaly"] == False
    assert abs(float(cleaned.loc[2, "implied_split"]) - 2.0) < 1e-3
    assert abs(float(cleaned.loc[2, "adj_sh_chg_1d"])) < 1e-6
    # Day 3: 正常 -1%
    assert cleaned.loc[3, "is_anomaly"] == False
    assert abs(float(cleaned.loc[3, "adj_sh_chg_1d"]) - (-0.01)) < 1e-6
    # Day 4: >30% 异常跳变 Fail-Closed 置 NaN
    assert cleaned.loc[4, "is_anomaly"] == True
    assert pd.isna(cleaned.loc[4, "adj_sh_chg_1d"])


def test_classify_sector_alert_macro_gate_and_fail_closed() -> None:
    # 1. 6/6 黑天鹅熔断仅在 full_complete 下触发
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.5,
        crowd_no_rz_score=1,
        score_t0=4,
        score_preopen=6,
        c_vol=False,
    ) == ("red_blackswan", "黑天鹅熔断")

    # 2. 非牛市门控 + 完整 crowd_z >= 1.3 → 极端拥挤红灯
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=1.45,
        crowd_no_rz_score=2,
        score_t0=1,
        score_preopen=2,
        c_vol=True,
    ) == ("red_crowd", "极端拥挤")

    # 3. 晚间清算无两融（crowd_z=None）但 crowd_no_rz_score >= 2 → 晚间拥挤预警橙灯（绝不越级红灯）
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="evening_no_margin",
        crowd_z=None,
        crowd_no_rz_score=2,
        score_t0=1,
        score_preopen=1,
        c_vol=True,
    ) == ("orange_crowd", "晚间拥挤预警")

    # 4. 共振牛市门控下同样的高拥挤 Z → 自动降级为黄灯高波剧震
    assert classify_sector_alert(
        macro_gate_mode="bull_resonance",
        data_completeness="full_complete",
        crowd_z=1.65,
        crowd_no_rz_score=3,
        score_t0=1,
        score_preopen=2,
        c_vol=True,
    ) == ("yellow_vol", "牛市高波剧震")

    # 5. 16:30 盘后仅量价（partial_pv）绝不发出拥挤红/橙灯，仅在 score_t0==4 或 c_vol 时黄灯盯防
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="partial_pv",
        crowd_z=None,
        crowd_no_rz_score=2,
        score_t0=4,
        score_preopen=4,
        c_vol=False,
    ) == ("yellow_watch", "盘后重点盯防")

    # 6. 盘前终审已完成（full_complete）但未升级红/橙灯的黄灯应标注为“局部过热/脆性盯防”
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.17,
        crowd_no_rz_score=1,
        score_t0=4,
        score_preopen=4,
        c_vol=True,
    ) == ("yellow_watch", "局部过热/脆性盯防")

    # 7. 未触发顶部拥挤/脆性预警，但单日跌幅 <= -3%（如 515880.SH -7.09%）→ 回调释压，不误标正常/冷清
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=-0.26,
        crowd_no_rz_score=0,
        score_t0=2,
        score_preopen=2,
        c_vol=False,
        ret_1d=-7.09,
        top10_fall50_cnt=8,
    ) == ("pullback_release", "回调释压")

    # 8. 单日跌 >= 2% 且至少 3 只前十重仓命中全A跌股Top50 → 同样归入回调释压；仅微跌无重仓领跌则保持正常/冷清
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.18,
        crowd_no_rz_score=1,
        score_t0=2,
        score_preopen=4,
        c_vol=False,
        ret_1d=-2.10,
        top10_fall50_cnt=8,
    ) == ("pullback_release", "回调释压")
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=-0.22,
        crowd_no_rz_score=0,
        score_t0=2,
        score_preopen=2,
        c_vol=False,
        ret_1d=-2.14,
        top10_fall50_cnt=0,
    ) == ("green", "正常/冷清")

    # 9. 已触发黄/橙/红预警时不被回调释压覆盖（如放量下跌且 score_t0 == 4 仍维持黄灯盯防）
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.17,
        crowd_no_rz_score=1,
        score_t0=4,
        score_preopen=4,
        c_vol=True,
        ret_1d=-4.22,
        top10_fall50_cnt=6,
    ) == ("yellow_watch", "局部过热/脆性盯防")

    # 10. 四层门控「低拥挤走强」：全完备 + 非弱熊 + L1非偏紧 + L2宽基非偏高 + 多头排列 + 收涨 + 龙头>0.5% + 跌股0 + 低拥挤
    assert classify_sector_alert(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.15,
        crowd_no_rz_score=0,
        score_t0=0,
        score_preopen=0,
        c_vol=False,
        ret_1d=0.90,
        top10_fall50_cnt=0,
        hs300_regime="chop_range",
        l1_regime="偏松",
        l2_etf_rating="中性",
        ma_bull_aligned=True,
        top2_wret=1.20,
        top4_rz_bal_z=0.10,
    ) == ("low_crowd_uptrend", "低拥挤走强")

    # 11. 任一宏观硬门控不满足（weak_bear / L1偏紧 / L2宽基偏高撤离 / 非full_complete）均必须 Fail-Closed 退回正常/冷清
    base_up = dict(
        macro_gate_mode="nonbull_tight",
        data_completeness="full_complete",
        crowd_z=0.15,
        crowd_no_rz_score=0,
        score_t0=0,
        score_preopen=0,
        c_vol=False,
        ret_1d=0.90,
        top10_fall50_cnt=0,
        hs300_regime="bull_trend",
        l1_regime="紧平衡",
        l2_etf_rating="中性",
        ma_bull_aligned=True,
        top2_wret=1.20,
        top4_rz_bal_z=0.10,
    )
    assert classify_sector_alert(**{**base_up, "hs300_regime": "weak_bear"}) == ("green", "正常/冷清")
    assert classify_sector_alert(**{**base_up, "l1_regime": "偏紧"}) == ("green", "正常/冷清")
    assert classify_sector_alert(**{**base_up, "l2_etf_rating": "偏高"}) == ("green", "正常/冷清")
    assert classify_sector_alert(**{**base_up, "data_completeness": "evening_no_margin", "crowd_z": None}) == (
        "green",
        "正常/冷清",
    )

    # 12. 极低拥挤（crowd_z <= -1.0）保持 green 主状态，仅在诊断要点中写入 [极低拥挤备注] 并区分 L2 宽基流向
    rat_in = _build_rationale(
        {
            "macro_gate_mode": "nonbull_tight",
            "alert_level": "green",
            "data_completeness": "full_complete",
            "crowd_z": -1.15,
            "crowd_no_rz_score": 0,
            "score_t0": 0,
            "score_preopen": 0,
            "vr20": 0.62,
            "ret_1d": -0.8,
            "sh_chg_1d": -0.2,
            "sh_chg_5d": -1.5,
            "sh_5d_z": -0.8,
            "c_sh_in": False,
            "prem_chg_1d": -0.05,
            "c_prem_surge": False,
            "top4_rz_bal_z": -0.9,
            "c_rz_bal": False,
            "f4_redeem": False,
            "top10_fall50_cnt": 0,
            "l2_etf_rate5": 0.012,
            "mkt_breadth": 0.45,
        }
    )
    assert "[极低拥挤备注]" in rat_in and "L2宽基净流入托底" in rat_in

    rat_out = _build_rationale(
        {
            "macro_gate_mode": "nonbull_tight",
            "alert_level": "green",
            "data_completeness": "full_complete",
            "crowd_z": -1.15,
            "crowd_no_rz_score": 0,
            "score_t0": 0,
            "score_preopen": 0,
            "vr20": 0.62,
            "ret_1d": -0.8,
            "sh_chg_1d": -0.2,
            "sh_chg_5d": -1.5,
            "sh_5d_z": -0.8,
            "c_sh_in": False,
            "prem_chg_1d": -0.05,
            "c_prem_surge": False,
            "top4_rz_bal_z": -0.9,
            "c_rz_bal": False,
            "f4_redeem": False,
            "top10_fall50_cnt": 0,
            "l2_etf_rate5": -0.01,
            "mkt_breadth": 0.45,
        }
    )
    assert "[极低拥挤备注]" in rat_out and "暂未净流入托底" in rat_out


def test_resolve_target_trade_date_and_fail_closed_partial_compute(tmp_path: Path) -> None:
    cfg = load_config(project_root=PROJECT_ROOT)
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "resolve_test.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        seed_sector_etf_pool(db, cfg)
        # 写入 25 个工作日价格（不含份额与两融），检验周一 08:50 映射周五及 partial_pv 降级
        cur = date(2026, 11, 16)
        trade_days: list[date] = []
        while cur <= date(2026, 12, 18):
            if cur.weekday() < 5:
                trade_days.append(cur)
            cur += timedelta(days=1)
        px_rows = [
            ("515880.SH", d, 2.0, 2.05, 1.98, 2.02 + idx * 0.01, 1e7, 2e8, "forward", "unit_test")
            for idx, d in enumerate(trade_days)
        ]
        db.conn.executemany(
            """
            INSERT INTO raw_sector_etf_prices_daily (
                thscode, trade_date, open, high, low, close, volume, turnover, adjust_mode, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            px_rows,
        )

        # 周一 08:50 盘前应精确指向周五 2026-12-18
        assert resolve_target_trade_date(db, "t1_preopen", reference_date=date(2026, 12, 21), config=cfg) == date(2026, 12, 18)
        # 周六盘后应返回 None
        assert resolve_target_trade_date(db, "t0_close", reference_date=date(2026, 12, 19), config=cfg) is None
        # 周五盘后应精确匹配周五
        assert resolve_target_trade_date(db, "t0_close", reference_date=date(2026, 12, 18), config=cfg) == date(2026, 12, 18)

        # 仅有行情缺份额与两融时，compute_sector_radar 必须按 Fail-Closed 输出 partial_pv 且 crowd_z=NULL
        summary = compute_sector_radar(db, cfg, start_date=date(2026, 12, 15), end_date=date(2026, 12, 18))
        assert summary.rows_written == 4
        assert summary.latest_completeness == "partial_pv"
        cz_vals = [
            r[0]
            for r in db.conn.execute(
                "SELECT crowd_z FROM calc_sector_radar_daily WHERE thscode='515880.SH'"
            ).fetchall()
        ]
        assert all(v is None for v in cz_vals)


def test_live_db_golden_anchors_and_web_api_sector_radar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg_base = load_config(project_root=PROJECT_ROOT)
    if not cfg_base.bruce_duckdb_path.exists():
        pytest.skip("bruce.duckdb 尚未初始化")

    # 检查是否已存在 calc_sector_radar_daily 数据
    with BruceDB(cfg_base, attach_market=False, auto_migrate=False, read_only=True) as db:
        tbl_exists = db.conn.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='main' AND table_name='calc_sector_radar_daily'"
        ).fetchone()[0]
        if not tbl_exists:
            pytest.skip("尚未执行 006_sector_radar 迁移")
        total_rows = db.conn.execute("SELECT COUNT(*) FROM calc_sector_radar_daily").fetchone()[0]
        if total_rows == 0:
            pytest.skip("calc_sector_radar_daily 尚未回填")

        # 1. 黄金回归锚点 1：515880.SH 2026-12-16（极端拥挤红灯）
        r16 = db.conn.execute(
            """
            SELECT crowd_z, macro_gate_mode, data_completeness, alert_level
            FROM calc_sector_radar_daily
            WHERE thscode = '515880.SH' AND trade_date = DATE '2026-12-16'
            """
        ).fetchone()
        assert r16 is not None
        assert r16[0] is not None and r16[0] >= 1.3
        assert r16[1] == "nonbull_tight"
        assert r16[2] == "full_complete"
        assert r16[3] == "red_crowd"

        # 2. 黄金回归锚点 2：515880.SH 2026-12-21（6/6 黑天鹅熔断）
        r21 = db.conn.execute(
            """
            SELECT score_t0, score_preopen, data_completeness, alert_level
            FROM calc_sector_radar_daily
            WHERE thscode = '515880.SH' AND trade_date = DATE '2026-12-21'
            """
        ).fetchone()
        assert r21 is not None
        assert r21[0] == 4
        assert r21[1] == 6
        assert r21[2] == "full_complete"
        assert r21[3] == "red_blackswan"

        # 3. 18 只标的在最新日全覆盖（含消费电子 159732.SZ 与红利 510880.SH）
        latest_dt = db.conn.execute("SELECT MAX(trade_date) FROM calc_sector_radar_daily").fetchone()[0]
        latest_codes = {
            r[0]
            for r in db.conn.execute(
                "SELECT thscode FROM calc_sector_radar_daily WHERE trade_date = ?", [latest_dt]
            ).fetchall()
        }
        assert len(latest_codes) == 18
        assert "159732.SZ" in latest_codes
        assert "510880.SH" in latest_codes

    # 4. FastAPI 接口测试（含历史回看、单只详情、404、防密钥与防黑话）
    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(tmp_path / "bruce_serve.duckdb"))
    cfg = load_config(project_root=PROJECT_ROOT)
    publish_serving_snapshot(cfg.bruce_duckdb_path, cfg.serve_duckdb_path, checkpoint=False)

    client = TestClient(create_app(cfg))
    r_main = client.get("/api/v1/sector-radar")
    assert r_main.status_code == 200
    body = r_main.json()
    assert body["has_data"] is True
    assert len(body["etfs"]) == 18
    assert body["summary_counts"]["total"] == 18
    sc = body["summary_counts"]
    assert "pullback_release" in sc
    assert "low_crowd_uptrend" in sc
    assert (
        sc["red_blackswan"]
        + sc["red_crowd"]
        + sc["orange_crowd"]
        + sc["yellow"]
        + sc["pullback_release"]
        + sc["low_crowd_uptrend"]
        + sc["green"]
        == sc["total"]
    )
    assert len(body["decliner_top50"]) >= 20

    # 黄金回归锚点 3：515880.SH 2026-12-22（-7.09% 大跌释压，归入 pullback_release；且 weak_bear 下绝不误触发低拥挤走强）
    r22 = client.get("/api/v1/sector-radar?date=2026-12-22")
    assert r22.status_code == 200
    body22 = r22.json()
    if body22["report_date"] == "2026-12-22":
        e515_22 = next(x for x in body22["etfs"] if x["thscode"] == "515880.SH")
        assert e515_22["alert_level"] == "pullback_release"
        assert e515_22["alert_label"] == "回调释压"
        assert body22["summary_counts"]["low_crowd_uptrend"] == 0

    # 历史截点回看（2026-12-16）
    r_hist = client.get("/api/v1/sector-radar?date=2026-12-16")
    assert r_hist.status_code == 200
    h_body = r_hist.json()
    assert h_body["report_date"] == "2026-12-16"
    assert h_body["is_historical"] is True
    e515 = next(x for x in h_body["etfs"] if x["thscode"] == "515880.SH")
    assert e515["alert_level"] == "red_crowd"

    # 单只详情（60日时序 + 零前视前十重仓）
    r_det = client.get("/api/v1/sector-radar/515880.SH?days=60")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["found"] is True
    assert len(det["history"]["dates"]) == 60
    assert len(det["holdings"]) >= 8
    assert all(h["effective_date"] <= det["report_date"] for h in det["holdings"])

    # 盘前终审已完成的行绝不应残留“需重点跟踪晚间份额与明早两融验证”
    for row in body["etfs"]:
        if row["data_completeness"] == "full_complete":
            assert "需重点跟踪晚间份额与明早两融验证" not in row["rationale"]
            assert row["alert_label"] != "盘后重点盯防"

    assert client.get("/api/v1/sector-radar/999999.SH").status_code == 404

    # 零密钥泄露校验
    dumped = json.dumps([body, det], ensure_ascii=False)
    secret = cfg.load_api_key().get_secret_value()
    assert not contains_secret_leak(dumped, (secret,))
