"""规则台账窗口（V7 FR-21、FR-22、FR-49）：两层台账、规则表单化维护、测试用例与导入导出。"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from chartproof.core.rules.model import Rule
from chartproof.ledger import COVERAGE_AUTO, COVERAGE_HINT, Ledger, LedgerType
from chartproof.ui.helpers import confirm, current_data, fill_table, info, make_table, warn
from chartproof.util import now_iso

TIERS = ("L1", "L2", "L3")
TIER_LABELS = {"L1": "L1 可自动判定", "L2": "L2 辅助提示", "L3": "L3 暂不自动判定"}
OUTPUT_KINDS = ("issue", "review", "checklist")
FAMILIES = ("single", "cross", "expected_doc", "order_frequency", "fulltext")
FAMILY_LABELS = {"single": "单文书", "cross": "跨文书", "expected_doc": "应有文书", "order_frequency": "医嘱频次", "fulltext": "全文检索"}
SEVERITIES = ("严重", "警告", "提示")
CONFIRM_STATUS = ("待科室确认", "已确认")
STATUS_FILTERS = [("全部状态", None), ("启用", "enabled"), ("草稿", "draft"), ("停用", "disabled")]


class RuleEditDialog(QDialog):
    def __init__(self, rule: Rule | None, doc_types: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"编辑规则 {rule.rule_no}" if rule else "新增规则")
        self.resize(760, 720)
        self._original = rule.model_dump(mode="json") if rule else None
        data = self._original or {
            "rule_no": "", "name": "", "problem_types": [], "rule_family": "single", "doc_types": ["*"], "template_versions": ["*"], "tier": "L1",
            "output_kind": "issue", "severity": "警告", "premise": "", "requires_profile": [], "profile_when": None, "required_fields": [],
            "condition": {"type": "required_empty", "fields": []}, "params": {}, "locator": {}, "message": "", "suggestion": "",
            "quality": {"min_confidence": None, "on_low_confidence": "needs_review"}, "exceptions": [], "ai_assist": False, "ai_instruction": "",
            "confirmation_status": "待科室确认", "basis": "", "owner": "", "enabled": True, "draft": False, "version": "0.1", "test_cases": [],
        }
        layout = QVBoxLayout(self)
        tip = QLabel("修改规则必须递增版本并保存旧版本、修改人、时间与修改说明。只有新增“条件类型”才需要开发修改程序；参数和元数据在下方表单维护。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467;")
        layout.addWidget(tip)
        form = QFormLayout()
        self.rule_no = QLineEdit(str(data.get("rule_no") or ""))
        self.rule_no.setPlaceholderText("如 R-TW-15、R-X-09、R-ALL-05")
        if rule:
            self.rule_no.setReadOnly(True)
        self.name = QLineEdit(str(data.get("name") or ""))
        form.addRow("规则编号", self.rule_no)
        form.addRow("规则名称", self.name)
        self.tier = self._combo([(TIER_LABELS[t], t) for t in TIERS], data.get("tier"))
        self.severity = self._combo([(s, s) for s in SEVERITIES], data.get("severity"))
        self.family = self._combo([(FAMILY_LABELS[f], f) for f in FAMILIES], data.get("rule_family"))
        self.output_kind = self._combo([(k, k) for k in OUTPUT_KINDS], data.get("output_kind"))
        self.confirmation = self._combo([(s, s) for s in CONFIRM_STATUS], data.get("confirmation_status"))
        form.addRow("自动化层级", self.tier)
        form.addRow("严重程度", self.severity)
        form.addRow("规则族", self.family)
        form.addRow("输出形态", self.output_kind)
        form.addRow("确认状态", self.confirmation)
        self.doc_types = QLineEdit(", ".join(data.get("doc_types") or ["*"]))
        self.doc_types.setToolTip("适用文书类型编码，英文逗号分隔；* 表示全部。可选：" + "、".join(f"{d['code']}({d['name']})" for d in doc_types))
        self.required_fields = QLineEdit(", ".join(data.get("required_fields") or []))
        self.required_fields.setToolTip("台账登记的所需字段编码，英文逗号分隔；条件里已引用的字段会自动纳入")
        self.template_versions = QLineEdit(", ".join(data.get("template_versions") or ["*"]))
        self.requires_profile = QLineEdit(", ".join(data.get("requires_profile") or []))
        self.problem_types = QLineEdit(", ".join(str(x) for x in (data.get("problem_types") or [])))
        form.addRow("适用文书", self.doc_types)
        form.addRow("所需字段", self.required_fields)
        form.addRow("模板版本", self.template_versions)
        form.addRow("依赖概况项", self.requires_profile)
        form.addRow("问题类型序号", self.problem_types)
        self.premise = QLineEdit(str(data.get("premise") or ""))
        self.message = QLineEdit(str(data.get("message") or ""))
        self.suggestion = QLineEdit(str(data.get("suggestion") or ""))
        self.basis = QLineEdit(str(data.get("basis") or ""))
        self.owner = QLineEdit(str(data.get("owner") or ""))
        form.addRow("触发前提", self.premise)
        form.addRow("问题说明（提示语）", self.message)
        form.addRow("修改建议", self.suggestion)
        form.addRow("依据来源", self.basis)
        form.addRow("负责人", self.owner)
        layout.addLayout(form)
        self.chk_enabled = QComboBox()
        self.chk_enabled.addItem("启用", True)
        self.chk_enabled.addItem("停用", False)
        self.chk_enabled.setCurrentIndex(0 if data.get("enabled", True) else 1)
        self.chk_draft = QComboBox()
        self.chk_draft.addItem("正式（非草稿）", False)
        self.chk_draft.addItem("草稿（不参与校对）", True)
        self.chk_draft.setCurrentIndex(1 if data.get("draft") else 0)
        self.ai_assist = QComboBox()
        self.ai_assist.addItem("否", False)
        self.ai_assist.addItem("是（可由大模型辅助，只生成 AI 提示复核项）", True)
        self.ai_assist.setCurrentIndex(1 if data.get("ai_assist") else 0)
        flags = QHBoxLayout()
        flags.addWidget(QLabel("启用状态"))
        flags.addWidget(self.chk_enabled)
        flags.addWidget(QLabel("状态"))
        flags.addWidget(self.chk_draft)
        flags.addStretch(1)
        layout.addLayout(flags)
        ai_row = QHBoxLayout()
        ai_row.addWidget(QLabel("大模型辅助"))
        ai_row.addWidget(self.ai_assist)
        ai_row.addWidget(QLabel("检查指令"))
        self.ai_instruction = QLineEdit(str(data.get("ai_instruction") or ""))
        ai_row.addWidget(self.ai_instruction, 1)
        layout.addLayout(ai_row)
        self.condition = QPlainTextEdit(json.dumps(data.get("condition") or {}, ensure_ascii=False, indent=1))
        self.params = QLineEdit(json.dumps(data.get("params") or {}, ensure_ascii=False))
        self.profile_when = QLineEdit(json.dumps(data.get("profile_when"), ensure_ascii=False) if data.get("profile_when") is not None else "")
        self.exceptions = QPlainTextEdit(json.dumps(data.get("exceptions") or [], ensure_ascii=False, indent=1))
        self.condition.setMaximumHeight(130)
        self.exceptions.setMaximumHeight(70)
        json_form = QFormLayout()
        json_form.addRow("比较条件（JSON）", self.condition)
        json_form.addRow("参数（JSON）", self.params)
        json_form.addRow("概况触发条件（JSON，可空）", self.profile_when)
        json_form.addRow("例外条件（JSON 数组）", self.exceptions)
        layout.addLayout(json_form)
        self.change_note = QLineEdit()
        self.change_note.setPlaceholderText("修改说明（修改已有规则时填写，如：调整胎心间隔阈值）" if rule else "")
        layout.addWidget(QLabel("修改说明"))
        layout.addWidget(self.change_note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存并递增版本" if rule else "保存为新规则")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._doc_types_options = doc_types

    @staticmethod
    def _combo(items: list[tuple[str, Any]], value: Any) -> QComboBox:
        combo = QComboBox()
        for label, val in items:
            combo.addItem(label, val)
        idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        return combo

    @staticmethod
    def _list(text: str) -> list[str]:
        return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]

    def _accept(self) -> None:
        if not self.rule_no.text().strip() or not self.name.text().strip():
            warn(self, "规则编号和规则名称不能为空")
            return
        try:
            condition = json.loads(self.condition.toPlainText() or "{}")
            params = json.loads(self.params.text() or "{}")
            exceptions = json.loads(self.exceptions.toPlainText() or "[]")
            profile_when = json.loads(self.profile_when.text()) if self.profile_when.text().strip() else None
            problem_types = [int(x) for x in self._list(self.problem_types.text())]
        except (ValueError, TypeError) as exc:
            warn(self, f"JSON 或问题类型序号格式不正确：{exc}")
            return
        if not isinstance(condition, dict) or not condition.get("type"):
            warn(self, "比较条件必须是 JSON 对象，且包含 type（条件类型）")
            return
        if not isinstance(params, dict) or not isinstance(exceptions, list):
            warn(self, "参数应为 JSON 对象，例外条件应为 JSON 数组")
            return
        base = dict(self._original or {})
        data: dict[str, Any] = {
            **base,
            "rule_no": self.rule_no.text().strip().upper(),
            "name": self.name.text().strip(),
            "problem_types": problem_types,
            "rule_family": self.family.currentData(),
            "doc_types": [x.upper() for x in self._list(self.doc_types.text())] or ["*"],
            "template_versions": self._list(self.template_versions.text()) or ["*"],
            "tier": self.tier.currentData(),
            "output_kind": self.output_kind.currentData(),
            "severity": self.severity.currentData(),
            "premise": self.premise.text().strip(),
            "requires_profile": self._list(self.requires_profile.text()),
            "profile_when": profile_when,
            "required_fields": self._list(self.required_fields.text()),
            "condition": condition,
            "params": params,
            "locator": base.get("locator") or {},
            "message": self.message.text().strip(),
            "suggestion": self.suggestion.text().strip(),
            "quality": base.get("quality") or {"min_confidence": None, "on_low_confidence": "needs_review"},
            "exceptions": exceptions,
            "ai_assist": bool(self.ai_assist.currentData()),
            "ai_instruction": self.ai_instruction.text().strip(),
            "confirmation_status": self.confirmation.currentData(),
            "basis": self.basis.text().strip(),
            "owner": self.owner.text().strip(),
            "enabled": bool(self.chk_enabled.currentData()),
            "draft": bool(self.chk_draft.currentData()),
            "version": base.get("version") or "0.1",
            "test_cases": [],
            "preset_version": base.get("preset_version", 0),
        }
        self.data = data
        self.accept()


class ProblemTypeDialog(QDialog):
    def __init__(self, pt: LedgerType | None, doc_types: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑问题类型说明" if pt else "新增问题类型")
        self.resize(520, 380)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.no = QLineEdit(str(pt.no) if pt else "")
        self.no.setPlaceholderText("留空自动编排")
        if pt:
            self.no.setReadOnly(True)
        self.doc_type = QComboBox()
        for d in doc_types:
            self.doc_type.addItem(f"{d['name']}（{d['code']}）", d["code"])
        if pt:
            idx = self.doc_type.findData(pt.doc_type_code)
            self.doc_type.setCurrentIndex(max(idx, 0))
        self.name = QLineEdit(pt.name if pt else "")
        self.tier = QComboBox()
        for t in TIERS:
            self.tier.addItem(TIER_LABELS[t], t)
        if pt:
            self.tier.setCurrentIndex(max(self.tier.findData(pt.tier), 0))
        self.confirmation = QComboBox()
        for s in CONFIRM_STATUS:
            self.confirmation.addItem(s, s)
        if pt:
            self.confirmation.setCurrentIndex(max(self.confirmation.findData(pt.confirmation_status), 0))
        self.note = QTextEdit(pt.note or "" if pt else "")
        self.note.setMaximumHeight(90)
        form.addRow("序号", self.no)
        form.addRow("文书类型", self.doc_type)
        form.addRow("问题类型名称", self.name)
        form.addRow("初拟层级", self.tier)
        form.addRow("确认状态", self.confirmation)
        form.addRow("说明", self.note)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        data: dict[str, Any] = {"doc_type_code": self.doc_type.currentData(), "name": self.name.text().strip(), "tier": self.tier.currentData(), "confirmation_status": self.confirmation.currentData(), "note": self.note.toPlainText().strip()}
        if self.no.text().strip():
            data["no"] = int(self.no.text().strip())
        return data


class RuleVersionsDialog(QDialog):
    """规则版本历史：每次修改保留的旧版本快照、修改人、时间与修改说明（FR-22）。"""

    def __init__(self, rule_no: str, versions: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"规则版本历史：{rule_no}")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        self.table = make_table(["版本", "修改人", "修改时间", "修改说明"], parent=self)
        for col, width in ((0, 70), (1, 100), (2, 140), (3, 320)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        rows = []
        for row in reversed(versions):
            rows.append(([row.get("version") or "", row.get("changed_by") or "（系统）", (row.get("changed_at") or "").replace("T", " "), row.get("change_note") or ""], row.get("id"), None, None))
        fill_table(self.table, rows)
        self._rows = {row.get("id"): row for row in versions}
        if not rows:
            self.detail.setPlainText("该规则还没有历史版本快照（首次修改时会自动保存旧版本快照）。")
        else:
            self.table.selectRow(0)
            self._show()
        self.table.itemSelectionChanged.connect(self._show)

    def _show(self) -> None:
        row_id = current_data(self.table)
        row = self._rows.get(row_id)
        if row is None:
            return
        snapshot = row.get("snapshot_json") or {}
        if isinstance(snapshot, str):
            snapshot = json.loads(snapshot or "{}")
        lines = [
            f"版本：{row.get('version')}　修改人：{row.get('changed_by') or '（系统）'}　时间：{row.get('changed_at')}",
            f"修改说明：{row.get('change_note') or '—'}",
            "",
            json.dumps(snapshot, ensure_ascii=False, indent=1)[:6000],
        ]
        self.detail.setPlainText("\n".join(lines))


class LedgerWindow(QMainWindow):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("规则台账（94 类问题类型 · 两层结构）")
        self.resize(1280, 820)
        self._ledger: Ledger | None = None
        self._type_by_no: dict[int, LedgerType] = {}
        self._rule_by_no: dict[str, Rule] = {}
        self._std_by_id: dict[str, dict[str, Any]] = {}
        self._build_ui()
        self.reload()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.summary_label)
        tip = QLabel("第一层为 94 种问题类型，第二层为具体规则。L1 自动判定出问题项；L2 只出复核提示；L3 进入人工检查清单。使用默认参数的规则标注“待科室确认”，确认前用于试用提示，不作为正式考核依据。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #7a2e0e; font-size: 11px;")
        layout.addWidget(tip)
        filters = QHBoxLayout()
        self.doc_filter = QComboBox()
        self.doc_filter.addItem("全部文书类型", None)
        for row in self.ctx.repo.list("doc_type", "enabled = 1", order="sort_order, code"):
            self.doc_filter.addItem(f"{row['name']}（{row['code']}）", row["code"])
        self.tier_filter = QComboBox()
        self.tier_filter.addItem("全部层级", None)
        for t in TIERS:
            self.tier_filter.addItem(TIER_LABELS[t], t)
        self.status_filter = QComboBox()
        for label, val in STATUS_FILTERS:
            self.status_filter.addItem(label, val)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("搜索问题类型 / 规则编号 / 规则名称 / 依据")
        for w in (QLabel("文书"), self.doc_filter, self.tier_filter, self.status_filter, self.keyword):
            filters.addWidget(w)
        filters.addStretch(1)
        layout.addLayout(filters)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        # 第一层
        types_tab = QWidget()
        tl = QVBoxLayout(types_tab)
        self.types_table = make_table(["序号", "文书类型", "问题类型", "实际自动化层级", "覆盖情况", "确认状态", "规则数", "对应规则"], parent=types_tab)
        for col, width in ((0, 42), (1, 70), (2, 180), (3, 90), (4, 120), (5, 80), (6, 50), (7, 220)):
            self.types_table.setColumnWidth(col, width)
        tl.addWidget(self.types_table, 3)
        self.type_detail = QPlainTextEdit()
        self.type_detail.setReadOnly(True)
        self.type_detail.setMaximumHeight(120)
        tl.addWidget(self.type_detail)
        tb = QHBoxLayout()
        self.btn_pt_edit = QPushButton("编辑问题类型说明…")
        self.btn_pt_add = QPushButton("新增问题类型…")
        self.btn_pt_start = QPushButton("从该类型新建规则…")
        for btn in (self.btn_pt_edit, self.btn_pt_add, self.btn_pt_start):
            tb.addWidget(btn)
        tb.addStretch(1)
        tl.addLayout(tb)
        self.tabs.addTab(types_tab, "两层台账（问题类型）")

        # 第二层
        rules_tab = QWidget()
        rl = QVBoxLayout(rules_tab)
        self.rules_table = make_table(["规则编号", "规则名称", "文书", "层级", "严重", "输出", "族", "确认状态", "状态", "版本", "用例通过"], parent=rules_tab)
        for col, width in ((0, 84), (1, 170), (2, 62), (3, 38), (4, 48), (5, 54), (6, 60), (7, 78), (8, 44), (9, 48), (10, 96)):
            self.rules_table.setColumnWidth(col, width)
        rl.addWidget(self.rules_table, 3)
        self.rule_detail = QPlainTextEdit()
        self.rule_detail.setReadOnly(True)
        self.rule_detail.setMaximumHeight(120)
        rl.addWidget(self.rule_detail)
        rb1 = QHBoxLayout()
        self.btn_rule_add = QPushButton("新增规则…")
        self.btn_rule_edit = QPushButton("编辑规则…")
        self.btn_rule_toggle = QPushButton("启用/停用")
        self.btn_rule_draft = QPushButton("草稿/转正")
        self.btn_rule_confirm = QPushButton("切换确认状态")
        self.btn_rule_restore = QPushButton("恢复为预置")
        self.btn_rule_delete = QPushButton("删除规则")
        self.btn_rule_versions = QPushButton("版本历史…")
        for btn in (self.btn_rule_add, self.btn_rule_edit, self.btn_rule_toggle, self.btn_rule_draft, self.btn_rule_confirm, self.btn_rule_restore, self.btn_rule_delete, self.btn_rule_versions):
            rb1.addWidget(btn)
        rb1.addStretch(1)
        rl.addLayout(rb1)
        rb2 = QHBoxLayout()
        self.btn_cases_regen = QPushButton("重新生成标准用例")
        self.btn_cases_run = QPushButton("运行当前规则用例")
        self.btn_cases_run_all = QPushButton("运行全部用例")
        self.btn_export_rules = QPushButton("导出规则文件…")
        self.btn_import_rules = QPushButton("导入规则文件…")
        self.btn_export_ledger = QPushButton("导出台账（Excel/CSV/JSON）…")
        for btn in (self.btn_cases_regen, self.btn_cases_run, self.btn_cases_run_all, self.btn_export_rules, self.btn_import_rules, self.btn_export_ledger):
            rb2.addWidget(btn)
        rb2.addStretch(1)
        rl.addLayout(rb2)
        self.cases_table = make_table(["用例编号", "类型", "标题", "期望", "实际", "通过", "差异原因", "来源"], parent=rules_tab)
        for col, width in ((0, 150), (1, 70), (2, 160), (3, 60), (4, 60), (5, 46), (6, 200), (7, 60)):
            self.cases_table.setColumnWidth(col, width)
        self.cases_table.setMaximumHeight(190)
        rl.addWidget(self.cases_table)
        self.tabs.addTab(rules_tab, "规则与测试用例")

        # 第三层：质量评价标准
        qual_tab = QWidget()
        ql = QVBoxLayout(qual_tab)
        self.qual_table = make_table(["编号", "类别", "评价标准原文", "分值/扣分", "处置方式", "对应文书", "对应规则"], parent=qual_tab)
        for col, width in ((0, 62), (1, 100), (2, 330), (3, 66), (4, 130), (5, 66), (6, 150)):
            self.qual_table.setColumnWidth(col, width)
        ql.addWidget(self.qual_table, 3)
        self.qual_detail = QPlainTextEdit()
        self.qual_detail.setReadOnly(True)
        self.qual_detail.setMaximumHeight(120)
        ql.addWidget(self.qual_detail)
        self.tabs.addTab(qual_tab, "质量评价标准（95 项）")

        # 信号
        self.doc_filter.currentIndexChanged.connect(self.reload)
        self.tier_filter.currentIndexChanged.connect(self.reload)
        self.status_filter.currentIndexChanged.connect(self.reload)
        self.keyword.returnPressed.connect(self.reload)
        self.keyword.textChanged.connect(lambda _t: self.reload())
        self.types_table.itemSelectionChanged.connect(self._on_type_selected)
        self.rules_table.itemSelectionChanged.connect(self._on_rule_selected)
        self.qual_table.itemSelectionChanged.connect(self._on_qual_selected)
        self.btn_pt_edit.clicked.connect(lambda: self._edit_problem_type(None))
        self.btn_pt_add.clicked.connect(self._add_problem_type)
        self.btn_pt_start.clicked.connect(self._new_rule_from_type)
        self.btn_rule_add.clicked.connect(self._add_rule)
        self.btn_rule_edit.clicked.connect(self._edit_rule)
        self.btn_rule_toggle.clicked.connect(self._toggle_rule)
        self.btn_rule_draft.clicked.connect(self._toggle_draft)
        self.btn_rule_confirm.clicked.connect(self._toggle_confirm)
        self.btn_rule_restore.clicked.connect(self._restore_rule)
        self.btn_rule_delete.clicked.connect(self._delete_rule)
        self.btn_rule_versions.clicked.connect(self._show_versions)
        self.btn_cases_regen.clicked.connect(self._regen_cases)
        self.btn_cases_run.clicked.connect(self._run_cases)
        self.btn_cases_run_all.clicked.connect(self._run_all_cases)
        self.btn_export_rules.clicked.connect(self._export_rules)
        self.btn_import_rules.clicked.connect(self._import_rules)
        self.btn_export_ledger.clicked.connect(self._export_ledger)

    # ------------------------------------------------------------------ 加载与筛选
    def reload(self) -> None:
        try:
            data = self.ctx.rules.ledger()
        except Exception as exc:  # noqa: BLE001
            warn(self, f"台账加载失败：{exc}")
            return
        self._ledger = data
        self._type_by_no = {t.no: t for t in data.types}
        self._rule_by_no = {r.rule_no: r for r in data.rules}
        self._std_by_id = {s["id"]: s for s in data.quality_standards}
        summary = data.summary()
        tiers = summary["rules_by_tier"]
        coverage = summary["types_by_coverage"]
        self.summary_label.setText(
            f"问题类型 {summary['problem_types']} 类；规则 {summary['rules']} 条（启用 {summary['rules_active']}；L1 {tiers['L1']} / L2 {tiers['L2']} / L3 {tiers['L3']}）；"
            f"已挂规则 {summary['types_with_rules']}/{summary['problem_types']} 类；可自动查 {summary['types_auto']} 类 / 仅辅助提示 {coverage.get(COVERAGE_HINT, 0)} 类 / 已覆盖合计 {coverage.get(COVERAGE_AUTO, 0) + coverage.get(COVERAGE_HINT, 0)} 类；"
            f"用例 {summary['tests_total']} 个（未通过 {summary['tests_failed']}、未运行 {summary['tests_not_run']}）；用户修改规则 {len(data.user_modified)} 条。"
            "【可自动查】L1 且启用；【仅辅助提示】L2；【仍需人工查】L3 或无规则。"
        )
        doc_code = self.doc_filter.currentData()
        tier = self.tier_filter.currentData()
        status = self.status_filter.currentData()
        keyword = self.keyword.text().strip().lower()
        # 问题类型表
        type_rows = []
        for t in data.types:
            if doc_code and t.doc_type_code != doc_code:
                continue
            if tier and t.effective_tier != tier:
                continue
            if keyword and keyword not in (t.name + " " + (t.note or "") + " " + t.doc_type_name).lower() and not any(keyword in r.rule_no.lower() or keyword in r.name.lower() for r in t.rules):
                continue
            rule_nos = "、".join(r.rule_no for r in t.rules) or "（暂无可执行规则）"
            color = {"L1": "#067647", "L2": "#b54708", "L3": "#475467"}.get(t.effective_tier, "#1f2937")
            type_rows.append(([t.no, f"{t.doc_type_name}（{t.doc_type_code}）", t.name, TIER_LABELS.get(t.effective_tier, t.effective_tier), t.coverage, t.confirmation_status, len(t.rules), rule_nos], t.no, {3: color, 5: "#b54708" if t.confirmation_status == "待科室确认" else "#067647"}, None))
        fill_table(self.types_table, type_rows)
        # 规则表
        rule_rows = []
        for r in data.rules:
            if doc_code and doc_code not in [c.upper() for c in r.doc_types] and r.doc_types != ["*"]:
                continue
            if tier and r.tier != tier:
                continue
            if status == "enabled" and not (r.enabled and not r.draft):
                continue
            if status == "draft" and not r.draft:
                continue
            if status == "disabled" and r.enabled:
                continue
            if keyword and keyword not in (r.rule_no + " " + r.name + " " + (r.basis or "") + " " + (r.premise or "")).lower():
                continue
            stat = data.stat(r.rule_no)
            test_text = f"{stat.passed}/{stat.total}" if stat.total else "未生成"
            doc_text = "全部" if r.doc_types == ["*"] else "、".join(r.doc_types)
            color = {"L1": "#067647", "L2": "#b54708", "L3": "#475467"}.get(r.tier, "#1f2937")
            rule_rows.append(
                (
                    [r.rule_no, r.name + ("（用户修改）" if r.rule_no in data.user_modified else ""), doc_text, r.tier, r.severity, r.output_kind, FAMILY_LABELS.get(r.rule_family, r.rule_family), r.confirmation_status, "启用" if r.active else ("草稿" if r.draft else "停用"), r.version, test_text],
                    r.rule_no,
                    {3: color, 7: "#b54708" if r.confirmation_status == "待科室确认" else "#067647", 8: "#067647" if r.active else "#667085", 10: "#b42318" if stat.failed else ("#067647" if stat.total else "#667085")},
                    None,
                )
            )
        fill_table(self.rules_table, rule_rows)
        # 质量评价标准表
        def _num(value: Any) -> Any:
            return int(value) if isinstance(value, float) and value.is_integer() else (value if value is not None else "—")

        qual_rows = []
        for s in data.quality_standards:
            rule_text = "、".join(s["rule_nos"]) if s["rule_nos"] else ("待新增规则" if s["disposition"] == "candidate" else "—")
            color = {"mapped": "#067647", "candidate": "#b54708", "manual": "#175cd3", "out_of_scope": "#667085"}.get(s["disposition"], "#1f2937")
            qual_rows.append(
                (
                    [s["id"], s["category"], s["text"], f"{_num(s.get('score'))} / {_num(s.get('deduction'))}", s["disposition_label"], s.get("doc_type_name") or "—", rule_text],
                    s["id"],
                    {4: color},
                    None,
                )
            )
        fill_table(self.qual_table, qual_rows)
        self.type_detail.setPlainText("")
        self.rule_detail.setPlainText("")
        self.qual_detail.setPlainText("")
        self.cases_table.setRowCount(0)

    def _on_type_selected(self) -> None:
        no = current_data(self.types_table)
        if no is None:
            return
        t = self._type_by_no.get(int(no))
        if t is None:
            return
        lines = [
            f"【{t.no}】{t.doc_type_name} · {t.name}",
            f"历年汇总：出现 {t.count} 次（占 {t.pct}%），涉及 {t.batches} 个批次；预置初拟层级 {t.tier}，按现有规则实际层级 {t.effective_tier}（{t.coverage}）。",
            f"确认状态：{t.confirmation_status}",
            "典型原文：" + ("；".join(t.examples[:6]) if t.examples else "（无）"),
            "勾选表对应条目：" + ("；".join(t.manual_items[:6]) if t.manual_items else "（无）"),
            f"说明：{t.note or '（无）'}",
            "对应规则：" + ("；".join(f"{r.rule_no} {r.name}（{r.tier}，{'启用' if r.active else '未启用'}）" for r in t.rules) if t.rules else "暂无可执行规则（进入人工检查清单）"),
        ]
        self.type_detail.setPlainText("\n".join(lines))

    def _on_qual_selected(self) -> None:
        sid = current_data(self.qual_table)
        if sid is None:
            return
        s = self._std_by_id.get(str(sid))
        if s is None:
            return
        rules_text = "；".join(f"{r['rule_no']} {r['name']}（{r['tier']}）" for r in s.get("rules") or []) or "（无对应规则，见处置方式）"

        def _num(value: Any) -> Any:
            return int(value) if isinstance(value, float) and value.is_integer() else (value if value is not None else "—")

        lines = [
            f"【{s['id']}】{s['category']}（第 {s['seq']} 项）",
            f"评价标准原文：{s['text']}",
            f"分值：{_num(s.get('score'))}　扣分标准：{_num(s.get('deduction'))}　处置方式：{s['disposition_label']}",
            f"对应文书：{s.get('doc_type_name') or '—'}　确认状态：{s.get('confirmation_status') or '待科室确认'}　来源：Excel 第 {s.get('source_row') or '—'} 行",
            f"对应规则：{rules_text}",
            f"说明：{s.get('note') or '—'}",
            "提示：候选新增规则本次未启用自动判定；仅人工检查项已进入相应文书“人工检查”清单。",
        ]
        self.qual_detail.setPlainText("\n".join(lines))

    def _on_rule_selected(self) -> None:
        rule_no = current_data(self.rules_table)
        if rule_no is None:
            return
        rule = self._rule_by_no.get(str(rule_no))
        if rule is None:
            return
        lines = [
            f"【{rule.rule_no}】{rule.name}　版本 {rule.version}　层级 {rule.tier}　严重程度：{rule.severity}　确认状态：{rule.confirmation_status}",
            f"适用文书：{'、'.join(rule.doc_types)}　规则族：{FAMILY_LABELS.get(rule.rule_family, rule.rule_family)}　输出：{rule.output_kind}　负责人：{rule.owner or '待定'}",
            f"触发前提：{rule.premise or '—'}",
            f"说明：{rule.message or '—'}",
            f"修改建议：{rule.suggestion or '—'}",
            f"依据：{rule.basis or '—'}",
            "条件：" + json.dumps(rule.condition.model_dump(mode="json"), ensure_ascii=False),
            "参数：" + json.dumps(rule.params, ensure_ascii=False),
            "例外：" + json.dumps([e.model_dump(mode="json") for e in rule.exceptions], ensure_ascii=False),
            f"大模型辅助：{'是' if rule.ai_assist else '否'}　检查指令：{rule.ai_instruction or '—'}",
        ]
        self.rule_detail.setPlainText("\n".join(lines))
        cases = self.ctx.rules.cases_of(rule.rule_no)
        rows = []
        for row in cases:
            passed = row.get("passed")
            color = "#067647" if passed == 1 else ("#b42318" if passed == 0 else "#667085")
            rows.append(
                (
                    [row.get("case_no") or f"#{row['id']}", row["case_type"], row.get("title") or "", row["expected_result"], row.get("actual_result") or "未运行", {1: "通过", 0: "未通过"}.get(passed, "未运行") if passed in (0, 1) else "未运行", row.get("diff_reason") or "", "自动" if (row.get("source") or "auto") == "auto" else "人工"],
                    row["id"],
                    {5: color},
                    None,
                )
            )
        fill_table(self.cases_table, rows)

    # ------------------------------------------------------------------ 规则维护
    def _selected_rule(self) -> Rule | None:
        rule_no = current_data(self.rules_table)
        return self._rule_by_no.get(str(rule_no)) if rule_no is not None else None

    def _doc_types(self) -> list[dict[str, Any]]:
        return self.ctx.repo.list("doc_type", "1=1", order="sort_order, code")

    def _save_rule_dialog(self, dialog: RuleEditDialog) -> None:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        note = dialog.change_note.text().strip() or ("新增规则" if self._selected_rule() is None else "")
        if not note:
            note = "修改规则（未填写说明）"
        try:
            rule, results = self.ctx.rules.save_rule(dialog.data, operator=self.ctx.operator, change_note=note)
        except ValidationError as exc:
            errors = "；".join(f"{'.'.join(str(x) for x in e['loc'])}：{e['msg']}" for e in exc.errors()[:5])
            warn(self, f"规则数据校验失败：{errors}")
            return
        except Exception as exc:  # noqa: BLE001
            warn(self, f"保存规则失败：{exc}")
            return
        failed = [r for r in results if not r.passed]
        info(self, f"已保存规则 {rule.rule_no}（版本 {rule.version}）。标准用例运行 {len(results)} 个，通过 {len(results) - len(failed)} 个" + (f"，未通过 {len(failed)} 个：{', '.join(r.case_no for r in failed[:5])}" if failed else "。"))
        self.reload()
        self._select_rule(rule.rule_no)

    def _select_rule(self, rule_no: str) -> None:
        for row in range(self.rules_table.rowCount()):
            item = self.rules_table.item(row, 0)
            if item is not None and item.text() == rule_no:
                self.rules_table.selectRow(row)
                return

    def _add_rule(self) -> None:
        self._save_rule_dialog(RuleEditDialog(None, self._doc_types(), self))

    def _new_rule_from_type(self) -> None:
        no = current_data(self.types_table)
        t = self._type_by_no.get(int(no)) if no is not None else None
        dialog = RuleEditDialog(None, self._doc_types(), self)
        if t is not None:
            dialog.doc_types.setText(t.doc_type_code)
            dialog.problem_types.setText(str(t.no))
        self._save_rule_dialog(dialog)

    def _edit_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        self._save_rule_dialog(RuleEditDialog(rule, self._doc_types(), self))

    def _toggle_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        new_state = not rule.enabled
        self.ctx.rules.set_rule_flags(rule.rule_no, enabled=new_state, operator=self.ctx.operator, note="启用" if new_state else "停用")
        self.reload()
        self._select_rule(rule.rule_no)

    def _toggle_draft(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        self.ctx.rules.set_rule_flags(rule.rule_no, draft=not rule.draft, operator=self.ctx.operator, note="转为正式" if rule.draft else "设为草稿")
        self.reload()
        self._select_rule(rule.rule_no)

    def _toggle_confirm(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        new_status = "已确认" if rule.confirmation_status != "已确认" else "待科室确认"
        if not confirm(self, f"把规则 {rule.rule_no} 的确认状态改为“{new_status}”？\n确认状态变化会递增版本并保留快照。"):
            return
        self.ctx.rules.set_rule_flags(rule.rule_no, confirmation_status=new_status, operator=self.ctx.operator, note=f"确认状态改为{new_status}")
        self.reload()
        self._select_rule(rule.rule_no)

    def _restore_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        if not confirm(self, f"把规则 {rule.rule_no} 恢复为预置内容？用户修改将被覆盖（旧版本仍在版本记录中）。"):
            return
        try:
            ok = self.ctx.rules.restore_preset(rule.rule_no, self.ctx.presets, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        if not ok:
            info(self, "该规则不是预置规则，无法恢复为预置。")
            return
        self.reload()
        self._select_rule(rule.rule_no)

    def _delete_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        if not confirm(self, f"删除规则 {rule.rule_no} {rule.name}？预置规则不能删除；有测试用例和版本记录会一并清理（操作记入日志）。"):
            return
        try:
            self.ctx.rules.delete_rule(rule.rule_no, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _show_versions(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        versions = self.ctx.rules.rule_versions(rule.rule_no)
        dialog = RuleVersionsDialog(rule.rule_no, versions, self)
        dialog.exec()

    def _add_problem_type(self) -> None:
        self._edit_problem_type(None)

    def _edit_problem_type(self, pt: LedgerType | None = None) -> None:
        if pt is None:
            no = current_data(self.types_table)
            pt = self._type_by_no.get(int(no)) if no is not None and not isinstance(no, LedgerType) else None
            if pt is None:
                info(self, "请先在问题类型列表中选中一行。")
                return
        dialog = ProblemTypeDialog(pt, self._doc_types(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if not values.get("name"):
            warn(self, "问题类型名称不能为空")
            return
        try:
            self.ctx.rules.save_problem_type(values, self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    # ------------------------------------------------------------------ 测试用例
    def _regen_cases(self) -> None:
        rule = self._selected_rule()
        targets = [rule.rule_no] if rule else None
        try:
            count = self.ctx.rules.regenerate_cases(targets)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"生成标准用例失败：{exc}")
            return
        info(self, f"已生成 {count} 个标准用例" + (f"（{rule.rule_no}）" if rule else "（全部缺少自动用例的规则）") + "。")
        self.reload()
        if rule:
            self._select_rule(rule.rule_no)

    def _run_cases(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            info(self, "请先选中一条规则。")
            return
        self._run_tests([rule.rule_no])

    def _run_all_cases(self) -> None:
        self._run_tests(None)

    def _run_tests(self, rule_nos: list[str] | None) -> None:
        try:
            results = self.ctx.rules.run_tests(rule_nos, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"运行用例失败：{exc}")
            return
        failed = [r for r in results if not r.passed]
        info(self, f"运行 {len(results)} 个用例：通过 {len(results) - len(failed)} 个，未通过 {len(failed)} 个。" + ("\n" + "\n".join(f"{r.case_no}（{r.rule_no}）期望 {r.expected} 实际 {r.actual}：{r.diff_reason}" for r in failed[:8]) if failed else ""))
        selected = self._selected_rule()
        self.reload()
        if selected:
            self._select_rule(selected.rule_no)

    # ------------------------------------------------------------------ 导入导出
    def _export_rules(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出规则文件", str(self.ctx.paths.exports_dir / "chartproof_rules.json"), "JSON (*.json);;YAML (*.yaml)")
        if not path:
            return
        rule = self._selected_rule()
        try:
            written = self.ctx.rules.export_rules(path, [rule.rule_no] if rule and confirm(self, "只导出当前选中的规则？\n选“否”导出全部规则。", "导出范围") else None)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导出规则失败：{exc}")
            return
        info(self, f"已导出规则文件：\n{written}")

    def _import_rules(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入规则文件", str(self.ctx.paths.exports_dir), "规则文件 (*.json *.yaml *.yml)")
        if not path:
            return
        overwrite = confirm(self, "导入时如果规则编号已存在，是否覆盖更新？\n选“是”覆盖（递增版本）；选“否”跳过已存在规则。", "导入规则")
        try:
            stats = self.ctx.rules.import_rules(path, operator=self.ctx.operator, overwrite=overwrite)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导入规则失败：{exc}")
            return
        info(self, f"导入完成：新增 {stats.get('created', 0)}，更新 {stats.get('updated', 0)}，跳过 {stats.get('skipped', 0)}，失败 {stats.get('errors', 0)}。")
        self.reload()

    def _export_ledger(self) -> None:
        path, selected = QFileDialog.getSaveFileName(self, "导出规则台账", str(self.ctx.paths.exports_dir / f"规则台账_{now_iso()[:10]}.xlsx"), "Excel (*.xlsx);;CSV (*.csv);;JSON (*.json)")
        if not path:
            return
        fmt = {"xlsx": "xlsx", "csv": "csv", "json": "json"}.get(path.rsplit(".", 1)[-1].lower(), "xlsx")
        try:
            written = self.ctx.rules.export_ledger(path, fmt=fmt)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导出台账失败：{exc}")
            return
        info(self, f"已导出规则台账：\n{written}")


__all__ = ["LedgerWindow", "ProblemTypeDialog", "RuleEditDialog", "RuleVersionsDialog"]
