"""针对审查清单确认并修复的逻辑性、功能界面与服务端并发问题的回归测试。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from chartproof_v8 import audit, rectification
from chartproof_v8.config import V8Paths
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.evidence import contains_quote, normalize_quote
from chartproof_v8.server import V8App
from chartproof_v8.store import V8Store
from chartproof_v8.timeline import DocPacket, build_case_digest


class _FakeReq:
    def __init__(self, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
        self._body = body or {}
        self.headers = headers or {}

    def read_json(self) -> dict[str, Any]:
        return dict(self._body)


class _FakeClient:
    def __init__(self, answer: dict[str, Any], *, mask: bool = True, shift_dates: bool = True):
        self.answer = answer
        self.settings = {"max_tokens": 4096, "mask": mask, "shift_dates": shift_dates}
        self.prompts: list[str] = []

    def complete(self, prompt: str = "", *, system: str = "", **_kwargs):
        self.prompts.append(f"{system}\n{prompt}")
        return {
            "text": json.dumps(self.answer, ensure_ascii=False),
            "provider": "fake",
            "model": "fake-model",
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            "duration_ms": 5,
            "call_id": 1,
        }


def _new_store(tmp_path: Path) -> tuple[V8Paths, V8Store]:
    paths = V8Paths(data_dir=tmp_path / "data")
    paths.ensure_dirs()
    return paths, V8Store(paths)


# ------------------------------------------------------------------ I-1: 遵守不加前缀提示词仍能核验时间线并归属来源


def test_unprefixed_timeline_evidence_verifies_and_resolves_related_docs():
    docs = [
        {"id": 10, "doc_type": "DC", "title": "待产记录", "page_count": 1},
        {"id": 20, "doc_type": "FM", "title": "分娩记录", "page_count": 2},
    ]
    masked_pages = {
        (10, 1): "|日期|时间|胎心|宫缩|\n|---|---|---|---|\n|【D0】|08:00|140|规律|\n",
        (20, 1): "分娩记录第一页",
        (20, 2): "|日期|时间|胎心|备注|\n|---|---|---|---|\n|【D0】|08:00|165|未复查|\n",
    }
    masked_digest = (
        "## 三、跨文书统一时间线\n"
        "[【D0】 08:00 | DC P1] 胎心=140 | 宫缩=规律\n"
        "[【D0】 08:00 | FM P2] 胎心=165 | 备注=未复查\n"
    )
    session = Deidentifier(enabled=False, shift_dates=False).create_session()
    answer = {
        "findings": [
            {
                "severity": "高",
                "category": "跨文书矛盾",
                "title": "08:00 胎心记录矛盾",
                "document_title": "跨文书",
                "page": 1,
                # 完全遵守 Prompt 要求：不加 [DC P1] / [FM P2] 前缀，直接引用时间线“列名=值”内容
                "evidence": "胎心=140 | 宫缩=规律；胎心=165 | 备注=未复查",
                "reason": "两份文书同一时间胎心不一致",
                "suggestion": "核实原始记录",
            },
            {
                "severity": "中",
                "category": "临床逻辑",
                "title": "单文书时间线引用",
                "document_title": "待产记录",
                "page": 1,
                "evidence": "胎心=140 | 宫缩=规律",
                "reason": "核验单文书无前缀时间线引用",
                "suggestion": "核实",
            },
            {
                "severity": "中",
                "category": "临床逻辑",
                "title": "单文书带时间戳时间线引用并纠偏页码",
                "document_title": "分娩记录",
                "page": 1,  # 故意错标第1页，实际在时间线 P2
                "evidence": "【D0】 08:00 胎心=165 | 备注=未复查",
                "reason": "核验单文书含时间戳无前缀时间线引用与页码自动纠偏",
                "suggestion": "核实",
            },
            {
                "severity": "低",
                "category": "其他",
                "title": "编造证据仍应判未匹配",
                "document_title": "待产记录",
                "page": 1,
                "evidence": "胎心=140 | 备注=未复查",  # 跨行/跨文书拼接
                "reason": "测试防幻觉",
                "suggestion": "",
            },
        ]
    }
    rows = audit._parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=docs,
        masked_digest=masked_digest,
        masked_pages=masked_pages,
        session=session,
    )
    by_title = {r["title"]: r for r in rows}
    assert by_title["08:00 胎心记录矛盾"]["evidence_verified"] is True
    rel = {(d["document_id"], d["page"]) for d in by_title["08:00 胎心记录矛盾"]["related_docs"]}
    assert rel == {(10, 1), (20, 2)}
    assert by_title["单文书时间线引用"]["evidence_verified"] is True
    assert by_title["单文书带时间戳时间线引用并纠偏页码"]["evidence_verified"] is True
    assert by_title["单文书带时间戳时间线引用并纠偏页码"]["page"] == 2
    assert by_title["编造证据仍应判未匹配"]["evidence_verified"] is False


def test_same_type_multi_doc_timeline_does_not_cross_verify():
    """同类型多份文书（HL#11 与 HL#12）时，HL#12 的时间线行不得为 HL#11 放行核验。"""
    docs = [
        {"id": 11, "doc_type": "HL", "title": "护理记录一", "page_count": 1},
        {"id": 12, "doc_type": "HL", "title": "护理记录二", "page_count": 1},
    ]
    masked_pages = {
        (11, 1): "|日期|时间|体温|\n|---|---|---|\n|【D0】|08:00|36.5|\n",
        (12, 1): "|日期|时间|体温|\n|---|---|---|\n|【D0】|09:00|38.2|\n",
    }
    masked_digest = (
        "[【D0】 08:00 | HL#11 P1] 体温=36.5\n"
        "[【D0】 09:00 | HL#12 P1] 体温=38.2\n"
    )
    assert audit._verify_evidence("体温=36.5", 11, 1, masked_pages, "", docs=docs, masked_digest=masked_digest) is True
    assert audit._verify_evidence("体温=38.2", 11, 1, masked_pages, "", docs=docs, masked_digest=masked_digest) is False
    assert audit._verify_evidence("体温=38.2", 12, 1, masked_pages, "", docs=docs, masked_digest=masked_digest) is True


