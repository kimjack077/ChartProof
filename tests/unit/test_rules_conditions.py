"""条件处理器、表达式、值归一化测试。"""

from __future__ import annotations

import pytest

from chartproof.core.rules import Rule, RuleEngine
from chartproof.core.rules.conditions import EvalContext
from chartproof.core.rules.context import DictionarySet
from chartproof.core.rules.expressions import evaluate
from chartproof.core.rules.testcases import build_case
from chartproof.core.rules.values import normalize, parse_datetime, parse_number, parse_time


def rule(**kw) -> Rule:
    base = {"rule_no": "R-DC-99", "name": "测试规则", "tier": "L1", "output_kind": "issue", "message": "命中：{fields}"}
    base.update(kw)
    return Rule.model_validate(base)


def run(r: Rule, spec: dict, dicts: DictionarySet | None = None):
    engine = RuleEngine(dictionaries=dicts)
    return engine.run_case([r], build_case(spec, dicts))


def status(r: Rule, spec: dict, dicts: DictionarySet | None = None) -> str:
    """主结果状态。一条规则在同一份文书上最多两条结果（命中 + 部分条目待复核）。"""
    results = run(r, spec, dicts)
    assert 1 <= len(results) <= 2, [(x.status, x.reason) for x in results]
    assert all(x.rule_no == r.rule_no for x in results)
    return results[0].status


# ------------------------------------------------------------------ 归一化
def test_normalize_handles_fullwidth_and_formats():
    assert parse_number("１２３．５") == 123.5
    assert parse_number("36.5℃") == 36.5
    assert parse_number("107/69") == 107
    assert parse_datetime("2026年11月28日 15：44") is not None
    assert parse_datetime("2026-11-28 15:44").hour == 15
    assert parse_time("７：０５").hour == 7
    assert parse_time("25:00") is None
    value, vtype = normalize("2026/1/5", "date")
    assert vtype == "date" and value.year == 2026 and value.day == 5
    assert normalize("2026-13-40", "date") == (None, None)
    assert normalize("  ", "text") == (None, None)
    assert normalize("卧床", "number") == (None, None)
    assert normalize("√", "bool") == (True, "bool")


# ------------------------------------------------------------------ 必填/空项
def test_required_empty_plain_and_special_values():
    r = rule(condition={"type": "required_empty", "fields": ["weight"], "ignore_values": ["卧床"]})
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"weight": [None]}}]}) == "hit"
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"weight": ["卧床"]}}]}) == "miss"
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"weight": [{"raw": "卧床", "value": None, "value_type": "number"}]}}]}) == "miss"
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"weight": ["62.5"]}}]}) == "miss"
    # 模板没有定义该字段 → 跳过，而不是判错
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"other": ["x"]}}]}) == "skipped"


def test_required_empty_row_wise_reports_row():
    r = rule(condition={"type": "required_empty", "fields": ["T", "P"]}, message="第{row}行缺少 {fields}")
    res = run(r, {"documents": [{"doc_type": "TZ", "fields": {"T": ["36.5", "", "36.8"], "P": ["80", "78", "76"]}}]})[0]
    assert res.status == "hit"
    assert len(res.outs) == 1 and "T" in res.outs[0].message and "第2行" in res.outs[0].message
    assert res.outs[0].evidence[0].page_index == 1  # 空单元格自身带位置


def test_pair_fields():
    r = rule(condition={"type": "pair", "fields": ["stool_count", "stool_amount"]}, message="第{row}行")
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"stool_count": ["1", "2"], "stool_amount": ["100", ""]}}]}) == "hit"
    assert status(r, {"documents": [{"doc_type": "TW", "fields": {"stool_count": ["1", ""], "stool_amount": ["100", ""]}}]}) == "miss"


