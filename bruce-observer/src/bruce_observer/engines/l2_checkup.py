"""L2 结构层禁打分体检表引擎与四句话自动失效状态机（Slice 2.4）。

核心架构红线（docs/ARCHITECTURE.md 第 1、5.3、7.2 节）：
1. 严禁打分制：体检表数据结构与落库快照中严禁存在任何 `score` / 数值加权打分字段，
   仅允许 4 个枚举状态（`偏高` / `中性` / `偏低` / `N/A`）；
2. 覆盖率门禁：`valid_count < 4`（低于 4/6）时，强制输出 `仅观察(覆盖不足)`，严禁下结论；
3. 一致性门禁：`valid_count >= 4` 且单一方向 `>= 4` 项才输出 `多数一致(偏高/中性/偏低)`，
   否则强制输出 `分歧`（如方法论 11 月中旬案例：`3 偏低 / 2 中性 / 1 偏高` → `分歧`）；
4. 横截面日期体检：并排记录 6 项数据截点，显式计算并暴露 `cross_section_span_days`（最大日期跨度）；
5. 四句话标准审计与自动失效状态机（`active` → `invalidated` / `expired`）：
   - 触发器 1：原状态 `分歧` 或 `仅观察(覆盖不足)`，新快照转为 `多数一致(...)`（或 `仅观察` 解锁覆盖率进入 `分歧`）；
   - 触发器 2：原状态 `多数一致(X)`，新快照同向项跌破 4 项（转为 `分歧`/`仅观察`）或反转为另一方向；
   - 触发器 3：原快照任一已评观察项因 `as_of_date` 更新导致其枚举评级发生跳变；
   - 触发器 4：当前日期超过最长观察期限 `horizon_days_max`（默认 180 天）→ `expired`。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_structure import VALID_L2_RATINGS

CANONICAL_L2_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("anchor_1_valuation", "锚一", "全市场估值位置（总市值/GDP & 等权 PE 分位）"),
    ("anchor_2_erp", "锚二", "股债利差（ERP 及 均值±2σ 轨道双因子拆解）"),
    ("anchor_3_national_team", "锚三", "稳定资金持仓（中央汇金 + 中证金融季报股数趋势）"),
    ("validator_1_if_basis", "验证一", "IF 股指期货年化基差率（贴水为正）"),
    ("validator_2_etf_flow", "验证二", "19 只宽基 ETF 份额变化速率（剔除拆分/分红）"),
    ("validator_3_hk_trend", "验证三", "恒生指数 & 恒生科技中期趋势（验证器非因果）"),
)

VALID_CONSENSUS_STATUSES: frozenset[str] = frozenset(
    {
        "仅观察(覆盖不足)",
        "多数一致(偏高)",
        "多数一致(中性)",
        "多数一致(偏低)",
        "分歧",
    }
)

# 季频披露项（存在法定季报披露周期滞后，应与日/周频项分开评估横截面异常错配）
QUARTERLY_L2_ITEM_KEYS: frozenset[str] = frozenset({"anchor_3_national_team"})
HIGH_FREQ_SPAN_CAUTION_DAYS: int = 7
HIGH_FREQ_SPAN_WARN_DAYS: int = 15
QUARTERLY_MAX_NORMAL_SPAN_DAYS: int = 150


@dataclass(frozen=True)
class CheckupItem:
    """L2 体检表单项记录（刻意不含任何 score 字段）。"""

    key: str
    role: str
    name: str
    rating: str
    as_of_date: date | None
    summary: str
    metric_value: str
    window: str

    def __post_init__(self) -> None:
        if self.rating not in VALID_L2_RATINGS:
            raise ValueError(f"非法 L2 评级枚举: {self.rating!r}，仅允许 {sorted(VALID_L2_RATINGS)}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "role": self.role,
            "name": self.name,
            "rating": self.rating,
            "as_of_date": self.as_of_date.isoformat() if self.as_of_date is not None else None,
            "summary": self.summary,
            "metric_value": self.metric_value,
            "window": self.window,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CheckupItem:
        for k in raw:
            if "score" in str(k).lower():
                raise ValueError(f"架构红线拦截：L2 体检项禁止包含打分字段 {k!r}")
        dt_raw = raw.get("as_of_date")
        parsed_dt = date.fromisoformat(str(dt_raw)) if dt_raw else None
        return cls(
            key=str(raw["key"]),
            role=str(raw["role"]),
            name=str(raw.get("name", raw["role"])),
            rating=str(raw["rating"]),
            as_of_date=parsed_dt,
            summary=str(raw.get("summary", "")),
            metric_value=str(raw.get("metric_value", "")),
            window=str(raw.get("window", "")),
        )


@dataclass(frozen=True)
class CheckupSnapshot:
    """L2 禁打分体检表快照（刻意不含任何数值打分字段）。"""

    snapshot_id: str
    checkup_date: date
    window_label: str
    valid_count: int
    high_count: int
    neutral_count: int
    low_count: int
    na_count: int
    min_item_as_of_date: date | None
    max_item_as_of_date: date | None
    cross_section_span_days: int | None
    consensus_status: str
    items: tuple[CheckupItem, ...]

    def items_json(self) -> str:
        payload = [it.to_dict() for it in self.items]
        serialized = json.dumps(payload, ensure_ascii=False)
        return serialized

    def item_map(self) -> dict[str, CheckupItem]:
        return {it.key: it for it in self.items}

    @property
    def high_freq_dates(self) -> list[date]:
        """剔除季频项（如锚三国家队季报）后的高频观察项有效数据截点列表。"""
        return [
            it.as_of_date
            for it in self.items
            if it.key not in QUARTERLY_L2_ITEM_KEYS
            and it.rating != "N/A"
            and it.as_of_date is not None
        ]

    @property
    def high_freq_min_date(self) -> date | None:
        dts = self.high_freq_dates
        return min(dts) if dts else None

    @property
    def high_freq_max_date(self) -> date | None:
        dts = self.high_freq_dates
        return max(dts) if dts else None

    @property
    def high_freq_span_days(self) -> int | None:
        """剔除季频锚三后，高频 5 项的横截面最大日期跨度（自然日）。"""
        dts = self.high_freq_dates
        if not dts:
            return None
        return (max(dts) - min(dts)).days

    @property
    def has_abnormal_cross_section_gap(self) -> bool:
        """判断是否存在异常截面错配（高频 5 项跨度 >= 15 天，或总跨度超季报 SLA 150 天）。"""
        hf = self.high_freq_span_days
        if hf is not None and hf >= HIGH_FREQ_SPAN_WARN_DAYS:
            return True
        if self.cross_section_span_days is not None and self.cross_section_span_days > QUARTERLY_MAX_NORMAL_SPAN_DAYS:
            return True
        return False

    @property
    def is_quarterly_lag_only(self) -> bool:
        """总跨度 >= 30 天但高频 5 项齐整（< 15 天），即跨度完全源于季报制度性披露滞后。"""
        hf = self.high_freq_span_days
        return (
            self.cross_section_span_days is not None
            and self.cross_section_span_days >= 30
            and hf is not None
            and hf < HIGH_FREQ_SPAN_WARN_DAYS
            and not self.has_abnormal_cross_section_gap
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "checkup_date": self.checkup_date.isoformat(),
            "window_label": self.window_label,
            "valid_count": self.valid_count,
            "high_count": self.high_count,
            "neutral_count": self.neutral_count,
            "low_count": self.low_count,
            "na_count": self.na_count,
            "min_item_as_of_date": self.min_item_as_of_date.isoformat() if self.min_item_as_of_date else None,
            "max_item_as_of_date": self.max_item_as_of_date.isoformat() if self.max_item_as_of_date else None,
            "cross_section_span_days": self.cross_section_span_days,
            "high_freq_span_days": self.high_freq_span_days,
            "is_quarterly_lag_only": self.is_quarterly_lag_only,
            "consensus_status": self.consensus_status,
            "items": [it.to_dict() for it in self.items],
        }


@dataclass(frozen=True)
class AuditRecord:
    """L2 四句话标准审计记录。"""

    record_id: str
    snapshot_id: str
    created_date: date
    horizon_days_min: int
    horizon_days_max: int
    sentence_1_status: str
    sentence_2_horizon: str
    sentence_3_evidence: str
    sentence_4_invalidation: str
    lifecycle_state: str  # active | invalidated | expired
    invalidated_at: datetime | None = None
    invalidation_reason: str | None = None
    superseded_by_record_id: str | None = None


@dataclass(frozen=True)
class InvalidationTransition:
    record_id: str
    previous_state: str
    new_state: str
    reason: str
    trigger_codes: tuple[str, ...]


@dataclass(frozen=True)
class CheckupRunResult:
    snapshot: CheckupSnapshot
    preview_sentences: tuple[str, str, str, str]
    transitions: tuple[InvalidationTransition, ...]
    committed_record: AuditRecord | None
    active_records: tuple[AuditRecord, ...]


# ----------------------------------------------------------------------
# 纯函数：体检表聚合判定、四句话协议生成与自动失效触发评估
# ----------------------------------------------------------------------


def evaluate_checkup_snapshot(
    items: list[CheckupItem] | tuple[CheckupItem, ...],
    checkup_date: date,
    *,
    window_label: str = "2-3个月",
    snapshot_id: str | None = None,
) -> CheckupSnapshot:
    """将 6 项结构层观察点汇总为禁打分体检表快照（严格执行 4/6 覆盖与 4/6 同向门禁）。"""
    if len(items) != 6:
        raise ValueError(f"L2 体检表必须严格包含 6 项（3 锚 + 3 验证），当前收到 {len(items)} 项")

    high_cnt = sum(1 for it in items if it.rating == "偏高")
    neutral_cnt = sum(1 for it in items if it.rating == "中性")
    low_cnt = sum(1 for it in items if it.rating == "偏低")
    na_cnt = sum(1 for it in items if it.rating == "N/A")
    valid_cnt = 6 - na_cnt

    valid_dates = [it.as_of_date for it in items if it.rating != "N/A" and it.as_of_date is not None]
    if valid_dates:
        min_dt: date | None = min(valid_dates)
        max_dt: date | None = max(valid_dates)
        span_days: int | None = (max_dt - min_dt).days
    else:
        min_dt = None
        max_dt = None
        span_days = None

    if valid_cnt < 4:
        consensus = "仅观察(覆盖不足)"
    elif high_cnt >= 4:
        consensus = "多数一致(偏高)"
    elif neutral_cnt >= 4:
        consensus = "多数一致(中性)"
    elif low_cnt >= 4:
        consensus = "多数一致(偏低)"
    else:
        consensus = "分歧"

    assert consensus in VALID_CONSENSUS_STATUSES
    snap_id = snapshot_id or f"l2snap_{checkup_date.strftime('%Y%m%d')}_{uuid.uuid4().hex[:8]}"
    return CheckupSnapshot(
        snapshot_id=snap_id,
        checkup_date=checkup_date,
        window_label=window_label,
        valid_count=valid_cnt,
        high_count=high_cnt,
        neutral_count=neutral_cnt,
        low_count=low_cnt,
        na_count=na_cnt,
        min_item_as_of_date=min_dt,
        max_item_as_of_date=max_dt,
        cross_section_span_days=span_days,
        consensus_status=consensus,
        items=tuple(items),
    )


def format_four_sentences(
    snapshot: CheckupSnapshot,
    *,
    horizon_days_min: int = 60,
    horizon_days_max: int = 180,
) -> tuple[str, str, str, str]:
    """按方法论标准四句话协议生成【状态】【期限】【依据】【失效条件】。"""
    if snapshot.consensus_status == "仅观察(覆盖不足)":
        s1 = (
            f"【状态】：当前为「仅观察(覆盖不足)」（有效项 {snapshot.valid_count}/6，低于 4/6 判定门槛，严禁下方向性结论；状态描述 ≠ 择时指令）。"
        )
    elif snapshot.consensus_status == "分歧":
        s1 = (
            f"【状态】：六项未形成多数一致（分歧状态，覆盖率 {snapshot.valid_count}/6；状态描述 ≠ 择时指令）。"
        )
    else:
        s1 = (
            f"【状态】：结构层形成「{snapshot.consensus_status}」（覆盖率 {snapshot.valid_count}/6，达 4 项及以上同向门槛；仅表位置区间，状态描述 ≠ 择时指令）。"
        )

    s2 = (
        f"【期限】：中期观察窗口 {snapshot.window_label}（{horizon_days_min}–{horizon_days_max} 个自然日，最长不超过半年，不预测点位、不代表长期立场）。"
    )

    na_part = f"、{snapshot.na_count} 项 N/A" if snapshot.na_count > 0 else ""
    if snapshot.min_item_as_of_date and snapshot.max_item_as_of_date and snapshot.cross_section_span_days is not None:
        hf_span = snapshot.high_freq_span_days
        if snapshot.has_abnormal_cross_section_gap:
            hf_part = f"高频5项跨度 {hf_span} 天，" if hf_span is not None else ""
            span_note = (
                f"横截面日期 {snapshot.min_item_as_of_date} ~ {snapshot.max_item_as_of_date}，"
                f"最大跨度 {snapshot.cross_section_span_days} 天（{hf_part}截面显著错配，需警惕滞后差异）"
            )
        elif snapshot.is_quarterly_lag_only:
            span_note = (
                f"横截面日期 {snapshot.min_item_as_of_date} ~ {snapshot.max_item_as_of_date}，"
                f"全6项最大跨度 {snapshot.cross_section_span_days} 天（含锚三季报制度性滞后；高频5项跨度 {hf_span} 天，核心截面齐整）"
            )
        else:
            span_note = (
                f"横截面日期 {snapshot.min_item_as_of_date} ~ {snapshot.max_item_as_of_date}，"
                f"最大跨度 {snapshot.cross_section_span_days} 天（截面较齐整）"
            )
    else:
        span_note = "横截面日期暂缺"

    brief_items = " / ".join(
        f"{it.role}:{it.rating}({it.as_of_date.isoformat() if it.as_of_date else 'N/A'})"
        for it in snapshot.items
    )
    s3 = (
        f"【依据】：{snapshot.low_count} 项偏低、{snapshot.neutral_count} 项中性、{snapshot.high_count} 项偏高{na_part}；"
        f"{span_note}；明细[{brief_items}]。"
    )

    if snapshot.consensus_status in ("仅观察(覆盖不足)", "分歧"):
        cond_1 = "新一轮数据更新补齐后出现 4 项及以上同向信号（转为多数一致）"
    else:
        cond_1 = f"新快照同向项跌破 4 项（由{snapshot.consensus_status}转为分歧/仅观察）或反转为另一方向"
    s4 = (
        f"【失效条件】：若①{cond_1}、②任一已评观察项因数据截点更新导致评级枚举跳变、"
        f"或③当前日期超过最长观察期限 {horizon_days_max} 天，则本份记录立即自动失效并须重做。"
    )
    return s1, s2, s3, s4


def evaluate_audit_invalidation(
    active_record: AuditRecord,
    old_snapshot: CheckupSnapshot,
    new_snapshot: CheckupSnapshot,
    *,
    current_date: date,
) -> tuple[str, str, tuple[str, ...]] | None:
    """按 ARCHITECTURE.md 第 7.2 节四项触发器评估 `active` 审计记录是否应自动失效或过期。

    返回值：`None`（仍有效）或 `(new_state, reason, trigger_codes)`。
    """
    if active_record.lifecycle_state != "active":
        return None

    invalidation_reasons: list[str] = []
    trigger_codes: list[str] = []

    old_c = old_snapshot.consensus_status
    new_c = new_snapshot.consensus_status

    # 触发器 1：原状态为 分歧 / 仅观察(覆盖不足)，新快照补齐数据后出现 >= 4 项同向（转为多数一致）
    # （以及覆盖率由 <4/6 解锁至 >=4/6 进入 分歧）
    if old_c in ("仅观察(覆盖不足)", "分歧") and new_c.startswith("多数一致("):
        trigger_codes.append("consensus_formed")
        invalidation_reasons.append(f"原状态为「{old_c}」，新快照更新后出现≥4项同向并转为「{new_c}」")
    elif old_c == "仅观察(覆盖不足)" and new_c == "分歧":
        trigger_codes.append("coverage_unlocked")
        invalidation_reasons.append(
            f"有效覆盖率由 {old_snapshot.valid_count}/6 提升至 {new_snapshot.valid_count}/6，状态由「{old_c}」转为「{new_c}」"
        )

    # 触发器 2：原状态为 多数一致(X)，新快照同向项跌破 4 项或反转为另一方向
    if old_c.startswith("多数一致(") and new_c != old_c:
        trigger_codes.append("consensus_broken_or_reversed")
        invalidation_reasons.append(f"原状态为「{old_c}」，新快照变为「{new_c}」（同向项跌破4项或方向反转）")

    # 触发器 3：原快照某项关键数据 as_of_date 更新导致其枚举评级发生跳变
    old_map = old_snapshot.item_map()
    new_map = new_snapshot.item_map()
    jumped_items: list[str] = []
    for key, old_it in old_map.items():
        new_it = new_map.get(key)
        if new_it is None:
            continue
        if (
            old_it.rating != "N/A"
            and new_it.rating != old_it.rating
            and new_it.as_of_date is not None
            and new_it.as_of_date != old_it.as_of_date
        ):
            jumped_items.append(
                f"{old_it.role}({old_it.as_of_date}→{new_it.as_of_date}: {old_it.rating}→{new_it.rating})"
            )
    if jumped_items:
        trigger_codes.append("item_rating_jumped")
        invalidation_reasons.append("关键观察项数据截点更新且评级跳变：" + "、".join(jumped_items))

    if invalidation_reasons:
        return "invalidated", "；".join(invalidation_reasons), tuple(trigger_codes)

    # 触发器 4：当前日期超过记录的 horizon_days_max（最长半年）
    elapsed_days = (current_date - active_record.created_date).days
    if elapsed_days > active_record.horizon_days_max:
        return (
            "expired",
            f"已超过最长观察期限（创建日 {active_record.created_date}，已过 {elapsed_days} 天 > {active_record.horizon_days_max} 天），自动到期归档",
            ("horizon_expired",),
        )

    return None


# ----------------------------------------------------------------------
# 从 bruce.duckdb 读取六项派生表 → 组装标准化 CheckupSnapshot
# ----------------------------------------------------------------------


def evaluate_if_basis_item_from_rows(
    latest_if_rows: list[dict[str, Any]],
) -> CheckupItem:
    """将当日 IF 活跃合约基差明细转换为标准【验证一】CheckupItem（与看板共享唯一口径）。"""
    key, role, name = CANONICAL_L2_ITEMS[3]
    if not latest_if_rows:
        return CheckupItem(
            key=key,
            role=role,
            name=name,
            rating="N/A",
            as_of_date=None,
            summary="尚未同步 IF 期货数据，请运行 bruce sync --scope futures && bruce calc --layer l2",
            metric_value="N/A",
            window="次月/季月合约",
        )

    preferred = [
        r
        for r in latest_if_rows
        if r["contract_role"] in ("near_2", "quarter_1", "quarter_2")
        and r["annualized_discount_rate"] is not None
    ]
    if not preferred:
        preferred = [r for r in latest_if_rows if r["annualized_discount_rate"] is not None]

    as_of = latest_if_rows[0]["trade_date"]
    if not preferred:
        return CheckupItem(
            key=key,
            role=role,
            name=name,
            rating="N/A",
            as_of_date=as_of,
            summary="当日全部活跃 IF 合约 DTE<=0，年化基差率置 N/A",
            metric_value="N/A (DTE<=0)",
            window="次月/季月合约",
        )

    primary = preferred[0]
    ann = float(primary["annualized_discount_rate"])
    div_flag = bool(primary["is_dividend_season"])

    # 统一位置轴（贴水为正）：深度贴水 → 期货定价弱/对冲成本高 → 偏低；显著升水 → 偏高
    if div_flag:
        if ann >= 0.12:
            rating = "偏低"
        elif ann <= -0.02:
            rating = "偏高"
        else:
            rating = "中性"
    else:
        if ann >= 0.08:
            rating = "偏低"
        elif ann <= -0.02:
            rating = "偏高"
        else:
            rating = "中性"

    parts = [
        f"{r['thscode']}({r['contract_role']}, DTE {r['dte_calendar_days']}d) 年化 {float(r['annualized_discount_rate']) * 100:+.2f}%"
        for r in preferred[:2]
    ]
    div_note = "；当前处 5-8 月分红期需警惕分红贴水失真" if div_flag else ""
    summary = " / ".join(parts) + f"（贴水为正{div_note}，优先观测次月/季月避开临近交割噪声）"
    metric = f"{primary['thscode']} {ann * 100:+.2f}% (DTE {primary['dte_calendar_days']}d)"
    return CheckupItem(
        key=key,
        role=role,
        name=name,
        rating=rating,
        as_of_date=as_of,
        summary=summary,
        metric_value=metric,
        window="次月/季月合约(贴水为正)",
    )


def build_checkup_snapshot_from_db(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    checkup_date: date | None = None,
    window_label: str = "2-3个月",
) -> CheckupSnapshot:
    """从 `bruce.duckdb` 六张 L2 派生表组装严格禁打分的 `CheckupSnapshot`。"""
    cfg = config or load_config()
    eff_date = checkup_date or datetime.now(ZoneInfo(cfg.timezone)).date()
    items: list[CheckupItem] = []

    # 1. 【锚一】全市场估值位置
    k1, r1, n1 = CANONICAL_L2_ITEMS[0]
    row1 = db.conn.execute(
        """
        SELECT as_of_date, mktcap_to_gdp, mktcap_to_gdp_pct_10y, full_a_pe_equal,
               full_a_pe_equal_pct_10y, rating, window_label, rationale
        FROM calc_l2_valuation_position
        WHERE as_of_date <= ?
        ORDER BY as_of_date DESC
        LIMIT 1
        """,
        [eff_date],
    ).fetchone()
    if row1:
        dt1, mg, mg_p10, pe_eq, pe_p10, rat1, win1, text1 = row1
        mg_s = f"总市值/GDP {mg * 100:.1f}%" if mg is not None else "总市值/GDP N/A"
        pe_s = f"等权PE {pe_eq:.2f}" if pe_eq is not None else "等权PE N/A"
        items.append(CheckupItem(k1, r1, n1, str(rat1), dt1, str(text1), f"{mg_s} | {pe_s}", str(win1)))
    else:
        items.append(CheckupItem(k1, r1, n1, "N/A", None, "尚未计算锚一估值位置，请运行 bruce calc --layer l2", "N/A", "近10年/近5年"))

    # 2. 【锚二】股债利差 ERP（双因子拆解 + ±2σ 轨）
    k2, r2, n2 = CANONICAL_L2_ITEMS[1]
    row2 = db.conn.execute(
        """
        SELECT as_of_date, erp_pct, erp_zscore, rolling_window_years,
               ey_contribution_pp, bond_contribution_pp, rating, rationale
        FROM calc_l2_erp_daily
        WHERE as_of_date <= ?
        ORDER BY as_of_date DESC
        LIMIT 1
        """,
        [eff_date],
    ).fetchone()
    if row2:
        dt2, erp_v, erp_z, wy, ey_c, b_c, rat2, text2 = row2
        z_s = f"Z={erp_z:+.2f}σ" if erp_z is not None else "Z=N/A"
        metric2 = f"ERP {erp_v:.2f}% ({z_s})" if erp_v is not None else "N/A"
        items.append(CheckupItem(k2, r2, n2, str(rat2), dt2, str(text2), metric2, f"{wy}Y 均值±2σ"))
    else:
        items.append(CheckupItem(k2, r2, n2, "N/A", None, "尚未计算锚二股债利差 ERP，请运行 bruce calc --layer l2", "N/A", "10Y 均值±2σ"))

    # 3. 【锚三】国家队稳定资金持仓（严格按 disclosure_deadline <= eff_date 防前视偏差）
    k3, r3, n3 = CANONICAL_L2_ITEMS[2]
    row3 = db.conn.execute(
        """
        SELECT report_period, disclosure_deadline, total_shares, common_shares_qoq_pct,
               common_shares_4q_pct, rating, rationale
        FROM calc_l2_national_team_quarterly
        WHERE disclosure_deadline <= ?
        ORDER BY report_period DESC
        LIMIT 1
        """,
        [eff_date],
    ).fetchone()
    if row3:
        rp3, dl3, tot_sh, qoq3, y4_3, rat3, text3 = row3
        qoq_s = f"环比{qoq3:+.2f}%" if qoq3 is not None else "环比N/A"
        metric3 = f"{tot_sh / 1e8:.1f}亿股 ({qoq_s}, 披露截止{dl3})"
        items.append(CheckupItem(k3, r3, n3, str(rat3), rp3, str(text3), metric3, "季报连续趋势(股数交集)"))
    else:
        items.append(CheckupItem(k3, r3, n3, "N/A", None, "尚未计算锚三国家队持仓（或截点早于披露截止日）", "N/A", "季报连续趋势"))

    # 4. 【验证一】IF 年化基差率
    max_if_row = db.conn.execute(
        "SELECT MAX(trade_date) FROM calc_l2_if_basis_daily WHERE trade_date <= ?",
        [eff_date],
    ).fetchone()
    max_if_dt = max_if_row[0] if max_if_row else None
    latest_if_rows: list[dict[str, Any]] = []
    if max_if_dt is not None:
        if_rows = db.conn.execute(
            """
            SELECT trade_date, thscode, contract_role, spot_close, futures_close,
                   dte_calendar_days, raw_discount_rate, annualized_discount_rate,
                   is_dividend_season, is_near_expiry, data_quality_note
            FROM calc_l2_if_basis_daily
            WHERE trade_date = ?
            ORDER BY dte_calendar_days ASC
            """,
            [max_if_dt],
        ).fetchall()
        for r in if_rows:
            latest_if_rows.append(
                {
                    "trade_date": r[0],
                    "thscode": str(r[1]),
                    "contract_role": str(r[2]),
                    "spot_close": float(r[3]),
                    "futures_close": float(r[4]),
                    "dte_calendar_days": int(r[5]) if r[5] is not None else None,
                    "raw_discount_rate": float(r[6]) if r[6] is not None else None,
                    "annualized_discount_rate": float(r[7]) if r[7] is not None else None,
                    "is_dividend_season": bool(r[8]),
                    "is_near_expiry": bool(r[9]),
                    "data_quality_note": str(r[10] or ""),
                }
            )
    items.append(evaluate_if_basis_item_from_rows(latest_if_rows))

    # 5. 【验证二】19 只宽基 ETF 清洗份额变化速率
    k5, r5, n5 = CANONICAL_L2_ITEMS[4]
    ver_row = db.conn.execute(
        "SELECT DISTINCT calibrated_version FROM ref_etf_pool WHERE is_active = TRUE AND calibrated_version IS NOT NULL ORDER BY calibrated_version LIMIT 1"
    ).fetchone()
    etf_cal_ver = str(ver_row[0]) if ver_row and ver_row[0] else "draft_v0"
    etf_long_win = int(cfg.l2.etf_smooth_long_window)
    etf_short_win = int(cfg.l2.etf_smooth_short_window)
    etf_sigma = float(cfg.l2.etf_band_sigma)
    etf_window_label = f"{etf_long_win}D清洗份额速率(±{etf_sigma:g}σ · {etf_cal_ver})"

    row5 = db.conn.execute(
        """
        SELECT trade_date, active_etf_count, pool_size, rate_5d_smooth, rate_20d_smooth,
               band_status, rating, rationale
        FROM calc_l2_etf_flow_daily
        WHERE trade_date <= ?
        ORDER BY trade_date DESC
        LIMIT 1
        """,
        [eff_date],
    ).fetchone()
    if row5:
        dt5, act5, pool5, r5d, r20d, bst5, rat5, text5 = row5
        if r20d is not None:
            metric5 = f"{etf_long_win}D速率 {r20d * 100:+.2f}% ({act5}/{pool5}只)"
        elif r5d is not None:
            metric5 = f"{etf_short_win}D速率 {r5d * 100:+.2f}% ({act5}/{pool5}只)"
        else:
            metric5 = f"{act5}/{pool5}只 (历史不足)"
        items.append(CheckupItem(k5, r5, n5, str(rat5), dt5, str(text5), metric5, etf_window_label))
    else:
        items.append(CheckupItem(k5, r5, n5, "N/A", None, "尚未计算验证二宽基 ETF 份额速率，请运行 bruce calc --layer l2", "N/A", etf_window_label))

    # 6. 【验证三】恒生指数 & 恒生科技中期趋势
    k6, r6, n6 = CANONICAL_L2_ITEMS[5]
    row6 = db.conn.execute(
        """
        SELECT trade_date, hsi_close, hsi_structure, hstech_close, hstech_structure, rating, rationale
        FROM calc_l2_hk_trend_daily
        WHERE trade_date <= ?
        ORDER BY trade_date DESC
        LIMIT 1
        """,
        [eff_date],
    ).fetchone()
    if row6:
        dt6, hsi_c, hsi_st, ht_c, ht_st, rat6, text6 = row6
        hsi_s = f"恒指 {hsi_c:.0f}({hsi_st})" if hsi_c is not None else "恒指 N/A"
        ht_s = f"恒科 {ht_c:.0f}({ht_st})" if ht_c is not None else "恒科 N/A"
        items.append(CheckupItem(k6, r6, n6, str(rat6), dt6, str(text6), f"{hsi_s} | {ht_s}", "60D/120D均线与前低结构"))
    else:
        items.append(CheckupItem(k6, r6, n6, "N/A", None, "尚未计算验证三港股趋势，请运行 bruce calc --layer l2", "N/A", "60D/120D均线结构"))

    # 若未显式指定 checkup_date，以 6 项中最新有效数据截点为快照检查日（回退至当日）
    valid_dts = [it.as_of_date for it in items if it.rating != "N/A" and it.as_of_date is not None]
    snap_date = checkup_date or (max(valid_dts) if valid_dts else eff_date)
    return evaluate_checkup_snapshot(items, snap_date, window_label=window_label)


# ----------------------------------------------------------------------
# 持久化与四句话审计状态机（DB 事务读写）
# ----------------------------------------------------------------------


def save_checkup_snapshot(db: BruceDB, snapshot: CheckupSnapshot) -> None:
    """持久化 `CheckupSnapshot` 到 `l2_checkup_snapshots`（写入前做禁打分断言）。"""
    items_json = snapshot.items_json()
    for item_obj in json.loads(items_json):
        for k in item_obj:
            if "score" in str(k).lower():
                raise ValueError(f"架构红线拦截：严禁向 l2_checkup_snapshots 写入打分键 {k!r}")

    db.conn.execute(
        """
        INSERT OR IGNORE INTO l2_checkup_snapshots (
            snapshot_id, checkup_date, window_label, valid_count,
            high_count, neutral_count, low_count, na_count,
            min_item_as_of_date, max_item_as_of_date, cross_section_span_days,
            consensus_status, items_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            snapshot.snapshot_id,
            snapshot.checkup_date,
            snapshot.window_label,
            snapshot.valid_count,
            snapshot.high_count,
            snapshot.neutral_count,
            snapshot.low_count,
            snapshot.na_count,
            snapshot.min_item_as_of_date,
            snapshot.max_item_as_of_date,
            snapshot.cross_section_span_days,
            snapshot.consensus_status,
            items_json,
        ],
    )