# ------------------------------------------------------------------ I-2: mask=False 时不得向模型宣称日期已平移


def test_mask_off_disables_date_shifted_prompt_premise(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "张三", "inpatient_no": "1008899", "admission_date": "2026-12-20"})
        store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="dc.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "姓名：张三 病案号：1008899\n2026-12-20 08:00 胎心140", "blocks": []}],
        )
        fake = _FakeClient({"findings": []}, mask=False, shift_dates=True)
        audit.run_audit(paths, store, fake, case["id"])
        prompt = fake.prompts[0]
        assert "2026-12-20" in prompt
        assert "日期已脱敏平移为【D0】【D1】" not in prompt
        assert "未开启脱敏" in prompt
    finally:
        store.close()


# ------------------------------------------------------------------ I-3: 同日不同格式日期占位符等价核验 + staff_names 脱敏


def test_date_variant_placeholders_verify_equal_and_restore_exact():
    session = Deidentifier(enabled=True, shift_dates=True).create_session(admission_date="2026-12-20")
    timeline_masked = session.mask("[2026-12-20 08:00 | DC P1] 胎心=140")
    page_masked = session.mask("|2026.12.20|08:00|140|")
    assert "【D0】" in timeline_masked
    assert "【D0_2】" in page_masked
    # 核验阶段 【D0】 与 【D0_2】 应视为同一天，规范化后直接等价命中
    assert contains_quote(normalize_quote(page_masked), normalize_quote("【D0】 08:00 140")) is True
    assert normalize_quote("【D0】08:00") == normalize_quote("【D0_2】08:00")
    # 端到端 _verify_evidence：模型引用时间线的【D0】搭配页面数据行【D0_2】，核验必须通过
    docs = [{"id": 1, "doc_type": "DC", "title": "待产记录", "page_count": 1}]
    assert audit._verify_evidence(
        "【D0】 08:00 140",
        1,
        1,
        {(1, 1): page_masked},
        "",
        docs=docs,
        masked_digest=timeline_masked,
    ) is True
    # 还原仍然保留各自原始日期格式
    assert session.restore("【D0】") == "2026-12-20"
    assert session.restore("【D0_2】") == "2026.12.20"
    # 还原后不同分隔符的同一日历日期（2026-12-20 vs 2026.12.20 vs 2026/12/20 vs 2026年12月20日）也应等价匹配
    assert normalize_quote("2026-12-20 08:00 36.5") == normalize_quote("2026.12.20 08:00 36.5")
    assert normalize_quote("2026/12/20 08:00") == normalize_quote("2026年12月20日 08:00")
    assert normalize_quote("36.5") != normalize_quote("365")


