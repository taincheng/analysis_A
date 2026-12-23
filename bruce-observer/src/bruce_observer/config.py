"""非敏感配置加载与同花顺凭据安全读取模块。

安全红线：
- 同花顺 API Key 仅在运行时从用户级 credentials.env (0600) 读取；
- 严禁在 repr / str / 日志 / 异常 / HTML 中输出任何明文 Key 或其片段。
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 凭据泄露检测正则（用于输出与 HTML 防护断言）
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-fuyao-[A-Za-z0-9_\-]{6,}", re.IGNORECASE),
    re.compile(r"HITHINK_FINANCE_API_KEY\s*=\s*\S+", re.IGNORECASE),
)

REDACTED_PLACEHOLDER = "<REDACTED>"


class SecretStr:
    """不可打印、不可意外泄露的密钥包装对象。"""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        """仅在底层 HTTP Header 注入时显式调用。"""
        return self._value

    def is_set(self) -> bool:
        return bool(self._value and self._value.strip())

    def __repr__(self) -> str:
        return f"SecretStr({REDACTED_PLACEHOLDER!r})"

    def __str__(self) -> str:
        return REDACTED_PLACEHOLDER

    def __bool__(self) -> bool:
        return self.is_set()

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SecretStr):
            return self._value == other._value
        return False


def sanitize_text(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """对任意文本做脱敏处理，清除已知密钥模式与指定明文。"""
    cleaned = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, REDACTED_PLACEHOLDER)
    for pattern in SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED_PLACEHOLDER, cleaned)
    return cleaned


def contains_secret_leak(text: str, extra_secrets: tuple[str, ...] = ()) -> bool:
    """检查文本是否包含任何疑似 API Key 泄露。"""
    for secret in extra_secrets:
        if secret and len(secret) >= 6 and secret in text:
            return True
    return any(pattern.search(text) is not None for pattern in SECRET_PATTERNS)


def detect_project_root() -> Path:
    """定位 bruce-observer 项目根目录。"""
    env_root = os.environ.get("BRUCE_OBSERVER_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    # src/bruce_observer/config.py -> parents[2] == bruce-observer/
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "config" / "settings.toml").exists():
        return candidate
    cwd = Path.cwd().resolve()
    if (cwd / "config" / "settings.toml").exists():
        return cwd
    return candidate


def _resolve_path(raw: str, project_root: Path) -> Path:
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    return (project_root / p).resolve()


@dataclass(frozen=True)
class CredentialsStatus:
    """credentials.env 安全巡检结果（不含任何 Key 明文或片段）。"""

    path: Path
    exists: bool
    mode_octal: str | None
    is_secure_mode: bool
    key_present: bool
    error: str | None = None


@dataclass(frozen=True)
class ApiSettings:
    base_url: str = "https://fuyao.aicubes.cn"
    timeout_seconds: float = 30.0
    max_qps: float = 2.0
    max_retries: int = 5
    backoff_base_seconds: float = 1.5
    backoff_max_seconds: float = 30.0
    cache_ttl_hours: int = 24


@dataclass(frozen=True)
class L1Settings:
    pe_pct_min_coverage_ratio: float = 0.80
    pe_carry_days: int = 45
    daily_carry_days: int = 14
    cn10y_trend_window: int = 60
    cn10y_trend_flat_bp: float = 10.0
    dr007_avg_window: int = 20
    corridor_touch_buffer_bp: float = 5.0
    hibor_zscore_window: int = 60
    hibor_spike_zscore: float = 2.5
    fx_deep_inversion_bp: float = -180.0
    fx_hibor_loose_max_pct: float = 3.0


@dataclass(frozen=True)
class L2Settings:
    valuation_high_pct: float = 0.70
    valuation_low_pct: float = 0.30
    erp_window_years: int = 10
    erp_band_sigma: float = 2.0
    erp_min_coverage_ratio: float = 0.80
    national_team_change_threshold_pct: float = 1.0
    national_team_min_consecutive_quarters: int = 2
    national_team_coverage_drop_ratio: float = 0.60
    etf_smooth_short_window: int = 5
    etf_smooth_long_window: int = 20
    etf_band_sigma: float = 1.5
    etf_min_band_history_days: int = 20
    etf_split_ratio_tol: float = 0.02
    etf_jump_anomaly_threshold: float = 0.35
    hk_ma_short: int = 60
    hk_ma_long: int = 120
    hk_breakout_window: int = 60


@dataclass(frozen=True)
class L3Settings:
    flat_rel_tol: float = 1e-9
    vol_ratio_windows: tuple[int, ...] = (5, 20, 60)
    default_universes: tuple[str, ...] = ("all_a", "sh_sz")


@dataclass(frozen=True)
class FuturesSettings:
    target_variety: str = "IF"
    spot_index_code: str = "000300.SH"
    dividend_months: tuple[int, ...] = (5, 6, 7, 8)
    near_expiry_days: int = 5


@dataclass(frozen=True)
class OptionsSettings:
    target_varieties: tuple[str, ...] = ("IO", "510300O", "510500O")
    coverage_warn_threshold: float = 0.95
    expiry_week_days: int = 5


@dataclass(frozen=True)
class SectorRadarSettings:
    crowd_z_orange: float = 1.0
    crowd_z_red: float = 1.3
    vr20_thresh: float = 1.5
    sh5d_pct_thresh: float = 2.0
    sh5d_z_thresh: float = 0.8
    prem_chg_thresh: float = 0.15
    rz_bal_z_thresh: float = 1.0
    split_jump_thresh: float = 0.25
    anomaly_jump_thresh: float = 0.30
    pullback_ret_thresh: float = -3.0
    pullback_combo_ret_thresh: float = -2.0
    pullback_combo_fall50_cnt: int = 3
    uptrend_crowd_z_max: float = 0.4
    uptrend_rz_bal_z_max: float = 0.3
    uptrend_top2_wret_min: float = 0.5
    cold_crowd_z_thresh: float = -1.0


@dataclass(frozen=True)
class WebSettings:
    host: str = "127.0.0.1"
    port: int = 8000
    session_ttl_hours: int = 168
    cookie_secure: bool = False
    allow_manual_sync: bool = True
    auto_schedule_enabled: bool = True
    static_dir: Path = Path("web/dist")


@dataclass(frozen=True)
class AppConfig:
    """Bruce Observer 运行时配置对象（绝不泄露任何密钥）。"""

    project_root: Path
    settings_path: Path
    market_duckdb_path: Path
    bruce_duckdb_path: Path
    cache_dir: Path
    output_dir: Path
    migrations_dir: Path
    queries_dir: Path
    credentials_env_path: Path
    node24_bin_dir: Path
    hithink_cli_bin: Path
    serve_duckdb_path: Path = Path("data/bruce_serve.duckdb")
    policy_anchors_path: Path = Path("config/policy_rate_anchors.yaml")
    etf_pool_path: Path = Path("config/etf_pool_19.yaml")
    sector_etf_pool_path: Path = Path("config/sector_etf_pool.yaml")
    timezone: str = "Asia/Shanghai"
    api: ApiSettings = field(default_factory=ApiSettings)
    l1: L1Settings = field(default_factory=L1Settings)
    l2: L2Settings = field(default_factory=L2Settings)
    l3: L3Settings = field(default_factory=L3Settings)
    futures: FuturesSettings = field(default_factory=FuturesSettings)
    options: OptionsSettings = field(default_factory=OptionsSettings)
    sector_radar: SectorRadarSettings = field(default_factory=SectorRadarSettings)
    web: WebSettings = field(default_factory=WebSettings)
    _api_key_cache: SecretStr | None = field(default=None, repr=False, compare=False)

    def check_credentials_file(self) -> CredentialsStatus:
        """检查 credentials.env 是否存在、权限是否为 0600 且包含有效 Key。"""
        p = self.credentials_env_path
        if not p.exists():
            return CredentialsStatus(
                path=p,
                exists=False,
                mode_octal=None,
                is_secure_mode=False,
                key_present=False,
                error="凭据文件不存在",
            )
        try:
            st = p.stat()
            perm_bits = stat.S_IMODE(st.st_mode)
            mode_octal = f"{perm_bits:04o}"
            # 允许 0600 或 0400（仅文件所有者可读）
            is_secure = (perm_bits & 0o077) == 0
            secret = _parse_api_key_from_env_file(p)
            key_present = secret.is_set()
            err = None
            if not is_secure:
                err = f"权限过宽 ({mode_octal})，建议 chmod 600"
            elif not key_present:
                err = "文件中未找到非空的 HITHINK_FINANCE_API_KEY"
            return CredentialsStatus(
                path=p,
                exists=True,
                mode_octal=mode_octal,
                is_secure_mode=is_secure,
                key_present=key_present,
                error=err,
            )
        except OSError as exc:
            return CredentialsStatus(
                path=p,
                exists=True,
                mode_octal=None,
                is_secure_mode=False,
                key_present=False,
                error=f"读取凭据文件失败: {type(exc).__name__}",
            )

    def load_api_key(self) -> SecretStr:
        """按安全契约加载同花顺 REST API Key（优先 credentials.env，其次环境变量）。"""
        if self._api_key_cache is not None and self._api_key_cache.is_set():
            return self._api_key_cache
        if self.credentials_env_path.exists():
            secret = _parse_api_key_from_env_file(self.credentials_env_path)
            if secret.is_set():
                return secret
        env_key = os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()
        if env_key:
            return SecretStr(env_key)
        raise RuntimeError(
            f"未找到同花顺 API Key：请检查 {self.credentials_env_path} 或环境变量 HITHINK_FINANCE_API_KEY"
        )

    def load_web_password(self) -> SecretStr | None:
        """读取 Web 看板访问口令（未设置表示本地开发免登录模式）。"""
        raw = os.environ.get("BRUCE_WEB_PASSWORD", "").strip()
        return SecretStr(raw) if raw else None

    def load_web_session_secret(self) -> SecretStr:
        """读取或派生会话签名密钥（严禁打印或写入日志）。"""
        raw = os.environ.get("BRUCE_WEB_SESSION_SECRET", "").strip()
        if raw:
            return SecretStr(raw)
        pwd = self.load_web_password()
        if pwd is not None:
            import hashlib

            derived = hashlib.sha256(f"bruce-observer-session::{pwd.get_secret_value()}".encode("utf-8")).hexdigest()
            return SecretStr(derived)
        return SecretStr("bruce-local-dev-ephemeral-session-key")

    def __repr__(self) -> str:
        return (
            f"AppConfig(project_root={self.project_root}, "
            f"bruce_duckdb_path={self.bruce_duckdb_path}, "
            f"market_duckdb_path={self.market_duckdb_path}, "
            f"api_base_url={self.api.base_url!r}, api_key={REDACTED_PLACEHOLDER!r})"
        )

    __str__ = __repr__


def _parse_api_key_from_env_file(path: Path) -> SecretStr:
    """解析 KEY=VALUE 格式的 credentials.env，去除可选首尾引号。"""
    content = path.read_text(encoding="utf-8")
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == "HITHINK_FINANCE_API_KEY":
            val = v.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1].strip()
            return SecretStr(val)
    return SecretStr("")


def load_config(
    settings_path: Path | str | None = None,
    project_root: Path | str | None = None,
) -> AppConfig:
    """加载 config/settings.toml 并构建 AppConfig。"""
    root = Path(project_root).expanduser().resolve() if project_root else detect_project_root()
    cfg_path = (
        Path(settings_path).expanduser().resolve()
        if settings_path
        else (root / "config" / "settings.toml").resolve()
    )

    raw: dict[str, Any] = {}
    if cfg_path.exists():
        with cfg_path.open("rb") as fh:
            raw = tomllib.load(fh)

    paths = raw.get("paths", {})
    api_raw = raw.get("api", {})
    l1_raw = raw.get("l1", {})
    l2_raw = raw.get("l2", {})
    l3_raw = raw.get("l3", {})
    fut_raw = raw.get("futures", {})
    opt_raw = raw.get("options", {})
    sr_raw = raw.get("sector_radar", {})
    web_raw = raw.get("web", {})
    tz_raw = raw.get("timezone", {})

    market_db_str = os.environ.get(
        "BRUCE_MARKET_DUCKDB",
        paths.get(
            "market_duckdb",
            "/Users/zhangtc/Library/Application Support/hithink-finance/data/market.duckdb",
        ),
    )
    bruce_db_str = os.environ.get("BRUCE_DUCKDB", paths.get("bruce_duckdb", "data/bruce.duckdb"))
    serve_db_str = os.environ.get("BRUCE_SERVE_DUCKDB", paths.get("serve_duckdb", "data/bruce_serve.duckdb"))
    cache_dir_str = os.environ.get("BRUCE_CACHE_DIR", paths.get("cache_dir", "data/cache"))
    output_dir_str = os.environ.get("BRUCE_OUTPUT_DIR", paths.get("output_dir", "output"))
    creds_str = os.environ.get(
        "BRUCE_CREDENTIALS_ENV",
        paths.get(
            "credentials_env",
            "/Users/zhangtc/Library/Application Support/hithink-finance/credentials.env",
        ),
    )

    node_bin_raw = os.environ.get(
        "BRUCE_NODE_BIN_DIR",
        paths.get("node24_bin_dir", "/Users/zhangtc/.nvm/versions/node/v24.22.2/bin"),
    )
    cli_bin_raw = os.environ.get(
        "BRUCE_HITHINK_CLI_BIN",
        paths.get(
            "hithink_cli_bin",
            "/Users/zhangtc/.nvm/versions/node/v24.22.2/bin/hithink-finance",
        ),
    )
    cli_bin_path = _resolve_path(cli_bin_raw, root)
    node_bin_path = _resolve_path(node_bin_raw, root)
    if not cli_bin_path.exists():
        found_cli = shutil.which("hithink-finance")
        if found_cli:
            cli_bin_path = Path(found_cli).resolve()
            if not node_bin_path.exists():
                node_bin_path = cli_bin_path.parent
    if not node_bin_path.exists():
        found_node = shutil.which("node")
        if found_node:
            node_bin_path = Path(found_node).resolve().parent

    web_host = os.environ.get("BRUCE_WEB_HOST", str(web_raw.get("host", "127.0.0.1")))
    web_port = int(os.environ.get("BRUCE_WEB_PORT", str(web_raw.get("port", 8000))))
    web_ttl = int(os.environ.get("BRUCE_WEB_SESSION_TTL_HOURS", str(web_raw.get("session_ttl_hours", 168))))
    web_secure_env = os.environ.get("BRUCE_WEB_COOKIE_SECURE")
    web_cookie_secure = (
        web_secure_env.strip().lower() in ("1", "true", "yes", "on")
        if web_secure_env is not None
        else bool(web_raw.get("cookie_secure", False))
    )
    web_sync_env = os.environ.get("BRUCE_WEB_ALLOW_SYNC")
    web_allow_sync = (
        web_sync_env.strip().lower() in ("1", "true", "yes", "on")
        if web_sync_env is not None
        else bool(web_raw.get("allow_manual_sync", True))
    )
    web_sched_env = os.environ.get("BRUCE_WEB_AUTO_SCHEDULE")
    web_auto_schedule = (
        web_sched_env.strip().lower() in ("1", "true", "yes", "on")
        if web_sched_env is not None
        else bool(web_raw.get("auto_schedule_enabled", True))
    )
    web_static_str = os.environ.get("BRUCE_WEB_STATIC_DIR", str(web_raw.get("static_dir", "web/dist")))

    return AppConfig(
        project_root=root,
        settings_path=cfg_path,
        market_duckdb_path=_resolve_path(market_db_str, root),
        bruce_duckdb_path=_resolve_path(bruce_db_str, root),
        serve_duckdb_path=_resolve_path(serve_db_str, root),
        cache_dir=_resolve_path(cache_dir_str, root),
        output_dir=_resolve_path(output_dir_str, root),
        migrations_dir=_resolve_path(paths.get("migrations_dir", "sql/migrations"), root),
        queries_dir=_resolve_path(paths.get("queries_dir", "sql/queries"), root),
        credentials_env_path=_resolve_path(creds_str, root),
        node24_bin_dir=node_bin_path,
        hithink_cli_bin=cli_bin_path,
        policy_anchors_path=_resolve_path(
            paths.get("policy_anchors", "config/policy_rate_anchors.yaml"),
            root,
        ),
        etf_pool_path=_resolve_path(
            paths.get("etf_pool_19", "config/etf_pool_19.yaml"),
            root,
        ),
        sector_etf_pool_path=_resolve_path(
            paths.get("sector_etf_pool", "config/sector_etf_pool.yaml"),
            root,
        ),
        timezone=str(tz_raw.get("name", "Asia/Shanghai")),
        api=ApiSettings(
            base_url=str(api_raw.get("base_url", "https://fuyao.aicubes.cn")).rstrip("/"),
            timeout_seconds=float(api_raw.get("timeout_seconds", 30.0)),
            max_qps=float(api_raw.get("max_qps", 2.0)),
            max_retries=int(api_raw.get("max_retries", 5)),
            backoff_base_seconds=float(api_raw.get("backoff_base_seconds", 1.5)),
            backoff_max_seconds=float(api_raw.get("backoff_max_seconds", 30.0)),
            cache_ttl_hours=int(api_raw.get("cache_ttl_hours", 24)),
        ),
        l1=L1Settings(
            pe_pct_min_coverage_ratio=float(l1_raw.get("pe_pct_min_coverage_ratio", 0.80)),
            pe_carry_days=int(l1_raw.get("pe_carry_days", 45)),
            daily_carry_days=int(l1_raw.get("daily_carry_days", 14)),
            cn10y_trend_window=int(l1_raw.get("cn10y_trend_window", 60)),
            cn10y_trend_flat_bp=float(l1_raw.get("cn10y_trend_flat_bp", 10.0)),
            dr007_avg_window=int(l1_raw.get("dr007_avg_window", 20)),
            corridor_touch_buffer_bp=float(l1_raw.get("corridor_touch_buffer_bp", 5.0)),
            hibor_zscore_window=int(l1_raw.get("hibor_zscore_window", 60)),
            hibor_spike_zscore=float(l1_raw.get("hibor_spike_zscore", 2.5)),
            fx_deep_inversion_bp=float(l1_raw.get("fx_deep_inversion_bp", -180.0)),
            fx_hibor_loose_max_pct=float(l1_raw.get("fx_hibor_loose_max_pct", 3.0)),
        ),
        l2=L2Settings(
            valuation_high_pct=float(l2_raw.get("valuation_high_pct", 0.70)),
            valuation_low_pct=float(l2_raw.get("valuation_low_pct", 0.30)),
            erp_window_years=int(l2_raw.get("erp_window_years", 10)),
            erp_band_sigma=float(l2_raw.get("erp_band_sigma", 2.0)),
            erp_min_coverage_ratio=float(l2_raw.get("erp_min_coverage_ratio", 0.80)),
            national_team_change_threshold_pct=float(l2_raw.get("national_team_change_threshold_pct", 1.0)),
            national_team_min_consecutive_quarters=int(l2_raw.get("national_team_min_consecutive_quarters", 2)),
            national_team_coverage_drop_ratio=float(l2_raw.get("national_team_coverage_drop_ratio", 0.60)),
            etf_smooth_short_window=int(l2_raw.get("etf_smooth_short_window", 5)),
            etf_smooth_long_window=int(l2_raw.get("etf_smooth_long_window", 20)),
            etf_band_sigma=float(l2_raw.get("etf_band_sigma", 1.5)),
            etf_min_band_history_days=int(l2_raw.get("etf_min_band_history_days", 20)),
            etf_split_ratio_tol=float(l2_raw.get("etf_split_ratio_tol", 0.02)),
            etf_jump_anomaly_threshold=float(l2_raw.get("etf_jump_anomaly_threshold", 0.35)),
            hk_ma_short=int(l2_raw.get("hk_ma_short", 60)),
            hk_ma_long=int(l2_raw.get("hk_ma_long", 120)),
            hk_breakout_window=int(l2_raw.get("hk_breakout_window", 60)),
        ),
        l3=L3Settings(
            flat_rel_tol=float(l3_raw.get("flat_rel_tol", 1e-9)),
            vol_ratio_windows=tuple(int(w) for w in l3_raw.get("vol_ratio_windows", [5, 20, 60])),
            default_universes=tuple(str(u) for u in l3_raw.get("default_universes", ["all_a", "sh_sz"])),
        ),
        futures=FuturesSettings(
            target_variety=str(fut_raw.get("target_variety", "IF")),
            spot_index_code=str(fut_raw.get("spot_index_code", "000300.SH")),
            dividend_months=tuple(int(m) for m in fut_raw.get("dividend_months", [5, 6, 7, 8])),
            near_expiry_days=int(fut_raw.get("near_expiry_days", 5)),
        ),
        options=OptionsSettings(
            target_varieties=tuple(str(v) for v in opt_raw.get("target_varieties", ["IO", "510300O", "510500O"])),
            coverage_warn_threshold=float(opt_raw.get("coverage_warn_threshold", 0.95)),
            expiry_week_days=int(opt_raw.get("expiry_week_days", 5)),
        ),
        sector_radar=SectorRadarSettings(
            crowd_z_orange=float(sr_raw.get("crowd_z_orange", 1.0)),
            crowd_z_red=float(sr_raw.get("crowd_z_red", 1.3)),
            vr20_thresh=float(sr_raw.get("vr20_thresh", 1.5)),
            sh5d_pct_thresh=float(sr_raw.get("sh5d_pct_thresh", 2.0)),
            sh5d_z_thresh=float(sr_raw.get("sh5d_z_thresh", 0.8)),
            prem_chg_thresh=float(sr_raw.get("prem_chg_thresh", 0.15)),
            rz_bal_z_thresh=float(sr_raw.get("rz_bal_z_thresh", 1.0)),
            split_jump_thresh=float(sr_raw.get("split_jump_thresh", 0.25)),
            anomaly_jump_thresh=float(sr_raw.get("anomaly_jump_thresh", 0.30)),
            pullback_ret_thresh=float(sr_raw.get("pullback_ret_thresh", -3.0)),
            pullback_combo_ret_thresh=float(sr_raw.get("pullback_combo_ret_thresh", -2.0)),
            pullback_combo_fall50_cnt=int(sr_raw.get("pullback_combo_fall50_cnt", 3)),
            uptrend_crowd_z_max=float(sr_raw.get("uptrend_crowd_z_max", 0.4)),
            uptrend_rz_bal_z_max=float(sr_raw.get("uptrend_rz_bal_z_max", 0.3)),
            uptrend_top2_wret_min=float(sr_raw.get("uptrend_top2_wret_min", 0.5)),
            cold_crowd_z_thresh=float(sr_raw.get("cold_crowd_z_thresh", -1.0)),
        ),
        web=WebSettings(
            host=web_host,
            port=web_port,
            session_ttl_hours=web_ttl,
            cookie_secure=web_cookie_secure,
            allow_manual_sync=web_allow_sync,
            auto_schedule_enabled=web_auto_schedule,
            static_dir=_resolve_path(web_static_str, root),
        ),
    )