def load_checkup_snapshot(db: BruceDB, snapshot_id: str) -> CheckupSnapshot | None:
    row = db.conn.execute(
        """
        SELECT snapshot_id, checkup_date, window_label, valid_count,
               high_count, neutral_count, low_count, na_count,
               min_item_as_of_date, max_item_as_of_date, cross_section_span_days,
               consensus_status, items_json
        FROM l2_checkup_snapshots
        WHERE snapshot_id = ?
        """,
        [snapshot_id],
    ).fetchone()
    if not row:
        return None
    raw_items = json.loads(str(row[12]))
    items = tuple(CheckupItem.from_dict(it) for it in raw_items)
    return CheckupSnapshot(
        snapshot_id=str(row[0]),
        checkup_date=row[1],
        window_label=str(row[2]),
        valid_count=int(row[3]),
        high_count=int(row[4]),
        neutral_count=int(row[5]),
        low_count=int(row[6]),
        na_count=int(row[7]),
        min_item_as_of_date=row[8],
        max_item_as_of_date=row[9],
        cross_section_span_days=int(row[10]) if row[10] is not None else None,
        consensus_status=str(row[11]),
        items=items,
    )


def _row_to_audit_record(r: tuple[Any, ...]) -> AuditRecord:
    return AuditRecord(
        record_id=str(r[0]),
        snapshot_id=str(r[1]),
        created_date=r[2],
        horizon_days_min=int(r[3]),
        horizon_days_max=int(r[4]),
        sentence_1_status=str(r[5]),
        sentence_2_horizon=str(r[6]),
        sentence_3_evidence=str(r[7]),
        sentence_4_invalidation=str(r[8]),
        lifecycle_state=str(r[9]),
        invalidated_at=r[10],
        invalidation_reason=str(r[11]) if r[11] is not None else None,
        superseded_by_record_id=str(r[12]) if r[12] is not None else None,
    )