@pytest.mark.parametrize("single_doc", [False, True], ids=["full", "single"])
def test_staff_names_masked_in_audit_and_feedback_draft(tmp_path, single_doc):
    paths, store = _new_store(tmp_path)
    try:
        store.create_nurse("宋铜铜")
        case = store.create_case({"patient_name": "测试孕产妇", "inpatient_no": "1008811", "admission_date": "2026-12-20"})
        did = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="dc.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "2026-12-20 08:00 胎心140 签名：宋铜铜", "blocks": []}],
        )
        fake_audit = _FakeClient(
            {
                "findings": [
                    {
                        "severity": "低",
                        "category": "其他",
                        "title": "记录人【医护姓名1】核实",
                        "document_title": "待产记录",
                        "page": 1,
                        "evidence": "【D0】 08:00 胎心140 签名：【医护姓名1】",
                        "reason": "由【医护姓名1】签名",
                        "suggestion": "核实",
                    }
                ]
            },
            mask=True,
            shift_dates=True,
        )
        res = audit.run_audit(paths, store, fake_audit, case["id"], document_id=did if single_doc else None)
        assert "宋铜铜" not in fake_audit.prompts[0]
        assert "【医护姓名1】" in fake_audit.prompts[0]
        stored = res["findings"][0]
        assert "宋铜铜" in stored["evidence"]
        assert stored["evidence_verified"] == 1

        fb = store.create_feedback({"case_id": case["id"], "finding_id": stored["id"], "content": "宋铜铜已签字，不应误报"})
        fake_fb = _FakeClient({"target": "skill", "title": "口径", "content": "说明", "doc_types": ["DC"]}, mask=True)
        audit.generate_feedback_draft(paths, store, fake_fb, fb["id"])
        assert "宋铜铜" not in fake_fb.prompts[0]
        assert "【医护姓名1】已签字" in fake_fb.prompts[0]
    finally:
        store.close()


def test_patient_guard_skips_only_complete_staff_tokens():
    # 历史反馈中的占位符不一定还在当前名册对应的映射里。
    session = Deidentifier().create_session(identities=[{"inpatient_no": "SIM12345"}])
    masked = "签名：【医护姓名1】 复核人姓名：【医护姓名12】已签字"
    session.check_patient_text(masked)
    for unsafe in ("姓名1", "【姓名：模拟患者】", "【医护姓名12A】", "【病案号A1234】", "【SIM 12345】"):
        with pytest.raises(ValueError, match="停止发送"):
            session.check_patient_text(f"{masked} {unsafe}")


# ------------------------------------------------------------------ I-4: 全量原文零丢页 + 时间线/切片有界


