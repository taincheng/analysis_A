"""同花顺 Node 24 CLI 封装器。

严格职责边界：
- 仅负责调用 `hithink-finance` 的 `data status` / `data validate` / `data sync`；
- 在子进程环境变量中强制将 Node 24 `bin` 目录置于 PATH 首位，避免落入系统默认 Node 20；
- 绝不在参数或输出日志中泄露 API Key。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bruce_observer.config import AppConfig, sanitize_text


@dataclass(frozen=True)
class CliCommandResult:
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class HithinkCliAdapter:
    """包装本地已安装的 `hithink-finance` Node 24 CLI。"""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._node_bin = config.node24_bin_dir
        self._cli_bin = config.hithink_cli_bin

    @property
    def cli_path(self) -> Path:
        return self._cli_bin

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        node_dir = str(self._node_bin)
        current_path = env.get("PATH", "")
        parts = [p for p in current_path.split(os.pathsep) if p and p != node_dir]
        env["PATH"] = os.pathsep.join([node_dir, *parts])
        # 确保不把敏感 key 经由无关环境变量额外注入日志
        return env

    def _run(self, args: list[str], timeout: float = 120.0) -> CliCommandResult:
        cmd = [str(self._cli_bin), *args]
        if not self._cli_bin.exists():
            return CliCommandResult(
                command=tuple(cmd),
                returncode=127,
                stdout="",
                stderr=f"未找到 hithink-finance 可执行文件: {self._cli_bin}",
            )
        try:
            completed = subprocess.run(
                cmd,
                env=self._build_env(),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return CliCommandResult(
                command=tuple(cmd),
                returncode=completed.returncode,
                stdout=sanitize_text(completed.stdout.strip()),
                stderr=sanitize_text(completed.stderr.strip()),
            )
        except subprocess.TimeoutExpired:
            return CliCommandResult(
                command=tuple(cmd),
                returncode=124,
                stdout="",
                stderr=f"命令执行超时（>{timeout}s）",
            )
        except OSError as exc:
            return CliCommandResult(
                command=tuple(cmd),
                returncode=1,
                stdout="",
                stderr=sanitize_text(str(exc)),
            )

    def get_version(self) -> CliCommandResult:
        return self._run(["--version"], timeout=15.0)

    def data_status(self) -> CliCommandResult:
        return self._run(["data", "status"], timeout=30.0)

    def data_validate(self) -> CliCommandResult:
        return self._run(["data", "validate"], timeout=120.0)

    def data_sync(self, timeout: float = 600.0) -> CliCommandResult:
        return self._run(["data", "sync"], timeout=timeout)

    def run_json(
        self,
        args: list[str],
        *,
        timeout: float = 45.0,
        retries: int = 2,
    ) -> dict[str, Any]:
        """以 `--format json` 调用同花顺 CLI 子命令并解析返回字典（自动脱敏与重试）。"""
        full_args = list(args)
        if "--format" not in full_args:
            full_args.extend(["--format", "json"])
        last_err = ""
        for attempt in range(max(1, retries + 1)):
            res = self._run(full_args, timeout=timeout)
            if res.ok and res.stdout:
                try:
                    parsed = json.loads(res.stdout)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError as exc:
                    last_err = sanitize_text(f"JSON解析失败: {exc}")
            else:
                last_err = res.stderr or f"returncode={res.returncode}"
            if attempt < retries:
                time.sleep(0.7 * (attempt + 1))
        return {"ok": False, "error": last_err}