def list_audit_records(
    db: BruceDB,
    *,
    only_active: bool = False,
    limit: int = 20,
) -> list[AuditRecord]:
    sql = """
        SELECT record_id, snapshot_id, created_date, horizon_days_min, horizon_days_max,
               sentence_1_status, sentence_2_horizon, sentence_3_evidence, sentence_4_invalidation,
               lifecycle_state, invalidated_at, invalidation_reason, superseded_by_record_id
        FROM l2_audit_records
    """
    params: list[Any] = []
    if only_active:
        sql += " WHERE lifecycle_state = 'active'"
    sql += " ORDER BY created_date DESC, record_id DESC LIMIT ?"
    params.append(limit)
    rows = db.conn.execute(sql, params).fetchall()
    return [_row_to_audit_record(r) for r in rows]


def check_and_update_active_audits(
    db: BruceDB,
    new_snapshot: CheckupSnapshot,
    *,
    current_date: date | None = None,
    config: AppConfig | None = None,
) -> list[InvalidationTransition]:
    """扫描所有 `active` 审计记录，满足自动失效/到期条件时立即置状态并记录原因。"""
    cfg = config or load_config()
    eff_today = current_date or new_snapshot.checkup_date
    now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)

    active_records = list_audit_records(db, only_active=True, limit=100)
    transitions: list[InvalidationTransition] = []

    for rec in active_records:
        old_snap = load_checkup_snapshot(db, rec.snapshot_id)
        if old_snap is None:
            continue
        verdict = evaluate_audit_invalidation(
            rec,
            old_snap,
            new_snapshot,
            current_date=eff_today,
        )
        if verdict is None:
            continue
        new_state, reason, codes = verdict
        db.conn.execute(
            """
            UPDATE l2_audit_records
            SET lifecycle_state = ?,
                invalidated_at = ?,
                invalidation_reason = ?
            WHERE record_id = ?
            """,
            [new_state, now_ts, reason, rec.record_id],
        )
        transitions.append(
            InvalidationTransition(
                record_id=rec.record_id,
                previous_state=rec.lifecycle_state,
                new_state=new_state,
                reason=reason,
                trigger_codes=codes,
            )
        )
    return transitions


