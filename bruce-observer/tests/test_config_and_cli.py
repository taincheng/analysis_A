"""Slice 1.1 配置加载与凭据零泄露单测。"""

from __future__ import annotations

import os
import re
from pathlib import Path

from typer.testing import CliRunner

from bruce_observer.cli import app
from bruce_observer.config import (
    REDACTED_PLACEHOLDER,
    SecretStr,
    contains_secret_leak,
    load_config,
    sanitize_text,
)


def test_secret_str_never_exposes_value() -> None:
    raw = "sk-fuyao-supersecret1234567890"
    sec = SecretStr(raw)
    assert sec.is_set()
    assert sec.get_secret_value() == raw
    assert raw not in repr(sec)
    assert raw not in str(sec)
    assert REDACTED_PLACEHOLDER in repr(sec)
    assert str(sec) == REDACTED_PLACEHOLDER
    assert not hasattr(sec, "load_web_password")
    assert not hasattr(sec, "load_web_session_secret")


def test_sanitize_and_leak_detection() -> None:
    fake_key = "sk-fuyao-abcdef1234567890"
    sample = f"Authorization failed for {fake_key} and HITHINK_FINANCE_API_KEY={fake_key}"
    assert contains_secret_leak(sample, (fake_key,))
    cleaned = sanitize_text(sample, (fake_key,))
    assert fake_key not in cleaned
    assert not contains_secret_leak(cleaned, (fake_key,))


def test_credentials_env_loading_and_permission_check(tmp_path: Path) -> None:
    fake_key = "sk-fuyao-testkey9988776655"
    cred_file = tmp_path / "credentials.env"
    cred_file.write_text(f"# comment\nHITHINK_FINANCE_API_KEY={fake_key}\n", encoding="utf-8")
    os.chmod(cred_file, 0o600)

    cfg = load_config()
    cfg_custom = type(cfg)(**{**cfg.__dict__, "credentials_env_path": cred_file})
    status = cfg_custom.check_credentials_file()
    assert status.exists
    assert status.mode_octal == "0600"
    assert status.is_secure_mode
    assert status.key_present
    assert fake_key not in repr(cfg_custom)
    assert fake_key not in str(cfg_custom)
    assert cfg_custom.load_api_key().get_secret_value() == fake_key

    # 权限过宽必须被拒绝
    os.chmod(cred_file, 0o644)
    insecure = cfg_custom.check_credentials_file()
    assert insecure.mode_octal == "0644"
    assert not insecure.is_secure_mode


def test_doctor_command_zero_secret_leak() -> None:
    cfg = load_config()
    secret_val = cfg.load_api_key().get_secret_value()
    runner = CliRunner()
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "PASS" in result.output
    assert "READ_ONLY 连通" in result.output
    m_cnt = re.search(r"([\d,]+)\s*只标的", result.output)
    assert m_cnt is not None, result.output
    assert int(m_cnt.group(1).replace(",", "")) >= 5000
    assert not contains_secret_leak(result.output, (secret_val,))
    # 严禁泄露哪怕 6 位片段
    assert secret_val[:8] not in result.output
    assert secret_val[-6:] not in result.output