# ------------------------------------------------------------------ 时间
def test_time_order():
    r = rule(condition={"type": "time_order", "earlier": "admission", "later": "discharge"})
    ok = {"documents": [{"doc_type": "TZ", "fields": {"admission": ["2026-11-28 08:00"], "discharge": ["2026-11-30 08:00"]}}]}
    assert status(r, ok) == "miss"
    bad = {"documents": [{"doc_type": "TZ", "fields": {"admission": ["2026-11-30 08:00"], "discharge": ["2026-11-28 08:00"]}}]}
    assert status(r, bad) == "hit"
    empty = {"documents": [{"doc_type": "TZ", "fields": {"admission": [""], "discharge": ["2026-11-28 08:00"]}}]}
    assert status(r, empty) == "skipped"
    gap = rule(condition={"type": "time_order", "earlier": "a", "later": "b", "max_gap_minutes": 60})
    assert status(gap, {"documents": [{"doc_type": "TZ", "fields": {"a": ["08:00"], "b": ["10:00"]}}]}) == "hit"


def test_max_gap_hits_only_beyond_threshold():
    r = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240}, message="{prev_time}→{next_time} {gap}")
    ok = {"documents": [{"doc_type": "DC", "fields": {"fh": ["2026-01-01 06:00", "2026-01-01 09:30", "2026-01-01 13:00"]}}]}
    assert status(r, ok) == "miss"
    bad = {"documents": [{"doc_type": "DC", "fields": {"fh": ["2026-01-01 06:00", "2026-01-01 09:30", "2026-01-01 14:30"]}}]}
    res = run(r, bad)[0]
    assert res.status == "hit" and "5.0小时" in res.outs[0].message
    assert status(r, {"documents": [{"doc_type": "DC", "fields": {"fh": ["2026-01-01 06:00"]}}]}) == "skipped"


def test_max_gap_time_only_crossing_midnight_goes_to_review():
    r = rule(condition={"type": "max_gap", "field": "fh", "threshold_minutes": 240})
    spec = {"documents": [{"doc_type": "DC", "fields": {"fh": ["23:00", "01:00", "05:30"]}}]}
    res = run(r, spec)[0]
    assert res.status == "needs_review" and res.outs[0].reason_type == "跨午夜缺日期"


def test_frequency_every_minutes_and_anchors():
    r = rule(
        condition={"type": "frequency", "field": "t", "every_minutes": 120, "start_field": "start", "duration_minutes": 240, "tolerance_minutes": 20},
        message="缺少 {missing}",
    )
    ok = {"documents": [{"doc_type": "TZ", "fields": {"start": ["2026-01-01 10:00"], "t": ["2026-01-01 10:05", "2026-01-01 12:10", "2026-01-01 14:00"]}}]}
    assert status(r, ok) == "miss"
    bad = {"documents": [{"doc_type": "TZ", "fields": {"start": ["2026-01-01 10:00"], "t": ["2026-01-01 10:05", "2026-01-01 14:00"]}}]}
    res = run(r, bad)[0]
    assert res.status == "hit" and "01-01 12:00" in res.outs[0].message

    anchor = rule(
        condition={"type": "frequency", "field": "t", "anchor_times": ["07:00", "15:00", "21:00"], "start_field": "s", "end_field": "e", "tolerance_minutes": 30},
        message="缺少 {missing}",
    )
    day = {"documents": [{"doc_type": "TZ", "fields": {"s": ["2026-01-01 07:00"], "e": ["2026-01-01 23:00"], "t": ["2026-01-01 07:10", "2026-01-01 14:40", "2026-01-01 21:05"]}}]}
    assert status(anchor, day) == "miss"
    day["documents"][0]["fields"]["t"] = ["2026-01-01 07:10", "2026-01-01 14:40"]
    res = run(anchor, day)[0]
    assert res.status == "hit" and "01-01 21:00" in res.outs[0].message

    per_day = rule(condition={"type": "frequency", "field": "t", "per_day": 3})
    assert status(per_day, {"documents": [{"doc_type": "TZ", "fields": {"t": ["2026-01-01 07:00", "2026-01-01 15:00"]}}]}) == "hit"
    assert status(per_day, {"documents": [{"doc_type": "TZ", "fields": {"t": ["2026-01-01 07:00", "2026-01-01 15:00", "2026-01-01 21:00"]}}]}) == "miss"


