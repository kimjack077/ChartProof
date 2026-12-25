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
            return _row_signers([("张甲", 100.0), ("李乙", 300.0)])

        monkeypatch.setattr(rectification, "get_page_signers", fake_get_page_signers)
        first = rectification.resolve_finding_signer(paths, store, by_title["胎心记录问题"])
        second = rectification.resolve_finding_signer(paths, store, by_title["宫缩记录问题"])
        # 归一化 y=0.13 -> 104pt 命中第一行签名；y=0.51 -> 408pt 命中第二行签名
        assert first["name"] == "张甲" and first["source"] == "row"
        assert second["name"] == "李乙" and second["source"] == "row"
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
        assert any("未识别" in w for w in with_unknown["warnings"])

        with pytest.raises(ValueError):
            rectification.build_rectification_preview(paths, store, [])
    finally:
        store.close()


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
        groups = [
            {"name": "张三", "finding_ids": [f["id"] for f in findings_a]},
            {"name": "李四", "finding_ids": [f["id"] for f in findings_b]},
        ]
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
            [{"name": "张三", "finding_ids": [findings_a[0]["id"]]}, {"name": " 张三 ", "finding_ids": [findings_a[1]["id"]]}],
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
            rectification.export_rectification(paths, store, "pdf", [{"name": "张三", "finding_ids": [999999]}])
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
            [{"name": "张三", "finding_ids": [f["id"] for f in findings]}],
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

    def call_raw(path, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    try:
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
        assert status == 200 and body.startswith(b"%PDF")
        assert headers.get("Content-Type", "").startswith("application/pdf")
        disposition = headers.get("Content-Disposition", "")
        assert "filename*=UTF-8''" in disposition
        decoded = urllib.parse.unquote(disposition.split("filename*=UTF-8''", 1)[1])
        assert decoded == "整改通知单_张三.pdf"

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