def commit_audit_record(
    db: BruceDB,
    snapshot: CheckupSnapshot,
    *,
    horizon_days_min: int = 60,
    horizon_days_max: int = 180,
    config: AppConfig | None = None,
) -> tuple[AuditRecord, list[InvalidationTransition]]:
    """落盘快照、自动评估并替代旧 `active` 审计记录，签发新一条 `active` 四句话审计记录。"""
    cfg = config or load_config()
    now_ts = datetime.now(ZoneInfo(cfg.timezone)).replace(tzinfo=None)

    save_checkup_snapshot(db, snapshot)
    transitions = check_and_update_active_audits(
        db, snapshot, current_date=snapshot.checkup_date, config=cfg
    )

    new_record_id = f"l2aud_{snapshot.checkup_date.strftime('%Y%m%d')}_{uuid.uuid4().hex[:8]}"

    # 将刚刚触发自动失效的旧记录挂接 superseded_by_record_id；仍为 active 的旧记录由新签发替代归档
    for tr in transitions:
        db.conn.execute(
            "UPDATE l2_audit_records SET superseded_by_record_id = ? WHERE record_id = ?",
            [new_record_id, tr.record_id],
        )

    still_active = list_audit_records(db, only_active=True, limit=100)
    for old_rec in still_active:
        reason = f"人工签发新四句话审计记录（{new_record_id}）替代"
        db.conn.execute(
            """
            UPDATE l2_audit_records
            SET lifecycle_state = 'invalidated',
                invalidated_at = ?,
                invalidation_reason = ?,
                superseded_by_record_id = ?
            WHERE record_id = ?
            """,
            [now_ts, reason, new_record_id, old_rec.record_id],
        )
        transitions.append(
            InvalidationTransition(
                record_id=old_rec.record_id,
                previous_state="active",
                new_state="invalidated",
                reason=reason,
                trigger_codes=("manual_superseded",),
            )
        )

    s1, s2, s3, s4 = format_four_sentences(
        snapshot,
        horizon_days_min=horizon_days_min,
        horizon_days_max=horizon_days_max,
    )
    record = AuditRecord(
        record_id=new_record_id,
        snapshot_id=snapshot.snapshot_id,
        created_date=snapshot.checkup_date,
        horizon_days_min=horizon_days_min,
        horizon_days_max=horizon_days_max,
        sentence_1_status=s1,
        sentence_2_horizon=s2,
        sentence_3_evidence=s3,
        sentence_4_invalidation=s4,
        lifecycle_state="active",
    )
    db.conn.execute(
        """
        INSERT INTO l2_audit_records (
            record_id, snapshot_id, created_date, horizon_days_min, horizon_days_max,
            sentence_1_status, sentence_2_horizon, sentence_3_evidence, sentence_4_invalidation,
            lifecycle_state, invalidated_at, invalidation_reason, superseded_by_record_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL, NULL, NULL)
        """,
        [
            record.record_id,
            record.snapshot_id,
            record.created_date,
            record.horizon_days_min,
            record.horizon_days_max,
            record.sentence_1_status,
            record.sentence_2_horizon,
            record.sentence_3_evidence,
            record.sentence_4_invalidation,
        ],
    )
    return record, transitions