FREQ_DICTS = DictionarySet.from_rows(
    [
        {"dict_type": "frequency_codes", "term": "q2h", "aliases": ["Q2H", "每2小时"], "attrs": {"every_minutes": 120}, "enabled": 1},
        {"dict_type": "frequency_codes", "term": "tid", "aliases": ["TID"], "attrs": {"per_day": 3}, "enabled": 1},
        {"dict_type": "order_terms", "term": "胎心监测", "aliases": ["胎心监护", "持续胎心监护"], "attrs": {}, "enabled": 1},
    ]
)


def _order_rule(**kw) -> Rule:
    params = {"order_term": "胎心监测", "record_field": "fh", "tolerance_minutes": 20}
    params.update(kw)
    return rule(rule_no="R-DC-03", condition={"type": "order_frequency", **params}, doc_types=["DC"], rule_family="order_frequency")


def _order_case(freq: str, times: list[str], start="2026-01-01 08:00", stop="2026-01-01 20:00"):
    return {
        "documents": [
            {"id": 1, "doc_type": "YZ", "fields": {"order_content": ["胎心监测"], "order_frequency": [freq], "order_start": [start], "order_stop": [stop]}},
            {"id": 2, "doc_type": "DC", "fields": {"fh": times}},
        ]
    }


def test_order_frequency_follows_doctor_order():
    r = _order_rule()
    ok = _order_case("q2h", ["2026-01-01 08:00", "2026-01-01 10:00", "2026-01-01 12:05", "2026-01-01 14:00", "2026-01-01 16:00", "2026-01-01 18:00", "2026-01-01 20:00"])
    assert status(r, ok, FREQ_DICTS) == "miss"
    bad = _order_case("q2h", ["2026-01-01 08:00", "2026-01-01 10:00", "2026-01-01 16:00", "2026-01-01 18:00", "2026-01-01 20:00"])
    res = run(r, bad, FREQ_DICTS)[0]
    assert res.status == "hit" and "q2h" in res.outs[0].message and res.outs[0].loc_key.startswith("R-DC-03:2")
    # 每日次数型频次
    assert status(r, _order_case("tid", ["2026-01-01 08:00", "2026-01-01 15:00"]), FREQ_DICTS) == "hit"


def test_order_frequency_edge_cases():
    r = _order_rule()
    no_order = {"documents": [{"id": 1, "doc_type": "YZ", "fields": {"order_content": ["会阴擦洗"]}}, {"id": 2, "doc_type": "DC", "fields": {"fh": ["08:00"]}}]}
    assert status(r, no_order, FREQ_DICTS) == "skipped"  # 无医嘱也无默认口径
    assert status(r, _order_case("q7h", ["08:00"]), FREQ_DICTS) == "needs_review"  # 频次代码不在词典
    assert status(r, _order_case("q2h", [""]), FREQ_DICTS) == "needs_review"  # 医嘱存在但本单无记录
    default_rule = _order_rule(default_every_minutes=240)
    spec = {"documents": [{"id": 2, "doc_type": "DC", "fields": {"fh": ["2026-01-01 08:00", "2026-01-01 14:00"]}}]}
    res = run(default_rule, spec, FREQ_DICTS)[0]
    assert res.status == "hit" and res.outs[0].message.startswith("默认口径")


# ------------------------------------------------------------------ 数值与文本
def test_numeric_range_and_calc():
    r = rule(condition={"type": "numeric_range", "field": "score", "min": 0, "max": 10}, message="{field}={value}")
    res = run(r, {"documents": [{"doc_type": "TW", "fields": {"score": ["3", "12"]}}]})[0]
    assert res.status == "hit" and "12" in res.outs[0].message
    diff = rule(condition={"type": "numeric_calc", "op": "diff", "a": "w1", "b": "w2", "max_abs": 5})
    assert status(diff, {"documents": [{"doc_type": "TW", "fields": {"w1": ["62"], "w2": ["70"]}}]}) == "hit"
    assert status(diff, {"documents": [{"doc_type": "TW", "fields": {"w1": ["62"], "w2": ["64"]}}]}) == "miss"
    total = rule(condition={"type": "numeric_calc", "op": "sum", "fields": ["a", "b"], "target": "total"})
    assert status(total, {"documents": [{"doc_type": "BZ", "fields": {"a": ["100"], "b": ["200"], "total": ["350"]}}]}) == "hit"
    assert status(total, {"documents": [{"doc_type": "BZ", "fields": {"a": ["100"], "b": ["200"], "total": ["300"]}}]}) == "miss"


