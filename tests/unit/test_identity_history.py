"""更正身份、脱离病例的反馈、旧库兼容：只使用模拟模型及临时数据库。"""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from chartproof_v8.audit import apply_feedback_draft, generate_feedback_draft, run_audit
from chartproof_v8.config import V8Paths
from chartproof_v8.server import V8App


@pytest.fixture
def app(tmp_path, monkeypatch):
    instance = V8App(V8Paths(data_dir=tmp_path))
    instance.sent = []

    def post(_provider, messages, **kwargs):
        instance.sent.append(json.dumps(messages, ensure_ascii=False))
        return '{"findings":[],"target":"knowledge","content":"通用示例"}', {}

    monkeypatch.setattr(instance.client, "providers", lambda: [{"name": "mock", "model": "mock"}])
    monkeypatch.setattr(instance.client, "_post_messages", post)
    try:
        yield instance
    finally:
        instance.close()


def document(store, cid, text, *, title="护理记录", blocks=()):
    return store.add_document(
        cid, title=title, doc_type="HL", original_name="demo.pdf", stored_path="demo.pdf", page_count=1,
        parse_note="", pages=[{"page_index": 1, "text": text, "blocks": [{"text": line} for line in blocks]}],
    )


def assert_masked(app, secrets):
    logs = app.store.list_llm_calls()
    assert len(logs) == len(app.sent) > 0
    for call, messages in zip(reversed(logs), app.sent, strict=True):
        assert call["mask_enabled"] == 1
        log = (app.paths.data_dir / call["request_path"]).read_text(encoding="utf-8")
        for text in (messages, log):
            assert not any(value in "".join(text.split()) for value in secrets)


def test_audit_uses_raw_blocks_markdown_and_history_even_after_repeated_edits(app):
    store = app.store
    # 模拟升级前已经改名：当前资料与原始坐标行、Markdown 均不同，部分旧值在正文中没有标签。
    cid = store.create_case({"patient_name": "模拟青禾", "inpatient_no": "SIM33445"})["id"]
    did = document(
        store, cid, "| 姓名 | 模拟秋竹 | 病案号 | SIM11123 |\n模拟冬梅 SIM22901 08:00 体温36.5\n模拟青禾 SIM33445",
        title="模拟冬梅护理记录", blocks=["姓 名：模 拟 冬 梅", "住院号：SIM22901"],
    )
    store.update_case(cid, {"patient_name": "模拟春兰", "inpatient_no": "SIM44789"})
    finding = store.replace_findings(cid, store.create_audit_run(cid), [{
        "document_id": did, "page": 1, "title": "模拟春兰核对", "reason": "SIM44789", "evidence": "模拟冬梅",
    }])[0]
    store.update_finding_status(finding["id"], "accepted")
    store.update_case(cid, {"patient_name": "模拟夏荷", "inpatient_no": "SIM55678"})
    for scope in (None, did):
        run_audit(app.paths, store, app.client, cid, document_id=scope)
    assert len(app.sent) == 2 and all("体温36.5" in s and "核对" in s for s in app.sent)
    assert_masked(app, ["模拟秋竹", "模拟冬梅", "模拟青禾", "模拟春兰", "模拟夏荷", "SIM11123", "SIM22901", "SIM33445", "SIM44789", "SIM55678"])
    assert "模拟冬梅" in store.document_page_texts(did)[0][1]
    assert "模拟青禾" not in json.dumps(store.get_case(cid), ensure_ascii=False)
    store.delete_case(cid)
    assert not store._rows("SELECT * FROM case_mask_alias")


