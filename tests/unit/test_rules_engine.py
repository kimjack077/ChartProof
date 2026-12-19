"""规则模型、执行流程、结论计算测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chartproof.core.rules import Rule, RuleEngine
from chartproof.core.rules.conclusion import (
    FAILED,
    NEEDS_REVIEW,
    NO_ISSUE,
    NOT_CHECKABLE,
    case_conclusion,
    document_conclusion,
)
from chartproof.core.rules.engine import result_from_dict
from chartproof.core.rules.testcases import build_case, run_test_case


def rule(**kw) -> Rule:
    base = {"rule_no": "R-TW-99", "name": "测试规则", "tier": "L1", "output_kind": "issue", "message": "命中"}
    base.update(kw)
    return Rule.model_validate(base)


# ------------------------------------------------------------------ 模型
def test_rule_row_roundtrip():
    r = rule(problem_types=[1, 3], condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240}, exceptions=[{"type": "pair", "fields": ["a", "b"]}], quality={"min_confidence": 0.9})
    row = r.to_row()
    assert row["condition_json"]["threshold_minutes"] == 240 and row["enabled"] == 1
    r2 = Rule.from_row({**row, "id": 7, "updated_at": "2026-01-01T00:00:00", "preset_version": 0})
    assert r2 == r


def test_rule_validation_rejects_inconsistencies():
    with pytest.raises(ValidationError):
        rule(tier="L3", output_kind="issue")
    with pytest.raises(ValidationError):
        rule(tier="L2", output_kind="issue")
    with pytest.raises(ValidationError):
        rule(unknown_field=1)
    with pytest.raises(ValidationError):
        rule(condition={"type": "no_such_condition"})
    with pytest.raises(ValidationError):
        rule(condition={"type": "max_gap", "field": "x", "threshold_minutes": 1, "bogus": 2})
    with pytest.raises(ValidationError):
        rule(problem_types=[95])
    with pytest.raises(ValidationError):
        rule(rule_no="TW-01")


# ------------------------------------------------------------------ 执行流程
def test_l3_goes_to_manual_checklist_only():
    r = rule(tier="L3", output_kind="checklist", condition={"type": "manual"})
    res = RuleEngine().run_case([r], build_case({"documents": [{"doc_type": "FM"}]}))
    assert len(res) == 1 and res[0].status == "manual_only"


def test_profile_prerequisite_blocks_rule():
    r = rule(condition={"type": "document_presence", "expected": ["HC"]}, rule_family="expected_doc", requires_profile=["delivery_mode"])
    res = RuleEngine().run_case([r], build_case({"documents": [{"doc_type": "TW"}]}))[0]
    assert res.status == "skipped" and "病例概况未填写" in res.reason


def test_missing_template_fields_skip_not_fail():
    r = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240})
    res = RuleEngine().run_case([r], build_case({"documents": [{"doc_type": "DC", "fields": {"other": ["x"]}}]}))[0]
    assert res.status == "skipped" and res.blocks_template and "字段缺失" in res.reason


def test_quality_gate_sends_low_confidence_to_review():
    r = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240})
    spec = {"documents": [{"doc_type": "DC", "fields": {"fh": [
        {"value": "2026-01-01 06:00", "confidence": 0.95},
        {"value": "2026-01-01 14:00", "confidence": 0.55},
    ]}}]}
    res = RuleEngine().run_case([r], build_case(spec))[0]
    assert res.status == "needs_review" and "置信度低" in res.outs[0].message
    # 规则自带的门槛更宽时放行
    lenient = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240}, quality={"min_confidence": 0.5})
    assert RuleEngine().run_case([lenient], build_case(spec))[0].status == "hit"


def test_ai_value_needs_confirmation():
    r = rule(condition={"type": "required_empty", "fields": ["w"]})
    spec = {"documents": [{"doc_type": "TW", "fields": {"w": [{"value": "", "source": "ai", "confirmed": False, "confidence": 0.99}]}}]}
    res = RuleEngine().run_case([r], build_case(spec))[0]
    assert res.status == "needs_review" and "未经人工确认" in res.outs[0].message


def test_exception_list_suppresses_hit():
    r = rule(
        condition={"type": "fulltext_search", "patterns": ["肠线"], "must": "absent"},
        exceptions=[{"type": "expression", "expr": {"text_has": "患者拒绝"}}],
    )
    case = build_case({"documents": [{"doc_type": "FM", "text": "卡孕栓 肠线 患者拒绝"}]})
    res = RuleEngine().run_case([r], case)[0]
    assert res.status == "skipped" and res.reason.startswith("命中例外")
    case2 = build_case({"documents": [{"doc_type": "FM", "text": "卡孕栓 肠线"}]})
    assert RuleEngine().run_case([r], case2)[0].status == "hit"


def test_l2_hit_becomes_hint():
    r = rule(tier="L2", output_kind="review", condition={"type": "region_presence", "field": "sign", "expect": "present"})
    res = RuleEngine().run_case([r], build_case({"documents": [{"doc_type": "YZ", "fields": {"sign": [{"value": False}]}}]}))[0]
    assert res.status == "hint"


def test_broken_message_template_does_not_crash():
    r = rule(condition={"type": "required_empty", "fields": ["w"]}, message="缺少 {not_exist}")
    res = RuleEngine().run_case([r], build_case({"documents": [{"doc_type": "TW", "fields": {"w": [""]}}]}))[0]
    assert res.status == "hit" and res.outs[0].message == "缺少 {not_exist}"


def test_doc_type_filter_disabled_and_cross_once():
    rules = [
        rule(rule_no="R-ALL-99", condition={"type": "manual"}, tier="L3", output_kind="checklist", doc_types=["*"]),
        rule(rule_no="R-CY-98", condition={"type": "manual"}, tier="L3", output_kind="checklist", doc_types=["CY"]),
        rule(rule_no="R-X-97", condition={"type": "cross_doc_equal", "field": "edc", "docs": ["CC", "CY"]}, rule_family="cross"),
        rule(rule_no="R-X-96", condition={"type": "cross_doc_equal", "field": "edc"}, rule_family="cross", enabled=False),
    ]
    case = build_case({"documents": [{"id": 1, "doc_type": "CC", "fields": {"edc": ["2026-01-10"]}}, {"id": 2, "doc_type": "CY", "fields": {"edc": ["2026-01-11"]}}]})
    results = RuleEngine().run_case(rules, case)
    by_rule: dict[str, list] = {}
    for r in results:
        by_rule.setdefault(r.rule_no, []).append(r)
    assert len(by_rule["R-ALL-99"]) == 2
    assert [r.document_id for r in by_rule["R-CY-98"]] == [2]
    assert len(by_rule["R-X-97"]) == 1 and by_rule["R-X-97"][0].status == "hit"
    assert "R-X-96" not in by_rule


def test_template_version_filter():
    r = rule(condition={"type": "required_empty", "fields": ["w"]}, template_versions=["v2"])
    case = build_case({"documents": [{"doc_type": "TW", "template_version": "v1", "fields": {"w": [""]}}]})
    assert RuleEngine().run_case([r], case)[0].status == "skipped"
    case.documents[0].template_version = "v2"
    assert RuleEngine().run_case([r], case)[0].status == "hit"


def test_result_dict_roundtrip():
    r = rule(condition={"type": "required_empty", "fields": ["w"]})
    res = RuleEngine().run_case([r], build_case({"documents": [{"id": 3, "doc_type": "TW", "fields": {"w": [""]}}]}))[0]
    again = result_from_dict(res.to_dict())
    assert again == res


def test_semantic_role_fallback_lookup():
    r = rule(condition={"type": "cross_doc_equal", "field": "edc", "docs": ["A", "B"]}, rule_family="cross")
    spec = {"documents": [
        {"id": 1, "doc_type": "A", "fields": {"lmp_edc": [{"value": "2026-01-10", "semantic_role": "edc"}]}},
        {"id": 2, "doc_type": "B", "fields": {"expected_date": [{"value": "2026-01-12", "semantic_role": "edc"}]}},
    ]}
    assert RuleEngine().run_case([r], build_case(spec))[0].status == "hit"


def test_run_test_case_shorthand():
    r = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240})
    assert run_test_case(RuleEngine(), r, {"documents": [{"doc_type": "DC", "fields": {"fh": ["2026-01-01 06:00", "2026-01-01 11:00"]}}]}) == "hit"
    assert run_test_case(RuleEngine(), r, {"documents": [{"doc_type": "DC", "fields": {"fh": ["2026-01-01 06:00", "2026-01-01 09:00"]}}]}) == "miss"


# ------------------------------------------------------------------ 结论
def _conclusion(**kw):
    base = dict(has_text=True, doc_type_known=True, hits=0, pending_reviews=0, ran_any=True, blocked_by_template=False)
    base.update(kw)
    return document_conclusion(**base)


def test_document_conclusion_rules():
    assert _conclusion(has_text=False) == NOT_CHECKABLE
    assert _conclusion(hits=1, pending_reviews=3) == FAILED
    assert _conclusion(pending_reviews=2) == NEEDS_REVIEW
    assert _conclusion() == NO_ISSUE
    assert _conclusion(blocked_by_template=True) == NEEDS_REVIEW
    assert _conclusion(ran_any=False) == NEEDS_REVIEW
    assert _conclusion(doc_type_known=False) == NEEDS_REVIEW
    assert _conclusion(doc_type_known=False, ran_any=False) == NOT_CHECKABLE
    assert _conclusion(doc_type_known=False, hits=1) == FAILED


def test_case_conclusion_takes_worst():
    assert case_conclusion([NO_ISSUE, NEEDS_REVIEW, NOT_CHECKABLE]) == NEEDS_REVIEW
    assert case_conclusion([NO_ISSUE, NOT_CHECKABLE, FAILED]) == FAILED
    assert case_conclusion([NO_ISSUE, NO_ISSUE]) == NO_ISSUE
    assert case_conclusion([]) == NOT_CHECKABLE


def test_profile_when_controls_applicability():
    r = rule(condition={"type": "required_empty", "fields": ["w"]}, profile_when={"surgery": True})
    surgery_hit = {"profile": {"surgery": True}, "documents": [{"doc_type": "TW", "fields": {"w": [""]}}]}
    assert RuleEngine().run_case([r], build_case(surgery_hit))[0].status == "hit"
    vaginal = {"profile": {"surgery": False}, "documents": [{"doc_type": "TW", "fields": {"w": [""]}}]}
    res = RuleEngine().run_case([r], build_case(vaginal))[0]
    assert res.status == "skipped" and "不适用" in res.reason
    unknown = {"profile": {}, "documents": [{"doc_type": "TW", "fields": {"w": [""]}}]}
    res = RuleEngine().run_case([r], build_case(unknown))[0]
    assert res.status == "skipped" and "未填写" in res.reason
    # 规则落库再读出，适用条件保持不变
    row = r.to_row()
    assert row["profile_when_json"] == {"surgery": True} and row["params_json"] == {}
    assert Rule.from_row({**row, "id": 1, "updated_at": "t"}).profile_when == {"surgery": True}
