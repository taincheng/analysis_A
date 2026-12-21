"""Phase 1/2 单文件离线 HTML 看板安全、合规与三层视觉结构契约单测。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.reporting.html_dashboard import _assert_dashboard_safe, build_offline_dashboard

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_offline_dashboard_live_three_layers_zero_cdn_and_zero_leak(tmp_path: Path) -> None:
    cfg = load_config()
    with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
        res = build_offline_dashboard(db, cfg, output_dir=tmp_path)

    assert res.output_path.exists()
    assert res.output_path.name.startswith("bruce_dashboard_")
    assert res.output_path.suffix == ".html"
    assert res.l1_as_of is not None
    assert res.l2_valid_count == 6
    assert res.l2_span_days is not None and res.l2_span_days >= 0

    html = res.output_path.read_text(encoding="utf-8")

    # 1. 零外部 CDN / 网络依赖
    assert not re.search(r"<script[^>]+src\s*=\s*['\"]https?://", html, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href\s*=\s*['\"]https?://", html, re.IGNORECASE)
    assert "http://" not in html and "https://" not in html

    # 2. 凭据零泄露
    secret = cfg.load_api_key().get_secret_value()
    assert not contains_secret_leak(html, (secret,))
    assert secret[:8] not in html
    assert secret[-6:] not in html

    # 3. 品牌署名与免责声明
    assert "同花顺金融数据 API" in html
    assert "状态描述 ≠ 择时指令" in html
    assert "不构成任何投资建议" in html

    # 4. 完整三层视觉呈现：L1 环境层 + L2 禁打分 6/6 体检表与四句话审计 + L3 合并单维 & PCR 隔离
    assert "DR007 相对动态政策利率锚" in html
    assert "6 / 6" in html
    assert "股债利差 ERP" in html
    assert "四句话标准审计记录区块" in html
    assert "合并计 1 个独立维度" in html
    assert "Volume PCR" in html and "OI PCR" in html
    assert "IO" in html and "510300O" in html and "510500O" in html
    assert "<svg" in html


def test_offline_dashboard_empty_db_graceful_fallback(tmp_path: Path) -> None:
    """在无 L1/L2 数据的空库上渲染时应优雅降级为 0/6 仅观察，绝不崩溃或伪造数据。"""
    cfg = load_config(project_root=PROJECT_ROOT)
    with BruceDB(
        cfg,
        bruce_db_path=tmp_path / "empty_dash.duckdb",
        attach_market=False,
        auto_migrate=True,
    ) as db:
        res = build_offline_dashboard(db, cfg, output_dir=tmp_path / "out")

    assert res.l1_as_of is None
    assert res.l2_valid_count == 0
    assert res.l2_consensus == "仅观察(覆盖不足)"
    html = res.output_path.read_text(encoding="utf-8")
    assert "仅观察(覆盖不足)" in html
    assert "0 / 6" in html
    assert "http://" not in html and "https://" not in html


def test_dashboard_security_guard_blocks_leaks_and_cdn() -> None:
    cfg = load_config()
    good_base = "同花顺金融数据 API 状态描述 ≠ 择时指令 不构成任何投资建议"

    with pytest.raises(RuntimeError, match="API Key"):
        _assert_dashboard_safe(good_base + " sk-fuyao-leaktest123456", cfg)

    with pytest.raises(RuntimeError, match="外部网络资源"):
        _assert_dashboard_safe(good_base + '<script src="https://cdn.example.com/chart.js"></script>', cfg)