def test_text_match_modes():
    r = rule(
        condition={"type": "text_match", "field": "route", "mode": "not_in", "values": ["舌下含服", "口服", "肌注", "直肠给药"]},
        message="{value}",
    )
    res = run(r, {"documents": [{"doc_type": "FM", "fields": {"route": ["肠线"]}}]})[0]
    assert res.status == "hit" and "肠线" in res.outs[0].message
    assert status(r, {"documents": [{"doc_type": "FM", "fields": {"route": ["舌下含服"]}}]}) == "miss"
    rx = rule(condition={"type": "text_match", "field": "note", "mode": "regex", "pattern": "设下"})
    assert status(rx, {"documents": [{"doc_type": "FM", "fields": {"note": ["卡孕栓设下含服"]}}]}) == "hit"


DRUG_DICTS = DictionarySet.from_rows(
    [{"dict_type": "drug_route", "term": "卡孕栓", "aliases": ["卡前列甲酯栓"], "attrs": {"allowed": ["舌下含服", "口服", "肌注", "直肠给药"]}, "enabled": 1}]
)


def test_dictionary_match():
    r = rule(condition={"type": "dictionary_match", "term_field": "drug", "value_field": "route", "dict_type": "drug_route"}, message="{term} {value}")

    def case(drug, route):
        return {"documents": [{"doc_type": "FM", "fields": {"drug": [drug], "route": [route]}}]}

    assert status(r, case("卡孕栓", "肠线"), DRUG_DICTS) == "hit"
    assert status(r, case("卡前列甲酯栓", "舌下含服"), DRUG_DICTS) == "miss"  # 别名
    assert status(r, case("卡孕栓", ""), DRUG_DICTS) == "hit"
    assert status(r, case("某新药", "随便"), DRUG_DICTS) == "miss"  # 药名不在词典 → 不判定
    assert status(r, case("卡孕栓", "肠线")) == "skipped"  # 词典为空 → 跳过


def test_fulltext_search_absent_and_present():
    r = rule(condition={"type": "fulltext_search", "patterns": ["肠线"], "must": "absent"}, message="出现“{hit}”")
    res = run(r, {"documents": [{"doc_type": "FM", "text": "卡孕栓 舌下含服\n卡孕栓 肠线 置肛"}]})[0]
    assert res.status == "hit" and res.outs[0].evidence[0].text == "卡孕栓 肠线 置肛"
    assert status(r, {"documents": [{"doc_type": "FM", "text": "卡孕栓 舌下含服"}]}) == "miss"
    p = rule(condition={"type": "fulltext_search", "patterns": ["预产期", "孕周"], "must": "present"}, message="缺少“{hit}”")
    assert status(p, {"documents": [{"doc_type": "DC", "text": "预产期 2026-01-01"}]}) == "hit"


# ------------------------------------------------------------------ 跨文书、区域、应有文书
def test_cross_doc_equal():
    r = rule(condition={"type": "cross_doc_equal", "field": "edc", "docs": ["CC", "CY"]}, rule_family="cross", message="{field}不一致：{values}")
    same = {"documents": [{"id": 1, "doc_type": "CC", "fields": {"edc": ["2026-01-10"]}}, {"id": 2, "doc_type": "CY", "fields": {"edc": ["2026-01-10"]}}]}
    assert status(r, same) == "miss"
    diff = {"documents": [{"id": 1, "doc_type": "CC", "fields": {"edc": ["2026-01-10"]}}, {"id": 2, "doc_type": "CY", "fields": {"edc": ["2026-01-18"]}}]}
    res = run(r, diff)[0]
    assert res.status == "hit" and len(res.outs) == 2
    assert {e.document_id for e in res.outs[0].evidence} == {1, 2}
    only_one = {"documents": [{"id": 1, "doc_type": "CC", "fields": {"edc": ["2026-01-10"]}}, {"id": 2, "doc_type": "CY", "fields": {}}]}
    assert status(r, only_one) == "skipped"


