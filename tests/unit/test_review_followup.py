"""复核第二批：规则留档、回滚、反馈及整改别名均使用临时数据。"""

import json
from types import SimpleNamespace

import pytest

from chartproof_v8 import audit, rectification
from chartproof_v8.config import V8Paths
from chartproof_v8.kb_rag import KbChunk
from chartproof_v8.server import V8App


@pytest.fixture
def app(tmp_path):
    instance = V8App(V8Paths(data_dir=tmp_path))
    try:
        yield instance
    finally:
        instance.close()


def request(app, method, url, **body):
    status, payload, *_ = app.handle(method, url, {}, SimpleNamespace(read_json=lambda: body))
    return status, json.loads(payload)


def seed(store, text="08:00 核对模拟记录"):
    cid = store.create_case({"patient_name": "复核样例"})["id"]
    did = store.add_document(
        cid, title="护理记录", doc_type="HL", original_name="模拟.pdf", stored_path="originals/mock.pdf",
        page_count=1, parse_note="", pages=[{"page_index": 1, "text": text, "blocks": []}],
    )
    return cid, did


def test_original_injected_rules_survive_new_run_edit_and_delete(app, monkeypatch):
    store = app.store
    cid, _ = seed(store)
    skill = store.skills.save("skill-test", meta={"name": "测试技能", "doc_types": ["HL"]}, body="原技能细则")
    kb = KbChunk("KB-014", "测试知识", "通用", "原知识细则", version="3")
    monkeypatch.setattr(audit, "retrieve_kb", lambda *args, **kwargs: [kb])
    prompts = []

    def answer(prompt, **kwargs):
        prompts.append(prompt)
        # 模拟生成期间编辑，不能在完成时查询当前版本来推断本次使用的版本。
        store.skills.save(skill["id"], meta={}, body="新技能细则")
        return {"text": json.dumps({"findings": [{
            "title": "模拟问题", "document_title": "护理记录", "page": 1, "evidence": "核对模拟记录",
            "rule_ref": "skill-test、KB-014、QS-999、自由说明",
        }]})}

    monkeypatch.setattr(app.client, "complete", answer)
    result = audit.run_audit(app.paths, store, app.client, cid)
    original = result["findings"][0]
    refs = original["rule_versions"]
    assert [(v["kind"], v["id"], int(v["version"])) for v in refs] == [("skill", "skill-test", 1), ("kb", "KB-014", 3)]
    assert "v3" in kb.to_prompt_line() and kb.to_prompt_line() in prompts[0]
    assert all("content" not in v for v in store.last_audit_run(cid)["rule_versions_json"])
    store.update_finding_status(original["id"], "accepted")
    store.skills.delete(skill["id"])
    store.skills.save(skill["id"], meta={"name": "重建技能"}, body="不同的内容")
    store.merge_findings(cid, store.create_audit_run(cid), [])
    assert store.list_findings(cid)[0]["rule_versions"] == refs
    for v in refs:
        status, archived = request(app, "GET", f"/api/audit-rule-snapshots/{v['snapshot_id']}")
        assert status == 200 and archived["content"] in prompts[0]
        assert "原技能细则" in archived["content"] or "原知识细则" in archived["content"]
    fb = store.create_feedback({"finding_id": original["id"], "content": "复核引文"})
    assert json.loads(fb["finding_snapshot"])["rule_versions"] == refs
    assert store.get_finding(original["id"])["feedback_count"] == 1
    assert request(app, "GET", "/api/audit-rule-snapshots/99999")[0] == 404


def test_no_invented_rule_versions_for_legacy_ambiguous_or_empty_pages(app, monkeypatch):
    store = app.store
    cid, did = seed(store, "")
    legacy = store.replace_findings(cid, store.create_audit_run(cid), [{"title": "旧问题", "rule_ref": "skill-TW"}])[0]
    assert not legacy["rule_versions"]
    versions = [{"id": x, "name": "同名", "kind": "skill", "version": 2, "content": x} for x in ("skill-a", "skill-b")]
    run = store.create_audit_run(cid, rule_versions=versions)
    ambiguous = store.replace_findings(cid, run, [{"document_id": did, "title": "重名", "rule_ref": "同名、skill-bx"}])[0]
    assert not ambiguous["rule_versions"]
    monkeypatch.setattr(app.client, "complete", lambda *args, **kwargs: pytest.fail("空白页不应发送"))
    result = audit.run_audit(app.paths, store, app.client, cid)
    assert result["no_text"] and "未纳入自动审核" in result["message"]
    assert store.last_audit_run(cid)["rule_versions_json"] == []


@pytest.mark.parametrize("kind", ["skills", "kb"])
def test_restore_confirms_effective_state_and_rejects_stale_versions(app, kind):
    rules = app.store.skills if kind == "skills" else app.store.knowledge
    entry = rules.save("test-restore", meta={"name": "回滚样例", "enabled": False}, body="旧内容")
    rules.save(entry["id"], meta={"enabled": True}, body="新内容")
    url = f"/api/{kind}/{entry['id']}"
    assert [v["enabled"] for v in request(app, "GET", url)[1]["versions"]] == [True, False]
    assert request(app, "POST", url + "/restore", version=1, expected_version=1)[0] == 409
    assert rules.get(entry["id"])["version"] == 2
    assert request(app, "POST", url + "/restore", version=1, expected_version=2)[0] == 200
    restored = rules.get(entry["id"])
    assert not restored["enabled"] and restored["version"] == 3 and restored["body"].strip() == "旧内容"


def test_alias_origin_removal_and_ocr_details(app, monkeypatch):
    store = app.store
    cid, did = seed(store)
    row = store.replace_findings(cid, store.create_audit_run(cid), [{"document_id": did, "page": 1, "title": "签名"}])[0]
    store.update_finding_status(row["id"], "accepted")
    nurse = store.create_nurse("张甲", ["章甲"])
    monkeypatch.setattr(rectification, "get_page_signers", lambda *args, **kwargs: {
        "ocr_error": "SimulatedError: mock", "row_signers": [], "bottom_signers": [],
    })
    preview = rectification.build_rectification_preview(app.paths, store, [cid])
    assert preview["ocr_errors"] == ["SimulatedError: mock"]
    assert "SimulatedError" not in str(preview["warnings"])
    _, data = request(app, "POST", "/api/rectification/assign", nurse_id=nurse["id"], finding_ids=[row["id"]], add_aliases=["张申"])
    source = data["nurse"]["alias_sources"]["张申"]
    assert source["source"] == "整改分组指定" and source["finding_ids"] == [row["id"]] and source["at"]
    _, data = request(app, "PATCH", f"/api/nurses/{nurse['id']}", remove_aliases=["张申"])
    assert data["nurse"]["aliases"] == ["章甲"] and "张申" not in data["nurse"]["alias_sources"]
    assert store.get_finding(row["id"])["assigned_nurse_id"] == nurse["id"]
