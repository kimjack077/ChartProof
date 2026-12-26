"""针对第二轮独立审查发现问题的回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

from chartproof_v8.audit import _parse_findings
from chartproof_v8.config import V8Paths
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.rectification import _is_name_text, _split_combined_name
from chartproof_v8.store import V8Store
from chartproof_v8.timeline import DocPacket, build_case_digest


def _store(tmp_path: Path) -> tuple[V8Paths, V8Store]:
    paths = V8Paths(data_dir=tmp_path / "data")
    paths.ensure_dirs()
    return paths, V8Store(paths)


def test_combined_five_char_signature_split_supports_three_plus_two_and_rejects_elsewhere():
    # 普通 OCR 区域不得把 5 字连写当作单个人名；底部签名才允许拆分
    assert not _is_name_text("黄蓉崔志星")
    assert _is_name_text("黄蓉崔志星", allow_combined=True)
    # 2+3 拆法（左侧“张士”以“士”结尾不合法）失败时，回退到 3+2 拆法
    split = _split_combined_name("张士明王芳", [0, 0, 100, 10])
    assert split == [("张士明", [0, 0, 60.0, 10]), ("王芳", [60.0, 0, 100, 10])]
    assert _split_combined_name("黄蓉崔志星", [0, 0, 100, 10]) == []
    # 名单能唯一确定拆法时才自动拆分
    assert _split_combined_name("黄蓉崔志星", [0, 0, 100, 10], ["黄蓉", "崔志星"]) == [
        ("黄蓉", [0, 0, 40.0, 10]),
        ("崔志星", [40.0, 0, 100, 10]),
    ]
    # 无法拆成两个合法姓名时不硬拆
    assert _split_combined_name("检查者签名", [0, 0, 100, 10]) == []


def test_derived_inpatient_suffixes_beyond_one_are_masked_and_restored():
    session = Deidentifier().create_session(
        identities=[{"patient_name": "张三", "inpatient_no": "1008213"}],
        admission_date="2026-01-01",
    )
    text = "住院号1008213_2、1008213_12，主号1008213，其他10082131"
    masked = session.mask(text)
    assert "【患者1住院号】_2" in masked
    assert "【患者1住院号】_12" in masked
    # 主号与更长数字不应被误伤
    assert "主号【患者1住院号】" in masked
    assert "10082131" in masked
    assert session.restore(masked) == text


def test_missing_claim_length_check_uses_restored_evidence():
    session = Deidentifier().create_session(
        identities=[{"patient_name": "欧阳娜娜", "inpatient_no": "1008213"}],
        admission_date="2025-01-01",
    )
    masked = session.mask("欧阳娜娜未签名记录本页末空白")
    docs = [{"id": 1, "doc_type": "HL", "title": "护理记录", "page_count": 1}]
    answer = {
        "findings": [
            {
                "severity": "中",
                "category": "记录规范",
                "title": "签名缺失",
                "document_title": "护理记录",
                "page": 1,
                "evidence": masked,
                "reason": "签名缺失",
                "suggestion": "补签",
            }
        ]
    }
    parsed = _parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=docs,
        masked_pages={(1, 1): masked},
        masked_digest=masked,
        session=session,
    )
    assert parsed[0]["evidence"] == "欧阳娜娜未签名记录本页末空白"
    assert parsed[0]["evidence_verified"] is False


def test_fetal_range_requires_fetal_context():
    false_positive = build_case_digest([DocPacket("DC", "待产记录", [(1, "术中出血量 170~180 ml，尿量 110/98 配比")])])
    assert "胎心异常" not in false_positive.detected_events
    assert not false_positive.metrics.get("narrow_pulse_pressure_bp")
    positive = build_case_digest([DocPacket("DC", "待产记录", [(1, "胎心率 170~180 次/分；血压 110/98")])])
    assert "胎心异常" in positive.detected_events
    assert positive.metrics["narrow_pulse_pressure_bp"] == ["DC P1: 110/98 (脉压=12)"]


def test_duplicate_timestamps_counted_from_parsed_records_and_key_events_snippets_populated():
    duplicate = build_case_digest(
        [
            DocPacket(
                "DC",
                "待产记录",
                [
                    (
                        1,
                        "2026-11-29 08:00 体温36.5 记录时间 2026-11-29 08:00\n"
                        "2026-11-29 09:00 体温36.6\n"
                        "2026-11-29 08:00 脉搏80 跌倒风险已评估",
                    )
                ],
            )
        ]
    )
    assert duplicate.metrics["duplicate_timestamps_count"] == 1
    assert duplicate.metrics["duplicate_timestamps"] == ["DC: 2026-11-29 08:00"]
    assert duplicate.key_event_snippets == ["[DC P1] 2026-11-29 08:00 脉搏80 跌倒风险已评估"]
    # 同一时间只写在记录正文里，不再被当成两条记录重复计数
    inline_only = build_case_digest(
        [DocPacket("DC", "待产记录", [(1, "2026-11-29 08:00 体温36.5 记录时间 2026-11-29 08:00")])]
    )
    assert "duplicate_timestamps_count" not in inline_only.metrics


def test_audit_stamp_tracks_knowledge_changes_and_keeps_legacy_records_compatible(tmp_path):
    paths, store = _store(tmp_path)
    try:
        cid = store.create_case({"patient_name": "规则指纹样例"})["id"]
        doc_id = store.add_document(
            cid,
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/待产记录.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "08:00 胎心140", "blocks": []}],
        )
        docs = store.list_documents(cid)
        run_id = store.create_audit_run(cid, input_stamp=store.audit_input_stamp(store.get_case(cid) or {}, docs))
        store.finish_audit_run(run_id, status="ok", pages_total=1, pages_included=1, total_tokens=10)
        assert store.case_stats(cid)["audit_coverage"] == "full"

        entry = store.knowledge.list()[0]
        store.knowledge.save(entry["id"], body=(entry.get("body") or "") + "\n- 新增审核规则")
        assert store.case_stats(cid)["audit_coverage"] == "changed"

        # 升级前写入的旧指纹（不含规则/模型配置）继续视为与当前输入匹配，不误报“变更待审”
        legacy_cid = store.create_case({"patient_name": "历史审核样例"})["id"]
        legacy_doc = store.add_document(
            legacy_cid,
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/待产记录.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "08:00 胎心140", "blocks": []}],
        )
        legacy_docs = store.list_documents(legacy_cid)
        legacy_stamp = V8Store._legacy_audit_input_stamp(legacy_doc and (store.get_case(legacy_cid) or {}), legacy_docs)
        legacy_run = store.create_audit_run(legacy_cid, input_stamp=legacy_stamp)
        store.finish_audit_run(legacy_run, status="ok", pages_total=1, pages_included=1, total_tokens=10)
        assert doc_id and legacy_doc
        assert store.case_stats(legacy_cid)["audit_coverage"] == "full"
    finally:
        store.close()


def test_finding_match_strips_only_document_tag_prefixes_not_event_time_anchors():
    base = {"document_id": 1, "page": 1, "category": "临床逻辑", "title": "胎心异常未复查", "reason": "未复查", "status": "dismissed"}
    old = {**base, "evidence": "[DC P1] 08:00 胎心100"}
    new = {**base, "evidence": "08:00 胎心100"}
    assert V8Store._finding_match_score(old, new) == 1.0
    # 方括号中的时间是事件锚点，不能被当作文书标签前缀剥离，否则会把不同时间的新事件误当旧问题
    old_ev = {**base, "evidence": "[2026-12-20 10:00] 胎心100"}
    new_ev = {**base, "evidence": "[2026-12-20 20:00] 胎心100"}
    assert V8Store._finding_match_score(old_ev, new_ev) == 0.0
