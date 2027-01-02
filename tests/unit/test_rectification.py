"""整改文档：签名归属、按责任人分组与 PDF/ZIP 导出定向测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pymupdf
import pytest

from chartproof_v8 import rectification
from chartproof_v8.config import V8Paths
from chartproof_v8.pdf import fangsong_font_path
from chartproof_v8.server import V8App, create_server
from chartproof_v8.store import V8Store


def _new_paths(tmp_path) -> V8Paths:
    return V8Paths(data_dir=tmp_path / "v8data")


def _seed_case(store: V8Store, *, patient: str, title: str = "待产记录", doc_type: str = "DC", blocks: list[dict] | None = None, findings: list[dict] | None = None):
    case = store.create_case({"patient_name": patient, "inpatient_no": "T100", "department": "产科"})
    doc_id = store.add_document(
        case["id"],
        title=title,
        doc_type=doc_type,
        original_name=f"{title}.pdf",
        stored_path="originals/not-exist.pdf",
        page_count=1,
        parse_note="",
        pages=[
            {
                "page_index": 1,
                "text": "page text",
                "blocks": blocks or [],
                "pipeline": "text_pdf",
                "text_layer_status": "ok",
                "reason": "",
            }
        ],
    )
    run_id = store.create_audit_run(case["id"])
    rows = [{"document_id": doc_id, "page": 1, **f} for f in (findings or [])]
    created = store.replace_findings(case["id"], run_id, rows)
    return case, doc_id, created


def _row_signers(names_with_y: list[tuple[str, float]], page_width: float = 600.0, page_height: float = 800.0) -> dict:
    return {
        "row_signers": [
            {
                "name": name,
                "score": 0.93,
                "bbox": [430.0, y - 6.0, 490.0, y + 6.0],
                "role": "row",
                "source": "row",
            }
            for name, y in names_with_y
        ],
        "bottom_signers": [],
        "page_width": page_width,
        "page_height": page_height,
    }


def _pdf_pages_text(data: bytes) -> list[str]:
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        return [page.get_text() for page in doc]
    finally:
        doc.close()


def test_finding_hit_blocks_matches_pipe_row_only():
    blocks = [
        {"text": "08:00", "bbox": [0.10, 0.30, 0.20, 0.32]},
        {"text": "胎心140", "bbox": [0.25, 0.30, 0.40, 0.32]},
        {"text": "09:00", "bbox": [0.10, 0.52, 0.20, 0.54]},
        {"text": "宫缩20", "bbox": [0.25, 0.52, 0.40, 0.54]},
    ]
    finding = {"evidence": "[DC] 待产记录 第1页：|08:00|胎心140|"}
    hit = rectification._finding_hit_blocks(blocks, finding)
    hit_texts = {b["text"] for b in hit}
    assert hit_texts == {"08:00", "胎心140"}


def test_resolve_finding_signer_converts_normalized_bbox_to_pdf_points(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        blocks = [
            {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "宫缩20", "bbox": [0.10, 0.50, 0.30, 0.52]},
        ]
        findings_rows = [
            {"severity": "中", "category": "记录规范", "title": "胎心记录问题", "evidence": "胎心140"},
            {"severity": "中", "category": "记录规范", "title": "宫缩记录问题", "evidence": "宫缩20"},
        ]
        _case, doc_id, created = _seed_case(store, patient="测试患者甲", blocks=blocks, findings=findings_rows)
        by_title = {f["title"]: f for f in created}

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            assert int(document_id) == int(doc_id) and page_index == 1
            return _row_signers([("张甲", 100.0), ("李乙", 400.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        first = rectification.resolve_finding_signer(paths, store, by_title["胎心记录问题"])
        second = rectification.resolve_finding_signer(paths, store, by_title["宫缩记录问题"])
        # 归一化 y=0.13 -> 104pt 命中第一行签名；y=0.51 -> 408pt 命中第二行签名
        assert first["name"] == "张甲" and first["source"] == "row"
        assert second["name"] == "李乙" and second["source"] == "row"
        # 实际记录在 408pt，上方相距 108pt 的签名不应被借用。
        monkeypatch.setattr(rectification, "get_page_signers", lambda *a, **kw: _row_signers([("张甲", 100.0), ("李乙", 300.0)]))
        assert rectification.resolve_finding_signer(paths, store, by_title["宫缩记录问题"])["source"] == rectification.SOURCE_UNLOCATED
    finally:
        store.close()


def test_resolve_finding_signer_bottom_priority_and_unknown(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        _case, doc_id, created = _seed_case(
            store,
            patient="测试患者乙",
            blocks=[{"text": "血压120", "bbox": [0.1, 0.1, 0.3, 0.12]}],
            findings=[{"severity": "低", "category": "记录规范", "title": "血压记录问题", "evidence": "血压120"}],
        )
        finding = created[0]

        def bottom_only(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            return {
                "row_signers": [],
                "bottom_signers": [
                    {"name": "接生护士", "score": 0.9, "bbox": [300.0, 700.0, 360.0, 712.0], "role": "接生者", "source": "bottom"},
                    {"name": "记录护士", "score": 0.9, "bbox": [100.0, 740.0, 160.0, 752.0], "role": "记录者签名", "source": "bottom"},
                    {"name": "巡回护士", "score": 0.9, "bbox": [420.0, 700.0, 480.0, 712.0], "role": "巡回者", "source": "bottom"},
                ],
                "page_width": 600.0,
                "page_height": 800.0,
            }

        monkeypatch.setattr(rectification, "get_page_signers", bottom_only)
        info = rectification.resolve_finding_signer(paths, store, finding)
        assert info["name"] == "记录护士" and info["role"] == "记录者签名" and info["source"] == "bottom"

        monkeypatch.setattr(
            rectification,
            "get_page_signers",
            lambda *_a, **_k: {"row_signers": [], "bottom_signers": [], "page_width": 600.0, "page_height": 800.0},
        )
        unknown = rectification.resolve_finding_signer(paths, store, finding)
        assert unknown["name"] == rectification.UNKNOWN_SIGNER
    finally:
        store.close()


def test_build_preview_groups_by_signer_and_status(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        blocks_a = [
            {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "宫缩20", "bbox": [0.10, 0.50, 0.30, 0.52]},
        ]
        case_a, doc_a, findings_a = _seed_case(
            store,
            patient="患者甲",
            blocks=blocks_a,
            findings=[
                {"severity": "高", "category": "临床逻辑", "title": "问题一", "evidence": "胎心140"},
                {"severity": "中", "category": "记录缺失", "title": "问题二", "evidence": "宫缩20"},
                {"severity": "低", "category": "术语规范", "title": "待定问题", "evidence": "胎心140"},
                {"severity": "低", "category": "术语规范", "title": "忽略问题", "evidence": "胎心140"},
            ],
        )
        case_b, doc_b, findings_b = _seed_case(
            store,
            patient="患者乙",
            blocks=[{"text": "血压120", "bbox": [0.1, 0.12, 0.3, 0.14]}],
            findings=[{"severity": "中", "category": "记录缺失", "title": "问题三", "evidence": "血压120"}],
        )
        case_c, doc_c, findings_c = _seed_case(
            store,
            patient="患者丙",
            blocks=[{"text": "体温38", "bbox": [0.1, 0.12, 0.3, 0.14]}],
            findings=[{"severity": "高", "category": "临床逻辑", "title": "未识别问题", "evidence": "体温38"}],
        )
        by_title_a = {f["title"]: f for f in findings_a}
        for title in ("问题一", "问题二"):
            store.update_finding_status(by_title_a[title]["id"], "accepted")
        store.update_finding_status(by_title_a["忽略问题"]["id"], "dismissed")
        store.update_finding_status(findings_b[0]["id"], "accepted")
        store.update_finding_status(findings_c[0]["id"], "accepted")

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            if int(document_id) == int(doc_a):
                return _row_signers([("张甲", 100.0), ("李乙", 400.0)])
            if int(document_id) == int(doc_b):
                return _row_signers([("张甲", 100.0)])
            return {"row_signers": [], "bottom_signers": [], "page_width": 600.0, "page_height": 800.0}

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)

        preview = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        assert preview["ok"] and preview["statuses"] == ["accepted"]
        assert preview["summary"]["case_count"] == 2
        assert preview["summary"]["finding_count"] == 3
        assert preview["summary"]["group_count"] == 2
        assert preview["summary"]["unknown_findings"] == 0
        groups = {g["signer"]: g for g in preview["groups"]}
        assert set(groups) == {"张甲", "李乙"}
        assert groups["张甲"]["finding_count"] == 2 and groups["张甲"]["case_count"] == 2
        assert groups["李乙"]["finding_count"] == 1
        assert all(f["signer"] == "张甲" for f in groups["张甲"]["findings"])
        assert [g["signer"] for g in preview["groups"]][0] == "张甲"  # 问题多的排前

        with_pending = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]], ["accepted", "pending"])
        assert with_pending["summary"]["finding_count"] == 4
        assert with_pending["statuses"] == ["accepted", "pending"]
        assert any(f["title"] == "待定问题" for g in with_pending["groups"] for f in g["findings"])

        dismissed = rectification.build_rectification_preview(paths, store, [case_a["id"]], ["dismissed"])
        assert [f["title"] for g in dismissed["groups"] for f in g["findings"]] == ["忽略问题"]

        with_unknown = rectification.build_rectification_preview(paths, store, [case_a["id"], case_c["id"]])
        assert with_unknown["groups"][-1]["signer"] == rectification.UNKNOWN_SIGNER
        assert with_unknown["groups"][-1]["unknown"] is True
        assert with_unknown["summary"]["unknown_findings"] == 1
        assert with_unknown["summary"]["roster_count"] == 0
        assert with_unknown["summary"]["unmatched_findings"] > 0
        assert any("尚未维护护士名单" in w for w in with_unknown["warnings"])
        assert any("未识别" in w for w in with_unknown["warnings"])

        with pytest.raises(ValueError):
            rectification.build_rectification_preview(paths, store, [])
    finally:
        store.close()


def test_resolve_finding_signer_does_not_guess_when_evidence_not_located(tmp_path, monkeypatch):
    """证据定位不到记录行时不猜责任人：返回待确认责任人，不按出现次数/位置或跨文书第一个签名兜底。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        blocks = [{"text": "脉搏90", "bbox": [0.10, 0.12, 0.30, 0.14]}]
        _case, _doc_id, created = _seed_case(
            store,
            patient="定位失败患者",
            blocks=blocks,
            findings=[{"severity": "中", "category": "临床逻辑", "title": "证据无法定位", "evidence": "胎心140"}],
        )

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            # 同一姓名出现两次（次数最多）且在下方，旧逻辑会猜成“李乙”
            return _row_signers([("张甲", 100.0), ("李乙", 300.0), ("李乙", 420.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        info = rectification.resolve_finding_signer(paths, store, created[0])
        assert info["name"] == rectification.PENDING_SIGNER
        assert info["source"] == rectification.SOURCE_UNLOCATED and info["score"] == 0.0
        assert rectification._signer_from_row_hits(_row_signers([("张甲", 100.0), ("李乙", 300.0)])["row_signers"], []) is None

        # 跨文书问题：有行签名但证据不命中时，不再采用“遇到的第一个签名”
        case = store.create_case({"patient_name": "跨文书患者", "inpatient_no": "T200", "department": "产科"})
        doc_id = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/not-exist.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "page text", "blocks": blocks, "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        run_id = store.create_audit_run(case["id"])
        cross = store.replace_findings(
            case["id"],
            run_id,
            [
                {
                    "document_id": None,
                    "page": 1,
                    "severity": "中",
                    "category": "临床逻辑",
                    "title": "跨文书证据无法定位",
                    "evidence": "胎心140",
                    "related_docs": [{"document_id": doc_id, "page": 1, "title": "待产记录"}],
                }
            ],
        )
        cross_info = rectification.resolve_finding_signer(paths, store, cross[0])
        assert cross_info["name"] == rectification.PENDING_SIGNER and cross_info["source"] == rectification.SOURCE_UNLOCATED
    finally:
        store.close()


def test_resolve_finding_signer_cross_doc_locates_row_hits(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        blocks = [
            {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "宫缩20", "bbox": [0.10, 0.50, 0.30, 0.52]},
        ]
        case = store.create_case({"patient_name": "跨文书正常患者", "inpatient_no": "T201", "department": "产科"})
        doc_id = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/not-exist.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "page text", "blocks": blocks, "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        run_id = store.create_audit_run(case["id"])
        cross = store.replace_findings(
            case["id"],
            run_id,
            [
                {
                    "document_id": None,
                    "page": 1,
                    "severity": "中",
                    "category": "临床逻辑",
                    "title": "跨文书证据命中第二行",
                    "evidence": "宫缩20",
                    "related_docs": [{"document_id": doc_id, "page": 1, "title": "待产记录"}],
                }
            ],
        )

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            assert int(document_id) == int(doc_id)
            return _row_signers([("张甲", 100.0), ("李乙", 400.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        info = rectification.resolve_finding_signer(paths, store, cross[0])
        assert info["name"] == "李乙" and info["source"] == "cross_doc_row"
    finally:
        store.close()


def test_build_preview_splits_unknown_and_unlocated_groups_and_blocks_export(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        # 两个病例、均未识别到签名：必须拆成两个分组，不能合并成一组“整组指定”
        case_a, _doc_a, findings_a = _seed_case(
            store,
            patient="未识别患者甲",
            findings=[{"severity": "中", "category": "记录规范", "title": "甲问题", "evidence": "甲证据"}],
        )
        case_b, _doc_b, findings_b = _seed_case(
            store,
            patient="未识别患者乙",
            findings=[{"severity": "中", "category": "记录规范", "title": "乙问题", "evidence": "乙证据"}],
        )
        for f in findings_a + findings_b:
            store.update_finding_status(f["id"], "accepted")

        monkeypatch.setattr(
            rectification,
            "get_page_signers",
            lambda *_a, **_k: {"row_signers": [], "bottom_signers": [], "page_width": 600.0, "page_height": 800.0},
        )
        preview = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        unknown_groups = [g for g in preview["groups"] if g["unknown"]]
        assert len(unknown_groups) == 2 and preview["summary"]["unknown_findings"] == 2
        assert [g["finding_count"] for g in unknown_groups] == [1, 1]
        assert len({g["group_key"] for g in unknown_groups}) == 2
        assert {g["findings"][0]["case_id"] for g in unknown_groups} == {case_a["id"], case_b["id"]}
        assert all("未识别到责任人签名" in g["match_note"] for g in unknown_groups)

        # 有行签名但证据定位不到：进入“待确认责任人”分组，不归给任何护士
        nurse = store.create_nurse("张甲")
        case_c, _doc_c, findings_c = _seed_case(
            store,
            patient="待确认患者",
            blocks=[{"text": "脉搏90", "bbox": [0.10, 0.12, 0.30, 0.14]}],
            findings=[{"severity": "中", "category": "临床逻辑", "title": "无法定位问题", "evidence": "胎心140"}],
        )
        store.update_finding_status(findings_c[0]["id"], "accepted")

        def signers_by_case(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            if int(document_id) == int(_doc_c):
                return _row_signers([("张甲", 100.0), ("张甲", 300.0)])
            return {"row_signers": [], "bottom_signers": [], "page_width": 600.0, "page_height": 800.0}

        monkeypatch.setattr(rectification, "get_page_signers", signers_by_case)
        preview2 = rectification.build_rectification_preview(paths, store, [case_c["id"]])
        pending = preview2["groups"][0]
        assert pending["signer"] == rectification.PENDING_SIGNER and pending["roster_status"] == "unlocated"
        assert pending["roster_id"] is None and pending["unknown"] is False
        assert preview2["summary"]["unlocated_findings"] == 1 and preview2["summary"]["unknown_findings"] == 0
        assert pending["findings"][0]["signer_source"] == rectification.SOURCE_UNLOCATED
        assert any("待确认责任人" in w and "无法定位" in w for w in preview2["warnings"])
        assert pending["group_key"].startswith("unlocated:")

        # 待确认/未识别的分组禁止直接导出，必须人工指定责任人
        with pytest.raises(ValueError, match="尚未确认责任人"):
            rectification.export_rectification(paths, store, "pdf", [{"name": rectification.PENDING_SIGNER, "finding_ids": [findings_c[0]["id"]]}])
        with pytest.raises(ValueError, match="尚未确认责任人"):
            rectification.export_rectification(paths, store, "pdf", [{"name": rectification.UNKNOWN_SIGNER, "finding_ids": [findings_a[0]["id"]]}])
        assert rectification.match_signer_to_roster(rectification.PENDING_SIGNER, [])["status"] == rectification.MATCH_UNLOCATED

        # 未持久化指定责任人前，即使传入有效名单护士也不能直接导出
        group = _assign(nurse, pending["findings"])
        with pytest.raises(ValueError, match="责任人归属已变化或尚未确认"):
            rectification.export_rectification(paths, store, "pdf", [group])

        # 人工指定护士并持久化后可以正常导出
        group = _assign(nurse, pending["findings"], store=store)
        pdf, _ct, filename = rectification.export_rectification(paths, store, "pdf", [group])
        assert pdf.startswith(b"%PDF") and "张甲" in filename
    finally:
        store.close()


def test_nurse_roster_store_crud_and_alias_learning(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        song = store.create_nurse("宋铜铜")
        assert song["id"] > 0 and song["name"] == "宋铜铜" and song["aliases"] == []
        with pytest.raises(ValueError):
            store.create_nurse("宋铜铜")
        created, skipped = store.add_nurses("黄蓉, 张丽、张丽\n 王五")
        assert [n["name"] for n in created] == ["黄蓉", "张丽", "王五"]
        assert skipped == []
        created2, skipped2 = store.add_nurses(["黄蓉", "李四"])
        assert [n["name"] for n in created2] == ["李四"] and skipped2 == ["黄蓉"]

        updated = store.update_nurse(song["id"], add_aliases=["守铜铜", "宋铜铜"])
        assert "守铜铜" in updated["aliases"] and "宋铜铜" not in updated["aliases"]
        # 已是某护士的别名时，批量添加不再重复建人
        created3, skipped3 = store.add_nurses(["守铜铜"])
        assert created3 == [] and skipped3 == ["守铜铜"]

        # 同一 OCR 写法只能对应一位护士：加到新护士后自动从原护士别名中移除
        huang = next(n for n in store.list_nurses() if n["name"] == "黄蓉")
        store.update_nurse(huang["id"], add_aliases=["守铜铜"])
        assert "守铜铜" not in store.get_nurse(song["id"])["aliases"]
        assert "守铜铜" in store.get_nurse(huang["id"])["aliases"]

        # 修改名字后旧姓名自动保留为别名
        renamed = store.update_nurse(huang["id"], name="黄蓉蓉")
        assert renamed["name"] == "黄蓉蓉" and "黄蓉" in renamed["aliases"]
        with pytest.raises(ValueError):
            store.update_nurse(huang["id"], name="宋铜铜")
        assert store.delete_nurse(song["id"]) is True
        assert store.get_nurse(song["id"]) is None
        assert store.delete_nurse(99999) is False
    finally:
        store.close()


def test_match_signer_to_roster_exact_alias_fuzzy_ambiguous_unmatched():
    nurses = [
        {"id": 1, "name": "宋铜铜", "aliases": ["守桐桐"]},
        {"id": 2, "name": "张丽", "aliases": []},
        {"id": 3, "name": "张莉", "aliases": []},
        {"id": 4, "name": "黄蓉", "aliases": []},
    ]
    exact = rectification.match_signer_to_roster("宋铜铜", nurses)
    assert exact["status"] == "exact" and exact["nurse_id"] == 1 and exact["signer"] == "宋铜铜"
    alias = rectification.match_signer_to_roster("守桐桐", nurses)
    assert alias["status"] == "alias" and alias["nurse_id"] == 1 and alias["signer"] == "宋铜铜"
    fuzzy = rectification.match_signer_to_roster("守铜铜", nurses)
    assert fuzzy["status"] == "fuzzy" and fuzzy["nurse_id"] == 1 and fuzzy["signer"] == "宋铜铜"
    assert "1 字之差" in fuzzy["match_note"]
    ambiguous = rectification.match_signer_to_roster("张利", nurses)
    assert ambiguous["status"] == "ambiguous" and ambiguous["signer"] == "张利"
    assert {c["name"] for c in ambiguous["candidates"]} == {"张丽", "张莉"}
    unmatched = rectification.match_signer_to_roster("王小明", nurses)
    assert unmatched["status"] == "unmatched" and unmatched["signer"] == "王小明" and unmatched["candidates"] == []
    unknown = rectification.match_signer_to_roster(rectification.UNKNOWN_SIGNER, nurses)
    assert unknown["status"] == "unknown" and unknown["signer"] == rectification.UNKNOWN_SIGNER and unknown["nurse_id"] is None
    assert rectification.match_signer_to_roster("宋铜铜", [])["status"] == "unmatched"


def test_build_preview_matches_roster_merges_ocr_variants_and_learns_alias(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        song = store.create_nurse("宋铜铜")
        huang = store.create_nurse("黄蓉")
        blocks = [
            {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "宫缩20", "bbox": [0.10, 0.50, 0.30, 0.52]},
            {"text": "血压120", "bbox": [0.10, 0.72, 0.30, 0.74]},
        ]
        case, doc_id, created = _seed_case(
            store,
            patient="名单匹配患者",
            blocks=blocks,
            findings=[
                {"severity": "高", "category": "临床逻辑", "title": "混入错字签名行", "evidence": "胎心140"},
                {"severity": "中", "category": "记录规范", "title": "正确签名行", "evidence": "宫缩20"},
                {"severity": "低", "category": "记录规范", "title": "黄蓉签名行", "evidence": "血压120"},
            ],
        )
        for f in created:
            store.update_finding_status(f["id"], "accepted")

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            # 第一行 OCR 误读为“守铜铜”（应匹配宋铜铜），第二行准确识别为“宋铜铜”，第三行“黄蓉”
            return _row_signers([("守铜铜", 100.0), ("宋铜铜", 400.0), ("黄蓉", 580.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        preview = rectification.build_rectification_preview(paths, store, [case["id"]])
        assert preview["summary"]["roster_count"] == 2
        assert preview["summary"]["group_count"] == 2
        assert preview["summary"]["finding_count"] == 3
        assert preview["summary"]["unmatched_findings"] == 0
        groups = {g["signer"]: g for g in preview["groups"]}
        assert set(groups) == {"宋铜铜", "黄蓉"}
        song_group = groups["宋铜铜"]
        assert song_group["roster_status"] == "matched" and song_group["roster_id"] == song["id"]
        assert song_group["finding_count"] == 2
        assert sorted(song_group["ocr_names"]) == ["守铜铜", "宋铜铜"]
        assert song_group["match_types"] == ["exact", "fuzzy"]
        assert "守铜铜" in song_group["match_note"] and "1 字之差" in song_group["match_note"]
        ocr_by_title = {f["title"]: f["ocr_signer"] for f in song_group["findings"]}
        assert ocr_by_title == {"混入错字签名行": "守铜铜", "正确签名行": "宋铜铜"}
        assert groups["黄蓉"]["roster_id"] == huang["id"] and groups["黄蓉"]["match_types"] == ["exact"]
        assert groups["黄蓉"]["match_note"] == ""

        # 护士长确认一次对应关系后写入别名，下次预览直接按别名精确匹配
        store.update_nurse(song["id"], add_aliases=["守铜铜"])
        preview2 = rectification.build_rectification_preview(paths, store, [case["id"]])
        song_group2 = next(g for g in preview2["groups"] if g["signer"] == "宋铜铜")
        assert song_group2["finding_count"] == 2
        assert "alias" in song_group2["match_types"] and "fuzzy" not in song_group2["match_types"]
        assert "对应关系" in song_group2["match_note"]
    finally:
        store.close()


def test_build_preview_ambiguous_and_unmatched_roster_groups(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        store.create_nurse("张丽")
        store.create_nurse("张莉")
        blocks = [
            {"text": "体温38", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "脉搏90", "bbox": [0.10, 0.50, 0.30, 0.52]},
        ]
        case, _doc_id, created = _seed_case(
            store,
            patient="名单多候选患者",
            blocks=blocks,
            findings=[
                {"severity": "中", "category": "记录规范", "title": "多候选签名行", "evidence": "体温38"},
                {"severity": "中", "category": "记录规范", "title": "名单外签名行", "evidence": "脉搏90"},
            ],
        )
        for f in created:
            store.update_finding_status(f["id"], "accepted")

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            return _row_signers([("张利", 100.0), ("王小明", 400.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        preview = rectification.build_rectification_preview(paths, store, [case["id"]])
        assert preview["summary"]["finding_count"] == 2
        assert preview["summary"]["unmatched_findings"] == 2
        groups = {g["signer"]: g for g in preview["groups"]}
        assert groups["张利"]["roster_status"] == "ambiguous"
        assert groups["张利"]["roster_id"] is None
        assert {c["name"] for c in groups["张利"]["candidates"]} == {"张丽", "张莉"}
        assert groups["王小明"]["roster_status"] == "unmatched"
        assert groups["王小明"]["candidates"] == []
        assert preview["groups"][0]["roster_status"] == "ambiguous"  # 多候选需确认排在名单外分组之前
        assert any("暂未对应到护士名单" in w for w in preview["warnings"])
    finally:
        store.close()


def _assign(nurse, rows, store: V8Store | None = None):
    finding_ids = [f["id"] for f in rows]
    if store is not None and finding_ids and nurse.get("id"):
        store.assign_findings_nurse(finding_ids, nurse["id"])
    return {
        "name": nurse["name"], "roster_id": nurse["id"], "finding_ids": finding_ids,
        "stamps": {str(f["id"]): f["stamp"] for f in rows},
    }


def _accepted_preview_rows(paths, store, findings):
    for f in findings:
        store.update_finding_status(f["id"], "accepted")
    preview = rectification.build_rectification_preview(paths, store, [findings[0]["case_id"]])
    by_id = {f["id"]: f for g in preview["groups"] for f in g["findings"]}
    return [by_id[f["id"]] for f in findings]


def _seed_export_store(store: V8Store):
    _case_a, _doc_a, findings_a = _seed_case(
        store,
        patient="患者甲",
        findings=[
            {"severity": "高", "category": "临床逻辑", "title": "问题甲一", "evidence": "甲一", "reason": "原因甲一", "suggestion": "建议甲一"},
            {"severity": "中", "category": "记录缺失", "title": "问题甲二", "evidence": "甲二", "reason": "原因甲二", "suggestion": "建议甲二"},
        ],
    )
    _case_b, _doc_b, findings_b = _seed_case(
        store,
        patient="患者乙",
        title="产程记录",
        doc_type="CC",
        findings=[{"severity": "中", "category": "记录规范", "title": "问题乙一", "evidence": "乙一", "reason": "原因乙一", "suggestion": "建议乙一"}],
    )
    return findings_a, findings_b


def test_export_rectification_single_signer_per_pdf_and_combined(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        findings_a, findings_b = _seed_export_store(store)
        zhang, li = store.create_nurse("张三"), store.create_nurse("李四")
        rows_a = _accepted_preview_rows(paths, store, findings_a)
        rows_b = _accepted_preview_rows(paths, store, findings_b)
        groups = [_assign(zhang, rows_a, store=store), _assign(li, rows_b, store=store)]
        data, content_type, filename = rectification.export_rectification(paths, store, "zip", groups)
        assert content_type == "application/zip" and filename.startswith("整改通知单_") and filename.endswith(".zip")
        zf = zipfile.ZipFile(__import__("io").BytesIO(data))
        assert zf.namelist() == ["整改通知单_张三.pdf", "整改通知单_李四.pdf"]
        zhang_pages = _pdf_pages_text(zf.read("整改通知单_张三.pdf"))
        li_pages = _pdf_pages_text(zf.read("整改通知单_李四.pdf"))
        zhang_text = "\n".join(zhang_pages)
        li_text = "\n".join(li_pages)
        assert "责任人：张三" in zhang_text and "问题甲一" in zhang_text and "问题甲二" in zhang_text
        assert "李四" not in zhang_text
        assert "责任人：李四" in li_text and "问题乙一" in li_text
        assert "张三" not in li_text
        assert all("责任人：张三" in page and "李四" not in page for page in zhang_pages)

        # 同一责任人合并：先按姓名合并为一份 PDF，再合并导出时各责任人另起一页
        merged_same, _ct, merged_name = rectification.export_rectification(
            paths,
            store,
            "pdf",
            [_assign(zhang, rows_a[:1]), _assign({**zhang, "name": " 张三 "}, rows_a[1:])],
        )
        assert merged_name == "整改通知单_张三.pdf" and "张三" in merged_name
        merged_pages = _pdf_pages_text(merged_same)
        assert len(merged_pages) == 1 and "问题甲一" in merged_pages[0] and "问题甲二" in merged_pages[0]

        combined, content_type, combined_name = rectification.export_rectification(paths, store, "combined", groups)
        assert content_type == "application/pdf" and combined_name.endswith(".pdf") and "合并" in combined_name
        combined_pages = _pdf_pages_text(combined)
        assert len(combined_pages) == 2
        assert "责任人：张三" in combined_pages[0] and "李四" not in combined_pages[0]
        assert "责任人：李四" in combined_pages[1] and "张三" not in combined_pages[1]

        single, content_type, single_name = rectification.export_rectification(paths, store, "pdf", [groups[1]])
        assert content_type == "application/pdf" and single_name == "整改通知单_李四.pdf"
        assert "责任人：李四" in "".join(_pdf_pages_text(single))

        with pytest.raises(ValueError):
            rectification.export_rectification(paths, store, "pdf", [])
        with pytest.raises(ValueError):
            rectification.export_rectification(paths, store, "pdf", [{**groups[0], "finding_ids": [999999]}])
        with pytest.raises(ValueError):
            rectification.export_rectification(paths, store, "bad", groups)
    finally:
        store.close()


def test_export_rectification_multipage_keeps_single_signer_on_every_page(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        rows = []
        for idx in range(22):
            rows.append(
                {
                    "severity": "中",
                    "category": "记录规范",
                    "title": f"长文档问题{idx + 1}",
                    "evidence": f"证据{idx + 1}",
                    "reason": "护理记录与医嘱执行时间不一致，需要逐项核对原始记录并修正。" * 3,
                    "suggestion": "请核对 HIS 原始记录并按规范修改，完成后签字确认。" * 4,
                }
            )
        _case, _doc, findings = _seed_case(store, patient="患者长文档", findings=rows)
        data, _ct, _name = rectification.export_rectification(
            paths,
            store,
            "pdf",
            [_assign(store.create_nurse("张三"), _accepted_preview_rows(paths, store, findings), store=store)],
        )
        pages = _pdf_pages_text(data)
        assert len(pages) >= 2
        for page in pages:
            assert "责任人：张三" in page
            assert "李四" not in page
            assert page.count("责任人：") == 1
    finally:
        store.close()


def test_rectification_api_routes(tmp_path):
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    def call_raw(path, payload=None, method="POST"):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    try:
        status, _headers, body = call_raw("/api/nurses", method="GET")
        assert status == 200 and json.loads(body)["nurses"] == []

        status, _headers, body = call_raw("/api/nurses", {"names": "宋铜铜、黄蓉"}, method="POST")
        added = json.loads(body)
        assert status == 200 and [n["name"] for n in added["created"]] == ["宋铜铜", "黄蓉"]
        song = added["created"][0]
        status, _headers, body = call_raw("/api/nurses", {"names": ["宋铜铜", "李四"]}, method="POST")
        batch = json.loads(body)
        assert status == 200 and [n["name"] for n in batch["created"]] == ["李四"] and batch["skipped"] == ["宋铜铜"]

        status, _headers, body = call_raw(f"/api/nurses/{song['id']}", {"add_aliases": ["守铜铜"]}, method="PATCH")
        assert status == 200 and "守铜铜" in json.loads(body)["nurse"]["aliases"]
        status, _headers, body = call_raw("/api/nurses", {"name": "宋铜铜"}, method="POST")
        assert status == 400 and "已在名单中" in json.loads(body)["error"]
        status, _headers, body = call_raw(f"/api/nurses/{song['id']}", {"name": "宋彤彤"}, method="PATCH")
        renamed = json.loads(body)["nurse"]
        assert status == 200 and renamed["name"] == "宋彤彤" and "宋铜铜" in renamed["aliases"]
        status, _headers, body = call_raw(f"/api/nurses/{song['id']}", method="DELETE")
        assert status == 200 and [n["name"] for n in json.loads(body)["nurses"]] == ["黄蓉", "李四"]
        status, _headers, body = call_raw("/api/nurses/99999", method="DELETE")
        assert status == 404

        case, _doc_id, findings = _seed_case(
            app.store,
            patient="接口测试患者",
            findings=[{"severity": "高", "category": "临床逻辑", "title": "接口问题", "evidence": "证据", "reason": "原因", "suggestion": "建议"}],
        )
        fid = findings[0]["id"]
        app.store.update_finding_status(fid, "accepted")

        status, _headers, body = call_raw("/api/rectification/preview", {})
        assert status == 400 and "请选择" in json.loads(body)["error"]

        status, _headers, body = call_raw("/api/rectification/preview", {"case_ids": [case["id"]], "statuses": ["accepted"]})
        payload = json.loads(body)
        assert status == 200 and payload["ok"]
        assert payload["groups"][0]["signer"] == rectification.UNKNOWN_SIGNER
        assert payload["summary"]["finding_count"] == 1

        status, headers, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [{"name": "张三", "finding_ids": [fid]}]})
        assert status == 400 and "尚未确认责任人" in json.loads(body)["error"]
        status, _headers, body = call_raw("/api/nurses", {"names": ["张三"]})
        nurse = json.loads(body)["created"][0]
        group = _assign(nurse, payload["groups"][0]["findings"])
        request = {"mode": "pdf", "groups": [group], "statuses": payload["statuses"]}
        # 尚未持久化指定责任人时，不能把未识别问题随意指给任意护士导出
        status, _headers, body = call_raw("/api/rectification/pdf", request)
        assert status == 400 and "责任人归属" in json.loads(body)["error"]
        status, _headers, body = call_raw("/api/rectification/assign", {"finding_ids": [fid], "nurse_id": nurse["id"]})
        assert status == 200 and json.loads(body)["ok"]
        status, headers, body = call_raw("/api/rectification/pdf", request)
        assert status == 200 and body.startswith(b"%PDF")
        assert headers.get("Content-Type", "").startswith("application/pdf")
        disposition = headers.get("Content-Disposition", "")
        assert "filename*=UTF-8''" in disposition
        decoded = urllib.parse.unquote(disposition.split("filename*=UTF-8''", 1)[1])
        assert decoded == "整改通知单_张三.pdf"

        app.store.update_finding_status(fid, "dismissed")
        status, _headers, body = call_raw("/api/rectification/pdf", request)
        assert status == 400 and "重新生成预览" in json.loads(body)["error"]

        status, _headers, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": []})
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_ocr_engine_reads_chinese_name_repeatedly():
    if not rectification.ocr_available():
        pytest.skip("当前环境未安装 RapidOCR")
    font_path = fangsong_font_path()
    if font_path is None:
        pytest.skip("当前环境缺少中文字体，无法构造签名样本")
    from PIL import Image, ImageDraw, ImageFont

    engine = rectification._get_ocr_engine()
    if engine is None:
        pytest.skip("RapidOCR 初始化失败")
    image = Image.new("RGB", (420, 130), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(font_path), 64)
    draw.text((60, 26), "张三", fill="black", font=font)
    with rectification._OCR_LOCK:
        first = rectification._ocr_image_lines(engine, image)
        second = rectification._ocr_image_lines(engine, image)
    assert first and second, "重复调用 OCR 引擎不应因参数状态残留而返回空结果"
    assert any("张" in line["text"] or "三" in line["text"] for line in first)
    assert any("张" in line["text"] or "三" in line["text"] for line in second)


def _record_signers(records: list[tuple[str, float, float]], page_width: float = 600.0, page_height: float = 800.0) -> dict:
    return {
        "row_signers": [
            {"name": name, "score": 0.95, "bbox": [430.0, y0 + 4.0, 490.0, y0 + 16.0], "role": "row", "source": "row"}
            for name, y0, y1 in records
        ],
        "record_signers": [
            {"name": name, "score": 0.95, "bbox": [430.0, y0, 490.0, y1], "role": "row", "source": "row", "record": True}
            for name, y0, y1 in records
        ],
        "bottom_signers": [],
        "page_width": page_width,
        "page_height": page_height,
    }


def test_extract_record_signers_groups_multiline_record_by_marker():
    """待产记录等多行一条记录：按左侧时间/时长标记切成记录，每条记录只取一个代表护士。"""
    words = [
        (30.0, 115.0, 70.0, 125.0, "08:00"),
        (30.0, 175.0, 70.0, 185.0, "09:00"),
        (30.0, 235.0, 70.0, 245.0, "45分钟"),
        (30.0, 295.0, 90.0, 305.0, "1小时15分钟"),
        (450.0, 115.0, 490.0, 125.0, "08:00"),  # 右侧同数字文字不是左侧时间标记
        (30.0, 400.0, 70.0, 410.0, "备注"),
    ]
    row_signers = [
        {"name": "王前", "score": 0.9, "bbox": [430.0, 74.0, 490.0, 86.0]},  # 首条时间前的跨页延续段
        {"name": "张甲", "score": 0.95, "bbox": [430.0, 114.0, 490.0, 126.0]},
        {"name": "张甲", "score": 0.91, "bbox": [430.0, 134.0, 490.0, 146.0]},
        {"name": "张佳", "score": 0.70, "bbox": [430.0, 154.0, 490.0, 166.0]},  # 同一护士的 OCR 写法差异
        {"name": "李乙", "score": 0.93, "bbox": [430.0, 174.0, 490.0, 186.0]},
        {"name": "李乙", "score": 0.93, "bbox": [430.0, 194.0, 490.0, 206.0]},
        {"name": "赵丙", "score": 0.92, "bbox": [430.0, 234.0, 490.0, 246.0]},
        {"name": "钱丁", "score": 0.92, "bbox": [430.0, 294.0, 490.0, 306.0]},
    ]
    records = rectification._extract_record_signers(
        words, row_signers, header_bottom=60.0, page_width=600.0, page_height=800.0
    )
    assert [(r["name"], r["bbox"][1], r["bbox"][3]) for r in records] == [
        ("王前", 60.0, 108.0),
        ("张甲", 108.0, 168.0),
        ("李乙", 168.0, 228.0),
        ("赵丙", 228.0, 288.0),
        ("钱丁", 288.0, 800.0),
    ]
    assert all(r["record"] is True for r in records)
    assert records[1]["score"] == 0.95


def test_finding_hit_blocks_matches_multiline_note_and_glued_datetime():
    blocks = [
        {"text": "08:00", "bbox": [0.05, 0.20, 0.12, 0.215]},
        {"text": "给予阿托西班68.25mg", "bbox": [0.30, 0.20, 0.60, 0.215]},
        {"text": "静脉泵入无不良反应", "bbox": [0.30, 0.225, 0.60, 0.24]},
        {"text": "09:00", "bbox": [0.05, 0.30, 0.12, 0.315]},
        {"text": "胎心140", "bbox": [0.30, 0.30, 0.60, 0.315]},
    ]
    hit = rectification._finding_hit_blocks(blocks, {"evidence": "给予阿托西班68.25mg 静脉泵入无不良反应"})
    assert {b["text"] for b in hit} == {"08:00", "给予阿托西班68.25mg", "静脉泵入无不良反应"}

    blocks2 = [
        {"text": "2026-12-01", "bbox": [0.05, 0.30, 0.15, 0.315]},
        {"text": "13:04", "bbox": [0.16, 0.30, 0.22, 0.315]},
        {"text": "给予阿托西班68.25mg", "bbox": [0.25, 0.30, 0.55, 0.315]},
        {"text": "入液24ml/h静脉泵入", "bbox": [0.25, 0.325, 0.55, 0.34]},
        {"text": "2026-12-01", "bbox": [0.05, 0.40, 0.15, 0.415]},
        {"text": "17:00", "bbox": [0.16, 0.40, 0.22, 0.415]},
        {"text": "146", "bbox": [0.23, 0.40, 0.27, 0.415]},
        {"text": "无", "bbox": [0.28, 0.40, 0.30, 0.415]},
        {"text": "好", "bbox": [0.31, 0.40, 0.33, 0.415]},
        {"text": "阿托西班以8ml/", "bbox": [0.40, 0.40, 0.70, 0.415]},
        {"text": "h静脉泵入顺利未", "bbox": [0.40, 0.425, 0.70, 0.44]},
    ]
    glued = rectification._finding_hit_blocks(
        blocks2, {"evidence": "2026-12-0113:04 给予阿托西班68.25mg 入液24ml/h静脉泵入"}
    )
    assert {b["text"] for b in glued} == {"2026-12-01", "13:04", "给予阿托西班68.25mg", "入液24ml/h静脉泵入"}
    # 证据把日期时间与备注连写，但表格中间还隔着胎心/宫缩等数值列
    skipped = rectification._finding_hit_blocks(
        blocks2, {"evidence": "2026-12-0117:00 阿托西班以8ml/ h静脉泵入顺利"}
    )
    assert {b["text"] for b in skipped} == {"2026-12-01", "17:00", "146", "无", "好", "阿托西班以8ml/", "h静脉泵入顺利未"}


def test_finding_hit_blocks_anchors_duplicate_text_to_record_start():
    blocks = [
        {"text": "02:00", "bbox": [0.05, 0.20, 0.12, 0.215]},
        {"text": "巡视病房，孕妇睡眠状态，呼吸平稳留陪", "bbox": [0.30, 0.20, 0.80, 0.215]},
        {"text": "人，继续观察病情变化。", "bbox": [0.30, 0.225, 0.80, 0.24]},
        {"text": "04:00", "bbox": [0.05, 0.30, 0.12, 0.315]},
        {"text": "巡视病房，孕妇睡眠状态，呼吸平稳留陪", "bbox": [0.30, 0.30, 0.80, 0.315]},
        {"text": "人，继续观察病情变化。", "bbox": [0.30, 0.325, 0.80, 0.34]},
    ]
    hit = rectification._finding_hit_blocks(
        blocks, {"evidence": "|04:00|巡视病房，孕妇睡眠状态，呼吸平稳留陪 人，继续观察病情变化。|"}
    )
    assert len(hit) == 3 and all(b["bbox"][1] >= 0.30 for b in hit)
    # 证据没有时间开头时两段完全相同的记录无法区分，不猜测
    assert not rectification._finding_hit_blocks(
        blocks, {"evidence": "|巡视病房，孕妇睡眠状态，呼吸平稳留陪 人，继续观察病情变化。|"}
    )


def test_finding_hit_blocks_merges_staggered_table_row_cells():
    blocks = [
        {"text": "2026-12-01", "bbox": [0.05, 0.200, 0.15, 0.212]},
        {"text": "36.5", "bbox": [0.20, 0.208, 0.27, 0.220]},
        {"text": "08:00", "bbox": [0.30, 0.214, 0.38, 0.226]},
        {"text": "2026-12-01", "bbox": [0.05, 0.300, 0.15, 0.312]},
        {"text": "37.2", "bbox": [0.20, 0.308, 0.27, 0.320]},
        {"text": "14:00", "bbox": [0.30, 0.314, 0.38, 0.326]},
    ]
    hit = rectification._finding_hit_blocks(blocks, {"evidence": "|2026-12-01|36.5|08:00|"})
    assert {b["text"] for b in hit} == {"2026-12-01", "36.5", "08:00"}
    assert all(b["bbox"][1] < 0.25 for b in hit)


def test_resolve_finding_signer_uses_record_signer_for_multiline_record(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        blocks = [
            {"text": "08:00", "bbox": [0.05, 0.125, 0.12, 0.140]},
            {"text": "给予阿托西班68.25mg", "bbox": [0.30, 0.125, 0.60, 0.140]},
            {"text": "静脉泵入无不良反应", "bbox": [0.30, 0.180, 0.60, 0.195]},
            {"text": "09:00", "bbox": [0.05, 0.300, 0.12, 0.315]},
            {"text": "胎心140", "bbox": [0.30, 0.300, 0.60, 0.315]},
        ]
        _case, _doc_id, created = _seed_case(
            store,
            patient="记录归属患者",
            blocks=blocks,
            findings=[
                {"severity": "中", "category": "记录规范", "title": "首条记录问题", "evidence": "给予阿托西班68.25mg 静脉泵入无不良反应"},
                {"severity": "中", "category": "记录规范", "title": "跨记录问题", "evidence": "给予阿托西班68.25mg 静脉泵入无不良反应；胎心140"},
            ],
        )
        by_title = {f["title"]: f for f in created}
        page_signers = _record_signers([("张甲", 100.0, 170.0), ("李乙", 170.0, 260.0)])
        monkeypatch.setattr(rectification, "get_page_signers", lambda *a, **kw: page_signers)
        first = rectification.resolve_finding_signer(paths, store, by_title["首条记录问题"])
        assert first["name"] == "张甲" and first["source"] == "row"
        # 证据跨两条由不同护士签名的记录：不猜测，保留待确认
        cross = rectification.resolve_finding_signer(paths, store, by_title["跨记录问题"])
        assert cross["name"] == rectification.PENDING_SIGNER and cross["source"] == rectification.SOURCE_UNLOCATED
    finally:
        store.close()


def test_update_finding_status_tracks_confirmation_time(tmp_path, monkeypatch):
    import chartproof_v8.store as store_module

    clock = {"now": "2026-12-29T09:00:00"}
    monkeypatch.setattr(store_module, "now_iso", lambda: clock["now"])
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case, doc_id, created = _seed_case(
            store,
            patient="时间测试患者",
            findings=[
                {"severity": "高", "category": "记录规范", "title": "问题一", "evidence": "证据一"},
                {"severity": "中", "category": "记录规范", "title": "问题二", "evidence": "证据二"},
            ],
        )
        first = created[0]
        # 新建的待确认问题自带生成时间
        assert first["status_updated_at"] == "2026-12-29T09:00:00" == first["created_at"]
        clock["now"] = "2026-12-29T09:10:00"
        store.update_finding_status(first["id"], "accepted")
        assert store.get_finding(first["id"])["status_updated_at"] == "2026-12-29T09:10:00"
        # 重复提交同一状态不刷新确认时间
        clock["now"] = "2026-12-29T09:20:00"
        store.update_finding_status(first["id"], "accepted")
        assert store.get_finding(first["id"])["status_updated_at"] == "2026-12-29T09:10:00"
        # 改判后重新确认，以最近一次确认时间为准
        clock["now"] = "2026-12-29T09:30:00"
        store.update_finding_status(first["id"], "pending")
        assert store.get_finding(first["id"])["status_updated_at"] == "2026-12-29T09:30:00"
        clock["now"] = "2026-12-29T09:40:00"
        store.update_finding_status(first["id"], "accepted")
        assert store.get_finding(first["id"])["status_updated_at"] == "2026-12-29T09:40:00"
        # 重新审核命中已确认问题时保留原确认时间
        run_id = store.create_audit_run(case["id"])
        clock["now"] = "2026-12-29T10:00:00"
        store.merge_findings(
            case["id"],
            run_id,
            [{"document_id": doc_id, "page": 1, "severity": "高", "category": "记录规范", "title": "问题一", "evidence": "证据一"}],
        )
        assert store.get_finding(first["id"])["status"] == "accepted"
        assert store.get_finding(first["id"])["status_updated_at"] == "2026-12-29T09:40:00"
        # 重审新增的待确认问题记录本次生成时间
        clock["now"] = "2026-12-29T10:05:00"
        merged = store.merge_findings(
            case["id"],
            run_id,
            [{"document_id": doc_id, "page": 1, "severity": "低", "category": "记录规范", "title": "新问题", "evidence": "新证据"}],
        )
        new_row = next(f for f in merged["findings"] if f["title"] == "新问题")
        assert new_row["status_updated_at"] == "2026-12-29T10:05:00"
    finally:
        store.close()


def _seed_time_order_cases(store: V8Store):
    case_a, _doc_a, findings_a = _seed_case(
        store,
        patient="患者甲",
        findings=[
            {"severity": "高", "category": "临床逻辑", "title": "甲高", "evidence": "甲高证据", "reason": "原因甲高", "suggestion": "建议甲高"},
            {"severity": "中", "category": "记录规范", "title": "甲中", "evidence": "甲中证据", "reason": "原因甲中", "suggestion": "建议甲中"},
        ],
    )
    case_b, _doc_b, findings_b = _seed_case(
        store,
        patient="患者乙",
        findings=[{"severity": "低", "category": "记录规范", "title": "乙低", "evidence": "乙低证据", "reason": "原因乙低", "suggestion": "建议乙低"}],
    )
    return case_a, case_b, {f["title"]: f for f in [*findings_a, *findings_b]}


def test_preview_orders_findings_by_case_list_order_regardless_of_confirmation_time(tmp_path, monkeypatch):
    import chartproof_v8.store as store_module

    clock = {"now": "2026-12-29T09:00:00"}
    monkeypatch.setattr(store_module, "now_iso", lambda: clock["now"])
    monkeypatch.setattr(
        rectification,
        "resolve_finding_signer",
        lambda *a, **kw: {"name": "张甲", "score": 0.95, "source": "row", "role": "row"},
    )
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        store.create_nurse("张甲")
        case_a, case_b, by_title = _seed_time_order_cases(store)
        # 病例列表按最新导入在前（case_id 倒序）：后导入的患者乙应排在患者甲前面
        listed = [c["id"] for c in store.list_cases()]
        assert listed.index(case_b["id"]) < listed.index(case_a["id"])
        # 确认时间与病例列表顺序相反：甲高最晚确认、乙低最早确认，排序仍以病例列表为准
        for title, at in (("乙低", "2026-12-29T10:00:00"), ("甲中", "2026-12-29T10:05:00"), ("甲高", "2026-12-29T10:10:00")):
            clock["now"] = at
            store.update_finding_status(by_title[title]["id"], "accepted")
        preview = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        assert len(preview["groups"]) == 1
        group = preview["groups"][0]
        # 后导入的患者乙排在前面；同一病例内严重度高在前，与确认时间无关
        assert [f["title"] for f in group["findings"]] == ["乙低", "甲高", "甲中"]
        assert [f["status_updated_at"] for f in group["findings"]] == [
            "2026-12-29T10:00:00",
            "2026-12-29T10:10:00",
            "2026-12-29T10:05:00",
        ]
        # 即使请求里的 case_ids 顺序反过来，预览仍按病例列表顺序排列
        preview2 = rectification.build_rectification_preview(paths, store, [case_b["id"], case_a["id"]])
        assert [f["title"] for f in preview2["groups"][0]["findings"]] == ["乙低", "甲高", "甲中"]
    finally:
        store.close()


def test_export_rectification_orders_by_case_list_order(tmp_path, monkeypatch):
    import chartproof_v8.store as store_module

    clock = {"now": "2026-12-29T09:00:00"}
    monkeypatch.setattr(store_module, "now_iso", lambda: clock["now"])
    monkeypatch.setattr(
        rectification,
        "resolve_finding_signer",
        lambda *a, **kw: {"name": "张甲", "score": 0.95, "source": "row", "role": "row"},
    )
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        nurse = store.create_nurse("张甲")
        case_a, case_b, by_title = _seed_time_order_cases(store)
        for title, at in (("乙低", "2026-12-29T10:00:00"), ("甲中", "2026-12-29T10:05:00"), ("甲高", "2026-12-29T10:10:00")):
            clock["now"] = at
            store.update_finding_status(by_title[title]["id"], "accepted")
        preview = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        rows = preview["groups"][0]["findings"]
        assert [f["title"] for f in rows] == ["乙低", "甲高", "甲中"]
        data, content_type, _filename = rectification.export_rectification(paths, store, "pdf", [_assign(nurse, rows)])
        assert content_type == "application/pdf"
        text = "\n".join(_pdf_pages_text(data))
        # 导出顺序与病例列表一致：后导入的患者乙在前，同一病例内高严重度在前，与确认时间无关
        assert text.index("乙低") < text.index("甲高") < text.index("甲中")
        assert "1. 乙低" in text and "2. 甲高" in text and "3. 甲中" in text
        assert text.index("病例：患者乙") < text.index("病例：患者甲")
        assert text.count("病例：患者甲") == 1 and text.count("病例：患者乙") == 1
        assert "涉及病例：2 例" in text
        # 确认时间仍逐条展示，供护士长核对
        assert "确认时间：2026-12-29 10:10" in text
        assert "确认时间：2026-12-29 10:05" in text
        assert "确认时间：2026-12-29 10:00" in text
        # 导出请求里 finding_ids 的顺序不影响结果：倒序传入仍按病例列表顺序输出
        data2, _ct2, _name2 = rectification.export_rectification(paths, store, "pdf", [_assign(nurse, list(reversed(rows)))])
        text2 = "\n".join(_pdf_pages_text(data2))
        assert text2.index("乙低") < text2.index("甲高") < text2.index("甲中")
    finally:
        store.close()


def test_store_migrates_legacy_finding_table_without_status_updated_at(tmp_path):
    import sqlite3

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        _case, _doc_id, created = _seed_case(
            store,
            patient="旧库患者",
            findings=[{"severity": "中", "category": "记录规范", "title": "旧库问题", "evidence": "旧库证据"}],
        )
        fid = created[0]["id"]
        store.update_finding_status(fid, "accepted")
    finally:
        store.close()

    # 模拟升级前的旧库：finding 表没有 status_updated_at 列，已确认问题也没有记录确认时间
    conn = sqlite3.connect(str(paths.db_path))
    try:
        conn.execute("ALTER TABLE finding DROP COLUMN status_updated_at")
        conn.commit()
        cols = {row[1] for row in conn.execute("PRAGMA table_info(finding)").fetchall()}
        assert "status_updated_at" not in cols
    finally:
        conn.close()

    reopened = V8Store(paths)
    try:
        cols = {row["name"] for row in reopened.conn.execute("PRAGMA table_info(finding)").fetchall()}
        assert "status_updated_at" in cols
        legacy = reopened.get_finding(fid)
        assert legacy["status"] == "accepted" and legacy["status_updated_at"] is None
        # 旧数据无确认时间时退回创建时间参与排序和展示
        dto = rectification._finding_dto(reopened, legacy)
        assert dto["status_updated_at"] == "" and dto["created_at"] == legacy["created_at"]
        assert rectification._finding_status_time(legacy) == legacy["created_at"]
    finally:
        reopened.close()


def test_manual_signer_assignment_persists_across_previews_renames_deletes_and_reaudit(tmp_path, monkeypatch):
    """手动指定责任人（整组或逐条）持久化到 finding.assigned_nurse_id，切页/重新预览/改名/重审均沿用，删护士或清除后回退自动识别。"""
    import sqlite3

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        zhang = store.create_nurse("张甲")
        li = store.create_nurse("李乙")
        blocks = [
            {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
            {"text": "脉搏90", "bbox": [0.10, 0.50, 0.30, 0.52]},
        ]
        case_a, doc_a, findings_a = _seed_case(
            store,
            patient="持久患者甲",
            blocks=blocks,
            findings=[
                {"severity": "高", "category": "记录规范", "title": "未识别问题一", "evidence": "胎心140"},
                {"severity": "中", "category": "记录规范", "title": "未识别问题二", "evidence": "脉搏90"},
            ],
        )
        case_b, doc_b, findings_b = _seed_case(
            store,
            patient="持久患者乙",
            blocks=[{"text": "血压120", "bbox": [0.10, 0.12, 0.30, 0.14]}],
            findings=[{"severity": "中", "category": "记录规范", "title": "已识别问题", "evidence": "血压120"}],
        )
        for f in findings_a + findings_b:
            store.update_finding_status(f["id"], "accepted")

        def fake_get_page_signers(_paths, _store, document_id, page_index, *, refresh=False, memory=None):
            if int(document_id) == int(doc_b):
                return _row_signers([("张甲", 100.0)])
            return {"row_signers": [], "bottom_signers": [], "page_width": 600.0, "page_height": 800.0}

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)

        # 初次预览：case_a 的两条问题均未识别签名
        p0 = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        assert p0["summary"]["unknown_findings"] == 2
        unknown_group = next(g for g in p0["groups"] if g["unknown"])
        stamp_before = {f["id"]: f["stamp"] for f in unknown_group["findings"]}

        # 整组指定给张甲，再把第二条单独改派给李乙
        f1_id, f2_id = findings_a[0]["id"], findings_a[1]["id"]
        store.assign_findings_nurse([f1_id, f2_id], zhang["id"])
        store.assign_findings_nurse([f2_id], li["id"])
        assert store.get_finding(f1_id)["assigned_nurse_id"] == zhang["id"]
        assert store.get_finding(f2_id)["assigned_nurse_id"] == li["id"]

        # 指纹不含人工责任人：指定后用旧预览 stamp 立即导出仍可通过校验
        export_group = {
            "name": zhang["name"],
            "roster_id": zhang["id"],
            "finding_ids": [f1_id],
            "stamps": {str(f1_id): stamp_before[f1_id]},
        }
        pdf_bytes, _ct, _fname = rectification.export_rectification(paths, store, "pdf", [export_group])
        assert pdf_bytes.startswith(b"%PDF")

        # 模拟离开页面后再次生成预览：不再恢复“未识别签名”，且与 OCR 匹配到同一护士的问题自动合并
        p1 = rectification.build_rectification_preview(paths, store, [case_a["id"], case_b["id"]])
        assert p1["summary"]["unknown_findings"] == 0
        assert p1["summary"]["unlocated_findings"] == 0
        assert p1["summary"]["unmatched_findings"] == 0
        groups = {g["signer"]: g for g in p1["groups"]}
        assert set(groups) == {"张甲", "李乙"}
        # 张甲组包含 1 条 OCR 识别 + 1 条人工指定，OCR 置信度不被人工项拉低
        zg = groups["张甲"]
        assert zg["roster_status"] == "matched" and zg["roster_id"] == zhang["id"]
        assert zg["finding_count"] == 2
        assert set(zg["match_types"]) == {"exact", "manual"}
        assert set(zg["sources"]) == {"row", "manual"}
        assert zg["confidence"] == 0.93
        assert "人工指定" in zg["match_note"]
        # 李乙组仅有 1 条人工指定问题
        lg = groups["李乙"]
        assert lg["roster_status"] == "matched" and lg["roster_id"] == li["id"]
        assert lg["finding_count"] == 1
        assert lg["match_types"] == ["manual"]
        assert lg["sources"] == ["manual"]
        assert lg["confidence"] == 0.0
        assert lg["findings"][0]["id"] == f2_id and lg["findings"][0]["assigned_nurse_id"] == li["id"]

        # 重审 merge_findings 保留人工指定责任人
        new_run = store.create_audit_run(case_a["id"])
        store.merge_findings(
            case_a["id"],
            new_run,
            [{"document_id": doc_a, "page": 1, "severity": "高", "category": "记录规范", "title": "未识别问题一", "evidence": "胎心140"}],
        )
        assert store.get_finding(f1_id)["assigned_nurse_id"] == zhang["id"]
        assert store.get_finding(f2_id)["assigned_nurse_id"] == li["id"]

        # 护士改名后，下次预览自动显示新姓名
        store.update_nurse(li["id"], name="李乙乙")
        p2 = rectification.build_rectification_preview(paths, store, [case_a["id"]])
        assert {g["signer"] for g in p2["groups"]} == {"张甲", "李乙乙"}

        # 清除手动指定后恢复自动识别（变回未识别签名）
        store.assign_findings_nurse([f2_id], None)
        assert store.get_finding(f2_id)["assigned_nurse_id"] is None
        p3 = rectification.build_rectification_preview(paths, store, [case_a["id"]])
        assert p3["summary"]["unknown_findings"] == 1

        # 删除已指定护士后，自动清理其 assigned_nurse_id，不留悬空引用
        assert store.delete_nurse(zhang["id"]) is True
        assert store.get_finding(f1_id)["assigned_nurse_id"] is None
        p4 = rectification.build_rectification_preview(paths, store, [case_a["id"]])
        assert p4["summary"]["unknown_findings"] == 2
    finally:
        store.close()

    # 兼容旧库自动迁移：缺少 assigned_nurse_id 列时自动补齐
    conn = sqlite3.connect(str(paths.db_path))
    try:
        conn.execute("ALTER TABLE finding DROP COLUMN assigned_nurse_id")
        conn.commit()
    finally:
        conn.close()
    reopened = V8Store(paths)
    try:
        cols = {row["name"] for row in reopened.conn.execute("PRAGMA table_info(finding)").fetchall()}
        assert "assigned_nurse_id" in cols
        assert reopened.get_finding(f1_id)["assigned_nurse_id"] is None
    finally:
        reopened.close()


def test_rectification_assign_api_route(tmp_path):
    """POST /api/rectification/assign 与 PATCH /api/findings/{id} 持久保存、学习别名及参数校验。"""
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    def call_json(path, payload=None, method="POST"):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        st, added = call_json("/api/nurses", {"names": ["宋铜铜", "黄蓉"]})
        assert st == 200
        song, huang = added["created"][0], added["created"][1]
        case, _doc_id, findings = _seed_case(
            app.store,
            patient="接口指定患者",
            findings=[
                {"severity": "高", "category": "记录规范", "title": "问题甲", "evidence": "证据甲"},
                {"severity": "中", "category": "记录规范", "title": "问题乙", "evidence": "证据乙"},
            ],
        )
        for f in findings:
            app.store.update_finding_status(f["id"], "accepted")
        f1, f2 = findings[0]["id"], findings[1]["id"]

        # 整组指定并同步记录别名
        st, res = call_json(
            "/api/rectification/assign",
            {"finding_ids": [f1, f2], "nurse_id": song["id"], "add_aliases": ["守铜铜"]},
        )
        assert st == 200 and res["ok"] and res["finding_ids"] == [f1, f2]
        assert "守铜铜" in res["nurse"]["aliases"]

        # 再次请求预览：已直接归到宋铜铜，不再出现“未识别签名”
        st, prev = call_json("/api/rectification/preview", {"case_ids": [case["id"]], "statuses": ["accepted"]})
        assert st == 200 and prev["summary"]["unknown_findings"] == 0
        assert len(prev["groups"]) == 1 and prev["groups"][0]["signer"] == "宋铜铜"

        # 逐条改派问题乙给黄蓉
        st, res2 = call_json("/api/rectification/assign", {"finding_ids": [f2], "nurse_id": huang["id"]})
        assert st == 200 and res2["ok"]
        st, prev2 = call_json("/api/rectification/preview", {"case_ids": [case["id"]], "statuses": ["accepted"]})
        assert {g["signer"] for g in prev2["groups"]} == {"宋铜铜", "黄蓉"}

        # 通过 PATCH /api/findings/{id} 单独清除问题乙的手动指定，不改变问题状态
        st, patched = call_json(f"/api/findings/{f2}", {"assigned_nurse_id": None}, method="PATCH")
        assert st == 200 and patched["finding"]["status"] == "accepted" and patched["finding"]["assigned_nurse_id"] is None

        # 异常参数校验
        st, _err = call_json("/api/rectification/assign", {"finding_ids": [], "nurse_id": song["id"]})
        assert st == 400
        st, _err = call_json("/api/rectification/assign", {"finding_ids": [999999], "nurse_id": song["id"]})
        assert st == 400
        st, _err = call_json("/api/rectification/assign", {"finding_ids": [f1], "nurse_id": 999999})
        assert st == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_export_rectification_validates_current_or_persisted_nurse_attribution(tmp_path, monkeypatch):
    """导出接口 /api/rectification/pdf 必须校验每条问题当前持久化/自动识别责任人，防止越权指派或旧标签页按旧分组导出。"""
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    def call_raw(path, payload=None, method="POST"):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        zhang = app.store.create_nurse("张甲")
        li = app.store.create_nurse("李乙")
        wang = app.store.create_nurse("王丙")
        case, doc_id, findings = _seed_case(
            app.store,
            patient="校验患者",
            blocks=[
                {"text": "胎心140", "bbox": [0.10, 0.12, 0.30, 0.14]},
                {"text": "脉搏90", "bbox": [0.10, 0.50, 0.30, 0.52]},
            ],
            findings=[
                {"severity": "高", "category": "记录规范", "title": "自动识别问题", "evidence": "胎心140"},
                {"severity": "中", "category": "记录规范", "title": "未识别问题", "evidence": "脉搏90"},
            ],
        )
        for f in findings:
            app.store.update_finding_status(f["id"], "accepted")
        f_auto, f_unknown = findings[0]["id"], findings[1]["id"]

        def fake_resolve(_paths, _store, finding, *, page_memory=None):
            if int(finding["id"]) == int(f_auto):
                return {"name": "张甲", "score": 0.96, "source": "row", "role": "row"}
            return {"name": rectification.UNKNOWN_SIGNER, "score": 0.0, "source": "unknown", "role": ""}

        monkeypatch.setattr(rectification, "resolve_finding_signer", fake_resolve)

        # 两个标签页同时获取初始预览：f_auto 自动归属张甲，f_unknown 为未识别签名
        st, raw = call_raw("/api/rectification/preview", {"case_ids": [case["id"]], "statuses": ["accepted"]})
        assert st == 200
        preview = json.loads(raw)
        by_id = {f["id"]: f for g in preview["groups"] for f in g["findings"]}
        auto_row, unknown_row = by_id[f_auto], by_id[f_unknown]

        # 1) 自动识别归属张甲：按张甲导出成功，但任意改投给李乙被拒绝 (400)
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(zhang, [auto_row])], "statuses": ["accepted"]})
        assert st == 200 and body.startswith(b"%PDF")
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(li, [auto_row])], "statuses": ["accepted"]})
        assert st == 400 and "责任人归属" in json.loads(body)["error"]

        # 2) 未识别问题未指定前，不能直接提交给任意名单护士导出 (400)
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(wang, [unknown_row])], "statuses": ["accepted"]})
        assert st == 400 and "责任人归属" in json.loads(body)["error"]

        # 3) 双标签页场景：标签页 A 指定 f_unknown 给李乙，标签页 B 又改派给王丙
        st, _ = call_raw("/api/rectification/assign", {"finding_ids": [f_unknown], "nurse_id": li["id"]})
        assert st == 200
        stale_tab_a_req = {"mode": "pdf", "groups": [_assign(li, [unknown_row])], "statuses": ["accepted"]}
        st, _ = call_raw("/api/rectification/assign", {"finding_ids": [f_unknown], "nurse_id": wang["id"]})
        assert st == 200
        # 旧标签页 A 按旧归属（李乙）导出被拦截 (400)
        st, body = call_raw("/api/rectification/pdf", stale_tab_a_req)
        assert st == 400 and "责任人归属" in json.loads(body)["error"]
        # 新标签页 B 按最新持久化归属（王丙）导出成功 (200)
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(wang, [unknown_row])], "statuses": ["accepted"]})
        assert st == 200 and body.startswith(b"%PDF")

        # 4) 自动识别问题被人工改派给李乙后，旧标签页按自动识别归属（张甲）导出也被拦截 (400)
        st, _ = call_raw("/api/rectification/assign", {"finding_ids": [f_auto], "nurse_id": li["id"]})
        assert st == 200
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(zhang, [auto_row])], "statuses": ["accepted"]})
        assert st == 400 and "责任人归属" in json.loads(body)["error"]
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(li, [auto_row])], "statuses": ["accepted"]})
        assert st == 200 and body.startswith(b"%PDF")

        # 5) 清除人工指定后，旧人工归属（李乙 / 王丙）导出被拦截，f_auto 恢复允许按张甲导出
        st, _ = call_raw("/api/rectification/assign", {"finding_ids": [f_auto, f_unknown], "nurse_id": None})
        assert st == 200
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(li, [auto_row])], "statuses": ["accepted"]})
        assert st == 400 and "责任人归属" in json.loads(body)["error"]
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(wang, [unknown_row])], "statuses": ["accepted"]})
        assert st == 400 and "责任人归属" in json.loads(body)["error"]
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [_assign(zhang, [auto_row])], "statuses": ["accepted"]})
        assert st == 200 and body.startswith(b"%PDF")

        # 6) 非法 roster_id / finding_ids 返回 400 而非 500
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [{"name": "张甲", "roster_id": "bad", "finding_ids": [f_auto], "stamps": {}}]})
        assert st == 400
        st, body = call_raw("/api/rectification/pdf", {"mode": "pdf", "groups": [{"name": "张甲", "roster_id": zhang["id"], "finding_ids": "bad", "stamps": {}}]})
        assert st == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_rectification_export_tracking_partial_reaudit_and_manual_api(tmp_path, monkeypatch):
    """导出 PDF/ZIP/合并后持久化问题导出时间，支持部分导出识别、同预览连续导出、重审/沿用保留、旧库迁移及手动标记接口。"""
    import sqlite3
    import threading
    import urllib.error
    import urllib.request

    from chartproof_v8.server import V8App, create_server

    paths = V8Paths(data_dir=tmp_path / "data")
    app = V8App(paths)
    store = app.store
    zhang = store.create_nurse("张甲")
    li = store.create_nurse("李乙")

    c1 = store.create_case({"patient_name": "导出病例甲", "inpatient_no": "EXP01"})["id"]
    d1 = store.add_document(
        c1, title="待产记录", doc_type="DC", original_name="a.pdf", stored_path="originals/a.pdf",
        page_count=1, parse_note="", pages=[{"page_index": 1, "text": "08:00 胎心140\n09:00 宫缩规律", "blocks": []}],
    )
    r1 = store.replace_findings(c1, store.create_audit_run(c1), [
        {"title": "缺胎心复测", "document_id": d1, "severity": "中", "page": 1, "evidence": "08:00 胎心140", "reason": "r1"},
        {"title": "缺宫缩频次", "document_id": d1, "severity": "中", "page": 1, "evidence": "09:00 宫缩规律", "reason": "r2"},
        {"title": "待确认条目", "document_id": d1, "severity": "低", "page": 1, "evidence": "09:00 宫缩规律", "reason": "r3"},
    ])
    f1_a, f1_b, _f1_pending = r1[0]["id"], r1[1]["id"], r1[2]["id"]
    store.update_finding_status(f1_a, "accepted")
    store.update_finding_status(f1_b, "accepted")
    store.assign_findings_nurse([f1_a], zhang["id"])
    store.assign_findings_nurse([f1_b], li["id"])

    c2 = store.create_case({"patient_name": "导出病例乙", "inpatient_no": "EXP02"})["id"]
    d2 = store.add_document(
        c2, title="待产记录", doc_type="DC", original_name="b.pdf", stored_path="originals/b.pdf",
        page_count=1, parse_note="", pages=[{"page_index": 1, "text": "10:00 血压120/80", "blocks": []}],
    )
    r2 = store.replace_findings(c2, store.create_audit_run(c2), [
        {"title": "缺血压复评", "document_id": d2, "severity": "中", "page": 1, "evidence": "10:00 血压120/80", "reason": "r4"},
    ])
    f2_a = r2[0]["id"]
    store.update_finding_status(f2_a, "accepted")
    store.assign_findings_nurse([f2_a], zhang["id"])

    monkeypatch.setattr(rectification, "get_page_signers", lambda *a, **k: {"row_signers": [], "bottom_signers": []})

    server = create_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def call_raw(path: str, payload: dict):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        # 初始状态均为未导出
        st1 = store.case_stats(c1)
        assert st1["findings_accepted"] == 2 and st1["findings_accepted_exported"] == 0 and st1["rectification_exported_at"] == ""

        preview = rectification.build_rectification_preview(paths, store, [c1], ["accepted"])
        g_zhang = next(g for g in preview["groups"] if g["roster_id"] == zhang["id"])
        g_li = next(g for g in preview["groups"] if g["roster_id"] == li["id"])
        assert g_zhang["findings"][0]["rectification_exported_at"] == ""

        # 导出失败（错误指纹）不得误标已导出
        st, _ = call_raw("/api/rectification/pdf", {
            "mode": "pdf",
            "groups": [{"name": "张甲", "roster_id": zhang["id"], "finding_ids": [f1_a], "stamps": {str(f1_a): "bad"}}],
            "statuses": ["accepted"],
        })
        assert st == 400
        assert store.case_stats(c1)["findings_accepted_exported"] == 0

        # 1) 仅导出张甲单份 PDF -> 病例 1 为部分已导出（1/2）
        req_zhang = {
            "mode": "pdf",
            "groups": [{
                "name": "张甲", "roster_id": zhang["id"],
                "finding_ids": [f1_a], "stamps": {str(f1_a): g_zhang["findings"][0]["stamp"]},
            }],
            "statuses": ["accepted"],
        }
        st, body = call_raw("/api/rectification/pdf", req_zhang)
        assert st == 200 and body.startswith(b"%PDF")
        st1 = store.case_stats(c1)
        assert st1["findings_accepted"] == 2 and st1["findings_accepted_exported"] == 1
        assert st1["findings_pending_exported"] == 0 and st1["rectification_exported_at"]
        assert st1["rectification_exported_at_by_status"]["accepted"]
        assert st1["rectification_exported_at_by_status"]["pending"] == ""
        assert store.get_finding(f1_a)["rectification_exported_at"]
        assert store.get_finding(f1_b)["rectification_exported_at"] == ""

        # 1b) 部分已导出病例启用 unexported_only=True 预览：自动跳过已导出的张甲，仅纳入未导出的李乙
        st, body = call_raw("/api/rectification/preview", {
            "case_ids": [c1], "statuses": ["accepted"], "unexported_only": True,
        })
        partial_preview = json.loads(body)
        assert st == 200 and partial_preview["unexported_only"] is True
        assert partial_preview["summary"]["finding_count"] == 1
        assert partial_preview["summary"]["skipped_exported_findings"] == 1
        assert [g["signer"] for g in partial_preview["groups"]] == ["李乙"]
        assert [f["id"] for f in partial_preview["groups"][0]["findings"]] == [f1_b]

        # 2) 使用同一预览继续导出李乙 PDF（stamp 不因导出时间变化而失效）-> 病例 1 全部导出（2/2）
        req_li = {
            "mode": "pdf",
            "groups": [{
                "name": "李乙", "roster_id": li["id"],
                "finding_ids": [f1_b], "stamps": {str(f1_b): g_li["findings"][0]["stamp"]},
            }],
            "statuses": ["accepted"],
        }
        st, body = call_raw("/api/rectification/pdf", req_li)
        assert st == 200 and body.startswith(b"%PDF")
        st1 = store.case_stats(c1)
        assert st1["findings_accepted"] == 2 and st1["findings_accepted_exported"] == 2
        # 全部导出后再用 unexported_only=True 预览：跳过全部 2 条，不再重复导出
        st, body = call_raw("/api/rectification/preview", {
            "case_ids": [c1], "statuses": ["accepted"], "unexported_only": True,
        })
        all_skipped = json.loads(body)
        assert st == 200 and all_skipped["groups"] == []
        assert all_skipped["summary"]["finding_count"] == 0
        assert all_skipped["summary"]["skipped_exported_findings"] == 2
        # 同一预览可重复导出（如先 ZIP 再合并 PDF 或补打）
        st, body = call_raw("/api/rectification/pdf", req_zhang)
        assert st == 200 and body.startswith(b"%PDF")

        # 3) 重审保留已确认问题的导出时间，新增问题保持未导出；沿用上次结论也保留原导出时间
        merged = store.merge_findings(c1, store.create_audit_run(c1), [
            {"title": "缺胎心复测", "document_id": d1, "severity": "中", "page": 1, "evidence": "08:00 胎心140", "reason": "r1"},
            {"title": "缺少宫缩频次记录", "document_id": d1, "severity": "中", "page": 1, "evidence": "09:00 宫缩规律", "reason": "r2 补充"},
            {"title": "新增未导出问题", "document_id": d1, "severity": "中", "page": 1, "evidence": "09:00 宫缩规律", "reason": "全新问题"},
        ])
        assert store.get_finding(f1_a)["rectification_exported_at"]
        new_row = next(r for r in merged["findings"] if r["title"] == "新增未导出问题")
        assert new_row["rectification_exported_at"] == ""
        sim_row = next(r for r in merged["findings"] if r["title"] == "缺少宫缩频次记录")
        if sim_row.get("similar_finding_id") == f1_b or sim_row.get("candidate_finding_id") == f1_b:
            store.adopt_prior_decisions(c1, [sim_row["id"]])
            assert store.get_finding(f1_b)["rectification_exported_at"]
        # 确认新增问题后，病例 1 变为 2/3 部分已导出，重新回到未导出队列
        store.update_finding_status(new_row["id"], "accepted")
        st1 = store.case_stats(c1)
        assert st1["findings_accepted"] == 3 and st1["findings_accepted_exported"] == 2

        # 4) 手动标记与重置接口 /api/rectification/export-status（含直接返回最新 cases 与按状态范围重置）
        st, body = call_raw("/api/rectification/export-status", {"case_ids": [c2], "exported": True, "statuses": ["accepted"]})
        payload_mark = json.loads(body)
        assert st == 200 and payload_mark["updated_findings"] == 1 and isinstance(payload_mark.get("cases"), list)
        assert store.case_stats(c2)["findings_accepted_exported"] == 1
        # 给 c1 的待确认问题也打上导出标记，验证按 statuses=["accepted"] 重置不会误清待确认的导出记录
        st, _ = call_raw("/api/rectification/export-status", {"case_ids": [c1], "exported": True, "statuses": ["pending"]})
        assert st == 200 and store.case_stats(c1)["findings_pending_exported"] == 1
        st, body = call_raw("/api/rectification/export-status", {"case_ids": [c1], "exported": False, "statuses": ["accepted"]})
        assert st == 200 and json.loads(body)["updated_findings"] == 2
        st1_after = store.case_stats(c1)
        assert st1_after["findings_accepted_exported"] == 0
        assert st1_after["findings_pending_exported"] == 1
        assert st1_after["rectification_exported_at_by_status"]["accepted"] == ""
        assert st1_after["rectification_exported_at_by_status"]["pending"]
        # 不传 statuses 时清空全状态导出记录
        st, body = call_raw("/api/rectification/export-status", {"case_ids": [c2], "exported": False})
        payload_reset = json.loads(body)
        assert st == 200 and payload_reset["updated_findings"] == 1 and isinstance(payload_reset.get("cases"), list)
        assert store.case_stats(c2)["findings_accepted_exported"] == 0 and store.case_stats(c2)["rectification_exported_at"] == ""
        # 非法参数校验
        assert call_raw("/api/rectification/export-status", {"case_ids": [c2]})[0] == 400
        assert call_raw("/api/rectification/export-status", {"case_ids": [], "exported": True})[0] == 400
        assert call_raw("/api/rectification/export-status", {"case_ids": [c2], "exported": True, "statuses": []})[0] == 400
        assert call_raw("/api/rectification/export-status", {"case_ids": [c2], "exported": False, "statuses": []})[0] == 400
        assert call_raw("/api/rectification/export-status", {"case_ids": [999999], "exported": True})[0] == 404

        # 5) 合并 PDF 同样会标记导出时间
        p2 = rectification.build_rectification_preview(paths, store, [c2], ["accepted"])
        g2 = p2["groups"][0]
        st, body = call_raw("/api/rectification/pdf", {
            "mode": "combined",
            "groups": [{"name": g2["signer"], "roster_id": g2["roster_id"], "finding_ids": [f2_a], "stamps": {str(f2_a): g2["findings"][0]["stamp"]}}],
            "statuses": ["accepted"],
        })
        assert st == 200 and body.startswith(b"%PDF")
        assert store.case_stats(c2)["findings_accepted_exported"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()

    # 6) 兼容旧库自动迁移：缺少 rectification_exported_at 列时自动补齐
    with sqlite3.connect(str(paths.db_path)) as conn:
        conn.execute("ALTER TABLE finding DROP COLUMN rectification_exported_at")
        conn.commit()
    reopened = V8Store(paths)
    try:
        cols = {row["name"] for row in reopened.conn.execute("PRAGMA table_info(finding)").fetchall()}
        assert "rectification_exported_at" in cols
        assert reopened.case_stats(c2)["findings_accepted_exported"] == 0
    finally:
        reopened.close()
