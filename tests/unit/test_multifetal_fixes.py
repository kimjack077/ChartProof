"""双胎/多胎（双胞胎/三胎等）程序判定与误报拦截回归测试。"""

from __future__ import annotations

import json

from test_review_regressions import FakeLlm, _add_doc, _new_store

from chartproof_v8.audit import (
    _find_import_case,
    _is_multi_fetal_false_positive,
    _main_inpatient_no,
    _parse_findings,
    run_audit,
)
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.timeline import DocPacket, build_case_digest

FHR_TABLE = (
    "|日期|时间|胎心（分/次）|宫缩|胎动|备注|\n"
    "|---|---|---|---|---|---|\n"
    "|2026-12-24|16:00|142/153|不规律|好| |\n"
    "|2026-12-24|17:00|153/160|不规律|好| |\n"
    "|2026-12-24|17:30|135/143|不规律|好| |\n"
)


def _xse_doc(number: str, doc_id: int, title: str = "新生婴儿出生记录") -> DocPacket:
    return DocPacket(
        "XSE",
        title,
        [(1, f"姓名: 测试之子  病案号: {number}\n出生时间：2026-12-24 16:30")],
        doc_id=doc_id,
    )


def test_birth_record_branch_suffixes_detect_twins_triplets_and_hyphen_forms():
    twins = build_case_digest([_xse_doc("1009857_2", 96), _xse_doc("1009857_1", 97)])
    assert twins.multi_fetal["detected"] is True
    assert twins.multi_fetal["type"] == "双胎"
    assert twins.multi_fetal["birth_record_numbers"] == ["1009857_1", "1009857_2"]
    assert twins.multi_fetal["birth_record_bases"] == ["1009857"]
    assert "双胎" in twins.metrics["multiple_gestation"]
    prompt = twins.to_prompt_text()
    assert "多胎妊娠程序判定" in prompt
    assert "1009857_2" in prompt and "1009857_1" in prompt
    assert "多胎妊娠" in twins.detected_events

    triplets = build_case_digest([_xse_doc(f"1009857_{i}", i) for i in (1, 2, 3)])
    assert triplets.multi_fetal["type"] == "三胎"
    assert "三胎" in triplets.metrics["multiple_gestation"]

    hyphen = build_case_digest([_xse_doc("1009857-1", 1), _xse_doc("1009857-2", 2)])
    assert hyphen.multi_fetal["detected"] is True
    assert hyphen.multi_fetal["type"] == "双胎"

    # 主号不同或仅一份带副号的出生记录不能误判为多胎
    different_base = build_case_digest([_xse_doc("1009857_1", 1), _xse_doc("1009858_1", 2)])
    assert different_base.multi_fetal["detected"] is False
    assert "multiple_gestation" not in different_base.metrics
    single = build_case_digest([_xse_doc("1009857_1", 1)])
    assert single.multi_fetal["detected"] is False


def test_twin_fetal_heart_pairs_detected_and_not_treated_as_blood_pressure():
    digest = build_case_digest([DocPacket("DC", "待产记录", [(1, FHR_TABLE)], doc_id=30)])
    assert digest.multi_fetal["detected"] is True
    assert digest.multi_fetal["type"] == "双胎/多胎"
    assert set(digest.multi_fetal["twin_fetal_heart_values"]) == {"142/153", "153/160", "135/143"}
    assert "narrow_pulse_pressure_bp" not in digest.metrics
    assert "胎心列双值" in digest.metrics["multiple_gestation"]
    assert "142/153" in digest.metrics["multiple_gestation"]
    assert "142/153" in digest.to_prompt_text()

    # 同一行先胎心双值后血压：只识别真正的血压 110/98，不把 142/153 当血压
    mixed = build_case_digest([DocPacket("DC", "待产记录", [(1, "胎心 142/153 血压 110/98")])])
    assert mixed.metrics["narrow_pulse_pressure_bp"] == ["DC P1: 110/98 (脉压=12)"]

    # 表格中血压列正常保留检测，胎心列双值不进入窄脉压指标
    mixed_table = (
        "|日期|时间|胎心（分/次）|血压|\n|---|---|---|---|\n"
        "|2026-12-24|16:00|142/153|110/98|\n"
    )
    table_digest = build_case_digest([DocPacket("DC", "待产记录", [(1, mixed_table)])])
    assert table_digest.metrics["narrow_pulse_pressure_bp"] == ["DC P1: 110/98 (脉压=12)"]


