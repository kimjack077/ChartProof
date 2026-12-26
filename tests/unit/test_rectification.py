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

        # 人工指定护士后可以正常导出
        group = _assign(nurse, pending["findings"])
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


def _assign(nurse, rows):
    return {
        "name": nurse["name"], "roster_id": nurse["id"], "finding_ids": [f["id"] for f in rows],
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
        groups = [_assign(zhang, rows_a), _assign(li, rows_b)]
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
            [_assign(store.create_nurse("张三"), _accepted_preview_rows(paths, store, findings))],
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
