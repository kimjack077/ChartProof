"""功能审查问题修复回归：脱敏标题归属、证据页码核验、关联文书去重、反馈草稿元数据、时间线日期、脱敏边界、接口校验与并发取消。"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from test_review_regressions import FakeLlm, _add_doc, _new_store
from test_v8 import _new_paths

from chartproof_v8 import audit, rectification
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.server import V8App, create_server
from chartproof_v8.timeline import DocPacket, _page_records, _pain_metrics, _parse_plain_page_records, build_case_digest


@pytest.fixture
def db(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        yield paths, store
    finally:
        store.close()


def test_masked_document_title_matches_and_restores_without_placeholders():
    session = Deidentifier(enabled=True, shift_dates=True).create_session(
        identities=[{"patient_name": "张三"}], admission_date="2026-12-18"
    )
    docs = [{"id": 40, "doc_type": "BZ", "title": "张三病重", "page_count": 6}]
    masked_pages = {(40, 2): session.mask("08:00 血压 120/80 张三")}
    answer = {
        "findings": [
            {
                "severity": "高",
                "category": "临床逻辑",
                "title": "血压记录异常",
                "document_title": "《【患者1姓名】病重》",
                "page": 2,
                "evidence": session.mask("08:00 血压 120/80"),
                "reason": "核对血压",
            }
        ]
    }
    rows = audit._parse_findings(
        json.dumps(answer, ensure_ascii=False), docs=docs, masked_digest="", masked_pages=masked_pages, session=session
    )
    assert rows[0]["document_id"] == 40 and rows[0]["document_title"] == "张三病重"
    assert rows[0]["page"] == 2 and rows[0]["evidence_verified"] is True
    # 只有脱敏标题参与匹配时也能归属（不依赖代码标签）
    masked_docs = [{**docs[0], "masked_title": "【患者1姓名】病重"}]
    assert audit._match_document("【患者1姓名】病重", masked_docs)["id"] == 40
    # 未能归属文书时，落库的 document_title 同样要还原脱敏占位符
    orphan = {
        "findings": [
            {
                "severity": "中",
                "category": "临床逻辑",
                "title": "标题",
                "document_title": "【患者1姓名】病重",
                "page": 1,
                "evidence": "08:00 血压 120/80",
                "reason": "理由",
            }
        ]
    }
    rows2 = audit._parse_findings(
        json.dumps(orphan, ensure_ascii=False), docs=[], masked_digest="", masked_pages={}, session=session
    )
    assert rows2[0]["document_title"] == "张三病重" and "【患者" not in rows2[0]["document_title"]


def test_evidence_verification_aligns_with_corrected_page_prefix():
    docs = [{"id": 5, "title": "护理记录", "doc_type": "HL", "page_count": 3}]
    pages = {(5, 1): "08:00 体温36.5 血压120/80", (5, 2): "09:00 体温36.8"}
    evidence = "[HL P2] 08:00 体温36.5 血压120/80"
    # 证据前缀页码写错：展示页码被纠正到实际命中的第 1 页，核验也必须一致
    assert audit._locate_evidence_page(pages, 5, 2, evidence, docs) == 1
    assert audit._verify_evidence(evidence, 5, 1, pages, "", docs=docs) is True
    assert audit._verify_evidence("[HL P2] 09:00 体温36.8", 5, 2, pages, "", docs=docs) is True
    # 原文中不存在的数值仍不能通过
    assert audit._verify_evidence("[HL P2] 08:00 血压200/120", 5, 1, pages, "", docs=docs) is False
    # 跨文书时间线合成行：前缀页码不符时回退到同 TAG 的任意页（仍需同一行）
    bz_docs = [{"id": 6, "title": "危重单", "doc_type": "BZ", "page_count": 30}]
    bz_pages = {(6, 1): "首页", (6, 22): "21:00 病情变化"}
    digest = "[BZ P22] 时间=21:00 | 病情变化及护理记录-血压(mmHg)=110/98"
    wrong_page = "[BZ P2] 21:00 病情变化及护理记录-血压(mmHg)=110/98"
    assert (
        audit._verify_evidence(
            wrong_page, None, None, bz_pages, audit._strip_punct_ws(digest), docs=bz_docs, masked_digest=digest
        )
        is True
    )
    missing = "[BZ P2] 21:00 病情变化及护理记录-血压(mmHg)=200/120"
    assert (
        audit._verify_evidence(
            missing, None, None, bz_pages, audit._strip_punct_ws(digest), docs=bz_docs, masked_digest=digest
        )
        is False
    )


def test_related_docs_dedupe_repeated_pages_and_rectification_location(db):
    _paths, store = db
    session = Deidentifier(enabled=True, shift_dates=True).create_session(
        identities=[{"patient_name": "张三"}], admission_date="2026-12-18"
    )
    docs = [
        {"id": 31, "doc_type": "DC", "title": "待产记录2", "page_count": 5},
        {"id": 32, "doc_type": "HL", "title": "护理记录", "page_count": 2},
    ]
    # 每页页眉都重复相同患者/入院日期信息，证据会在同一文书的 5 页上全部命中
    masked_pages = {(31, p): session.mask("床号：待09 姓名：张三 入院日期 2026-12-18") for p in range(1, 6)}
    masked_pages[(32, 1)] = session.mask("姓名：张三 入院日期 2026-12-18")
    evidence = session.mask("[DC] 张三 入院日期 2026-12-18；[HL] 张三 入院日期 2026-12-18")
    answer = {
        "findings": [
            {
                "severity": "高",
                "category": "跨文书矛盾",
                "title": "入院日期不一致",
                "document_title": "跨文书",
                "evidence": evidence,
                "reason": "待产记录2与护理记录入院日期不一致",
            }
        ]
    }
    rows = audit._parse_findings(
        json.dumps(answer, ensure_ascii=False), docs=docs, masked_digest="", masked_pages=masked_pages, session=session
    )
    assert rows[0]["document_id"] is None and rows[0]["evidence_verified"] is True
    assert rows[0]["related_docs"] == [
        {"document_id": 31, "title": "待产记录2", "page": 1},
        {"document_id": 32, "title": "护理记录", "page": 1},
    ]
    # 旧数据里同一文书按页重复出现时，整改单位置只打印一次
    case = store.create_case({"patient_name": "跨文书"})
    run_id = store.create_audit_run(case["id"])
    finding = store.replace_findings(
        case["id"],
        run_id,
        [
            {
                "title": "旧跨文书问题",
                "category": "跨文书矛盾",
                "document_id": None,
                "document_title": "跨文书",
                "evidence": "e",
                "reason": "r",
                "related_docs": [
                    {"document_id": 31, "title": "待产记录2", "page": 1},
                    {"document_id": 31, "title": "待产记录2", "page": 2},
                    {"document_id": 32, "title": "护理记录", "page": 1},
                ],
            }
        ],
    )[0]
    dto = rectification._finding_dto(store, finding)
    assert dto["location"] == "待产记录2 第 1 页；待产记录2 第 2 页；护理记录 第 1 页"


def test_feedback_draft_update_preserves_existing_metadata(db):
    paths, store = db
    entry = store.knowledge.save(
        "KB-CUSTOM",
        meta={"title": "疼痛评估原条目", "category": "疼痛管理", "doc_types": ["*"], "tags": ["疼痛评估", "分娩镇痛"], "enabled": True},
        body="## 原正文\n原规则",
    )
    fb = store.create_feedback({"doc_type": "BZ", "feedback_type": "误报", "content": "疼痛评分口径需更新", "expected": "更新知识条目"})
    client = FakeLlm({"target": "knowledge", "target_id": "KB-CUSTOM", "content": "## 新正文\n更新后的规则", "summary": "更新规则"})
    draft = audit.generate_feedback_draft(paths, store, client, fb["id"])
    assert draft["target_id"] == "KB-CUSTOM"
    assert draft["doc_types"] == ["*"] and draft["tags"] == ["疼痛评估", "分娩镇痛"]
    assert draft["category"] == "疼痛管理" and draft["title"] == "疼痛评估原条目"
    applied = audit.apply_feedback_draft(store, fb["id"], draft)
    saved = store.knowledge.get("KB-CUSTOM")
    assert applied["id"] == "KB-CUSTOM" and saved["version"] == int(entry["version"]) + 1
    assert saved["doc_types"] == ["*"] and saved["tags"] == ["疼痛评估", "分娩镇痛"] and saved["category"] == "疼痛管理"
    assert "更新后的规则" in saved["body"] and "原规则" not in saved["body"]
    # 草稿缺少 doc_types 时沿用原条目，而不是退化为 ["*"] 或反馈里的单一文书类型
    fb2 = store.create_feedback({"doc_type": "BZ", "feedback_type": "误报", "content": "再次纠偏"})
    applied2 = audit.apply_feedback_draft(
        store,
        fb2["id"],
        {"target": "knowledge", "target_id": "KB-CUSTOM", "title": "疼痛评估原条目", "category": "疼痛管理", "content": "## 再更新", "tags": ["疼痛评估"]},
    )
    assert applied2["entry"]["doc_types"] == ["*"] and applied2["entry"]["tags"] == ["疼痛评估"]


def test_timeline_dot_slash_dates_date_only_tables_and_pain_metrics():
    assert _parse_plain_page_records("12.20\n08:00 体温36.5 血压120/80", 2026) == [("2026-12-20 08:00", "体温36.5 血压120/80")]
    assert _parse_plain_page_records("12/20\n08:00 体温36.5 血压120/80", 2026) == [("2026-12-20 08:00", "体温36.5 血压120/80")]
    # 非日期的小数行（下一行不是时间行）不能被当成日期
    assert _parse_plain_page_records("08:00 体温36.5\n5.8\n复测正常", 2026) == []
    # 只有日期列的 Markdown 表（各类评估单）也要产出日期级时间线记录
    assert _page_records("|日期|体温|\n|---|---|\n|12.20|36.5|\n|12.21|36.6|", 2026) == [
        ("2026-12-20", "体温=36.5"),
        ("2026-12-21", "体温=36.6"),
    ]
    digest = build_case_digest(
        [DocPacket(doc_code="TW", title="体温单", pages=[(1, "|日期|体温|\n|---|---|\n|12.20|36.5|")])],
        admission_date="2026-12-18",
    )
    assert "[2026-12-20 | TW P1] 体温=36.5" in digest.timeline_lines
    # 表格已按“分娩镇痛”列计数时，备注里的同名字样不再重复计数
    table = (
        "|日期|时间|分娩镇痛|疼痛评分|备注|\n|---|---|---|---|---|\n"
        "|12.20|08:00|是|3分||\n|12.20|10:00|是|2分|分娩镇痛后缓解|"
    )
    assert _pain_metrics(table) == (2, 2)
    # 只有疼痛评分、没有分娩镇痛时也标记“疼痛评估”事件
    score_only = build_case_digest(
        [DocPacket(doc_code="TW", title="疼痛评估单", pages=[(1, "|日期|疼痛评分|\n|---|---|\n|12.20|3|")])],
        admission_date="2026-12-18",
    )
    assert score_only.metrics.get("pain_score_mentions") == 1
    assert "疼痛评估" in score_only.detected_events


def test_deidentify_19xx_dates_and_ascii_word_boundaries():
    session = Deidentifier(enabled=True, shift_dates=True).create_session(
        identities=[{"patient_name": "王丽", "inpatient_no": "123456"}], admission_date="2026-12-18"
    )
    raw = "出生日期：1978-05-03，住院号123456，其他编号1234567，19.5 为数值，患者王丽"
    masked = session.mask(raw)
    assert "1978-05-03" not in masked
    assert "住院号123456" not in masked
    assert "1234567" in masked  # 更长编号里的片段不能被截断替换
    assert "19.5" in masked
    assert session.restore(masked) == raw


def test_patch_document_validates_before_move(tmp_path):
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        c1 = app.store.create_case({"patient_name": "原始病例"})
        c2 = app.store.create_case({"patient_name": "目标病例"})
        doc_id = _add_doc(app.store, c1["id"], "待产记录", "DC", "08:00 胎心140")

        def patch(payload: dict):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/documents/{doc_id}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            return urllib.request.urlopen(req, timeout=10)

        with pytest.raises(urllib.error.HTTPError) as exc:
            patch({"case_id": c2["id"], "doc_type": "BAD[1"})
        assert exc.value.code == 400
        exc.value.close()
        unchanged = app.store.get_document(doc_id)
        assert unchanged["case_id"] == c1["id"] and unchanged["doc_type"] == "DC"
        with patch({"case_id": c2["id"], "doc_type": "HL", "title": "改名文书"}) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
        moved = app.store.get_document(doc_id)
        assert moved["case_id"] == c2["id"] and moved["doc_type"] == "HL" and moved["title"] == "改名文书"
    finally:
        server.shutdown()
        server.server_close()


def test_concurrent_audit_requests_keep_cancel_event_and_progress(tmp_path, monkeypatch):
    import chartproof_v8.server as server_mod

    paths = _new_paths(tmp_path)
    app = V8App(paths)
    c1 = app.store.create_case({"patient_name": "并发甲"})
    c2 = app.store.create_case({"patient_name": "并发乙"})
    started = threading.Event()
    release = threading.Event()
    observed: dict = {"events": {}, "progress": {}}

    def fake_run_audit(paths_, store_, client_, case_id_, document_id=None, cancel_event=None):
        observed["events"][case_id_] = cancel_event
        observed["progress"][case_id_] = dict(app.progress or {})
        if case_id_ == c1["id"]:
            started.set()
            release.wait(10)
            observed["first_cancelled"] = cancel_event.is_set()
        return {"findings_count": 0, "new_findings_count": 0, "matched_findings_count": 0, "usage": {}}

    monkeypatch.setattr(server_mod, "run_audit", fake_run_audit)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    results: dict = {}
    errors: list[BaseException] = []

    def post_audit(case_id, key):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/cases/{case_id}/audit",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                results[key] = json.loads(resp.read().decode("utf-8"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        t1 = threading.Thread(target=post_audit, args=(c1["id"], "first"))
        t1.start()
        assert started.wait(5)
        t2 = threading.Thread(target=post_audit, args=(c2["id"], "second"))
        t2.start()
        # 第二个请求排队等待审核锁期间，不能换掉正在运行审核的取消事件或清掉它的进度
        for _ in range(15):
            time.sleep(0.05)
            assert app._cancel_event is observed["events"][c1["id"]]
            assert (app.progress or {}).get("case_id") == c1["id"]
        cancel_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/audit/cancel", data=b"{}", headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(cancel_req, timeout=10) as resp:
            assert json.loads(resp.read().decode("utf-8"))["cancelled"] is True
        release.set()
        t1.join(10)
        t2.join(10)
        assert not errors and results.get("first", {}).get("ok") and results.get("second", {}).get("ok")
        assert observed["first_cancelled"] is True
        assert observed["events"][c2["id"]] is not observed["events"][c1["id"]]
        assert observed["progress"][c2["id"]].get("case_id") == c2["id"]
        assert app.progress is None and app._cancel_event is None
    finally:
        release.set()
        server.shutdown()
        server.server_close()