def test_multifetal_filter_keeps_real_problems_and_suppresses_false_positives():
    twins_ctx = build_case_digest([_xse_doc("1009857_2", 96), _xse_doc("1009857_1", 97)]).multi_fetal
    fhr_ctx = build_case_digest([DocPacket("DC", "待产记录", [(1, FHR_TABLE)], doc_id=30)]).multi_fetal

    birth_fp = {
        "title": "两份出生记录病案号不一致",
        "reason": "两份出生记录病案号不一致，无法确认是否为同一新生儿或副号填写错误。",
        "evidence": "姓名: 余越越之子  病案号: 1009857_2；姓名: 余越越之子  病案号: 1009857_1",
        "suggestion": "",
    }
    assert _is_multi_fetal_false_positive(birth_fp, twins_ctx) is True
    # 真实不同主号的病案号矛盾不得被误拦截
    assert _is_multi_fetal_false_positive(
        {**birth_fp, "evidence": "病案号: 1009857_2；病案号: 1009999_1"}, twins_ctx
    ) is False

    fhr_fp = {
        "title": "胎心记录数值异常（舒张压样数值高于收缩压，脉压为负）",
        "reason": "胎心（分/次）列记录为“142/153”，后一数值大于前一数值，疑为血压误录，属数值异常。",
        "evidence": "|2026-12-24|16:00|142/153|不规律|好| |",
        "suggestion": "核实",
    }
    assert _is_multi_fetal_false_positive(fhr_fp, fhr_ctx) is True
    # 真正的血压脉压差问题（标题/原因未涉及胎心）不得被拦截
    assert _is_multi_fetal_false_positive(
        {
            "title": "血压脉压差过窄",
            "reason": "血压 110/98，脉压 12mmHg",
            "evidence": "|2026-12-24|16:00|110/98|",
            "suggestion": "核实",
        },
        fhr_ctx,
    ) is False
    # 不在胎心双值集合中的数值异常不得被拦截
    assert _is_multi_fetal_false_positive(
        {**fhr_fp, "reason": "胎心 180/175 数值异常", "evidence": "|2026-12-24|16:00|180/175|"},
        fhr_ctx,
    ) is False


def test_multifetal_filter_after_masked_evidence_restore():
    raw_pages = {
        1: "姓名: 测试之子  病案号: 1009857_1\n出生时间：2026-12-24 16:30",
        2: "姓名: 测试之子  病案号: 1009857_2\n出生时间：2026-12-24 16:31",
    }
    digest = build_case_digest([_xse_doc("1009857_1", 1), _xse_doc("1009857_2", 2)], admission_date="2026-12-24")
    session = Deidentifier().create_session(
        identities=[{"patient_name": "测试", "inpatient_no": "1009857_1"}],
        admission_date="2026-12-24",
    )
    docs = [
        {"id": 1, "doc_type": "XSE", "title": "新生婴儿出生记录", "page_count": 1},
        {"id": 2, "doc_type": "XSE", "title": "新生婴儿出生记录", "page_count": 1},
    ]
    masked_pages = {(doc_id, 1): session.mask(text) for doc_id, text in raw_pages.items()}
    masked_digest = session.mask(digest.to_prompt_text())
    answer = {
        "findings": [
            {
                "severity": "高",
                "category": "跨文书矛盾",
                "title": "两份出生记录病案号不一致",
                "document_title": "跨文书",
                "page": 1,
                "evidence": session.mask("姓名: 测试之子  病案号: 1009857_2；姓名: 测试之子  病案号: 1009857_1"),
                "reason": "两份出生记录病案号不一致，无法确认是否为同一新生儿或副号填写错误。",
                "suggestion": "",
            }
        ]
    }
    rows = _parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=docs,
        masked_digest=masked_digest,
        masked_pages=masked_pages,
        session=session,
        multi_fetal=digest.multi_fetal,
    )
    assert rows == []