def test_audit_keeps_all_pages_while_bounding_redundant_timeline(tmp_path):
    paths, store = _new_store(tmp_path)
    try:
        case = store.create_case({"patient_name": "长病例患者", "inpatient_no": "1008822", "admission_date": "2026-12-01"})
        pages = []
        for p in range(1, 26):
            rows = [f"|2026-12-{p:02d}|{h:02d}:00|胎心140|破膜监测第{p}页末条|" for h in range(1, 13)]
            pages.append({"page_index": p, "text": "|日期|时间|胎心|备注|\n|---|---|---|---|\n" + "\n".join(rows), "blocks": []})
        store.add_document(
            case["id"],
            title="危重护理记录单",
            doc_type="BZ",
            original_name="bz.pdf",
            stored_path="originals/bz.pdf",
            page_count=len(pages),
            parse_note="",
            pages=pages,
        )
        fake = _FakeClient({"findings": []}, mask=False, shift_dates=False)
        audit.run_audit(paths, store, fake, case["id"])
        prompt = fake.prompts[0]
        # 绝不静默丢页：第 25 页原文必须完整在 Prompt 中
        assert "破膜监测第25页末条" in prompt
        # 统一时间线与关键事件切片应受上限约束（不再把 300 条记录重复发 3 遍）
        tl_lines = [ln for ln in prompt.splitlines() if ln.startswith("[2026-12-") and "| BZ P" in ln]
        snip_lines = [ln for ln in prompt.splitlines() if ln.startswith("[BZ P")]
        assert 0 < len(tl_lines) <= 180
        assert 0 < len(snip_lines) <= 40
    finally:
        store.close()


# ------------------------------------------------------------------ I-5: 双胎胎心误判为血压时即使不提“胎心”也能拦截


def test_multifetal_fhr_mistaken_as_bp_without_mentioning_fhr():
    table = (
        "|日期|时间|胎心（次/分）|血压|宫缩|\n|---|---|---|---|---|\n"
        "|2026-12-24|16:00|142/153|120/76|不规律|\n"
        "|2026-12-24|16:30|138/150|110/98|不规律|\n"
    )
    ctx = build_case_digest([DocPacket("DC", "待产记录", [(1, table)], doc_id=1)]).multi_fetal
    # 模型彻底把胎心当成血压，标题/原因里完全不提“胎心”
    fp_no_fhr_word = {
        "title": "舒张压高于收缩压",
        "reason": "16:00 记录 142/153，舒张压高于收缩压，脉压为负，属明显血压记录错误。",
        "evidence": "|2026-12-24|16:00|142/153|120/76|不规律|",
        "suggestion": "核实血压数值",
    }
    assert audit._is_multi_fetal_false_positive(fp_no_fhr_word, ctx) is True
    # 真正的窄脉压血压 110/98 不得被误拦截（即使证据采用含“胎心=138/150”的时间线格式）
    real_bp = {
        "title": "血压脉压差过窄",
        "reason": "16:30 血压 110/98，脉压仅 12mmHg",
        "evidence": "|2026-12-24|16:30|138/150|110/98|不规律|",
        "suggestion": "核实血压",
    }
    assert audit._is_multi_fetal_false_positive(real_bp, ctx) is False
    real_bp_timeline = {
        "title": "血压脉压差过窄",
        "reason": "16:30 血压 110/98，脉压仅 12mmHg",
        "evidence": "胎心=138/150 | 血压=110/98 | 宫缩=不规律",
        "suggestion": "核实血压",
    }
    assert audit._is_multi_fetal_false_positive(real_bp_timeline, ctx) is False


# ------------------------------------------------------------------ I-6: timeline 表头提取兼容无冒号与管道表格


