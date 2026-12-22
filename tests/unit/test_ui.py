"""识别校正与本地重跑、界面冒烟测试（pytest-qt 离屏；全部自造数据）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chartproof.config import AppPaths
from chartproof.operator import Operator
from chartproof.simdocs import generate_samples
from chartproof.ui.context import AppContext

FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
OP = Operator(name="测试操作员", temporary=True)
needs_cn_font = pytest.mark.skipif(not FONT_PATH.is_file(), reason="本机没有 simhei.ttf，无法生成中文 PDF 模拟样本")


@pytest.fixture
def ctx(tmp_path):
    paths = AppPaths(data_dir=tmp_path / "data", install=Path(__file__).resolve().parents[2])
    context = AppContext(paths)
    context.set_operator(OP)
    yield context
    context.close()


def _seed_case(context: AppContext, tmp_path: Path, *, which: str = "defects") -> tuple[int, Path, dict]:
    samples = generate_samples(tmp_path / "samples", with_defects=(which == "defects"), write_templates=False)
    card_dir = Path(samples[which]["dir"])
    card = json.loads((card_dir / "answer_card.json").read_text(encoding="utf-8"))
    ident = card["identity"]
    case_id = context.cases.create({"patient_name": ident["patient_name"], "inpatient_no": ident["inpatient_no"], "department": ident["department"], "bed_no": ident["bed_no"]}, operator=OP)
    context.cases.set_profile(case_id, card["profile"], operator=OP)
    for item in card["documents"]:
        result = context.documents.import_files([card_dir / item["file"]], case_id=case_id, operator=OP)[0]
        assert result["ok"], result
        v1 = context.repo.find("doc_template", "preset_key = ?", (f"{item['doc_type']}@v1",))
        context.documents.set_doc_type(result["document_id"], item["doc_type"], operator=OP, template_id=v1["id"] if v1 else None)
    return case_id, card_dir, card


@needs_cn_font
def test_block_and_field_correction_then_rerun(ctx, tmp_path):
    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="defects")
    ctx.proofreader.proofread_case(case_id, operator=OP)
    repo = ctx.repo
    assert repo.count("issue", "case_id = ? AND rule_no = 'R-FM-01'", (case_id,)) == 1
    assert repo.count("issue", "case_id = ? AND rule_no = 'R-TW-01'", (case_id,)) == 1

    # 1) OCR 文字校正：把分娩单“肠线”改成“舌下含服”，重跑本地规则后 R-FM-01 消失
    block = repo.find("ocr_block", "text = ?", ("肠线",))
    assert block is not None
    doc_id = ctx.corrections.correct_block(block["id"], "舌下含服", operator=OP)
    row = repo.get("ocr_block", block["id"])
    assert row["text"] == "舌下含服" and row["original_text"] == "肠线" and row["corrected_by"] == OP.name and row["corrected_at"]
    ctx.proofreader.rerun_rules(case_id, operator=OP)
    assert repo.count("issue", "case_id = ? AND rule_no = 'R-FM-01'", (case_id,)) == 0
    # 校正后的文字块在重跑后仍然保留（不重新识别覆盖）
    assert repo.get("ocr_block", block["id"])["text"] == "舌下含服"

    # 2) 字段值校正：把体温单空着的入院体温 adm_T 改为 36.8，重跑后 R-TW-01 的描述只剩其它缺失项（这里只剩这一项，因此问题消失）
    tw_doc_id = ctx.documents.list_for_case(case_id)[0]["id"]
    field = repo.find("field_value", "document_id = ? AND field_code = 'adm_T'", (tw_doc_id,))
    assert field is not None
    ctx.corrections.correct_field(field["id"], "36.8", operator=OP)
    ctx.proofreader.rerun_rules(case_id, operator=OP)
    assert repo.count("issue", "case_id = ? AND rule_no = 'R-TW-01'", (case_id,)) == 0
    # 人工修改的字段值在再次重跑后仍保留
    ctx.proofreader.rerun_rules(case_id, operator=OP)
    kept = repo.find("field_value", "document_id = ? AND field_code = 'adm_T' AND row_index = 0", (tw_doc_id,))
    assert kept is not None and kept["raw_text"] == "36.8" and kept["source"] == "manual" and kept["corrected_by"] == OP.name

    # 3) 人工新增记录行、删除记录行
    new_id = ctx.corrections.add_field_value(doc_id, "drug_route", "口服", operator=OP)
    assert repo.get("field_value", new_id)["raw_text"] == "口服"
    ctx.proofreader.rerun_rules(case_id, operator=OP)
    added = repo.list("field_value", "document_id = ? AND field_code = 'drug_route'", (doc_id,))
    manual_rows = [r for r in added if r["raw_text"] == "口服"]
    assert len(manual_rows) == 1 and manual_rows[0]["source"] == "manual"
    ctx.corrections.delete_field_value(manual_rows[0]["id"], operator=OP)
    assert repo.count("field_value", "document_id = ? AND field_code = 'drug_route' AND raw_text = '口服'", (doc_id,)) == 0


@needs_cn_font
def test_profile_change_reruns_expected_rules(ctx, tmp_path):
    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="standard")
    ctx.proofreader.proofread_case(case_id, operator=OP)
    assert ctx.repo.count("issue", "case_id = ?", (case_id,)) == 0
    # 把分娩方式改成剖宫产：应有文书规则 R-ALL-92 要求待产单（已在场），R-ALL-91（顺产）不再适用
    ctx.cases.set_profile(case_id, {"delivery_mode": "剖宫产"}, operator=OP)
    ctx.proofreader.rerun_rules(case_id, operator=OP)
    runs = {r["rule_no"]: r for r in ctx.repo.list("rule_run", "case_id = ? AND rule_no IN ('R-ALL-91','R-ALL-92')", (case_id,))}
    assert "不适用" in (runs.get("R-ALL-91", {}).get("reason") or "")
    assert runs.get("R-ALL-92", {}).get("status") == "miss"


@needs_cn_font
def test_main_window_and_workbench_flow(ctx, tmp_path, qtbot):
    from chartproof.ui.main_window import MainWindow

    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="defects")
    ctx.proofreader.proofread_case(case_id, operator=OP)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(50)
    assert window.cases_table.rowCount() == 1 and window.current_case_id == case_id
    wb = window.workbench
    assert wb.case_id == case_id and wb.docs_list.count() == 12
    assert wb.issues_table.rowCount() == ctx.repo.count("issue", "case_id = ?", (case_id,))
    assert wb.issues_table.rowCount() >= 7
    assert wb.fields_table.rowCount() > 10 and wb.checks_table.rowCount() > 0 and wb.runs_table.rowCount() > 0
    assert wb.expected_table.rowCount() >= 3
    # 选中问题项 → 自动定位到对应文书与页
    wb.issues_table.selectRow(0)
    qtbot.wait(20)
    assert wb.doc_id is not None and wb.page_index >= 1
    # 标记已处理（通过界面方法）
    issue_id = wb.issues_table.item(0, 0).data(0x0100)
    wb.mark_issues("done")
    qtbot.wait(20)
    assert ctx.repo.get("issue", int(issue_id))["status"] == "done"
    assert ctx.repo.get("issue", int(issue_id))["handled_by"] == OP.name
    # 选中文字块 → 显示编辑框
    first_block = next(iter(wb._blocks))
    wb._on_block_clicked(first_block)
    assert wb.block_edit.isEnabled() and wb.btn_save_block.isEnabled()
    # 搜索文字
    wb.search_edit.setText("卡孕栓")
    rows = ctx.documents.search_text("卡孕栓", case_id=case_id)
    assert rows and rows[0]["document_id"]
    wb.locate(rows[0]["document_id"], rows[0]["page_index"], rows[0]["bbox"], text=rows[0]["text"])
    qtbot.wait(20)
    assert wb.doc_id == rows[0]["document_id"] and wb.page_index == rows[0]["page_index"]
    # 列表筛选
    window.conclusion_combo.setCurrentIndex(window.conclusion_combo.findData("不合格"))
    qtbot.wait(20)
    assert window.cases_table.rowCount() == 1
    window.conclusion_combo.setCurrentIndex(window.conclusion_combo.findData("无法校对"))
    qtbot.wait(20)
    assert window.cases_table.rowCount() == 0
    window.close()


@needs_cn_font
def test_workbench_proofread_via_task_queue(ctx, tmp_path, qtbot):
    from chartproof.ui.main_window import MainWindow

    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="defects")
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(30)
    wb = window.workbench
    assert wb.case_id == case_id
    task_id = wb.start_proofread(None)
    assert task_id is not None
    qtbot.waitUntil(lambda: wb._task_id is None, timeout=60000)
    qtbot.wait(30)
    assert ctx.repo.count("issue", "case_id = ?", (case_id,)) >= 7
    assert ctx.repo.count("rule_run", "case_id = ?", (case_id,)) > 0
    assert wb.conclusion_label.text().startswith("结论：不合格")
    window.close()


@needs_cn_font
def test_ledger_and_template_windows(ctx, tmp_path, qtbot):
    from chartproof.ui.ledger_window import LedgerWindow
    from chartproof.ui.template_window import TemplateWindow

    ledger = LedgerWindow(ctx)
    qtbot.addWidget(ledger)
    ledger.show()
    qtbot.wait(20)
    assert ledger.types_table.rowCount() == 94
    assert ledger.rules_table.rowCount() >= 70
    ledger.rules_table.selectRow(0)
    qtbot.wait(20)
    assert ledger.rule_detail.toPlainText() and ledger.cases_table.rowCount() > 0
    ledger.tabs.setCurrentIndex(0)
    ledger.types_table.selectRow(0)
    qtbot.wait(20)
    assert "【" in ledger.type_detail.toPlainText()
    assert ledger.qual_table.rowCount() == 95
    ledger.qual_table.selectRow(0)
    qtbot.wait(20)
    assert "【QS-01】" in ledger.qual_detail.toPlainText()
    ledger.close()

    template_window = TemplateWindow(ctx)
    qtbot.addWidget(template_window)
    template_window.show()
    qtbot.wait(20)
    assert template_window.templates_table.rowCount() == 22  # 12 类当前启用版本 + 10 个已停用的模拟 v1 版本
    assert template_window.fields_table.rowCount() > 0
    sample = generate_samples(tmp_path / "sample1", with_defects=False, write_templates=False)
    sample_pdf = Path(sample["standard"]["dir"]) / sample["standard"]["documents"][0]
    template_window.load_sample(sample_pdf)
    qtbot.wait(30)
    assert template_window.sample_lines and template_window.result_table.rowCount() > 0
    template_window.close()


def test_auto_operator_without_login(ctx):
    """启动无需登录/选择操作人：默认本机操作人；有记住的人员时沿用。"""
    from chartproof.launch import _auto_operator

    ctx.set_operator(Operator(name=""))
    _auto_operator(ctx)
    assert ctx.operator.name == "本机操作人" and ctx.operator.is_set
    staff_id = ctx.staff.save({"name": "张护士", "role": "护士"}, operator=ctx.operator)
    ctx.session.select(staff_id, remember=True)
    ctx.set_operator(Operator(name=""))
    _auto_operator(ctx)
    assert ctx.operator.name == "张护士"


def test_single_instance_lock_per_data_dir(tmp_path):
    """同一数据目录只允许一个实例持锁；释放后可以再次获取。"""
    from chartproof.launch import _acquire_instance_lock

    paths = AppPaths(data_dir=tmp_path / "data", install=Path(__file__).resolve().parents[2])
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    first = _acquire_instance_lock(paths)
    assert first is not None
    try:
        assert _acquire_instance_lock(paths) is None
    finally:
        first.unlock()
    again = _acquire_instance_lock(paths)
    assert again is not None
    again.unlock()


def test_batch_proofread_poll_reports_failures(ctx, qtbot, monkeypatch):
    """批量校对结束时应区分成功/失败/取消并明确提示，而不是一律“已完成”。"""
    from chartproof.ui import main_window as mw

    window = mw.MainWindow(ctx)
    qtbot.addWidget(window)
    statuses = {1: {"status": "done"}, 2: {"status": "failed", "error_message": "模拟失败"}, 3: {"status": "cancelled"}}
    monkeypatch.setattr(ctx.queue, "get", lambda task_id: statuses.get(task_id))
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(mw, "warn", lambda parent, text, title="提示": warnings.append((title, text)))
    window._batch_tasks = {1, 2, 3}
    window._batch_total = 3
    window._poll_batch()
    assert window._batch_done == 1 and window._batch_failed == 1 and window._batch_cancelled == 1
    assert warnings and "失败 1 个" in warnings[0][1] and "取消 1 个" in warnings[0][1]
    assert window._batch_total == 3 and "批量校对结束" in window.statusBar().currentMessage()
    window.close()


def test_main_window_welcome_and_guide_when_no_cases(ctx, qtbot):
    """没有患者组时显示“三步开始使用”欢迎页与流程引导条，不弹登录/操作人对话框。"""
    from chartproof.ui.main_window import MainWindow

    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(20)
    assert window.stack.currentWidget() is window.welcome
    assert "① 导入文书" in window.guide_label.text() and "开始校对" in window.guide_label.text()
    assert window.btn_welcome_demo.text().startswith("载入演示病例")
    window.close()


@needs_cn_font
def test_reopen_data_dir_after_proofread_keeps_template_fields(ctx, tmp_path):
    """同一数据目录再次启动（桌面版重开 / 网页版 PDF 导出子进程）不再触发模板字段外键失败。"""
    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="defects")
    ctx.proofreader.proofread_case(case_id, operator=OP)
    before = [r["id"] for r in ctx.repo.list("template_field", "1=1", order="id")]
    refs = [r["template_field_id"] for r in ctx.repo.list("field_value", "template_field_id IS NOT NULL", order="id")]
    assert before and refs
    ctx.close()
    reopened = AppContext(ctx.paths)
    try:
        after = {r["id"] for r in reopened.repo.list("template_field", "1=1")}
        assert after == set(before)
        assert all(ref in after for ref in refs)
        assert reopened.repo.get("case_group", case_id) is not None
        assert reopened.repo.count("field_value", "document_id IN (SELECT id FROM document WHERE case_id = ?) AND template_field_id IS NOT NULL", (case_id,)) > 0
    finally:
        reopened.close()


def test_operator_dialog_and_manage_dialogs(ctx, qtbot):
    from chartproof.ui.manage_windows import (
        AiCallsDialog,
        BackupDialog,
        DictionariesDialog,
        LogsDialog,
        RecycleDialog,
        RosterDialog,
        SettingsDialog,
    )
    from chartproof.ui.operator_dialog import OperatorDialog

    dialog = OperatorDialog(ctx)
    dialog.temp_edit.setText("张护士")
    dialog._accept()
    assert dialog.result_operator is not None and dialog.result_operator.name == "张护士" and ctx.operator.name == "张护士"
    assert ctx.session.roster_empty

    for cls in (DictionariesDialog, RosterDialog, SettingsDialog, LogsDialog, AiCallsDialog, BackupDialog, RecycleDialog):
        widget = cls(ctx)
        qtbot.addWidget(widget)
        widget.show()
        qtbot.wait(10)
        widget.close()


@needs_cn_font
def test_merge_photo_documents(ctx, tmp_path):
    from PIL import Image

    def make(name: str) -> Path:
        p = tmp_path / name
        Image.new("RGB", (900, 1200), (250, 250, 250)).save(p)
        return p

    case_id = ctx.cases.create({"patient_name": "合并测试"}, operator=OP)
    d1 = ctx.documents.import_files([make("a.jpg"), make("b.jpg")], case_id=case_id, operator=OP)[0]["document_id"]
    d2 = ctx.documents.import_files([make("c.jpg")], case_id=case_id, operator=OP)[0]["document_id"]
    target = ctx.documents.merge_documents([d1, d2], target_id=d1, operator=OP)
    assert target == d1
    pages = ctx.documents.pages(d1)
    assert [p["original_page_no"] for p in pages] == [1, 2, 3]
    assert all(p["page_index"] == i + 1 for i, p in enumerate(pages))
    assert ctx.documents.get(d1)["page_count"] == 3
    assert ctx.documents.get(d2)["is_void"] == 1
    # 跨患者组或含 PDF 不能合并
    case2 = ctx.cases.create({"patient_name": "另一组"}, operator=OP)
    d3 = ctx.documents.import_files([make("d.jpg")], case_id=case2, operator=OP)[0]["document_id"]
    with pytest.raises(ValueError):
        ctx.documents.merge_documents([d1, d3], operator=OP)
    assert ctx.repo.count("operation_log", "action_type = 'import' AND object_id = ?", (d1,)) >= 1


@needs_cn_font
def test_auto_multimodal_appends_ai_blocks_and_reviews(ctx, tmp_path, monkeypatch):
    from PIL import Image

    from chartproof.services.ai import AiError

    settings = ctx.settings
    settings.update({"llm.enabled": True, "llm.vision_model": "mock-vision", "llm.auto_multimodal": True, "llm.mask": True}, operator=OP)
    case_id = ctx.cases.create({"patient_name": "测试患者甲", "inpatient_no": "T000001"}, operator=OP)
    p = tmp_path / "photo.jpg"
    Image.new("RGB", (900, 1200), (255, 255, 255)).save(p)
    doc_id = ctx.documents.import_files([p], case_id=case_id, operator=OP, doc_type="TW")[0]["document_id"]

    def fake_vision(image, *, mask_boxes=None, identities=None, case_id=None, document_id=None, operator=None):
        return {"blocks": [{"text": "AI 识别文字", "confidence": 0.88, "bbox": [0.1, 0.1, 0.4, 0.15], "source": "ai"}], "text": "AI 识别文字", "model": "mock-vision", "call_id": None, "masked": True, "elapsed": 0.1}

    monkeypatch.setattr(ctx.ai, "vision_extract", fake_vision)
    ctx.proofreader.proofread_case(case_id, operator=OP)
    blocks = ctx.documents.blocks(ctx.documents.page(doc_id, 1)["id"])
    assert any(b["text"] == "AI 识别文字" and b["source"] == "ai" for b in blocks)
    reviews = [r for r in ctx.repo.list("review_item", "document_id = ?", (doc_id,)) if r["reason_type"] == "多模态识别"]
    assert len(reviews) == 1 and reviews[0]["source"] == "ai"

    # 多模态失败：保留本地结果，并生成说明原因的 AI 复核项
    case2 = ctx.cases.create({"patient_name": "测试患者乙"}, operator=OP)
    doc2 = ctx.documents.import_files([p], case_id=case2, operator=OP, doc_type="TW")[0]["document_id"]

    def fail_vision(image, **kwargs):
        raise AiError("接口超时（模拟）")

    monkeypatch.setattr(ctx.ai, "vision_extract", fail_vision)
    ctx.proofreader.proofread_case(case2, operator=OP)
    failed_reviews = [r for r in ctx.repo.list("review_item", "document_id = ?", (doc2,)) if r["reason_type"] == "多模态识别"]
    assert len(failed_reviews) == 1 and "未完成" in failed_reviews[0]["description"]


@needs_cn_font
def test_print_scoped_documents_and_issue_filters(ctx, tmp_path, qtbot):
    from chartproof.ui.main_window import MainWindow

    case_id, _card_dir, _card = _seed_case(ctx, tmp_path, which="defects")
    ctx.proofreader.proofread_case(case_id, operator=OP)
    tw_doc = ctx.documents.list_for_case(case_id)[0]
    html = ctx.exports.render_html([case_id], document_ids=[tw_doc["id"]], show_name=True)
    assert "R-TW-01" in html or "入院体温" in html
    assert "R-FM-01" not in html and "R-DC-01" not in html
    assert "打印范围：所选文书（1 份）" in html
    pdf_path = ctx.exports.export_pdf([case_id], tmp_path / "scoped.pdf", document_ids=[tw_doc["id"]], operator=OP)
    assert pdf_path.exists() and pdf_path.read_bytes()[:4] == b"%PDF"

    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(30)
    wb = window.workbench
    total = wb.issues_table.rowCount()
    assert total >= 7
    # 按文书筛选问题清单
    idx = wb.issue_doc_filter.findData(tw_doc["id"])
    assert idx >= 0
    wb.issue_doc_filter.setCurrentIndex(idx)
    qtbot.wait(20)
    shown = wb.issues_table.rowCount()
    assert 0 < shown < total
    for row in range(shown):
        issue_id = wb.issues_table.item(row, 0).data(0x0100)
        assert ctx.repo.get("issue", int(issue_id))["document_id"] == tw_doc["id"]
    # 按问题类型筛选
    wb.issue_doc_filter.setCurrentIndex(0)
    qtbot.wait(10)
    pt_idx = next(i for i in range(wb.issue_pt_filter.count()) if wb.issue_pt_filter.itemData(i) is not None)
    wb.issue_pt_filter.setCurrentIndex(pt_idx)
    qtbot.wait(20)
    assert wb.issues_table.rowCount() > 0
    # 复制原文
    wb.issues_table.selectRow(0)
    qtbot.wait(10)
    from PySide6.QtWidgets import QApplication

    wb._copy_issue_text()
    assert QApplication.clipboard().text() or wb.issues_summary.text().startswith("已复制")
    # 新增的对话框可正常打开/管理
    from chartproof.ui.manage_windows import TaskQueueDialog
    from chartproof.ui.workbench import IdentitiesDialog, IdentityEditDialog

    task_dialog = TaskQueueDialog(ctx)
    qtbot.addWidget(task_dialog)
    task_dialog.reload()
    assert task_dialog.table.rowCount() >= 0
    identities = IdentitiesDialog(ctx, case_id)
    qtbot.addWidget(identities)
    edit = IdentityEditDialog(None)
    edit.baby_no.setText("B001")
    assert edit.values()["baby_no"] == "B001"
    ctx.cases.save_identity(case_id, {"role": "新生儿", "patient_name": "测试宝宝", "baby_no": "B001", "gender": "女"}, operator=OP)
    identities.reload()
    assert identities.table.rowCount() == 1
    window.close()


def test_rule_version_history_dialog(ctx, qtbot):
    from chartproof.ui.ledger_window import RuleVersionsDialog

    rule = next(r for r in ctx.rules.ledger().rules if r.rule_no == "R-TW-01")
    data = rule.model_dump(mode="json")
    data["name"] = data["name"] + "（测试修改）"
    saved, results = ctx.rules.save_rule(data, operator=OP, change_note="测试版本历史")
    assert results and all(r.passed for r in results)
    versions = ctx.rules.rule_versions("R-TW-01")
    assert versions and any("测试版本历史" in (v.get("change_note") or "") for v in versions)
    dialog = RuleVersionsDialog("R-TW-01", versions)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.wait(10)
    assert dialog.table.rowCount() == len(versions)
    assert "修改说明" in dialog.detail.toPlainText()
    dialog.close()


def test_settings_dialog_saves_quality_and_backup(ctx, qtbot, tmp_path):
    from chartproof.ui.manage_windows import SettingsDialog

    dialog = SettingsDialog(ctx)
    qtbot.addWidget(dialog)
    # 修改质量阈值与备份保留份数（不涉及网络）
    for key, widget in dialog._setting_widgets():
        if key == "quality.page_min_blocks":
            widget.setValue(7)
        if key == "backup.keep":
            widget.setValue(3)
        if key == "backup.location":
            widget.setText(str(tmp_path / "mybackup"))
    dialog._save()
    ctx.refresh_settings()
    assert ctx.settings.get("quality.page_min_blocks") == 7
    assert ctx.settings.get("backup.keep") == 3
    assert ctx.settings.get("backup.location") == str(tmp_path / "mybackup")
    assert ctx.backup.backup_root() == tmp_path / "mybackup"
    assert ctx.settings.llm_enabled is False  # 默认仍关闭
