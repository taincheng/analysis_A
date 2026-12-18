"""Slice 1.6 单文件离线 HTML 看板安全、合规与视觉结构契约单测。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from bruce_observer.config import contains_secret_leak, load_config
from bruce_observer.db import BruceDB
from bruce_observer.reporting.html_dashboard import _assert_dashboard_safe, build_offline_dashboard


def test_offline_dashboard_contract_zero_cdn_and_zero_leak(tmp_path: Path) -> None:
    cfg = load_config()
    with BruceDB(cfg, attach_market=False, auto_migrate=False, read_only=True) as db:
        res = build_offline_dashboard(db, cfg, output_dir=tmp_path)

    assert res.output_path.exists()
    assert res.output_path.name.startswith("bruce_dashboard_")
    assert res.output_path.suffix == ".html"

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

    # 4. 三层视觉隔离与禁打分/防共线重复计数契约
    assert "N/A（Phase 2 待接入）" in html
    assert "仅观察（覆盖不足）" in html
    assert "1 / 6" in html
    assert "合并计 1 个独立维度" in html
    assert "Volume PCR" in html and "OI PCR" in html
    assert "IO" in html and "510300O" in html and "510500O" in html
    assert "<svg" in html


def test_dashboard_security_guard_blocks_leaks_and_cdn() -> None:
    cfg = load_config()
    good_base = "同花顺金融数据 API 状态描述 ≠ 择时指令 不构成任何投资建议"

    with pytest.raises(RuntimeError, match="API Key"):
        _assert_dashboard_safe(good_base + " sk-fuyao-leaktest123456", cfg)

    with pytest.raises(RuntimeError, match="外部网络资源"):
        _assert_dashboard_safe(good_base + '<script src="https://cdn.example.com/chart.js"></script>', cfg)