def run_l2_checkup(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    checkup_date: date | None = None,
    commit_audit: bool = False,
    persist_snapshot: bool = True,
    horizon_days_min: int = 60,
    horizon_days_max: int = 180,
) -> CheckupRunResult:
    """执行一次完整的 L2 禁打分体检：构建快照、校验现有 active 审计记录、可选签发新记录。"""
    cfg = config or load_config()
    snapshot = build_checkup_snapshot_from_db(db, cfg, checkup_date=checkup_date)
    preview = format_four_sentences(
        snapshot,
        horizon_days_min=horizon_days_min,
        horizon_days_max=horizon_days_max,
    )

    committed: AuditRecord | None = None
    if commit_audit:
        committed, transitions = commit_audit_record(
            db,
            snapshot,
            horizon_days_min=horizon_days_min,
            horizon_days_max=horizon_days_max,
            config=cfg,
        )
    else:
        if persist_snapshot:
            save_checkup_snapshot(db, snapshot)
        transitions = check_and_update_active_audits(
            db,
            snapshot,
            current_date=snapshot.checkup_date,
            config=cfg,
        )

    active = tuple(list_audit_records(db, only_active=True, limit=10))
    return CheckupRunResult(
        snapshot=snapshot,
        preview_sentences=preview,
        transitions=tuple(transitions),
        committed_record=committed,
        active_records=active,
    )
