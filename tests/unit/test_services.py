"""应用服务测试：文书导入与页面管理、结果处理（问题/复核/人工检查/应有文书）、大模型服务、校对流水线。

识别一律用 NullOcrBackend（离线、无模型加载）；中文 PDF 用本机 simhei 生成。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from chartproof.config import AppPaths
from chartproof.core.ocr import NullOcrBackend
from chartproof.core.templates import DocTemplate
from chartproof.db import Database, Repo, migrate
from chartproof.ledger import RuleService
from chartproof.operator import Operator
from chartproof.presets import load_presets
from chartproof.services.ai import AiDisabledError, AiError, AiService
from chartproof.services.cases import CaseService
from chartproof.services.documents import DocumentService
from chartproof.services.pipeline import Proofreader, register_tasks
from chartproof.services.recognize import Recognizer
from chartproof.services.results import (
    ExpectedDocService,
    IssueService,
    ManualCheckService,
    reset_document_results,
)
from chartproof.services.settings import Settings
from chartproof.services.staff import OperatorSession, StaffService
from chartproof.services.tasks import TaskQueue
from chartproof.services.templates import TemplateService

PRESETS = Path(__file__).resolve().parents[2] / "src" / "chartproof" / "presets"
FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")

needs_cn_font = pytest.mark.skipif(not FONT_PATH.is_file(), reason="本机没有 simhei.ttf，无法生成中文 PDF")

OP = Operator(name="测试操作员", staff_id=None, temporary=True)


# ------------------------------------------------------------------ 环境夹具
def _text_pdf(path: Path, pages: list[list[str]]) -> None:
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
    documents = DocumentService(repo, paths, settings, templates)
    cases = CaseService(repo)
    recognizer = Recognizer(settings, backend=NullOcrBackend(), verify_text_layer=False)
    proofreader = Proofreader(repo, paths, settings, documents=documents, templates=templates, ledger=ledger, recognizer=recognizer)
    yield {
        "repo": repo, "paths": paths, "settings": settings, "ledger": ledger,
        "templates": templates, "documents": documents, "cases": cases, "proofreader": proofreader,
    }
    db.close_all()


def make_case(env, **profile) -> int:
    case_id = env["cases"].create({"patient_name": "测试患者甲", "inpatient_no": "T000001", "department": "产科", "bed_no": "12"})
    if profile:
        env["cases"].set_profile(case_id, profile, operator=OP, source="manual")
    return case_id


def make_jpg(path: Path, w: int = 900, h: int = 1200) -> Path:
    Image.new("RGB", (w, h), (250, 250, 250)).save(path)


# ------------------------------------------------------------------ 文书导入与页面管理
def test_import_pdf_and_duplicate_block(env):
    pdf_path = env["paths"].data_dir / "in.pdf"
    _text_pdf(pdf_path, [["护理记录单", "患者姓名：测试患者甲"], ["第二页内容"]])
    case_id = make_case(env)
    results = env["documents"].import_files([pdf_path], case_id=case_id, operator=OP)
    assert len(results) == 1 and results[0]["ok"] and results[0]["page_count"] == 2
    document_id = results[0]["document_id"]
    doc = env["documents"].get(document_id)
    assert doc["source_type"] == "pdf" and doc["page_count"] == 2
    assert not Path(doc["source_path"]).is_absolute()  # 库里记相对路径
    assert (env["paths"].original_document_dir(case_id, document_id) / "in.pdf").exists()
    pages = env["documents"].pages(document_id)
    assert [p["page_index"] for p in pages] == [1, 2]
    again = env["documents"].import_files([pdf_path], case_id=case_id, operator=OP)
    assert not again[0]["ok"] and "重复导入" in again[0]["error"]


def test_photo_set_and_page_operations(env, tmp_path):
    case_id = make_case(env)
    p1, p2, p3 = tmp_path / "a.jpg", tmp_path / "b.jpg", tmp_path / "c.jpg"
    make_jpg(p1)
    make_jpg(p2)
    make_jpg(p3)
    results = env["documents"].import_files([p1, p2], case_id=case_id, operator=OP)
    assert results[0]["document_id"] == results[1]["document_id"]  # 默认合并为一份照片组
    document_id = results[0]["document_id"]
    assert env["documents"].pages(document_id) and len(env["documents"].pages(document_id)) == 2

    # 追加页、调序、旋转
    env["documents"].add_pages(document_id, [p3], operator=OP)
    assert len(env["documents"].pages(document_id)) == 3
    env["documents"].reorder_pages(document_id, [3, 2, 1], operator=OP)
    assert [p["original_page_no"] for p in env["documents"].pages(document_id)] == [3, 2, 1]
    rotation = env["documents"].rotate_page(document_id, 1, 90, operator=OP)
    assert rotation == 90 and env["documents"].page(document_id, 1)["rotation"] == 90

    # 拆出部分页另成一份文书
    new_id = env["documents"].split_document(document_id, [1], operator=OP, title="拆出页")
    assert len(env["documents"].pages(new_id)) == 1
    assert len(env["documents"].pages(document_id)) == 2

    # 删除页：问题项引用页面时也不能违反外键（先清结果再删）
    issue_id = IssueService(env["repo"]).add_manual(case_id, "人工发现的问题", document_id=document_id, page_id=env["documents"].page(document_id, 1)["id"], operator=OP)
    env["documents"].remove_page(document_id, 1, operator=OP)
    assert env["repo"].count("document_page", "document_id = ?", (document_id,)) == 1
    assert env["repo"].get("issue", issue_id) is None  # 校对结果随页面结构变化清空


def test_check_file_rejects_bad_files(env, tmp_path):
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    bad = tmp_path / "weird.txt"
    bad.write_text("hello")
    assert env["documents"].check_file(empty)["error"].startswith("空文件")
    assert "不支持的文件格式" in env["documents"].check_file(bad)["error"]
    small = tmp_path / "tiny.jpg"
    make_jpg(small, 200, 100)
    check = env["documents"].check_file(small)
    assert check["ok"] and "短边不足" in check["suggestion"]


def test_set_doc_type_and_template_guard(env):
    case_id = make_case(env)
    p = env["paths"].data_dir / "doc.pdf"
    _text_pdf(p, [["护理记录单"]])
    document_id = env["documents"].import_files([p], case_id=case_id, operator=OP)[0]["document_id"]
    env["documents"].set_doc_type(document_id, "HL", operator=OP)
    assert env["documents"].get(document_id)["doc_type_code"] == "HL"
    other = env["templates"].save(DocTemplate(doc_type_code="TW", name="体温单模板", fields=[]), operator=OP)
    with pytest.raises(ValueError, match="不能用于"):
        env["documents"].set_doc_type(document_id, "HL", template_id=other, operator=OP)
    with pytest.raises(ValueError, match="不存在"):
        env["documents"].set_doc_type(document_id, "XX", operator=OP)


# ------------------------------------------------------------------ 结果处理
def test_issue_flow_and_loc_key_markers(env):
    repo = env["repo"]
    service = IssueService(repo)
    case_id = make_case(env)
    p = env["paths"].data_dir / "marker.pdf"
    _text_pdf(p, [["护理记录单"]])
    document_id = env["documents"].import_files([p], case_id=case_id, operator=OP)[0]["document_id"]
    issue_id = service.add_manual(case_id, "体温单缺脉搏记录", document_id=document_id, operator=OP, remark="首次发现")
    assert service.get(issue_id)["status"] == "pending"
    service.mark(issue_id, "done", operator=OP, remark="已在 HIS 补录")
    row = service.get(issue_id)
    assert row["status"] == "done" and row["handled_by"] == "测试操作员" and row["remark"] == "已在 HIS 补录"
    # loc_key 标记在重跑时保留
    row2 = service.mark(issue_id, "reopen", operator=OP)
    assert row2["status"] == "pending" and row2["handled_at"] is None
    repo.update("issue", issue_id, {"loc_key": "R-X-01:5:2", "status": "done", "handled_by": "张护士", "handled_at": "2026-01-01T00:00:00"})
    markers = reset_document_results(repo, 999)
    assert markers == {}  # 别的文书
    markers = reset_document_results(repo, document_id)
    assert markers["R-X-01:5:2"]["status"] == "done" and markers["R-X-01:5:2"]["handled_by"] == "张护士"
    assert repo.get("issue", issue_id) is None
    assert repo.count("issue_action_log", "issue_id = ?", (issue_id,)) >= 3  # 留痕保留


def test_expected_documents(env):
    case_id = make_case(env, delivery_mode="剖宫产", critical=1)
    service = ExpectedDocService(env["repo"])
    codes = [s["doc_type"] for s in service.suggest({"delivery_mode": "剖宫产", "critical": 1})]
    assert {"TW", "YZ", "XSE", "DC", "BZ"} <= set(codes)
    natural = {s["doc_type"] for s in service.suggest({"delivery_mode": "顺产"})}
    assert {"TW", "YZ", "XSE", "FM", "CC", "HC", "TZ"} <= natural
    dt = env["repo"].find("doc_type", "code = ?", ("FM",))
    service.confirm(case_id, dt["id"], "confirmed_missing", operator=OP, note="未打印")
    issues = env["repo"].list("issue", "case_id = ? AND source = 'expected'", (case_id,))
    assert len(issues) == 1 and "分娩" in issues[0]["description"]
    service.confirm(case_id, dt["id"], "present", operator=OP)
    row = env["repo"].get("issue", issues[0]["id"])
    assert row["status"] == "done"
    assert env["repo"].find("expected_document", "case_id = ? AND doc_type_id = ?", (case_id, dt["id"]))["status"] == "present"


def test_manual_checklist(env):
    case_id = make_case(env)
    p = env["paths"].data_dir / "doc.pdf"
    _text_pdf(p, [["体温单"]])
    document_id = env["documents"].import_files([p], case_id=case_id, operator=OP)[0]["document_id"]
    env["documents"].set_doc_type(document_id, "TW", operator=OP)
    document = env["documents"].get(document_id)
    service = ManualCheckService(env["repo"], env["ledger"])
    items = service.items_for_document(document)
    assert items and all(item["rule_no"] for item in items)
    assert any(item["kind"] == "勾选表" for item in items)
    qs_items = [item for item in items if item["kind"] == "质量评价标准"]
    assert len(qs_items) == 7, "体温单应带出 7 条质量评价标准人工检查项"
    assert all(item["rule_no"].startswith("QS-") for item in qs_items)
    first = items[0]["rule_no"]
    service.record(document_id, first, "ok", operator=OP)
    with pytest.raises(ValueError, match="问题项"):
        service.record(document_id, items[1]["rule_no"], "issue_found", operator=OP)
    issue_id = IssueService(env["repo"]).add_manual(int(document["case_id"]), "检查发现问题", operator=OP)
    service.record(document_id, items[1]["rule_no"], "issue_found", issue_id=issue_id, operator=OP, note="手写体难辨认")
    view = service.checklist(document)
    by_no = {item["rule_no"]: item for item in view}
    assert by_no[first]["status"] == "ok" and by_no[items[1]["rule_no"]]["status"] == "issue_found"


# ------------------------------------------------------------------ 大模型服务
def test_ai_disabled_by_default(env):
    service = AiService(env["repo"], env["paths"], env["settings"])
    assert not service.enabled
    with pytest.raises(AiDisabledError, match="离线"):
        service.complete("你好")


def test_ai_mask_and_key_override(env, monkeypatch):
    env["settings"].update(
        {"llm.enabled": True, "llm.mask": True, "llm.timeout": 5, "llm.base_url": "http://127.0.0.1:9/v1", "llm.text_model": "mock-text"},
        operator=OP,
    )
    service = AiService(env["repo"], env["paths"], env["settings"])
    assert service.enabled
    providers = service.providers()
    assert [p.model for p in providers] == ["mock-text"]  # 不再依赖内置密钥文件
    masked, changed = service.mask("患者测试患者甲（住院号 T000001），床号 12，体温 36.8 度。", [{"patient_name": "测试患者甲", "inpatient_no": "T000001", "bed_no": "12"}])
    assert changed and "测试患者甲" not in masked and "T000001" not in masked and "36.8" in masked  # 病情数值保留
    # 自定义本地接口允许无密钥
    assert service.providers()[0].api_key == ""
    # config/llm.key 提供密钥（本测试不真正发请求，只验证读取）
    key_file = env["paths"].llm_key_file
    key_file.write_text('{"primary": "sk-override"}', encoding="utf-8")
    assert service.providers()[0].api_key == "sk-override"
    # 环境变量优先于文件
    monkeypatch.setenv("CHART_PROOF_LLM_KEY", "sk-env")
    assert service.providers()[0].api_key == "sk-env"
    # 打包配置不再强行内置 llm_defaults.json，避免携带明文密钥
    spec = Path(__file__).resolve().parents[2] / "packaging" / "chartproof.spec"
    assert "llm_defaults.json" not in spec.read_text(encoding="utf-8")


def test_ai_calls_token_fields_and_detail(env):
    call_id = env["repo"].insert(
        "ai_call",
        {
            "call_type": "semantic_rag",
            "status": "ok",
            "model": "sensenova-6.9-flash",
            "masked": 1,
            "usage_json": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            "response_json": {"finish_reason": "stop", "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
            "started_at": "2026-12-23T10:00:00",
            "finished_at": "2026-12-23T10:00:02",
        },
    )
    service = AiService(env["repo"], env["paths"], env["settings"])
    rows = service.calls()
    assert rows[0]["id"] == call_id
    assert rows[0]["type_label"] == "跨文书语义审核"
    assert rows[0]["prompt_tokens"] == 120 and rows[0]["completion_tokens"] == 30 and rows[0]["total_tokens"] == 150
    assert rows[0]["duration_ms"] == 2000
    detail = service.call_detail(call_id)
    assert detail is not None and detail["call"]["total_tokens"] == 150


# ------------------------------------------------------------------ 校对流水线
@needs_cn_font
def test_pipeline_text_pdf_finds_identity_and_rules(env):
    case_id = make_case(env)
    pdf_path = env["paths"].data_dir / "nursing.pdf"
    _text_pdf(pdf_path, [
        ["护理记录单", "患者姓名：张三    住院号：T999999", "科室：产科    床号：12    入院日期：2026-11-28"],
        ["2026-11-28 15:44 患者神志清楚，生命体征平稳，无特殊不适，继续观察。", "准确记录24小时出入量。"],
    ])
    document_id = env["documents"].import_files([pdf_path], case_id=case_id, operator=OP)[0]["document_id"]
    env["documents"].set_doc_type(document_id, "HL", operator=OP)
    summary = env["proofreader"].proofread_case(case_id, operator=OP)
    assert summary["documents"][0]["document_id"] == document_id
    # 表头姓名/住院号与登记不一致 → 复核项
    reviews = env["repo"].list("review_item", "document_id = ?", (document_id,))
    assert any(r["source"] == "identity" for r in reviews)
    # 文字块已入库
    assert env["repo"].count("ocr_block") >= 3
    # 规则执行过（HL 类规则跑过但大多因缺模板/缺字段跳过）
    assert env["repo"].count("rule_run", "case_id = ?", (case_id,)) > 0
    doc = env["documents"].get(document_id)
    assert doc["conclusion"] == "待人工复核" and doc["status"] == "done"
    # 重跑：复核项重建、已处理问题项按 loc_key 回填
    rid = env["repo"].list("issue", "case_id = ?", (case_id,))
    if rid:
        env["repo"].update("issue", rid[0]["id"], {"status": "done", "handled_by": "甲"})
    env["proofreader"].proofread_case(case_id, operator=OP)
    assert env["repo"].count("review_item", "document_id = ? AND source = 'identity'", (document_id,)) == 1


@needs_cn_font
def test_text_pdf_skips_ocr_by_default(env):
    from chartproof.core.ocr import NullOcrBackend
    from chartproof.services.recognize import Recognizer

    class CountingBackend(NullOcrBackend):
        calls = 0

        def recognize(self, image):
            type(self).calls += 1
            return []

    pdf_path = env["paths"].data_dir / "text_only.pdf"
    _text_pdf(pdf_path, [["体温单", "患者姓名：测试患者甲    住院号：T000001", "2026-11-28 15:33 体温 36.5 脉搏 100 呼吸 20 血压 114/74", "准确记录24小时出入量。" * 3]])
    backend = CountingBackend()
    recognizer = Recognizer(env["settings"], backend=backend)
    outputs = recognizer.pdf_pages(pdf_path, env["paths"].data_dir / "pdf_out", check_cancel=None)
    assert outputs and all(o.pipeline == "text_pdf" and o.is_text_pdf for o in outputs)
    assert CountingBackend.calls == 0, "文字层有效的 PDF 默认不应调用 OCR"
    # 仅在显式开启首页抽样核对时才调用 OCR 做校验
    env["settings"].update({"ocr.verify_text_layer": True})
    recognizer2 = Recognizer(env["settings"], backend=backend)
    recognizer2.pdf_pages(pdf_path, env["paths"].data_dir / "pdf_out2", check_cancel=None)
    assert CountingBackend.calls >= 1


@needs_cn_font
def test_pipeline_ai_case_rag_audit_creates_review_items(env, monkeypatch):
    case_id = make_case(env)
    pdf_path = env["paths"].data_dir / "cc.pdf"
    _text_pdf(pdf_path, [["产程记录", "姓名：测试患者甲 病案号：T000001", "2026-12-20 13:06 孕妇行分娩镇痛，胎心140。"]])
    document_id = env["documents"].import_files([pdf_path], case_id=case_id, operator=OP)[0]["document_id"]
    env["documents"].set_doc_type(document_id, "CC", operator=OP)
    env["settings"].update({"llm.enabled": True, "llm.mask": True, "llm.timeout": 3}, operator=OP)
    proofreader = env["proofreader"]
    monkeypatch.setattr(proofreader.ai, "semantic_check", lambda *a, **k: None)
    found = {
        "findings": [
            {
                "issue_type": "missing_required",
                "rule_ref": {"chunk_id": "STD-R83", "quote": "评估频次、时机、内容需符合规范要求"},
                "evidences": [{"doc_code": "CC", "page": 1, "quote": "孕妇行分娩镇痛"}],
                "missing_check": {"metric": "pain_score_mentions", "actual": 0},
                "severity": "高",
                "reason": "分娩镇痛后无疼痛评分",
                "suggestion": "补齐疼痛评分",
            }
        ],
        "call_id": 77,
    }
    monkeypatch.setattr(proofreader.ai, "semantic_audit_case", lambda *a, **k: found)
    summary = proofreader.proofread_case(case_id, operator=OP)
    assert summary["reviews"] >= 1
    rows = [r for r in env["repo"].list("review_item", "case_id = ?", (case_id,)) if r["reason_type"] == "AI 语义审核提示"]
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "ai" and row["document_id"] == document_id and row["page_id"]
    assert row["rule_no"] == "STD-R83" and row["ai_call_id"] == 77

    def boom(*a, **k):
        raise AiError("模拟接口失败")

    monkeypatch.setattr(proofreader.ai, "semantic_audit_case", boom)
    summary2 = proofreader.proofread_case(case_id, operator=OP)
    assert summary2["documents"][0]["document_id"] == document_id


def test_pipeline_photo_unreadable(env, tmp_path):
    case_id = make_case(env)
    p = tmp_path / "photo.jpg"
    make_jpg(p)
    document_id = env["documents"].import_files([p], case_id=case_id, operator=OP)[0]["document_id"]
    summary = env["proofreader"].proofread_case(case_id, operator=OP)
    assert summary["documents"][0]["conclusion"] == "无法校对"
    assert env["repo"].count("review_item", "document_id = ? AND source = 'quality'", (document_id,)) >= 1  # 空白页质量提示
    doc = env["documents"].get(document_id)
    assert doc["status"] == "done" and doc["conclusion_reason"]


def test_pipeline_via_task_queue(env):
    case_id = make_case(env)
    p = env["paths"].data_dir / "one.pdf"
    _text_pdf(p, [["体温单", "患者姓名：测试患者甲"]])
    document_id = env["documents"].import_files([p], case_id=case_id, operator=OP)[0]["document_id"]
    queue = TaskQueue(env["repo"])
    register_tasks(queue, env["proofreader"])
    task_id = queue.submit("proofread_document", {"document_id": document_id, "case_id": case_id}, object_type="document", object_id=document_id, label="单份校对")
    queue.wait(task_id, timeout=30)
    task = queue.get(task_id)
    assert task["status"] == "done", task.get("error_message")
    assert env["documents"].get(document_id)["conclusion"]
    queue.shutdown(wait=True)


def test_staff_and_operator_session(env):
    service = StaffService(env["repo"])
    session = OperatorSession(env["repo"])
    assert session.roster_empty
    staff_id = service.save({"name": "护士长甲", "staff_no": "N001", "role": "护士"}, operator=OP)
    assert not session.roster_empty
    session.select(staff_id, remember=True)
    assert session.current.name == "护士长甲"
    env["settings"].load()
    assert env["settings"].get("operator.last_staff_id") == staff_id
    with pytest.raises(ValueError, match="岗位类别"):
        service.save({"name": "医生乙", "role": "护士长"}, operator=OP)