def test_region_presence():
    r = rule(condition={"type": "region_presence", "field": "nurse_sign", "expect": "present"}, message="第{row}行签名缺失")
    res = run(r, {"documents": [{"doc_type": "YZ", "fields": {"nurse_sign": [{"value": True}, {"value": False}]}}]})[0]
    assert res.status == "hit" and "第2行" in res.outs[0].message
    assert status(r, {"documents": [{"doc_type": "YZ", "fields": {"nurse_sign": [{"value": True}, {"value": True}]}}]}) == "miss"
    assert status(r, {"documents": [{"doc_type": "YZ", "fields": {"nurse_sign": [{"value": None}]}}]}) == "needs_review"


def test_document_presence():
    r = rule(
        condition={"type": "document_presence", "expected": ["HC"], "when": {"delivery_mode": ["顺产", "顺转剖"]}, "item_names": {"HC": "核查单"}},
        rule_family="expected_doc",
        requires_profile=["delivery_mode"],
    )
    missing = {"profile": {"delivery_mode": "顺产"}, "documents": [{"id": 1, "doc_type": "TW"}]}
    res = run(r, missing)[0]
    assert res.status == "needs_review" and res.outs[0].reason_type == "应有文书待确认" and "核查单" in res.outs[0].message
    present = {"profile": {"delivery_mode": "顺产"}, "documents": [{"id": 1, "doc_type": "TW"}, {"id": 2, "doc_type": "HC"}]}
    assert status(r, present) == "miss"
    c_section = {"profile": {"delivery_mode": "剖宫产"}, "documents": [{"id": 1, "doc_type": "TW"}]}
    assert status(r, c_section) == "skipped"
    assert status(r, {"profile": {}, "documents": [{"id": 1, "doc_type": "TW"}]}) == "skipped"


def test_followup_required():
    r = rule(condition={"type": "followup_required", "trigger_field": "score", "op": ">=", "value": 4, "measure_field": "measure"}, message="评分{score}分未复评")

    def case(scores, measures):
        return {"documents": [{"doc_type": "TW", "fields": {"score": scores, "measure": measures}}]}

    assert status(r, case(["6"], [""])) == "hit"
    assert status(r, case(["6", "2"], ["", ""])) == "miss"  # 之后有复评
    assert status(r, case(["6"], ["止痛药"])) == "miss"  # 本行有止痛措施
    # 复评分值相同且无措施 → 提示；其后另有低分评估，所以不再判“未复评”
    res = run(r, case(["6", "6", "2"], ["", "", ""]))[0]
    assert res.status == "needs_review" and res.outs[0].reason_type == "复评分值相同"
    # 最后一次仍是 6 分且之后无复评 → 命中；前面的“同分复评”另出一条复核结果
    res = run(r, case(["6", "6"], ["", ""]))
    assert [(x.status, x.outs[0].reason_type) for x in res] == [("hit", ""), ("needs_review", "复评分值相同")]
    assert status(r, case(["2"], [""])) == "miss"


# ------------------------------------------------------------------ 表达式
def test_expression_conditions():
    r = rule(condition={"type": "expression", "expr": {"and": [{"var": ["w1"]}, {">=": [{"var": ["w1"]}, 4000]}]}}, message="体重≥4000")
    assert status(r, {"documents": [{"doc_type": "XSE", "fields": {"w1": ["4150"]}}]}) == "hit"
    assert status(r, {"documents": [{"doc_type": "XSE", "fields": {"w1": ["3200"]}}]}) == "miss"
    assert status(r, {"documents": [{"doc_type": "XSE", "fields": {}}]}) == "skipped"  # 引用的字段缺失
    any_r = rule(condition={"type": "expression", "expr": {"any": ["score", ">=", 4]}})
    assert status(any_r, {"documents": [{"doc_type": "TW", "fields": {"score": ["2", "5"]}}]}) == "hit"
    text_r = rule(condition={"type": "expression", "expr": {"text_has": "患者拒绝"}})
    assert status(text_r, {"documents": [{"doc_type": "FM", "text": "卡孕栓 患者拒绝"}]}) == "hit"
    assert status(text_r, {"documents": [{"doc_type": "FM", "text": "卡孕栓 舌下含服"}]}) == "miss"
    bad = rule(condition={"type": "expression", "expr": {"nope": [1]}})
    assert status(bad, {"documents": [{"doc_type": "DC", "fields": {"x": ["1"]}}]}) == "error"