def test_run_audit_filters_multifetal_false_positives_and_prompt_guides(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "多胎测试", "inpatient_no": "1009857", "admission_date": "2026-12-24"})
        dc_id = _add_doc(store, case["id"], "待产记录", "DC", FHR_TABLE)
        _add_doc(
            store,
            case["id"],
            "新生婴儿出生记录",
            "XSE",
            "山东大学齐鲁第二医院\n新生婴儿出生记录\n姓名: 多胎测试之子  病案号: 1009857_2\n出生时间：2026-12-24 16:30",
        )
        _add_doc(
            store,
            case["id"],
            "新生婴儿出生记录",
            "XSE",
            "山东大学齐鲁第二医院\n新生婴儿出生记录\n姓名: 多胎测试之子  病案号: 1009857_1\n出生时间：2026-12-24 16:32",
        )
        _add_doc(store, case["id"], "生命体征记录单", "TZ", "2026-12-24 16:00 血压 110/98")
        # 旧版本已入库的 pending 误报：再次审核时应由撤回谓词清理
        seed_run = store.create_audit_run(case["id"])
        store.replace_findings(
            case["id"],
            seed_run,
            [
                {
                    "title": "胎心记录数值异常（舒张压样数值高于收缩压，脉压为负）",
                    "category": "临床逻辑",
                    "severity": "高",
                    "document_id": dc_id,
                    "document_title": "待产记录",
                    "page": 1,
                    "evidence": "|2026-12-24|16:00|142/153|不规律|好| |",
                    "reason": "胎心（分/次）列记录为142/153，疑为血压误录，属数值异常。",
                    "suggestion": "核实",
                },
                {
                    "title": "两份出生记录病案号不一致",
                    "category": "跨文书矛盾",
                    "severity": "高",
                    "document_id": None,
                    "document_title": "跨文书",
                    "page": 1,
                    "evidence": "姓名: 多胎测试之子  病案号: 1009857_2；姓名: 多胎测试之子  病案号: 1009857_1",
                    "reason": "两份出生记录病案号不一致，无法确认是否为同一新生儿或副号填写错误。",
                    "suggestion": "核实",
                },
            ],
        )
        fake = FakeLlm(
            {
                "findings": [
                    {
                        "severity": "高",
                        "category": "临床逻辑",
                        "title": "胎心记录数值异常（舒张压样数值高于收缩压，脉压为负）",
                        "document_title": "待产记录",
                        "page": 1,
                        "evidence": "|2026-12-24|16:00|142/153|不规律|好| |",
                        "reason": "胎心（分/次）列记录为142/153，疑为血压误录，属数值异常。",
                        "suggestion": "核实",
                    },
                    {
                        "severity": "高",
                        "category": "跨文书矛盾",
                        "title": "两份出生记录病案号不一致",
                        "document_title": "跨文书",
                        "page": 1,
                        "evidence": "姓名: 多胎测试之子  病案号: 1009857_2；姓名: 多胎测试之子  病案号: 1009857_1",
                        "reason": "两份出生记录病案号不一致，无法确认是否为同一新生儿或副号填写错误。",
                        "suggestion": "核实",
                    },
                    {
                        "severity": "高",
                        "category": "临床逻辑",
                        "title": "血压脉压差过窄疑为录入错误",
                        "document_title": "生命体征记录单",
                        "page": 1,
                        "evidence": "2026-12-24 16:00 血压 110/98",
                        "reason": "脉压差仅12mmHg，需核实",
                        "suggestion": "核实",
                    },
                ]
            }
        )
        fake.settings = {"max_tokens": 4096, "mask": False, "shift_dates": False}
        old_ids = {f["id"] for f in store.list_findings(case["id"])}
        result = run_audit(paths, store, fake, case["id"])
        assert [f["title"] for f in result["findings"]] == ["血压脉压差过窄疑为录入错误"]
        assert old_ids.isdisjoint({f["id"] for f in result["findings"]})
        prompt = fake.prompts[0]
        assert "多胎妊娠程序判定" in prompt
        assert "双胎" in prompt
        assert "142/153" in prompt and "1009857_2" in prompt
        assert "程序判定口径" in prompt
    finally:
        store.close()


def test_hyphen_branch_grouping_and_guard_import_rules(tmp_path):
    assert _main_inpatient_no("1009857_1") == "1009857"
    assert _main_inpatient_no("1009857-1") == "1009857"
    assert _main_inpatient_no("ZY2026-001") == "ZY2026-001"
    assert _main_inpatient_no("2026-001") == "2026-001"
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "多胎", "inpatient_no": "1009857-1"})
        assert _find_import_case(store, {"inpatient_no": "1009857-2"})["id"] == case["id"]
        assert _find_import_case(store, {"inpatient_no": "1009857_2"})["id"] == case["id"]
        assert _find_import_case(store, {"inpatient_no": "1009858-1"}) is None
    finally:
        store.close()


def test_deidentifier_masks_sibling_branch_numbers_when_registered_branch():
    session = Deidentifier().create_session(
        identities=[{"patient_name": "测试", "inpatient_no": "1009857_1"}],
        admission_date="2026-12-24",
    )
    raw = "病案号1009857_1、1009857_2、1009857-2，主号1009857，其他10098571"
    masked = session.mask(raw)
    assert "1009857_1" not in masked and "1009857_2" not in masked and "1009857-2" not in masked
    assert "主号1009857" not in masked
    assert "【患者1住院号】_1" in masked and "【患者1住院号】_2" in masked and "【患者1住院号】-2" in masked
    assert "10098571" in masked
    assert session.restore(masked) == raw
