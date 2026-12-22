"""模拟文书生成器与端到端校对回归（全部为自造数据）。

- 标准病例：12 类文书齐全、字段完整，校对后全部为“未发现已配置规则问题”、0 问题、0 待复核；
- 缺陷病例：植入已知错误，预期命中的规则全部命中，且原文证据、页码、坐标可定位；
- 勾选框、签名区域、体温曲线用真实页面图判读；
- 图片型 PDF 与照片走 OCR 路径（无 OCR 引擎时给出“无法校对”与质量复核项）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chartproof.config import AppPaths
from chartproof.core.ocr import NullOcrBackend
from chartproof.db import Database, Repo, migrate
from chartproof.ledger import RuleService
from chartproof.operator import Operator
from chartproof.presets import load_presets, load_templates
from chartproof.services.cases import CaseService
from chartproof.services.documents import DocumentService
from chartproof.services.pipeline import Proofreader
from chartproof.services.recognize import Recognizer
from chartproof.services.settings import Settings
from chartproof.services.templates import TemplateService
from chartproof.simdocs import DEFECT_EXPECTED_ISSUES, DOC_CODES, build_document, generate_samples

PRESETS = Path(__file__).resolve().parents[2] / "src" / "chartproof" / "presets"
FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
OP = Operator(name="测试操作员", temporary=True)
needs_cn_font = pytest.mark.skipif(not FONT_PATH.is_file(), reason="本机没有 simhei.ttf，无法生成中文 PDF 模拟样本")


@pytest.fixture
def env(tmp_path):
    paths = AppPaths(data_dir=tmp_path / "data", install=tmp_path / "install")
    paths.ensure_dirs()
    db = Database(paths.db_path)
    migrate(db)
    repo = Repo(db)
    settings = Settings(repo)
    ledger = RuleService(repo, paths)
    ledger.sync_presets(load_presets(PRESETS))
    templates = TemplateService(repo, paths)
    templates.sync_presets(load_templates(PRESETS / "templates"), version=1)
    documents = DocumentService(repo, paths, settings, templates)
    cases = CaseService(repo)
    recognizer = Recognizer(settings, backend=NullOcrBackend(), verify_text_layer=False)
    proofreader = Proofreader(repo, paths, settings, documents=documents, templates=templates, ledger=ledger, recognizer=recognizer)
    yield {"repo": repo, "paths": paths, "settings": settings, "ledger": ledger, "templates": templates, "documents": documents, "cases": cases, "proofreader": proofreader, "tmp": tmp_path}
    db.close_all()


def _run_card(env, card_dir: Path) -> tuple[int, dict]:
    card = json.loads((card_dir / "answer_card.json").read_text(encoding="utf-8"))
    ident = card["identity"]
    case_id = env["cases"].create({"patient_name": ident["patient_name"], "inpatient_no": ident["inpatient_no"], "department": ident["department"], "bed_no": ident["bed_no"]}, operator=OP)
    env["cases"].set_profile(case_id, card["profile"], operator=OP)
    for item in card["documents"]:
        result = env["documents"].import_files([card_dir / item["file"]], case_id=case_id, operator=OP)[0]
        assert result["ok"], result.get("error")
        # 模拟样本明确绑定配套的模拟样本模板 v1（默认启用的 v2 是按真实 HIS 版式校准的模板）
        v1 = env["repo"].find("doc_template", "preset_key = ?", (f"{item['doc_type']}@v1",))
        assert v1 is not None
        env["documents"].set_doc_type(result["document_id"], item["doc_type"], operator=OP, template_id=v1["id"])
        assert env["documents"].get(result["document_id"])["template_version"] == "v1"
    summary = env["proofreader"].proofread_case(case_id, operator=OP)
    return case_id, summary


def test_preset_templates_are_complete():
    templates = load_templates(PRESETS / "templates")
    assert {t.doc_type_code for t in templates} == set(DOC_CODES)
    # 每种文书类型当前只启用一个版本；10 类有真实 HIS 样本的为 v2，YZ/HL 仍为模拟 v1
    enabled = {t.doc_type_code: t for t in templates if t.status == "enabled"}
    assert set(enabled) == set(DOC_CODES)
    assert all(enabled[c].version == "v2" for c in DOC_CODES if c not in ("YZ", "HL"))
    assert all(enabled[c].version == "v1" for c in ("YZ", "HL"))
    # 模拟样本 v1 仍保留（已停用）供回归与演示病例使用
    fm_versions = {t.version for t in templates if t.doc_type_code == "FM"}
    assert {"v1", "v2"} <= fm_versions
    # 真实 HIS 版式模板的关键字段与提取方式
    tw = {f.field_code for f in enabled["TW"].fields}
    assert {"admission_date", "weight_admission", "blood_pressure", "stool_count", "resp_rate", "temp_curve"} <= tw
    dc = {f.field_code for f in enabled["DC"].fields}
    assert {"fh_time", "fh_admission", "fh_value", "gestational_weeks", "allergy_history"} <= dc
    fm = {f.field_code for f in enabled["FM"].fields}
    assert {"drug_name", "drug_route", "rom_time", "accoucheur_sign", "birth_weight", "gestational_weeks"} <= fm
    fh = enabled["DC"].field("fh_time")
    assert fh is not None and fh.repeating and fh.extractors[0].kind == "region"
    assert "merge_bboxes" in fh.extractors[0].options and fh.extractors[0].page_index == "*"
    assert enabled["FM"].field("accoucheur_sign").region_type == "signature"
    curve = enabled["TW"].field("temp_curve")
    assert curve.region_type == "curve" and curve.extractors[0].kind == "curve_points" and curve.extractors[0].options.get("y_values")


def test_build_all_documents(tmp_path):
    for code in DOC_CODES:
        doc = build_document(code)
        assert doc.template is not None and doc.template.fields
        assert doc.pages and doc.pages[0].tags


@needs_cn_font
def test_standard_case_has_no_issues_and_image_fields_read(env):
    result = generate_samples(env["tmp"] / "samples", with_defects=False, write_templates=False)
    case_id, summary = _run_card(env, Path(result["standard"]["dir"]))
    repo = env["repo"]
    assert repo.count("issue", "case_id = ?", (case_id,)) == 0
    assert repo.count("review_item", "case_id = ?", (case_id,)) == 0
    docs = env["documents"].list_for_case(case_id)
    assert len(docs) == 12
    assert all(d["conclusion"] == "未发现已配置规则问题" for d in docs)
    assert all(d["status"] == "done" for d in docs)
    assert repo.count("rule_run", "case_id = ? AND status = 'error'", (case_id,)) == 0
    assert repo.count("field_value", "document_id = ?", (docs[0]["id"],)) >= 40
    # 勾选框、签名区域、体温曲线来自真实页面图判读
    by_code = {d["doc_type_code"]: d for d in docs}
    ecg = repo.find("field_value", "document_id = ? AND field_code = 'ecg_monitor_check'", (by_code["TZ"]["id"],))
    assert ecg["normalized_value"] == "true" and ecg["quality_ok"] == 1
    sign = repo.find("field_value", "document_id = ? AND field_code = 'accoucheur_sign'", (by_code["FM"]["id"],))
    assert sign["normalized_value"] == "true" and sign["bbox_json"]
    curve = repo.list("field_value", "document_id = ? AND field_code = 'temp_curve'", (by_code["TW"]["id"],))
    assert len(curve) >= 5
    values = [float(json.loads(c["normalized_value"])) for c in curve]
    assert all(34 <= v <= 42 for v in values)
    # 重复记录行对齐：胎心时间 4 行
    fh = repo.list("field_value", "document_id = ? AND field_code = 'fh_time'", (by_code["DC"]["id"],))
    assert len(fh) == 4


@needs_cn_font
def test_defect_case_hits_expected_rules_with_evidence(env):
    result = generate_samples(env["tmp"] / "samples", with_defects=True, write_templates=False)
    case_id, summary = _run_card(env, Path(result["defects"]["dir"]))
    repo = env["repo"]
    issues = repo.list("issue", "case_id = ?", (case_id,), order="rule_no")
    hit_rules = {i["rule_no"] for i in issues}
    for rule_no in DEFECT_EXPECTED_ISSUES:
        assert rule_no in hit_rules, f"预期命中 {rule_no}，实际 {sorted(hit_rules)}"
    # 未预期的规则不应大量误报（同一根因的 R-FM-04 与 R-FM-01 共用词条校验）
    assert hit_rules <= set(DEFECT_EXPECTED_ISSUES) | {"R-FM-04"}
    # 问题项带原文、页码/坐标，可定位
    by_no = {i["rule_no"]: i for i in issues}
    assert by_no["R-DC-01"]["page_id"] is not None and by_no["R-DC-01"]["bbox_json"]
    assert "6.0小时" in by_no["R-DC-01"]["description"]
    assert "肠线" in by_no["R-FM-01"]["description"] and by_no["R-FM-01"]["original_text"] == "卡孕栓"
    assert by_no["R-X-01"]["related_document_id"] is not None
    assert by_no["R-TW-01"]["confirmation_status"] == "待科室确认" and by_no["R-TW-01"]["severity"] == "严重"
    # 跨文书问题同时出现在双方文书的清单里
    cross_docs = {i["document_id"] for i in issues if i["rule_no"] == "R-X-01"}
    assert len(cross_docs) >= 2
    assert repo.count("review_item", "case_id = ? AND status = 'pending'", (case_id,)) == 0
    docs = env["documents"].list_for_case(case_id)
    assert any(d["conclusion"] == "不合格" for d in docs)


@needs_cn_font
def test_image_pdf_and_photo_path(env):
    result = generate_samples(env["tmp"] / "samples", with_defects=False, write_templates=False)
    assert result["images"]
    img_pdf = next(p for p in result["images"] if p.endswith(".pdf"))
    case_id = env["cases"].create({"patient_name": "测试患者乙"}, operator=OP)
    doc_id = env["documents"].import_files([img_pdf], case_id=case_id, operator=OP, doc_type="TW")[0]["document_id"]
    # 图片型 PDF 没有文本层 → 转 OCR；Null 引擎无文字 → 无法校对 + 质量复核项
    summary = env["proofreader"].proofread_case(case_id, operator=OP)
    assert summary["documents"][0]["conclusion"] == "无法校对"
    assert env["repo"].count("review_item", "document_id = ? AND source = 'quality'", (doc_id,)) >= 1
    page = env["documents"].page(doc_id, 1)
    assert page["pipeline"] == "ocr"


@needs_cn_font
@pytest.mark.slow
def test_real_ocr_recognizes_image_pdf(env):
    """慢测：用随包 RapidOCR 识别图片型模拟 PDF（默认不跑，pytest -m slow 时运行）。"""
    from chartproof.services.recognize import Recognizer as RealRecognizer

    result = generate_samples(env["tmp"] / "samples", with_defects=False, write_templates=False)
    img_pdf = next(p for p in result["images"] if p.endswith(".pdf"))
    case_id = env["cases"].create({"patient_name": "测试患者甲", "inpatient_no": "T000001"}, operator=OP)
    doc_id = env["documents"].import_files([img_pdf], case_id=case_id, operator=OP, doc_type="TW")[0]["document_id"]
    recognizer = RealRecognizer(env["settings"])
    proofreader = Proofreader(env["repo"], env["paths"], env["settings"], documents=env["documents"], templates=env["templates"], ledger=env["ledger"], recognizer=recognizer)
    proofreader.proofread_case(case_id, operator=OP)
    blocks = env["repo"].query("SELECT b.text FROM ocr_block b JOIN document_page p ON p.id = b.page_id WHERE p.document_id = ?", (doc_id,))
    text = " ".join(b["text"] for b in blocks)
    assert "体温单" in text or "入院" in text
    fields = env["repo"].list("field_value", "document_id = ?", (doc_id,))
    assert len(fields) >= 10
    env["documents"].get(doc_id)
