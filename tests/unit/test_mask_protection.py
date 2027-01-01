"""脱敏确认、按请求记录脱敏状态和旧日志兼容。"""

import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from chartproof_v8.audit import generate_feedback_draft, run_audit
from chartproof_v8.config import V8Paths
from chartproof_v8.llm import LlmCancelled
from chartproof_v8.server import V8App


def test_disable_requires_explicit_confirmation_and_does_not_save_ack(tmp_path):
    app = V8App(V8Paths(data_dir=tmp_path))

    def patch(**body):
        return app.handle("PATCH", "/api/settings", {}, SimpleNamespace(read_json=lambda: body))[0]

    try:
        assert patch(mask=False, timeout=500) == 400
        assert patch(mask=False, confirm_disable_mask="true") == 400
        assert patch(mask=None, confirm_disable_mask=True) == 400
        assert app.client.settings["mask"] and app.client.settings["timeout"] != 500
        assert patch(mask=False, confirm_disable_mask=True) == 200
        assert patch(timeout=300) == 200
        assert app.client.settings["mask"] is False
        assert "confirm_disable_mask" not in app.client.settings
        assert patch(mask=True) == 200
        assert patch(mask=False) == 400
        assert app.client.settings["mask"] is True
    finally:
        app.close()


def test_legacy_call_has_unknown_mask_status(tmp_path):
    paths = V8Paths(data_dir=tmp_path)
    paths.ensure_dirs()
    db = sqlite3.connect(paths.db_path)
    db.execute("CREATE TABLE llm_call(id INTEGER PRIMARY KEY, call_type TEXT, request_path TEXT)")
    db.execute("INSERT INTO llm_call VALUES (1, 'audit', '')")
    db.commit()
    db.close()
    app = V8App(paths)
    try:
        detail = json.loads(app._get("/api/llm/calls/1", {})[1])
        assert detail["call"]["mask_enabled"] is None
    finally:
        app.close()


def test_call_mask_is_bound_to_prompt_even_when_settings_change_during_retry(tmp_path, monkeypatch):
    app = V8App(V8Paths(data_dir=tmp_path))
    client, store = app.client, app.store
    monkeypatch.setattr(client, "providers", lambda: [{"name": "mock", "model": "mock"}])
    patient = "模拟患者冬青"
    prompts = []

    def mock_post(provider, messages, **kwargs):
        prompts.append(messages[-1]["content"])
        if len(prompts) == 1:
            client.update_settings({"mask": False, "confirm_disable_mask": True})
            return "not JSON", {}
        if len(prompts) == 2:
            return '{"findings":[]}', {}
        return '{"target":"knowledge","content":"模拟规则"}', {}

    monkeypatch.setattr(client, "_post_messages", mock_post)
    try:
        cid = store.create_case({"patient_name": patient, "inpatient_no": "TEST987654"})["id"]
        store.add_document(
            cid, title="护理记录", doc_type="HL", original_name="模拟.pdf", stored_path="originals/test.pdf",
            page_count=1, parse_note="", pages=[{"page_index": 1, "text": f"姓名：{patient} 08:00 体温36.5", "blocks": []}],
        )
        run_audit(app.paths, store, client, cid)
        fb = store.create_feedback({"case_id": cid, "content": f"请核对{patient}的体温"})
        generate_feedback_draft(app.paths, store, client, fb["id"])
        client.update_settings({"mask": True})
        assert [patient in text for text in prompts] == [False, False, True]
        rows = json.loads(app._get("/api/llm/calls", {})[1])["calls"][::-1]
        assert [row["call_type"] for row in rows] == ["audit", "audit", "feedback_draft"]
        for row, expected, prompt in zip(rows, [True, True, False], prompts, strict=True):
            detail = json.loads(app._get(f"/api/llm/calls/{row['id']}", {})[1])
            assert row["mask_enabled"] is expected and detail["call"]["mask_enabled"] is expected
            assert detail["transcript"]["prompt"] == prompt
            log = json.loads((tmp_path / row["request_path"]).read_text(encoding="utf-8"))
            assert log["mask_enabled"] is expected
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(LlmCancelled):
            client.complete("模拟取消", cancel_event=cancel, mask_enabled=False)
        cancelled = store.list_llm_calls()[0]
        assert cancelled["status"] == "cancelled" and cancelled["mask_enabled"] == 0
        client.test_connection()
        assert store.list_llm_calls()[0]["mask_enabled"] is None
    finally:
        app.close()
