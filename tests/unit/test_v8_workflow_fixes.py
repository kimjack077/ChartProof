"""V8 业务流程回归：仅在临时数据库中使用合成 PDF 和固定模型响应。"""

from __future__ import annotations

import json
import re
import sqlite3

import pymupdf
import pytest
from test_rectification import _assign, _pdf_pages_text, _row_signers
from test_review_regressions import FakeLlm, _add_doc, _new_store

from chartproof_v8 import audit, rectification
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.store import V8Store
from chartproof_v8.timeline import DocPacket, build_case_digest


@pytest.fixture
def db(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        yield paths, store
    finally:
        store.close()


def _pdf():
    with pymupdf.open() as doc:
        doc.new_page().insert_text((45, 50), "2025-12-31 08:00 test patient PDF")
        return doc.tobytes()


def test_move_then_delete_original_case_and_restore_missing_pdf(db):
    paths, store = db
    content = _pdf()
    first = audit.auto_import_pdf(paths, store, "原件.pdf", content)
    original = first["document"]
    target = store.create_case({"patient_name": "模拟目标"})
    moved = store.move_document(original["id"], target["id"])
    assert moved["file_hash"] == original["file_hash"]
    saved = paths.data_dir / moved["stored_path"]
    assert saved.parent == paths.originals_dir / str(target["id"])
    store.delete_case(first["case"]["id"])
    assert saved.read_bytes() == content
    assert audit.ensure_page_image(paths, store, moved["id"], 1).stat().st_size > 100
    # 复现旧版原件丢失后再次上传的场景；恢复文件而不创建新 ID。
    saved.unlink()
    restored = audit.auto_import_pdf_batch(paths, store, [("再次上传.pdf", content)])
    assert "补回缺失原件" in restored["warnings"][0]["message"]
    assert len(store.list_cases()) == 1 and len(store.list_documents(target["id"])) == 1
    assert (paths.data_dir / store.get_document(original["id"])["stored_path"]).read_bytes() == content


def test_legacy_move_and_failed_move_preserve_original(db):
    paths, store = db
    content = _pdf()
    first = audit.auto_import_pdf(paths, store, "原件.pdf", content)
    doc = first["document"]
    path = paths.data_dir / doc["stored_path"]
    target = store.create_case({})
    store.conn.execute("CREATE TRIGGER reject_move BEFORE UPDATE ON document BEGIN SELECT RAISE(ABORT, 'move failed'); END")
    with pytest.raises(sqlite3.IntegrityError, match="move failed"):
        store.move_document(doc["id"], target["id"])
    assert path.read_bytes() == content and not store.list_documents(target["id"])
    assert not list((paths.originals_dir / str(target["id"])).glob("*.pdf"))
    store.conn.execute("DROP TRIGGER reject_move")
    # 旧版只改病例 ID，原文件仍在原目录。
    store._exec("UPDATE document SET case_id=? WHERE id=?", (target["id"], doc["id"]))
    store.delete_case(first["case"]["id"])
    assert path.read_bytes() == content


def _mock_pdf(path, name):
    text = path.read_bytes().decode()
    return {
        "title": name, "doc_type": "DC", "page_count": 1, "parse_note": "",
        "pages": [{"page_index": 1, "text": text, "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok"}],
    }


@pytest.mark.parametrize("order", ["WABW", "AWBW", "BAWW"])
@pytest.mark.parametrize("detail", [False, True])
def test_same_name_identity_independent_of_order_and_duplicate(db, monkeypatch, order, detail):
    paths, store = db
    monkeypatch.setattr(audit, "_parse_pdf_file", _mock_pdf)
    files = {"A": "姓名：张三 病案号：A001", "B": "姓名：张三 病案号：B002", "W": "姓名：张三"}
    selected = store.create_case({"patient_name": "李四", "inpatient_no": "T111"})["id"] if detail else None
    result = audit.auto_import_pdf_batch(paths, store, [(f"{k}.pdf", files[k].encode()) for k in order], fallback_case_id=selected)
    patients = [case for case in store.list_cases() if case["id"] != selected]
    assert len(patients) == 3 and not result["errors"]
    documents = {case["inpatient_no"] or "": [doc["original_name"] for doc in store.list_documents(case["id"])] for case in patients}
    assert documents == {"A001": ["A.pdf"], "B002": ["B.pdf"], "": ["W.pdf"]}
    if detail:
        assert len(result["reassigned"]) == 3 and not result["documents"]
    else:
        assert len(result["duplicates"]) == 1


def test_duplicate_patient_counts_for_anonymous_document(db, monkeypatch):
    paths, store = db
    monkeypatch.setattr(audit, "_parse_pdf_file", _mock_pdf)
    old = ("甲.pdf", "姓名：张三 病案号：A001".encode())
    new = ("乙.pdf", "姓名：李四 病案号：B002".encode())
    first = audit.auto_import_pdf_batch(paths, store, [old])
    repeat = audit.auto_import_pdf_batch(paths, store, [("匿名.pdf", b"note X"), old, new])
    assert not repeat["unverified"][0]["merged_to_batch_case"]
    assert not store.get_case(repeat["unverified"][0]["case_id"])["patient_name"]
    single = audit.auto_import_pdf_batch(paths, store, [old, ("匿名2.pdf", b"note Y")])
    assert single["unverified"][0]["case_id"] == first["case_ids"][0]
    unknowns = audit.auto_import_pdf_batch(paths, store, [("匿名.pdf", b"note X"), ("匿名3.pdf", b"note Z")])
    assert not unknowns["unverified"][0]["merged_to_batch_case"]


def _finding(doc, **kw):
    return {"document_id": doc, "document_title": "待产记录", "page": 1, "category": "临床逻辑", "severity": "中",
            "title": "胎心异常未复查", "evidence": "08:00 胎心140", "reason": "模拟原因", **kw}


def test_manual_decision_cannot_move_between_issues_or_focused_documents(db):
    _, store = db
    cid = store.create_case({})["id"]
    a, b = [_add_doc(store, cid, t, "DC", "08:00 胎心140") for t in ["文书甲", "文书乙"]]
    run = store.create_audit_run(cid)
    old = store.replace_findings(cid, run, [_finding(a)])[0]
    store.update_finding_status(old["id"], "dismissed")
    merged = store.merge_findings(cid, run, [_finding(b)], scope_document_id=b)
    assert merged["added"] == 1 and not merged["suppressed"]
    assert store.get_finding(old["id"])["document_id"] == a
    old = store.get_finding(old["id"])
    for different in ({"title": "胎动异常未复查"}, {"evidence": "08:00 胎心160"}, {"page": 2}, {"category": "记录缺失"}):
        assert not V8Store._findings_identical(old, _finding(a, **different))
    assert V8Store._findings_identical(old, _finding(a))
    cross = {**old, "document_id": None, "related_docs": [{"document_id": b, "page": 2}]}
    assert not V8Store._findings_identical(cross, {**cross, "related_docs": [{"document_id": b, "page": 3}]})


def test_quote_must_be_found_in_one_record_with_exact_values():
    pages = {(1, 1): "08:00 胎心140 体温36.5\n09:00 胎心160 体温37.5\n|10:00|120|"}
    for evidence in ["未见", "999", "08:00 胎心160", "08:00 胎心14", "体温365", "体温36.5；未见", "08:00 体温 5", "08:00胎心140（体温39）"]:
        assert not audit._verify_evidence(evidence, 1, 1, pages, ""), evidence
    for evidence in ["08:00 胎心140", "08:00 体温36.5", "|10:00|120|", "08:00 胎心140；09:00 胎心160"]:
        assert audit._verify_evidence(evidence, 1, 1, pages, ""), evidence


def test_repeated_rows_and_conflicting_signers_are_not_assigned(db, monkeypatch):
    paths, store = db
    blocks = [{"text": "胎心140", "bbox": [0.1, y, 0.2, y + .02]} for y in (.12, .50)]
    assert not rectification._finding_hit_blocks(blocks, {"evidence": "胎心140"})
    assert not rectification._finding_hit_blocks(blocks[:1], {"evidence": "胎心14"})
    adjacent = [blocks[0], {**blocks[1], "bbox": [0.1, .141, 0.2, .161]}]
    assert not rectification._finding_hit_blocks(adjacent, {"evidence": "胎心140"})
    cid = store.create_case({})["id"]
    docs = [store.add_document(cid, title=name, doc_type="DC", original_name=name, stored_path="unused", page_count=1, parse_note="",
                              pages=[{"page_index": 1, "text": "胎心140", "blocks": blocks[:1]}]) for name in ("甲", "乙")]
    monkeypatch.setattr(rectification, "get_page_signers", lambda p, s, did, page, **kw: _row_signers([("张甲" if did == docs[0] else "李乙", 104)]))
    finding = {"evidence": "胎心140", "related_docs": [{"document_id": d, "page": 1} for d in docs]}
    assert rectification.resolve_finding_signer(paths, store, finding)["source"] == rectification.SOURCE_UNLOCATED


def test_preview_rejects_removed_nurse_changed_run_or_duplicate_assignment(db):
    paths, store = db
    cid = store.create_case({})["id"]
    doc = _add_doc(store, cid, "待产记录", "DC", "08:00 胎心140")
    fid = store.replace_findings(cid, store.create_audit_run(cid), [_finding(doc)])[0]["id"]
    nurses = [store.create_nurse(name) for name in ("张丽", "张莉")]
    preview = rectification.build_rectification_preview(paths, store, [cid], ["pending"])
    rows = preview["groups"][0]["findings"]
    group = _assign(nurses[0], rows, store=store)
    for name in ["张利", "李四"]:
        with pytest.raises(ValueError, match="尚未确认责任人"):
            rectification.export_rectification(paths, store, "pdf", [{**group, "name": name, "roster_id": None}], ["pending"])
    with pytest.raises(ValueError, match="重复分配"):
        rectification.export_rectification(paths, store, "zip", [group, _assign(nurses[1], rows)], ["pending"])
    with pytest.raises(ValueError, match="重新生成预览"):
        rectification.export_rectification(paths, store, "pdf", [group])
    assert rectification.export_rectification(paths, store, "pdf", [group], ["pending"])[0].startswith(b"%PDF")
    store.merge_findings(cid, store.create_audit_run(cid), [_finding(doc)])
    assert store.get_finding(fid)
    with pytest.raises(ValueError, match="重新生成预览"):
        rectification.export_rectification(paths, store, "pdf", [group], ["pending"])
    store.update_finding_status(fid, "dismissed")
    dismissed = rectification.build_rectification_preview(paths, store, [cid], ["dismissed"])
    refreshed = _assign(nurses[0], dismissed["groups"][0]["findings"])
    assert rectification.export_rectification(paths, store, "pdf", [refreshed], ["dismissed"])[0].startswith(b"%PDF")
    # 人工状态保留的情况下，旧预览也不能跨审核批次继续导出。
    audit.run_audit(paths, store, FakeLlm({"findings": []}), cid)
    with pytest.raises(ValueError, match="重新生成预览"):
        rectification.export_rectification(paths, store, "pdf", [refreshed], ["dismissed"])
    store.delete_nurse(nurses[0]["id"])
    with pytest.raises(ValueError, match="名单已变更"):
        rectification.export_rectification(paths, store, "pdf", [refreshed], ["dismissed"])


def test_invalid_model_rows_retry_without_clearing_pending_findings(db):
    paths, store = db
    cid = store.create_case({})["id"]
    doc = _add_doc(store, cid, "待产记录", "DC", "08:00 胎心140")
    before = store.replace_findings(cid, store.create_audit_run(cid), [_finding(doc)])
    for malformed in (None, {}, {"title": "无证据或原因"}, {"title": {}, "reason": "原因"}, {"title": "无效", "reason": ["错误"]}):
        client = FakeLlm({"findings": [malformed]})
        with pytest.raises(ValueError):
            audit.run_audit(paths, store, client, cid)
        assert len(client.prompts) == 2 and store.last_audit_run(cid)["status"] == "failed"
        assert store.list_findings(cid) == before
    assert audit.run_audit(paths, store, FakeLlm({"findings": []}), cid)["removed_findings_count"] == 1


def test_frequency_findings_are_not_rewritten_or_collapsed():
    docs = [{"id": 1, "doc_type": "DC", "title": "待产记录", "page_count": 2}]
    findings = [
        _finding(1, title="胎心记录频次不足", reason="时段甲", suggestion="核对胎心"),
        _finding(1, title="血压记录频次不足", reason="时段乙", page=2, evidence="09:00 血压110/60", suggestion="核对血压"),
        _finding(1, title="胎心记录频次不足", reason="时段丙", suggestion="核对另一时段"),
    ]
    parsed = audit._parse_findings(json.dumps({"findings": findings}), docs=docs, masked_digest="", session=Deidentifier(enabled=False).create_session(),
                                   masked_pages={(1, 1): "08:00 胎心140", (1, 2): "09:00 血压120/60"})
    assert [(f["page"], f["reason"], f["suggestion"], f["evidence_verified"]) for f in parsed] == [
        (1, "时段甲", "核对胎心", True), (2, "时段乙", "核对血压", False), (1, "时段丙", "核对另一时段", True),
    ]
    assert not any(f["rule_ref"] for f in parsed)
    assert not V8Store._findings_identical({**parsed[0], "status": "dismissed"}, parsed[2])


def test_large_input_sends_every_page_and_keeps_more_than_fifty_findings(db):
    paths, store = db
    cid = store.create_case({})["id"]
    pages = [{"page_index": i, "text": "常规观察无特殊事项。\n" * 400 + f"页尾核实注记第{i}页", "blocks": []} for i in range(1, 201)]
    store.add_document(cid, title="护理记录", doc_type="HL", original_name="test.pdf", stored_path="unused", page_count=200, parse_note="", pages=pages)
    client = FakeLlm({"findings": [{"title": f"模拟问题{i}", "reason": "核查原记录", "document_title": "护理记录"} for i in range(51)]})
    result = audit.run_audit(paths, store, client, cid)
    assert result["pages_included"] == result["pages_total"] == 200
    assert set(re.findall(r"页尾核实注记第(\d+)页", client.prompts[0])) == {str(i) for i in range(1, 201)}
    assert len(store.list_findings(cid)) == 51


def test_cross_page_mapping_survives_pdf_export(db):
    paths, store = db
    cid = store.create_case({})["id"]
    a, b = [_add_doc(store, cid, title, code, "首页", page_count=3) for title, code in [("分娩记录", "FM"), ("催产引产", "CY")]]
    answer = {"title": "破膜时间不一致", "category": "跨文书矛盾", "reason": "请复核分娩记录与催产引产", "evidence": "[FM] 破膜时间06:30；[CY] 破膜时间07:10"}
    docs = store.list_documents(cid)
    pages = {(a, 1): "首页", (a, 2): "破膜时间06:30", (b, 1): "首页", (b, 3): "破膜时间07:10"}
    def parse():
        return audit._parse_findings(json.dumps({"findings": [answer]}), docs=docs, masked_digest="", masked_pages=pages, session=Deidentifier(enabled=False).create_session())[0]
    docs.append({"id": 99, "doc_type": "FM", "title": "同类型另一份记录", "page_count": 1})
    pages[99, 1] = "破膜时间09:00"
    row = parse()
    assert {(d["document_id"], d["page"]) for d in row["related_docs"]} == {(a, 2), (b, 3)}
    assert row["evidence_verified"]
    store.replace_findings(cid, store.create_audit_run(cid), [row])
    preview = rectification.build_rectification_preview(paths, store, [cid], ["pending"])
    nurse = store.create_nurse("张甲")
    group = _assign(nurse, preview["groups"][0]["findings"], store=store)
    pdf = rectification.export_rectification(paths, store, "pdf", [group], ["pending"])[0]
    text = re.sub(r"\s+", "", "".join(_pdf_pages_text(pdf)))
    assert "分娩记录第2页" in text and "催产引产第3页" in text and "分娩记录第1页" not in text and "催产引产第1页" not in text
    del pages[b, 3]
    assert {d["document_id"]: d["page"] for d in parse()["related_docs"]} == {a: 2, b: None}


@pytest.mark.parametrize("table", [False, True])
def test_date_rolls_over_within_document_only(table):
    def page(day):
        return f"|日期|时间|体温|\n|---|---|---|\n|{day}|08:00|36.5|" if table else f"入院日期：2025-11-25\n{day} 08:00 胎心140"
    digest = build_case_digest([
        DocPacket("DC", "待产记录", [(1, page("2025-12-31")), (2, page("01-01"))]),
        DocPacket("TW", "体温单", [(1, page("01-01").removeprefix("入院日期：2025-11-25\n"))]),
    ], admission_date="2025-11-25")
    lines = "\n".join(digest.timeline_lines)
    assert "2026-01-01 08:00 | DC P2" in lines
    assert "2025-01-01 08:00 | TW P1" in lines


def test_negative_analgesia_and_score_column_counts():
    text = "无分娩镇痛\n未行分娩镇痛\n分娩镇痛：否\n|分娩镇痛|否|\n|时间|疼痛评分|分娩镇痛|\n|---|---|---|\n|09:00|3|否|\n|10:00|2|未行|\n|11:00||否|"
    metrics = build_case_digest([DocPacket("DC", "待产记录", [(1, text)])]).metrics
    assert metrics.get("analgesia_mentions", 0) == 0 and metrics["pain_score_mentions"] == 2
    positives = build_case_digest([DocPacket("DC", "待产记录", [(1, "已行分娩镇痛\n疼痛评分：0分\n疼痛等级10分")])]).metrics
    assert positives["analgesia_mentions"] == 1 and positives["pain_score_mentions"] == 2


def test_medical_withdrawal_is_not_a_retraction_and_vitamin_name_survives():
    session = Deidentifier().create_session(admission_date="2025-01-01")
    assert session.mask("2025-01-04") == "【D3】"
    entries = [{"title": "【D3】维生素D3给药记录缺失", "reason": "该项医嘱已撤回但未补记原因"}, {"title": "错误判断", "reason": "此条不成立"}]
    rows = audit._parse_findings(json.dumps({"findings": entries}), docs=[], masked_pages={}, masked_digest="", session=session)
    assert [f["title"] for f in rows] == ["2025-01-04维生素D3给药记录缺失"]


def test_feedback_keeps_original_context_and_unknown_target_is_not_created(db):
    paths, store = db
    cid = store.create_case({})["id"]
    doc = _add_doc(store, cid, "待产记录", "DC", "原始证据", page_count=2)
    fid = store.replace_findings(cid, store.create_audit_run(cid), [_finding(doc, title="首次判定甲", reason="首次理由乙", evidence="原始证据", page=2)])[0]["id"]
    fb = store.create_feedback({"case_id": cid, "finding_id": fid, "content": "纠正一次"})
    store._exec("UPDATE finding SET title='后续判定丙', reason='后续理由丁' WHERE id=?", (fid,))
    client = FakeLlm({"target": "skill", "title": "新口径", "content": "修正参考", "doc_types": ["DC"]})
    draft = audit.generate_feedback_draft(paths, store, client, fb["id"])
    assert all(s in client.prompts[0] for s in ("首次判定甲", "首次理由乙", "原始证据", "第2页"))
    assert "后续判定丙" not in client.prompts[0] and "后续理由丁" not in client.prompts[0]
    with pytest.raises(ValueError, match="目标条目不存在"):
        audit.apply_feedback_draft(store, fb["id"], {**draft, "target_id": "unknown-skill"})
    store.delete_document(doc)
    audit.generate_feedback_draft(paths, store, client, fb["id"])
    assert "首次判定甲" in client.prompts[-1]


def test_coverage_changes_and_scoped_knowledge(db):
    paths, store = db
    cid = store.create_case({"patient_name": "模拟甲"})["id"]
    a = _add_doc(store, cid, "待产记录", "DC", "胎心异常复核专属词")
    _add_doc(store, cid, "危重记录", "BZ", "胎心异常复核专属词")
    custom = store.knowledge.save(None, meta={"title": "专科规则", "doc_types": ["BZ"], "tags": ["胎心异常"], "enabled": True}, body="胎心异常复核专属词甲乙丙")
    assert store.case_stats(cid)["audit_coverage"] == "none"
    client = FakeLlm({"findings": []})
    audit.run_audit(paths, store, client, cid, document_id=a)
    assert store.case_stats(cid)["audit_coverage"] == "partial"
    assert custom["id"] not in client.prompts[0] and "复核专属词甲乙丙" not in client.prompts[0]
    audit.run_audit(paths, store, client, cid)
    assert store.case_stats(cid)["audit_coverage"] == "full"
    assert any(custom["id"] in line and "BZ" in line for line in client.prompts[-1].splitlines())
    store.update_document(a, {"doc_type": "TW"})
    assert store.case_stats(cid)["audit_coverage"] == "changed"
    audit.run_audit(paths, store, client, cid)
    assert store.case_stats(cid)["audit_coverage"] == "full"
    _add_doc(store, cid, "另加文书", "HL", "报告")
    assert store.case_stats(cid)["audit_coverage"] == "changed"
    audit.run_audit(paths, store, client, cid)
    store.update_case(cid, {"patient_name": "模拟乙"})
    assert store.case_stats(cid)["audit_coverage"] == "changed"
