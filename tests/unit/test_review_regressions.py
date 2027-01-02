"""针对 2026-12-24 独立审查报告问题的回归测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chartproof_v8.audit import (
    _extract_identity,
    _filter_rule_ref,
    _find_import_case,
    _main_inpatient_no,
    _match_document,
    _normalize_patient_name,
    _parse_findings,
    _parse_identity_text,
    _resolve_identity_case,
    auto_import_pdf_batch,
    retrieve_kb,
    run_audit,
)
from chartproof_v8.config import V8Paths
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.kb_rag import EVENT_TAG_KEYWORDS, KbChunk, KbRagService
from chartproof_v8.llm import LlmClient, LlmError
from chartproof_v8.store import (
    DEFAULT_SKILLS,
    V8Store,
    builtin_knowledge_ids,
    builtin_skill_ids,
    guess_doc_type,
)
from chartproof_v8.timeline import DocPacket, build_case_digest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = ROOT / "deliverables" / "模拟样本" / "standard"


class FakeLlm:
    def __init__(self, answer: dict):
        self.answer = answer
        self.prompts: list[str] = []
        self.settings = {"max_tokens": 4096, "mask": True, "shift_dates": True}

    def complete(self, prompt: str, **_kwargs):
        self.prompts.append(prompt)
        return {"text": json.dumps(self.answer, ensure_ascii=False), "model": "fake", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}, "call_id": 1}


def _new_store(tmp_path: Path) -> tuple[V8Paths, V8Store]:
    paths = V8Paths(data_dir=tmp_path / "data")
    paths.ensure_dirs()
    return paths, V8Store(paths)


def _add_doc(store: V8Store, case_id: int, title: str, doc_type: str | None, text: str, *, page_count: int = 1) -> int:
    return store.add_document(
        case_id,
        title=title,
        doc_type=doc_type,
        original_name=f"{title}.pdf",
        stored_path=f"originals/{title}.pdf",
        page_count=page_count,
        parse_note="",
        pages=[{"page_index": 1, "text": text, "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
    )


# ------------------------------------------------------------------ P0-1 / P1-6 身份与表头解析


def test_standard_samples_import_as_single_correct_patient(tmp_path):
    """验收：项目自带 12 份标准模拟 PDF 一次拖入后只建 1 个病例，身份与 12 类文书类别全部正确。"""
    pdfs = sorted(SAMPLE_DIR.glob("*.pdf"))
    assert len(pdfs) == 12
    paths, store = _new_store(tmp_path)
    try:
        files = [(p.name, p.read_bytes()) for p in pdfs]
        result = auto_import_pdf_batch(paths, store, files)
        assert len(result["cases"]) == 1, result.get("warnings")
        case = result["cases"][0]["case"]
        assert case["patient_name"] == "测试患者甲"
        assert case["inpatient_no"] == "T000001"
        assert case["bed_no"] == "12"
        assert case["admission_date"] == "2026-11-28"
        docs = store.list_documents(case["id"])
        assert len(docs) == 12
        expected_types = {"TW", "TZ", "DC", "BZ", "XT", "FM", "CY", "XSE", "HC", "CC", "YZ", "HL"}
        assert {d["doc_type"] for d in docs} == expected_types
    finally:
        store.close()


def test_form_row_pairing_preserves_label_and_empty_placeholder():
    from chartproof_v8.pdf import _format_form_row

    row = _format_form_row(["入院体重", "62", "分娩日体重", "61", "手术日体重", "疼痛评分", "3"])
    assert row == "入院体重：62  分娩日体重：61  手术日体重：（空）  疼痛评分：3"


def test_identity_regex_variants_and_per_field_backfill(tmp_path):
    spaced = _parse_identity_text("姓 名 王 小 明 性 别 女 年 龄 28岁 病案号：ZY001 科别：产房")
    assert spaced["patient_name"] == "王小明"
    assert spaced["inpatient_no"] == "ZY001"
    assert spaced["department"] == "产房"
    table = _parse_identity_text("| 姓名 | 李小明 | 性别 | 女 | 住院号 | ZY001 | 床号 | 12 |")
    assert table["patient_name"] == "李小明" and table["inpatient_no"] == "ZY001" and table["bed_no"] == "12"
    # 第一页只有病案号、第二页才有姓名与入院日期：每个字段都应继续向后页补齐
    info = _extract_identity(
        [
            {"blocks": [{"text": "病案号：A1001"}], "text": "病案号：A1001"},
            {"blocks": [{"text": "姓名：张三 入院日期：2026-12-01 科室：产科"}], "text": ""},
        ]
    )
    assert info["inpatient_no"] == "A1001" and info["patient_name"] == "张三"
    assert info["admission_date"] == "2026-12-01" and info["department"] == "产科"
    assert "patient_name" not in _parse_identity_text("姓名 性别 女")


def test_inpatient_no_suffix_and_admission_date_matching(tmp_path):
    assert _main_inpatient_no("ZY2026-001") == "ZY2026-001"
    assert _main_inpatient_no("ZY2026-002") == "ZY2026-002"
    assert _main_inpatient_no("T1001_1") == "T1001"
    assert _main_inpatient_no("T1001_2") == "T1001"
    assert _main_inpatient_no("1008833_12") == "1008833"
    assert _normalize_patient_name("刘芳之子") == "刘芳"
    assert _normalize_patient_name("刘芳之女") == "刘芳"
    assert _normalize_patient_name("刘 芳") == "刘芳"

    _paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "甲", "inpatient_no": "MRN100", "admission_date": "2025-11-01"})
        # 同病案号主号（含 _1/_2 分支、不同入院日期）都属于同一患者病例，不能因入院日期不同拆开
        assert _find_import_case(store, {"patient_name": "甲", "inpatient_no": "MRN100", "admission_date": "2026-11-01"})["id"] == case["id"]
        assert _find_import_case(store, {"patient_name": "甲之女", "inpatient_no": "MRN100_1", "admission_date": "2026-11-02"})["id"] == case["id"]
        # 姓名“某某之子/之女”按孕妇“某某”归并（即使一方缺病案号）
        assert _find_import_case(store, {"patient_name": "甲之子"})["id"] == case["id"]
        merged, created = _resolve_identity_case(store, {"patient_name": "甲之子", "inpatient_no": "MRN100_1", "admission_date": "2026-11-02"})
        assert created is False and merged["id"] == case["id"]
        assert merged["patient_name"] == "甲" and merged["inpatient_no"] == "MRN100"

        # 已有病例为“某某之女”，后收到孕妇本人记录时纠正为孕妇姓名与完整初始病案号
        child_case = store.create_case({"patient_name": "王芳之女", "inpatient_no": "MRN200_1"})
        merged2, created2 = _resolve_identity_case(store, {"patient_name": "王芳", "inpatient_no": "MRN200", "admission_date": "2026-12-01"})
        assert created2 is False and merged2["id"] == child_case["id"]
        assert merged2["patient_name"] == "王芳" and merged2["inpatient_no"] == "MRN200"

        # 同名但病案号主号不同：仍视为不同患者
        assert _find_import_case(store, {"patient_name": "甲", "inpatient_no": "MRN999"}) is None
        # 无病案号时同名候选唯一可归并；多个同名病例不得静默择一
        store.create_case({"patient_name": "王芳", "inpatient_no": "MRN111"})
        store.create_case({"patient_name": "王芳", "inpatient_no": "MRN222"})
        assert _find_import_case(store, {"patient_name": "王芳"}) is None
        only_case = store.create_case({"patient_name": "孙七", "inpatient_no": "MRN333"})
        assert _find_import_case(store, {"patient_name": "孙七之女"})["id"] == only_case["id"]
    finally:
        store.close()


def test_content_title_used_when_filename_is_random():
    assert guess_doc_type("PDF_20261220") is None
    assert guess_doc_type("分娩记录") == "FM"
    assert guess_doc_type("核查单") == "HC"
    assert guess_doc_type("体征单") == "TZ" and guess_doc_type("分娩单") == "FM" and guess_doc_type("护理单") == "HL"


# ------------------------------------------------------------------ P0-2 合并与对账


def test_merge_reconciles_unmatched_pending_and_suppresses_dismissed(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "合并回归", "inpatient_no": "M1"})
        doc = _add_doc(store, case["id"], "待产记录", "DC", "2026-12-20 10:00 胎心100 20:00 胎心100")
        run1 = store.create_audit_run(case["id"])
        rows = store.replace_findings(
            case["id"],
            run1,
            [
                {"title": "胎心异常未复查", "category": "临床逻辑", "severity": "中", "document_id": doc, "document_title": "待产记录", "page": 1, "evidence": "[2026-12-20 10:00] 胎心100", "reason": "r", "suggestion": "s"},
                {"title": "将被清理的旧问题", "category": "术语规范", "severity": "低", "document_id": doc, "document_title": "待产记录", "page": 1, "evidence": "旧证据内容", "reason": "r", "suggestion": "s"},
            ],
        )
        old_id = rows[0]["id"]
        store.update_finding_status(old_id, "dismissed")
        # 新事件同标题但时间/数值锚点不同：不得命中已忽略旧壳，必须新增为 pending
        merged = store.merge_findings(
            case["id"],
            run1,
            [{"title": "胎心异常未复查", "category": "临床逻辑", "severity": "高", "document_id": doc, "document_title": "待产记录", "page": 1, "evidence": "[2026-12-20 20:00] 胎心100", "reason": "新事件", "suggestion": "s"}],
        )
        assert merged["added"] == 1 and merged["suppressed"] == 0 and merged["removed"] == 1
        rows = store.list_findings(case["id"])
        assert len(rows) == 2
        assert store.get_finding(old_id)["status"] == "dismissed"
        assert next(f for f in rows if f["title"] == "胎心异常未复查" and f["id"] != old_id)["status"] == "pending"
        assert not any(f["title"] == "将被清理的旧问题" for f in rows)
        # 同一锚点事件再次出现：由 dismissed 规则抑制，不新增也不改旧状态
        merged2 = store.merge_findings(
            case["id"],
            run1,
            [{"title": "胎心异常未复查", "category": "临床逻辑", "severity": "中", "document_id": doc, "document_title": "待产记录", "page": 1, "evidence": "[2026-12-20 10:00] 胎心100", "reason": "r", "suggestion": "s"}],
        )
        assert merged2["suppressed"] == 1 and merged2["added"] == 0
        # 被抑制的 dismissed 旧记录仍留在库中，必须计入 retained：2 条旧记录 - 1 条未命中的 pending = 1 条保留
        assert merged2["matched"] == 0 and merged2["removed"] == 1
        assert merged2["retained"] == 1 and merged2["total"] == 1
        assert len(store.list_findings(case["id"])) == 1
        assert store.get_finding(old_id)["status"] == "dismissed"
    finally:
        store.close()


def test_focus_audit_only_clears_scope_document_and_keeps_accepted(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "聚焦清理", "inpatient_no": "F1"})
        doc1 = _add_doc(store, case["id"], "待产记录", "DC", "2026-12-20 08:00 血压150/90")
        doc2 = _add_doc(store, case["id"], "生命体征记录单", "TZ", "2026-12-20 08:00 体温38.5")
        run_id = store.create_audit_run(case["id"])
        rows = store.replace_findings(
            case["id"],
            run_id,
            [
                {"title": "待产旧问题", "category": "临床逻辑", "document_id": doc1, "document_title": "待产记录", "page": 1, "evidence": "血压150/90"},
                {"title": "待产新pending", "category": "临床逻辑", "document_id": doc1, "document_title": "待产记录", "page": 1, "evidence": "血压150/90 新"},
                {"title": "体征旧问题", "category": "临床逻辑", "document_id": doc2, "document_title": "生命体征记录单", "page": 1, "evidence": "体温38.5"},
                {"title": "跨文书旧问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "page": None, "evidence": "证据"},
            ],
        )
        store.update_finding_status(rows[0]["id"], "accepted")
        fake = FakeLlm({"findings": []})
        res = run_audit(paths, store, fake, case["id"], document_id=doc1)
        assert res["run_findings_count"] == 0 and res["removed_findings_count"] == 1
        left = {f["title"] for f in store.list_findings(case["id"])}
        # 已确认问题保留；聚焦文书下未命中的 pending 被清理；其他文书与跨文书结论不受影响
        assert "待产旧问题" in left and "待产新pending" not in left
        assert "体征旧问题" in left and "跨文书旧问题" in left
    finally:
        store.close()


# ------------------------------------------------------------------ P0-3 SSE 心跳与非流式降级


def test_sse_heartbeat_does_not_reset_idle_timeout(tmp_path, monkeypatch):
    paths_obj, store = _new_store(tmp_path)
    try:
        client = LlmClient(paths_obj, store)
        provider = {"name": "假模型", "model": "fake"}
        lines = [": keepalive\n\n", ": keepalive\n\n", ": keepalive\n\n", "data: [DONE]\n"]

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for ln in lines:
                    yield ln.encode("utf-8")

        ticks = iter([0.0, 1.0, 3.0, 5.0])
        monkeypatch.setattr("chartproof_v8.llm.time.monotonic", lambda: next(ticks))
        monkeypatch.setattr("chartproof_v8.llm.urllib.request.urlopen", lambda request, timeout=None: FakeResp())
        with pytest.raises(LlmError, match="超时"):
            client._read_stream("http://x/v1/chat/completions", {"model": "fake"}, {}, 4, lambda _c: None, provider, 100)
    finally:
        store.close()


def test_stream_timeout_falls_back_to_non_stream(tmp_path, monkeypatch):
    paths, store = _new_store(tmp_path)
    try:
        client = LlmClient(paths, store)
        provider = {"key": "p1", "name": "测试", "base_url": "http://x/v1", "model": "m1", "api_key": "k", "reasoning_effort": ""}
        calls = {"stream": 0, "non_stream": 0}

        def fake_stream(*_args, **_kwargs):
            calls["stream"] += 1
            raise LlmError("模型响应超时（超过 5 秒未收到新输出，已接收 0 字）")

        def fake_post_json(url, payload, headers, timeout):
            calls["non_stream"] += 1
            return {"choices": [{"message": {"content": "降级成功"}, "finish_reason": "stop"}], "usage": {"total_tokens": 9}}

        monkeypatch.setattr(client, "_read_stream", fake_stream)
        monkeypatch.setattr(client, "_post_json", fake_post_json)
        text, meta = client._post_messages(provider, [{"role": "user", "content": "hi"}], timeout=5, max_tokens=100, on_delta=lambda _c: None)
        assert text == "降级成功"
        assert calls == {"stream": 1, "non_stream": 1}
        assert meta["usage"]["total_tokens"] == 9
    finally:
        store.close()


# ------------------------------------------------------------------ P0-4 证据核验与空列


def test_synthetic_empty_column_cannot_be_verified(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "核验测试", "inpatient_no": "V1"})
        _add_doc(store, case["id"], "催产引产", "CY", "|日期|时间|\n|---|---|\n|2026-12-18|09:43|")
        fake = FakeLlm(
            {
                "findings": [
                    {"severity": "中", "category": "记录缺失", "title": "检查者全空", "document_title": "催产引产", "page": 1, "evidence": "本页全空列：胎位、检查者", "reason": "全空", "suggestion": ""},
                    {"severity": "中", "category": "记录缺失", "title": "记录者签名空白", "document_title": "催产引产", "page": 1, "evidence": "记录者签名：", "reason": "签名缺失", "suggestion": ""},
                ]
            }
        )
        res = run_audit(paths, store, fake, case["id"])
        rows = {f["title"]: f for f in res["findings"]}
        assert rows["检查者全空"]["evidence_verified"] == 0
        assert "记录者签名空白" not in rows  # 签名是图片，按本院口径不再列入清单
    finally:
        store.close()


# ------------------------------------------------------------------ P1-1 / P1-2 知识库与 RAG


def test_kb_seed_only_enables_mapped_and_strips_dev_notes(tmp_path):
    _paths, store = _new_store(tmp_path)
    try:
        entries = store.knowledge.list()
        enabled = [e for e in entries if e["enabled"]]
        assert len(entries) == 103
        # v3 对齐后默认启用 24 条 mapped 规则（停用 7 条与纯文本技能冲突的条款，补齐 HL 3 条 + YZ 1 条）
        assert len(enabled) == 24
        # 覆盖全部 12 类文书（含 CY/FM/DC/CC/XSE 与 HL）
        enabled_types = {t for e in enabled for t in (e.get("doc_types") or [])}
        assert {"TW", "YZ", "HL", "BZ", "TZ", "XT", "HC", "CY", "FM", "DC", "CC", "XSE"} <= enabled_types
        qs96 = store.knowledge.get("QS-96")
        assert qs96 and qs96["enabled"] is True and "CY" in (qs96.get("doc_types") or [])
        qs02 = store.knowledge.get("QS-02")
        assert qs02 and "检查提示" not in qs02["body"] and "R-TW-01" not in qs02["body"] and qs02["enabled"] is True
        assert store.knowledge.get("QS-75")["enabled"] is False
    finally:
        store.close()


def test_kb_missing_preset_seeding_restores_new_entries_without_overwriting_user_edits(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        # 模拟旧版本数据目录：缺少新增条目，且用户改过 QS-02 正文
        for sid in ("QS-96", "QS-97", "QS-98", "QS-99", "QS-100", "QS-101", "QS-102", "QS-103"):
            store.knowledge.delete(sid)
        store.knowledge.save("QS-02", body="## 评价标准\n用户自定义正文")
        assert store.knowledge.get("QS-96") is None
        store.close()

        reopened = V8Store(paths)
        try:
            assert reopened.knowledge.get("QS-96")["enabled"] is True
            assert "用户自定义正文" in reopened.knowledge.get("QS-02")["body"]
            assert len(reopened.knowledge.list()) == 103
        finally:
            reopened.close()
        return
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass


def test_rule_ref_strict_whitelist_blocks_legacy_r_ids():
    assert _filter_rule_ref("R-TW-01", {"QS-02", "skill-TW"}) == ""
    assert _filter_rule_ref("QS-999、QS-02、skill-BZ", {"QS-02", "skill-BZ"}) == "QS-02、skill-BZ"
    assert _filter_rule_ref("《护理分级》WS/T 431-2023", {"QS-02"}) == "《护理分级》WS/T 431-2023"


def test_rag_terms_never_truncated_alphabetically_and_manual_tags_work(tmp_path):
    kb = KbRagService()
    try:
        chunks = []
        filler_terms = ["阿巴", "阿不", "阿才", "阿大", "阿二", "阿发", "阿个", "阿呵", "阿姨", "阿姐"]
        for i, term in enumerate(filler_terms):
            chunks.append(KbChunk(chunk_id=f"F-{i}", source_name="填充", category="通用", text=f"{term} 常规书写要求", doc_types=["*"], tags=[]))
        chunks.append(KbChunk(chunk_id="FETAL", source_name="胎心专科", category="产程", text="胎心异常减速应吸氧并复查", doc_types=["CC"], tags=["胎心异常"]))
        chunks.append(KbChunk(chunk_id="TW-ONLY", source_name="体温单", category="体温单", text="胎心异常表格填写要求", doc_types=["TW"], tags=["胎心异常"]))
        kb.upsert_chunks(chunks)
        query = " ".join(filler_terms * 30) + " 胎心异常"
        hits = kb.retrieve(query_text=query, doc_types=["CC"], event_tags=["胎心异常"], top_k=3)
        assert hits and hits[0].chunk_id == "FETAL"  # 专科匹配优先，且没有被字典序填充词挤出前 80 词
    finally:
        kb.close()

    paths, store = _new_store(tmp_path)
    try:
        custom = store.knowledge.save(
            None,
            meta={"title": "自定义胎心条款", "category": "专科经验", "doc_types": ["CC"], "tags": ["胎心异常"], "enabled": True},
            body="自定义内容，正文不含检索关键词甲乙丙",
        )
        hits = retrieve_kb(store, "无关关键词", ["CC"], ["胎心异常"], top_k=3)
        assert custom["id"] in [h.chunk_id for h in hits]
    finally:
        store.close()


# ------------------------------------------------------------------ P1-3 / P1-4 / P1-7 技能与 Prompt 口径


def test_builtin_skills_and_prompt_no_longer_contradict_wards_rules(tmp_path):
    skills = {s["id"]: s for s in DEFAULT_SKILLS}
    assert skills["skill-HC"]["name"] == "分娩安全核查记录审核技能"
    assert "手术安全核查记录审核技能" not in skills["skill-HC"]["body"]
    assert "确认临产" in skills["skill-HC"]["body"] or "确定临产" in skills["skill-HC"]["body"]
    assert "不得作为问题报告" in skills["skill-TW"]["body"]
    assert "体重栏写“卧床”等未给出具体数值" not in skills["skill-TW"]["body"]
    assert "本地统计交班小结数" not in skills["skill-BZ"]["body"]
    assert "新生儿性别/体重/身长/Apgar 与出生记录一致" not in skills["skill-FM"]["body"]
    assert "不要求记录 Apgar" in skills["skill-FM"]["body"]

    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "提示词测试", "inpatient_no": "P1", "admission_date": "2026-12-20"})
        _add_doc(store, case["id"], "体温单", "TW", "体温单 体重：卧床 疼痛评分 3")
        _add_doc(store, case["id"], "生命体征记录单", "TZ", "2026-12-20 08:00 血压120/80")
        fake = FakeLlm({"findings": []})
        run_audit(paths, store, fake, case["id"])
        prompt = fake.prompts[0]
        assert "非危重患者不得套用病重频次标准" in prompt
        assert "日期写法不统一" in prompt and "不要检查或报告" in prompt
        assert "交班小结数为 0" not in prompt
        assert "体重栏写“卧床”属于科室认可的合规写法" in prompt
        assert "手写签名是图片" in prompt and "不得报告“签名空白" in prompt
        assert "先临产/破膜/规律宫缩早于入院" not in prompt or "临产/破膜/规律宫缩早于入院登记属于常见就诊过程" in prompt
    finally:
        store.close()


def test_timeline_md_dot_dates_and_metric_regexes():
    digest = build_case_digest(
        [
            DocPacket(
                "TW",
                "体温单",
                [
                    (
                        1,
                        "|日期|时间|体温|\n|---|---|---|\n|12.06|21:00|36.5|\n|12.07|08:00|36.6|\n"
                        "|疼痛评分|\n|3|\n未行分娩镇痛。",
                    )
                ],
            )
        ],
        admission_date="2026-12-01",
    )
    joined = "\n".join(digest.timeline_lines)
    assert "2026-12-06 21:00" in joined and "2026-12-07 08:00" in joined
    assert digest.metrics.get("analgesia_mentions") is None
    assert digest.metrics.get("pain_score_mentions") == 1


# ------------------------------------------------------------------ P1-5 跨文书定位与删除依赖


def test_cross_document_finding_related_docs_page_fix_and_delete_dependency(tmp_path):
    docs = [
        {"id": 1, "title": "分娩记录", "doc_type": "FM", "page_count": 2},
        {"id": 2, "title": "催产引产", "doc_type": "CY", "page_count": 1},
        {"id": 3, "title": "血糖记录单", "doc_type": "XT", "page_count": 1},
    ]
    masked_pages = {
        (1, 1): "分娩记录首页内容",
        (1, 2): "破膜时间 06:30 第一产程记录",
        (2, 1): "破膜时间 07:10 滴注中",
        (3, 1): "空腹血糖 5.2",
    }
    masked_digest = "\n".join(masked_pages.values())
    answer = {
        "findings": [
            {"severity": "高", "category": "跨文书矛盾", "title": "破膜时间不一致", "document_title": "分娩记录", "page": 1, "evidence": "破膜时间", "reason": "分娩记录与催产引产破膜时间 06:30 与 07:10 不一致", "suggestion": "核对"},
            {"severity": "中", "category": "临床逻辑", "title": "页码需修正", "document_title": "分娩记录", "page": 1, "evidence": "破膜时间 06:30", "reason": "证据实际在第2页", "suggestion": ""},
            {"severity": "低", "category": "术语规范", "title": "跨文书在聚焦审核仍归属本文书", "document_title": "分娩记录", "page": 1, "evidence": "第一产程记录", "reason": "r", "suggestion": ""},
        ]
    }
    session = Deidentifier(enabled=False).create_session()
    parsed = _parse_findings(json.dumps(answer, ensure_ascii=False), docs=docs, masked_digest=masked_digest, masked_pages=masked_pages, session=session)
    cross = parsed[0]
    assert cross["category"] == "跨文书矛盾" and cross["document_id"] is None and cross["page"] is None
    related_ids = {d["document_id"] for d in cross["related_docs"]}
    assert {1, 2} <= related_ids and 3 not in related_ids
    fixed = parsed[1]
    assert fixed["document_id"] == 1 and fixed["page"] == 2  # 页码按实际命中页修正
    # 聚焦审核时即使模型写跨文书矛盾也归属被审核文书
    scope = docs[0]
    focus_parsed = _parse_findings(json.dumps({"findings": [answer["findings"][0]]}, ensure_ascii=False), docs=[scope], masked_digest=masked_pages[(1, 2)], masked_pages={(1, 2): masked_pages[(1, 2)]}, session=session, scope_doc=scope)
    assert focus_parsed[0]["document_id"] == 1

    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "跨文书测试", "inpatient_no": "X1"})
        run_id = store.create_audit_run(case["id"])
        store.replace_findings(
            case["id"],
            run_id,
            [
                {"title": "依赖催产的跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "破膜时间", "reason": "r", "related_docs": [{"document_id": 1, "title": "分娩记录", "page": 2}, {"document_id": 2, "title": "催产引产", "page": 1}]},
                {"title": "无关跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "其他", "reason": "r", "related_docs": [{"document_id": 1, "title": "分娩记录", "page": 1}]},
            ],
        )
        # 直接往 store 插入的真实文书 id 与上面不同：删除病例校验前先构造真实文书并关联
        doc_a = _add_doc(store, case["id"], "分娩记录", "FM", "破膜时间 06:30")
        doc_b = _add_doc(store, case["id"], "催产引产", "CY", "破膜时间 07:10")
        store.replace_findings(
            case["id"],
            run_id,
            [
                {"title": "依赖催产的跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "破膜时间", "reason": "r", "related_docs": [{"document_id": doc_a, "title": "分娩记录", "page": 1}, {"document_id": doc_b, "title": "催产引产", "page": 1}]},
                {"title": "只依赖分娩记录的跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "其他", "reason": "r", "related_docs": [{"document_id": doc_a, "title": "分娩记录", "page": 1}]},
            ],
        )
        store.delete_document(doc_b)
        left = [f["title"] for f in store.list_findings(case["id"])]
        assert left == ["只依赖分娩记录的跨文书问题"]
    finally:
        store.close()


# ------------------------------------------------------------------ P1-8 / P2-1 / P2-2 / P2-3 / P2-4 / P2-5 / P2-7


def test_no_text_audit_marks_no_text_and_never_ok(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "图片型", "inpatient_no": "IMG1"})
        store.add_document(
            case["id"], title="体温单", doc_type="TW", original_name="体温单.pdf", stored_path="originals/tw.pdf",
            page_count=1, parse_note="1 页无有效文字层",
            pages=[{"page_index": 1, "text": "", "blocks": [], "pipeline": "image_only", "text_layer_status": "none", "reason": "无文字层"}],
        )
        fake = FakeLlm({"findings": []})
        res = run_audit(paths, store, fake, case["id"])
        assert res.get("no_text") is True and res["pages_included"] == 0
        last = store.last_audit_run(case["id"])
        assert last and last["status"] == "no_text"
        assert fake.prompts == []
        assert store.get_case(case["id"])["last_audit_status"] == "no_text"
    finally:
        store.close()


def test_document_type_validation_regex_escape_and_audit_exception_marks_failed(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "边界", "inpatient_no": "B1"})
        doc = _add_doc(store, case["id"], "奇怪类型", "A[B-1", "2026-12-20 08:00 内容")
        with pytest.raises(ValueError):
            store.update_document(doc, {"doc_type": "BAD[1"})
        # 历史脏数据中的异常 doc_type 不得让正则崩溃
        assert _match_document("A[B-1", [{"id": 1, "title": "奇怪类型", "doc_type": "A[B-1", "page_count": 1}])["id"] == 1

        class BoomLlm(FakeLlm):
            def complete(self, *args, **kwargs):
                raise RuntimeError("意外异常")

        with pytest.raises(RuntimeError):
            run_audit(paths, store, BoomLlm({"findings": []}), case["id"])
        last = store.last_audit_run(case["id"])
        assert last and last["status"] == "failed" and "意外异常" in (last.get("error_message") or "")
    finally:
        store.close()


def test_tags_search_delete_feedback_validation_rollback_and_cache(tmp_path, monkeypatch):
    paths = V8Paths(data_dir=tmp_path / "data")
    from chartproof_v8.server import V8App, create_server

    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    def call(path, method="GET", payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        store = app.store
        status, created = call("/api/kb", "POST", {"title": "带标签条目", "category": "专科经验", "doc_types": ["CC"], "tags": ["独创标签阿尔法"], "enabled": True, "body": "内容"})
        assert status == 200 and created["entry"]["tags"] == ["独创标签阿尔法"]
        custom_id = created["entry"]["id"]
        status, found = call("/api/kb?keyword=" + urllib.request.quote("独创标签阿尔法"))
        assert status == 200 and any(e["id"] == custom_id for e in found["knowledge"])
        assert found["knowledge"][0]["builtin"] in (True, False)
        # 内置条目不可删除，自定义条目可删除
        status, err = call("/api/kb/QS-01", "DELETE")
        assert status == 400 and "内置" in err["error"]
        status, _ = call(f"/api/kb/{custom_id}", "DELETE")
        assert status == 200 and store.knowledge.get(custom_id) is None
        status, err = call("/api/skills/skill-BZ", "DELETE")
        assert status == 400
        status, custom_skill = call("/api/skills", "POST", {"name": "自定义技能", "doc_types": ["CC"], "enabled": True, "body": "正文"})
        skill_id = custom_skill["skill"]["id"]
        status, _ = call(f"/api/skills/{skill_id}", "DELETE")
        assert status == 200 and store.skills.get(skill_id) is None
        # 反馈状态枚举校验；重新打开清空处理结果字段
        fb = store.create_feedback({"content": "测试反馈", "feedback_type": "其他"})
        status, err = call(f"/api/feedback/{fb['id']}", "PATCH", {"status": "garbage_status"})
        assert status == 400
        store.update_feedback(fb["id"], {"status": "processed", "resolution_target": "skill", "resolution_id": "skill-BZ", "resolution_version": 2, "resolution_summary": "x", "resolution_note": "y"})
        status, reopened = call(f"/api/feedback/{fb['id']}", "PATCH", {"status": "pending"})
        assert status == 200 and reopened["feedback"]["status"] == "pending"
        assert reopened["feedback"]["resolution_id"] is None and reopened["feedback"]["resolution_summary"] is None
        # 回滚恢复目标版本的 enabled，而不是硬编码启用
        store.skills.save("skill-CC", meta={"enabled": False}, body="v2")
        store.skills.save("skill-CC", meta={"enabled": False}, body="v3")
        status, restored = call("/api/skills/skill-CC/restore", "POST", {"version": 2})
        assert status == 200 and restored["skill"]["enabled"] is False
        # MarkdownCollection 缓存：二次 list 不再重复读取文件
        store.knowledge.list()
        read_calls = {"n": 0}
        real_read = Path.read_text

        def counting_read(self, *args, **kwargs):
            if self.suffix == ".md":
                read_calls["n"] += 1
            return real_read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", counting_read)
        store.knowledge.list()
        store.knowledge.list()
        assert read_calls["n"] == 0
        store.knowledge.get("QS-02")
        assert read_calls["n"] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_provider_base_url_change_clears_old_key(tmp_path):
    from chartproof_v8 import config as v8config

    paths = V8Paths(data_dir=tmp_path / "cfg")
    paths.ensure_dirs()
    v8config.save_provider_configs(paths, [{"key": "primary", "name": "本地网关", "base_url": "http://127.0.0.1:3425/v1", "model": "group/deepseek-glm"}])
    v8config.save_api_keys(paths, {"primary": "local-secret"}, [])
    assert v8config.provider_configs(paths)[0]["has_key"] is True
    # 仅修改 Base URL/模型、未重新填密钥：旧密钥不得继续套用
    v8config.save_provider_configs(paths, [{"key": "primary", "name": "外地网关", "base_url": "https://api.example.com/v1", "model": "other-model"}])
    assert v8config.provider_configs(paths)[0]["has_key"] is False
    assert all(p["model"] != "group/deepseek-glm" for p in v8config.build_providers(paths))


def test_feedback_disabled_skill_warns_and_auto_match_only_enabled(tmp_path):
    from chartproof_v8.audit import apply_feedback_draft

    _paths, store = _new_store(tmp_path)
    try:
        store.skills.save("skill-BZ", meta={"enabled": False})
        fb = store.create_feedback({"doc_type": "BZ", "feedback_type": "误报", "content": "测试", "expected": "忽略"})
        # 手动指定停用技能：保存后给出明确警告
        res = apply_feedback_draft(store, fb["id"], {"target": "skill", "target_id": "skill-BZ", "title": "危重护理记录单审核技能", "doc_types": ["BZ"], "content": "## 检查重点\n- 新规则"})
        assert res["id"] == "skill-BZ" and store.skills.get("skill-BZ")["enabled"] is False
        assert "停用" in res["warning"] and "停用" in (store.get_feedback(fb["id"])["resolution_note"] or "")
        # 自动匹配只在启用技能里查找，不会把停用技能静默更新后标已处理
        fb2 = store.create_feedback({"doc_type": "BZ", "feedback_type": "误报", "content": "测试2"})
        res2 = apply_feedback_draft(store, fb2["id"], {"target": "skill", "target_id": "", "title": "危重护理技能2", "doc_types": ["BZ"], "content": "## 检查重点\n- 新规则2"})
        assert res2["id"] != "skill-BZ" and res2["entry"]["enabled"] is True
    finally:
        store.close()


def test_builtin_id_helpers():
    assert "skill-BZ" in builtin_skill_ids()
    assert "QS-01" in builtin_knowledge_ids()
    assert all(any(kw for kw in kws) for kws in EVENT_TAG_KEYWORDS.values())


def test_move_document_moves_direct_findings_and_cleans_dependent_cross(tmp_path):
    _paths, store = _new_store(tmp_path)
    try:
        case_a = store.create_case({"patient_name": "原病例", "inpatient_no": "A1"})
        case_b = store.create_case({"patient_name": "目标病例", "inpatient_no": "B1"})
        doc_a = _add_doc(store, case_a["id"], "分娩记录", "FM", "2026-12-20 20:00 分娩")
        doc_b = _add_doc(store, case_a["id"], "产程记录", "CC", "2026-12-20 10:00 宫口开全")
        run_id = store.create_audit_run(case_a["id"])
        rows = store.replace_findings(
            case_a["id"],
            run_id,
            [
                {"title": "直接问题", "category": "术语规范", "document_id": doc_a, "document_title": "分娩记录", "evidence": "e", "reason": "r"},
                {"title": "依赖被移动文书的跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "e2", "reason": "r", "related_docs": [{"document_id": doc_a, "title": "分娩记录", "page": 1}, {"document_id": doc_b, "title": "产程记录", "page": 1}]},
                {"title": "无关跨文书问题", "category": "跨文书矛盾", "document_id": None, "document_title": "跨文书", "evidence": "e3", "reason": "r", "related_docs": [{"document_id": doc_b, "title": "产程记录", "page": 1}]},
            ],
        )
        assert len(rows) == 3
        moved = store.move_document(doc_a, case_b["id"])
        assert moved["case_id"] == case_b["id"]
        b_findings = store.list_findings(case_b["id"])
        assert [f["title"] for f in b_findings] == ["直接问题"]
        a_findings = store.list_findings(case_a["id"])
        assert [f["title"] for f in a_findings] == ["无关跨文书问题"]
        assert [d["id"] for d in store.list_documents(case_a["id"])] == [doc_b]
        assert [d["id"] for d in store.list_documents(case_b["id"])] == [doc_a]
        with pytest.raises(ValueError):
            store.move_document(doc_a, 999999)
    finally:
        store.close()


def test_evidence_segments_support_bare_prefix_title_and_trailing_note():
    """模型实际输出的证据格式：[DC] 待产记录：…；BZ P22：…；XT P1：…（全单仅此1条）。"""
    from chartproof_v8.audit import _split_evidence_segments, _verify_evidence

    docs = [
        {"id": 5, "title": "待产记录", "doc_type": "DC", "page_count": 1},
        {"id": 6, "title": "危重单", "doc_type": "BZ", "page_count": 30},
        {"id": 9, "title": "血糖记录单", "doc_type": "XT", "page_count": 1},
    ]
    known = {"DC", "BZ", "XT", "待产记录", "危重单", "血糖记录单"}
    segments = _split_evidence_segments(
        "[DC] 待产记录：生育史: G 3 P 1 A 0 L1；BZ P22：血压(mmHg)=110/98；XT P1：空腹 5.5（全单仅此1条）",
        known_tags=known,
    )
    assert [s[0] for s in segments] == ["DC", "BZ", "XT"]
    assert segments[1][1] == 22
    assert segments[2][2].startswith("空腹")

    masked_pages = {
        (5, 1): "表头 生育史: G 3 P 1 A 0 L1 床号：待01",
        (6, 22): "21:00 体温36.5 血压(mmHg)=110/98",
        (9, 1): "2026-12-17 22:06:35 空腹 5.5",
    }
    evidence = "[DC] 待产记录：生育史: G 3 P 1 A 0 L1；BZ P22：血压(mmHg)=110/98"
    assert _verify_evidence(evidence, None, None, masked_pages, "", docs=docs) is True
    # 尾部括号说明不应导致核验失败
    assert _verify_evidence("XT P1：2026-12-17 22:06:35 空腹 5.5（全单仅此1条）", 9, 1, masked_pages, "", docs=docs) is True
    # 归属到待产记录的问题不能借用危重单里的同名片段通过核验
    assert _verify_evidence("BZ P22：血压(mmHg)=110/98", 5, 1, masked_pages, "", docs=docs) is False


def test_quota_error_is_not_retried_but_timeout_is():
    """429/配额耗尽不应再空等一轮重试；真正的网络超时仍允许重试。"""
    from chartproof_v8.llm import _is_retryable_error

    assert _is_retryable_error('接口返回 429：{"error":{"message":"resource pool tpm exhausted","type":"quota_exceeded_error"}}') is False
    assert _is_retryable_error("模型响应超时（超过 120 秒未收到新输出，已接收 0 字）") is True


def test_evidence_token_coverage_and_timeline_line_hit():
    """表格行合并书写与跨文书时间线行证据的核验兜底。"""
    from chartproof_v8.audit import _strip_punct_ws, _verify_evidence

    docs = [
        {"id": 6, "title": "危重单", "doc_type": "BZ", "page_count": 30},
        {"id": 7, "title": "生命体征记录单", "doc_type": "TZ", "page_count": 3},
    ]
    masked_pages = {
        (6, 22): "| 时间 | 病情变化及护理记录 | 血压(mmHg) |\n|---|---|---|\n| 21:00 | 患者安静 | 110/98 |",
        (6, 1): "| 日期 | 时间 | 入量（ml）-项目 |",
        (7, 3): "| 日期时间 | 生命体征 | 数值 |\n|---|---|---|\n| 12-06 21:00 | 血压 | 110/98 |",
    }
    digest = (
        "## 三、跨文书统一时间线\n"
        "[BZ P22] 时间=21:00 | 病情变化及护理记录-血压(mmHg)=110/98\n"
        "[TZ P3] 时间=12-06 21:00 | 生命体征-血压-mmHg=110/98"
    )
    evidence = "[BZ P22] 21:00 病情变化及护理记录-血压(mmHg)=110/98；[TZ P3] 12-06 21:00 生命体征-血压-mmHg=110/98"
    # 跨文书：页面原文不连续，但带 TAG 的时间线行命中
    assert _verify_evidence(evidence, None, None, masked_pages, _strip_punct_ws(digest), docs=docs, masked_digest=digest) is True
    # 归属到危重单：整句不连续，但同页各词均出现
    assert _verify_evidence("[BZ P22] 21:00 110/98", 6, 22, masked_pages, "", docs=docs) is True
    # 表格列名证据：去掉“表格列名：”后与表头一致
    assert _verify_evidence("[BZ P1] 表格列名：日期|时间|入量（ml）-项目", 6, 1, masked_pages, "", docs=docs) is True
    # 同页不存在的数值不能通过
    assert _verify_evidence("[BZ P22] 21:00 血压 200/120", 6, 22, masked_pages, "", docs=docs) is False


def test_evidence_title_then_page_marker_format():
    """DeepSeek 系模型常写“[BZ] 危重单 P22：21:00 …；同页08:00 …”，需去掉标题+页码前缀后核验。"""
    from chartproof_v8.audit import _verify_evidence

    docs = [{"id": 6, "title": "危重单", "doc_type": "BZ", "page_count": 30}]
    masked_pages = {
        (6, 20): "| 时间 | 入量 | 病情变化及护理记录 |\n|---|---|---|\n| 06:00 | 阿托西班4ml/h | 持续泵入顺利 |\n| 08:00 | 阿托西班24ml/h | 静脉泵入顺利 |",
        (6, 1): "| 日期 | 时间 | 入量（ml）-项目 | 病情变化及护理记录-体温℃ | ... | 病情变化及护理记录 |",
    }
    assert _verify_evidence("[BZ] 危重单 P20：06:00 阿托西班4ml/h持续泵入顺利；同页08:00 阿托西班24ml/h静脉泵入顺利", 6, 20, masked_pages, "", docs=docs) is True
    assert _verify_evidence("[BZ] 危重单表格列：|日期|时间|入量（ml）-项目|病情变化及护理记录-体温℃|...|病情变化及护理记录|", 6, 1, masked_pages, "", docs=docs) is True


def test_cross_document_findings_merge_only_within_same_related_docs(tmp_path):
    """涉及不同文书的跨文书问题不得因“同为跨文书 + 标题相同”而误合并。"""
    _paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "跨文书合并", "inpatient_no": "X1"})
        d1 = _add_doc(store, case["id"], "分娩记录", "FM", "|破膜时间|\n|06:30|")
        d2 = _add_doc(store, case["id"], "催产引产", "CY", "|破膜时间|\n|07:10|")
        d3 = _add_doc(store, case["id"], "出生记录", "XSE", "|出生时间|\n|08:00|")
        base = {"severity": "高", "category": "跨文书矛盾", "title": "破膜时间不一致", "document_id": None, "document_title": "跨文书", "reason": "r", "suggestion": ""}
        rel_a = [{"document_id": d1, "title": "分娩记录", "page": 1}, {"document_id": d2, "title": "催产引产", "page": 1}]
        rel_b = [{"document_id": d1, "title": "分娩记录", "page": 1}, {"document_id": d3, "title": "出生记录", "page": 1}]
        run1 = store.create_audit_run(case["id"])
        res1 = store.merge_findings(
            case["id"],
            run1,
            [{**base, "evidence": "分娩记录破膜时间 06:30，出生记录 07:10", "related_docs": rel_b}],
        )
        assert res1["added"] == 1 and len(store.list_findings(case["id"])) == 1

        # 旧逻辑下（跨文书键过宽）这条会因“标题相同 + 证据高度相似”以 0.8 分误命中 rel_b 那条；新逻辑必须新增而不是覆盖
        run2 = store.create_audit_run(case["id"])
        res2 = store.merge_findings(case["id"], run2, [{**base, "evidence": "分娩记录破膜时间 06:30，催产引产 07:10", "related_docs": rel_a}])
        assert res2["matched"] == 0 and res2["added"] == 1
        rows = store.list_findings(case["id"])
        assert len(rows) == 1  # rel_b 的 pending 旧记录按“本次未再出现”清理，保留本次 rel_a 的新记录
        assert {d["document_id"] for d in json.loads(rows[0]["related_docs_json"])} == {d1, d2}
    finally:
        store.close()