def test_feedback_snapshot_covers_expected_and_entire_finding_after_case_deletion(app):
    store = app.store
    case = store.create_case({"patient_name": "模拟冬梅", "inpatient_no": "SIM22901"})
    cid = case["id"]
    did = document(store, cid, "姓名：模拟秋竹 病案号：SIM11023", title="模拟秋竹记录")
    finding = store.replace_findings(cid, store.create_audit_run(cid), [{
        "document_id": did, "document_title": "模拟秋竹记录", "page": 1, "title": "模拟冬梅需核实",
        "reason": "SIM22901", "suggestion": "请查模拟秋竹", "evidence": "2026-12-20 SIM11023",
    }])[0]
    app.client.update_settings({"mask": False, "confirm_disable_mask": True})
    fb = store.create_feedback({"finding_id": finding["id"], "content": f"复核{case['case_code']}模 拟 冬 梅", "expected": "模拟秋竹 SIM11023 无误"})
    assert "masked_context" not in fb and "masked_context" not in store.list_feedback()[0]
    app.client.update_settings({"mask": True})
    store.update_case(cid, {"patient_name": "模拟更正", "inpatient_no": "SIM67890"})
    generate_feedback_draft(app.paths, store, app.client, fb["id"])
    secrets = [case["case_code"], "模拟秋竹", "模拟冬梅", "模拟更正", "SIM11023", "SIM22901", "SIM67890", "2026-12-20"]
    assert_masked(app, secrets)
    store.delete_case(cid)
    app.sent.clear()
    generate_feedback_draft(app.paths, store, app.client, fb["id"])
    assert_masked(app, secrets)
    assert all(word in app.sent[0] for word in ("复核", "无误", "需核实", "请查", "【D0】"))
    assert store.get_feedback(fb["id"])["expected"] == fb["expected"]


def test_unknown_identity_stops_before_model_and_preserves_manual_feedback(app):
    store = app.store
    cid = store.create_case({"patient_name": "模拟青禾", "inpatient_no": "SIM33445"})["id"]
    did = document(store, cid, "姓名：NotRecognized\n住院号：SIM33445\n08:00 体温36.5")
    for scope in (None, did):
        with pytest.raises(ValueError, match="停止发送"):
            run_audit(app.paths, store, app.client, cid, document_id=scope)
    fb = store.create_feedback({"case_id": cid, "content": "需复核", "expected": "姓名 NotRecognized"})
    store.delete_case(cid)
    with pytest.raises(ValueError, match="手动转技能"):
        generate_feedback_draft(app.paths, store, app.client, fb["id"])
    assert not app.sent and not store.list_llm_calls()
    result = apply_feedback_draft(store, fb["id"], {"target": "knowledge", "title": "通用校对", "content": "人工处理说明"})
    assert result["feedback"]["status"] == "processed"


def test_legacy_feedback_without_snapshot_never_falls_back_to_raw_text(tmp_path):
    paths = V8Paths(data_dir=tmp_path)
    app = V8App(paths)
    try:
        cid = app.store.create_case({"patient_name": "模拟秋竹", "inpatient_no": "SIM11023"})["id"]
        fb = app.store.create_feedback({"case_id": cid, "content": "模拟秋竹历史反馈"})
    finally:
        app.close()
    with closing(sqlite3.connect(paths.db_path)) as db:
        db.execute("ALTER TABLE feedback DROP COLUMN masked_context")
        db.execute("DROP TABLE case_mask_alias")
    for deleted in (False, True):
        app = V8App(paths)
        app.client.complete = lambda *args, **kwargs: pytest.fail("不应调用模型")
        try:
            if deleted:
                app.store.delete_case(cid)
            status, body, *_ = app.handle("POST", f"/api/feedback/{fb['id']}/draft", {}, SimpleNamespace())
            assert status == 400 and "手动转技能" in json.loads(body)["error"]
            assert app.store.get_feedback(fb["id"])["content"] == fb["content"]
            assert not app.store.list_llm_calls()
        finally:
            app.close()


def test_legacy_high_is_sorted_and_rendered_as_high_without_rewriting_source(app):
    store = app.store
    cid = store.create_case({})["id"]
    store.replace_findings(cid, store.create_audit_run(cid), [
        {"title": "普通问题", "severity": "中"}, {"title": "历史问题", "severity": "严重"}, {"title": "新问题", "severity": "高"},
    ])
    rows = store.list_findings(cid)
    assert store.case_stats(cid)["findings_high_pending"] == 2
    assert [r["severity"] for r in rows] == ["高", "高", "中"]
    assert store.get_finding(rows[0]["id"])["severity"] == "高"
    assert store._one("SELECT severity FROM finding WHERE title='历史问题'")["severity"] == "严重"
