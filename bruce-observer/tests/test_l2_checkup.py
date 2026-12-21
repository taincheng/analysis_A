"""Phase 2 Slice 2.4：L2 禁打分体检表、覆盖/一致性门禁与四句话自动失效状态机单测。

严格覆盖 IMPLEMENTATION_PLAN.md Slice 2.4 全部 5 项核心验收断言：
1. 校验数据结构与 DB 表中不存在任何 `score` / 数值打分字段；
2. 覆盖率 `3/6` 时强制输出 `仅观察(覆盖不足)`；
3. 6 项为 `3 偏低 / 2 中性 / 1 偏高` 时强制输出 `分歧`（复现方法论 11 月中旬案例）；
4. 补齐/更新数据变为 `4 偏低 / 1 中性 / 1 偏高` 时自动将旧 `active` 四句话记录置为 `invalidated` 并写入原因
   （同时验证其余 3 类触发器：多数一致打破、单项截点更新跳变、超 180 天自动 `expired`）；
5. 正确计算并暴露 `cross_section_span_days`（横截面日期跨度）。
"""

from __future__ import annotations

import json
from dataclasses import fields
from datetime import date, timedelta
from pathlib import Path

import pytest

from bruce_observer.config import load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l2_checkup import (
    CANONICAL_L2_ITEMS,
    CheckupItem,
    CheckupSnapshot,
    check_and_update_active_audits,
    commit_audit_record,
    evaluate_audit_invalidation,
    evaluate_checkup_snapshot,
    format_four_sentences,
    list_audit_records,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_isolated_db(tmp_path: Path) -> BruceDB:
    cfg = load_config(project_root=PROJECT_ROOT)
    return BruceDB(
        cfg,
        bruce_db_path=tmp_path / "test_l2_checkup.duckdb",
        attach_market=False,
        auto_migrate=True,
    )


def _make_six_items(
    ratings: tuple[str, str, str, str, str, str],
    dates: tuple[date | None, date | None, date | None, date | None, date | None, date | None],
) -> list[CheckupItem]:
    items: list[CheckupItem] = []
    for (key, role, name), rat, dt in zip(CANONICAL_L2_ITEMS, ratings, dates):
        items.append(
            CheckupItem(
                key=key,
                role=role,
                name=name,
                rating=rat,
                as_of_date=dt,
                summary=f"{role}测试依据({rat})",
                metric_value="测试读数",
                window="测试窗口",
            )
        )
    return items


# ----------------------------------------------------------------------
# 断言 1：数据结构与表结构严禁任何 score / 数值打分字段
# ----------------------------------------------------------------------


def test_no_score_field_in_checkup_structures_and_db(tmp_path: Path) -> None:
    for f in fields(CheckupItem):
        assert "score" not in f.name.lower()
    for f in fields(CheckupSnapshot):
        assert "score" not in f.name.lower()

    snap = evaluate_checkup_snapshot(
        _make_six_items(
            ("偏高", "中性", "偏低", "中性", "偏低", "偏低"),
            (date(2026, 9, 25), date(2026, 9, 15), date(2026, 9, 30), date(2026, 11, 15), date(2026, 11, 14), date(2026, 11, 10)),
        ),
        checkup_date=date(2026, 11, 15),
    )
    snap_dict = snap.to_dict()
    assert all("score" not in k.lower() for k in snap_dict)
    for item_d in json.loads(snap.items_json()):
        assert all("score" not in k.lower() for k in item_d)

    # 外部反序列化注入 score 字段必须立即报错拦截
    with pytest.raises(ValueError, match="打分"):
        CheckupItem.from_dict(
            {
                "key": "anchor_1_valuation",
                "role": "锚一",
                "rating": "中性",
                "score": 67.5,
            }
        )

    with _make_isolated_db(tmp_path) as db:
        cols = db.conn.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'main' AND table_name = 'l2_checkup_snapshots'
            """
        ).fetchall()
        assert all("score" not in str(c[0]).lower() for c in cols)


# ----------------------------------------------------------------------
# 断言 2：覆盖率 3/6（< 4/6）强制输出 仅观察(覆盖不足)
# ----------------------------------------------------------------------


def test_coverage_3_of_6_forces_observe_only() -> None:
    # 即便 3 项有效项全部同向（3 偏低），覆盖率 3/6 < 4/6 仍强制输出 仅观察(覆盖不足)
    items = _make_six_items(
        ("偏低", "偏低", "偏低", "N/A", "N/A", "N/A"),
        (date(2026, 11, 10), date(2026, 11, 10), date(2026, 9, 30), None, None, None),
    )
    snap = evaluate_checkup_snapshot(items, checkup_date=date(2026, 11, 15))
    assert snap.valid_count == 3
    assert snap.na_count == 3
    assert snap.low_count == 3
    assert snap.consensus_status == "仅观察(覆盖不足)"

    s1, _, _, _ = format_four_sentences(snap)
    assert "仅观察(覆盖不足)" in s1
    assert "3/6" in s1


# ----------------------------------------------------------------------
# 断言 3 & 5：复现方法论 11 月中旬案例（3 偏低 / 2 中性 / 1 偏高 → 分歧）+ 横截面日期跨度
# ----------------------------------------------------------------------


def test_mid_november_case_divergent_and_cross_section_span() -> None:
    # 精确复现布鲁斯观察法 11 月中旬实验：
    # 锚一 9月下旬 偏高 | 锚二 9月中旬 中性 | 锚三 三季报 偏低 | 验证一 11月中旬 中性 | 验证二 11月中旬 偏低 | 验证三 节前 偏低
    items = _make_six_items(
        ("偏高", "中性", "偏低", "中性", "偏低", "偏低"),
        (
            date(2026, 9, 25),  # 锚一：9月下旬
            date(2026, 9, 15),  # 锚二：9月中旬（最老日期）
            date(2026, 9, 30),  # 锚三：三季报
            date(2026, 11, 15),  # 验证一：11月中旬当日（最新日期）
            date(2026, 11, 14),  # 验证二
            date(2026, 11, 10),  # 验证三
        ),
    )
    snap = evaluate_checkup_snapshot(items, checkup_date=date(2026, 11, 15))
    assert snap.valid_count == 6
    assert snap.high_count == 1
    assert snap.neutral_count == 2
    assert snap.low_count == 3
    assert snap.consensus_status == "分歧"
    # 断言 5：横截面最大日期跨度 = 2026-11-15 - 2026-09-15 = 61 天
    assert snap.min_item_as_of_date == date(2026, 9, 15)
    assert snap.max_item_as_of_date == date(2026, 11, 15)
    assert snap.cross_section_span_days == 61

    s1, s2, s3, s4 = format_four_sentences(snap)
    assert "分歧" in s1
    assert "2-3个月" in s2
    assert "3 项偏低、2 项中性、1 项偏高" in s3
    assert "最大跨度 61 天" in s3
    assert "截面显著错配" in s3
    assert "4 项及以上同向" in s4


# ----------------------------------------------------------------------
# 断言 4：四句话自动失效状态机（覆盖全部 4 类触发器 + DB 落盘闭环）
# ----------------------------------------------------------------------


def test_audit_auto_invalidation_when_4_of_6_consensus_forms(tmp_path: Path) -> None:
    """原 active 记录为 分歧（3偏低/2中性/1偏高），补齐/更新变为 4偏低/1中性/1偏高 时自动置 invalidated。"""
    with _make_isolated_db(tmp_path) as db:
        snap_v1 = evaluate_checkup_snapshot(
            _make_six_items(
                ("偏高", "中性", "偏低", "中性", "偏低", "偏低"),
                (date(2026, 9, 25), date(2026, 9, 15), date(2026, 9, 30), date(2026, 11, 15), date(2026, 11, 14), date(2026, 11, 10)),
            ),
            checkup_date=date(2026, 11, 15),
        )
        rec_v1, tr_init = commit_audit_record(db, snap_v1)
        assert tr_init == []
        assert rec_v1.lifecycle_state == "active"

        # 锚二更新到 11-20 并由 中性 转为 偏低 → 变为 4 偏低 / 1 中性 / 1 偏高（多数一致(偏低)）
        snap_v2 = evaluate_checkup_snapshot(
            _make_six_items(
                ("偏高", "偏低", "偏低", "中性", "偏低", "偏低"),
                (date(2026, 9, 25), date(2026, 11, 20), date(2026, 9, 30), date(2026, 11, 20), date(2026, 11, 20), date(2026, 11, 20)),
            ),
            checkup_date=date(2026, 11, 20),
        )
        assert snap_v2.consensus_status == "多数一致(偏低)"

        transitions = check_and_update_active_audits(db, snap_v2, current_date=date(2026, 11, 20))
        assert len(transitions) == 1
        assert transitions[0].record_id == rec_v1.record_id
        assert transitions[0].new_state == "invalidated"
        assert "consensus_formed" in transitions[0].trigger_codes
        assert "item_rating_jumped" in transitions[0].trigger_codes
        assert "多数一致(偏低)" in transitions[0].reason

        # 核验数据库状态已持久化更新
        stored = list_audit_records(db, only_active=False)
        assert len(stored) == 1
        assert stored[0].lifecycle_state == "invalidated"
        assert stored[0].invalidated_at is not None
        assert stored[0].invalidation_reason is not None and "多数一致(偏低)" in stored[0].invalidation_reason


def test_audit_invalidation_all_remaining_triggers(tmp_path: Path) -> None:
    """覆盖触发器 2（多数一致跌破 4 项）、触发器 3（单项截点更新跳变）与触发器 4（超 180 天到期 expired）。"""
    with _make_isolated_db(tmp_path) as db:
        snap_majority = evaluate_checkup_snapshot(
            _make_six_items(
                ("偏低", "偏低", "偏低", "偏低", "中性", "中性"),
                (date(2026, 11, 1), date(2026, 11, 1), date(2026, 9, 30), date(2026, 11, 1), date(2026, 11, 1), date(2026, 11, 1)),
            ),
            checkup_date=date(2026, 11, 1),
        )
        rec, _ = commit_audit_record(db, snap_majority, horizon_days_max=180)
        assert snap_majority.consensus_status == "多数一致(偏低)"

        # 未发生任何变化且在 180 天内 → 不应失效
        assert evaluate_audit_invalidation(rec, snap_majority, snap_majority, current_date=date(2026, 12, 1)) is None

        # 触发器 4：无指标变化但已过 181 天 → 自动 expired
        exp = evaluate_audit_invalidation(
            rec,
            snap_majority,
            snap_majority,
            current_date=date(2026, 11, 1) + timedelta(days=181),
        )
        assert exp is not None
        assert exp[0] == "expired"
        assert exp[2] == ("horizon_expired",)

        # 触发器 3（单独触发）：仍是 多数一致(偏低)（4 偏低），但验证三由 中性 跳变至 偏高（且日期更新）→ invalidated
        snap_item_jump = evaluate_checkup_snapshot(
            _make_six_items(
                ("偏低", "偏低", "偏低", "偏低", "中性", "偏高"),
                (date(2026, 11, 1), date(2026, 11, 1), date(2026, 9, 30), date(2026, 11, 1), date(2026, 11, 1), date(2026, 11, 10)),
            ),
            checkup_date=date(2026, 11, 10),
        )
        assert snap_item_jump.consensus_status == "多数一致(偏低)"
        jump_res = evaluate_audit_invalidation(rec, snap_majority, snap_item_jump, current_date=date(2026, 11, 10))
        assert jump_res is not None
        assert jump_res[0] == "invalidated"
        assert jump_res[2] == ("item_rating_jumped",)

        # 触发器 2：多数一致(偏低) 跌破 4 项转为 分歧 → invalidated
        snap_broken = evaluate_checkup_snapshot(
            _make_six_items(
                ("偏低", "偏低", "偏低", "中性", "中性", "偏高"),
                (date(2026, 11, 1), date(2026, 11, 1), date(2026, 9, 30), date(2026, 11, 12), date(2026, 11, 1), date(2026, 11, 1)),
            ),
            checkup_date=date(2026, 11, 12),
        )
        brk_res = evaluate_audit_invalidation(rec, snap_majority, snap_broken, current_date=date(2026, 11, 12))
        assert brk_res is not None
        assert brk_res[0] == "invalidated"
        assert "consensus_broken_or_reversed" in brk_res[2]


def test_cross_section_span_splits_quarterly_lag_from_high_freq_gap() -> None:
    """区分季报固有滞后（高频5项齐整）与高频项异常错配，消除全年假红灯。"""
    # 场景 A：高频 5 项全部落在 12-17 ~ 12-18（仅 1 天），仅季频锚三为三季报 09-30（总跨度 79 天）
    items_q_only = _make_six_items(
        ("中性", "中性", "中性", "偏低", "中性", "偏低"),
        (
            date(2026, 12, 17),
            date(2026, 12, 17),
            date(2026, 9, 30),  # 锚三：季频国家队
            date(2026, 12, 18),
            date(2026, 12, 18),
            date(2026, 12, 17),
        ),
    )
    snap_q = evaluate_checkup_snapshot(items_q_only, checkup_date=date(2026, 12, 18))
    assert snap_q.cross_section_span_days == 79
    assert snap_q.high_freq_span_days == 1
    assert snap_q.is_quarterly_lag_only is True
    assert snap_q.has_abnormal_cross_section_gap is False
    _, _, s3_q, _ = format_four_sentences(snap_q)
    assert "制度性滞后" in s3_q
    assert "高频5项跨度 1 天" in s3_q
    assert "截面显著错配" not in s3_q

    # 场景 B：高频 5 项自身存在 40 天断档 → 必须触发 has_abnormal_cross_section_gap
    items_bad = _make_six_items(
        ("偏高", "中性", "中性", "中性", "偏低", "偏低"),
        (
            date(2026, 11, 8),  # 锚一断更 40 天
            date(2026, 12, 17),
            date(2026, 9, 30),
            date(2026, 12, 18),
            date(2026, 12, 18),
            date(2026, 12, 17),
        ),
    )
    snap_bad = evaluate_checkup_snapshot(items_bad, checkup_date=date(2026, 12, 18))
    assert snap_bad.high_freq_span_days == 40
    assert snap_bad.has_abnormal_cross_section_gap is True
    assert snap_bad.is_quarterly_lag_only is False
    _, _, s3_bad, _ = format_four_sentences(snap_bad)
    assert "截面显著错配" in s3_bad
