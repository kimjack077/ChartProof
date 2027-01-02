"""ChartProof V8（本地知识库 + 大语言模型 Web MVP）核心单元测试，全部自造数据。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chartproof_v8.audit import apply_feedback_draft, auto_import_pdf, generate_feedback_draft, import_pdf_bytes, run_audit
from chartproof_v8.config import V8Paths, build_providers
from chartproof_v8.llm import LlmCancelled, LlmClient, LlmError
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


def _make_table_pdf(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    """生成带网格线的表格 PDF（用于测试表格转 Markdown）。"""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(TTFont("SimHei", str(FONT_PATH)))
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    x0, top = 40, height - 80
    col_w = (width - 80) / max(len(headers), 1)
    row_h = 26
    for r_i, row in enumerate([headers, *rows]):
        for c_i in range(len(headers)):
            val = str(row[c_i]) if c_i < len(row) and row[c_i] is not None else ""
            x = x0 + c_i * col_w
            y = top - r_i * row_h
            c.rect(x, y - row_h, col_w, row_h)
            if val:
                c.setFont("SimHei", 8)
                c.drawString(x + 1.5, y - row_h + 8, val)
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
        assert len(kb) == 103  # 95 条台账 + 8 条系统补充规则
        assert {s["id"] for s in skills} >= {"skill-general", "skill-BZ", "skill-CC", "skill-FM", "skill-TW"}
        kb_ids = {e["id"] for e in kb}
        assert {"QS-01", "QS-51", "QS-95", "QS-96", "QS-103"} <= kb_ids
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
def test_v8_case_stats_tracks_high_severity_pending(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "风险分类患者"})
        doc_id = store.add_document(
            case["id"], title="待产记录", doc_type="DC", original_name="risk.pdf", stored_path="risk.pdf",
            page_count=1, parse_note="",
            pages=[{"page_index": 1, "text": "2026-12-20 08:00 胎心140", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        run_id = store.create_audit_run(case["id"])
        findings = store.replace_findings(case["id"], run_id, [
            {"severity": "高", "category": "临床逻辑", "title": "高危问题", "evidence": "胎心140", "reason": "r", "document_id": doc_id, "page": 1},
            {"severity": "中", "category": "术语规范", "title": "中危问题", "evidence": "胎心140", "reason": "r", "document_id": doc_id, "page": 1},
        ])
        stats = store.case_stats(case["id"])
        assert stats["findings_high"] == 1 and stats["findings_high_pending"] == 1 and stats["findings_pending"] == 2
        high = next(f for f in findings if f["severity"] == "高")
        store.update_finding_status(high["id"], "accepted")
        stats2 = store.case_stats(case["id"])
        assert stats2["findings_high"] == 1 and stats2["findings_high_pending"] == 0 and stats2["findings_pending"] == 1
        store.update_finding_status(next(f["id"] for f in findings if f["severity"] == "中"), "dismissed")
        stats3 = store.case_stats(case["id"])
        assert stats3["findings_pending"] == 0 and stats3["findings_high_pending"] == 0
        store.finish_audit_run(run_id, status="ok", model="fake")
        assert store.case_stats(case["id"])["last_audit_at"]
    finally:
        store.close()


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


@needs_cn_font
def test_v8_pdf_tables_converted_to_markdown_for_llm(tmp_path):
    """PDF 表格转 Markdown：传给大模型的摘要含列名与逐行数值，能纠正“备注写了用药但剂量滴数在其它列”的误判。"""
    from chartproof_v8.timeline import DocPacket, build_case_digest

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "表格测试", "inpatient_no": "TB001", "admission_date": "2026-12-18"})
        pdf = tmp_path / "催产引产.pdf"
        _make_table_pdf(
            pdf,
            ["日期", "时间", "剂量(单位)", "滴数(滴/分)", "胎心(次/分)", "备注"],
            [
                ["2026-12-18", "11:00", "2.5", "8", "143", "遵医嘱静滴催产素。"],
                ["2026-12-18", "11:20", "2.5", "16", "146", ""],
            ],
        )
        doc = import_pdf_bytes(paths, store, case["id"], "催产引产.pdf", pdf.read_bytes())
        assert "已生成 Markdown" in doc["parse_note"]
        page_text = store.document_page_texts(doc["id"])[0][1]
        assert "|日期|时间|剂量(单位)|滴数(滴/分)|胎心(次/分)|备注|" in page_text
        assert "|2026-12-18|11:00|2.5|8|143|遵医嘱静滴催产素。|" in page_text

        digest = build_case_digest([DocPacket("CY", "催产引产", store.document_page_texts(doc["id"]))])
        joined = "\n".join(digest.timeline_lines)
        assert "剂量(单位)=2.5" in joined and "滴数(滴/分)=8" in joined and "备注=遵医嘱静滴催产素。" in joined
        prompt_text = digest.to_prompt_text()
        assert "|剂量(单位)|滴数(滴/分)|" in prompt_text

        fake = FakeClient({"findings": []})
        run_audit(paths, store, fake, case["id"])
        sent = fake.prompts[0]
        assert "剂量(单位)=2.5" in sent and "滴数(滴/分)=8" in sent
        assert "|剂量(单位)|滴数(滴/分)|" in sent
        assert "不得只看备注列就判定缺失" in sent

        # 旧版已入库的纯文本页：审核时懒升级为 Markdown 表格，无需重新上传
        store.update_document_pages_and_note(doc["id"], [(1, "2026-12-18 11:00 2.5 143 未破 遵医嘱静滴催产素。")], parse_note="")
        fake2 = FakeClient({"findings": []})
        run_audit(paths, store, fake2, case["id"])
        assert "剂量(单位)=2.5" in fake2.prompts[0] and "滴数(滴/分)=8" in fake2.prompts[0]
        assert "已生成 Markdown" in (store.get_document(doc["id"]) or {})["parse_note"]
    finally:
        store.close()


def test_pdf_table_markdown_merges_group_header_and_wrapped_rows():
    from chartproof_v8.pdf import table_rows_to_markdown

    md = table_rows_to_markdown(
        [
            ["日期", "时间", "入量", "", "病情变化及护理记录", "签字"],
            ["", "", "项目", "实入", "体温℃", ""],
            ["2026.1 1.28", "17:30", "盐水", "100", "患者神志清，", ""],
            ["", "", "", "", "病情稳定。", ""],
        ]
    )
    # 解析器不得把合成的“本页全空列”提示句写入原文文本层，同时必须保留真实存在的空列表头与空单元格
    assert "本页全空列" not in md
    assert "|日期|时间|入量-项目|入量-实入|病情变化及护理记录-体温℃|签字|" in md
    # 窄日期列折行的“2026.1 / 1.28”必须还原成完整日期，否则会被时间线当成 1 月 28 日
    assert "|2026.11.28|17:30|盐水|100|患者神志清， 病情稳定。| |" in md


def test_v8_skips_retracted_and_no_change_findings(tmp_path):
    """模型核实后写明“此条不成立/予以撤回/无需修改”的条目不能进入问题清单，并清理历史遗留。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "撤回测试", "inpatient_no": "R001"})
        store.add_document(
            case["id"],
            title="分娩记录",
            doc_type="FM",
            original_name="分娩记录.pdf",
            stored_path="originals/fm.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "第一产程：6时34分 总产程：7时49分 穿刺处辅料干燥", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        # 数据库里已存在的“撤回”问题（历史遗留）
        run_id = store.create_audit_run(case["id"])
        store.replace_findings(
            case["id"],
            run_id,
            [{"severity": "中", "category": "记录缺失", "title": "历史错误：总产程不符", "document_title": "分娩记录", "document_id": None, "page": 1, "evidence": "总产程：7时49分", "reason": "此条不成立，予以撤回。", "suggestion": "无需修改。", "evidence_verified": True}],
        )
        fake = FakeClient(
            {
                "findings": [
                    {"severity": "中", "category": "记录缺失", "title": "分娩记录总产程与各产程时限计算不符", "document_title": "分娩记录", "page": 1, "evidence": "总产程：7时49分", "reason": "三段相加与总产程一致；此条不成立，予以撤回。", "suggestion": "无需修改。", "rule_ref": ""},
                    {"severity": "中", "category": "术语规范", "title": "辅料应为敷料", "document_title": "分娩记录", "page": 1, "evidence": "穿刺处辅料干燥", "reason": "错别字", "suggestion": "改为敷料", "rule_ref": "skill-FM"},
                ]
            }
        )
        res = run_audit(paths, store, fake, case["id"])
        rows = store.list_findings(case["id"])
        assert [f["title"] for f in rows] == ["辅料应为敷料"]
        assert res["findings_count"] == 1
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


def test_v8_default_cloud_providers_and_key_config(tmp_path):
    """默认云端模型清单随包提供且不含密钥；用户填写/清除/恢复 API Key 与自定义模型配置。"""
    from chartproof_v8 import config as v8config

    paths = _new_paths(tmp_path)
    paths.ensure_dirs()
    default_raw = json.loads(v8config.DEFAULT_LLM_DEFAULTS.read_text(encoding="utf-8"))
    assert [p["model"] for p in default_raw["providers"]] == ["deepseek-flash", "DeepSeek-V4.1-Flash", "deepseek-v4-1-flash-1214"]
    assert all(not p.get("api_key") for p in default_raw["providers"])
    configs = v8config.provider_configs(paths)
    assert [c["key"] for c in configs] == ["primary", "fallback", "backup"]
    assert all(c["has_key"] is False for c in configs)
    assert v8config.provider_config_source(paths) == "default"

    # 上级密钥文件存在时：本机填写的密钥优先；空字符串可清除并屏蔽上级同名密钥
    parent_key = tmp_path / "config" / "llm.key"
    parent_key.parent.mkdir(parents=True, exist_ok=True)
    parent_key.write_text(json.dumps({"primary": "parent-key", "fallback": "parent-fallback"}), encoding="utf-8")
    assert [c["has_key"] for c in v8config.provider_configs(paths)] == [True, True, False]
    v8config.save_api_keys(paths, {"backup": "backup-key"}, ["primary"])
    assert [c["has_key"] for c in v8config.provider_configs(paths)] == [False, True, True]
    providers = v8config.build_providers(paths)
    assert [p["key"] for p in providers] == ["fallback", "backup"]
    assert providers[1]["api_key"] == "backup-key"
    local_keys = json.loads((paths.config_dir / "llm.key").read_text(encoding="utf-8"))
    assert local_keys == {"backup": "backup-key", "primary": ""}

    # 保存自定义模型清单（不含密钥）与密钥；来源变为 custom
    v8config.save_provider_configs(
        paths,
        [
            {"key": "primary", "name": "SenseNova（商汤）", "base_url": "https://token.sensenova.cn/v1/", "model": "sensenova-6.9-flash"},
            {"key": "custom-1", "name": "本地测试模型", "base_url": "http://127.0.0.1:3425/v1", "model": "group/deepseek-glm"},
        ],
    )
    v8config.save_api_keys(paths, {"primary": "new-primary-key", "custom-1": "magpie"}, [])
    configs = v8config.provider_configs(paths)
    assert [c["key"] for c in configs] == ["primary", "custom-1"]
    assert [c["has_key"] for c in configs] == [True, True]
    assert configs[0]["base_url"] == "https://token.sensenova.cn/v1"
    assert v8config.provider_config_source(paths) == "custom"
    raw_saved = (paths.config_dir / "llm_defaults.json").read_text(encoding="utf-8")
    assert "new-primary-key" not in raw_saved and "magpie" not in raw_saved
    providers = v8config.build_providers(paths)
    assert [p["model"] for p in providers] == ["sensenova-6.9-flash", "group/deepseek-glm"]
    assert providers[0]["api_key"] == "new-primary-key"
    v8config.reset_provider_configs(paths)
    assert v8config.provider_config_source(paths) == "default"
    configs = v8config.provider_configs(paths)
    assert [c["key"] for c in configs] == ["primary", "fallback", "backup"]
    # 恢复默认后，原自定义 primary 模型与默认 primary 模型不同，旧密钥不再套用到默认商汤模型
    assert [c["has_key"] for c in configs] == [False, True, True]
    assert all(p["key"] != "primary" for p in v8config.build_providers(paths))
    with pytest.raises(ValueError):
        v8config.save_provider_configs(paths, [])
    with pytest.raises(ValueError):
        v8config.save_provider_configs(paths, [{"key": "x", "name": "坏配置", "base_url": "ftp://x", "model": "m"}])

    # 旧版设置文件（无 settings_version 且 max_tokens=旧默认 6000）升级到新默认 131072；v2 的旧默认 32768 同样升级
    paths.settings_file.write_text(json.dumps({"llm_enabled": True, "timeout": 60, "max_tokens": 6000}), encoding="utf-8")
    loaded = v8config.load_settings(paths)
    assert loaded["max_tokens"] == 131072 and loaded["timeout"] == 60 and loaded["settings_version"] == 3
    paths.settings_file.write_text(json.dumps({"settings_version": 2, "llm_enabled": True, "timeout": 60, "max_tokens": 32768}), encoding="utf-8")
    assert v8config.load_settings(paths)["max_tokens"] == 131072
    # 用户在新版（v3）明确保存的自定义值（含调小）保留
    v8config.save_settings(paths, {"max_tokens": 8000})
    assert v8config.load_settings(paths)["max_tokens"] == 8000
    paths.settings_file.write_text(json.dumps({"settings_version": 3, "llm_enabled": True, "timeout": 60, "max_tokens": 32768}), encoding="utf-8")
    assert v8config.load_settings(paths)["max_tokens"] == 32768


def test_v8_web_llm_provider_config_api(tmp_path):
    paths = _new_paths(tmp_path)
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
        status, settings = call("/api/settings")
        assert status == 200 and settings["provider_source"] == "default"
        configs = settings["all_provider_configs"]
        assert [c["key"] for c in configs] == ["primary", "fallback", "backup"]
        assert all(c["has_key"] is False for c in configs)
        assert "api_key" not in json.dumps(settings, ensure_ascii=False)
        assert "sk-secret-test-123" not in json.dumps(settings, ensure_ascii=False)

        # 只在页面填写一个可用模型的 API Key，响应不能回传明文
        status, res = call("/api/llm/providers", "PUT", {"keys": {"primary": "sk-secret-test-123"}})
        assert status == 200 and res["ok"]
        assert "sk-secret-test-123" not in json.dumps(res, ensure_ascii=False)
        assert [c["has_key"] for c in res["settings"]["all_provider_configs"]] == [True, False, False]

        # 自定义模型 + 密钥一起保存
        status, res = call(
            "/api/llm/providers",
            "PUT",
            {
                "providers": [
                    {"key": "primary", "name": "SenseNova（商汤）", "base_url": "https://token.sensenova.cn/v1", "model": "sensenova-6.9-flash"},
                    {"key": "custom-1", "name": "本地模型", "base_url": "http://127.0.0.1:3425/v1", "model": "group/deepseek-glm"},
                ],
                "keys": {"custom-1": "magpie"},
            },
        )
        assert status == 200 and res["settings"]["provider_source"] == "custom"
        assert [c["key"] for c in res["settings"]["all_provider_configs"]] == ["primary", "custom-1"]
        # primary 的模型已从 deepseek-flash 改为 sensenova-6.9-flash，旧密钥不再复用；custom-1 新填密钥生效
        assert [c["has_key"] for c in res["settings"]["all_provider_configs"]] == [False, True]
        body_text = json.dumps(res, ensure_ascii=False)
        assert "magpie" not in body_text and "sk-secret-test-123" not in body_text

        # 清除某个模型的密钥
        status, res = call("/api/llm/providers", "PUT", {"clear_keys": ["primary"]})
        assert status == 200
        assert [c["has_key"] for c in res["settings"]["all_provider_configs"]] == [False, True]

        # 恢复内置默认云端模型
        status, res = call("/api/llm/providers", "PUT", {"reset_providers": True})
        assert status == 200 and res["settings"]["provider_source"] == "default"
        assert [c["key"] for c in res["settings"]["all_provider_configs"]] == ["primary", "fallback", "backup"]

        # 非法模型配置返回明确 400 错误
        status, err = call("/api/llm/providers", "PUT", {"providers": [{"key": "bad", "name": "坏", "base_url": "ftp://x/v1", "model": "m"}]})
        assert status == 400 and "Base URL" in err["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_v8_extract_identity_department_without_colon_and_later_pages():
    from chartproof_v8.audit import _extract_identity

    info = _extract_identity([{"text": "姓名：张三 病案号：A1001 科室 产房 床号：待06"}])
    assert info["patient_name"] == "张三" and info["inpatient_no"] == "A1001"
    assert info["department"] == "产房" and info["bed_no"] == "待06"
    # 前两页无表头时扩大扫描后续页面
    info2 = _extract_identity([{"text": "封面"}, {"text": "目录"}, {"text": "姓名：李四 病案号：B2002 科室 产科"}])
    assert info2["patient_name"] == "李四" and info2["inpatient_no"] == "B2002" and info2["department"] == "产科"


def test_v8_deidentify_preserves_date_format_and_vitamin_d3():
    from chartproof_v8.deidentify import Deidentifier

    session = Deidentifier(enabled=True, shift_dates=True).create_session(admission_date="2026-11-28")
    raw = "2026年11月29日 08:00 胎心140；补充维生素D3 400IU；2026-12-01 复查。"
    masked = session.mask(raw)
    assert "2026年11月29日" not in masked and "2026-12-01" not in masked
    assert "维生素D3" in masked and "【D1】 08:00" in masked
    restored = session.restore("【D1】 08:00 胎心140；补充维生素D3 400IU；【D3】 复查")
    assert "2026年11月29日 08:00 胎心140" in restored
    assert "维生素D3" in restored and "维生素2026" not in restored
    assert "2026-12-01 复查" in restored
    assert session.restore(masked) == raw

    # HIS 逐字空格姓名：脱敏后还原应保留原文空格写法，便于与 PDF 证据匹配
    spaced = Deidentifier(enabled=True, shift_dates=True).create_session(identities=[{"patient_name": "唐晓岚"}])
    spaced_masked = spaced.mask("患者唐 晓 岚今日入院，唐晓岚家属陪同")
    assert "唐 晓 岚" not in spaced_masked and "唐晓岚" not in spaced_masked
    restored_spaced = spaced.restore(spaced_masked)
    assert "唐 晓 岚" in restored_spaced and "家属陪同" in restored_spaced


def test_v8_retract_detection_and_purge_scope(tmp_path):
    from chartproof_v8.audit import _is_retracted_finding, _purge_retracted_findings

    # 包含“已撤回 / 作废处理”但属于真实质控问题的文本不能被误判为模型撤回
    assert not _is_retracted_finding("医嘱已撤回但未补记", "作废处理单未归档", "请补充记录")
    assert not _is_retracted_finding("维生素D3记录缺失", "已撤回的医嘱未记录原因", "")
    assert _is_retracted_finding("问题", "经核实此条不成立，予以撤回", "")

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "清理范围测试"})
        doc1 = store.add_document(case["id"], title="待产记录", doc_type="DC", original_name="a.pdf", stored_path="originals/a.pdf", page_count=1, parse_note="", pages=[{"page_index": 1, "text": "记录一", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}])
        doc2 = store.add_document(case["id"], title="生命体征记录单", doc_type="TZ", original_name="b.pdf", stored_path="originals/b.pdf", page_count=1, parse_note="", pages=[{"page_index": 1, "text": "记录二", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}])
        run_id = store.create_audit_run(case["id"])
        store.replace_findings(
            case["id"],
            run_id,
            [
                {"title": "应清理的旧问题", "reason": "此条不成立，予以撤回", "document_id": doc1, "document_title": "待产记录", "page": 1},
                {"title": "真实问题医嘱已撤回但未补记", "reason": "已撤回医嘱缺少补记记录", "document_id": doc1, "document_title": "待产记录", "page": 1},
                {"title": "另一文书问题", "reason": "此条不成立，予以撤回", "document_id": doc2, "document_title": "生命体征记录单", "page": 1},
            ],
        )
        assert _purge_retracted_findings(store, case["id"], document_id=doc1) == 1
        left = store.list_findings(case["id"])
        assert [f["title"] for f in left] == ["真实问题医嘱已撤回但未补记", "另一文书问题"]
        assert _purge_retracted_findings(store, case["id"], document_id=doc2) == 1
        assert [f["title"] for f in store.list_findings(case["id"])] == ["真实问题医嘱已撤回但未补记"]
    finally:
        store.close()


