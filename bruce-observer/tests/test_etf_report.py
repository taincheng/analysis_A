"""19 只宽基 ETF 资金流向固定报表、过期标的隔离及导出接口测试。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.reporting.cockpit_analytics import compute_etf_family_flows
from bruce_observer.reporting.etf_report import (
    compute_etf_flow_report,
    export_etf_report_files,
    render_etf_report_csv,
    render_etf_report_markdown,
)
from bruce_observer.web.app import create_app


def _seed_sample_etf_db(db_path: Path) -> None:
    cfg = load_config()
    with BruceDB(cfg, bruce_db_path=db_path, attach_market=False, auto_migrate=True) as db:
        db.conn.executemany(
            """
            INSERT INTO ref_etf_pool (thscode, name, index_family, weight, is_active, calibrated_version)
            VALUES (?, ?, ?, ?, TRUE, 'test_v1')
            """,
            [
                ("510300.SH", "华泰柏瑞沪深300ETF", "hs300", 0.40),
                ("588080.SH", "易方达科创50ETF", "star50", 0.30),
                ("159922.SZ", "嘉实中证500ETF", "csi500", 0.20),
                ("510100.SH", "易方达上证50ETF", "sse50", 0.10),
            ],
        )

        # 生成 25 个工作日序列（2026-11-16 ~ 2026-12-18）
        days: list[date] = []
        d = date(2026, 11, 16)
        while d <= date(2026, 12, 18):
            if d.weekday() < 5:
                days.append(d)
            d += timedelta(days=1)

        share_rows = []
        price_rows = []
        for idx, td in enumerate(days):
            # 1) 510300.SH: 每日稳定净申购 +1 亿份，收盘价 4.0 元 → 每日 +4 亿
            sh300 = (100.0 + idx * 1.0) * 1e8
            share_rows.append(("510300.SH", td, sh300, 1.0, sh300, None, False, None, "test"))
            price_rows.append(("510300.SH", td, 4.0, 4.0, 4.0, 4.0, 1e8, 4e8, "forward", "同花顺金融数据 API"))

            # 2) 588080.SH: 每日净申购 +2 亿份，收盘价 1.5 元 → 每日 +3 亿；第 15 天有联接转换跳变需剔除
            if idx < 15:
                sh588 = (50.0 + idx * 2.0) * 1e8
                anom, reason = False, None
            elif idx == 15:
                sh588 = (50.0 + idx * 2.0 + 30.0) * 1e8
                anom, reason = True, "feeder_conversion_jump"
            else:
                sh588 = (50.0 + idx * 2.0 + 30.0) * 1e8
                anom, reason = False, None
            share_rows.append(("588080.SH", td, sh588, 1.0, sh588, None, anom, reason, "test"))
            price_rows.append(("588080.SH", td, 1.5, 1.5, 1.5, 1.5, 1e8, 1.5e8, "forward", "同花顺金融数据 API"))

            # 3) 159922.SZ: 第 18 天 2:1 拆分（fac 1.0 -> 0.5），每日实际净赎回 -0.5 亿份（拆后），前复权价 2.0 → 每日 -1 亿
            eff_post = (40.0 - idx * 0.5) * 1e8
            if idx < 18:
                raw_sh = eff_post * 0.5
                fac = 1.0
                adj = raw_sh * fac
                anom, reason = False, None
            elif idx == 18:
                raw_sh = eff_post
                fac = 0.5
                adj = raw_sh * fac
                anom, reason = True, "split_event(explicit_factor=0.5)"
            else:
                raw_sh = eff_post
                fac = 0.5
                adj = raw_sh * fac
                anom, reason = False, None
            share_rows.append(("159922.SZ", td, raw_sh, fac, adj, 2.0, anom, reason, "test"))
            price_rows.append(("159922.SZ", td, 2.0, 2.0, 2.0, 2.0, 1e8, 2e8, "forward", "同花顺金融数据 API"))

        # 4) 510100.SH: 停留在 2026-10-15 ~ 2026-10-16（远超 7 天滞后，应被隔离）
        for td, sh in [(date(2026, 10, 15), 10.0e8), (date(2026, 10, 16), 9.0e8)]:
            share_rows.append(("510100.SH", td, sh, 1.0, sh, None, False, None, "test"))

        db.conn.executemany(
            """
            INSERT INTO raw_etf_shares_daily (
                thscode, trade_date, raw_shares, split_adj_factor, adjusted_shares,
                nav, is_anomaly_flagged, anomaly_reason, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            share_rows,
        )
        db.conn.executemany(
            """
            INSERT INTO raw_etf_prices_daily (
                thscode, trade_date, open, high, low, close, volume, turnover, adjust_mode, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            price_rows,
        )


def test_etf_flow_report_math_staleness_and_exports(tmp_path: Path) -> None:
    db_path = tmp_path / "etf_rep.duckdb"
    _seed_sample_etf_db(db_path)
    cfg = load_config()

    with BruceDB(cfg, bruce_db_path=db_path, read_only=True, attach_market=False, auto_migrate=False) as db:
        # 1. 验证板块汇总自动隔离过期标的（510100.SH 不应混入 sse50）
        fams_plain = compute_etf_family_flows(db)
        assert all(f["family"] != "sse50" for f in fams_plain)

        # 2. 验证固定报表计算：按近 5 日估算金额排序
        rep = compute_etf_flow_report(db, sort_by="flow_5d")
        assert rep["as_of_date"] == "2026-12-18"
        assert rep["has_price_data"] is True
        assert rep["totals"]["fresh_count"] == 3
        assert rep["totals"]["stale_count"] == 1

        by_code = {m["thscode"]: m for m in rep["members"]}
        # 510300: 每日 +4亿 → 1D=+4, 5D=+20, 20D=+80
        assert by_code["510300.SH"]["rank"] == 1
        assert by_code["510300.SH"]["flow_1d_yi"] == 4.0
        assert by_code["510300.SH"]["flow_5d_yi"] == 20.0
        assert by_code["510300.SH"]["flow_20d_yi"] == 80.0

        # 588080: 每日 +3亿，1D=+3, 5D=+15；20D 内有 1 天联接转换被剔除为 0 → 19*3 = +57亿
        assert by_code["588080.SH"]["rank"] == 2
        assert by_code["588080.SH"]["flow_5d_yi"] == 15.0
        assert by_code["588080.SH"]["flow_20d_yi"] == 57.0
        assert any("联接转换" in n for n in by_code["588080.SH"]["notes"])

        # 159922: 2:1 拆分不影响真实金额：每日 -1亿 → 5D=-5, 20D=-20
        assert by_code["159922.SZ"]["rank"] == 3
        assert by_code["159922.SZ"]["flow_5d_yi"] == -5.0
        assert by_code["159922.SZ"]["flow_20d_yi"] == -20.0
        assert any("拆分" in n for n in by_code["159922.SZ"]["notes"])

        # 510100: 停更隔离，置底且 rank=None
        assert by_code["510100.SH"]["is_stale"] is True
        assert by_code["510100.SH"]["rank"] is None
        assert rep["members"][-1]["thscode"] == "510100.SH"

        # 合计仅计入 3 只新鲜 ETF：5D = 20 + 15 - 5 = 30.0
        assert rep["totals"]["flow_5d_yi"] == 30.0
        assert rep["totals"]["inflow_count_5d"] == 2
        assert rep["totals"]["outflow_count_5d"] == 1

        # 3. 历史日期零未来函数校验
        rep_hist = compute_etf_flow_report(db, report_date=date(2026, 12, 4))
        assert rep_hist["as_of_date"] == "2026-12-04"
        assert all(
            (m["as_of_date"] or "") <= "2026-12-04"
            for m in rep_hist["members"]
            if m["as_of_date"]
        )

        # 4. 固定文件导出（Markdown + UTF-8 BOM CSV + latest）
        md = render_etf_report_markdown(rep)
        csv_txt = render_etf_report_csv(rep)
        assert "19 只宽基 ETF 资金流向固定报表" in md
        assert "同花顺金融数据 API" in md
        assert "状态描述 ≠ 择时指令" in md
        assert csv_txt.startswith("\ufeff排名,代码,名称")
        assert "510300.SH" in csv_txt

        out_dir = tmp_path / "out_reports"
        exported = export_etf_report_files(db, cfg, output_dir=out_dir)
        for p in exported["files"].values():
            assert p.exists() and p.stat().st_size > 100


def test_etf_report_web_endpoints(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "etf_web.duckdb"
    _seed_sample_etf_db(db_path)
    monkeypatch.delenv("BRUCE_WEB_PASSWORD", raising=False)
    monkeypatch.setenv("BRUCE_SERVE_DUCKDB", str(db_path))
    cfg = load_config()
    app = create_app(cfg)
    client = TestClient(app)

    r_json = client.get("/api/v1/reports/etf-flows?sort=flow_5d")
    assert r_json.status_code == 200
    body = r_json.json()
    assert body["totals"]["flow_5d_yi"] == 30.0
    assert "score" not in str(body).lower()

    r_md = client.get("/api/v1/reports/etf-flows.md?sort=flow_5d")
    assert r_md.status_code == 200
    assert "text/markdown" in r_md.headers["content-type"]
    assert "etf_flow_report_2026-12-18.md" in r_md.headers["content-disposition"]
    assert "华泰柏瑞沪深300ETF" in r_md.text

    r_csv = client.get("/api/v1/reports/etf-flows.csv?sort=rate_5d")
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "etf_flow_report_2026-12-18.csv" in r_csv.headers["content-disposition"]
    assert "510300.SH" in r_csv.text