def test_timeline_header_extraction_supports_colonless_and_pipe_tables():
    doc1 = DocPacket(
        "XSE",
        "出生记录1",
        [(1, "| 姓名 | 余越越之子 | 性别 | 男 | 病案号 | 1009857_1 |\n| 床号 | 产01 | 诊断 | 双胎妊娠 |")],
        doc_id=1,
    )
    doc2 = DocPacket(
        "XSE",
        "出生记录2",
        [(1, "姓名 余越越之子  病案号 1009857_2  床号 产01  诊断 双胎妊娠")],
        doc_id=2,
    )
    digest = build_case_digest([doc1, doc2])
    assert "表头字段未自动提取" not in digest.header_summary
    assert "病案号=1009857_1" in digest.header_summary
    assert "病案号=1009857_2" in digest.header_summary
    assert "床号=产01" in digest.header_summary
    assert digest.multi_fetal["detected"] is True
    assert digest.multi_fetal["birth_record_numbers"] == ["1009857_1", "1009857_2"]

    # 纯表头行不得把下一列名当成患者值，空白标签不得跨行吞入下一行内容，姓名不得吞入年龄
    table_only = DocPacket("HL", "护理记录", [(1, "| 姓名 | 性别 | 年龄 | 病案号 | 床号 |\n|---|---|---|---|---|")], doc_id=3)
    d3 = build_case_digest([table_only])
    assert "姓名=性别" not in d3.header_summary
    assert "病案号=床号" not in d3.header_summary

    blank_newline = DocPacket(
        "HL",
        "空白表头",
        [(1, "姓名：___  床号：\n2026-12-20 产后第1天情况良好\n姓名 张三 32岁 住院号 1009857")],
        doc_id=4,
    )
    d4 = build_case_digest([blank_newline])
    assert "姓名=___" not in d4.header_summary
    assert "床号=2026" not in d4.header_summary

    age_after_name = DocPacket("HL", "无标签年龄", [(1, "姓名 张三 32岁 住院号 1009857")], doc_id=5)
    d5 = build_case_digest([age_after_name])
    assert "姓名=张三" in d5.header_summary
    assert "张三32岁" not in d5.header_summary


# ------------------------------------------------------------------ I-7: 已忽略误报在引文包含同行邻列时仍能正确抑制


def test_dismissed_finding_requires_identical_text_not_a_broader_excerpt():
    """新契约：引文包含同行邻列、原因改写等“相似”情形不再由代码猜测为同一问题（需模型显式认领，见 test_finding_identity）。"""
    old = {
        "document_id": 1,
        "page_index": 1,
        "category": "临床逻辑",
        "title": "胎心异常未复查",
        "evidence": "08:00 胎心100",
        "reason": "未复查",
        "status": "dismissed",
    }
    broader = {
        "document_id": 1,
        "page_index": 1,
        "category": "临床逻辑",
        "title": "胎心异常未复查",
        "evidence": "|2026-12-20|08:00 胎心100|血压120/80|",
        "reason": "同条记录未见复查",
    }
    assert V8Store._findings_identical(old, {**old})
    assert not V8Store._findings_identical(old, broader)
    # 模型显式认领时，较宽引文仍可关联；但不同数值/不同事件时间会被客观冲突否决
    assert not V8Store._claim_conflicts(old, broader)
    assert V8Store._claim_conflicts(old, {**broader, "evidence": "|2026-12-20|08:00 胎心160|血压120/80|"})
    assert V8Store._claim_conflicts(old, {**broader, "evidence": "|2026-12-20|09:00 胎心100|血压120/80|"})


# ------------------------------------------------------------------ I-9B: RAG 零命中不再盲目塞入前 12 条


def test_retrieve_kb_returns_empty_on_zero_hit(tmp_path):
    _paths, store = _new_store(tmp_path)
    try:
        hits = audit.retrieve_kb(store, "zzzz_no_such_clinical_term_xyz", ["*"], [], top_k=12)
        assert hits == []
    finally:
        store.close()


# ------------------------------------------------------------------ I-10A: 整改签名支持日期时间连写与纯日期评估单


def test_extract_record_signers_handles_glued_datetime_and_date_only_forms():
    row_signers = [
        {"name": "张甲", "score": 0.95, "bbox": [520.0, 120.0, 560.0, 134.0]},
        {"name": "李乙", "score": 0.92, "bbox": [520.0, 220.0, 560.0, 234.0]},
    ]
    glued_words = [
        (30.0, 118.0, 110.0, 132.0, "2026-12-2008:00"),
        (30.0, 218.0, 110.0, 232.0, "2026-12-2009:00"),
    ]
    recs = rectification._extract_record_signers(glued_words, row_signers, header_bottom=80.0, page_width=595.0, page_height=842.0)
    assert [r["name"] for r in recs] == ["张甲", "李乙"]
    assert recs[0]["bbox"][1] < 120.0 and recs[0]["bbox"][3] > 200.0

    date_only_words = [
        (30.0, 118.0, 95.0, 132.0, "2026-12-20"),
        (30.0, 150.0, 60.0, 164.0, "36.5"),   # 体温小数不得被误当短日期切分记录
        (30.0, 175.0, 65.0, 189.0, "98/60"),  # 非法月/日不得被误当短日期
        (30.0, 218.0, 95.0, 232.0, "2026-12-21"),
    ]
    date_recs = rectification._extract_record_signers(date_only_words, row_signers, header_bottom=80.0, page_width=595.0, page_height=842.0)
    assert [r["name"] for r in date_recs] == ["张甲", "李乙"]
    # 36.5 和 98/60 被忽略，所以第一条记录应一直覆盖到 2026-12-21 之前
    assert date_recs[0]["bbox"][3] > 200.0