def test_v8_full_audit_includes_all_pages_and_configured_max_tokens(tmp_path):
    class CaptureClient:
        settings = {"mask": True, "shift_dates": True, "max_tokens": 48000}

        def __init__(self):
            self.prompt = ""
            self.kwargs = {}

        def complete(self, prompt, **kwargs):
            self.prompt = prompt
            self.kwargs = kwargs
            return {
                "text": json.dumps({"findings": []}, ensure_ascii=False),
                "provider": "fake",
                "model": "fake-model",
                "call_id": 1,
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            }

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "全量覆盖测试"})
        pages = []
        for i in range(1, 21):
            marker = " ONLYPAGE20MARKER" if i == 20 else ""
            pages.append({"page_index": i, "text": f"2026-12-20 08:{i % 60:02d} 胎心{130 + i % 20} " + "正常护理记录" * 260 + marker, "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""})
        store.add_document(case["id"], title="待产记录", doc_type="DC", original_name="a.pdf", stored_path="originals/a.pdf", page_count=20, parse_note="", pages=pages)
        client = CaptureClient()
        result = run_audit(paths, store, client, case["id"])
        assert "ONLYPAGE20MARKER" in client.prompt
        assert result["pages_total"] == 20 and result["pages_included"] == 20
        assert client.kwargs["max_tokens"] == 48000
        last = store.last_audit_run(case["id"])
        assert last and last["pages_total"] == 20 and last["pages_included"] == 20
        llm = LlmClient(paths, store)
        assert llm.update_settings({"max_tokens": 65536})["max_tokens"] == 65536
        assert llm.update_settings({"max_tokens": 200000})["max_tokens"] == 131072
        assert llm.update_settings({"max_tokens": 10})["max_tokens"] == 1024
    finally:
        store.close()


@needs_cn_font
def test_v8_batch_import_groups_unverified_and_skips_duplicates(tmp_path):
    from chartproof_v8.audit import auto_import_pdf_batch

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        p1 = tmp_path / "待产记录.pdf"
        p2 = tmp_path / "补充记录.pdf"
        _make_pdf(p1, [["待产记录", "姓名：批测患者 病案号：B1001 入院日期：2026-12-20", "2026-12-20 18:00 胎心140 宫缩规律"]])
        _make_pdf(p2, [["护理记录单", "2026-12-20 19:00 宫缩规律 胎心142 已记录"]])
        # 未识别身份的文件排在已识别文件前面，仍应归入本批唯一已识别病例并给出提醒
        res = auto_import_pdf_batch(paths, store, [("补充记录.pdf", p2.read_bytes()), ("待产记录.pdf", p1.read_bytes())])
        assert len(res["cases"]) == 1 and len(res["documents"]) == 2
        assert len(res["warnings"]) == 1 and res["unverified"][0]["merged_to_batch_case"] is True
        case_id = res["cases"][0]["case"]["id"]
        assert res["cases"][0]["case"]["patient_name"] == "批测患者"
        assert len(store.list_documents(case_id)) == 2
        assert store.list_cases()[0]["patient_name"] == "批测患者"

        # 重复导入相同内容（哪怕文件名不同），应跳过并给出明确提醒
        res2 = auto_import_pdf_batch(paths, store, [("待产记录副本.pdf", p1.read_bytes()), ("补充记录.pdf", p2.read_bytes())])
        assert res2["documents"] == [] and len(res2["duplicates"]) == 2
        assert len(res2["warnings"]) == 2 and all("内容相同" in w["message"] for w in res2["warnings"])
        assert all(res2["duplicates"][i]["existing_case_code"] == res["cases"][0]["case"]["case_code"] for i in range(2))
        assert len(store.list_documents(case_id)) == 2

        # 完全未识别身份的 PDF 重复拖入首页：必须全库查重跳过，不能反复新建“未填姓名”空白病例
        p3 = tmp_path / "扫描件.pdf"
        _make_pdf(p3, [["护理记录单", "2026-12-20 19:00 宫缩规律 胎心142 已记录"]])
        before_cases = len(store.list_cases())
        res3 = auto_import_pdf_batch(paths, store, [("扫描件.pdf", p3.read_bytes())])
        assert len(res3["cases"]) == 1 and len(res3["documents"]) == 1
        assert len(store.list_cases()) == before_cases + 1
        blank_case_id = res3["cases"][0]["case"]["id"]
        blank_case_code = res3["cases"][0]["case"]["case_code"]
        res4 = auto_import_pdf_batch(paths, store, [("扫描件.pdf", p3.read_bytes())])
        assert res4["cases"] == [] and res4["documents"] == []
        assert len(res4["duplicates"]) == 1
        assert res4["duplicates"][0]["existing_case_id"] == blank_case_id
        assert res4["duplicates"][0]["existing_case_code"] == blank_case_code
        assert f"病例 {blank_case_code}" in res4["warnings"][0]["message"]
        assert len(store.list_cases()) == before_cases + 1
        assert len(store.list_documents(blank_case_id)) == 1
    finally:
        store.close()


def test_v8_skill_versions_feedback_draft_unique_and_restore_api(tmp_path):
    from chartproof_v8.audit import apply_feedback_draft
    from chartproof_v8.server import V8App, create_server

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        versions = store.skills.versions("skill-BZ")
        assert versions and "path:" not in versions[0]["content"]
        store.skills.save("skill-BZ", meta={"name": "临时改名技能"}, body="## 检查重点\n- 新正文")
        assert store.skills.get("skill-BZ")["name"] == "临时改名技能"

        fb = store.create_feedback({"content": "更新 BZ 技能口径", "feedback_type": "判定不准"})
        draft = {"target": "skill", "target_id": "skill-BZ", "title": "危重护理记录单审核技能", "doc_types": ["BZ"], "content": "## 检查重点\n- 明确指定技能后更新"}
        applied = apply_feedback_draft(store, fb["id"], draft)
        assert applied["id"] == "skill-BZ"
        assert len([s for s in store.skills.list() if "BZ" in [str(x).upper() for x in s.get("doc_types") or []]]) == 1

        fb2 = store.create_feedback({"doc_type": "BZ", "feedback_type": "误报", "content": "BZ 误报口径", "expected": "忽略"})
        draft_client = FakeClient({"target": "skill", "target_id": "", "title": "危重护理记录单审核技能", "doc_types": ["BZ"], "content": "## 检查重点\n- 自动填目标 ID", "summary": "自动匹配"})
        generated = generate_feedback_draft(paths, store, draft_client, fb2["id"])
        assert generated["target"] == "skill" and generated["target_id"] == "skill-BZ"
        # 人工清空 AI 推荐的目标 ID 表示新建，不能覆盖唯一同类技能。
        before = store.skills.get("skill-BZ")
        saved = apply_feedback_draft(store, fb2["id"], {**generated, "target_id": ""})
        assert saved["id"] != "skill-BZ" and store.skills.get("skill-BZ") == before
    finally:
        store.close()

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
        status, data = call("/api/skills?doc_type=BZ")
        assert status == 200 and data["total"] == 14
        ids = {s["id"] for s in data["skills"]}
        assert saved["id"] in ids
        assert "skill-BZ" in ids and "skill-general" in ids and "skill-TW" not in ids
        status, detail = call("/api/skills/skill-BZ")
        assert "path:" not in detail["versions"][0]["content"]
        status, res = call("/api/skills/skill-BZ/restore", "POST", {"version": 1})
        assert status == 200 and res["skill"]["name"] == "危重护理记录单审核技能"
        status, patched = call("/api/settings", "PATCH", {"max_tokens": 64000})
        assert status == 200 and patched["settings"]["max_tokens"] == 64000
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_v8_feedback_snapshot_reopen_and_token_stats(tmp_path):
    paths = _new_paths(tmp_path)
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
        case = app.store.create_case({"patient_name": "反馈快照测试", "inpatient_no": "F001"})
        doc_id = app.store.add_document(case["id"], title="待产记录", doc_type="DC", original_name="a.pdf", stored_path="originals/a.pdf", page_count=1, parse_note="", pages=[{"page_index": 1, "text": "原文证据", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}])
        run_id = app.store.create_audit_run(case["id"])
        finding = app.store.replace_findings(case["id"], run_id, [{"severity": "高", "category": "记录缺失", "title": "原问题标题", "evidence": "原文证据", "reason": "原问题原因", "document_id": doc_id, "page": 1}])[0]
        status, res = call("/api/feedback", "POST", {"case_id": case["id"], "finding_id": finding["id"], "feedback_type": "误报", "content": "反馈内容"})
        assert status == 200
        fb = res["feedback"]
        assert fb["finding_title"] == "原问题标题" and fb["finding_reason"] == "原问题原因" and fb["finding_evidence"] == "原文证据"
        call(f"/api/feedback/{fb['id']}", "PATCH", {"status": "dismissed"})
        assert app.store.get_feedback(fb["id"])["processed_at"]
        status, reopened = call(f"/api/feedback/{fb['id']}", "PATCH", {"status": "pending"})
        assert status == 200 and reopened["feedback"]["status"] == "pending" and reopened["feedback"]["processed_at"] is None
        call_id = app.store.create_llm_call(case_id=None, call_type="test", model="m", status="ok", started_at="2026-01-01T00:00:00")
        app.store.finish_llm_call(call_id, status="ok", model="m", prompt_tokens=10, completion_tokens=5, total_tokens=15)
        status, ov = call("/api/overview")
        status, calls = call("/api/llm/calls?limit=500")
        assert ov["total_tokens"] == calls["summary"]["total_tokens"] == 15
        assert ov["llm_configured"] is False and ov["llm_ready"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def test_v8_llm_error_switching_cancel_and_explicit_reasoning_param(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        fake_providers = [
            {"key": "p1", "name": "主模型", "base_url": "http://x/v1", "model": "m1", "api_key": "k", "reasoning_effort": ""},
            {"key": "p2", "name": "备用模型", "base_url": "http://x/v1", "model": "m2", "api_key": "k", "reasoning_effort": ""},
        ]
        monkeypatch.setattr(client, "providers", lambda: fake_providers)
        captured: list[dict] = []

        def fake_stream(url, payload, headers, timeout, on_delta, provider, max_tokens, cancel_event=None):
            captured.append(payload)
            return "ok", {"usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, "finish_reason": "stop"}

        monkeypatch.setattr(client, "_read_stream", fake_stream)
        client.complete("hello", call_type="test")
        assert "reasoning_effort" not in captured[0]
        monkeypatch.setattr(client, "providers", lambda: [{**fake_providers[0], "reasoning_effort": "low"}])
        client.complete("hello", call_type="test")
        assert captured[1]["reasoning_effort"] == "low"

        attempts: list[str] = []

        def fail_401(provider, messages, **kwargs):
            attempts.append(provider["model"])
            raise LlmError('接口返回 401：{"error":"invalid key"}')

        monkeypatch.setattr(client, "providers", lambda: fake_providers)
        monkeypatch.setattr(client, "_post_messages", fail_401)
        with pytest.raises(LlmError) as excinfo:
            client.complete("hello", call_type="test")
        assert attempts == ["m1", "m2"]  # 401 等配置错误只跑一轮，直接切换
        assert "已自动重试一轮" not in str(excinfo.value)

        attempts.clear()

        def fail_429(provider, messages, **kwargs):
            attempts.append(provider["model"])
            raise LlmError("接口返回 429：rate limit")

        monkeypatch.setattr(client, "_post_messages", fail_429)
        monkeypatch.setattr("chartproof_v8.llm.time.sleep", lambda _s: None)
        with pytest.raises(LlmError):
            client.complete("hello", call_type="test")
        assert attempts == ["m1", "m2"]  # 限流/配额耗尽只切换 provider，不再空等一轮重试

        attempts.clear()

        def fail_timeout(provider, messages, **kwargs):
            attempts.append(provider["model"])
            raise LlmError("模型响应超时（超过 5 秒未收到新输出，已接收 0 字）")

        monkeypatch.setattr(client, "_post_messages", fail_timeout)
        with pytest.raises(LlmError):
            client.complete("hello", call_type="test")
        assert attempts == ["m1", "m2", "m1", "m2"]  # 网络超时仍重试一轮

        stats_before = store.llm_call_stats()
        cancel_event = threading.Event()
        cancel_event.set()
        with pytest.raises(LlmCancelled):
            client.complete("hello", call_type="test", cancel_event=cancel_event)
        last_call = store.list_llm_calls(limit=1)[0]
        assert last_call["status"] == "cancelled" and last_call["error_message"] == "审核已取消"
        stats_after = store.llm_call_stats()
        assert stats_after["cancelled"] == stats_before["cancelled"] + 1
        assert stats_after["failed"] == stats_before["failed"]
    finally:
        store.close()


def test_v8_feedback_draft_masks_patient_identifiers_and_dates(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "脱敏测试患者", "inpatient_no": "M12345", "bed_no": "待03", "admission_date": "2026-12-20"})
        doc_id = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "2026-12-20 脱敏测试患者 血压110/98", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        run_id = store.create_audit_run(case["id"])
        finding = store.replace_findings(
            case["id"],
            run_id,
            [{"severity": "高", "category": "临床逻辑", "title": "脱敏测试患者血压异常", "evidence": "2026-12-20 脱敏测试患者 血压110/98", "reason": "需核实", "document_id": doc_id, "page": 1}],
        )[0]
        fb = store.create_feedback({"case_id": case["id"], "finding_id": finding["id"], "feedback_type": "误报", "content": "脱敏测试患者血压记录无误", "expected": "忽略该问题"})
        draft_client = FakeClient({"target": "knowledge", "target_id": "", "title": "血压核实说明", "category": "专科经验", "doc_types": ["DC"], "content": "## 说明\n血压记录需结合原图核实。", "summary": "补充说明"})
        generate_feedback_draft(paths, store, draft_client, fb["id"])
        prompt = draft_client.prompts[0]
        assert "脱敏测试患者" not in prompt and "M12345" not in prompt and "2026-12-20" not in prompt
        assert "【病例编号】" in prompt and "【D0】" in prompt
    finally:
        store.close()


def test_v8_cancel_audit_marks_run_cancelled_and_progress_includes_batch_index(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "取消测试患者"})
        store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "2026-12-20 18:00 胎心140", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )

        class CancelClient:
            settings = {"mask": True, "shift_dates": True}

            def complete(self, prompt, **kwargs):
                raise LlmCancelled("审核已取消")

        with pytest.raises(LlmCancelled):
            run_audit(paths, store, CancelClient(), case["id"])
        last = store.last_audit_run(case["id"])
        assert last and last["status"] == "cancelled"
        assert store.list_findings(case["id"]) == []
    finally:
        store.close()

    # 批量审核请求携带 batch_index/batch_total 时，进度文案应保留“第 X/N 个新病例”
    import chartproof_v8.server as server_mod

    captured: dict = {}

    def fake_run_audit(paths_, store_, client_, case_id_, document_id=None, cancel_event=None):
        captured.update(app.progress or {})
        return {"findings_count": 0, "new_findings_count": 0, "matched_findings_count": 0, "usage": {}}

    monkeypatch.setattr(server_mod, "run_audit", fake_run_audit)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        case2 = app.store.create_case({"patient_name": "批次进度患者"})
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/cases/{case2['id']}/audit",
            data=json.dumps({"batch_index": 2, "batch_total": 3}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True
        assert captured.get("batch_index") == 2 and captured.get("batch_total") == 3
        assert "第 2/3 个新病例" in (captured.get("message") or "")
        assert captured.get("cancellable") is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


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
        # 提交时固化关联问题快照与病例编号快照
        assert fb["finding_title"] == "危重单问题" and fb["finding_reason"] == "r" and fb["finding_evidence"] == "测试文本一"
        assert fb["case_code"] == case["case_code"]
        fb_path = paths.feedback_dir / f"{store.fb_code(fb['id'])}.md"
        assert fb_path.is_file()
        call_id = store.create_llm_call(case_id=case["id"], call_type="audit", model="m", status="ok", started_at="2026-12-23T10:00:00")

        # 删除其中一份文书：该文书问题、原 PDF 与页面缓存都清除；未声明依赖该文书的跨文书问题与另一份文书问题保留
        store.delete_document(doc1)
        left = store.list_findings(case["id"])
        assert {f["title"] for f in left} == {"跨文书问题", "待产记录问题"}
        assert store.get_document(doc1) is None and not stored1.exists() and not cache1.exists()
        assert stored2.exists() and cache2.exists()
        assert store.list_pages(doc1) == []

        # 删除病例：文书/问题/原文件/缓存清除，但历史反馈记录与归档保留且快照仍可读
        store.delete_case(case["id"])
        assert store.get_case(case["id"]) is None
        assert store.list_documents(case["id"]) == [] and store.list_findings(case["id"]) == []
        kept_feedback = store.list_feedback()
        assert len(kept_feedback) == 1
        assert kept_feedback[0]["finding_title"] == "危重单问题" and kept_feedback[0]["case_code"] == case["case_code"]
        assert kept_feedback[0]["case_id"] is None
        assert fb_path.is_file() and "关联问题快照" in fb_path.read_text(encoding="utf-8")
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

        def fake_post(provider, messages, *, timeout, max_tokens, on_delta, **kwargs):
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

        def fail_all(provider, messages, *, timeout, max_tokens, on_delta, **kwargs):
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


def test_v8_stream_reasoning_shown_live_but_excluded_from_answer(tmp_path, monkeypatch):
    """推理型模型的 reasoning 增量要实时推给前端，但不能混进最终答案 JSON。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        provider = {"name": "假模型", "model": "fake"}
        lines = [
            'data: {"choices":[{"delta":{"reasoning":"先核对表格列名"}}]}\n',
            'data: {"choices":[{"delta":{"reasoning_content":"再逐列判断"}}]}\n',
            'data: {"choices":[{"delta":{"content":"{\\"findings\\":[]}"}}]}\n',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
            "data: [DONE]\n",
        ]

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for ln in lines:
                    yield ln.encode("utf-8")

        monkeypatch.setattr("chartproof_v8.llm.urllib.request.urlopen", lambda request, timeout=None: FakeResp())
        chunks: list[str] = []
        text, meta = client._read_stream("http://x/v1/chat/completions", {"model": "fake"}, {}, 30, chunks.append, provider, 100)
        assert text == '{"findings":[]}'
        assert meta["finish_reason"] == "stop"
        live = "".join(chunks)
        assert "【深度思考】" in live and "先核对表格列名" in live and "再逐列判断" in live
        assert "【正式输出】" in live and live.endswith('{"findings":[]}')
    finally:
        store.close()


def test_v8_stream_timeout_is_idle_not_total_duration(tmp_path, monkeypatch):
    """持续有流式输出时，总时长超过 timeout（例如长推理）不能判超时；只有长时间无新输出才超时。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        provider = {"name": "假模型", "model": "fake"}
        lines = [
            'data: {"choices":[{"delta":{"reasoning":"长推理第一段"}}]}\n',
            'data: {"choices":[{"delta":{"reasoning":"第二段"}}]}\n',
            'data: {"choices":[{"delta":{"content":"{\\"findings\\":[]}"}}]}\n',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
            "data: [DONE]\n",
        ]

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for ln in lines:
                    yield ln.encode("utf-8")

        # timeout=100s，但每 60s 都有新片段，总耗时 240s 仍应成功（旧实现按总时长在 100s 时会误报超时）
        ticks = iter([0.0, 60.0, 120.0, 180.0, 210.0, 220.0, 230.0, 240.0])
        monkeypatch.setattr("chartproof_v8.llm.time.monotonic", lambda: next(ticks))
        monkeypatch.setattr("chartproof_v8.llm.urllib.request.urlopen", lambda request, timeout=None: FakeResp())
        chunks: list[str] = []
        text, meta = client._read_stream("http://x/v1/chat/completions", {"model": "fake"}, {}, 100, chunks.append, provider, 100)
        assert text == '{"findings":[]}' and meta["finish_reason"] == "stop"
        assert "长推理第一段" in "".join(chunks)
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
def test_v8_auto_import_groups_newborn_and_mother_by_base_inpatient_no(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        p1 = tmp_path / "出生记录.pdf"
        _make_pdf(p1, [["出生记录", "姓名：测试丙之女 病案号：T3003_1 入院日期：2026-12-20", "2026-12-20 20:28 新生儿体重3200g"]])
        p2 = tmp_path / "待产记录.pdf"
        _make_pdf(p2, [["待产记录", "姓名：测试丙 病案号：T3003 入院日期：2026-11-28", "2026-11-28 18:00 胎心140 宫缩规律"]])
        p3 = tmp_path / "新生儿记录.pdf"
        _make_pdf(p3, [["新生儿记录", "姓名：测试丙之子 病案号：T3003_2", "2026-12-20 21:00 生命体征平稳"]])
        # 先上传带 _1 分支的新生儿记录，再上传无下划线的孕妇主记录（入院日期不同），应归为同一病例并修正姓名/病案号
        r1 = auto_import_pdf(paths, store, p1.name, p1.read_bytes())
        assert r1["created_case"] is True and r1["case"]["patient_name"] == "测试丙之女"
        case_id = r1["case"]["id"]
        r2 = auto_import_pdf(paths, store, p2.name, p2.read_bytes())
        assert r2["created_case"] is False and r2["case"]["id"] == case_id
        assert r2["case"]["patient_name"] == "测试丙" and r2["case"]["inpatient_no"] == "T3003"
        # 同一主号下另一分支 _2 也归入同一病例
        r3 = auto_import_pdf(paths, store, p3.name, p3.read_bytes())
        assert r3["created_case"] is False and r3["case"]["id"] == case_id
        assert len(store.list_cases()) == 1 and len(store.list_documents(case_id)) == 3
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
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{p.name}\"\r\nContent-Type: application/pdf\r\n\r\n".encode() + p.read_bytes() + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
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


@needs_cn_font
def test_v8_case_document_upload_separates_other_patient(tmp_path):
    """病例详情上传：先识别姓名/病案号；与当前患者不一致的文书单独建/归病例，不混入当前病例也不自动审核。"""
    paths = _new_paths(tmp_path)
    app = V8App(paths)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    boundary = "----V8PatientCheckBoundary"

    def http(path, method="GET", payload=None, raw=None, headers=None):
        data = raw
        hdrs = dict(headers or {})
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def upload(case_id: int, filename: str, pages: list[list[str]]):
        pdf = tmp_path / filename
        _make_pdf(pdf, pages)
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{filename}\"\r\nContent-Type: application/pdf\r\n\r\n".encode()
            + pdf.read_bytes()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        return http(f"/api/cases/{case_id}/documents", "POST", raw=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})

    try:
        status, created = http("/api/cases", "POST", {"patient_name": "张三", "inpatient_no": "Z001"})
        case_id = created["case"]["id"]

        # 1) 姓名/病案号一致：正常归入当前病例
        status, same = upload(case_id, "待产记录.pdf", [["待产记录", "姓名：张三 病案号：Z001", "2026-12-19 18:00 胎心140 宫缩规律"]])
        assert status == 200 and same["ok"] and len(same["documents"]) == 1 and not same["reassigned"] and not same["warnings"]

        # 2) 姓名/病案号不同：不归入当前病例，新建独立病例记录并返回提示
        status, other = upload(case_id, "产程记录.pdf", [["产程记录", "姓名：李四 病案号：L002", "2026-12-20 04:45 宫口全 破膜 羊水清"]])
        assert status == 200 and other["ok"] and not other["documents"] and len(other["reassigned"]) == 1
        moved = other["reassigned"][0]
        assert moved["created_case"] is True
        other_case_id = moved["case"]["id"]
        assert other_case_id != case_id
        assert moved["case"]["patient_name"] == "李四" and moved["case"]["inpatient_no"] == "L002"
        assert moved["identity"]["patient_name"] == "李四" and moved["identity"]["inpatient_no"] == "L002"
        # 当前病例仍只有 1 份文书，且两边都没有被自动审核
        status, detail = http(f"/api/cases/{case_id}")
        assert len(detail["documents"]) == 1 and detail["last_audit"] is None
        status, other_detail = http(f"/api/cases/{other_case_id}")
        assert len(other_detail["documents"]) == 1 and other_detail["last_audit"] is None

        # 3) 再次上传同一其他患者文书：归入该患者已有病例，不重复建病例
        status, other2 = upload(case_id, "生命体征记录单.pdf", [["生命体征记录单", "姓名：李四 病案号：L002", "2026-12-20 08:00 血压120/80"]])
        assert status == 200 and len(other2["reassigned"]) == 1
        assert other2["reassigned"][0]["case"]["id"] == other_case_id and other2["reassigned"][0]["created_case"] is False

        # 4) 同名但病案号不同：视为不同患者，不能按姓名归到当前病例
        status, same_name = upload(case_id, "血糖记录单.pdf", [["血糖记录单", "姓名：张三 病案号：Z999", "2026-12-20 空腹血糖 5.2"]])
        assert status == 200 and len(same_name["reassigned"]) == 1
        assert same_name["reassigned"][0]["case"]["id"] != case_id
        assert same_name["reassigned"][0]["case"]["inpatient_no"] == "Z999"

        # 5) 未识别到姓名/病案号：仍归入当前病例，但返回人工核对提醒
        status, unknown = upload(case_id, "其他记录.pdf", [["其他记录", "2026-12-20 08:00 一般护理记录内容"]])
        assert status == 200 and len(unknown["documents"]) == 1 and not unknown["reassigned"]
        assert len(unknown["warnings"]) == 1 and "未识别到姓名或病案号" in unknown["warnings"][0]["message"]

        status, cases = http("/api/cases")
        assert len(cases["cases"]) == 3  # 张三 Z001、李四 L002、张三 Z999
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
        assert "skill-BZ" in prompt and "跨文书摘要" in prompt
        assert "QS-" in prompt  # 已启用的 mapped 内置知识条款可被 RAG 召回并注入
        assert "测试患者甲" not in prompt  # 已脱敏
        assert "G2P1A0L1" in prompt
        findings = store.list_findings(case["id"])
        by_title = {f["title"]: f for f in findings}
        assert by_title["GPAL 不一致"]["evidence_verified"] == 1
        # “缺失”类结论仅引用短标签（无具体数值/时间段）不能凭标签子串拿到“证据已核验”绿标
        assert by_title["交班小结缺失"]["evidence_verified"] == 0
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
        # 本次未再输出的机器 pending 旧问题被清理；人工已确认问题始终保留；新增 3 条（2 条新文书 + 1 条跨文书）
        assert second["findings_count"] == len(rows) == 5
        assert second["new_findings_count"] == 3
        assert second["matched_findings_count"] == 2
        assert second["removed_findings_count"] == 1
        by_title = {f["title"]: f for f in rows}
        assert "历史问题本次未再输出" not in by_title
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
        assert third["findings_count"] == 5 and third["new_findings_count"] == 0 and third["matched_findings_count"] == 5
        assert store.get_finding(accepted_id)["status"] == "accepted"

        # 跨次合并只认逐项完全相同：改写标题/引用摘要前缀不再由代码猜测为同一问题（需模型显式认领，见 test_finding_identity）
        old_row = {"title": "滴速单位书写不规范（d/分）", "evidence": "安宝8d/分静滴顺利", "reason": "应写滴/分", "page_index": 1, "document_id": dc_id, "category": "术语规范"}
        same_row = {"title": "滴速单位书写不规范 d/分。", "evidence": "[2026-11-28 17:00 | DC P1] 安宝8d/分静滴顺利", "reason": "应写滴/分", "page": 1, "document_id": dc_id, "category": "术语规范"}
        reworded = {**same_row, "title": "待产记录使用不规范缩写“d/分”"}
        assert V8Store._findings_identical(old_row, {**same_row, "evidence": "安宝8d/分静滴顺利"})
        assert not V8Store._findings_identical(old_row, reworded)
        assert not V8Store._findings_identical(old_row, {**same_row, "evidence": "安宝8d/分静滴顺利", "document_id": tz_id})
    finally:
        store.close()


def test_v8_focus_single_document_audit(tmp_path):
    """聚焦单文书审核：只把目标文书交给模型，问题归属该文书，并记录审核范围。"""
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "聚焦审核患者", "inpatient_no": "F0001", "bed_no": "待01"})
        doc_a = store.add_document(
            case["id"],
            title="危重单",
            doc_type="BZ",
            original_name="危重单.pdf",
            stored_path="originals/bz.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "床号：待01\n2026-11-28 17:30 下病重医嘱，穿刺处辅料干燥。", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        doc_b = store.add_document(
            case["id"],
            title="待产记录",
            doc_type="DC",
            original_name="待产记录.pdf",
            stored_path="originals/dc.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "床号：待09\n2026-11-28 18:00 胎心140次/分。", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        fake = FakeClient(
            {
                "findings": [
                    {"severity": "中", "category": "术语规范", "title": "辅料应为敷料", "document_title": "危重单", "page": 1, "evidence": "穿刺处辅料干燥", "reason": "错别字", "suggestion": "改为敷料", "rule_ref": "skill-BZ"},
                    {"severity": "低", "category": "记录缺失", "title": "未带文书标题的问题", "document_title": "", "page": 1, "evidence": "下病重医嘱", "reason": "测试归属", "suggestion": "", "rule_ref": ""},
                ]
            }
        )
        result = run_audit(paths, store, fake, case["id"], document_id=doc_a)
        prompt = fake.prompts[0]
        assert "穿刺处辅料干燥" in prompt and "胎心140" not in prompt
        assert "仅聚焦审核文书《危重单》" in prompt and "单文书聚焦审核" in prompt
        assert result["scope"] == "document" and result["scope_document_id"] == doc_a and result["scope_document_title"] == "危重单"
        rows = store.list_findings(case["id"])
        assert len(rows) == 2
        assert all(r["document_id"] == doc_a and r["document_title"] == "危重单" for r in rows)
        assert next(r for r in rows if r["title"] == "辅料应为敷料")["evidence_verified"] == 1
        last = store.last_audit_run(case["id"])
        assert last and last["status"] == "ok" and last["document_id"] == doc_a and last["document_title"] == "危重单"

        # 不属于该病例的文书不能作为审核范围
        other_case = store.create_case({"patient_name": "其他患者"})
        other_doc = store.add_document(
            other_case["id"],
            title="其他文书",
            doc_type="DC",
            original_name="其他.pdf",
            stored_path="originals/other.pdf",
            page_count=1,
            parse_note="",
            pages=[{"page_index": 1, "text": "其他内容", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        with pytest.raises(ValueError, match="不属于该病例"):
            run_audit(paths, store, fake, case["id"], document_id=other_doc)
        assert doc_b != doc_a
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
        assert status == 200 and overview["skills"] == 13 and overview["knowledge"] == 103

        status, created = http("/api/cases", "POST", {"patient_name": "网页测试患者", "inpatient_no": "W8-001"})
        case_id = created["case"]["id"]
        # 上传 PDF（multipart）
        pdf = tmp_path / "产程记录.pdf"
        _make_pdf(pdf, [["产程记录", "姓名：网页测试患者 病案号：W8-001", "2026-12-20 18:30 宫口容指 胎心145 25S/4-5min 未破"]])
        boundary = "----V8TestBoundary123"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"产程记录.pdf\"\r\nContent-Type: application/pdf\r\n\r\n".encode()
            + pdf.read_bytes()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        status, upload = http(f"/api/cases/{case_id}/documents", "POST", raw=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert status == 200 and upload["ok"] and upload["documents"][0]["doc_type"] == "CC"
        doc_id = upload["documents"][0]["id"]
        status, detail = http(f"/api/cases/{case_id}")
        assert detail["documents"] and not detail["findings"]
        status, page = http(f"/api/documents/{doc_id}/pages/1")
        assert page["page"]["blocks"]
        # 审核（fake LLM）：先全量审核，再按文书聚焦审核
        status, audit = http(f"/api/cases/{case_id}/audit", "POST", {})
        assert status == 200 and audit["ok"] and audit["result"]["findings_count"] == 1
        assert audit["result"]["scope"] == "full"
        assert fake.prompts and "skill-CC" in fake.prompts[0]
        status, audit_doc = http(f"/api/cases/{case_id}/audit", "POST", {"document_id": doc_id})
        assert status == 200 and audit_doc["ok"] and audit_doc["result"]["scope"] == "document" and audit_doc["result"]["scope_document_id"] == doc_id
        assert "单文书聚焦审核" in fake.prompts[-1]
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            http(f"/api/cases/{case_id}/audit", "POST", {"document_id": 99999})
        assert excinfo.value.code == 400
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


def test_v8_audit_bed_masking_and_same_code_attribution(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "床位隐私患者", "inpatient_no": "ZY9988", "bed_no": "产01", "admission_date": "2026-12-20"})
        d1 = store.add_document(
            case["id"], title="护理记录单", doc_type="HL", original_name="a.pdf", stored_path="a.pdf",
            page_count=1, parse_note="解析增强版",
            pages=[{"page_index": 1, "text": "姓名：床位隐私患者 床号：产01 2026-12-20 10:00 甲文书独有记录胎心140", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        d2 = store.add_document(
            case["id"], title="护理记录单", doc_type="HL", original_name="b.pdf", stored_path="b.pdf",
            page_count=1, parse_note="解析增强版",
            pages=[{"page_index": 1, "text": "姓名：床位隐私患者 床号：产01 2026-12-20 11:00 乙文书独有记录血压110/98", "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        fake = FakeClient({
            "findings": [
                {"severity": "高", "category": "临床逻辑", "title": "乙的问题", "document_title": f"HL#{d2}", "page": 1, "evidence": "乙文书独有记录血压110/98", "reason": "r", "rule_ref": "QS-999、skill-HC"},
                {"severity": "中", "category": "术语规范", "title": "甲的问题", "document_title": "[HL] 护理记录单", "page": 1, "evidence": "甲文书独有记录胎心140", "reason": "r", "rule_ref": "skill-HL"},
            ]
        })
        res = run_audit(paths, store, fake, case["id"])
        prompt = fake.prompts[0]
        assert "产01" not in prompt and "床位隐私患者" not in prompt and "ZY9988" not in prompt
        assert "床号：【患者1床号】" in prompt
        assert f"[HL#{d1}]" in prompt and f"[HL#{d2}]" in prompt
        assert "如 QS-51" not in prompt and "如 skill-BZ" not in prompt

        stored = {f["title"]: f for f in store.list_findings(case["id"])}
        assert res["findings_count"] == 2
        assert stored["乙的问题"]["document_id"] == d2 and stored["乙的问题"]["evidence_verified"] == 1
        assert stored["甲的问题"]["document_id"] == d1 and stored["甲的问题"]["evidence_verified"] == 1
        assert "QS-999" not in stored["乙的问题"]["rule_ref"] and "skill-HC" not in stored["乙的问题"]["rule_ref"]
        assert "skill-HL" in stored["甲的问题"]["rule_ref"]
    finally:
        store.close()


def test_v8_audit_recalls_late_risk_kb_and_hides_numeric_bed(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "风险测试患者", "bed_no": "08", "admission_date": "2026-12-20"})
        lines = [f"2026-12-20 {i % 24:02d}:{i % 60:02d} 常规巡视记录第{i}次，患者卧床休息，无特殊不适。" for i in range(160)]
        lines.append("2026-12-20 20:00 患者发生跌倒，压力性损伤高风险已上报")
        store.add_document(
            case["id"], title="待产记录", doc_type="DC", original_name="dc.pdf", stored_path="dc.pdf",
            page_count=1, parse_note="解析增强版",
            pages=[{"page_index": 1, "text": "\n".join(lines), "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
        )
        # 超范围(out_of_scope)评估单条款默认停用，管理员审阅启用后才参与检索；此处显式启用验证后段风险事件仍可召回
        assert store.knowledge.get("QS-75")["enabled"] is False
        store.knowledge.save("QS-75", meta={"enabled": True})
        store.knowledge.save("QS-76", meta={"enabled": True})
        fake = FakeClient({"findings": []})
        res = run_audit(paths, store, fake, case["id"])
        assert "QS-75" in res["kb_ids"] and "QS-76" in res["kb_ids"]
        assert "床号：【患者1床号】" in fake.prompts[0]
        assert "床号：08" not in fake.prompts[0]
    finally:
        store.close()


def test_v8_llm_nonstream_fallback_variants_and_chaining(tmp_path, monkeypatch):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        client = LlmClient(paths, store)
        provider = {"key": "p1", "name": "测试", "base_url": "http://x/v1", "model": "m1", "api_key": "k", "reasoning_effort": ""}
        messages = [{"role": "user", "content": "hi"}]

        for err_msg in (
            "接口返回 400：stream must be false",
            "接口返回 400：不支持 stream 模式",
            "接口返回 400：stream is disabled",
        ):
            def fake_stream(url, payload, headers, timeout, on_delta, provider_, max_tokens, cancel_event=None, _m=err_msg):
                raise LlmError(_m)

            post_bodies = []

            def fake_post(url, payload, headers, timeout, _bodies=post_bodies):
                _bodies.append(payload)
                return {"choices": [{"message": {"content": "非流式成功"}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}}

            monkeypatch.setattr(client, "_read_stream", fake_stream)
            monkeypatch.setattr(client, "_post_json", fake_post)
            text, _ = client._post_messages(provider, messages, timeout=10, max_tokens=100, on_delta=lambda _s: None)
            assert text == "非流式成功"
            assert len(post_bodies) == 1 and "stream" not in post_bodies[0] and "stream_options" not in post_bodies[0]

        stream_seen = []
        resets = []

        def fail_chain_stream(url, payload, headers, timeout, on_delta, provider_, max_tokens, cancel_event=None):
            stream_seen.append(dict(payload))
            if "reasoning_effort" in payload:
                raise LlmError("接口返回 400：reasoning_effort invalid parameter")
            if "stream_options" in payload:
                raise LlmError("接口返回 400：stream_options not supported")
            raise LlmError("接口返回 400：stream must be false")

        nonstream_seen = []

        def ok_post(url, payload, headers, timeout):
            nonstream_seen.append(dict(payload))
            return {"choices": [{"message": {"content": "串联非流式成功"}, "finish_reason": "stop"}], "usage": {}}

        monkeypatch.setattr(client, "_read_stream", fail_chain_stream)
        monkeypatch.setattr(client, "_post_json", ok_post)
        text, _ = client._post_messages(
            {**provider, "reasoning_effort": "low"},
            messages,
            timeout=10,
            max_tokens=100,
            on_delta=lambda _s: None,
            on_reset=lambda: resets.append(1),
        )
        assert text == "串联非流式成功"
        assert len(stream_seen) == 3 and len(resets) == 3
        assert "reasoning_effort" not in stream_seen[-1] and "stream_options" not in stream_seen[-1]
        assert len(nonstream_seen) == 1
        assert all(k not in nonstream_seen[0] for k in ("stream", "stream_options", "reasoning_effort"))

        for unrelated in (
            "接口返回 400：Assertion failed in stream worker",
            "接口返回 400：invalid api key",
            "接口返回 400：sse internal error",
        ):
            calls = {"post": 0}

            def fail_unrelated(url, payload, headers, timeout, on_delta, provider_, max_tokens, cancel_event=None, _m=unrelated):
                raise LlmError(_m)

            def count_post(url, payload, headers, timeout, _calls=calls):
                _calls["post"] += 1
                return {}

            monkeypatch.setattr(client, "_read_stream", fail_unrelated)
            monkeypatch.setattr(client, "_post_json", count_post)
            with pytest.raises(LlmError):
                client._post_messages(provider, messages, timeout=10, max_tokens=100, on_delta=lambda _s: None)
            assert calls["post"] == 0
    finally:
        store.close()


def test_v8_feedback_draft_generalizes_placeholders(tmp_path):
    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    try:
        case = store.create_case({"patient_name": "脱敏草稿患者", "inpatient_no": "M12345", "bed_no": "产01", "admission_date": "2026-12-20"})
        fb = store.create_feedback({"case_id": case["id"], "doc_type": "DC", "feedback_type": "规则缺失", "content": "脱敏草稿患者在2026-12-20的记录需补充核实", "expected": "补充规则"})
        fake = FakeClient({
            "target": "knowledge", "target_id": "", "title": "【患者1姓名】在【D0】的核实规则", "category": "专科经验",
            "doc_types": ["DC"],
            "content": "【检查重点】\n【D0】当天【患者1姓名】（住院号【患者1住院号】、床号【患者1床号】）的记录于【D1】复查，病例见【病例编号】。",
            "summary": "新增【D0】核实要求",
        })
        draft = generate_feedback_draft(paths, store, fake, fb["id"])
        for field in ("title", "content", "summary"):
            assert "【D" not in draft[field] and "【患者" not in draft[field] and "【病例编号】" not in draft[field]
            assert "脱敏草稿患者" not in draft[field] and "M12345" not in draft[field]
        assert "【检查重点】" in draft["content"]
        assert "相关日期" in draft["summary"] and "患者" in draft["title"]
        assert "严禁出现任何【…】形式的脱敏占位符" in fake.prompts[0]

        applied = apply_feedback_draft(store, fb["id"], {**draft, "content": draft["content"] + "\n补充【D2】说明"})
        assert "【D2】" not in applied["entry"]["body"] and "【D0】" not in applied["entry"]["body"]
    finally:
        store.close()


def test_v8_builtin_skill_upgrade_and_user_edits(tmp_path, monkeypatch):
    import hashlib

    from chartproof_v8.store import _BUILTIN_SKILL_OFFICIAL_HASHES, DEFAULT_SKILLS

    paths = _new_paths(tmp_path)
    store = V8Store(paths)
    store.skills.save("skill-TW", meta={"name": "电子体温单审核技能", "doc_types": ["TW"]}, body="官方旧版TW正文")
    store.skills.save("skill-BZ", meta={"name": "危重护理记录单审核技能", "doc_types": ["BZ"]}, body="用户自己改过的BZ正文")
    store.close()

    monkeypatch.setitem(_BUILTIN_SKILL_OFFICIAL_HASHES, "skill-TW", hashlib.sha256("官方旧版TW正文".encode()).hexdigest())
    store2 = V8Store(paths)
    try:
        new_tw = next(i["body"] for i in DEFAULT_SKILLS if i["id"] == "skill-TW")
        upgraded = store2.skills.get("skill-TW")
        assert upgraded["body"] == new_tw and upgraded["version"] == 3
        archived = store2.skills.versions("skill-TW")
        assert any("官方旧版TW正文" in v["content"] for v in archived if not v["is_current"])

        kept_bz = store2.skills.get("skill-BZ")
        assert kept_bz["body"] == "用户自己改过的BZ正文" and kept_bz["version"] == 2
    finally:
        store2.close()
