"""轻量级个人私密访问鉴权（HMAC-SHA256 签名 Cookie + 登录限流）。

行为说明：
- 本地开发若未设置环境变量 `BRUCE_WEB_PASSWORD`，默认免登录直接浏览；
- 部署到阿里云设置 `BRUCE_WEB_PASSWORD` 后，所有 `/api/v1/*` 业务接口均要求有效登录 Cookie；
- 绝不在日志、响应或报错中输出密码明文或签名密钥。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from bruce_observer.config import AppConfig

SESSION_COOKIE_NAME = "bruce_session"
_MAX_FAILS_PER_WINDOW = 8
_FAIL_WINDOW_SECONDS = 600


class SessionAuthManager:
    """无状态签名 Cookie 鉴权管理器（带内存防爆破限流）。"""

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._failed_attempts: dict[str, deque[float]] = defaultdict(deque)

    @property
    def is_enabled(self) -> bool:
        return self._cfg.load_web_password() is not None

    @property
    def ttl_seconds(self) -> int:
        return max(300, int(self._cfg.web.session_ttl_hours) * 3600)

    def _signing_key(self) -> bytes:
        return self._cfg.load_web_session_secret().get_secret_value().encode("utf-8")

    def is_rate_limited(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._failed_attempts[client_ip]
            while q and now - q[0] > _FAIL_WINDOW_SECONDS:
                q.popleft()
            return len(q) >= _MAX_FAILS_PER_WINDOW

    def record_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._failed_attempts[client_ip]
            while q and now - q[0] > _FAIL_WINDOW_SECONDS:
                q.popleft()
            q.append(now)

    def clear_failures(self, client_ip: str) -> None:
        with self._lock:
            self._failed_attempts.pop(client_ip, None)

    def verify_password(self, candidate: str) -> bool:
        pwd = self._cfg.load_web_password()
        if pwd is None:
            return True
        expected = pwd.get_secret_value().encode("utf-8")
        actual = (candidate or "").encode("utf-8")
        return hmac.compare_digest(expected, actual)

    def issue_token(self) -> str:
        exp = int(time.time()) + self.ttl_seconds
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_token(self, token: str | None) -> bool:
        if not self.is_enabled:
            return True
        if not token:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        payload = f"{exp_str}.{nonce}"
        expected_sig = hmac.new(self._signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected_sig)