@pytest.mark.parametrize(
    "expr,expected",
    [
        ({"if": [{">": [{"var": ["a"]}, 1]}, "大", "小"]}, "大"),
        ({"missing": {"var": "zz"}}, True),
        ({"in": ["a", ["a", "b"]]}, True),
        ({"contains": [{"var": "t"}, "破膜"]}, True),
        ({"regex": [{"var": "t"}, "\\d{4}-\\d{2}"]}, True),
        ({"max": "n"}, 9.0),
        ({"count": "n"}, 3),
        ({"or": [False, {"==": [1, 1]}]}, True),
        ({"doc_type": "T"}, True),
        ({"all": ["n", ">=", 1]}, True),
    ],
)
def test_expression_operators(expr, expected):
    case = build_case(
        {
            "documents": [
                {
                    "id": 1,
                    "doc_type": "T",
                    "fields": {"a": [5], "t": [{"value": "破膜时间 2026-01-01", "value_type": "text"}], "n": [3, 9, 1]},
                }
            ]
        }
    )
    ctx = EvalContext(rule(condition={"type": "manual"}, tier="L3", output_kind="checklist"), None, case.documents[0], RuleEngine())
    assert evaluate(expr, ctx) == expected


# ------------------------------------------------------------------ 条件必填
def test_required_when():
    r = rule(condition={"type": "required_when", "when_field": "order_content", "contains_any": ["会诊"], "required_field": "exec_time"}, message="第{row}行“{when}”未执行")
    spec = {"documents": [{"doc_type": "YZ", "fields": {"order_content": ["麻醉会诊", "0.9%氯化钠"], "exec_time": ["", "16:46"]}}]}
    res = run(r, spec)[0]
    assert res.status == "hit" and "第1行" in res.outs[0].message and "麻醉会诊" in res.outs[0].message
    spec["documents"][0]["fields"]["exec_time"] = ["16:40", "16:46"]
    assert status(r, spec) == "miss"
    # 不相关的行不触发
    spec["documents"][0]["fields"] = {"order_content": ["会阴擦洗"], "exec_time": [""]}
    assert status(r, spec) == "miss"
    none = rule(condition={"type": "required_when", "when_field": "order_content", "contains_any": ["会诊"], "required_field": "exec_time", "hit_when_none": True})
    assert status(none, spec) == "hit"
    eq = rule(condition={"type": "required_when", "when_field": "status", "equals_any": ["停滴"], "required_field": "stop_time"})
    assert status(eq, {"documents": [{"doc_type": "CY", "fields": {"status": ["滴注中", "停滴"], "stop_time": ["", ""]}}]}) == "hit"
    assert status(eq, {"documents": [{"doc_type": "CY", "fields": {"status": ["滴注中"], "stop_time": [""]}}]}) == "miss"


def test_dictionary_without_allowed_values_goes_to_review():
    """词条命中但词典未维护允许取值：不硬判，转复核并说明原因（FR-46）。"""
    dicts = DictionarySet.from_rows([{"dict_type": "drug_route", "term": "益母草", "aliases": [], "attrs": {}, "enabled": 1}])
    r = rule(condition={"type": "dictionary_match", "term_field": "drug", "value_field": "route", "dict_type": "drug_route"})
    res = run(r, {"documents": [{"doc_type": "FM", "fields": {"drug": ["益母草"], "route": ["口服"]}}]}, dicts)
    assert [(x.status, x.outs[0].reason_type) for x in res] == [("needs_review", "词典未维护")]
