"""病例工作台：病例概况与应有文书、文书与页面操作、原页预览与校正、问题/复核/人工检查/字段/规则执行/留痕。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chartproof.core.rules.conclusion import DISCLAIMER, NO_ISSUE
from chartproof.core.rules.context import PROFILE_LABELS
from chartproof.core.rules.values import format_value
from chartproof.services.ai import AI_LIVE, AiError
from chartproof.services.audit import PROOFREAD, RERUN_RULES
from chartproof.services.queries import REVIEW_SOURCE_LABELS, SEVERITY_ORDER
from chartproof.ui.helpers import (
    CONCLUSION_COLORS,
    RULE_STATUS_LABELS,
    SEVERITY_COLORS,
    STATUS_COLORS,
    confirm,
    current_data,
    fill_table,
    info,
    make_table,
    primary_button,
    selected_data,
    warn,
)
from chartproof.ui.preview import ImagePreview
from chartproof.util import json_loads

DELIVERY_MODES = ("顺产", "剖宫产", "顺转剖")
ISSUE_FILTER_STATUS = [("全部状态", None), ("待处理", "pending"), ("已处理", "done"), ("无需处理（误报）", "ignored")]
REVIEW_FILTER_STATUS = [("全部状态", None), ("待复核", "pending"), ("已关闭", "closed")]
SEVERITY_FILTER = [("全部严重程度", None), ("严重", "严重"), ("警告", "警告"), ("提示", "提示")]


# ---------------------------------------------------------------------- 病例概况与患者信息对话框
class ProfileDialog(QDialog):
    def __init__(self, case: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("病例概况")
        self.setMinimumWidth(380)
        profile = case.get("profile") or {}
        layout = QVBoxLayout(self)
        tip = QLabel("病例概况是许多规则的触发前提（应有文书、时点类、频次类规则）；可以稍后补充，未填写时相关规则只提示不判定。")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        form = QFormLayout()
        self.delivery = QComboBox()
        self.delivery.addItem("（未填）", "")
        for mode in DELIVERY_MODES:
            self.delivery.addItem(mode, mode)
        idx = self.delivery.findData(profile.get("delivery_mode") or "")
        self.delivery.setCurrentIndex(max(idx, 0))
        form.addRow("分娩方式", self.delivery)
        self.checks: dict[str, QCheckBox] = {}
        for key in ("analgesia", "critical", "surgery", "newborn_transfer", "discharged"):
            box = QCheckBox(PROFILE_LABELS.get(key, key))
            box.setChecked(bool(profile.get(key)))
            self.checks[key] = box
            form.addRow("", box)
        self.fetus = QSpinBox()
        self.fetus.setRange(0, 9)
        self.fetus.setSpecialValueText("（未填）")
        self.fetus.setValue(int(profile.get("fetus_count") or 0))
        form.addRow("胎数", self.fetus)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存并重跑相关规则")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        data: dict[str, Any] = {"delivery_mode": self.delivery.currentData() or None}
        for key, box in self.checks.items():
            # 未勾选的布尔项按“否”保存（明确填写），避免一直显示“概况未填写”
            data[key] = bool(box.isChecked())
        data["fetus_count"] = self.fetus.value() or None
        return data


class IdentityEditDialog(QDialog):
    def __init__(self, row: dict[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑患者组内其他身份" if row else "新增患者组内其他身份")
        self.setMinimumWidth(380)
        row = row or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.role = QComboBox()
        for role in ("新生儿", "母亲", "其他"):
            self.role.addItem(role, role)
        self.role.setCurrentIndex(max(self.role.findData(row.get("role") or "新生儿"), 0))
        self.patient_name = QLineEdit(row.get("patient_name") or "")
        self.inpatient_no = QLineEdit(row.get("inpatient_no") or "")
        self.baby_no = QLineEdit(row.get("baby_no") or "")
        self.gender = QComboBox()
        self.gender.addItem("（未填）", "")
        self.gender.addItem("男", "男")
        self.gender.addItem("女", "女")
        self.gender.setCurrentIndex(max(self.gender.findData(row.get("gender") or ""), 0))
        self.birth_time = QLineEdit(row.get("birth_time") or "")
        self.birth_time.setPlaceholderText("如 2026-11-28 16:30")
        self.note = QLineEdit(row.get("note") or "")
        form.addRow("身份", self.role)
        form.addRow("姓名", self.patient_name)
        form.addRow("住院号", self.inpatient_no)
        form.addRow("新生儿编号", self.baby_no)
        form.addRow("性别", self.gender)
        form.addRow("出生时间", self.birth_time)
        form.addRow("备注", self.note)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        return {
            "role": self.role.currentData(), "patient_name": self.patient_name.text().strip(), "inpatient_no": self.inpatient_no.text().strip(),
            "baby_no": self.baby_no.text().strip() or None, "gender": self.gender.currentData() or None, "birth_time": self.birth_time.text().strip() or None,
            "note": self.note.text().strip() or None,
        }


class IdentitiesDialog(QDialog):
    """患者组内的其他身份（为母婴/新生儿文书归组预留；归组方式待科室确认）。"""

    def __init__(self, ctx: Any, case_id: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.case_id = case_id
        self.setWindowTitle("患者组内其他身份（母婴/新生儿预留）")
        self.resize(720, 400)
        layout = QVBoxLayout(self)
        tip = QLabel("一个患者组可以登记多个身份（如新生儿）。母婴文书的具体归组方式待科室确认；这些身份用于表头身份核对与大模型辅助发送前的标识遮蔽。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.table = make_table(["身份", "姓名", "住院号", "新生儿编号", "性别", "出生时间", "备注"], parent=self)
        for col, width in ((0, 56), (1, 80), (2, 90), (3, 80), (4, 44), (5, 130), (6, 140)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_add = QPushButton("新增…")
        self.btn_edit = QPushButton("编辑…")
        btns.addWidget(self.btn_add)
        btns.addWidget(self.btn_edit)
        btns.addStretch(1)
        layout.addLayout(btns)
        self.table.itemDoubleClicked.connect(lambda _i: self._edit())
        self.btn_add.clicked.connect(self._add)
        self.btn_edit.clicked.connect(self._edit)
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.cases.identities(self.case_id)
        self._rows = {r["id"]: r for r in rows}
        fill_table(self.table, [([r.get("role") or "", r.get("patient_name") or "", r.get("inpatient_no") or "", r.get("baby_no") or "", r.get("gender") or "", r.get("birth_time") or "", r.get("note") or ""], r["id"], None, None) for r in rows])

    def _add(self) -> None:
        dialog = IdentityEditDialog(None, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.cases.save_identity(self.case_id, dialog.values(), operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _edit(self) -> None:
        row_id = current_data(self.table)
        row = self._rows.get(row_id) if row_id is not None else None
        if row is None:
            info(self, "请先选中一个身份。")
            return
        dialog = IdentityEditDialog(row, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.cases.save_identity(self.case_id, dialog.values(), identity_id=row["id"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()


class CaseInfoDialog(QDialog):
    def __init__(self, case: dict[str, Any], parent: QWidget | None = None, *, note_text: str = "", identities_callback: Any = None):
        super().__init__(parent)
        self.setWindowTitle("患者组信息")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        if note_text:
            tip = QLabel(note_text)
            tip.setWordWrap(True)
            tip.setStyleSheet("color: #7a2e0e; font-size: 11px;")
            layout.addWidget(tip)
        form = QFormLayout()
        self.edits: dict[str, QLineEdit] = {}
        for key, label in (("case_code", "患者代号"), ("patient_name", "姓名"), ("inpatient_no", "住院号"), ("department", "科室/病区"), ("bed_no", "床号"), ("admission_date", "入院日期"), ("note", "备注")):
            edit = QLineEdit(str(case.get(key) or ""))
            self.edits[key] = edit
            form.addRow(label, edit)
        layout.addLayout(form)
        if identities_callback is not None:
            self.btn_identities = QPushButton("其他身份（母婴/新生儿预留）…")
            self.btn_identities.clicked.connect(identities_callback)
            layout.addWidget(self.btn_identities)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        return {k: edit.text().strip() for k, edit in self.edits.items()}


class ManualIssueDialog(QDialog):
    def __init__(self, docs: list[dict[str, Any]], default_doc_id: int | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("人工新增问题项")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.doc_combo = QComboBox()
        self.doc_combo.addItem("（不指定文书）", None)
        for doc in docs:
            self.doc_combo.addItem(f"{doc.get('doc_type_name') or '未分类'} · {doc['title']}", doc["id"])
        idx = self.doc_combo.findData(default_doc_id)
        self.doc_combo.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow("所属文书", self.doc_combo)
        self.severity = QComboBox()
        for sev in ("严重", "警告", "提示"):
            self.severity.addItem(sev, sev)
        self.severity.setCurrentIndex(1)
        form.addRow("严重程度", self.severity)
        self.desc = QTextEdit()
        self.desc.setPlaceholderText("问题说明（必填）")
        self.desc.setMaximumHeight(80)
        form.addRow("问题说明", self.desc)
        self.suggestion = QLineEdit()
        self.suggestion.setPlaceholderText("修改建议（可选）")
        form.addRow("修改建议", self.suggestion)
        self.remark = QLineEdit()
        form.addRow("备注", self.remark)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        return {
            "document_id": self.doc_combo.currentData(),
            "severity": self.severity.currentData(),
            "description": self.desc.toPlainText().strip(),
            "suggestion": self.suggestion.text().strip(),
            "remark": self.remark.text().strip() or None,
        }


# ---------------------------------------------------------------------- 工作台
class Workbench(QWidget):
    case_updated = Signal()
    request_import = Signal()

    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.case_id: int | None = None
        self.doc_id: int | None = None
        self.page_index: int = 1
        self._docs: list[dict[str, Any]] = []
        self._blocks: dict[int, dict[str, Any]] = {}
        self._issues: dict[int, dict[str, Any]] = {}
        self._reviews: dict[int, dict[str, Any]] = {}
        self.selected_block_id: int | None = None
        self._pending_highlight: tuple[int | None, list[float] | None] | None = None
        self._updating = False
        self._task_id: int | None = None
        self._ai_baseline_seq = 0
        self._task_poll = QTimer(self)
        self._task_poll.setInterval(250)
        self._task_poll.timeout.connect(self._poll_task)
        self._build_ui()
        self.ctx.bridge.task_updated.connect(self._on_task_signal)

    # ------------------------------------------------------------------ 界面搭建
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        # 顶部：患者组信息与结论（只保留主操作；其余收进“更多”菜单）
        header = QHBoxLayout()
        self.title_label = QLabel("请选择左侧的患者组")
        self.title_label.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.conclusion_label = QLabel("")
        self.conclusion_label.setStyleSheet("font-weight: 700;")
        self.stats_label = QLabel("")
        self.stats_label.setStyleSheet("color: #475467;")
        header.addWidget(self.title_label)
        header.addSpacing(12)
        header.addWidget(self.conclusion_label)
        header.addSpacing(12)
        header.addWidget(self.stats_label, 1)
        self.btn_proofread_case = primary_button(QPushButton("开始校对"))
        self.btn_proofread_doc = QPushButton("校对当前文书")
        self.btn_his = QPushButton("标记已在 HIS 修改")
        self.btn_more = QToolButton()
        self.btn_more.setText("更多 ▾")
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(self.btn_more)
        self.btn_import_doc = more_menu.addAction("导入文书…")
        more_menu.addSeparator()
        self.btn_case_info = more_menu.addAction("患者信息…")
        self.btn_profile = more_menu.addAction("病例概况…")
        self.btn_identities = more_menu.addAction("其他身份（母婴/新生儿）…")
        more_menu.addSeparator()
        self.btn_rerun = more_menu.addAction("重跑本地规则（不重新识别）")
        self.btn_more.setMenu(more_menu)
        for btn in (self.btn_proofread_case, self.btn_proofread_doc, self.btn_his, self.btn_more):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            header.addWidget(btn)
        root.addLayout(header)

        self.disclaimer_label = QLabel("")
        self.disclaimer_label.setStyleSheet("color: #7a2e0e; font-size: 11px;")
        self.disclaimer_label.setWordWrap(True)
        root.addWidget(self.disclaimer_label)

        progress_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setMaximumHeight(14)
        self.progress.setVisible(False)
        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet("color: #475467;")
        progress_row.addWidget(self.progress, 1)
        progress_row.addWidget(self.progress_label, 2)
        root.addLayout(progress_row)
        self.ai_live_box = QPlainTextEdit()
        self.ai_live_box.setReadOnly(True)
        self.ai_live_box.setMaximumHeight(96)
        self.ai_live_box.setStyleSheet("background:#faf9ff; border:1px solid #ddd6fe; color:#344054; font-size:11px;")
        self.ai_live_box.setVisible(False)
        root.addWidget(self.ai_live_box)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        # ---------------- 左：文书 / 概况与应有文书
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.left_tabs = QTabWidget()
        left_layout.addWidget(self.left_tabs)

        doc_tab = QWidget()
        doc_layout = QVBoxLayout(doc_tab)
        doc_layout.setContentsMargins(4, 4, 4, 4)
        self.docs_list = QListWidget()
        self.docs_list.setWordWrap(True)
        doc_layout.addWidget(self.docs_list, 1)
        self.doc_info_label = QLabel("")
        self.doc_info_label.setWordWrap(True)
        self.doc_info_label.setStyleSheet("color: #475467; font-size: 11px;")
        doc_layout.addWidget(self.doc_info_label)
        type_row = QHBoxLayout()
        self.type_combo = QComboBox()
        self.btn_apply_type = QPushButton("指定类型")
        type_row.addWidget(QLabel("类型"))
        type_row.addWidget(self.type_combo, 1)
        type_row.addWidget(self.btn_apply_type)
        doc_layout.addLayout(type_row)
        tpl_row = QHBoxLayout()
        self.tpl_combo = QComboBox()
        self.btn_apply_tpl = QPushButton("指定模板")
        tpl_row.addWidget(QLabel("模板"))
        tpl_row.addWidget(self.tpl_combo, 1)
        tpl_row.addWidget(self.btn_apply_tpl)
        doc_layout.addLayout(tpl_row)
        self.btn_doc_ops = QToolButton()
        self.btn_doc_ops.setText("文书与页面操作 ▾")
        self.btn_doc_ops.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_doc_ops.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_doc_ops.setSizePolicy(self.btn_doc_ops.sizePolicy().horizontalPolicy(), self.btn_doc_ops.sizePolicy().verticalPolicy())
        menu = QMenu(self.btn_doc_ops)
        for text, slot in (
            ("按文件名给出类型建议…", self._suggest_types),
            ("追加照片页…", self._add_pages),
            ("当前页上移", lambda: self._move_page(-1)),
            ("当前页下移", lambda: self._move_page(1)),
            ("旋转当前页 90°", self._rotate_page),
            ("拆分双页（一页两幅）…", self._split_page),
            ("把当前页拆出为新文书", self._split_out_page),
            ("删除当前页", self._remove_page),
            ("再次导入 PDF 新版本…", self._reimport_pdf),
            ("合并其他照片组到当前文书…", self._merge_photo_documents),
            ("调整到其他患者组…", self._move_document),
            ("作废当前文书", self._void_document),
        ):
            action = menu.addAction(text)
            action.triggered.connect(slot)
        self.btn_doc_ops.setMenu(menu)
        doc_layout.addWidget(self.btn_doc_ops)
        self.left_tabs.addTab(doc_tab, "文书")

        profile_tab = QWidget()
        prof_layout = QVBoxLayout(profile_tab)
        prof_layout.setContentsMargins(4, 4, 4, 4)
        self.profile_label = QLabel("（尚未填写病例概况）")
        self.profile_label.setWordWrap(True)
        prof_layout.addWidget(self.profile_label)
        prof_btns = QHBoxLayout()
        self.btn_profile2 = QPushButton("编辑病例概况")
        self.btn_profile_suggest = QPushButton("按文书给出建议…")
        prof_btns.addWidget(self.btn_profile2)
        prof_btns.addWidget(self.btn_profile_suggest)
        prof_btns.addStretch(1)
        prof_layout.addLayout(prof_btns)
        tip = QLabel("应有文书清单为初拟口径（待科室确认）：确认缺 → 自动生成问题项“整份未建”；不适用 → 不再提示；病例概况未填写时只提示不判定。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        prof_layout.addWidget(tip)
        self.expected_table = make_table(["应有文书", "状态", "确认人", "确认时间", "说明"], parent=profile_tab)
        self.expected_table.setColumnWidth(0, 80)
        prof_layout.addWidget(self.expected_table, 1)
        exp_btns = QHBoxLayout()
        self.btn_expected_present = QPushButton("确认在场")
        self.btn_expected_missing = QPushButton("确认缺（未建立）")
        self.btn_expected_na = QPushButton("不适用")
        for btn in (self.btn_expected_present, self.btn_expected_missing, self.btn_expected_na):
            exp_btns.addWidget(btn)
        prof_layout.addLayout(exp_btns)
        self.left_tabs.addTab(profile_tab, "概况与应有文书")
        splitter.addWidget(left)

        # ---------------- 中：原页预览与校正
        center = QWidget()
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        preview_bar = QHBoxLayout()
        self.btn_prev_page = QPushButton("上一页")
        self.btn_next_page = QPushButton("下一页")
        self.page_combo = QComboBox()
        self.page_label = QLabel("—")
        self.btn_fit = QPushButton("适应")
        self.chk_overlay = QCheckBox("显示文字块")
        self.chk_overlay.setChecked(True)
        self.btn_view_more = QToolButton()
        self.btn_view_more.setText("视图 ▾")
        self.btn_view_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        view_menu = QMenu(self.btn_view_more)
        self.btn_zoom_in = view_menu.addAction("放大")
        self.btn_zoom_out = view_menu.addAction("缩小")
        self.btn_rotate_view = view_menu.addAction("旋转视图 90°")
        view_menu.addSeparator()
        self.btn_ai_vision = view_menu.addAction("AI 多模态识别当前页")
        self.btn_ai_vision.setToolTip("可选功能：大模型辅助开启并配置多模态模型后，对当前页做 AI 辅助识别（结果标为 AI 来源，须人工核对）")
        self.btn_view_more.setMenu(view_menu)
        for w in (self.btn_prev_page, self.page_combo, self.btn_next_page, self.page_label, self.btn_fit, self.chk_overlay, self.btn_view_more):
            preview_bar.addWidget(w)
        preview_bar.addStretch(1)
        center_layout.addLayout(preview_bar)
        search_bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("在本患者组内搜索识别文字（回车搜索）")
        self.btn_search = QPushButton("搜索")
        search_bar.addWidget(self.search_edit, 1)
        search_bar.addWidget(self.btn_search)
        center_layout.addLayout(search_bar)
        self.preview = ImagePreview(self)
        center_layout.addWidget(self.preview, 1)
        block_box = QGroupBox("识别文字校正（点击预览中的文字块；修改后点“保存校正”并重跑规则）")
        block_layout = QVBoxLayout(block_box)
        block_layout.setContentsMargins(6, 4, 6, 4)
        self.block_info = QLabel("未选中文字块")
        self.block_info.setWordWrap(True)
        self.block_info.setStyleSheet("color: #475467; font-size: 11px;")
        block_layout.addWidget(self.block_info)
        edit_row = QHBoxLayout()
        self.block_edit = QLineEdit()
        self.block_edit.setEnabled(False)
        self.btn_save_block = QPushButton("保存校正并重跑规则")
        self.btn_save_block.setEnabled(False)
        edit_row.addWidget(self.block_edit, 1)
        edit_row.addWidget(self.btn_save_block)
        block_layout.addLayout(edit_row)
        center_layout.addWidget(block_box)
        splitter.addWidget(center)

        # ---------------- 右：清单与记录（首屏只显示问题/复核/人工检查，其余收进“更多视图”）
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_head = QHBoxLayout()
        right_head.setContentsMargins(4, 0, 4, 0)
        right_hint = QLabel("点击清单中的一行可在原页定位")
        right_hint.setStyleSheet("color: #667085; font-size: 11px;")
        right_head.addWidget(right_hint)
        right_head.addStretch(1)
        self.btn_right_more = QToolButton()
        self.btn_right_more.setText("更多视图 ▾")
        self.btn_right_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.right_more_menu = QMenu(self.btn_right_more)
        self.btn_right_more.setMenu(self.right_more_menu)
        right_head.addWidget(self.btn_right_more)
        right_layout.addLayout(right_head)
        self.right_tabs = QTabWidget()
        right_layout.addWidget(self.right_tabs)

        # 问题清单
        issues_tab = QWidget()
        il = QVBoxLayout(issues_tab)
        il.setContentsMargins(4, 4, 4, 4)
        filt = QHBoxLayout()
        self.issue_doc_filter = QComboBox()
        self.issue_doc_filter.setMinimumWidth(120)
        self.issue_doc_filter.addItem("全部文书", None)
        self.issue_pt_filter = QComboBox()
        self.issue_pt_filter.setMinimumWidth(120)
        self.issue_pt_filter.addItem("全部问题类型", None)
        self.issue_sev_filter = QComboBox()
        for label, val in SEVERITY_FILTER:
            self.issue_sev_filter.addItem(label, val)
        self.issue_status_filter = QComboBox()
        for label, val in ISSUE_FILTER_STATUS:
            self.issue_status_filter.addItem(label, val)
        filt.addWidget(self.issue_doc_filter)
        filt.addWidget(self.issue_pt_filter)
        filt.addWidget(self.issue_sev_filter)
        filt.addWidget(self.issue_status_filter)
        filt.addStretch(1)
        il.addLayout(filt)
        self.issues_summary = QLabel("")
        self.issues_summary.setStyleSheet("color: #475467;")
        il.addWidget(self.issues_summary)
        self.issues_table = make_table(["严重程度", "规则", "问题类型", "文书 / 页", "原文摘录", "问题说明", "修改建议", "确认状态", "处理状态", "备注"], multi=True, parent=issues_tab)
        for col, width in ((0, 56), (1, 72), (2, 90), (3, 110), (4, 130), (5, 180), (6, 140), (7, 70), (8, 66)):
            self.issues_table.setColumnWidth(col, width)
        il.addWidget(self.issues_table, 1)
        ib = QHBoxLayout()
        self.btn_issue_done = primary_button(QPushButton("标记已处理"))
        self.btn_issue_ignored = QPushButton("无需处理（误报）")
        self.btn_issue_more = QToolButton()
        self.btn_issue_more.setText("更多 ▾")
        self.btn_issue_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        issue_menu = QMenu(self.btn_issue_more)
        self.btn_issue_reopen = issue_menu.addAction("重新打开")
        self.btn_issue_remark = issue_menu.addAction("备注…")
        self.btn_issue_copy = issue_menu.addAction("复制原文")
        issue_menu.addSeparator()
        self.btn_issue_add = issue_menu.addAction("人工新增问题…")
        self.btn_issue_more.setMenu(issue_menu)
        for btn in (self.btn_issue_done, self.btn_issue_ignored, self.btn_issue_more):
            ib.addWidget(btn)
        ib.addStretch(1)
        il.addLayout(ib)
        self.right_tabs.addTab(issues_tab, "问题清单")

        # 复核清单
        reviews_tab = QWidget()
        rl = QVBoxLayout(reviews_tab)
        rl.setContentsMargins(4, 4, 4, 4)
        rfilter = QHBoxLayout()
        self.review_status_filter = QComboBox()
        for label, val in REVIEW_FILTER_STATUS:
            self.review_status_filter.addItem(label, val)
        rfilter.addWidget(self.review_status_filter)
        rfilter.addStretch(1)
        rl.addLayout(rfilter)
        self.reviews_summary = QLabel("")
        self.reviews_summary.setStyleSheet("color: #475467;")
        rl.addWidget(self.reviews_summary)
        self.reviews_table = make_table(["来源", "原因类型", "规则", "文书 / 页", "原文片段", "说明", "建议核对动作", "复核状态", "备注"], parent=reviews_tab)
        for col, width in ((0, 76), (1, 80), (2, 74), (3, 110), (4, 120), (5, 190), (6, 150), (7, 62), (8, 90)):
            self.reviews_table.setColumnWidth(col, width)
        rl.addWidget(self.reviews_table, 1)
        rb = QHBoxLayout()
        self.btn_review_verified = primary_button(QPushButton("已核实（无需处理）"))
        self.btn_review_corrected = QPushButton("已修正…")
        self.btn_review_more = QToolButton()
        self.btn_review_more.setText("更多 ▾")
        self.btn_review_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        review_menu = QMenu(self.btn_review_more)
        self.btn_review_reopen = review_menu.addAction("重新打开")
        self.btn_review_ai = review_menu.addAction("查看 AI 调用")
        self.btn_review_more.setMenu(review_menu)
        for btn in (self.btn_review_verified, self.btn_review_corrected, self.btn_review_more):
            rb.addWidget(btn)
        rb.addStretch(1)
        rl.addLayout(rb)
        self.right_tabs.addTab(reviews_tab, "复核清单")

        # 人工检查清单
        checks_tab = QWidget()
        cl = QVBoxLayout(checks_tab)
        cl.setContentsMargins(4, 4, 4, 4)
        self.checks_label = QLabel("当前文书的人工检查清单（勾选表 + L3 规则 + 无自动规则的问题类型）")
        self.checks_label.setWordWrap(True)
        self.checks_label.setStyleSheet("color: #475467;")
        cl.addWidget(self.checks_label)
        self.checks_table = make_table(["编号", "来源", "检查项", "核对要点", "状态", "登记人", "时间", "备注"], parent=checks_tab)
        for col, width in ((0, 68), (1, 64), (2, 180), (3, 150), (4, 60), (5, 60), (6, 110), (7, 80)):
            self.checks_table.setColumnWidth(col, width)
        cl.addWidget(self.checks_table, 1)
        cb = QHBoxLayout()
        self.btn_check_ok = QPushButton("无问题")
        self.btn_check_na = QPushButton("不适用")
        self.btn_check_issue = QPushButton("登记发现问题…")
        for btn in (self.btn_check_ok, self.btn_check_na, self.btn_check_issue):
            cb.addWidget(btn)
        cl.addLayout(cb)
        self.right_tabs.addTab(checks_tab, "人工检查")

        # 字段值
        fields_tab = QWidget()
        fl = QVBoxLayout(fields_tab)
        fl.setContentsMargins(4, 4, 4, 4)
        self.fields_label = QLabel("当前文书的模板字段值（识别校正后可修改；修改会保留修正人和时间，并自动重跑规则）")
        self.fields_label.setWordWrap(True)
        self.fields_label.setStyleSheet("color: #475467;")
        fl.addWidget(self.fields_label)
        self.fields_table = make_table(["编码", "名称", "行", "原值", "归一化值", "置信度", "质量", "来源", "说明"], parent=fields_tab)
        for col, width in ((0, 110), (1, 90), (2, 32), (3, 100), (4, 90), (5, 52), (6, 44), (7, 54), (8, 120)):
            self.fields_table.setColumnWidth(col, width)
        fl.addWidget(self.fields_table, 1)
        fb = QHBoxLayout()
        self.btn_field_edit = QPushButton("修改值…")
        self.btn_field_confirm = QPushButton("确认 AI 字段")
        self.btn_field_add = QPushButton("新增记录行…")
        self.btn_field_delete = QPushButton("删除记录行")
        for btn in (self.btn_field_edit, self.btn_field_confirm, self.btn_field_add, self.btn_field_delete):
            fb.addWidget(btn)
        fl.addLayout(fb)
        fields_idx = self.right_tabs.addTab(fields_tab, "字段值")

        # 规则执行记录
        runs_tab = QWidget()
        runl = QVBoxLayout(runs_tab)
        runl.setContentsMargins(4, 4, 4, 4)
        runf = QHBoxLayout()
        self.runs_doc_filter = QComboBox()
        self.runs_status_filter = QComboBox()
        self.runs_status_filter.addItem("全部状态", None)
        for key, label in RULE_STATUS_LABELS.items():
            self.runs_status_filter.addItem(label, key)
        runf.addWidget(QLabel("文书"))
        runf.addWidget(self.runs_doc_filter, 1)
        runf.addWidget(self.runs_status_filter)
        runl.addLayout(runf)
        self.runs_table = make_table(["规则编号", "文书", "执行状态", "原因说明", "执行时间"], parent=runs_tab)
        for col, width in ((0, 90), (1, 150), (2, 70), (3, 240), (4, 130)):
            self.runs_table.setColumnWidth(col, width)
        runl.addWidget(self.runs_table, 1)
        runs_idx = self.right_tabs.addTab(runs_tab, "规则执行")

        # 处理留痕
        traces_tab = QWidget()
        tl = QVBoxLayout(traces_tab)
        tl.setContentsMargins(4, 4, 4, 4)
        self.traces_label = QLabel("当前文书的处理留痕（问题处理、复核、人工检查、识别校正、已在 HIS 修改等；不可删除）")
        self.traces_label.setWordWrap(True)
        self.traces_label.setStyleSheet("color: #475467;")
        tl.addWidget(self.traces_label)
        self.traces_table = make_table(["时间", "动作", "操作人", "Windows 账号", "备注"], parent=traces_tab)
        for col, width in ((0, 130), (1, 130), (2, 80), (3, 110), (4, 200)):
            self.traces_table.setColumnWidth(col, width)
        tl.addWidget(self.traces_table, 1)
        traces_idx = self.right_tabs.addTab(traces_tab, "处理记录")
        for title, idx in (("字段值（识别/人工修正）", fields_idx), ("规则执行记录", runs_idx), ("处理留痕", traces_idx)):
            self.right_tabs.setTabVisible(idx, False)
            action = self.right_more_menu.addAction(title)
            action.setCheckable(True)
            action.toggled.connect(lambda checked, i=idx: self._toggle_advanced_tab(i, checked))
        splitter.addWidget(right)
        splitter.setSizes([270, 520, 520])

        # ---------------- 信号连接
        self.btn_case_info.triggered.connect(self._edit_case_info)
        self.btn_profile.triggered.connect(self._edit_profile)
        self.btn_identities.triggered.connect(self._edit_identities)
        self.btn_import_doc.triggered.connect(self.request_import.emit)
        self.btn_profile2.clicked.connect(self._edit_profile)
        self.btn_profile_suggest.clicked.connect(self._suggest_profile)
        self.btn_proofread_case.clicked.connect(lambda: self.start_proofread(None))
        self.btn_proofread_doc.clicked.connect(lambda: self.start_proofread(self.doc_id))
        self.btn_rerun.triggered.connect(lambda: self.rerun_rules(self.doc_id, audit=True))
        self.btn_his.clicked.connect(self._toggle_his_modified)
        self.docs_list.currentRowChanged.connect(self._on_doc_row_changed)
        self.btn_apply_type.clicked.connect(self._apply_type)
        self.btn_apply_tpl.clicked.connect(self._apply_template)
        self.btn_expected_present.clicked.connect(lambda: self._confirm_expected("present"))
        self.btn_expected_missing.clicked.connect(lambda: self._confirm_expected("confirmed_missing"))
        self.btn_expected_na.clicked.connect(lambda: self._confirm_expected("not_applicable"))
        self.btn_prev_page.clicked.connect(lambda: self._step_page(-1))
        self.btn_next_page.clicked.connect(lambda: self._step_page(1))
        self.page_combo.currentIndexChanged.connect(self._on_page_combo_changed)
        self.btn_zoom_in.triggered.connect(lambda: self.preview.zoom(1.25))
        self.btn_zoom_out.triggered.connect(lambda: self.preview.zoom(0.8))
        self.btn_fit.clicked.connect(self.preview.fit)
        self.btn_rotate_view.triggered.connect(lambda: self.preview.rotate_view(90))
        self.btn_ai_vision.triggered.connect(self._ai_multimodal_page)
        self.chk_overlay.toggled.connect(self._redraw_preview)
        self.btn_search.clicked.connect(self._search)
        self.search_edit.returnPressed.connect(self._search)
        self.preview.block_clicked.connect(self._on_block_clicked)
        self.btn_save_block.clicked.connect(self._save_block_correction)
        self.issues_table.itemSelectionChanged.connect(self._on_issue_selected)
        self.issue_doc_filter.currentIndexChanged.connect(self._refresh_issues)
        self.issue_pt_filter.currentIndexChanged.connect(self._refresh_issues)
        self.issue_sev_filter.currentIndexChanged.connect(self._refresh_issues)
        self.issue_status_filter.currentIndexChanged.connect(self._refresh_issues)
        self.btn_issue_done.clicked.connect(lambda: self.mark_issues("done"))
        self.btn_issue_ignored.clicked.connect(lambda: self.mark_issues("ignored"))
        self.btn_issue_reopen.triggered.connect(lambda: self.mark_issues("reopen"))
        self.btn_issue_remark.triggered.connect(self._remark_issue)
        self.btn_issue_copy.triggered.connect(self._copy_issue_text)
        self.btn_issue_add.triggered.connect(self._add_manual_issue)
        self.reviews_table.itemSelectionChanged.connect(self._on_review_selected)
        self.review_status_filter.currentIndexChanged.connect(self._refresh_reviews)
        self.btn_review_verified.clicked.connect(lambda: self.resolve_review("verified"))
        self.btn_review_corrected.clicked.connect(self._resolve_review_corrected)
        self.btn_review_reopen.triggered.connect(lambda: self.resolve_review("reopen"))
        self.btn_review_ai.triggered.connect(self._show_ai_call)
        self.btn_check_ok.clicked.connect(lambda: self.record_check("ok"))
        self.btn_check_na.clicked.connect(lambda: self.record_check("na"))
        self.btn_check_issue.clicked.connect(self._record_check_issue)
        self.fields_table.itemSelectionChanged.connect(self._update_field_buttons)
        self.btn_field_edit.clicked.connect(self._edit_field)
        self.btn_field_confirm.clicked.connect(self._confirm_ai_field)
        self.btn_field_add.clicked.connect(self._add_field_row)
        self.btn_field_delete.clicked.connect(self._delete_field_row)
        self.runs_doc_filter.currentIndexChanged.connect(self._refresh_runs)
        self.runs_status_filter.currentIndexChanged.connect(self._refresh_runs)
        self._populate_type_combo()
        self._clear()

    # ------------------------------------------------------------------ 基础刷新
    def _toggle_advanced_tab(self, index: int, checked: bool) -> None:
        self.right_tabs.setTabVisible(index, checked)
        if checked:
            self.right_tabs.setCurrentIndex(index)

    def _clear(self) -> None:
        self.title_label.setText("请选择左侧的患者组")
        self.conclusion_label.setText("")
        self.stats_label.setText("")
        self.disclaimer_label.setText("")
        self.docs_list.clear()
        self.issues_table.setRowCount(0)
        self.reviews_table.setRowCount(0)
        self.checks_table.setRowCount(0)
        self.fields_table.setRowCount(0)
        self.runs_table.setRowCount(0)
        self.traces_table.setRowCount(0)
        self.expected_table.setRowCount(0)
        self.preview.clear()
        self.block_edit.clear()
        self.block_edit.setEnabled(False)
        self.btn_save_block.setEnabled(False)
        self.block_info.setText("未选中文字块")
        self.case_updated.emit()

    def _populate_type_combo(self) -> None:
        self.type_combo.clear()
        self.type_combo.addItem("（未分类）", None)
        for row in self.ctx.repo.list("doc_type", "enabled = 1", order="sort_order, code"):
            self.type_combo.addItem(f"{row['name']}（{row['code']}）", row["code"])

    def set_case(self, case_id: int | None) -> None:
        self.case_id = case_id
        self.doc_id = None
        self.page_index = 1
        self.selected_block_id = None
        self._pending_highlight = None
        if case_id is None:
            self._clear()
            return
        try:
            self.ctx.proofreader.refresh_expected(case_id)
        except Exception:  # noqa: BLE001
            pass
        self.refresh_all()

    def refresh_all(self, *, keep_page: int | None = None, keep_block: int | None = None) -> None:
        if self.case_id is None:
            self._clear()
            return
        case = self.ctx.cases.get(self.case_id)
        if case is None:
            self.case_id = None
            self._clear()
            return
        self._refresh_header(case)
        self._refresh_profile_tab()
        self._refresh_docs(keep_page=keep_page)
        self._refresh_issues()
        self._refresh_reviews()
        self._refresh_checks()
        self._refresh_fields()
        self._refresh_runs()
        self._refresh_traces()
        if keep_block is not None and keep_block in self._blocks:
            self._on_block_clicked(keep_block)

    def _refresh_header(self, case: dict[str, Any] | None = None) -> None:
        case = case or self.ctx.cases.get(self.case_id)
        if case is None:
            return
        stats = case.get("stats") or {}
        self.title_label.setText(f"{case['case_code']}　{case.get('patient_name') or '（未填姓名）'}　住院号 {case.get('inpatient_no') or '—'}　床号 {case.get('bed_no') or '—'}　科室 {case.get('department') or '—'}")
        conclusion = stats.get("conclusion") or "未校对"
        color = CONCLUSION_COLORS.get(conclusion, "#475467")
        self.conclusion_label.setText(f"结论：{conclusion}")
        self.conclusion_label.setStyleSheet(f"font-weight: 700; color: {color};")
        issues = stats.get("issues") or {}
        reviews = stats.get("reviews") or {}
        manual = stats.get("manual") or {}
        issue_total = sum(issues.values())
        review_total = sum(reviews.values())
        manual_done = (manual.get("ok", 0) + manual.get("issue_found", 0) + manual.get("na", 0))
        manual_total = sum(manual.values())
        self.stats_label.setText(
            f"问题 {issue_total}（待处理 {issues.get('pending', 0)} / 已处理 {issues.get('done', 0)} / 无需处理 {issues.get('ignored', 0)}）　"
            f"复核 待 {reviews.get('pending', 0)} / 共 {review_total}　人工检查 {manual_done}/{manual_total}"
        )
        if conclusion == NO_ISSUE:
            self.disclaimer_label.setText(DISCLAIMER)
        elif conclusion == "未校对":
            self.disclaimer_label.setText("尚未校对：请先点击“开始校对”或“校对当前文书”。")
        else:
            self.disclaimer_label.setText("人工处理标记（已处理/无需处理/人工检查）不改变自动结论，单独显示处理进度。")
        self.btn_proofread_case.setText("开始校对" if conclusion == "未校对" else "校对整组")
        self._update_his_button()
        self.case_updated.emit()

    def _update_his_button(self) -> None:
        doc = self.ctx.documents.get(self.doc_id) if self.doc_id else None
        if doc is None:
            self.btn_his.setText("标记已在 HIS 修改")
            self.btn_his.setEnabled(False)
        else:
            self.btn_his.setEnabled(True)
            self.btn_his.setText("撤销“已在 HIS 修改”" if doc["status"] == "handled" else "标记已在 HIS 修改")

    def _refresh_profile_tab(self) -> None:
        case = self.ctx.cases.get(self.case_id)
        if case is None:
            return
        profile = case.get("profile") or {}
        if not profile:
            self.profile_label.setText("（尚未填写病例概况——相关规则只提示不判定）")
        else:
            parts = []
            if profile.get("delivery_mode"):
                parts.append(f"分娩方式：{profile['delivery_mode']}")
            for key in ("analgesia", "critical", "surgery", "newborn_transfer", "discharged"):
                if key in profile:
                    parts.append(f"{PROFILE_LABELS.get(key, key)}：{'是' if profile[key] else '否'}")
            if profile.get("fetus_count"):
                parts.append(f"胎数：{profile['fetus_count']}")
            self.profile_label.setText("　".join(parts))
        rows = self.ctx.expected.rows(self.case_id)
        colors_status = {"missing_review": "#b54708", "confirmed_missing": "#b42318", "not_applicable": "#667085", "present": "#067647", "suggested": "#475467"}
        fill_table(
            self.expected_table,
            [
                ([row["doc_type_name"], row["status_label"], row.get("confirmed_by") or "", (row.get("confirmed_at") or "").replace("T", " "), row.get("note") or ""], row["doc_type_id"], {1: colors_status.get(row["status"], "#1f2937")}, None)
                for row in rows
            ],
        )

    def _refresh_docs(self, *, keep_page: int | None = None) -> None:
        if self.case_id is None:
            return
        self._updating = True
        try:
            self._docs = self.ctx.documents.list_for_case(self.case_id)
            self.docs_list.blockSignals(True)
            self.docs_list.clear()
            select_row = -1
            for index, doc in enumerate(self._docs):
                code = doc.get("doc_type_code") or "未分类"
                type_name = doc.get("doc_type_name") or ""
                pages = doc.get("page_count") or 0
                text = f"[{code}{'·' + type_name if type_name else ''}] {doc['title']}（{pages} 页）\n{doc['status_label']} · {doc['conclusion'] or '未校对'}"
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, doc["id"])
                self.docs_list.addItem(item)
                if doc["id"] == self.doc_id:
                    select_row = index
            self.docs_list.blockSignals(False)
            if select_row < 0 and self._docs:
                select_row = 0
            if select_row >= 0:
                self.docs_list.setCurrentRow(select_row)
                self.doc_id = self._docs[select_row]["id"]
                self._on_doc_selected(keep_page=keep_page)
            else:
                self.doc_id = None
                self.preview.clear()
                self.doc_info_label.setText("本患者组还没有文书：请点击“导入文件/文件夹”。")
                self.page_combo.clear()
            self.runs_doc_filter.blockSignals(True)
            self.runs_doc_filter.clear()
            self.runs_doc_filter.addItem("全部文书", None)
            for doc in self._docs:
                self.runs_doc_filter.addItem(f"{doc.get('doc_type_code') or '未分类'} · {doc['title']}", doc["id"])
            self.runs_doc_filter.blockSignals(False)
            current_issue_doc = self.issue_doc_filter.currentData()
            self.issue_doc_filter.blockSignals(True)
            self.issue_doc_filter.clear()
            self.issue_doc_filter.addItem("全部文书", None)
            for doc in self._docs:
                self.issue_doc_filter.addItem(f"{doc.get('doc_type_code') or '未分类'} · {doc['title']}", doc["id"])
            idx_doc = self.issue_doc_filter.findData(current_issue_doc)
            self.issue_doc_filter.setCurrentIndex(idx_doc if idx_doc >= 0 else 0)
            self.issue_doc_filter.blockSignals(False)
        finally:
            self._updating = False

    def _on_doc_row_changed(self, row: int) -> None:
        if self._updating or row < 0:
            return
        doc_id = self._docs[row]["id"] if row < len(self._docs) else None
        if doc_id == self.doc_id:
            return
        self.doc_id = doc_id
        self.page_index = 1
        self.selected_block_id = None
        self._on_doc_selected()

    def _on_doc_selected(self, *, keep_page: int | None = None) -> None:
        doc = self.ctx.documents.get(self.doc_id) if self.doc_id else None
        if doc is None:
            return
        pages = self.ctx.documents.pages(doc["id"])
        self.page_combo.blockSignals(True)
        self.page_combo.clear()
        for page in pages:
            self.page_combo.addItem(f"第 {page['page_index']} 页", page["page_index"])
        self.page_combo.blockSignals(False)
        if keep_page and any(p["page_index"] == keep_page for p in pages):
            self.page_index = keep_page
        elif not any(p["page_index"] == self.page_index for p in pages):
            self.page_index = pages[0]["page_index"] if pages else 1
        idx = self.page_combo.findData(self.page_index)
        self.page_combo.blockSignals(True)
        self.page_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.page_combo.blockSignals(False)
        # 类型与模板下拉
        self.type_combo.blockSignals(True)
        type_idx = self.type_combo.findData(doc.get("doc_type_code"))
        self.type_combo.setCurrentIndex(type_idx if type_idx >= 0 else 0)
        self.type_combo.blockSignals(False)
        self._populate_templates(doc)
        self.doc_info_label.setText(
            f"{doc['title']}｜{doc.get('doc_type_name') or '未分类'}｜{doc['status_label']}｜结论：{doc['conclusion'] or '未校对'}\n"
            f"{doc.get('conclusion_reason') or ''}\n模板：{doc.get('template_version') or '未指定'}｜来源：{'PDF' if doc['source_type'] == 'pdf' else '照片组'}｜导入：{doc.get('import_time') or ''}"
        )
        self._show_page(self.page_index)
        self._refresh_checks()
        self._refresh_fields()
        self._refresh_traces()
        self._refresh_runs()
        self._update_his_button()

    def _populate_templates(self, doc: dict[str, Any]) -> None:
        self.tpl_combo.blockSignals(True)
        self.tpl_combo.clear()
        self.tpl_combo.addItem("（自动：启用版本）", None)
        for row in self.ctx.templates.suggest_for(doc.get("doc_type_code")):
            self.tpl_combo.addItem(f"{row['name']} {row['version']}（{row['status_label']}）", row["id"])
        if doc.get("template_id"):
            idx = self.tpl_combo.findData(doc["template_id"])
            if idx >= 0:
                self.tpl_combo.setCurrentIndex(idx)
        self.tpl_combo.blockSignals(False)

    # ------------------------------------------------------------------ 预览与页面
    def _preview_blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for b in blocks:
            out.append(
                {
                    "id": b["id"], "text": b["text"], "bbox": b.get("bbox") or b.get("bbox_json"), "confidence": b.get("confidence"),
                    "source": b.get("source"), "corrected": bool(b.get("corrected_by")),
                }
            )
        return out

    def _show_page(self, page_index: int) -> None:
        if not self.doc_id:
            return
        doc = self.ctx.documents.get(self.doc_id)
        page = self.ctx.documents.page(self.doc_id, page_index)
        if doc is None or page is None:
            self.preview.clear()
            return
        self.page_index = page_index
        idx = self.page_combo.findData(page_index)
        if idx >= 0:
            self.page_combo.blockSignals(True)
            self.page_combo.setCurrentIndex(idx)
            self.page_combo.blockSignals(False)
        self.page_label.setText(f"共 {doc.get('page_count') or 0} 页，当前第 {page_index} 页（{'文本层直接提取' if page.get('pipeline') == 'text_pdf' else '图片识别/照片'}）")
        try:
            image = self.ctx.documents.page_image(doc, page)
        except Exception as exc:  # noqa: BLE001
            self.preview.clear()
            warn(self, f"页面图加载失败：{exc}")
            return
        blocks = self.ctx.documents.blocks(page["id"])
        self._blocks = {b["id"]: b for b in blocks}
        self.selected_block_id = None
        self.block_edit.setEnabled(False)
        self.btn_save_block.setEnabled(False)
        self.block_info.setText("未选中文字块（点击预览中的蓝色/橙色框可查看识别文字和置信度）")
        self.block_edit.clear()
        self.preview.set_image(image)
        if self.chk_overlay.isChecked():
            self.preview.set_blocks(self._preview_blocks(blocks))
        if self._pending_highlight:
            pg, bbox = self._pending_highlight
            if pg == page_index and bbox:
                self.preview.set_highlight(bbox)
            self._pending_highlight = None
        else:
            self._refresh_pending_highlight_for_issue()

    def _redraw_preview(self) -> None:
        if not self.doc_id:
            return
        page = self.ctx.documents.page(self.doc_id, self.page_index)
        if page is None:
            return
        if self.chk_overlay.isChecked():
            self.preview.set_blocks(self._preview_blocks(self.ctx.documents.blocks(page["id"])))
        else:
            self.preview.set_blocks([])

    def _step_page(self, delta: int) -> None:
        if not self.doc_id:
            return
        pages = [p["page_index"] for p in self.ctx.documents.pages(self.doc_id)]
        if self.page_index not in pages:
            return
        pos = pages.index(self.page_index) + delta
        if 0 <= pos < len(pages):
            self._show_page(pages[pos])

    def _on_page_combo_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        page_index = self.page_combo.itemData(index)
        if page_index is not None and page_index != self.page_index:
            self._show_page(int(page_index))

    def _on_block_clicked(self, block_id: int) -> None:
        block = self._blocks.get(block_id)
        if block is None:
            return
        self.selected_block_id = block_id
        self.preview.select_block(block_id)
        conf = block.get("confidence")
        source_labels = {"text_pdf": "文本层直接提取", "ocr": "本地 OCR", "ai": "AI 识别（待确认）", "manual": "人工校正"}
        extra = ""
        if block.get("corrected_by"):
            extra = f"｜已校正：{block['corrected_by']} {block.get('corrected_at') or ''}"
        if block.get("original_text"):
            extra += f"｜原识别文字：{block['original_text']}"
        self.block_info.setText(
            f"文字块 #{block_id}｜置信度：{f'{float(conf):.2f}' if conf is not None else '—'}｜来源：{source_labels.get(block.get('source'), block.get('source'))}"
            f"｜位置：[{', '.join(f'{float(v):.3f}' for v in (block.get('bbox_json') or []))}]{extra}"
        )
        self.block_edit.setEnabled(True)
        self.block_edit.setText(block["text"])
        self.btn_save_block.setEnabled(True)

    def _save_block_correction(self) -> None:
        if self.selected_block_id is None:
            return
        text = self.block_edit.text().strip()
        if not text:
            warn(self, "识别文字不能为空")
            return
        block = self._blocks.get(self.selected_block_id)
        if block is None:
            return
        if text == block["text"]:
            info(self, "文字没有变化，无需保存。")
            return
        try:
            self.ctx.corrections.correct_block(self.selected_block_id, text, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self._pending_highlight = None
        self.rerun_rules(self.doc_id, audit=True, keep_block=self.selected_block_id)

    def _ai_multimodal_page(self) -> None:
        """可选：对当前页触发多模态识别（FR-52）；结果为 AI 来源文字块与复核项，须人工核对。"""
        if not self.ctx.ai.vision_available():
            warn(self, "多模态识别不可用：请先在“设置 → 大模型辅助设置”开启大模型辅助并填写多模态模型名称；该功能默认关闭，关闭时软件不发起任何网络请求。")
            return
        doc = self._current_doc()
        if doc is None or self.case_id is None:
            return
        page = self.ctx.documents.page(doc["id"], self.page_index)
        if page is None:
            return
        case = self.ctx.cases.get(self.case_id) or {}
        identities = [{"patient_name": case.get("patient_name"), "inpatient_no": case.get("inpatient_no"), "bed_no": case.get("bed_no")}]
        identities += [{"patient_name": i.get("patient_name"), "inpatient_no": i.get("inpatient_no")} for i in self.ctx.cases.identities(self.case_id)]
        mask_boxes: list[list[float]] = []
        blocks = self.ctx.documents.blocks(page["id"])
        if blocks and self.ctx.settings.get("llm.mask", True):
            from chartproof.core.templates.extract import Line
            from chartproof.core.templates.identity import recognize_identity

            lines = [Line(text=b["text"], bbox=b.get("bbox_json") or [], page_index=page["page_index"], confidence=b.get("confidence"), source=b.get("source") or "ocr", index=b["block_index"]) for b in blocks if b.get("bbox_json")]
            guess = recognize_identity({page["page_index"]: lines})
            mask_boxes = [box for box in guess.boxes.values() if box]
        try:
            image = self.ctx.documents.page_image(doc, page)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"当前页图像加载失败：{exc}")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self.ctx.ai.vision_extract(image, mask_boxes=mask_boxes, identities=identities, case_id=self.case_id, document_id=doc["id"], operator=self.ctx.operator)
        except AiError as exc:
            QApplication.restoreOverrideCursor()
            warn(self, f"多模态识别失败：{exc}\n本地识别与规则结果不受影响；详细错误见“管理 → 模型调用记录”。")
            return
        QApplication.restoreOverrideCursor()
        existing = self.ctx.documents.blocks(page["id"])
        start_index = max((b["block_index"] for b in existing), default=-1) + 1
        with self.ctx.repo.db.write() as conn:
            for offset, block in enumerate(result["blocks"]):
                self.ctx.repo.insert(
                    "ocr_block",
                    {"page_id": page["id"], "block_index": start_index + offset, "text": block["text"], "confidence": block["confidence"], "bbox_json": block["bbox"], "source": "ai"},
                    conn=conn,
                )
        self.ctx.repo.insert(
            "review_item",
            {
                "case_id": self.case_id,
                "document_id": doc["id"],
                "page_id": page["id"],
                "source": "ai",
                "reason_type": "多模态识别",
                "evidence_text": result["text"][:400],
                "description": f"AI 多模态识别新增 {len(result['blocks'])} 个文字块（模型 {result['model']}，须人工核对；确认前相关规则转复核）",
                "suggested_action": "核对紫色 AI 文字块；在“字段值”中确认 AI 字段或修正后重跑本地规则",
                "status": "pending",
                "ai_call_id": result["call_id"],
                "loc_key": f"ai_mm:{doc['id']}:{page['page_index']}",
            },
        )
        info(self, f"多模态识别完成：新增 {len(result['blocks'])} 个 AI 文字块（模型 {result['model']}，耗时 {result.get('elapsed', 0)} 秒）。\n结果标记为 AI 来源（紫色），须人工核对确认后才作为可信字段参与自动判定。")
        self._pending_highlight = None
        self.refresh_all(keep_page=self.page_index)

    def _search(self) -> None:
        keyword = self.search_edit.text().strip()
        if not keyword or self.case_id is None:
            return
        rows = self.ctx.documents.search_text(keyword, case_id=self.case_id, limit=50)
        if not rows:
            info(self, f"没有找到包含“{keyword}”的识别文字。")
            return
        labels = [f"{r['title']} 第{r['page_index']}页：{r['text'][:50]}" for r in rows]
        choice, ok = QInputDialog.getItem(self, "搜索结果", f"找到 {len(rows)} 处（最多显示 30 条）：", labels[:30], 0, False)
        if not ok:
            return
        row = rows[labels.index(choice)]
        self.locate(row["document_id"], row["page_index"], row.get("bbox"), text=row["text"])

    # ------------------------------------------------------------------ 定位
    def locate(self, document_id: int, page_index: int | None = None, bbox: list[float] | None = None, *, text: str = "") -> None:
        """跳转到指定文书、页并高亮坐标框（FR-31）。"""
        if not document_id:
            return
        if document_id != self.doc_id:
            for index, doc in enumerate(self._docs):
                if doc["id"] == document_id:
                    self._updating = True
                    self.docs_list.setCurrentRow(index)
                    self._updating = False
                    self.doc_id = document_id
                    self._on_doc_selected(keep_page=page_index or 1)
                    break
        if page_index is not None and page_index != self.page_index:
            self._pending_highlight = (page_index, bbox)
            self._show_page(page_index)
        if bbox:
            self.preview.set_highlight(bbox, text=text)
        elif text:
            self.preview.set_highlight(None)

    def _issue_location(self, issue: dict[str, Any]) -> tuple[int | None, int | None, list[float] | None]:
        doc_id = issue.get("document_id")
        page_index = None
        if issue.get("page_id"):
            page = self.ctx.repo.get("document_page", issue["page_id"])
            page_index = page["page_index"] if page else None
            if page and doc_id is None:
                doc_id = page["document_id"]
        bbox = issue.get("bbox_json") or issue.get("bbox")
        if isinstance(bbox, str):
            bbox = json_loads(bbox, None)
        return doc_id, page_index, bbox

    def _refresh_pending_highlight_for_issue(self) -> None:
        """问题/复核选中后跳页时，如果正好是当前页，重新画出高亮。"""
        issue_id = current_data(self.issues_table) if hasattr(self, "issues_table") else None
        if issue_id is not None and self.right_tabs.currentIndex() == 0:
            issue = self._issues.get(int(issue_id))
            if issue:
                doc_id, page_index, bbox = self._issue_location(issue)
                if doc_id == self.doc_id and (page_index in (None, self.page_index)):
                    self.preview.set_highlight(bbox, text=issue.get("original_text") or issue.get("description") or "")

    def _on_issue_selected(self) -> None:
        issue_id = current_data(self.issues_table)
        if issue_id is None:
            return
        issue = self._issues.get(int(issue_id))
        if issue is None:
            return
        doc_id, page_index, bbox = self._issue_location(issue)
        if doc_id:
            self._pending_highlight = (page_index, bbox)
            self.locate(doc_id, page_index, bbox, text=issue.get("original_text") or issue.get("description") or "")
        else:
            info(self, f"{issue['description']}\n（该问题项未关联到具体文书页面）", "问题项")

    def _on_review_selected(self) -> None:
        review_id = current_data(self.reviews_table)
        if review_id is None:
            return
        review = self._reviews.get(int(review_id))
        if review is None:
            return
        doc_id, page_index, bbox = self._issue_location(review)
        if doc_id:
            self._pending_highlight = (page_index, bbox)
            self.locate(doc_id, page_index, bbox, text=review.get("evidence_text") or review.get("description") or "")
        else:
            info(self, f"{review['description']}\n（该复核项未关联到具体文书页面）", "复核项")

    # ------------------------------------------------------------------ 校对与重跑
    def start_proofread(self, only_document: int | None) -> int | None:
        if self.case_id is None:
            return None
        if self._task_id is not None:
            info(self, "当前患者组已有校对任务在进行，请等待完成。")
            return None
        doc = self.ctx.documents.get(only_document) if only_document else None
        payload: dict[str, Any] = {"case_id": self.case_id}
        task_type = "proofread_case"
        if only_document:
            if doc is None:
                return None
            payload["document_id"] = only_document
            task_type = "proofread_document"
        self.ctx.audit.record(PROOFREAD, operator=self.ctx.operator, object_type="case", object_id=self.case_id, detail={"only_document": bool(only_document), "title": doc["title"] if doc else "整组"})
        self._task_id = self.ctx.queue.submit(task_type, payload, object_type="case", object_id=self.case_id, label="单份校对" if only_document else "整组校对")
        self.progress.setValue(0)
        self.progress_label.setText("已提交校对任务…")
        self.progress.setVisible(True)
        self._ai_baseline_seq = int(AI_LIVE.snapshot().get("seq") or 0)
        self.ai_live_box.setVisible(False)
        self._set_proofread_busy(True)
        self._task_poll.start()
        return self._task_id

    def _set_proofread_busy(self, busy: bool) -> None:
        self.btn_proofread_case.setEnabled(not busy)
        self.btn_proofread_doc.setEnabled(not busy)
        self.btn_rerun.setEnabled(not busy)

    def _on_task_signal(self, task: dict[str, Any]) -> None:
        if self._task_id is not None and task.get("id") == self._task_id:
            self._update_progress(task)

    def _refresh_ai_live(self) -> None:
        """展示本次任务触发的大模型流式输出（如有）。"""
        snap = AI_LIVE.snapshot()
        baseline = self._ai_baseline_seq
        active = [item for item in snap.get("active", []) if int(item.get("seq") or 0) > baseline]
        recent = [item for item in snap.get("recent", []) if int(item.get("seq") or 0) > baseline]
        item = active[-1] if active else (recent[0] if recent else None)
        if item is None:
            self.ai_live_box.setVisible(False)
            return
        status_text = {"running": "分析中", "ok": "已完成", "failed": "调用失败"}.get(item.get("status"), item.get("status") or "")
        usage = item.get("usage") or {}
        token_text = f" ｜ token 合计 {usage.get('total_tokens')}（输入 {usage.get('prompt_tokens')} / 输出 {usage.get('completion_tokens')}）" if usage else ""
        model_text = f"{item.get('provider') or ''} / {item.get('model') or '等待分配模型…'}"
        header = f"大模型{status_text}：{item.get('label') or item.get('call_type') or ''} ｜ {model_text}{token_text}"
        if item.get("error"):
            header += f" ｜ {item['error']}"
        body = item.get("text") or ("已发送请求，等待模型返回…" if item.get("status") == "running" else "（无输出内容）")
        self.ai_live_box.setPlainText(header + "\n" + body[-4000:])
        self.ai_live_box.verticalScrollBar().setValue(self.ai_live_box.verticalScrollBar().maximum())
        self.ai_live_box.setVisible(True)

    def _update_progress(self, task: dict[str, Any]) -> None:
        progress = float(task.get("progress") or 0)
        self.progress.setValue(int(max(0.0, min(1.0, progress)) * 100))
        msg = task.get("message") or task.get("label") or ""
        self.progress_label.setText(f"任务{ {'queued': '排队中', 'running': '进行中', 'done': '已完成', 'failed': '失败', 'cancelled': '已取消'}.get(task.get('status'), task.get('status'))}：{msg}")
        self._refresh_ai_live()

    def _poll_task(self) -> None:
        if self._task_id is None:
            self._task_poll.stop()
            return
        task = self.ctx.queue.get(self._task_id)
        if task is None:
            self._task_id = None
            self._task_poll.stop()
            self._set_proofread_busy(False)
            return
        self._update_progress(task)
        status = task.get("status")
        if status in ("done", "failed", "cancelled"):
            self._task_poll.stop()
            task_id = self._task_id
            self._task_id = None
            self._set_proofread_busy(False)
            if status == "failed":
                warn(self, f"校对失败：{task.get('error_message') or '未知错误'}\n可以稍后重试，或查看“规则执行”里的失败原因。")
            self.progress.setVisible(False)
            self.ai_live_box.setVisible(False)
            self.refresh_all(keep_page=self.page_index)
            if task_id is not None:
                self.ctx.audit.record(PROOFREAD, operator=self.ctx.operator, object_type="task", object_id=task_id, detail={"status": status, "case_id": self.case_id}, result="ok" if status == "done" else "failed")

    def rerun_rules(self, only_document: int | None = None, *, audit: bool = True, keep_block: int | None = None) -> None:
        if self.case_id is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.ctx.proofreader.rerun_rules(self.case_id, only_document=only_document, operator=self.ctx.operator)
            if audit:
                self.ctx.audit.record(RERUN_RULES, operator=self.ctx.operator, object_type="case", object_id=self.case_id, detail={"only_document": only_document})
        except Exception as exc:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            warn(self, f"重跑本地规则失败：{exc}")
            return
        QApplication.restoreOverrideCursor()
        self._pending_highlight = None
        self.refresh_all(keep_page=self.page_index, keep_block=keep_block)

    def _toggle_his_modified(self) -> None:
        doc = self.ctx.documents.get(self.doc_id) if self.doc_id else None
        if doc is None:
            return
        done = doc["status"] != "handled"
        remark = None
        if done:
            text, ok = QInputDialog.getText(self, "标记已在 HIS 修改", "备注（可选，如修改了哪些记录）：")
            if not ok:
                return
            remark = text.strip() or None
        else:
            if not confirm(self, "撤销“已在 HIS 修改”标记，把文书恢复为“待处理”？"):
                return
        self.ctx.documents.mark_his_modified(doc["id"], done, operator=self.ctx.operator, remark=remark)
        self.refresh_all(keep_page=self.page_index)

    # ------------------------------------------------------------------ 病例信息与概况
    def _header_identity_suggestion(self, case: dict[str, Any]) -> dict[str, Any]:
        """从首份已识别文字块的表头给出患者信息建议（仅在登记信息为空时预填，由用户确认）。"""
        if case.get("patient_name") and case.get("inpatient_no"):
            return {}
        from chartproof.core.templates.extract import Line
        from chartproof.core.templates.identity import recognize_identity

        for doc in self._docs:
            pages = self.ctx.documents.pages(doc["id"])
            if not pages:
                continue
            page = pages[0]
            blocks = self.ctx.documents.blocks(page["id"])
            lines = [
                Line(text=b["text"], bbox=b.get("bbox_json") or [0.0, 0.0, 0.0, 0.0], page_index=page["page_index"], confidence=b.get("confidence"), source=b.get("source") or "ocr", index=b["block_index"])
                for b in blocks
                if b.get("bbox_json")
            ]
            if not lines:
                continue
            values = recognize_identity({page["page_index"]: lines}).filled()
            out: dict[str, Any] = {}
            if not case.get("patient_name") and values.get("patient_name"):
                out["patient_name"] = values["patient_name"]
            if not case.get("inpatient_no") and values.get("inpatient_no"):
                out["inpatient_no"] = values["inpatient_no"]
            if not case.get("bed_no") and values.get("bed_no"):
                out["bed_no"] = values["bed_no"]
            if not case.get("department") and values.get("department"):
                out["department"] = values["department"]
            if not case.get("admission_date") and values.get("admission_datetime"):
                out["admission_date"] = values["admission_datetime"][:10]
            if out:
                return out
        return {}

    def _edit_case_info(self) -> None:
        if self.case_id is None:
            return
        case = self.ctx.cases.get(self.case_id)
        if case is None:
            return
        suggested = self._header_identity_suggestion(case)
        note_text = "以下患者信息已从首份文书表头自动识别并预填，请核对确认后保存。" if suggested else ""
        dialog = CaseInfoDialog({**case, **suggested}, self, note_text=note_text, identities_callback=self._edit_identities)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.cases.update(self.case_id, dialog.values(), operator=self.ctx.operator)
        except ValueError as exc:
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _edit_identities(self) -> None:
        if self.case_id is None:
            return
        IdentitiesDialog(self.ctx, self.case_id, self).exec()

    def _edit_profile(self) -> None:
        if self.case_id is None:
            return
        case = self.ctx.cases.get(self.case_id)
        if case is None:
            return
        dialog = ProfileDialog(case, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.ctx.cases.set_profile(self.case_id, dialog.values(), operator=self.ctx.operator, source="manual")
        if self.ctx.settings.get("rules.recheck_profile_rules", True):
            self.rerun_rules(None, audit=True)
        else:
            self.refresh_all(keep_page=self.page_index)

    def _suggest_profile(self) -> None:
        if self.case_id is None:
            return
        try:
            suggestion = self.ctx.cases.suggest_profile(self.case_id)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"给出概况建议失败：{exc}")
            return
        if not suggestion:
            info(self, "根据已导入的文书没有得出可靠的概况建议，请手工填写。")
            return
        labels = {
            "delivery_mode": f"分娩方式：{suggestion.get('delivery_mode')}",
            "analgesia": f"无痛分娩：{'是' if suggestion.get('analgesia') else '否'}",
            "critical": f"下病重或转 ICU：{'是' if suggestion.get('critical') else '否'}",
            "surgery": f"有手术：{'是' if suggestion.get('surgery') else '否'}",
            "newborn_transfer": f"新生儿转科：{'是' if suggestion.get('newborn_transfer') else '否'}",
        }
        text = "\n".join(labels.get(k, f"{k}：{v}") for k, v in suggestion.items())
        if not confirm(self, f"根据已识别的文书，给出以下概况建议（来源：系统建议）：\n\n{text}\n\n是否采用并写入病例概况？", "采用概况建议"):
            return
        self.ctx.cases.set_profile(self.case_id, suggestion, operator=self.ctx.operator, source="suggested")
        if self.ctx.settings.get("rules.recheck_profile_rules", True):
            self.rerun_rules(None, audit=True)
        else:
            self.refresh_all(keep_page=self.page_index)

    # ------------------------------------------------------------------ 应有文书
    def _confirm_expected(self, status: str) -> None:
        if self.case_id is None:
            return
        doc_type_id = current_data(self.expected_table)
        if doc_type_id is None:
            info(self, "请先在“概况与应有文书”里选中一行应有文书。")
            return
        note = None
        if status == "confirmed_missing":
            note, ok = QInputDialog.getText(self, "确认应有文书缺失", "说明（如“未建立”“未打印”，可选）：")
            if not ok:
                return
            note = note.strip() or None
        try:
            self.ctx.expected.confirm(self.case_id, int(doc_type_id), status, operator=self.ctx.operator, note=note)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    # ------------------------------------------------------------------ 文书与页面操作
    def _current_doc(self) -> dict[str, Any] | None:
        return self.ctx.documents.get(self.doc_id) if self.doc_id else None

    def _apply_type(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        code = self.type_combo.currentData()
        try:
            self.ctx.documents.set_doc_type(doc["id"], code, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _apply_template(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        code = doc.get("doc_type_code")
        if not code:
            warn(self, "请先为文书指定文书类型，再选择模板。")
            return
        template_id = self.tpl_combo.currentData()
        try:
            self.ctx.documents.set_doc_type(doc["id"], code, operator=self.ctx.operator, template_id=template_id)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _stored_pages_for_doc(self, document_id: int) -> dict[int, list[Any]]:
        """把库里已识别的文字块组装成模板层文字行（供类型建议使用，不重新 OCR）。"""
        from chartproof.core.templates.extract import Line, adapt

        pages: dict[int, list[Any]] = {}
        for page in self.ctx.documents.pages(document_id):
            blocks = self.ctx.documents.blocks(page["id"])
            lines = [
                Line(text=b["text"], bbox=b.get("bbox_json") or [0.0, 0.0, 0.0, 0.0], page_index=page["page_index"], confidence=b.get("confidence"), source=b.get("source") or "ocr", index=b["block_index"])
                for b in blocks
                if b.get("bbox_json")
            ]
            if lines:
                pages[page["page_index"]] = adapt({page["page_index"]: lines})[page["page_index"]]
        return pages

    def _suggest_types(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        suggestions = self.ctx.documents.suggest_type(doc["title"] + ".pdf", self._stored_pages_for_doc(doc["id"]))
        if not suggestions:
            info(self, "按文件名没有得出类型建议，请手工选择文书类型。")
            return
        top = suggestions[0]
        if top.confidence == "低":
            info(self, f"建议类型：{top.name}（可能性低：{top.reason}），请手工确认类型。")
            return
        if confirm(self, f"按文件名/表头特征建议本份文书为：{top.name}（{top.reason}）\n是否采用？"):
            try:
                self.ctx.documents.set_doc_type(doc["id"], top.code, operator=self.ctx.operator)
            except Exception as exc:  # noqa: BLE001
                warn(self, str(exc))
                return
            self.refresh_all(keep_page=self.page_index)

    def _add_pages(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "追加照片页", "", "图片 (*.jpg *.jpeg *.png *.heic *.heif *.bmp)")
        if not paths:
            return
        try:
            self.ctx.documents.add_pages(doc["id"], paths, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _move_page(self, delta: int) -> None:
        """照片组页序上移/下移（PDF 页序按文件原顺序不可调整）。"""
        doc = self._current_doc()
        if doc is None:
            return
        if doc["source_type"] != "photo_set":
            info(self, "PDF 文书的页序按文件原顺序，不能调整页序；照片组可以上移/下移页面。")
            return
        pages = [p["page_index"] for p in self.ctx.documents.pages(doc["id"])]
        if self.page_index not in pages:
            return
        pos = pages.index(self.page_index) + delta
        if not (0 <= pos < len(pages)):
            return
        order = list(pages)
        order.insert(pos, order.pop(pages.index(self.page_index)))
        try:
            self.ctx.documents.reorder_pages(doc["id"], order, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.page_index = pos + 1
        self.refresh_all(keep_page=pos + 1)

    def _rotate_page(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        try:
            self.ctx.documents.rotate_page(doc["id"], self.page_index, 90, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _split_page(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        try:
            self.ctx.documents.split_page(doc["id"], self.page_index, operator=self.ctx.operator)
        except ValueError as exc:
            percent, ok = QInputDialog.getDouble(self, "手动指定切分位置", f"{exc}\n\n请输入切分位置（占页宽百分比 %）：", 50.0, 5.0, 95.0, 1)
            if not ok:
                return
            try:
                self.ctx.documents.split_page(doc["id"], self.page_index, gutter_x=percent / 100.0, operator=self.ctx.operator)
            except Exception as exc2:  # noqa: BLE001
                warn(self, str(exc2))
                return
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _split_out_page(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        if not confirm(self, f"把第 {self.page_index} 页从“{doc['title']}”拆出，另成一份新文书？"):
            return
        try:
            self.ctx.documents.split_document(doc["id"], [self.page_index], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all()

    def _remove_page(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        if not confirm(self, f"删除“{doc['title']}”的第 {self.page_index} 页？删除后该文书的校对结果会清空，需要重新校对。"):
            return
        try:
            self.ctx.documents.remove_page(doc["id"], self.page_index, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all()

    def _reimport_pdf(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        if doc["source_type"] != "pdf":
            info(self, "只有 PDF 文书可以再次导入新版本；照片组请使用“追加照片页”。")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择修改后重新导出的 PDF", "", "PDF 文件 (*.pdf)")
        if not path:
            return
        try:
            self.ctx.documents.reimport(doc["id"], path, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        info(self, "新版本已导入，旧文件保留在历史中；请重新校对。")
        self.refresh_all()

    def _merge_photo_documents(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        if doc["source_type"] != "photo_set":
            info(self, "只有照片组文书之间可以合并；PDF 文书按文件原顺序成页。")
            return
        candidates = [d for d in self._docs if d["id"] != doc["id"] and d["source_type"] == "photo_set"]
        if not candidates:
            info(self, "本患者组没有其他照片组文书可以合并到当前文书。")
            return
        labels = [f"{d.get('doc_type_code') or '未分类'} · {d['title']}（{d.get('page_count') or 0} 页）" for d in candidates]
        choice, ok = QInputDialog.getItem(self, "合并照片组文书", "选择要合并到当前文书的照片组（源文书的页按顺序追加到当前文书末尾，源文书作废，原始文件保留）：", labels, 0, False)
        if not ok:
            return
        source = candidates[labels.index(choice)]
        try:
            self.ctx.documents.merge_documents([doc["id"], source["id"]], target_id=doc["id"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _move_document(self) -> None:
        doc = self._current_doc()
        if doc is None or self.case_id is None:
            return
        others = [c for c in self.ctx.cases.list() if c["id"] != self.case_id]
        if not others:
            info(self, "没有其他患者组可移动。")
            return
        labels = [f"{c['case_code']} {c.get('patient_name') or ''}" for c in others]
        choice, ok = QInputDialog.getItem(self, "调整到其他患者组", "目标患者组：", labels, 0, False)
        if not ok:
            return
        target = others[labels.index(choice)]
        try:
            self.ctx.cases.move_documents([doc["id"]], target["id"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.doc_id = None
        self.refresh_all()

    def _void_document(self) -> None:
        doc = self._current_doc()
        if doc is None:
            return
        if not confirm(self, f"作废文书“{doc['title']}”？原始文件会保留，可在回收站恢复。"):
            return
        self.ctx.documents.set_void(doc["id"], True, operator=self.ctx.operator)
        self.doc_id = None
        self.refresh_all()

    # ------------------------------------------------------------------ 问题清单
    def _refresh_issues(self) -> None:
        if self.case_id is None:
            self.issues_table.setRowCount(0)
            return
        rows = self.ctx.issues.list(case_id=self.case_id, limit=1000)
        severity = self.issue_sev_filter.currentData()
        status = self.issue_status_filter.currentData()
        doc_filter = self.issue_doc_filter.currentData()
        pt_filter = self.issue_pt_filter.currentData()
        # 问题类型下拉按当前患者组已有问题项生成，保留已选值
        pts = sorted({(r.get("problem_type"), r.get("problem_type_name") or f"类型{r.get('problem_type')}") for r in rows if r.get("problem_type") is not None})
        self.issue_pt_filter.blockSignals(True)
        self.issue_pt_filter.clear()
        self.issue_pt_filter.addItem("全部问题类型", None)
        for no, name in pts:
            self.issue_pt_filter.addItem(f"#{no} {name}", no)
        idx_pt = self.issue_pt_filter.findData(pt_filter)
        self.issue_pt_filter.setCurrentIndex(idx_pt if idx_pt >= 0 else 0)
        self.issue_pt_filter.blockSignals(False)
        pt_filter = self.issue_pt_filter.currentData()
        self._issues = {row["id"]: row for row in rows}
        shown = [
            r
            for r in rows
            if (not severity or r["severity"] == severity)
            and (not status or r["status"] == status)
            and (doc_filter is None or r.get("document_id") == doc_filter)
            and (pt_filter is None or r.get("problem_type") == pt_filter)
        ]
        shown.sort(key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["id"]))
        table_rows = []
        for row in shown:
            doc_id, page_index, _bbox = self._issue_location(row)
            doc = self.ctx.documents.get(doc_id) if doc_id else None
            where = f"{doc.get('doc_type_code') or '未分类'} · {doc['title']}" if doc else "（无文书）"
            if page_index:
                where += f" 第{page_index}页"
            pt_name = row.get("problem_type_name") or ""
            status_label = {"pending": "待处理", "done": "已处理", "ignored": "无需处理"}.get(row["status"], row["status"])
            severity_color = SEVERITY_COLORS.get(row["severity"], "#1f2937")
            table_rows.append(
                (
                    [row["severity"], row.get("rule_no") or "人工", pt_name, where, row.get("original_text") or "", row.get("description") or "", row.get("suggestion") or "", row.get("confirmation_status") or "", status_label, row.get("remark") or ""],
                    row["id"],
                    {0: severity_color, 7: "#b54708" if row.get("confirmation_status") == "待科室确认" else "#1f2937", 8: STATUS_COLORS.get(row["status"], "#1f2937")},
                    None,
                )
            )
        fill_table(self.issues_table, table_rows)
        pending = sum(1 for r in rows if r["status"] == "pending")
        done = sum(1 for r in rows if r["status"] == "done")
        ignored = sum(1 for r in rows if r["status"] == "ignored")
        self.issues_summary.setText(f"共 {len(rows)} 条问题项：待处理 {pending} / 已处理 {done} / 无需处理（误报）{ignored}；当前显示 {len(shown)} 条。点击一行可在原页定位。")

    def mark_issues(self, action: str) -> None:
        ids = [int(i) for i in selected_data(self.issues_table)] if self.case_id else []
        if not ids:
            info(self, "请先在问题清单中选中一条或多条问题项。")
            return
        try:
            for issue_id in ids:
                self.ctx.issues.mark(issue_id, action, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _copy_issue_text(self) -> None:
        issue_id = current_data(self.issues_table)
        if issue_id is None:
            info(self, "请先选中一条问题项。")
            return
        issue = self._issues.get(int(issue_id)) or {}
        text = issue.get("original_text") or issue.get("description") or ""
        if not text:
            info(self, "当前问题项没有可复制的原文。")
            return
        QApplication.clipboard().setText(text)
        self.issues_summary.setText(f"已复制原文到剪贴板：{text[:60]}")

    def _remark_issue(self) -> None:
        issue_id = current_data(self.issues_table)
        if issue_id is None:
            info(self, "请先选中一条问题项。")
            return
        issue = self._issues.get(int(issue_id)) or {}
        text, ok = QInputDialog.getText(self, "填写备注", "备注：", text=issue.get("remark") or "")
        if not ok:
            return
        self.ctx.issues.remark(int(issue_id), text.strip(), operator=self.ctx.operator)
        self.refresh_all(keep_page=self.page_index)

    def _add_manual_issue(self) -> None:
        if self.case_id is None:
            return
        dialog = ManualIssueDialog(self._docs, self.doc_id, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if not values["description"]:
            warn(self, "问题说明不能为空")
            return
        page_id = None
        if values["document_id"] and values["document_id"] == self.doc_id:
            page = self.ctx.documents.page(self.doc_id, self.page_index)
            page_id = page["id"] if page else None
        try:
            self.ctx.issues.add_manual(self.case_id, values["description"], document_id=values["document_id"], page_id=page_id, severity=values["severity"], suggestion=values["suggestion"], remark=values["remark"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    # ------------------------------------------------------------------ 复核清单
    def _refresh_reviews(self) -> None:
        if self.case_id is None:
            return
        rows = self.ctx.reviews.list(case_id=self.case_id, limit=1000)
        status = self.review_status_filter.currentData()
        self._reviews = {r["id"]: r for r in rows}
        if status == "closed":
            shown = [r for r in rows if r["status"] != "pending"]
        elif status == "pending":
            shown = [r for r in rows if r["status"] == "pending"]
        else:
            shown = rows
        table_rows = []
        for row in shown:
            doc_id, page_index, _bbox = self._issue_location(row)
            doc = self.ctx.documents.get(doc_id) if doc_id else None
            where = f"{doc.get('doc_type_code') or '未分类'} · {doc['title']}" if doc else "（与文书无关）"
            if page_index:
                where += f" 第{page_index}页"
            source_label = "AI 提示" if row["source"] == "ai" else REVIEW_SOURCE_LABELS.get(row["source"], row["source"])
            status_label = "待复核" if row["status"] == "pending" else "已核实/已修正"
            color = "#b54708" if row["status"] == "pending" else "#067647"
            if row["source"] == "ai":
                color = "#8e44ad" if row["status"] == "pending" else "#067647"
            table_rows.append(
                ([source_label, row.get("reason_type") or "", row.get("rule_no") or "", where, row.get("evidence_text") or "", row.get("description") or "", row.get("suggested_action") or "", status_label, row.get("note") or ""], row["id"], {0: "#8e44ad" if row["source"] == "ai" else "#1f2937", 7: color}, None)
            )
        fill_table(self.reviews_table, table_rows)
        pending = sum(1 for r in rows if r["status"] == "pending")
        self.reviews_summary.setText(f"共 {len(rows)} 项复核事项：待复核 {pending} / 已关闭 {len(rows) - pending}。AI 提示只供参考，须人工核对。")

    def resolve_review(self, outcome: str, note: str | None = None) -> None:
        ids = [int(i) for i in selected_data(self.reviews_table)]
        if not ids:
            info(self, "请先在复核清单中选中一项。")
            return
        review_id = ids[0]
        try:
            self.ctx.reviews.resolve(review_id, outcome, operator=self.ctx.operator, note=note)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _resolve_review_corrected(self) -> None:
        review_id = current_data(self.reviews_table)
        if review_id is None:
            info(self, "请先在复核清单中选中一项。")
            return
        note, ok = QInputDialog.getText(self, "复核：已修正", "备注（如修正了什么内容）：")
        if not ok:
            return
        self.resolve_review("corrected", note.strip() or None)

    def _show_ai_call(self) -> None:
        review_id = current_data(self.reviews_table)
        if review_id is None:
            info(self, "请先在复核清单中选中一项。")
            return
        review = self._reviews.get(int(review_id)) or {}
        if not review.get("ai_call_id"):
            info(self, "该复核项不是 AI 提示，没有关联的模型调用记录。")
            return
        from chartproof.ui.manage_windows import show_ai_call_detail

        show_ai_call_detail(self.ctx, int(review["ai_call_id"]), self)

    # ------------------------------------------------------------------ 人工检查
    def _refresh_checks(self) -> None:
        if self.case_id is None or self.doc_id is None:
            self.checks_table.setRowCount(0)
            self.checks_label.setText("当前文书的人工检查清单")
            return
        doc = self.ctx.documents.get(self.doc_id)
        if doc is None:
            return
        if not doc.get("doc_type_code"):
            self.checks_table.setRowCount(0)
            self.checks_label.setText("请先为当前文书指定类型，人工检查清单才能按类型列出检查项。")
            return
        items = self.ctx.checks.checklist(doc)
        colors = {"unchecked": "#667085", "ok": "#067647", "issue_found": "#b42318", "na": "#667085"}
        fill_table(
            self.checks_table,
            [
                (
                    [item["rule_no"], item.get("kind") or "", item.get("text") or "", item.get("how_to") or "", item.get("status_label") or "", item.get("operator") or "", (item.get("checked_at") or "").replace("T", " "), item.get("note") or ""],
                    item["rule_no"],
                    {4: colors.get(item["status"], "#1f2937")},
                    None,
                )
                for item in items
            ],
        )
        checked = sum(1 for i in items if i["status"] in ("ok", "issue_found", "na"))
        self.checks_label.setText(f"当前文书（{doc.get('doc_type_name') or ''} · {doc['title']}）的人工检查清单：共 {len(items)} 项，已登记 {checked} 项。勾选状态不影响审核结论，计入处理进度。")

    def record_check(self, status: str, *, issue_id: int | None = None, note: str | None = None) -> None:
        rule_no = current_data(self.checks_table)
        if self.doc_id is None or rule_no is None:
            info(self, "请先在人工检查清单中选中一项。")
            return
        try:
            self.ctx.checks.record(self.doc_id, str(rule_no), status, operator=self.ctx.operator, note=note, issue_id=issue_id)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    def _record_check_issue(self) -> None:
        rule_no = current_data(self.checks_table)
        if self.case_id is None or self.doc_id is None or rule_no is None:
            info(self, "请先在人工检查清单中选中一项。")
            return
        item = next((r for r in self.ctx.checks.checklist(self.ctx.documents.get(self.doc_id)) if r["rule_no"] == rule_no), None)
        hint = (item or {}).get("text") or ""
        description, ok = QInputDialog.getText(self, "登记人工检查发现的问题", f"检查项：{hint}\n\n请填写问题说明：")
        if not ok or not description.strip():
            return
        page = self.ctx.documents.page(self.doc_id, self.page_index)
        try:
            issue_id = self.ctx.issues.add_manual(self.case_id, description.strip(), document_id=self.doc_id, page_id=page["id"] if page else None, operator=self.ctx.operator, remark="人工检查发现")
            self.ctx.checks.record(self.doc_id, str(rule_no), "issue_found", operator=self.ctx.operator, issue_id=issue_id, note=f"关联问题项 #{issue_id}")
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.refresh_all(keep_page=self.page_index)

    # ------------------------------------------------------------------ 字段值
    def _refresh_fields(self) -> None:
        if self.doc_id is None:
            self.fields_table.setRowCount(0)
            return
        rows = self.ctx.repo.list("field_value", "document_id = ?", (self.doc_id,), order="field_code, row_index, id")
        source_labels = {"auto": "自动", "ai": "AI（待确认）", "manual": "人工"}
        table_rows = []
        for row in rows:
            code = row["field_code"]
            name = self.ctx.presets.field_label(code)
            value = row.get("normalized_value")
            decoded = json_loads(value, value) if isinstance(value, str) else value
            display = format_value(decoded) if decoded is not None else ""
            if isinstance(decoded, str) and decoded == value and value is not None:
                display = value
            quality = row.get("quality_ok")
            quality_label = "通过" if quality is None or quality == 1 else "未通过"
            conf = row.get("confidence")
            source = row.get("source") or "auto"
            if source == "ai" and row.get("confirmed_by"):
                source_label = "AI（已确认）"
            else:
                source_label = source_labels.get(source, source)
            note = row.get("note") or ""
            if row.get("corrected_by"):
                note = f"已校正：{row['corrected_by']} {row.get('corrected_at') or ''}" + (f"；{note}" if note else "")
            colors = {}
            if quality is not None and quality == 0:
                colors[6] = "#b42318"
            if source == "ai":
                colors[7] = "#8e44ad"
            elif source == "manual":
                colors[7] = "#067647"
            table_rows.append(([code, name, row.get("row_index") or 0, row.get("raw_text") or "", display, f"{float(conf):.2f}" if conf is not None else "—", quality_label, source_label, note], row["id"], colors, {8: note}))
        fill_table(self.fields_table, table_rows)
        self._update_field_buttons()

    def _update_field_buttons(self) -> None:
        field_id = current_data(self.fields_table)
        row = self.ctx.repo.get("field_value", field_id) if field_id is not None else None
        has = row is not None
        self.btn_field_edit.setEnabled(has)
        self.btn_field_delete.setEnabled(has)
        self.btn_field_confirm.setEnabled(bool(has and row.get("source") == "ai" and not row.get("confirmed_by")))

    def _edit_field(self) -> None:
        field_id = current_data(self.fields_table)
        if field_id is None:
            info(self, "请先选中一行字段值。")
            return
        row = self.ctx.repo.get("field_value", field_id)
        if row is None:
            return
        text, ok = QInputDialog.getText(self, "修改字段值", f"{self.ctx.presets.field_label(row['field_code'])}（{row['field_code']}）\n请输入新的原值（留空表示清空）：", text=row.get("raw_text") or "")
        if not ok:
            return
        try:
            self.ctx.corrections.correct_field(field_id, text, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.rerun_rules(self.doc_id, audit=True, keep_block=self.selected_block_id)

    def _confirm_ai_field(self) -> None:
        field_id = current_data(self.fields_table)
        if field_id is None:
            return
        try:
            self.ctx.corrections.confirm_field(field_id, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.rerun_rules(self.doc_id, audit=True, keep_block=self.selected_block_id)

    def _add_field_row(self) -> None:
        if self.doc_id is None:
            return
        field_id = current_data(self.fields_table)
        row = self.ctx.repo.get("field_value", field_id) if field_id is not None else None
        code, ok = QInputDialog.getText(self, "新增记录行", "字段编码（如 fh_time、pain_admission）：", text=(row or {}).get("field_code") or "")
        if not ok or not code.strip():
            return
        raw, ok = QInputDialog.getText(self, "新增记录行", f"字段 {code.strip()} 的取值：")
        if not ok:
            return
        try:
            self.ctx.corrections.add_field_value(self.doc_id, code.strip(), raw.strip(), operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.rerun_rules(self.doc_id, audit=True)

    def _delete_field_row(self) -> None:
        field_id = current_data(self.fields_table)
        if field_id is None:
            return
        row = self.ctx.repo.get("field_value", field_id)
        if row is None:
            return
        if not confirm(self, f"删除字段 {row['field_code']} 第 {int(row.get('row_index') or 0) + 1} 行的取值“{row.get('raw_text') or ''}”？"):
            return
        try:
            self.ctx.corrections.delete_field_value(field_id, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.rerun_rules(self.doc_id, audit=True)

    # ------------------------------------------------------------------ 规则执行记录
    def _refresh_runs(self) -> None:
        if self.case_id is None:
            self.runs_table.setRowCount(0)
            return
        doc_filter = self.runs_doc_filter.currentData() if hasattr(self, "runs_doc_filter") else None
        status_filter = self.runs_status_filter.currentData() if hasattr(self, "runs_status_filter") else None
        clauses, params = ["case_id = ?"], [self.case_id]
        if doc_filter is not None:
            clauses.append("document_id = ?")
            params.append(doc_filter)
        if status_filter:
            clauses.append("status = ?")
            params.append(status_filter)
        rows = self.ctx.repo.list("rule_run", " AND ".join(clauses), params, order="id DESC", limit=800)
        doc_titles = {d["id"]: d["title"] for d in self._docs}
        status_colors = {"hit": "#b42318", "error": "#b42318", "needs_review": "#b54708", "hint": "#b54708", "skipped": "#667085", "miss": "#067647", "manual_only": "#475467"}
        table_rows = []
        for row in rows:
            title = doc_titles.get(row.get("document_id")) if row.get("document_id") else "（跨文书/整组）"
            status = row["status"]
            table_rows.append(([row["rule_no"], title or "", RULE_STATUS_LABELS.get(status, status), row.get("reason") or "", (row.get("run_at") or "").replace("T", " ")], row["id"], {2: status_colors.get(status, "#1f2937")}, None))
        fill_table(self.runs_table, table_rows)

    # ------------------------------------------------------------------ 处理留痕
    def _refresh_traces(self) -> None:
        if self.doc_id is None:
            self.traces_table.setRowCount(0)
            return
        rows = self.ctx.audit.traces(document_id=self.doc_id)
        table_rows = []
        for row in rows:
            table_rows.append(([(row.get("operated_at") or "").replace("T", " "), self.ctx.audit.describe(row), row.get("operator_name") or "", row.get("windows_user") or "", row.get("remark") or ""], row["id"], None, None))
        fill_table(self.traces_table, table_rows)


__all__ = ["CaseInfoDialog", "IdentitiesDialog", "IdentityEditDialog", "ManualIssueDialog", "ProfileDialog", "Workbench"]
