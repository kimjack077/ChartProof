"""预置数据与标准测试用例（V7 FR-21、6.5、6.7）：预置包可加载、结构自洽，每条自动规则的四类用例全部通过。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chartproof.core.rules.context import DictionarySet
from chartproof.core.rules.engine import RuleEngine
from chartproof.core.rules.stdcases import STANDARD_TYPES, standard_cases
from chartproof.core.rules.testcases import run_test_case
from chartproof.presets import PresetError, load_presets

PRESETS = Path(__file__).resolve().parents[2] / "src" / "chartproof" / "presets"


@pytest.fixture(scope="module")
def pack():
    return load_presets(PRESETS)


@pytest.fixture(scope="module")
def engine(pack):
    return RuleEngine(dictionaries=pack.dictionary_set(), field_labels=pack.field_names, doc_type_labels={d["code"]: d["name"] for d in pack.doc_types})


def test_preset_pack_loads_and_is_complete(pack):
    assert len(pack.doc_types) == 12, "预置应为历年汇总的 12 类文书"
    assert [p["no"] for p in pack.problem_types] == list(range(1, 95)), "问题类型序号应为 1～94 且连续"
    assert len(pack.check_items) == 94, "现场勾选表应为 94 项"
    assert len(pack.quality_standards) == 95, "需求方质量评价标准应为 95 项"
    by_disp = {}
    for item in pack.quality_standards:
        by_disp[item["disposition"]] = by_disp.get(item["disposition"], 0) + 1
    assert by_disp == {"mapped": 19, "candidate": 20, "manual": 22, "out_of_scope": 34}
    assert all(item["confirmation_status"] == "待科室确认" for item in pack.quality_standards)
    assert len(pack.rules) >= 70
    assert len(pack.dictionaries) >= 20
    assert all(p["confirmation_status"] == "待科室确认" for p in pack.problem_types)
    assert all(r.confirmation_status == "待科室确认" for r in pack.rules), "预置规则未获科室书面确认，必须标“待科室确认”"


def test_invalid_year_rule_ignores_merged_resp_bp_and_accepts_real_dates(pack):
    """真实 HIS 文本层会把呼吸与血压合并成“1997/62”，不能被 R-ALL-01 当成错误年份。"""
    patterns = pack.rule_by_no("R-ALL-01").condition.patterns
    assert not any(re.search(p, "体温 36.6 脉搏 98 呼吸 19 血压 97/62") for p in patterns)
    assert not any(re.search(p, "2026年5月1日") for p in patterns)
    assert any(re.search(p, "入院日期 2000-01-05") for p in patterns)
    assert any(re.search(p, "2030年5月1日") for p in patterns)


def test_preset_rules_reference_known_types(pack):
    type_nos = {p["no"] for p in pack.problem_types}
    doc_codes = {d["code"] for d in pack.doc_types}
    for rule in pack.rules:
        assert rule.problem_types and set(rule.problem_types) <= type_nos, rule.rule_no
        assert all(code == "*" or code in doc_codes for code in rule.doc_types), rule.rule_no
    covered = {no for rule in pack.rules for no in rule.problem_types}
    assert len(covered) >= 60, f"规则覆盖的问题类型偏少：{len(covered)}/94"


def test_every_problem_type_is_covered_by_rule_or_manual_item(pack):
    """94 类逐项有去处：要么有规则，要么出现在现场勾选表（人工检查），不得“纳入台账却无人负责”。"""
    by_rules = {no for rule in pack.rules for no in rule.problem_types}
    by_items = {no for item in pack.check_items for no in item["problem_types"]}
    generic = {"其他记录问题", "错别字", "错别字/附注错误"}  # 需通读判断的类型：系统按问题类型自动补人工检查项
    uncovered = [p["name"] for p in pack.problem_types if p["no"] not in by_rules | by_items and p["name"] not in generic]
    assert not uncovered, f"以下问题类型既无规则也不在人工检查项中：{uncovered}"
    assert 8 in by_rules, "分娩/手术/清宫未录应由分娩/手术当日生命体征规则覆盖"


def test_l1_problem_types_have_an_l1_rule(pack):
    """标为 L1 的问题类型必须已有 L1 规则，避免台账把“仅辅助提示”显示成“可自动查”。"""
    l1_types = {no for rule in pack.rules if rule.tier == "L1" for no in rule.problem_types}
    wrong = [p["name"] for p in pack.problem_types if p["tier"] == "L1" and p["no"] not in l1_types]
    assert not wrong, wrong


def test_l3_rules_are_manual_and_carry_check_instruction(pack):
    for rule in pack.rules:
        if rule.tier == "L3":
            assert rule.output_kind == "checklist" and rule.ai_assist and rule.ai_instruction, rule.rule_no
        if rule.tier == "L1":
            assert not rule.ai_assist, "L1 规则不使用大模型（V7 6.5）"


def test_standard_cases_cover_four_types_for_every_auto_rule(pack, engine):
    dictionaries = pack.dictionary_set()
    checked = 0
    for rule in pack.rules:
        cases = standard_cases(rule, dictionaries)
        if rule.tier == "L3":
            assert cases == [], "L3 规则不做命中测试"
            continue
        kinds = {c.case_type for c in cases}
        assert set(STANDARD_TYPES) <= kinds, f"{rule.rule_no} 缺少基本用例：{set(STANDARD_TYPES) - kinds}"
        for case in cases:
            actual = run_test_case(engine, rule, case.spec)
            assert actual == case.expected, f"{rule.rule_no} {case.case_no}（{case.note}）期望 {case.expected}，实际 {actual}"
            assert case.case_no == f"TC-{rule.rule_no}-{case.case_type}"
        checked += 1
    assert checked >= 70


def test_order_frequency_rules_cover_required_situations(pack, engine):
    """医嘱频次规则另需覆盖：频次可解析与不可解析、医嘱起止区间、跨午夜、记录跨页（V7 6.7）。"""
    required = {"freq_unparseable", "order_window", "cross_midnight", "cross_midnight_time_only", "cross_page"}
    for rule in pack.rules:
        if rule.condition.type != "order_frequency":
            continue
        kinds = {c.case_type for c in standard_cases(rule, pack.dictionary_set())}
        assert required <= kinds, f"{rule.rule_no} 缺少 {required - kinds}"


def test_expected_document_rules_cover_profile_situations(pack, engine):
    """应有文书规则另需覆盖：病例概况已填与未填、情形不适用（确认未建立/不适用在服务层测试）。"""
    for rule in pack.rules:
        if rule.condition.type != "document_presence":
            continue
        kinds = {c.case_type for c in standard_cases(rule, pack.dictionary_set())}
        assert {"hit", "miss", "boundary", "normal"} <= kinds, rule.rule_no
        if rule.requires_profile or rule.condition.when:
            assert "profile_missing" in kinds and "not_applicable" in kinds, rule.rule_no


def test_dictionary_dependent_rules_skip_when_dictionary_empty(pack, engine):
    rule = pack.rule_by_no("R-FM-01")
    cases = {c.case_type: c for c in standard_cases(rule, pack.dictionary_set())}
    assert run_test_case(engine, rule, cases["dict_empty"].spec) == "skipped"
    assert run_test_case(engine, rule, cases["no_allowed"].spec) == "needs_review"


def test_preset_samples_are_fabricated(pack):
    """测试用例只使用自造数据（“测试患者甲”“T000001”等）；预置字段名称均为通用名称，不含真实患者信息。"""
    samples = (Path(__file__).resolve().parents[2] / "src" / "chartproof" / "core" / "rules" / "samples.py").read_text(encoding="utf-8")
    assert "测试患者甲" in samples and "T000001" in samples
    assert pack.field_names and all(isinstance(v, str) and v.strip() for v in pack.field_names.values())


# ------------------------------------------------------------------ 加载失败必须指明文件与原因
def _copy_pack(tmp_path: Path) -> Path:
    target = tmp_path / "presets"
    target.mkdir(parents=True)
    for name in ("doc_types", "problem_types", "check_items", "field_names", "dictionaries", "rules", "quality_standards"):
        (target / f"{name}.json").write_bytes((PRESETS / f"{name}.json").read_bytes())
    return target


def test_load_reports_missing_file(tmp_path):
    target = _copy_pack(tmp_path)
    (target / "rules.json").unlink()
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert info.value.file == "rules.json" and "不存在" in info.value.reason


def test_load_reports_broken_json(tmp_path):
    target = _copy_pack(tmp_path)
    (target / "dictionaries.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert info.value.file == "dictionaries.json" and "JSON" in info.value.reason


def test_load_reports_invalid_rule(tmp_path):
    target = _copy_pack(tmp_path)
    data = json.loads((target / "rules.json").read_text(encoding="utf-8"))
    data["rules"][3]["condition"] = {"type": "max_gap", "field": "x"}  # 缺少必填的 threshold_minutes
    (target / "rules.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert info.value.file == "rules.json" and "结构校验失败" in info.value.reason and "threshold_minutes" in info.value.reason


def test_load_reports_unknown_field_and_dangling_reference(tmp_path):
    target = _copy_pack(tmp_path)
    data = json.loads((target / "rules.json").read_text(encoding="utf-8"))
    data["rules"][0]["severity_of_doom"] = 1  # 未知字段：不静默忽略
    (target / "rules.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert "severity_of_doom" in info.value.reason

    target = _copy_pack(tmp_path / "b")
    data = json.loads((target / "check_items.json").read_text(encoding="utf-8"))
    data["check_items"][0]["rules"].append("R-XX-99")
    (target / "check_items.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert info.value.file == "check_items.json" and "R-XX-99" in info.value.reason


def test_load_reports_invalid_quality_standard(tmp_path):
    target = _copy_pack(tmp_path / "qs")
    data = json.loads((target / "quality_standards.json").read_text(encoding="utf-8"))
    data["standards"][0]["rule_nos"].append("R-XX-99")
    (target / "quality_standards.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PresetError) as info:
        load_presets(target)
    assert info.value.file == "quality_standards.json" and "R-XX-99" in info.value.reason

    target2 = _copy_pack(tmp_path / "qs2")
    data2 = json.loads((target2 / "quality_standards.json").read_text(encoding="utf-8"))
    data2["standards"][0]["disposition"] = "未知处置"
    (target2 / "quality_standards.json").write_text(json.dumps(data2, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PresetError) as info2:
        load_presets(target2)
    assert info2.value.file == "quality_standards.json" and "处置方式" in info2.value.reason


def test_dictionary_set_filters_disabled_entries(pack):
    rows = [{"dict_type": "t", "term": "a", "aliases": [], "attrs": {"x": 1}, "enabled": 1}, {"dict_type": "t", "term": "b", "aliases": [], "attrs": {}, "enabled": 0}]
    assert [e["term"] for e in DictionarySet.from_rows(rows).terms("t")] == ["a"]
