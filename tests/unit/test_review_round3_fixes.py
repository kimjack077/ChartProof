"""针对 2026-12-26 复审报告（fe4375e）问题的回归测试。

覆盖：快速切换病例防串页、审核期间文书变化拦截、混合患者 PDF、连写双签名、
跨页关联位置、移入未审病例的高风险统计、证据匹配、标题分类、同名文书消歧、
未分类文书回绑、日期占位符引文、时间线日期/无效时间、指标来源、多窗口任务取消、
反馈停用知识提示、导入进度、文书改名后的整改预览/PDF 以及遗留清理项。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pymupdf
import pytest

from chartproof_v8 import rectification, timeline
from chartproof_v8.audit import (
    _extract_identity,
    _formal_doc_type_from_pages,
    _normalize_severity,
    _parse_findings,
    apply_feedback_draft,
    auto_import_pdf,
    auto_import_pdf_batch,
    run_audit,
)
from chartproof_v8.config import V8Paths
from chartproof_v8.deidentify import Deidentifier
from chartproof_v8.server import V8App, create_server
from chartproof_v8.store import AuditInputChangedError, V8Store
from chartproof_v8.timeline import DocPacket, build_case_digest

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "src" / "chartproof_v8" / "static" / "app.js"


def _store(tmp_path: Path) -> tuple[V8Paths, V8Store]:
    paths = V8Paths(data_dir=tmp_path / "data")
    paths.ensure_dirs()
    return paths, V8Store(paths)


def _add_doc(
    store: V8Store,
    case_id: int,
    *,
    title: str = "护理记录",
    doc_type: str | None = "HL",
    pages: list[dict] | None = None,
    text: str = "08:00 胎心140",
    stored_path: str = "originals/test.pdf",
) -> int:
    page_rows = pages or [
        {"page_index": 1, "text": text, "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}
    ]
    return store.add_document(
        case_id,
        title=title,
        doc_type=doc_type,
        original_name=f"{title}.pdf",
        stored_path=stored_path,
        page_count=len(page_rows),
        parse_note="",
        pages=page_rows,
    )


class BlockingLlm:
    settings = {"max_tokens": 4096, "mask": True, "shift_dates": True}

    def __init__(self, answer: dict, started: threading.Event | None = None, release: threading.Event | None = None):
        self.answer = answer
        self.started = started
        self.release = release

    def complete(self, _prompt: str, **_kwargs):
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            if not self.release.wait(10):
                raise AssertionError("测试未释放模拟模型调用")
        return {
            "text": json.dumps(self.answer, ensure_ascii=False),
            "model": "fake",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "call_id": 1,
        }


class FakeLlm:
    settings = {"max_tokens": 4096, "mask": True, "shift_dates": True}

    def __init__(self, answer: dict):
        self.answer = answer

    def complete(self, _prompt: str, **_kwargs):
        return {
            "text": json.dumps(self.answer, ensure_ascii=False),
            "model": "fake",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "call_id": 1,
        }


def _parse(evidence: str, page: str, *, title: str = "记录问题", reason: str = "原因", docs: list[dict] | None = None,
           masked_pages: dict | None = None, session=None, doc_title: str = "护理记录", page_no: int = 1):
    docs = docs or [{"id": 1, "doc_type": "HL", "title": "护理记录", "page_count": 1}]
    session = session or Deidentifier(enabled=False).create_session(identities=[{"patient_name": "测试"}])
    answer = {
        "findings": [
            {
                "severity": "高",
                "category": "记录规范",
                "title": title,
                "document_title": doc_title,
                "page": page_no,
                "evidence": evidence,
                "reason": reason,
                "suggestion": "",
            }
        ]
    }
    return _parse_findings(
        json.dumps(answer, ensure_ascii=False),
        docs=docs,
        masked_pages=masked_pages if masked_pages is not None else {(docs[0]["id"], 1): page},
        masked_digest=page,
        session=session,
    )


# ------------------------------------------------------------------ 连写双签名（P0-04 + 小瑕疵 1）


def test_combined_signature_requires_roster_confirmation_and_blocks_export(tmp_path, monkeypatch):
    paths, store = _store(tmp_path)
    try:
        store.create_nurse("王小明")
        store.create_nurse("李芳")
        store.create_nurse("王小")  # 与“王小明”前两字相同的另一名护士
        nurses = store.list_nurses()

        for raw, expected in [
            ("王小明李芳", {"王小明", "李芳"}),
            ("陈怡君张静", None),
        ]:
            if raw == "陈怡君张静":
                store.create_nurse("陈怡君")
                store.create_nurse("张静")
                store.create_nurse("陈怡")
                expected = {"陈怡君", "张静"}
                roster = store.list_nurses()
            else:
                roster = nurses
            result = rectification.match_signer_to_roster(raw, roster)
            assert result["status"] == rectification.MATCH_AMBIGUOUS
            assert result["nurse_id"] is None
            assert {c["name"] for c in result["candidates"]} == expected
            assert result["signer"] == raw
            assert "连写双签名" in result["match_note"]
        # 名单只命中其中一边时不硬拆，也不能精确匹配到“王小”
        assert rectification.match_signer_to_roster("王小明李芳", [{"id": 9, "name": "王小", "aliases": []}])["status"] == rectification.MATCH_UNMATCHED

        # 底部 OCR 返回 5 字连写姓名时，预览应成为待确认分组并阻止直接导出
        case = store.create_case({"patient_name": "双签患者", "inpatient_no": "S001"})
        doc_id = _add_doc(store, case["id"], title="产程记录", doc_type="CC", text="08:00 胎心140")
        rows = store.replace_findings(
            case["id"],
            store.create_audit_run(case["id"]),
            [{"title": "胎心问题", "category": "临床逻辑", "severity": "高", "document_id": doc_id, "document_title": "产程记录", "page": 1, "evidence": "08:00 胎心140"}],
        )
        store.update_finding_status(rows[0]["id"], "accepted")

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            return {
                "row_signers": [],
                "bottom_signers": [
                    {"name": "王小明李芳", "score": 0.95, "bbox": [100.0, 700.0, 180.0, 714.0], "role": "记录者签名", "source": "bottom", "combined": True}
                ],
                "page_width": 600.0,
                "page_height": 800.0,
            }

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        preview = rectification.build_rectification_preview(paths, store, [case["id"]])
        group = preview["groups"][0]
        assert group["roster_status"] == "ambiguous" and group["roster_id"] is None
        assert {c["name"] for c in group["candidates"]} == {"王小明", "李芳"}
        with pytest.raises(ValueError):
            rectification.export_rectification(
                paths,
                store,
                "pdf",
                [{"name": group["signer"], "roster_id": group["roster_id"], "finding_ids": [f["id"] for f in group["findings"]], "stamps": {str(f["id"]): f["stamp"] for f in group["findings"]}}],
            )
    finally:
        store.close()


# ------------------------------------------------------------------ 指标来源（P1-14 + 小瑕疵 2）


def test_fetal_and_bp_metrics_require_field_specific_context():
    digest_pulse = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, "脉搏 170~180 次/分")], doc_id=1)], admission_date="2026-12-20")
    digest_heart = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, "心率 170～180 bpm")], doc_id=1)], admission_date="2026-12-20")
    digest_fetal = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, "胎心 170~180 次/分")], doc_id=1)], admission_date="2026-12-20")
    assert "胎心异常" not in digest_pulse.detected_events
    assert "胎心异常" not in digest_heart.detected_events
    assert "胎心异常" in digest_fetal.detected_events

    for text in ["血压 120/80\n配比 110/98", "血压 120/80 配比 110/98", "血压120/80mmHg，配比110/98"]:
        d = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, text)], doc_id=1)], admission_date="2026-12-20")
        assert "narrow_pulse_pressure_bp" not in d.metrics, text
    true_bp = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, "血压 110/98")], doc_id=1)], admission_date="2026-12-20")
    assert true_bp.metrics["narrow_pulse_pressure_bp"] == ["HL P1: 110/98 (脉压=12)"]


# ------------------------------------------------------------------ 标题同义归一（小瑕疵 3）


def test_rewording_synonyms_preserve_accepted_dismissed_and_pending_status(tmp_path):
    _paths, store = _store(tmp_path)
    try:
        case = store.create_case({"patient_name": "同义标题患者"})
        doc_id = _add_doc(store, case["id"], text="08:00 胎心140")
        run_id = store.create_audit_run(case["id"])
        rows = store.replace_findings(
            case["id"],
            run_id,
            [
                {"title": "未签名", "category": "记录规范", "severity": "中", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "记录本页末空白", "reason": "未签名"},
                {"title": "无记录", "category": "记录规范", "severity": "中", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "护理评估栏为空", "reason": "无记录"},
                {"title": "签名缺失", "category": "记录规范", "severity": "低", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "另一处记录末尾未见护士签字", "reason": "签名缺失"},
            ],
        )
        store.update_finding_status(rows[0]["id"], "accepted")
        store.update_finding_status(rows[1]["id"], "dismissed")

        def incoming(title, evidence, reason, **extra):
            return {
                "title": title,
                "category": "记录规范",
                "severity": "中",
                "document_id": doc_id,
                "document_title": "护理记录",
                "page": 1,
                "evidence": evidence,
                "reason": reason,
                **extra,
            }

        # 新契约：只有逐项完全相同（仅无损格式差异）才自动继承/抑制；
        # 改写标题（未签名→缺少签名）即使模型填了 matched_finding_id 也仅挂候选关联，绝不自动覆盖或抑制。
        merged = store.merge_findings(
            case["id"],
            run_id,
            [
                incoming("缺少签名", "记录本页末空白", "未签名", matched_finding_id=rows[0]["id"]),
                incoming("无记录", "护理评估栏为空", "无记录"),
                incoming("缺少签名", "另一处记录末尾未见护士签字", "签名缺失"),
            ],
        )
        assert merged["added"] == 2 and merged["suppressed"] == 1 and merged["matched"] == 0
        by_id = {row["id"]: row for row in store.list_findings(case["id"])}
        assert by_id[rows[0]["id"]]["status"] == "accepted"
        assert by_id[rows[0]["id"]]["title"] == "未签名"
        assert by_id[rows[1]["id"]]["status"] == "dismissed"
        # 原 pending 标题“签名缺失”被对账清理；新结果保留为 pending，其中第 1 条附带候选关联编号
        assert rows[2]["id"] not in by_id
        new_pending = [row for row in by_id.values() if row["status"] == "pending"]
        assert len(new_pending) == 2
        linked = next(row for row in new_pending if row["evidence"] == "记录本页末空白")
        assert linked["candidate_finding_id"] == rows[0]["id"]
        # 不同对象词对应的标题永远不相同（缺少签名 vs 缺少记录）
        assert not store._findings_identical(incoming("缺少签名", "相同证据", "r"), incoming("缺少记录", "相同证据", "r"))
    finally:
        store.close()


# ------------------------------------------------------------------ 审核中输入变化（P0-02）


@pytest.mark.parametrize("action", ["move_sole", "delete", "move_in"])
def test_audit_does_not_write_or_purge_when_documents_change_mid_audit(tmp_path, action):
    paths = V8Paths(data_dir=tmp_path / action)
    paths.ensure_dirs()
    store = V8Store(paths)
    try:
        started, release = threading.Event(), threading.Event()
        errors: list[BaseException] = []

        def audit_worker(case_id: int, answer: dict):
            llm = BlockingLlm(answer, started=started, release=release)

            def run():
                try:
                    run_audit(paths, store, llm, case_id)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            thread = threading.Thread(target=run)
            thread.start()
            assert started.wait(10)

        if action == "move_sole":
            case_a = store.create_case({"patient_name": "原病例甲"})
            case_b = store.create_case({"patient_name": "目标病例乙"})
            doc_a = _add_doc(store, case_a["id"], text="08:00 胎心140")
            answer = {
                "findings": [
                    {"severity": "高", "category": "记录规范", "title": "胎心记录问题", "document_title": "护理记录", "page": 1, "evidence": "08:00 胎心140", "reason": "原因"}
                ]
            }
            audit_worker(case_a["id"], answer)
            store.move_document(doc_a, case_b["id"])
            release.set()
            time.sleep(0.2)
            assert errors and isinstance(errors[0], AuditInputChangedError)
            assert "重新审核" in str(errors[0])
            assert store.list_findings(case_a["id"]) == []
            assert store.list_findings(case_b["id"]) == []
        elif action == "delete":
            case_a = store.create_case({"patient_name": "删除审核文书病例"})
            doc_a = _add_doc(store, case_a["id"], text="08:00 胎心140")
            answer = {
                "findings": [
                    {"severity": "高", "category": "记录规范", "title": "胎心记录问题", "document_title": "护理记录", "page": 1, "evidence": "08:00 胎心140", "reason": "原因"}
                ]
            }
            audit_worker(case_a["id"], answer)
            store.delete_document(doc_a)
            release.set()
            time.sleep(0.2)
            assert errors and isinstance(errors[0], AuditInputChangedError)
            assert store.list_findings(case_a["id"]) == []
        else:
            case_a = store.create_case({"patient_name": "正在审核病例甲"})
            case_b = store.create_case({"patient_name": "移出病例乙"})
            _add_doc(store, case_a["id"], text="08:00 血压150/90")
            doc_b = _add_doc(store, case_b["id"], text="08:00 胎心140")
            run_b = store.create_audit_run(case_b["id"])
            created = store.replace_findings(
                case_b["id"],
                run_b,
                [{"title": "移入的高风险", "category": "临床逻辑", "severity": "高", "document_id": doc_b, "document_title": "护理记录", "page": 1, "evidence": "08:00 胎心140"}],
            )
            audit_worker(case_a["id"], {"findings": []})
            store.move_document(doc_b, case_a["id"])
            release.set()
            time.sleep(0.2)
            assert errors and isinstance(errors[0], AuditInputChangedError)
            case_a_rows = store.list_findings(case_a["id"])
            assert len(case_a_rows) == 1 and case_a_rows[0]["id"] == created[0]["id"]
            assert case_a_rows[0]["severity"] == "高" and case_a_rows[0]["status"] == "pending"
            assert store.list_findings(case_b["id"]) == []
    finally:
        release.set()
        store.close()


# ------------------------------------------------------------------ 混合患者 PDF（P0-03）


def test_same_pdf_different_main_inpatient_numbers_is_rejected():
    with pytest.raises(ValueError, match="不同病案主号"):
        _extract_identity(
            [
                {"text": "姓名：模拟甲 住院号：T6001"},
                {"text": "姓名：模拟乙 住院号：T6002"},
            ]
        )
    with pytest.raises(ValueError, match="不同患者姓名"):
        _extract_identity([{"text": "姓名：模拟甲"}, {"text": "姓名：模拟乙"}])
    # 同一主号的母婴分支（_1/_2）不应被当作混合患者拦截
    info = _extract_identity([{"text": "姓名：刘芳 住院号：T1001_1"}, {"text": "姓名：刘芳之女 住院号：T1001_2"}])
    assert info["patient_name"] == "刘芳" and info["inpatient_no"] == "T1001_1"


# ------------------------------------------------------------------ 跨页关联位置与签名（P0-05）


def _row_signers_for(rows: list[tuple[str, float]], page_width: float = 600.0, page_height: float = 800.0) -> dict:
    return {
        "row_signers": [
            {"name": name, "score": 0.93, "bbox": [430.0, y - 6.0, 490.0, y + 6.0], "role": "row", "source": "row"}
            for name, y in rows
        ],
        "bottom_signers": [],
        "page_width": page_width,
        "page_height": page_height,
    }


def test_cross_doc_related_pages_preserved_and_signer_conflict_goes_pending(tmp_path, monkeypatch):
    _paths, store = _store(tmp_path)
    try:
        case = store.create_case({"patient_name": "跨页患者", "inpatient_no": "C001"})
        hl_id = store.add_document(
            case["id"], title="护理记录", doc_type="HL", original_name="护理记录.pdf", stored_path="originals/hl.pdf", page_count=2, parse_note="",
            pages=[
                {"page_index": 1, "text": "08:00 体温36.5 脉搏80", "blocks": [{"text": "08:00 体温36.5 脉搏80", "bbox": [0.10, 0.12, 0.30, 0.14]}], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
                {"page_index": 2, "text": "09:00 血压120/80", "blocks": [{"text": "09:00 血压120/80", "bbox": [0.10, 0.12, 0.30, 0.14]}], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""},
            ],
        )
        dc_id = store.add_document(
            case["id"], title="待产记录", doc_type="DC", original_name="待产记录.pdf", stored_path="originals/dc.pdf", page_count=1, parse_note="",
            pages=[{"page_index": 1, "text": "10:00 胎心140", "blocks": [{"text": "10:00 胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]}], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        docs = [store.get_document(hl_id), store.get_document(dc_id)]
        session = Deidentifier(enabled=False).create_session(identities=[{"patient_name": "跨页患者"}])
        masked = {(hl_id, 1): "08:00 体温36.5 脉搏80", (hl_id, 2): "09:00 血压120/80", (dc_id, 1): "10:00 胎心140"}
        for evidence in [
            "[HL P1] 08:00 体温36.5 脉搏80；[HL P2] 09:00 血压120/80；[DC P1] 10:00 胎心140",
            "08:00 体温36.5 脉搏80；09:00 血压120/80；10:00 胎心140",
        ]:
            answer = {
                "findings": [
                    {
                        "severity": "高",
                        "category": "跨文书矛盾",
                        "title": "跨页矛盾",
                        "document_title": "跨文书",
                        "evidence": evidence,
                        "reason": "三处记录矛盾",
                    }
                ]
            }
            rows = _parse_findings(json.dumps(answer, ensure_ascii=False), docs=docs, masked_pages=masked, masked_digest="08:00 体温36.5 脉搏80\n09:00 血压120/80\n10:00 胎心140", session=session)
            row = rows[0]
            assert row["evidence_verified"] is True
            assert row["related_docs"] == [
                {"document_id": hl_id, "title": "护理记录", "page": 1},
                {"document_id": hl_id, "title": "护理记录", "page": 2},
                {"document_id": dc_id, "title": "待产记录", "page": 1},
            ], evidence

        created = store.replace_findings(
            case["id"],
            store.create_audit_run(case["id"]),
            [
                {
                    "title": "跨页矛盾",
                    "category": "跨文书矛盾",
                    "severity": "高",
                    "document_id": None,
                    "document_title": "跨文书",
                    "evidence": "[HL P1] 08:00 体温36.5 脉搏80；[HL P2] 09:00 血压120/80；[DC P1] 10:00 胎心140",
                    "related_docs": [
                        {"document_id": hl_id, "title": "护理记录", "page": 1},
                        {"document_id": hl_id, "title": "护理记录", "page": 2},
                        {"document_id": dc_id, "title": "待产记录", "page": 1},
                    ],
                }
            ],
        )
        dto = rectification._finding_dto(store, created[0])
        assert dto["location"] == "护理记录 第 1 页；护理记录 第 2 页；待产记录 第 1 页"

        signer_map = {
            (hl_id, 1): "张甲",
            (hl_id, 2): "李乙",
            (dc_id, 1): "张甲",
        }

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            return _row_signers_for([(signer_map[(int(document_id), int(page_index))], 104.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        conflict = rectification.resolve_finding_signer(_paths, store, created[0])
        assert conflict["name"] == rectification.PENDING_SIGNER
        assert conflict["source"] == rectification.SOURCE_UNLOCATED

        signer_map[(hl_id, 2)] = "张甲"

        def same_signer(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            return _row_signers_for([("张甲", 104.0)])

        monkeypatch.setattr(rectification, "get_page_signers", same_signer)
        resolved = rectification.resolve_finding_signer(_paths, store, created[0])
        assert resolved["name"] == "张甲" and resolved["source"] == "cross_doc_row"
    finally:
        store.close()


# ------------------------------------------------------------------ 高风险统计（P0-06）


def test_moved_high_pending_to_never_audited_case_reported_in_stats(tmp_path):
    _paths, store = _store(tmp_path)
    try:
        case_a = store.create_case({"patient_name": "原已审病例"})
        doc_id = _add_doc(store, case_a["id"], text="08:00 胎心140")
        run_id = store.create_audit_run(case_a["id"])
        store.finish_audit_run(run_id, status="ok", pages_total=1, pages_included=1)
        store.replace_findings(
            case_a["id"],
            run_id,
            [{"title": "高风险问题", "category": "临床逻辑", "severity": "高", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "08:00 胎心140"}],
        )
        target = store.create_case({"patient_name": "从未审核目标病例"})
        store.move_document(doc_id, target["id"])
        stats = store.get_case(target["id"])
        assert stats["findings_pending"] == 1 and stats["findings_high_pending"] == 1
        assert stats["audit_coverage"] in ("none", "partial", "changed")
        listed = next(c for c in store.list_cases() if c["id"] == target["id"])
        assert listed["findings_high_pending"] == 1 and listed["findings_pending"] == 1
    finally:
        store.close()


# ------------------------------------------------------------------ 证据匹配（P0-07）


def test_evidence_verification_rejects_swaps_negation_drop_and_missing_claim_prefix():
    assert _parse("08:00 脉搏=20 呼吸=90", "08:00 脉搏 90 呼吸 20")[0]["evidence_verified"] is False
    assert _parse("09:00 体温 38.8 脉搏 21 呼吸 80", "09:00 体温 38.8 脉搏 80 呼吸 21")[0]["evidence_verified"] is False
    assert _parse("10:00 胸痛 吸氧", "10:00 无胸痛，未吸氧")[0]["evidence_verified"] is False

    # 合理空格和正确表格行仍应通过
    assert _parse("09:00 体温 38.8 脉搏 80 呼吸 21", "09:00 体温 38.8 脉搏 80 呼吸 21")[0]["evidence_verified"] is True
    assert _parse("10:00 无胸痛 未吸氧", "10:00 无胸痛，未吸氧")[0]["evidence_verified"] is True

    # 缺失类结论不能仅凭签名栏标签或加页码前缀就标为已匹配
    docs = [{"id": 1, "doc_type": "DC", "title": "待产记录", "page_count": 1}]
    pages = {(1, 1): "记录者签名：张甲"}
    for evidence in ("记录者签名", "[DC P1]记录者签名", "[DC P1] 记录者签名"):
        row = _parse(evidence, "记录者签名：张甲", title="签名缺失", reason="签名缺失", docs=docs, masked_pages=pages, doc_title="待产记录")[0]
        assert row["evidence_verified"] is False, evidence


# ------------------------------------------------------------------ 文书分类（P1-08）


def test_formal_heading_beats_body_keywords_and_filename_conflict_warns(tmp_path):
    assert _formal_doc_type_from_pages([{"text": "待产记录\n体温36.5 胎心140"}])[0] == "DC"
    assert _formal_doc_type_from_pages([{"text": "一般护理记录单\n体温 36.5"}])[0] == "HL"
    assert _formal_doc_type_from_pages([{"text": "危重护理记录单\n生命体征"}])[0] == "BZ"
    assert _formal_doc_type_from_pages([{"text": "护理记录单\n按医嘱执行"}])[0] == "HL"
    assert _formal_doc_type_from_pages([{"text": "待产记录（一）\n姓名：张三"}])[0] == "DC"

    def make_pdf(path: Path, text: str):
        doc = pymupdf.open()
        try:
            page = doc.new_page()
            page.insert_text((50, 60), text, fontname="china-s")
            doc.save(str(path))
        finally:
            doc.close()
        return path.read_bytes()

    paths, store = _store(tmp_path)
    try:
        data = make_pdf(tmp_path / "A25.pdf", "待产记录\n姓名：测试患者 住院号：A25001\n体温36.5 胎心140")
        stored = auto_import_pdf(paths, store, "A25.pdf", data)
        assert stored["document"]["doc_type"] == "DC"
        assert not stored.get("warning")

        conflict_data = make_pdf(tmp_path / "体温单.pdf", "待产记录\n姓名：冲突患者 住院号：A25002\n体温36.5 胎心140")
        stored2 = auto_import_pdf(paths, store, "体温单.pdf", conflict_data)
        assert stored2["document"]["doc_type"] == "DC"
        assert "不一致" in stored2.get("warning", "") and "核对文书类别" in stored2["warning"]
        assert "类别识别依据：正文标题" in (stored2["document"].get("parse_note") or "")
    finally:
        store.close()


# ------------------------------------------------------------------ 同名文书与未分类文书（P1-09 / P1-10）


def test_same_title_wrong_page_resolves_evidence_or_stays_unverified():
    docs = [
        {"id": 11, "doc_type": "HL", "title": "护理记录", "page_count": 1},
        {"id": 12, "doc_type": "HL", "title": "护理记录", "page_count": 2},
    ]
    pages = {
        (11, 1): "第一份第1页 生命体征平稳",
        (12, 1): "第二份第1页 其他内容",
        (12, 2): "第二份第2页 特殊证据文字",
    }
    row = _parse("特殊证据文字", "", docs=docs, masked_pages=pages, doc_title="护理记录", page_no=1)[0]
    assert row["document_id"] == 12 and row["page"] == 2 and row["evidence_verified"] is True

    row_tag = _parse("特殊证据文字", "", docs=docs, masked_pages=pages, doc_title="HL#12 P2", page_no=1)[0]
    assert row_tag["document_id"] == 12 and row_tag["page"] == 2 and row_tag["evidence_verified"] is True

    ambiguous_pages = {(11, 1): "两份都有的证据", (12, 1): "两份都有的证据", (12, 2): "其他"}
    ambiguous = _parse("两份都有的证据", "", docs=docs, masked_pages=ambiguous_pages, doc_title="护理记录", page_no=1)[0]
    assert ambiguous["document_id"] is None
    assert ambiguous["evidence_verified"] is False


def test_unclassified_document_unk_tag_binds_and_delete_removes_findings(tmp_path):
    paths, store = _store(tmp_path)
    try:
        case = store.create_case({"patient_name": "未分类患者"})
        doc_id = _add_doc(store, case["id"], title="Q99", doc_type=None, text="08:00 胎心140")
        answer = {
            "findings": [
                {
                    "severity": "高",
                    "category": "记录规范",
                    "title": "未分类文书问题",
                    "document_title": "UNK",
                    "page": 1,
                    "evidence": "08:00 胎心140",
                    "reason": "原因",
                }
            ]
        }
        result = run_audit(paths, store, FakeLlm(answer), case["id"])
        rows = store.list_findings(case["id"])
        assert len(rows) == 1
        assert result["new_findings_count"] == 1
        assert rows[0]["document_id"] == doc_id and rows[0]["title"] == "未分类文书问题"
        assert bool(rows[0]["evidence_verified"]) is True and rows[0]["severity"] == "高"

        store.delete_document(doc_id)
        assert store.list_findings(case["id"]) == []

        # 旧数据中未绑定文书、仅以标题占位的待办，删除对应文书后也不能残留
        doc2 = _add_doc(store, case["id"], title="Q99", doc_type=None, text="08:00 其他")
        store.replace_findings(
            case["id"],
            store.create_audit_run(case["id"]),
            [{"title": "遗留无法定位待办", "category": "记录规范", "severity": "高", "document_id": None, "document_title": "Q99", "evidence": "x", "related_docs": []}],
        )
        store.delete_document(doc2)
        assert store.list_findings(case["id"]) == []
    finally:
        store.close()


# ------------------------------------------------------------------ 日期占位符引文（P1-11）


def test_date_placeholder_does_not_break_table_quote_verification():
    session = Deidentifier(enabled=True, shift_dates=True).create_session(
        identities=[{"patient_name": "测试患者甲", "inpatient_no": "T000001"}],
        admission_date="2026-12-18",
    )
    raw = (
        "| 日期 | 时间 | 体温 | 脉搏 | 呼吸 | 血压 |\n"
        "|---|---|---|---|---|---|\n"
        "| 2026-12-20 | 08:00 | 36.5 | 90 | 20 | 120/80 |\n"
        "| 2026-12-20 | 10:00 | 36.8 | 85 | 19 | 118/78 |\n"
    )
    masked = session.mask(raw)
    assert "【D" in masked
    docs = [{"id": 1, "doc_type": "TW", "title": "体温单", "page_count": 1}]
    for evidence in ("08:00|36.5|90|20", "10:00|36.8|85|19", "| 【D2】 | 08:00 | 36.5 | 90 | 20 |"):
        row = _parse(evidence, masked, docs=docs, doc_title="体温单", title="数值异常", reason="数值异常")
        assert row[0]["evidence_verified"] is True, evidence


# ------------------------------------------------------------------ 时间线日期与无效时间（P1-12 / P1-13）


def test_timeline_merged_dates_chinese_cross_year_decimal_and_invalid_times():
    md_table = (
        "| 日期 | 时间 | 体温 | 脉搏 |\n"
        "|---|---|---|---|\n"
        "| 2026-12-20 | 08:00 | 36.5 | 80 |\n"
        "|  | 09:00 | 36.8 | 85 |\n"
        "|  | 10:00 | 37.0 | 90 |\n"
    )
    digest = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, md_table)], doc_id=1)], admission_date="2026-12-18")
    joined = "\n".join(digest.timeline_lines)
    assert "2026-12-20 08:00" in joined and "2026-12-20 09:00" in joined and "2026-12-20 10:00" in joined

    for cross_year in (
        "12月31日 23:55 胎心140\n1月1日 00:05 胎心150",
        "12月31日\n23:55 胎心140\n1月1日\n00:05 胎心150",
    ):
        d = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, cross_year)], doc_id=1)], admission_date="2026-12-18")
        assert d.timeline_lines == [
            "[2026-12-31 23:55 | HL P1] 胎心140",
            "[2027-01-01 00:05 | HL P1] 胎心150",
        ]

    decimal_text = "2026-12-22 08:00 血糖评估\n5.8\n09:00 再次评估"
    dd = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, decimal_text)], doc_id=1)], admission_date="2026-12-18")
    assert dd.timeline_lines == [
        "[2026-12-22 08:00 | HL P1] 血糖评估 5.8",
        "[2026-12-22 09:00 | HL P1] 再次评估",
    ]
    assert "2027" not in "\n".join(dd.timeline_lines)

    invalid_text = "2026-12-22 25:70 异常时间一\n2026-12-22 27:88 异常时间二\n2026-12-22 08:00 正常记录"
    di = build_case_digest([DocPacket(doc_code="HL", title="护理记录", pages=[(1, invalid_text)], doc_id=1)], admission_date="2026-12-18")
    stamps = [line.split("]")[0] for line in di.timeline_lines]
    assert all("25:70" not in s and "27:88" not in s for s in stamps)
    assert any("2026-12-22 08:00" in s for s in stamps)
    # 原始异常文本保留在页面原文供人工复核
    assert "25:70" in di.markdown_tables[0][3] and "27:88" in di.markdown_tables[0][3]


# ------------------------------------------------------------------ 多窗口任务取消（P1-15）


def _http_json(url: str, method: str = "GET", payload: dict | None = None, timeout: float = 30.0):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_task_scoped_queue_cancel_does_not_cancel_running_other_window(tmp_path, monkeypatch):
    import chartproof_v8.server as server_mod

    paths = V8Paths(data_dir=tmp_path / "task-queue")
    paths.ensure_dirs()
    app = V8App(paths)
    c1 = app.store.create_case({"patient_name": "队列甲"})
    c2 = app.store.create_case({"patient_name": "队列乙"})
    started = threading.Event()
    release = threading.Event()
    events: dict[str, threading.Event] = {}

    def fake_run_audit(_paths, _store, _client, case_id, document_id=None, cancel_event=None):
        events[case_id] = cancel_event
        if case_id == c1["id"]:
            started.set()
            release.wait(10)
            return {"findings_count": 0, "new_findings_count": 0, "matched_findings_count": 0, "usage": {}}
        return {"findings_count": 0, "new_findings_count": 0, "matched_findings_count": 0, "usage": {}}

    monkeypatch.setattr(server_mod, "run_audit", fake_run_audit)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    results: dict[str, tuple[int, dict]] = {}

    def post_audit(case_id: int, task_id: str):
        results[task_id] = _http_json(
            f"http://127.0.0.1:{port}/api/cases/{case_id}/audit",
            "POST",
            {"task_id": task_id},
        )

    try:
        t1 = threading.Thread(target=post_audit, args=(c1["id"], "task-a"))
        t1.start()
        assert started.wait(5)
        t2 = threading.Thread(target=post_audit, args=(c2["id"], "task-b"))
        t2.start()
        queued_snapshot = None
        for _ in range(40):
            time.sleep(0.05)
            _status, live = _http_json(f"http://127.0.0.1:{port}/api/live")
            task_b = next((t for t in live.get("tasks", []) if t["task_id"] == "task-b"), None)
            if task_b and task_b["state"] == "queued":
                queued_snapshot = (live, task_b)
                break
        assert queued_snapshot is not None, "第二个窗口任务应显示为排队中"
        live, task_b = queued_snapshot
        assert live["progress"]["task_id"] == "task-a" and live["progress"]["case_id"] == c1["id"]
        assert task_b["position"] == 1 and task_b["cancellable"] is True
        assert "审核队列" in task_b["message"] and "等待" in task_b["message"]

        # 乙窗口取消自己的排队任务：只取消 task-b，不能动正在运行的甲
        status, cancel_res = _http_json(f"http://127.0.0.1:{port}/api/audit/cancel", "POST", {"task_id": "task-b"})
        assert status == 200 and cancel_res["cancelled"] is True and cancel_res["state"] == "cancelled"
        t2.join(5)
        assert not t2.is_alive(), "取消排队任务后本请求应立即返回"
        assert results["task-b"][1].get("cancelled") is True
        assert events[c1["id"]].is_set() is False, "取消排队中的乙不能取消正在运行的甲"
        assert not release.is_set()

        # 解除阻塞后甲正常完成
        release.set()
        t1.join(10)
        assert results["task-a"][0] == 200 and results["task-a"][1]["result"]["findings_count"] == 0
        assert events[c1["id"]].is_set() is False
        _status, live_after = _http_json(f"http://127.0.0.1:{port}/api/live")
        state_a = next(t for t in live_after["tasks"] if t["task_id"] == "task-a")["state"]
        state_b = next(t for t in live_after["tasks"] if t["task_id"] == "task-b")["state"]
        assert state_a == "completed" and state_b == "cancelled"
        assert live_after["progress"] is None
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        app.close()


def test_cancel_at_lock_acquire_moment_releases_audit_lock(tmp_path, monkeypatch):
    """排队任务恰好在拿到 audit_lock 的瞬间被取消：必须释放已持有的锁，且不覆盖取消时间、不进入审核。"""
    import chartproof_v8.server as server_mod

    paths = V8Paths(data_dir=tmp_path / "task-queue-race")
    paths.ensure_dirs()
    app = V8App(paths)
    c1 = app.store.create_case({"patient_name": "竞态甲"})
    ran: list[int] = []

    def fake_run_audit(_paths, _store, _client, case_id, document_id=None, cancel_event=None):
        ran.append(case_id)
        return {"findings_count": 0, "new_findings_count": 0, "matched_findings_count": 0, "usage": {}}

    monkeypatch.setattr(server_mod, "run_audit", fake_run_audit)

    real_lock = app.audit_lock
    state = {"fired": False, "released": 0}

    class CancelOnAcquireLock:
        """模拟竞态：acquire 返回 True 的同一时刻，/api/audit/cancel 已把任务标记为 cancelled。"""

        def acquire(self, timeout=-1, blocking=True):
            if not real_lock.acquire(timeout=timeout if timeout and timeout > 0 else -1):
                return False
            if not state["fired"]:
                state["fired"] = True
                with app._audit_tasks_lock:
                    task = app._audit_tasks.get("race-1")
                    if task is not None:
                        ev = task.get("cancel_event")
                        if isinstance(ev, threading.Event):
                            ev.set()
                        task["state"] = "cancelled"
                        task["cancel_requested"] = True
                        task["message"] = "审核已取消"
                        task["finished_at"] = "2000-01-01T00:00:00+08:00"
                        task["finished_ts"] = 123.0
            return True

        def release(self):
            state["released"] += 1
            real_lock.release()

    app.audit_lock = CancelOnAcquireLock()
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        status, res = _http_json(
            f"http://127.0.0.1:{port}/api/cases/{c1['id']}/audit",
            "POST",
            {"task_id": "race-1"},
        )
        assert status == 200 and res.get("cancelled") is True and res.get("task_id") == "race-1"
        assert ran == [], "已取消的排队任务不得进入审核"
        assert state["released"] >= 1, "拿到锁后被取消必须释放 audit_lock，否则后续审核永久排队"
        assert real_lock.acquire(timeout=1.0), "底层 audit_lock 被泄漏，后续审核将永久排队"
        real_lock.release()
        _status, live = _http_json(f"http://127.0.0.1:{port}/api/live")
        task = next(t for t in live["tasks"] if t["task_id"] == "race-1")
        assert task["state"] == "cancelled"
        assert task["finished_at"] == "2000-01-01T00:00:00+08:00", "不得覆盖 /api/audit/cancel 已记录的取消时间"

        # 恢复正常锁后，后续审核可以正常拿到锁执行
        app.audit_lock = real_lock
        status, res = _http_json(
            f"http://127.0.0.1:{port}/api/cases/{c1['id']}/audit",
            "POST",
            {"task_id": "after-race"},
        )
        assert status == 200 and res.get("ok") is True and ran == [c1["id"]]
    finally:
        app.audit_lock = real_lock
        server.shutdown()
        server.server_close()
        app.close()


# ------------------------------------------------------------------ 反馈停用知识提示（P2-16）


def test_feedback_saving_to_disabled_knowledge_warns_without_enabling(tmp_path):
    _paths, store = _store(tmp_path)
    try:
        entry = store.knowledge.save(
            "KB-disabled-test",
            meta={"title": "停用测试知识", "category": "测试分类", "doc_types": ["*"], "enabled": False},
            body="旧正文",
        )
        assert entry["enabled"] is False
        fb = store.create_feedback({"doc_type": "HL", "feedback_type": "误报", "content": "测试停用知识保存", "expected": "更新知识"})
        res = apply_feedback_draft(
            store,
            fb["id"],
            {
                "target": "knowledge",
                "target_id": entry["id"],
                "title": "停用测试知识",
                "category": "测试分类",
                "doc_types": ["*"],
                "content": "新的知识正文",
                "summary": "更新停用知识",
            },
        )
        assert res["id"] == entry["id"]
        assert res["entry"]["enabled"] is False
        assert "停用" in res["warning"] and "知识库" in res["warning"]
        saved = store.knowledge.get(entry["id"])
        assert saved["enabled"] is False and "新的知识正文" in saved["body"]
        updated_fb = store.get_feedback(fb["id"])
        assert updated_fb["status"] == "processed" and "停用" in (updated_fb["resolution_note"] or "")
    finally:
        store.close()


# ------------------------------------------------------------------ 导入进度（P2-17）


def test_import_progress_reports_parsing_index_and_processed_separately(tmp_path):
    paths, store = _store(tmp_path)
    try:
        def make_pdf(path: Path, name: str, no: str):
            doc = pymupdf.open()
            try:
                page = doc.new_page()
                page.insert_text((50, 60), f"护理记录\n姓名：{name} 住院号：{no}\n08:00 胎心140", fontname="china-s")
                doc.save(str(path))
            finally:
                doc.close()
            return path.read_bytes()

        files = [
            ("first.pdf", make_pdf(tmp_path / "first.pdf", "进度甲", "P001")),
            ("second.pdf", make_pdf(tmp_path / "second.pdf", "进度乙", "P002")),
        ]
        events: list[dict] = []
        auto_import_pdf_batch(paths, store, files, on_progress=lambda ev: events.append(dict(ev)))
        parsing = [e for e in events if e.get("phase") == "parsing"]
        parsed = [e for e in events if e.get("phase") == "parsed"]
        assert [(e["index"], e["processed"], e["total"]) for e in parsing] == [(1, 0, 2), (2, 1, 2)]
        assert [(e["index"], e["processed"], e["total"]) for e in parsed] == [(1, 1, 2), (2, 2, 2)]
        # 正在解析第 2 份时不能提前上报 2/2（100%）
        assert all(e["processed"] < e["total"] for e in parsing if e["index"] == 2)
    finally:
        store.close()


# ------------------------------------------------------------------ 改名后的整改预览/PDF（P2-18）


def test_document_rename_updates_location_invalidates_old_preview_and_prints_new_title(tmp_path, monkeypatch):
    paths, store = _store(tmp_path)
    try:
        nurse = store.create_nurse("张甲")
        case = store.create_case({"patient_name": "改名患者", "inpatient_no": "R001"})
        doc_id = _add_doc(
            store,
            case["id"],
            title="护理记录",
            text="08:00 胎心140",
            pages=[{"page_index": 1, "text": "08:00 胎心140", "blocks": [{"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]}], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        rows = store.replace_findings(
            case["id"],
            store.create_audit_run(case["id"]),
            [{"title": "胎心记录问题", "category": "临床逻辑", "severity": "中", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "胎心140"}],
        )
        store.update_finding_status(rows[0]["id"], "accepted")
        monkeypatch.setattr(
            rectification,
            "get_page_signers",
            lambda *_a, **_k: _row_signers_for([("张甲", 100.0)]),
        )
        preview = rectification.build_rectification_preview(paths, store, [case["id"]])
        group = preview["groups"][0]
        finding = group["findings"][0]
        assert finding["location"] == "护理记录 第 1 页"
        old_group = {
            "name": group["signer"],
            "roster_id": group["roster_id"],
            "finding_ids": [finding["id"]],
            "stamps": {str(finding["id"]): finding["stamp"]},
        }
        assert group["roster_id"] == nurse["id"]

        store.update_document(doc_id, {"title": "更正后的护理记录"})
        assert store.get_finding(rows[0]["id"])["document_title"] == "更正后的护理记录"
        with pytest.raises(ValueError, match="重新生成预览"):
            rectification.export_rectification(paths, store, "pdf", [old_group])

        preview2 = rectification.build_rectification_preview(paths, store, [case["id"]])
        group2 = preview2["groups"][0]
        finding2 = group2["findings"][0]
        assert finding2["location"] == "更正后的护理记录 第 1 页"
        assert finding2["stamp"] != finding["stamp"]
        new_group = {
            "name": group2["signer"],
            "roster_id": group2["roster_id"],
            "finding_ids": [finding2["id"]],
            "stamps": {str(finding2["id"]): finding2["stamp"]},
        }
        pdf_bytes, content_type, _filename = rectification.export_rectification(paths, store, "pdf", [new_group])
        assert content_type == "application/pdf" and pdf_bytes.startswith(b"%PDF")
        pdf_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = "\n".join(page.get_text() for page in pdf_doc)
        finally:
            pdf_doc.close()
        assert "更正后的护理记录 第 1 页" in text
        assert "护理记录 第 1 页" not in text.replace("更正后的护理记录 第 1 页", "")
    finally:
        store.close()


# ------------------------------------------------------------------ 严重度同义词（业务规则 C）


def test_severity_synonyms_map_explicitly_and_unknown_stays_low():
    assert _normalize_severity("高风险") == "高"
    assert _normalize_severity("高危") == "高"
    assert _normalize_severity("high") == "高"
    assert _normalize_severity("中风险") == "中"
    assert _normalize_severity("moderate") == "中"
    assert _normalize_severity("低风险") == "低"
    assert _normalize_severity("未知级别") == "低"
    row = _parse("08:00 胎心140", "08:00 胎心140")[0]
    assert row["severity"] == "高"
    assert timeline._valid_time(23, 59) and not timeline._valid_time(25, 70) and not timeline._valid_time(27, 88)


# ------------------------------------------------------------------ 前端遗留清理（小瑕疵 4/5 等）


def test_frontend_dead_branch_and_duplicate_search_handler_removed():
    source = APP_JS.read_text(encoding="utf-8")
    assert 'action === "audit-current-doc"' not in source
    assert 'data-change="rc-search"' not in source
    assert 'dataset.change === "rc-search"' not in source
    assert source.count('id="rcSearch"') == 1
    assert 'toast("已生成草稿，请核对后点击“保存并生效”")' not in source
    assert "保存并生效" not in source
    assert 'id="fbApplyBtn">保存</button>' in source
    # 高风险待确认必须优先于未审核/覆盖状态展示，保证首页高风险统计和筛选能找到
    risk_block = source[source.index("function caseRisk(c)"): source.index("function riskTag(risk)")]
    assert risk_block.index("if (pending > 0 && highPending > 0)") < risk_block.index("if (!c.last_audit_at || coverage === \"none\")")
    assert 'if (res.auditProcessed)' in source