# ------------------------------------------------------------------ I-10B + III-4 + III-5: 服务端并发锁、启停筛选、图片缓存头


def test_long_draft_and_rectification_do_not_block_writes_and_filters_cache(tmp_path, monkeypatch):
    paths = V8Paths(data_dir=tmp_path / "srv")
    paths.ensure_dirs()
    app = V8App(paths)
    try:
        # III-4: /api/kb 和 /api/skills 支持 enabled 筛选
        code, raw, _, _ = app.handle("GET", "/api/kb", {"enabled": "true"}, _FakeReq())
        assert code == 200
        kb_on = json.loads(raw)["knowledge"]
        assert kb_on and all(e["enabled"] for e in kb_on)

        code, raw, _, _ = app.handle("GET", "/api/kb", {"enabled": "false"}, _FakeReq())
        assert code == 200
        kb_off = json.loads(raw)["knowledge"]
        assert kb_off and all(not e["enabled"] for e in kb_off)

        code, raw, _, _ = app.handle("GET", "/api/skills", {"enabled": "true"}, _FakeReq())
        assert code == 200
        assert all(s["enabled"] for s in json.loads(raw)["skills"])

        # III-5: 图片接口返回 private, max-age=3600 与 ETag
        case = app.store.create_case({"patient_name": "缓存样例"})
        doc_id = app.store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="dc.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "test", "blocks": []}],
        )
        fake_img = paths.pages_dir / f"doc_{doc_id}_p001_d170_v5.jpg"
        fake_img.parent.mkdir(parents=True, exist_ok=True)
        fake_img.write_bytes(b"\xff\xd8\xff\xd9")
        code, _img_bytes, ctype, headers = app.handle("GET", f"/api/documents/{doc_id}/pages/1/image", {}, _FakeReq())
        assert code == 200 and ctype == "image/jpeg"
        assert "max-age=" in headers.get("Cache-Control", "")
        etag = headers.get("ETag")
        assert etag
        code304, body304, _, headers304 = app.handle(
            "GET", f"/api/documents/{doc_id}/pages/1/image", {}, _FakeReq(headers={"If-None-Match": etag})
        )
        assert code304 == 304 and body304 == b""
        assert headers304.get("ETag") == etag

        # I-10B: feedback draft 执行期间不阻塞 POST /api/cases 写请求
        fb = app.store.create_feedback({"case_id": case["id"], "content": "测试并发"})
        entered = threading.Event()
        release = threading.Event()

        def slow_draft(*_args, **_kwargs):
            entered.set()
            release.wait(timeout=3.0)
            return {"target": "skill", "title": "t", "content": "c", "doc_types": ["DC"]}

        monkeypatch.setattr("chartproof_v8.server.generate_feedback_draft", slow_draft)
        draft_res: list[int] = []
        t = threading.Thread(
            target=lambda: draft_res.append(app.handle("POST", f"/api/feedback/{fb['id']}/draft", {}, _FakeReq())[0])
        )
        t.start()
        assert entered.wait(timeout=2.0)
        t0 = time.monotonic()
        create_code, _, _, _ = app.handle("POST", "/api/cases", {}, _FakeReq({"patient_name": "并发新建病例"}))
        elapsed = time.monotonic() - t0
        release.set()
        t.join(timeout=3.0)
        assert create_code == 200
        assert elapsed < 1.0  # 未被 slow_draft 阻塞
        assert draft_res == [200]
    finally:
        app.close()
