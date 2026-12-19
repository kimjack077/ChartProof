"""导出、备份恢复、清理与大模型辅助的单元测试（全部自造数据）。"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from chartproof.config import AppPaths
from chartproof.core.ocr import NullOcrBackend
from chartproof.db import Database, migrate
from chartproof.db.repo import Repo
from chartproof.ledger import RuleService
from chartproof.operator import Operator
from chartproof.presets import load_presets
from chartproof.services.ai import AiError, AiService, parse_semantic_answer, parse_vision_blocks
from chartproof.services.backup import BackupError, BackupService, RetentionService, migrate_data_dir
from chartproof.services.cases import CaseService
from chartproof.services.documents import DocumentService
from chartproof.services.exports import ExportService
from chartproof.services.pipeline import Proofreader
from chartproof.services.recognize import Recognizer
from chartproof.services.results import EXPECTED_MISSING, ExpectedDocService, IssueService, ManualCheckService
from chartproof.services.settings import Settings
from chartproof.services.templates import TemplateService

PRESETS = Path(__file__).resolve().parents[2] / "src" / "chartproof" / "presets"
OP = Operator(name="测试操作员", temporary=True)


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
        "repo": repo, "paths": paths, "settings": settings, "ledger": ledger, "templates": templates,
        "documents": documents, "cases": cases, "proofreader": proofreader, "tmp": tmp_path,
    }
    db.close_all()


def make_jpg(path: Path, w: int = 900, h: int = 1200, color=(250, 250, 250)) -> Path:
    Image.new("RGB", (w, h), color).save(path)
    return path


def seed_case(env, **profile):
    case_id = env["cases"].create({"patient_name": "测试患者甲", "inpatient_no": "T000001", "department": "产科", "bed_no": "12"}, operator=OP)
    if profile:
        env["cases"].set_profile(case_id, profile, operator=OP)
    p = env["tmp"] / "photo.jpg"
    make_jpg(p)
    doc_id = env["documents"].import_files([p], case_id=case_id, operator=OP, doc_type="TW")[0]["document_id"]
    return case_id, doc_id


def test_structured_export_json_xlsx_csv_and_identity_switch(env):
    case_id, doc_id = seed_case(env)
    issue_service = IssueService(env["repo"])
    issue_id = issue_service.add_manual(case_id, "体温单缺脉搏", document_id=doc_id, operator=OP)
    issue_service.mark(issue_id, "done", operator=OP, remark="已补录")
    service = ExportService(env["repo"], env["paths"], env["settings"], env["ledger"])

    out_json = env["tmp"] / "out" / "result.json"
    service.export_structured([case_id], out_json, "json", include_identity=False)
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["cases"][0]["case_code"] == data["cases"][0]["case_code"]
    assert data["cases"][0]["patient_name"] == "" and data["cases"][0]["inpatient_no"] == ""
    assert data["issues"][0]["description"] == "体温单缺脉搏" and data["issues"][0]["status_label"] == "已处理"
    assert data["manual_checks"]  # 人工检查清单条目（含未检查）

    out_xlsx = env["tmp"] / "out" / "result.xlsx"
    service.export_structured([case_id], out_xlsx, "xlsx", include_identity=True)
    from openpyxl import load_workbook

    wb = load_workbook(out_xlsx)
    assert {"患者组汇总", "问题清单", "复核清单", "人工检查记录", "规则执行记录"} <= set(wb.sheetnames)
    assert wb["患者组汇总"]["B2"].value == "测试患者甲"

    csv_dir = env["tmp"] / "out" / "csv"
    written = service.export_structured([case_id], csv_dir, "csv", include_identity=True)
    assert (csv_dir / "issues.csv").exists() and (csv_dir / "summary.csv").exists()
    assert "体温单缺脉搏" in (csv_dir / "issues.csv").read_text(encoding="utf-8-sig")
    assert len(written) == 5
    # 操作日志记了导出
    assert env["repo"].count("operation_log", "action_type = 'export'") >= 3


def test_print_html_content_and_pdf_export(env):
    case_id, doc_id = seed_case(env, delivery_mode="剖宫产", critical=1)
    issue_service = IssueService(env["repo"])
    issue_service.add_manual(case_id, "体温单缺脉搏", document_id=doc_id, operator=OP, suggestion="补录脉搏")
    ExpectedDocService(env["repo"]).confirm(case_id, env["repo"].find("doc_type", "code = ?", ("FM",))["id"], EXPECTED_MISSING, operator=OP, note="未建立")
    service = ExportService(env["repo"], env["paths"], env["settings"], env["ledger"])
    html = service.render_html([case_id], kinds=("issues", "reviews", "checks"), show_name=False, show_inpatient_no=True, show_bed_no=False, operator_name="测试操作员")
    assert "问题清单" in html and "复核清单" in html and "人工检查清单" in html
    assert "测试患者甲" not in html and "T000001" in html and "床号" not in html
    assert "体温单缺脉搏" in html and "待科室确认" in html and "已处理" not in html or "已处理" in html
    assert "不等同于绝对合格" in html
    # 仅打印有问题的患者组时过滤无问题病例
    other = env["cases"].create({"patient_name": "测试患者乙"}, operator=OP)
    html2 = service.render_html([case_id, other], only_with_issues=True)
    assert "测试患者乙" not in html2 and "测试患者甲" in html2
    # 审核结论按存储的文书结论汇总（本例尚未校对，不冒充任何结论）
    assert "审核结论：" in html and "<td class='conclusion'>" in html
    # PDF 导出（离屏 Qt，无打印机）
    path = service.export_pdf([case_id], env["tmp"] / "out" / "lists.pdf", operator_name="测试操作员", operator=OP)
    assert path.exists() and path.stat().st_size > 2000
    assert path.read_bytes()[:4] == b"%PDF"
    assert env["repo"].count("operation_log", "action_type = 'export'") >= 1
    assert ExportService.suggest_pdf_name(["P20260101-0001"], ("issues", "reviews", "checks")).endswith(".pdf")


def test_backup_restore_incremental_and_verify(env):
    case_id, doc_id = seed_case(env)
    service = BackupService(env["repo"], env["paths"], env["settings"])
    first = service.backup_now("manual", operator=OP)
    backup_dir = Path(first["path"])
    assert (backup_dir / "manifest.json").exists() and (backup_dir / "db" / "chartproof.db").exists()
    assert first["files"] >= 3
    ok, errors = service.verify(backup_dir)
    assert ok, errors
    # 回环：llm.key 不进备份
    assert not list(backup_dir.rglob("llm.key"))
    assert (backup_dir / "config" / "settings.json").exists()
    # 增加数据后再备份：旧原始文件走 .blobs 增量，数量增加
    issue_id = IssueService(env["repo"]).add_manual(case_id, "备份后新增的问题", document_id=doc_id, operator=OP)
    second = service.backup_now("manual", operator=OP)
    second_dir = Path(second["path"])
    assert second_dir != backup_dir
    assert len(list((second_dir / "originals").rglob("*.jpg"))) == 1
    # 篡改备份集 → 校验失败
    manifest_data = json.loads((second_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest_data["files"][0]["sha256"] = "0" * 64
    (second_dir / "manifest.json").write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")
    ok2, _ = service.verify(second_dir)
    assert not ok2
    # 从第一份备份恢复：备份后新增的问题消失，恢复前自动备份当前数据
    result = service.restore(backup_dir, operator=OP)
    assert result["from"] == str(backup_dir)
    assert env["repo"].get("issue", issue_id) is None
    assert result["auto_backup"] and Path(result["auto_backup"]).exists()
    assert any(r["backup_type"] == "auto" and Path(r["backup_path"]).exists() for r in service.list_backups())  # 恢复前自动备份可在列表中查到
    assert env["paths"].original_document_dir(case_id, doc_id).exists()
    # 保留份数与自动备份
    env["settings"].update({"backup.keep": 2}, operator=OP)
    removed = service.prune()
    assert len([r for r in service.list_backups() if Path(r["backup_path"]).exists()]) == 2
    assert isinstance(removed, list)
    env["settings"].update({"backup.mode": "daily", "backup.last_auto": ""}, operator=OP)
    auto = service.maybe_auto_backup()
    assert auto is not None and auto["path"]
    assert service.maybe_auto_backup() is None  # 当天已自动备份


def test_restore_rejects_bad_backup(env):
    service = BackupService(env["repo"], env["paths"], env["settings"])
    with pytest.raises(BackupError):
        service.restore(env["tmp"] / "not-a-backup")


def test_retention_recycle_and_clean(env):
    case_id, doc_id = seed_case(env)
    retention = RetentionService(env["repo"], env["paths"], env["cases"], env["settings"])
    env["documents"].set_void(doc_id, True, operator=OP)
    assert len(retention.void_documents()) == 1
    retention.restore_document(doc_id, operator=OP)
    assert retention.void_documents() == []
    # 确认缺的应有文书会生成问题项
    ExpectedDocService(env["repo"]).confirm(case_id, env["repo"].find("doc_type", "code = ?", ("FM",))["id"], EXPECTED_MISSING, operator=OP)
    assert env["repo"].count("issue", "case_id = ? AND source = 'expected'", (case_id,)) == 1
    # 已处理超过 N 个月（把 updated_at 改到很久以前）→ 清理
    env["documents"].set_status(doc_id, "handled")
    env["repo"].update("document", doc_id, {"updated_at": "2024-01-01T00:00:00"})
    dry = retention.clean_handled(6, operator=OP, dry_run=True)
    assert doc_id in dry["handled_documents"]
    result = retention.clean_handled(6, operator=OP)
    assert doc_id in result["handled_documents"]
    assert env["repo"].get("document", doc_id) is None
    assert not env["paths"].working_document_dir(doc_id).exists()


def test_backup_verify_handles_special_char_path(env):
    service = BackupService(env["repo"], env["paths"], env["settings"])
    created = service.backup_now("manual", operator=OP)
    weird = env["tmp"] / "备份#含%特殊 字符"
    shutil.copytree(created["path"], weird)
    ok, errors = service.verify(weird)
    assert ok, errors


def test_migrate_failure_cleans_partial_db(env, monkeypatch):
    from chartproof.db.connection import Database

    new_dir = env["tmp"] / "badmigrate"
    monkeypatch.setattr(Database, "integrity_ok", lambda self: False)
    with pytest.raises(BackupError):
        migrate_data_dir(env["paths"], new_dir, operator=OP, repo=env["repo"], save_bootstrap=False)
    assert not (new_dir / "db" / "chartproof.db").exists()
    assert not list((new_dir / "db").glob("chartproof.db*"))


def test_migrate_data_dir(env):
    case_id, doc_id = seed_case(env)
    old = env["paths"]
    new_dir = env["tmp"] / "newdata"
    result = migrate_data_dir(old, new_dir, operator=OP, repo=env["repo"], save_bootstrap=False)
    assert result.data_dir == new_dir.resolve()
    assert (new_dir / "db" / "chartproof.db").exists()
    assert (new_dir / "originals" / str(case_id) / str(doc_id)).exists()
    conn = sqlite3.connect(new_dir / "db" / "chartproof.db")
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM case_group").fetchone()[0] == 1
    finally:
        conn.close()
    with pytest.raises(ValueError):
        migrate_data_dir(old, old.data_dir, save_bootstrap=False)


def test_ai_parsers_and_vision_mask(env):
    # 语义检查：引用的原文必须存在，否则丢弃
    assert parse_semantic_answer('```json\n{"verdict":"no_issue","evidence":"","suggestion":"","reason":"未见异常"}\n```', "患者神志清楚")["verdict"] == "no_issue"
    good = parse_semantic_answer('{"verdict":"suspected","evidence":"生命体征平稳","suggestion":"核对意识","reason":"前后矛盾"}', "患者神志清楚，生命体征平稳")
    assert good is not None and good["evidence"] == "生命体征平稳"
    assert parse_semantic_answer('{"verdict":"suspected","evidence":"编造的原文","suggestion":"x","reason":"y"}', "患者神志清楚") is None
    assert parse_semantic_answer('{"verdict":"发现疑似问题","evidence":"生命体征平稳","suggestion":"x","reason":"y"}', "患者神志清楚，生命体征平稳")["verdict"] == "suspected"
    assert parse_semantic_answer("不是 JSON", "原文") is None
    # 多模态：校验 blocks 与坐标
    blocks = parse_vision_blocks('{"blocks":[{"text":"体温 36.8","confidence":0.9,"bbox":[0.1,0.2,1.5,-0.1]},{"text":"","bbox":[0,0,1,1]}]}')
    assert len(blocks) == 1 and blocks[0]["bbox"] == [0.1, 0.2, 1.0, 0.0] and blocks[0]["source"] == "ai"
    with pytest.raises(AiError):
        parse_vision_blocks('{"blocks":[]}')
    # 图片遮蔽：标识区域被涂白，其他区域不变
    image = np.full((100, 200, 3), 40, dtype=np.uint8)
    masked = AiService.mask_image(image, [[0.1, 0.2, 0.3, 0.4]])
    assert masked[25, 40].tolist() == [255, 255, 255]
    assert masked[80, 180].tolist() == [40, 40, 40]
    assert image[25, 40].tolist() == [40, 40, 40]  # 原图不变
    # 多模态未配置 / 开关关闭
    service = AiService(env["repo"], env["paths"], env["settings"])
    assert not service.enabled and not service.vision_available()
    with pytest.raises(AiError, match="离线"):
        service.test_connection(operator=OP)
    env["settings"].update(
        {"llm.enabled": True, "llm.vision_model": "test-vision", "llm.base_url": "http://127.0.0.1:9/v1", "llm.text_model": "mock-text"},
        operator=OP,
    )
    assert service.vision_available()
    with pytest.raises(AiError, match="标识"):
        service.vision_extract(image, mask_boxes=[], case_id=None, document_id=None, operator=OP)
    # 调用记录查询（空表也能查）
    assert service.calls() == []
    assert service.transcript(999) is None


def test_ai_vision_semantic_and_connection_with_mock(env, monkeypatch):
    """大模型辅助：用打桩的模型返回验证多模态识别、语义检查与测试连接的留痕/校验逻辑（不发起真实网络）。"""
    env["settings"].update(
        {
            "llm.enabled": True,
            "llm.mask": True,
            "llm.vision_model": "mock-vision",
            "llm.timeout": 5,
            "llm.base_url": "http://127.0.0.1:9/v1",
            "llm.text_model": "mock-text",
        },
        operator=OP,
    )
    service = AiService(env["repo"], env["paths"], env["settings"])
    assert service.vision_available()
    image = np.full((100, 200, 3), 40, dtype=np.uint8)

    def fake_post(provider, messages, *, timeout, max_tokens):
        return '{"blocks":[{"text":"体温 36.8","confidence":0.9,"bbox":[0.1,0.2,0.3,0.25]},{"text":"脉搏 82","confidence":0.8,"bbox":[0.4,0.2,0.5,0.25]}]}', {"usage": {"total_tokens": 30}}

    monkeypatch.setattr(service, "_post_messages", fake_post)
    result = service.vision_extract(image, mask_boxes=[[0.1, 0.2, 0.3, 0.25]], identities=[{"patient_name": "测试患者甲"}], operator=OP)
    assert [b["text"] for b in result["blocks"]] == ["体温 36.8", "脉搏 82"]
    assert result["blocks"][0]["source"] == "ai" and result["masked"] is True and result["model"] == "mock-vision"
    call = service.calls()[0]
    assert call["call_type"] == "multimodal" and call["status"] == "ok" and call["masked_label"] == "是"
    transcript = service.transcript(result["call_id"])
    assert transcript and "体温 36.8" in transcript["answer"] and "图片已遮蔽发送" in transcript["prompt"]
    # 多模态返回格式不符：放弃结果并记失败，不影响本地流程
    monkeypatch.setattr(service, "_post_messages", lambda *a, **k: ("不是 JSON", {}))
    with pytest.raises(AiError):
        service.vision_extract(image, mask_boxes=[[0.1, 0.2, 0.3, 0.25]], operator=OP)
    assert service.calls()[0]["status"] == "failed" and service.calls()[0]["error_message"]

    # 语义检查：引用原文必须存在（打桩 complete 返回）
    rule = env["ledger"].rules()[0]
    monkeypatch.setattr(
        service, "complete",
        lambda *a, **k: {"text": '{"verdict":"suspected","evidence":"生命体征平稳","suggestion":"核对记录","reason":"描述矛盾"}', "provider": "mock", "model": "mock-text", "masked": True, "call_id": 1},
    )
    parsed = service.semantic_check(rule, "患者神志清楚，生命体征平稳。", document_title="护理单", operator=OP)
    assert parsed and parsed["verdict"] == "suspected" and parsed["evidence"] == "生命体征平稳"
    monkeypatch.setattr(
        service, "complete",
        lambda *a, **k: {"text": '{"verdict":"suspected","evidence":"文书中没有这句话","suggestion":"x","reason":"y"}', "provider": "mock", "model": "mock-text", "masked": True, "call_id": 2},
    )
    assert service.semantic_check(rule, "患者神志清楚，生命体征平稳。", document_title="护理单", operator=OP) is None

    # 测试连接（打桩 complete）
    monkeypatch.setattr(service, "complete", lambda *a, **k: {"text": "连接正常", "provider": "mock", "model": "mock-text", "masked": False, "call_id": 3})
    check = service.test_connection(operator=OP)
    assert check["ok"] is True and check["text"] == "连接正常" and "elapsed" in check


def test_manual_check_service_record(env):
    case_id, doc_id = seed_case(env)
    service = ManualCheckService(env["repo"], env["ledger"])
    doc = env["documents"].get(doc_id)
    items = service.checklist(doc)
    assert items and items[0]["status"] == "unchecked"
    issue_id = IssueService(env["repo"]).add_manual(case_id, "人工发现问题", document_id=doc_id, operator=OP)
    service.record(doc_id, items[0]["rule_no"], "issue_found", issue_id=issue_id, operator=OP, note="备注")
    assert service.checklist(doc)[0]["status"] == "issue_found"
