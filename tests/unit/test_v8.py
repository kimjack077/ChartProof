"""ChartProof V8（本地知识库 + 大语言模型 Web MVP）核心单元测试，全部自造数据。"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from chartproof_v8.audit import apply_feedback_draft, auto_import_pdf, generate_feedback_draft, import_pdf_bytes, run_audit
from chartproof_v8.config import V8Paths, build_providers
from chartproof_v8.llm import LlmClient, LlmError
from chartproof_v8.server import V8App, create_server
from chartproof_v8.store import V8Store, parse_markdown

FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
needs_cn_font = pytest.mark.skipif(not FONT_PATH.is_file(), reason="本机没有 simhei.ttf，无法生成中文 PDF")


def _make_pdf(path: Path, pages: list[list[str]]) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(TTFont("SimHei", str(FONT_PATH)))
    c = canvas.Canvas(str(path), pagesize=A4)
    for texts in pages:
        for i, text in enumerate(texts):
            c.setFont("SimHei", 12)
            c.drawString(72, A4[1] - 100 - i * 28, text)
        c.showPage()
    c.save()


class FakeClient:
    def __init__(self, answer: str | dict):
        self.settings = {"mask": True, "shift_dates": True, "max_tokens": 4000}
        self.answer = answer
        self.prompts: list[str] = []

    def complete(self, prompt: str, **kwargs):
        self.prompts.append(prompt)
        text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)
        return {
            "text": text,
            "provider": "fake",
            "model": "fake-model",
            "call_id": 1,
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        }


def _new_paths(tmp_path) -> V8Paths:
    return V8Paths(data_dir=tmp_path / "v8data")


def test_v8_seed_skills_and_knowledge_and_version_archive(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        skills = store.skills.list()
        kb = store.knowledge.list()
        assert len(skills) == 13  # 全局 + 12 类文书
        assert len(kb) == 95
        assert {s["id"] for s in skills} >= {"skill-general", "skill-BZ", "skill-CC", "skill-FM", "skill-TW"}
        kb_ids = {e["id"] for e in kb}
        assert {"QS-01", "QS-51", "QS-95"} <= kb_ids
        assert (paths.skills_dir / "skill-BZ.md").is_file()
        assert (paths.knowledge_dir / "QS-51.md").is_file()

        old = store.skills.get("skill-BZ")
        assert old is not None and old["version"] == 1
        updated = store.skills.save("skill-BZ", meta={"name": "危重护理记录单审核技能"}, body="## 检查重点\n- 新增关注点：交班小结与疼痛评分\n")
        assert updated["version"] == 2 and "新增关注点" in updated["body"]
        versions = store.skills.versions("skill-BZ")
        assert [v["version"] for v in versions][:2] == [2, 1]
        archived = store.skills.version_content("skill-BZ", 1)
        assert archived and "交班小结" in archived["content"]
        # 旧版本文件落盘
        assert (paths.versions_dir / "skills" / "skill-BZ" / "v1.md").is_file()

        meta, body = parse_markdown((paths.skills_dir / "skill-BZ.md").read_text(encoding="utf-8"))
        assert meta["id"] == "skill-BZ" and int(meta["version"]) == 2 and "新增关注点" in body
    finally:
        store.close()


def test_v8_store_case_document_findings_feedback_calls(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "测试患者甲", "inpatient_no": "T001", "bed_no": "01", "admission_date": "2026-12-19"})
        assert case["case_code"].startswith("P") and case["patient_name"] == "测试患者甲"
        doc_id = store.add_document(
            case["id"],
            title="危重单",
            doc_type="BZ",
            original_name="危重单.pdf",
            stored_path="originals/x.pdf",
            page_count=1,
            parse_note="测试",
            pages=[{"page_index": 1, "text": "床号：待01", "blocks": [{"text": "床号：待01", "bbox": [0.1, 0.1, 0.3, 0.15], "index": 0}], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        assert store.document_page_texts(doc_id) == [(1, "床号：待01")]
        assert store.list_pages(doc_id, include_blocks=True)[0]["blocks"][0]["text"] == "床号：待01"

        run_id = store.create_audit_run(case["id"])
        findings = store.replace_findings(case["id"], run_id, [{"severity": "高", "category": "记录缺失", "title": "交班小结缺失", "evidence": "床号：待01", "reason": "测试", "suggestion": "补齐", "document_id": doc_id, "page": 1, "evidence_verified": True}])
        assert len(findings) == 1 and findings[0]["severity"] == "高"
        store.update_finding_status(findings[0]["id"], "accepted")
        assert store.get_finding(findings[0]["id"])["status"] == "accepted"
        store.finish_audit_run(run_id, status="ok", model="fake", total_tokens=150, findings_count=1)
        assert store.last_audit_run(case["id"])["status"] == "ok"
        assert store.case_stats(case["id"])["findings_accepted"] == 1

        fb = store.create_feedback({"case_id": case["id"], "finding_id": findings[0]["id"], "doc_type": "BZ", "feedback_type": "误报", "content": "这条不应该报", "expected": "应忽略"})
        assert fb["status"] == "pending" and (paths.feedback_dir / f"{store.fb_code(fb['id'])}.md").is_file()
        updated = store.update_feedback(fb["id"], {"status": "dismissed", "resolution_note": "已忽略"})
        assert updated["status"] == "dismissed"

        call_id = store.create_llm_call(case_id=case["id"], call_type="test", model="m", status="running", started_at="2026-12-23T10:00:00")
        store.finish_llm_call(call_id, status="ok", model="m", prompt_tokens=10, completion_tokens=5, total_tokens=15, duration_ms=1200)
        detail = store.llm_call_detail(call_id)
        assert detail and detail["call"]["total_tokens"] == 15
    finally:
        store.close()


@needs_cn_font
def test_v8_pdf_import_reads_text_layer_without_ocr(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "测试患者乙"})
        pdf = tmp_path / "产程记录.pdf"
        _make_pdf(pdf, [["产程记录", "姓名：测试患者乙 病案号：T900001", "2026-12-19 18:30 宫口容指 胎心145 25S/4-5min 未破"], ["2026-12-20 04:45 宫口全 破膜 羊水清"]])
        doc = import_pdf_bytes(paths, store, case["id"], "产程记录.pdf", pdf.read_bytes())
        assert doc["doc_type"] == "CC" and doc["page_count"] == 2
        assert "文字层直接提取" in doc["parse_note"]
        pages = store.document_page_texts(doc["id"])
        assert len(pages) == 2 and all(len(text) > 10 for _, text in pages)
        detail = store.get_page(doc["id"], 1)
        assert detail and detail["blocks"] and any("宫口容指" in b["text"] for b in detail["blocks"])
        # 非 PDF 拒绝
        with pytest.raises(ValueError, match="PDF"):
            import_pdf_bytes(paths, store, case["id"], "a.txt", b"hello")
    finally:
        store.close()


def test_v8_new_skill_id_does_not_overwrite_existing_case_insensitive(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        before_tw = store.skills.get("skill-TW")
        assert before_tw is not None
        created = store.skills.save(None, meta={"name": "新增体温单技能", "doc_types": ["TW"], "enabled": True}, body="## 检查重点\n- 新增关注点")
        assert created["id"] != before_tw["id"] and created["id"].lower() != before_tw["id"].lower()
        assert created["id"].startswith("skill-TW-")
        after_tw = store.skills.get("skill-TW")
        assert after_tw is not None and after_tw["name"] == before_tw["name"] and after_tw["version"] == before_tw["version"]
        assert "新增关注点" in created["body"]
        # 大小写不同的查询仍能命中同一条目，不会产生覆盖文件
        assert store.skills.get("skill-tw")["id"] == "skill-TW"
        assert len([p for p in paths.skills_dir.glob("*.md") if p.stem.lower().startswith("skill-tw")]) >= 2
    finally:
        store.close()


def test_v8_invalid_pdf_and_missing_original_file_errors(tmp_path):
    from chartproof_v8.audit import ensure_page_image

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "异常测试"})
        with pytest.raises(ValueError, match="PDF"):
            auto_import_pdf(paths, store, "not_pdf.txt", b"hello")
        with pytest.raises(ValueError):
            auto_import_pdf(paths, store, "坏文件.pdf", b"this is not a valid pdf")
        doc_id = store.add_document(
            case["id"], title="待产记录", doc_type="DC", original_name="x.pdf", stored_path="originals/missing.pdf",
            page_count=1, parse_note="", pages=[{"page_index": 1, "text": "测试", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        with pytest.raises(ValueError, match="不存在"):
            ensure_page_image(paths, store, doc_id, 1)
    finally:
        store.close()


def test_v8_local_llm_config_override(tmp_path):
    paths = _new_paths(tmp_path)
    paths.ensure_dirs()
    (paths.config_dir / "llm_defaults.json").write_text(
        json.dumps({"providers": [{"key": "primary", "name": "本地测试模型", "base_url": "http://127.0.0.1:3425/v1", "model": "group/deepseek-glm"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (paths.config_dir / "llm.key").write_text(json.dumps({"primary": "magpie"}), encoding="utf-8")
    providers = build_providers(paths)
    assert len(providers) == 1
    assert providers[0]["model"] == "group/deepseek-glm"
    assert providers[0]["base_url"] == "http://127.0.0.1:3425/v1"
    assert providers[0]["api_key"] == "magpie"


def test_v8_delete_document_and_case_cleanup(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "删除测试患者", "inpatient_no": "D001"})
        stored1 = paths.originals_dir / str(case["id"]) / "doc1.pdf"
        stored2 = paths.originals_dir / str(case["id"]) / "doc2.pdf"
        stored1.parent.mkdir(parents=True, exist_ok=True)
        stored1.write_bytes(b"%PDF-1.4 fake1")
        stored2.write_bytes(b"%PDF-1.4 fake2")
        doc1 = store.add_document(case["id"], title="危重单", doc_type="BZ", original_name="危重单.pdf", stored_path=str(stored1.relative_to(paths.data_dir)), page_count=1, parse_note="", pages=[{"page_index": 1, "text": "测试文本一", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}])
        doc2 = store.add_document(case["id"], title="待产记录", doc_type="DC", original_name="待产记录.pdf", stored_path=str(stored2.relative_to(paths.data_dir)), page_count=1, parse_note="", pages=[{"page_index": 1, "text": "测试文本二", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}])
        cache1 = paths.pages_dir / f"doc_{doc1}_p001.jpg"
        cache2 = paths.pages_dir / f"doc_{doc2}_p001.jpg"
        cache1.write_bytes(b"jpg1")
        cache2.write_bytes(b"jpg2")
        run_id = store.create_audit_run(case["id"])
        findings = store.replace_findings(case["id"], run_id, [
            {"severity": "高", "category": "记录缺失", "title": "危重单问题", "evidence": "测试文本一", "reason": "r", "document_id": doc1, "page": 1, "evidence_verified": True},
            {"severity": "中", "category": "跨文书矛盾", "title": "跨文书问题", "evidence": "测试", "reason": "r", "document_id": None, "page": None, "evidence_verified": False},
            {"severity": "低", "category": "术语规范", "title": "待产记录问题", "evidence": "测试文本二", "reason": "r", "document_id": doc2, "page": 1, "evidence_verified": True},
        ])
        fb = store.create_feedback({"case_id": case["id"], "finding_id": findings[0]["id"], "feedback_type": "误报", "content": "测试反馈"})
        fb_path = paths.feedback_dir / f"{store.fb_code(fb['id'])}.md"
        assert fb_path.is_file()
        call_id = store.create_llm_call(case_id=case["id"], call_type="audit", model="m", status="ok", started_at="2026-12-23T10:00:00")

        # 删除其中一份文书：该文书问题、跨文书问题、原 PDF 与页面缓存都清除；另一份文书问题保留
        store.delete_document(doc1)
        left = store.list_findings(case["id"])
        assert [f["title"] for f in left] == ["待产记录问题"]
        assert store.get_document(doc1) is None and not stored1.exists() and not cache1.exists()
        assert stored2.exists() and cache2.exists()
        assert store.list_pages(doc1) == []

        # 删除病例：病例下所有数据、原文件、缓存、反馈归档一起清理
        store.delete_case(case["id"])
        assert store.get_case(case["id"]) is None
        assert store.list_documents(case["id"]) == [] and store.list_findings(case["id"]) == []
        assert store.list_feedback() == [] and not fb_path.exists()
        assert store.get_llm_call(call_id) is None
        assert not stored2.exists() and not cache2.exists()
        assert not (paths.originals_dir / str(case["id"])).exists()
    finally:
        store.close()


def test_v8_keepalive_unconsumed_body_does_not_break_next_request(tmp_path):
    """回归：POST 接口未主动读取请求体时，Keep-Alive 下一个 GET 不能变成 {}GET 并返回 501。"""
    import http.client

    paths = _new_paths(tmp_path)
    app = V8App(paths)
    case = app.store.create_case({"patient_name": "长连接测试"})
    app.store.add_document(
        case["id"],
        title="待产记录",
        doc_type="DC",
        original_name="待产记录.pdf",
        stored_path="originals/x.pdf",
        page_count=1,
        parse_note="",
        pages=[{"page_index": 1, "text": "待产记录 胎心140", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
    )
    fake = FakeClient({"findings": []})
    app.client.complete = lambda prompt, **kwargs: fake.complete(prompt, **kwargs)  # type: ignore[method-assign]
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        # 1) /api/cases/{id}/audit 的处理器不读取请求体，但会带着 {} body 提交
        conn.request("POST", f"/api/cases/{case['id']}/audit", body=b"{}", headers={"Content-Type": "application/json"})
        resp1 = conn.getresponse()
        data1 = json.loads(resp1.read().decode("utf-8"))
        assert resp1.status == 200 and data1["ok"] is True
        # 2) 同一个 Keep-Alive 连接立即 GET /api/overview，之前会返回 501 Unsupported method ('{}GET')
        conn.request("GET", "/api/overview")
        resp2 = conn.getresponse()
        data2 = json.loads(resp2.read().decode("utf-8"))
        assert resp2.status == 200 and data2["cases"] == 1
        # 3) 继续在相同连接上发其他请求仍正常
        conn.request("GET", "/api/live")
        resp3 = conn.getresponse()
        assert resp3.status == 200
        resp3.read()
        conn.request("POST", "/api/cases", body=b"{}", headers={"Content-Type": "application/json"})
        resp4 = conn.getresponse()
        data4 = json.loads(resp4.read().decode("utf-8"))
        assert resp4.status == 200 and data4["case"]["id"] != case["id"]
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_v8_llm_fallback_retry_and_logging(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        fake_providers = [
            {"key": "p1", "name": "主模型", "base_url": "http://x/v1", "model": "m1", "api_key": "k", "reasoning_effort": ""},
            {"key": "p2", "name": "备用模型", "base_url": "http://x/v1", "model": "m2", "api_key": "k", "reasoning_effort": ""},
        ]
        monkeypatch.setattr(client, "providers", lambda: fake_providers)
        monkeypatch.setattr("chartproof_v8.llm.time.sleep", lambda _s: None)
        seen = []

        def fake_post(provider, messages, *, timeout, max_tokens, on_delta):
            seen.append(provider["model"])
            if provider["model"] == "m1":
                raise LlmError("接口返回 501：Not Implemented")
            on_delta("连接正常")
            return "连接正常", {"usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}, "finish_reason": "stop"}

        monkeypatch.setattr(client, "_post_messages", fake_post)
        res = client.complete("hello", call_type="test")
        assert res["model"] == "m2" and res["usage"]["total_tokens"] == 4
        assert seen == ["m1", "m2"]  # 主模型 501 后立即切换备用模型
        call = store.list_llm_calls(1)[0]
        assert call["status"] == "ok" and call["total_tokens"] == 4 and call["model"] == "m2"
        log_text = (paths.logs_dir / "v8.log").read_text(encoding="utf-8")
        assert "接口返回 501" in log_text and "LLM 调用成功" in log_text

        # 所有模型都失败：自动重试一轮，共尝试 2 个模型 × 2 轮，并抛出明确错误
        attempts = []

        def fail_all(provider, messages, *, timeout, max_tokens, on_delta):
            attempts.append(provider["model"])
            raise LlmError("接口返回 501：Not Implemented")

        monkeypatch.setattr(client, "_post_messages", fail_all)
        with pytest.raises(LlmError, match="所有模型都调用失败"):
            client.complete("hello", call_type="test")
        assert attempts == ["m1", "m2", "m1", "m2"]
        assert "所有模型都调用失败" in (paths.logs_dir / "v8.log").read_text(encoding="utf-8")
    finally:
        store.close()


def test_v8_stream_interrupted_without_completion_marker(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        provider = {"name": "假模型", "model": "fake"}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n'

        monkeypatch.setattr("chartproof_v8.llm.urllib.request.urlopen", lambda request, timeout=None: FakeResp())
        with pytest.raises(LlmError, match="中途中断"):
            client._read_stream("http://x/v1/chat/completions", {"model": "fake"}, {}, 30, lambda _c: None, provider, 100)
    finally:
        store.close()


@needs_cn_font
def test_v8_auto_import_extracts_identity_and_groups_cases(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        font_text = "入院日期：2026-11-28 科室：产科 病区：产房 请核对患者信息与记录内容"
        pdfs = {
            "危重单.pdf": [["危重单", f"姓名：测试甲 病案号：T1001 床号：待01 {font_text}", "2026-11-28 17:30 下病重医嘱 穿刺处敷料干燥 生命体征平稳"]],
            "待产记录.pdf": [["待产记录", f"姓名：测试甲 病案号：T1001 床号：待09 {font_text}", "2026-11-28 18:00 胎心140 宫缩规律 继续观察"]],
            "出生记录.pdf": [["出生记录", "姓名：测试甲之女 病案号：T1001_1 出生时间：2026-12-20 20:28", "新生儿体重3200g 身长50cm Apgar 10分"]],
            "产程记录.pdf": [["产程记录", "姓名：测试乙 病案号：T2002 床号：03 入院日期：2026-12-19", "2026-12-20 04:45 宫口全 破膜 羊水清 胎心140"]],
        }
        results = []
        for name, pages in pdfs.items():
            p = tmp_path / name
            _make_pdf(p, pages)
            results.append(auto_import_pdf(paths, store, name, p.read_bytes()))
        assert results[0]["identity"]["patient_name"] == "测试甲"
        assert results[0]["identity"]["inpatient_no"] == "T1001"
        assert results[0]["identity"]["bed_no"] == "待01"
        assert results[0]["identity"]["admission_date"] == "2026-11-28"
        assert results[0]["identity"].get("department") == "产科"
        case_a = results[0]["case"]["id"]
        assert results[1]["case"]["id"] == case_a and results[2]["case"]["id"] == case_a  # 同住院号（含新生儿副号 _1）归入同一病例
        assert results[3]["case"]["id"] != case_a and results[3]["case"]["patient_name"] == "测试乙"
        docs_a = store.list_documents(case_a)
        assert len(docs_a) == 3 and {d["doc_type"] for d in docs_a} == {"BZ", "DC", "XSE"}
        case_a_data = store.get_case(case_a)
        assert case_a_data["patient_name"] == "测试甲" and case_a_data["inpatient_no"] == "T1001"
        assert len(store.list_cases()) == 2
        # 再次导入同一患者的其他 PDF：归并到已有病例而不是新建
        pdf_extra = tmp_path / "血糖记录单.pdf"
        _make_pdf(pdf_extra, [["血糖记录单", "姓名：测试乙 病案号：T2002 床号：03", "2026-12-19 空腹血糖 5.2 mmol/L 餐后 6.8"]])
        extra = auto_import_pdf(paths, store, "血糖记录单.pdf", pdf_extra.read_bytes())
        assert extra["case"]["id"] == results[3]["case"]["id"] and extra["created_case"] is False
        assert len(store.list_cases()) == 2
    finally:
        store.close()


@needs_cn_font
def test_v8_web_auto_import_endpoint(tmp_path):
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    boundary = "----V8AutoImportBoundary"
    try:
        p1 = tmp_path / "待产记录.pdf"
        p2 = tmp_path / "产程记录.pdf"
        _make_pdf(p1, [["待产记录", "姓名：自动患者甲 病案号：A9001 床号：12 入院日期：2026-12-19", "2026-12-19 18:00 胎心140 宫缩规律"]])
        _make_pdf(p2, [["产程记录", "姓名：自动患者乙 病案号：B9002 床号：15 入院日期：2026-12-20", "2026-12-20 08:00 宫口2cm 未破 胎心142"]])
        parts = []
        for p in (p1, p2):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{p.name}\"\r\nContent-Type: application/pdf\r\n\r\n".encode("utf-8") + p.read_bytes() + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(base + "/api/import", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True and len(payload["cases"]) == 2 and len(payload["documents"]) == 2
        names = {c["case"]["patient_name"] for c in payload["cases"]}
        assert names == {"自动患者甲", "自动患者乙"}
        with urllib.request.urlopen(base + "/api/cases", timeout=10) as resp:
            cases = json.loads(resp.read().decode("utf-8"))["cases"]
        assert len(cases) == 2 and {c["inpatient_no"] for c in cases} == {"A9001", "B9002"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_v8_audit_with_fake_llm_and_feedback_correction(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "测试患者甲", "inpatient_no": "T000001", "bed_no": "待01", "admission_date": "2026-11-28"})
        store.add_document(
            case["id"],
            title="危重单",
            doc_type="BZ",
            original_name="危重单.pdf",
            stored_path="originals/bz.pdf",
            page_count=2,
            parse_note="",
            pages=[
                {"page_index": 1, "text": "床号：待01 G2P1A0L1 孕30周+6天\n2026-11-28 17:30 下病重医嘱，穿刺处辅料干燥。", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
                {"page_index": 2, "text": "床号：待09\n2026-11-29 08:00 血压110/98 生命体征平稳。", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
            ],
        )
        store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "床号：待09 G3P1A0L1 孕30周\n2026-11-28 18:00 胎心140。", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        answer = {
            "findings": [
                {"severity": "高", "category": "跨文书矛盾", "title": "GPAL 不一致", "document_title": "跨文书", "page": 1, "evidence": "G2P1A0L1", "reason": "危重单与待产记录 GPAL 不一致", "suggestion": "核对孕产史", "rule_ref": "QS-51"},
                {"severity": "中", "category": "记录缺失", "title": "交班小结缺失", "document_title": "危重单", "page": 1, "evidence": "下病重医嘱", "reason": "本地统计交班小结数为 0", "suggestion": "补齐交班小结", "rule_ref": "QS-51"},
                {"severity": "提示", "category": "术语规范", "title": "辅料应为敷料", "document_title": "危重单", "page": 1, "evidence": "穿刺处辅料干燥", "reason": "错别字", "suggestion": "改为敷料", "rule_ref": "skill-BZ"},
                {"severity": "低", "category": "其他", "title": "证据不存在的问题", "document_title": "危重单", "page": 1, "evidence": "不存在的原文证据", "reason": "用于验证证据未核验标记", "suggestion": ""},
            ]
        }
        fake = FakeClient(answer)
        result = run_audit(paths, store, fake, case["id"])
        assert result["findings_count"] == 4
        assert len(fake.prompts) == 1
        prompt = fake.prompts[0]
        assert "skill-BZ" in prompt and "QS-51" in prompt and "跨文书摘要" in prompt
        assert "测试患者甲" not in prompt  # 已脱敏
        assert "G2P1A0L1" in prompt
        findings = store.list_findings(case["id"])
        by_title = {f["title"]: f for f in findings}
        assert by_title["GPAL 不一致"]["evidence_verified"] == 1
        assert by_title["交班小结缺失"]["evidence_verified"] == 1
        assert by_title["证据不存在的问题"]["evidence_verified"] == 0
        assert any(f["rule_ref"] == "skill-BZ" for f in findings)
        last = store.last_audit_run(case["id"])
        assert last and last["status"] == "ok" and last["total_tokens"] == 150 and "skill-BZ" in last["skills_json"]
        assert any(x.startswith("QS-") for x in last["kb_ids_json"])

        # 反馈 → AI 草稿 → 保存生成新版本
        fb = store.create_feedback({"case_id": case["id"], "doc_type": "BZ", "feedback_type": "规则缺失", "content": "危重单床号变化应在首次记录中提示转床时间与原因", "expected": "增加床号变化检查要点"})
        draft_answer = {
            "target": "skill",
            "target_id": "skill-BZ",
            "title": "危重护理记录单审核技能",
            "doc_types": ["BZ"],
            "content": "## 检查重点\n- 交班小结不得缺失\n- 床号变化需记录转床时间与原因\n",
            "summary": "补充床号变化检查要点",
        }
        draft_client = FakeClient(draft_answer)
        draft = generate_feedback_draft(paths, store, draft_client, fb["id"])
        assert draft["target"] == "skill" and draft["target_id"] == "skill-BZ" and "床号变化" in draft["content"]
        assert "危重单床号变化" in draft_client.prompts[0]
        applied = apply_feedback_draft(store, fb["id"], draft)
        assert applied["target"] == "skill" and applied["id"] == "skill-BZ" and applied["version"] == 2
        updated_skill = store.skills.get("skill-BZ")
        assert updated_skill and updated_skill["version"] == 2 and "床号变化需记录转床时间" in updated_skill["body"]
        assert (paths.versions_dir / "skills" / "skill-BZ" / "v1.md").is_file()
        assert store.get_feedback(fb["id"])["status"] == "processed"
        assert "床号变化" in (paths.feedback_dir / f"{store.fb_code(fb['id'])}.md").read_text(encoding="utf-8")

        # 新增知识条目草稿
        fb2 = store.create_feedback({"content": "疼痛评分应包含 NRS 数字评分", "feedback_type": "规则缺失"})
        draft2 = {"target": "knowledge", "target_id": "", "title": "疼痛评分使用 NRS", "category": "专科经验", "doc_types": ["CC", "BZ"], "tags": ["疼痛评分"], "content": "## 要求\n使用 0-10 分 NRS 数字评分并记录复评。", "summary": "新增疼痛评分知识"}
        applied2 = apply_feedback_draft(store, fb2["id"], draft2)
        assert applied2["target"] == "knowledge" and applied2["id"].startswith("KB-") and applied2["version"] == 1
        new_kb = store.knowledge.get(applied2["id"])
        assert new_kb and "NRS" in new_kb["body"]
    finally:
        store.close()


def test_v8_reaudit_merges_findings_and_preserves_old_documents(tmp_path):
    """回归：上传新文书后重新审核，旧文书问题必须保留，新增问题追加，人工状态不丢失。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "合并测试患者", "inpatient_no": "M0001", "bed_no": "待08"})
        dc_id = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "2026-12-19 18:00 胎心140次/分\n阿托西班调量后宫缩平稳\n滴速30d/分", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        fake = FakeClient(
            {
                "findings": [
                    {"severity": "中", "category": "术语规范", "title": "滴速单位书写不规范“d/分”", "document_title": "待产记录", "page": 1, "evidence": "滴速30d/分", "reason": "应写滴/分", "suggestion": "修改", "rule_ref": "skill-DC"},
                    {"severity": "低", "category": "记录缺失", "title": "阿托西班调量后无观察记录", "document_title": "待产记录", "page": 1, "evidence": "阿托西班调量", "reason": "缺少观察", "suggestion": "补充", "rule_ref": ""},
                    {"severity": "低", "category": "临床逻辑", "title": "历史问题本次未再输出", "document_title": "待产记录", "page": 1, "evidence": "胎心140", "reason": "测试保留", "suggestion": "", "rule_ref": ""},
                ]
            }
        )
        first = run_audit(paths, store, fake, case["id"])
        assert first["findings_count"] == 3
        assert first["new_findings_count"] == 3 and first["matched_findings_count"] == 0 and first["retained_findings_count"] == 0
        first_rows = {f["title"]: f for f in store.list_findings(case["id"])}
        accepted_id = first_rows["滴速单位书写不规范“d/分”"]["id"]
        store.update_finding_status(accepted_id, "accepted")

        tz_id = store.add_document(
            case["id"],
            title="生命体征记录单",
            doc_type="TZ",
            original_name="生命体征记录单.pdf",
            stored_path="originals/tz.pdf",
            page_count=2,
            parse_note="",
            pages=[
                {"page_index": 1, "text": "2026-12-20 08:00 血压110/98 脉压差12mmHg", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
                {"page_index": 2, "text": "2026-12-20 12:00 停持续心电监护后无记录", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
            ],
        )
        fake.answer = {
            "findings": [
                # 两份旧问题与上次标题/证据一致，应更新而不是重复插入
                {"severity": "高", "category": "术语规范", "title": "滴速单位书写不规范d/分", "document_title": "待产记录", "page": 1, "evidence": "滴速30d/分", "reason": "应写滴/分", "suggestion": "修改", "rule_ref": "skill-DC"},
                {"severity": "中", "category": "记录缺失", "title": "阿托西班调量后无观察记录", "document_title": "待产记录", "page": 1, "evidence": "阿托西班调量", "reason": "缺少观察", "suggestion": "补充", "rule_ref": ""},
                # 新文书新增问题 + 1 条跨文书问题
                {"severity": "高", "category": "临床逻辑", "title": "脉压差过窄疑为血压录入错误", "document_title": "生命体征记录单", "page": 1, "evidence": "血压110/98", "reason": "脉压差仅12mmHg", "suggestion": "核实", "rule_ref": "skill-TZ"},
                {"severity": "中", "category": "记录缺失", "title": "停心电监护后无记录", "document_title": "生命体征记录单", "page": 2, "evidence": "停持续心电监护后无记录", "reason": "记录断档", "suggestion": "补充", "rule_ref": "skill-TZ"},
                {"severity": "中", "category": "跨文书矛盾", "title": "胎心记录与生命体征记录时间矛盾", "document_title": "跨文书", "page": 1, "evidence": "胎心140", "reason": "时间不一致", "suggestion": "核对", "rule_ref": ""},
            ]
        }
        second = run_audit(paths, store, fake, case["id"])
        rows = store.list_findings(case["id"])
        assert second["findings_count"] == len(rows) == 6  # 3 条旧问题全部保留 + 3 条新增（2 条新文书 + 1 条跨文书）
        assert second["new_findings_count"] == 3
        assert second["matched_findings_count"] == 2
        assert second["retained_findings_count"] == 1
        by_title = {f["title"]: f for f in rows}
        assert "历史问题本次未再输出" in by_title and by_title["历史问题本次未再输出"]["status"] == "pending"
        assert by_title["历史问题本次未再输出"]["document_id"] == dc_id
        accepted = by_title["滴速单位书写不规范d/分"]
        assert accepted["id"] == accepted_id and accepted["status"] == "accepted" and accepted["severity"] == "高"
        tz_finding = by_title["脉压差过窄疑为血压录入错误"]
        assert tz_finding["document_id"] == tz_id and tz_finding["document_title"] == "生命体征记录单"
        assert tz_finding["page_index"] == 1 and tz_finding["status"] == "pending"
        cross = by_title["胎心记录与生命体征记录时间矛盾"]
        assert cross["document_id"] is None and cross["document_title"] == "跨文书"
        assert len([f for f in rows if f["title"] == "阿托西班调量后无观察记录"]) == 1
        last = store.last_audit_run(case["id"])
        assert last and last["findings_count"] == 5 and last["status"] == "ok"

        # 再次审核返回完全相同的内容：不重复追加，人工确认状态保持
        third = run_audit(paths, store, fake, case["id"])
        assert third["findings_count"] == 6 and third["new_findings_count"] == 0 and third["matched_findings_count"] == 5
        assert store.get_finding(accepted_id)["status"] == "accepted"

        # 跨次合并兼容模型改写标题与引用摘要前缀；不同文书不误合并
        old_row = {"title": "滴速单位书写不规范（d/分）", "evidence": "安宝8d/分静滴顺利", "document_id": dc_id, "category": "术语规范"}
        new_row = {"title": "待产记录使用不规范缩写“d/分”", "evidence": "[2026-11-28 17:00 | DC P1] 安宝8d/分静滴顺利", "document_id": dc_id, "category": "术语规范"}
        assert V8Store._finding_match_score(old_row, new_row) >= 0.9
        assert V8Store._finding_match_score(old_row, {**new_row, "document_id": tz_id}) == 0.0
    finally:
        store.close()


@needs_cn_font
def test_v8_web_api_end_to_end_with_fake_llm(tmp_path):
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    answer = {"findings": [{"severity": "高", "category": "记录缺失", "title": "测试问题", "document_title": "产程记录", "page": 1, "evidence": "宫口容指", "reason": "测试原因", "suggestion": "测试建议", "rule_ref": "skill-CC"}]}
    fake = FakeClient(answer)

    def fake_complete(prompt, **kwargs):
        return fake.complete(prompt, **kwargs)

    app.client.complete = fake_complete  # type: ignore[method-assign]
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    def http(path, method="GET", payload=None, raw=None, headers=None):
        data = raw
        hdrs = dict(headers or {})
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    try:
        status, health = http("/api/health")
        assert status == 200 and health["service"] == "chartproof-v8"
        status, overview = http("/api/overview")
        assert status == 200 and overview["skills"] == 13 and overview["knowledge"] == 95

        status, created = http("/api/cases", "POST", {"patient_name": "网页测试患者", "inpatient_no": "W8-001"})
        case_id = created["case"]["id"]
        # 上传 PDF（multipart）
        pdf = tmp_path / "产程记录.pdf"
        _make_pdf(pdf, [["产程记录", "姓名：网页测试患者 病案号：W8-001", "2026-12-20 18:30 宫口容指 胎心145 25S/4-5min 未破"]])
        boundary = "----V8TestBoundary123"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"产程记录.pdf\"\r\nContent-Type: application/pdf\r\n\r\n".encode("utf-8")
            + pdf.read_bytes()
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        status, upload = http(f"/api/cases/{case_id}/documents", "POST", raw=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert status == 200 and upload["ok"] and upload["documents"][0]["doc_type"] == "CC"
        doc_id = upload["documents"][0]["id"]
        status, detail = http(f"/api/cases/{case_id}")
        assert detail["documents"] and not detail["findings"]
        status, page = http(f"/api/documents/{doc_id}/pages/1")
        assert page["page"]["blocks"]
        # 审核（fake LLM）
        status, audit = http(f"/api/cases/{case_id}/audit", "POST", {})
        assert status == 200 and audit["ok"] and audit["result"]["findings_count"] == 1
        assert fake.prompts and "skill-CC" in fake.prompts[0]
        status, detail = http(f"/api/cases/{case_id}")
        assert len(detail["findings"]) == 1 and detail["findings"][0]["evidence_verified"] == 1
        # 问题状态更新
        fid = detail["findings"][0]["id"]
        status, upd = http(f"/api/findings/{fid}", "PATCH", {"status": "accepted"})
        assert status == 200 and upd["finding"]["status"] == "accepted"
        # 反馈提交 + AI 草稿 + 应用
        status, fb = http("/api/feedback", "POST", {"case_id": case_id, "doc_type": "CC", "feedback_type": "规则缺失", "content": "增加宫口开大记录格式检查"})
        fid_fb = fb["feedback"]["id"]
        assert fid_fb
        fake.answer = {"target": "skill", "target_id": "skill-CC", "title": "产程记录审核技能", "doc_types": ["CC"], "content": "## 检查重点\n- 宫口记录需量化\n", "summary": "补充宫口量化检查"}
        status, draft = http(f"/api/feedback/{fid_fb}/draft", "POST", {})
        assert status == 200 and draft["draft"]["target"] == "skill"
        status, applied = http(f"/api/feedback/{fid_fb}/apply", "POST", {"draft": draft["draft"]})
        assert status == 200 and applied["result"]["id"] == "skill-CC" and applied["result"]["version"] == 2
        status, skills = http("/api/skills")
        assert next(s for s in skills["skills"] if s["id"] == "skill-CC")["version"] == 2
        # 实时状态 / 调用日志 / 设置接口
        status, live = http("/api/live")
        assert status == 200 and "active" in live and "recent" in live
        status, calls = http("/api/llm/calls")
        assert status == 200 and "summary" in calls
        status, logs = http("/api/logs?lines=50")
        assert status == 200 and "lines" in logs and logs["path"].endswith("v8.log")
        status, settings = http("/api/settings")
        assert status == 200 and "settings" in settings and "providers" in settings
        status, patched = http("/api/settings", "PATCH", {"timeout": 150, "mask": True})
        assert status == 200 and patched["settings"]["timeout"] == 150
        # 少量页面静态资源
        with urllib.request.urlopen(base + "/", timeout=10) as resp:
            html = resp.read().decode("utf-8")
        assert "ChartProof V8" in html and "app.js" in html
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()
