"""管理类窗口：词典、名册、设置、操作日志、模型调用记录、备份恢复、回收站与清理。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from chartproof.services.ai import extract_usage_numbers
from chartproof.services.audit import ACTION_LABELS
from chartproof.services.backup import BackupError, migrate_data_dir
from chartproof.services.dictionaries import ATTR_HINTS, LIST_ATTRS
from chartproof.services.settings import BACKUP_MODES
from chartproof.ui.helpers import confirm, current_data, fill_table, info, make_table, selected_data, warn
from chartproof.util import json_loads, now_iso
from chartproof.version import version_text


def _show_window(parent: QWidget | None, window: QWidget) -> None:
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    if parent is not None:
        windows = getattr(parent, "_managed_windows", [])
        windows.append(window)
        parent._managed_windows = windows
    window.show()


def open_ledger(ctx: Any, parent: QWidget | None = None) -> None:
    from chartproof.ui.ledger_window import LedgerWindow

    _show_window(parent, LedgerWindow(ctx, parent))


def open_templates(ctx: Any, parent: QWidget | None = None) -> None:
    from chartproof.ui.template_window import TemplateWindow

    _show_window(parent, TemplateWindow(ctx, parent))


# ---------------------------------------------------------------------- 词典
class DictEditDialog(QDialog):
    def __init__(self, dict_types: list[dict[str, Any]], data: dict[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑词条" if data else "新增词条")
        self.resize(520, 440)
        data = data or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.dict_type = QComboBox()
        for t in dict_types:
            self.dict_type.addItem(f"{t.get('label') or t['dict_type']}（{t['dict_type']}）", t["dict_type"])
        if data.get("dict_type"):
            self.dict_type.setCurrentIndex(max(self.dict_type.findData(data["dict_type"]), 0))
        self.term = QLineEdit(data.get("term") or "")
        self.aliases = QLineEdit("、".join(data.get("aliases") or []))
        self.aliases.setPlaceholderText("别名/同义词，用顿号或逗号分隔")
        attrs = data.get("attrs") or {}
        self.attrs = QPlainTextEdit(json.dumps(attrs, ensure_ascii=False, indent=1) if attrs else "{}")
        self.attrs.setMaximumHeight(120)
        self.note = QLineEdit(data.get("note") or "")
        self.hint = QLabel("属性（JSON）示例：" + "；".join(ATTR_HINTS.values()) + f"。列表型属性（{', '.join(LIST_ATTRS)}）请写 JSON 数组。")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #475467; font-size: 11px;")
        form.addRow("词典类别", self.dict_type)
        form.addRow("词条", self.term)
        form.addRow("别名", self.aliases)
        form.addRow("属性（JSON）", self.attrs)
        form.addRow("说明", self.note)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if not self.term.text().strip():
            warn(self, "词条不能为空")
            return
        try:
            attrs = json.loads(self.attrs.toPlainText() or "{}")
            if not isinstance(attrs, dict):
                raise ValueError("属性应为 JSON 对象")
        except ValueError as exc:
            warn(self, f"属性 JSON 格式不正确：{exc}")
            return
        aliases = [p.strip() for p in self.aliases.text().replace(",", "、").replace("，", "、").split("、") if p.strip()]
        self.values = {"dict_type": self.dict_type.currentData(), "term": self.term.text().strip(), "aliases": aliases, "attrs": attrs, "note": self.note.text().strip() or None}
        self.accept()


class DictionariesDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("词典管理")
        self.resize(1080, 680)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.type_combo = QComboBox()
        self.type_combo.addItem("全部类别", None)
        self._types = [{"dict_type": key, "label": label} for key, label in self.ctx.dictionaries.types().items()]
        for t in self._types:
            count = self.ctx.repo.count("dictionary", "dict_type = ?", (t["dict_type"],))
            self.type_combo.addItem(f"{t['label']}（{count}）", t["dict_type"])
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("搜索词条 / 别名")
        top.addWidget(QLabel("类别"))
        top.addWidget(self.type_combo)
        top.addWidget(self.keyword, 1)
        layout.addLayout(top)
        self.table = make_table(["类别", "词条", "别名", "属性", "启用", "确认状态", "版本", "更新时间", "说明"])
        for col, width in ((0, 90), (1, 110), (2, 120), (3, 200), (4, 40), (5, 76), (6, 40), (7, 120), (8, 120)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_add = QPushButton("新增…")
        self.btn_edit = QPushButton("编辑…")
        self.btn_toggle = QPushButton("启用/停用")
        self.btn_confirm = QPushButton("标为已确认")
        self.btn_delete = QPushButton("删除")
        self.btn_restore = QPushButton("恢复预置")
        self.btn_export = QPushButton("导出 CSV…")
        self.btn_import = QPushButton("导入 CSV…")
        for btn in (self.btn_add, self.btn_edit, self.btn_toggle, self.btn_confirm, self.btn_delete, self.btn_restore, self.btn_export, self.btn_import):
            btns.addWidget(btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("预置词典只包含历年汇总和勾选表中出现的词，状态为“待科室确认”；其余由维护人员逐步添加。修改保留版本、修改人和时间并记入操作日志。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.type_combo.currentIndexChanged.connect(self.reload)
        self.keyword.textChanged.connect(lambda _t: self.reload())
        self.table.itemDoubleClicked.connect(lambda _i: self._edit())
        self.btn_add.clicked.connect(self._add)
        self.btn_edit.clicked.connect(self._edit)
        self.btn_toggle.clicked.connect(self._toggle)
        self.btn_confirm.clicked.connect(self._confirm)
        self.btn_delete.clicked.connect(self._delete)
        self.btn_restore.clicked.connect(self._restore)
        self.btn_export.clicked.connect(self._export)
        self.btn_import.clicked.connect(self._import)
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.dictionaries.list(dict_type=self.type_combo.currentData(), keyword=self.keyword.text().strip())
        self._rows = {r["id"]: r for r in rows}
        table_rows = []
        for r in rows:
            attrs = json.dumps(r.get("attrs") or {}, ensure_ascii=False)
            table_rows.append(([r["dict_type"], r["term"], "、".join(r.get("aliases") or []), attrs, "是" if r.get("enabled") else "否", r.get("confirmation_status") or "", r.get("version"), (r.get("updated_at") or "").replace("T", " "), r.get("note") or ""], r["id"], {5: "#b54708" if r.get("confirmation_status") == "待科室确认" else "#067647"}, None))
        fill_table(self.table, table_rows)

    def _selected_rows(self) -> list[dict[str, Any]]:
        return [self._rows[i] for i in selected_data(self.table) if i in self._rows]

    def _add(self) -> None:
        dialog = DictEditDialog(self._types, {"dict_type": self.type_combo.currentData()}, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.dictionaries.save(dialog.values, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _edit(self) -> None:
        rows = self._selected_rows()
        if not rows:
            info(self, "请先选中一个词条。")
            return
        row = rows[0]
        dialog = DictEditDialog(self._types, row, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.dictionaries.save(dialog.values, dict_id=row["id"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _toggle(self) -> None:
        rows = self._selected_rows()
        if not rows:
            info(self, "请先选中词条。")
            return
        for row in rows:
            self.ctx.dictionaries.set_enabled(row["id"], not row.get("enabled"), operator=self.ctx.operator)
        self.reload()

    def _confirm(self) -> None:
        rows = self._selected_rows()
        if not rows:
            info(self, "请先选中词条。")
            return
        self.ctx.dictionaries.set_confirmed([r["id"] for r in rows], True, operator=self.ctx.operator)
        self.reload()

    def _delete(self) -> None:
        rows = self._selected_rows()
        if not rows:
            info(self, "请先选中词条。")
            return
        if not confirm(self, f"删除选中的 {len(rows)} 个词条？预置词条不能删除（可停用或恢复预置）。"):
            return
        for row in rows:
            try:
                self.ctx.dictionaries.delete(row["id"], operator=self.ctx.operator)
            except Exception as exc:  # noqa: BLE001
                warn(self, str(exc))
        self.reload()

    def _restore(self) -> None:
        rows = self._selected_rows()
        if not rows:
            info(self, "请先选中词条。")
            return
        for row in rows:
            ok = self.ctx.dictionaries.restore_preset(row["id"], self.ctx.presets, operator=self.ctx.operator)
            if not ok:
                info(self, f"词条“{row['term']}”不是预置词条，无法恢复。")
        self.reload()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出词典 CSV", str(self.ctx.paths.exports_dir / "词典.csv"), "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            written = self.ctx.dictionaries.export_csv(path, dict_type=self.type_combo.currentData())
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        info(self, f"已导出词典：\n{written}")

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入词典 CSV", str(self.ctx.paths.exports_dir), "CSV 文件 (*.csv)")
        if not path:
            return
        overwrite = confirm(self, "CSV 中已存在的词条是否覆盖更新？\n选“是”覆盖；选“否”跳过。")
        try:
            stats = self.ctx.dictionaries.import_csv(path, operator=self.ctx.operator, overwrite=overwrite)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导入词典失败：{exc}")
            return
        info(self, f"导入完成：新增 {stats.get('created', 0)}，更新 {stats.get('updated', 0)}，跳过 {stats.get('skipped', 0)}。")
        self.reload()


def open_dictionaries(ctx: Any, parent: QWidget | None = None) -> None:
    DictionariesDialog(ctx, parent).exec()


# ---------------------------------------------------------------------- 文书类型
class DocTypeEditDialog(QDialog):
    def __init__(self, row: dict[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑文书类型" if row else "新增文书类型")
        self.setMinimumWidth(420)
        row = row or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.code = QLineEdit(row.get("code") or "")
        self.code.setPlaceholderText("2～4 位大写字母编码，如 SS（规则/模板引用此编码）")
        if row:
            self.code.setReadOnly(True)
        self.abbreviation = QLineEdit(row.get("abbreviation") or "")
        self.abbreviation.setPlaceholderText("简称，如 手术护理")
        self.name = QLineEdit(row.get("name") or "")
        self.description = QLineEdit(row.get("description") or "")
        self.enabled = QCheckBox("启用")
        self.enabled.setChecked(bool(row.get("enabled", True)))
        self.sort_order = QSpinBox()
        self.sort_order.setRange(0, 999)
        self.sort_order.setValue(int(row.get("sort_order") or 0))
        form.addRow("编码", self.code)
        form.addRow("简称", self.abbreviation)
        form.addRow("名称", self.name)
        form.addRow("说明", self.description)
        form.addRow("", self.enabled)
        form.addRow("排序", self.sort_order)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        code = self.code.text().strip().upper()
        if not (2 <= len(code) <= 4) or not code.isalpha():
            warn(self, "编码应为 2～4 位大写字母")
            return
        if not self.name.text().strip() or not self.abbreviation.text().strip():
            warn(self, "名称和简称不能为空")
            return
        self.values = {
            "code": code, "abbreviation": self.abbreviation.text().strip(), "name": self.name.text().strip(),
            "description": self.description.text().strip() or None, "enabled": int(self.enabled.isChecked()), "sort_order": self.sort_order.value(),
        }
        self.accept()


class DocTypesDialog(QDialog):
    """文书类型管理（FR-16）：新增、编辑、启用/停用、排序；新增类型可关联模板和规则。"""

    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("文书类型管理")
        self.resize(760, 480)
        layout = QVBoxLayout(self)
        self.table = make_table(["编码", "简称", "名称", "启用", "排序", "模板数", "说明"])
        for col, width in ((0, 56), (1, 80), (2, 110), (3, 44), (4, 44), (5, 56), (6, 240)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_add = QPushButton("新增…")
        self.btn_edit = QPushButton("编辑…")
        self.btn_toggle = QPushButton("启用/停用")
        for btn in (self.btn_add, self.btn_edit, self.btn_toggle):
            btns.addWidget(btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("初始预置 12 类文书；类型可自由新增、停用。新增类型后可在“模板与字段管理”中为其建立模板，在规则台账中让规则引用该编码（改造 R-ALL 或新建规则）。停用不影响历史文书。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.table.itemDoubleClicked.connect(lambda _i: self._edit())
        self.btn_add.clicked.connect(self._add)
        self.btn_edit.clicked.connect(self._edit)
        self.btn_toggle.clicked.connect(self._toggle)
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.repo.list("doc_type", "1=1", order="sort_order, code")
        self._rows = {r["id"]: r for r in rows}
        table_rows = []
        for r in rows:
            templates = self.ctx.repo.count("doc_template", "doc_type_id = ?", (r["id"],))
            table_rows.append(([r["code"], r.get("abbreviation") or "", r["name"], "是" if r.get("enabled") else "否", r.get("sort_order") or 0, templates, r.get("description") or ""], r["id"], {3: "#067647" if r.get("enabled") else "#667085"}, None))
        fill_table(self.table, table_rows)

    def _selected(self) -> dict[str, Any] | None:
        row_id = current_data(self.table)
        return self._rows.get(row_id) if row_id is not None else None

    def _add(self) -> None:
        dialog = DocTypeEditDialog(None, self)
        dialog.sort_order.setValue(len(self._rows) + 1)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self.ctx.repo.find("doc_type", "code = ?", (dialog.values["code"],)):
            warn(self, f"文书类型编码 {dialog.values['code']} 已存在")
            return
        new_id = self.ctx.repo.insert("doc_type", dialog.values)
        self.ctx.audit.record("template_change", operator=self.ctx.operator, object_type="doc_type", object_id=new_id, detail={"action": "新增文书类型", "code": dialog.values["code"], "name": dialog.values["name"]})
        self.reload()

    def _edit(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一个文书类型。")
            return
        dialog = DocTypeEditDialog(row, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = {k: v for k, v in dialog.values.items() if k != "code"}
        self.ctx.repo.update("doc_type", row["id"], values)
        self.ctx.audit.record("template_change", operator=self.ctx.operator, object_type="doc_type", object_id=row["id"], detail={"action": "修改文书类型", "code": row["code"]})
        self.reload()

    def _toggle(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一个文书类型。")
            return
        enabled = not row.get("enabled")
        self.ctx.repo.update("doc_type", row["id"], {"enabled": int(enabled)})
        self.ctx.audit.record("template_change", operator=self.ctx.operator, object_type="doc_type", object_id=row["id"], detail={"action": "启用" if enabled else "停用", "code": row["code"]})
        self.reload()


def open_doc_types(ctx: Any, parent: QWidget | None = None) -> None:
    DocTypesDialog(ctx, parent).exec()


# ---------------------------------------------------------------------- 人员名册
class StaffEditDialog(QDialog):
    def __init__(self, row: dict[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑人员" if row else "新增人员")
        self.setMinimumWidth(360)
        row = row or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(row.get("name") or "")
        self.staff_no = QLineEdit(row.get("staff_no") or "")
        self.role = QComboBox()
        for r in ("护士", "医师", "其他"):
            self.role.addItem(r, r)
        self.role.setCurrentIndex(max(self.role.findData(row.get("role") or "护士"), 0))
        self.enabled = QCheckBox("启用")
        self.enabled.setChecked(bool(row.get("enabled", True)))
        self.note = QLineEdit(row.get("note") or "")
        form.addRow("姓名", self.name)
        form.addRow("工号", self.staff_no)
        form.addRow("岗位类别", self.role)
        form.addRow("", self.enabled)
        form.addRow("备注", self.note)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        return {"name": self.name.text().strip(), "staff_no": self.staff_no.text().strip(), "role": self.role.currentData(), "enabled": self.enabled.isChecked(), "note": self.note.text().strip() or None}


class RosterDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("人员名册")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        self.table = make_table(["姓名", "工号", "岗位类别", "启用", "备注", "更新时间"])
        for col, width in ((0, 100), (1, 80), (2, 78), (3, 44), (4, 180), (5, 140)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_add = QPushButton("新增…")
        self.btn_edit = QPushButton("编辑…")
        self.btn_toggle = QPushButton("启用/停用")
        self.btn_export = QPushButton("导出 CSV…")
        self.btn_import = QPushButton("导入 CSV…")
        for btn in (self.btn_add, self.btn_edit, self.btn_toggle, self.btn_export, self.btn_import):
            btns.addWidget(btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("名册初始为空，由维护人员录入或 CSV 导入（列：姓名、工号、岗位类别、启用、备注）。名册用于选择当前操作人、工号与姓名核对、人工核对签名时参照。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.table.itemDoubleClicked.connect(lambda _i: self._edit())
        self.btn_add.clicked.connect(self._add)
        self.btn_edit.clicked.connect(self._edit)
        self.btn_toggle.clicked.connect(self._toggle)
        self.btn_export.clicked.connect(self._export)
        self.btn_import.clicked.connect(self._import)
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.staff.list()
        self._rows = {r["id"]: r for r in rows}
        fill_table(self.table, [([r["name"], r.get("staff_no") or "", r.get("role") or "", "是" if r.get("enabled") else "否", r.get("note") or "", (r.get("updated_at") or "").replace("T", " ")], r["id"], None, None) for r in rows])

    def _selected(self) -> dict[str, Any] | None:
        row_id = current_data(self.table)
        return self._rows.get(row_id) if row_id is not None else None

    def _add(self) -> None:
        dialog = StaffEditDialog(None, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.staff.save(dialog.values(), operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _edit(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一个人。")
            return
        dialog = StaffEditDialog(row, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.ctx.staff.save(dialog.values(), staff_id=row["id"], operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        self.reload()

    def _toggle(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一个人。")
            return
        self.ctx.staff.set_enabled(row["id"], not row.get("enabled"), operator=self.ctx.operator)
        self.reload()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出名册 CSV", str(self.ctx.paths.exports_dir / "人员名册.csv"), "CSV 文件 (*.csv)")
        if path:
            self.ctx.staff.export_csv(path)
            info(self, f"已导出名册：\n{path}")

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入名册 CSV", str(self.ctx.paths.exports_dir), "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            stats = self.ctx.staff.import_csv(path, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"导入名册失败：{exc}")
            return
        info(self, f"导入完成：新增 {stats.get('created', 0)}，更新 {stats.get('updated', 0)}，跳过 {stats.get('skipped', 0)}。")
        self.reload()


def open_roster(ctx: Any, parent: QWidget | None = None) -> None:
    RosterDialog(ctx, parent).exec()


# ---------------------------------------------------------------------- 设置
class SettingsDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None, *, focus_llm: bool = False):
        super().__init__(parent)
        self.ctx = ctx
        self.changed = False
        self.setWindowTitle("系统设置")
        self.resize(760, 660)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._build_basic_tab()
        self._build_quality_tab()
        self._build_backup_tab()
        self._build_print_tab()
        self._build_llm_tab()
        self._build_about_tab()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存设置")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if focus_llm:
            self.tabs.setCurrentIndex(4)

    def _setting_widgets(self) -> list[tuple[str, QWidget]]:
        return getattr(self, "_widgets", [])

    def _register(self, key: str, widget: QWidget) -> QWidget:
        if not hasattr(self, "_widgets"):
            self._widgets = []
        self._widgets.append((key, widget))
        return widget

    def _spin(self, key: str, low: float, high: float, *, decimals: int = 0, step: float = 1.0) -> QWidget:
        widget = QDoubleSpinBox() if decimals else QSpinBox()
        if decimals:
            widget.setDecimals(decimals)
            widget.setSingleStep(step)
        widget.setRange(low, high)
        value = self.ctx.settings.get(key)
        widget.setValue(float(value) if decimals else int(value or 0))
        return self._register(key, widget)

    def _check(self, key: str, label: str) -> QCheckBox:
        box = QCheckBox(label)
        box.setChecked(bool(self.ctx.settings.get(key)))
        self._register(key, box)
        return box

    def _line(self, key: str, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(str(self.ctx.settings.get(key) or ""))
        edit.setPlaceholderText(placeholder)
        return self._register(key, edit)

    def _build_basic_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        data_dir = QLineEdit(str(self.ctx.paths.data_dir))
        data_dir.setReadOnly(True)
        form.addRow("当前数据目录", data_dir)
        btn_migrate = QPushButton("迁移数据目录…")
        btn_migrate.clicked.connect(self._migrate)
        form.addRow("", btn_migrate)
        layout.addLayout(form)
        tip = QLabel(
            "默认数据目录为本机固定磁盘上的独立目录（D:\\ChartProof，没有 D 盘时为 C:\\ChartProof）。首次启动后可在此修改；迁移会复制数据库、原始文件与配置并校验数据库完整性，完成后需要重启软件生效。\n"
            "涉及患者隐私的原始文件、识别结果、备份均保存在本机数据目录；软件不设账号密码，数据由 Windows 账户与文件权限保护。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467;")
        layout.addWidget(tip)
        layout.addStretch(1)
        self.tabs.addTab(tab, "数据目录")

    def _build_quality_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        form.addRow("单文件大小上限（MB）", self._spin("import.max_file_mb", 1, 4096))
        form.addRow("图片短边下限（像素，临时值）", self._spin("import.min_short_side", 100, 5000))
        form.addRow("识别并发数", self._spin("ocr.concurrency", 1, 4))
        form.addRow("识别前去歪斜", self._check("ocr.deskew", "启用"))
        form.addRow("识别前裁边", self._check("ocr.crop_borders", "启用"))
        form.addRow("识别前灰度/对比度增强", self._check("ocr.enhance", "启用"))
        form.addRow("文本型页面预览分辨率（DPI）", self._spin("ocr.dpi_text_page", 72, 400))
        form.addRow("识别用分辨率（DPI）", self._spin("ocr.dpi_ocr", 72, 400))
        layout.addLayout(form)
        tip = QLabel("以下是页级/字段级识别质量门槛（临时值，真实样本实测后由双方书面确认）：未达门槛时相关规则不硬判，转人工复核。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #7a2e0e;")
        layout.addWidget(tip)
        qform = QFormLayout()
        qform.addRow("字段置信度门槛（0～1）", self._spin("quality.default_min_confidence", 0.0, 1.0, decimals=2, step=0.05))
        qform.addRow("每页最少文字块数", self._spin("quality.page_min_blocks", 1, 100))
        qform.addRow("每页平均置信度下限（0～1）", self._spin("quality.page_min_mean_confidence", 0.0, 1.0, decimals=2, step=0.05))
        qform.addRow("清晰度下限", self._spin("quality.min_blur", 0, 1000, decimals=1, step=5))
        qform.addRow("检查页码连续性", self._check("quality.page_number_check", "启用"))
        qform.addRow("概况修改后自动重跑依赖规则", self._check("rules.recheck_profile_rules", "启用"))
        layout.addLayout(qform)
        layout.addStretch(1)
        self.tabs.addTab(tab, "识别与质量")

    def _build_backup_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        mode = QComboBox()
        for key, label in BACKUP_MODES.items():
            mode.addItem(label, key)
        mode.setCurrentIndex(max(mode.findData(self.ctx.settings.get("backup.mode", "daily")), 0))
        self._register("backup.mode", mode)
        form.addRow("自动备份时机", mode)
        form.addRow("保留份数", self._spin("backup.keep", 1, 100))
        loc_row = QHBoxLayout()
        loc = self._line("backup.location", "留空则备份到数据目录下 backup 文件夹")
        btn_browse = QPushButton("选择…")
        btn_browse.clicked.connect(lambda: self._browse_dir(loc))
        loc_row.addWidget(loc, 1)
        loc_row.addWidget(btn_browse)
        form.addRow("备份位置", loc_row)
        form.addRow("数据保留", self._check("retention.auto_clean", "启用自动清理（默认关闭）"))
        form.addRow("自动清理超过（月）", self._spin("retention.months", 1, 120))
        layout.addLayout(form)
        btns = QHBoxLayout()
        btn_now = QPushButton("立即备份")
        btn_backup = QPushButton("备份与恢复管理…")
        btn_recycle = QPushButton("回收站与清理…")
        btn_now.clicked.connect(self._backup_now)
        btn_backup.clicked.connect(lambda: open_backup(self.ctx, self, on_changed=self._after_change))
        btn_recycle.clicked.connect(lambda: open_recycle(self.ctx, self, on_changed=self._after_change))
        for btn in (btn_now, btn_backup, btn_recycle):
            btns.addWidget(btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("备份包含数据库、原始文件（按内容增量）、模板/规则/词典配置与设置（不含大模型配置与密钥）；排除可重建缓存。恢复前会自动备份当前数据。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467;")
        layout.addWidget(tip)
        layout.addStretch(1)
        self.tabs.addTab(tab, "备份与清理")

    def _build_print_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        for key, label in (("print.show_name", "打印件默认显示姓名"), ("print.show_inpatient_no", "打印件默认显示住院号"), ("print.show_bed_no", "打印件默认显示床号")):
            form.addRow(label, self._check(key, "显示（打印前仍可取消）"))
        orientation = QComboBox()
        orientation.addItem("A4 纵向", "portrait")
        orientation.addItem("A4 横向", "landscape")
        orientation.setCurrentIndex(max(orientation.findData(self.ctx.settings.get("print.orientation", "portrait")), 0))
        self._register("print.orientation", orientation)
        form.addRow("默认纸张方向", orientation)
        layout.addLayout(form)
        tip = QLabel("每次打印都会记录当前操作人、Windows 用户名、时间、患者组/文书范围和清单类型，写入操作日志。打印件上的“未发现已配置规则问题”会附带“不等同于绝对合格”的说明。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467;")
        layout.addWidget(tip)
        layout.addStretch(1)
        self.tabs.addTab(tab, "打印")

    def _build_llm_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()
        self.llm_enabled = QCheckBox("启用大模型辅助（默认关闭；关闭时软件不发起任何网络请求）")
        self.llm_enabled.setChecked(self.ctx.settings.llm_enabled)
        form.addRow("", self.llm_enabled)
        form.addRow("接口地址（Base URL）", self._line("llm.base_url", "填写 OpenAI 兼容接口地址，如院内部署 http://127.0.0.1:8000/v1"))
        form.addRow("文本模型名称", self._line("llm.text_model", "填写接口使用的文本模型名称（与接口地址配套必填）"))
        form.addRow("多模态模型名称", self._line("llm.vision_model", "用于多模态识别（照片/低质量页/勾选签名/曲线/手写）；不启用可留空"))
        form.addRow("单次超时（秒）", self._spin("llm.timeout", 5, 600))
        form.addRow("并发数", self._spin("llm.concurrency", 1, 4))
        form.addRow("", self._check("llm.mask", "发送前遮蔽患者标识（默认开启；关闭须经知情确认）"))
        form.addRow("", self._check("llm.auto_multimodal", "导入后自动执行多模态识别（默认手动触发）"))
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("写入数据目录 config/llm.key（也可用环境变量 CHART_PROOF_LLM_KEY）；不写库、不写日志、不进备份/导出/安装包")
        form.addRow("API Key（覆盖）", self.api_key_edit)
        layout.addLayout(form)
        row = QHBoxLayout()
        btn_test = QPushButton("保存并测试连接")
        btn_calls = QPushButton("查看大模型调用日志…")
        btn_test.clicked.connect(self._test_llm)
        btn_calls.clicked.connect(lambda: open_ai_calls(self.ctx, self))
        row.addWidget(btn_test)
        row.addWidget(btn_calls)
        row.addStretch(1)
        layout.addLayout(row)
        self.llm_status = QLabel("")
        self.llm_status.setWordWrap(True)
        self.llm_status.setStyleSheet("color: #475467;")
        layout.addWidget(self.llm_status)
        tip = QLabel(
            "开启后，相关文书内容会发送到所配置的模型接口。每次调用前默认遮蔽患者标识（姓名、住院号、床号、身份证号）；多模态识别发送图片前会遮挡识别到的标识区域，无法定位标识时不发送图片。\n"
            "大模型与多模态的输出只生成“AI 提示”复核项，不自动判不合格、不生成问题项；依赖 AI 识别字段的规则一律转复核，人工确认后才参与 L1 判定。调用失败、超时或格式不符时放弃结果，不影响本地识别与规则执行。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #7a2e0e; font-size: 11px;")
        layout.addWidget(tip)
        layout.addStretch(1)
        self.tabs.addTab(tab, "大模型辅助")
        self._refresh_llm_status()

    def _refresh_llm_status(self) -> None:
        providers = self.ctx.ai.providers()
        names = "；".join(f"{p.name} {p.model}（{'已配置密钥' if p.api_key else '无密钥'}）" for p in providers) or "没有可用模型配置"
        self.llm_status.setText(f"当前状态：{self.ctx.ai.status()}\n可用模型：{names}")

    def _build_about_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(version_text(self.ctx))
        layout.addWidget(text)
        self.tabs.addTab(tab, "关于 / 版本信息")

    def _browse_dir(self, edit: QLineEdit) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择文件夹", edit.text() or str(self.ctx.paths.data_dir))
        if directory:
            edit.setText(directory)

    def _migrate(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择新的数据目录（本机固定磁盘上的独立文件夹）", "")
        if not directory:
            return
        if not confirm(self, f"把数据目录迁移到：\n{directory}\n\n迁移会复制数据库、原始文件与配置并校验完整性，完成后需要重启软件生效。是否继续？"):
            return
        try:
            migrate_data_dir(self.ctx.paths, directory, operator=self.ctx.operator, repo=self.ctx.repo)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"迁移失败：{exc}")
            return
        info(self, f"数据已迁移到：\n{directory}\n\n请关闭并重新打开软件，新的数据目录才会生效。\n\n注意：原数据目录中的 backup 备份文件夹未迁移，仍保留在原处；如需在新目录继续使用历史备份，请手动把原 backup 文件夹复制到新数据目录，或继续在原位置查看。")

    def _backup_now(self) -> None:
        try:
            result = self.ctx.backup.backup_now("manual", operator=self.ctx.operator)
        except BackupError as exc:
            warn(self, str(exc))
            return
        info(self, f"备份完成：\n{result['path']}\n文件数 {result['files']}，大小 {result['size_bytes'] / 1024:.0f} KB")

    def _after_change(self) -> None:
        self.changed = True
        self.ctx.refresh_settings()

    def _collect_changes(self) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        for key, widget in self._setting_widgets():
            if isinstance(widget, QCheckBox):
                value: Any = widget.isChecked()
            elif isinstance(widget, QComboBox):
                value = widget.currentData()
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                value = widget.value()
            elif isinstance(widget, QLineEdit):
                value = widget.text().strip()
            else:
                continue
            changes[key] = value
        changes["llm.enabled"] = self.llm_enabled.isChecked()
        return changes

    def _save(self) -> None:
        changes = self._collect_changes()
        currently_enabled = self.ctx.settings.llm_enabled
        turning_on = bool(changes.get("llm.enabled")) and not currently_enabled
        if turning_on:
            answer = QMessageBox.question(
                self,
                "开启大模型辅助——知情确认",
                "开启后，相关文书内容将发送到所配置的模型接口（默认已遮蔽患者姓名、住院号、床号等标识）。\n\n大模型与多模态的输出只作为“AI 提示”进入复核清单，不自动判定合格或不合格。\n\n确认开启吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                changes["llm.enabled"] = False
                self.llm_enabled.setChecked(False)
            else:
                changes["llm.acknowledged_by"] = self.ctx.operator.name if self.ctx.operator.is_set else ""
                changes["llm.acknowledged_at"] = now_iso()
                changes["llm.enabled_by"] = changes["llm.acknowledged_by"]
                changes["llm.enabled_at"] = now_iso()
        elif not changes.get("llm.enabled") and currently_enabled:
            changes["llm.enabled_by"] = ""
            changes["llm.enabled_at"] = ""
        if changes.get("llm.base_url") and not changes.get("llm.text_model") and not self.ctx.settings.get("llm.text_model"):
            changes.setdefault("llm.text_model", self.ctx.settings.get("llm.text_model") or "")
        try:
            self.ctx.settings.update(changes, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"保存设置失败：{exc}")
            return
        key = self.api_key_edit.text().strip()
        if key:
            self._write_key_override(key)
            self.api_key_edit.clear()
        if turning_on and changes.get("llm.enabled"):
            info(self, "大模型辅助已开启。建议点击“保存并测试连接”验证接口连通性；也可随时在“设置 → 大模型辅助设置”中关闭。")
        self.changed = True
        self._refresh_llm_status()
        self.accept()

    def _write_key_override(self, key: str) -> None:
        path = self.ctx.paths.llm_key_file
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = {}
        if path.exists():
            existing = json_loads(path.read_text(encoding="utf-8"), {}) or {}
        if not isinstance(existing, dict):
            existing = {}
        existing["primary"] = key
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")

    def _test_llm(self) -> None:
        changes = self._collect_changes()
        if not changes.get("llm.enabled"):
            warn(self, "请先勾选“启用大模型辅助”并保存，再测试连接。")
            return
        try:
            self.ctx.settings.update(changes, operator=self.ctx.operator)
        except Exception as exc:  # noqa: BLE001
            warn(self, str(exc))
            return
        key = self.api_key_edit.text().strip()
        if key:
            self._write_key_override(key)
            self.api_key_edit.clear()
        self.ctx.settings.load()
        self._refresh_llm_status()
        from PySide6.QtWidgets import QApplication

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = self.ctx.ai.test_connection(operator=self.ctx.operator)
        finally:
            QApplication.restoreOverrideCursor()
        if result.get("ok"):
            info(self, f"连接成功（耗时 {result['elapsed']} 秒）。\n模型：{result['model']}\n返回：{result['text'][:120]}")
        else:
            warn(self, f"连接失败（耗时 {result['elapsed']} 秒）：\n{result.get('error')}")


def open_settings(ctx: Any, parent: QWidget | None = None, *, focus_llm: bool = False) -> bool:
    dialog = SettingsDialog(ctx, parent, focus_llm=focus_llm)
    dialog.exec()
    return dialog.changed


# ---------------------------------------------------------------------- 日志
class LogsDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("操作日志")
        self.resize(1180, 680)
        layout = QVBoxLayout(self)
        filt = QHBoxLayout()
        self.action_combo = QComboBox()
        self.action_combo.addItem("全部操作类型", None)
        for key, label in ACTION_LABELS.items():
            self.action_combo.addItem(label, key)
        self.operator_edit = QLineEdit()
        self.operator_edit.setPlaceholderText("操作人姓名")
        self.date_from = QLineEdit()
        self.date_from.setPlaceholderText("起始日期 YYYY-MM-DD")
        self.date_to = QLineEdit()
        self.date_to.setPlaceholderText("结束日期 YYYY-MM-DD")
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("关键词（对象/说明）")
        btn = QPushButton("查询")
        for w in (self.action_combo, self.operator_edit, self.date_from, self.date_to, self.keyword, btn):
            filt.addWidget(w)
        layout.addLayout(filt)
        self.table = make_table(["时间", "操作人", "Windows 账号", "操作类型", "对象", "结果", "说明"])
        for col, width in ((0, 140), (1, 84), (2, 110), (3, 110), (4, 120), (5, 48), (6, 240)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        tip = QLabel("操作日志记录操作人、Windows 用户名、时间、操作类型、对象、结果与必要说明；不记录密钥和患者姓名等标识（患者只用代号）。界面不提供删除日志功能。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        btn.clicked.connect(self.reload)
        self.keyword.returnPressed.connect(self.reload)
        self.table.itemSelectionChanged.connect(self._show_detail)
        self._rows: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        filters: dict[str, Any] = {"limit": 1000, "action_type": self.action_combo.currentData() or None, "operator_name": self.operator_edit.text().strip() or None, "keyword": self.keyword.text().strip() or None}
        if self.date_from.text().strip():
            filters["since"] = self.date_from.text().strip() + "T00:00:00"
        if self.date_to.text().strip():
            filters["until"] = self.date_to.text().strip() + "T23:59:59"
        try:
            rows = self.ctx.audit.list(**filters)
        except Exception as exc:  # noqa: BLE001
            warn(self, f"查询日志失败：{exc}")
            return
        self._rows = rows
        table_rows = []
        for r in rows:
            detail = r.get("detail_json") or {}
            summary = json.dumps({k: v for k, v in detail.items() if not str(k).startswith("op_")}, ensure_ascii=False) if isinstance(detail, dict) else str(detail)
            table_rows.append(([(r.get("operated_at") or "").replace("T", " "), r.get("operator_name") or "", r.get("windows_user") or "", ACTION_LABELS.get(r.get("action_type"), r.get("action_type")), f"{r.get('object_type') or ''} {r.get('object_id') or ''}".strip(), "成功" if r.get("result") == "ok" else "失败", summary[:160]], r["id"], {5: "#067647" if r.get("result") == "ok" else "#b42318"}, None))
        fill_table(self.table, table_rows)

    def _show_detail(self) -> None:
        row_id = current_data(self.table)
        row = next((r for r in self._rows if r["id"] == row_id), None)
        if row is None:
            return
        detail = json.dumps(row.get("detail_json"), ensure_ascii=False, indent=2)
        self.detail.setPlainText(f"时间：{row.get('operated_at')}\n操作人：{row.get('operator_name')}　Windows 账号：{row.get('windows_user')}\n操作类型：{ACTION_LABELS.get(row.get('action_type'), row.get('action_type'))}　结果：{row.get('result')}\n\n{detail}")


def open_logs(ctx: Any, parent: QWidget | None = None) -> None:
    LogsDialog(ctx, parent).exec()


# ---------------------------------------------------------------------- 模型调用记录
class AiCallDetailDialog(QDialog):
    def __init__(self, ctx: Any, call_id: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"大模型调用详情 #{call_id}")
        self.resize(820, 640)
        layout = QVBoxLayout(self)
        row = ctx.repo.get("ai_call", call_id)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        if row is None:
            text.setPlainText("调用记录不存在")
        else:
            usage = row.get("usage_json") if isinstance(row.get("usage_json"), dict) else None
            if not usage and isinstance(row.get("response_json"), dict):
                usage = row["response_json"].get("usage") or row["response_json"]
            nums = extract_usage_numbers(usage)
            duration = ""
            if row.get("started_at") and row.get("finished_at"):
                try:
                    from datetime import datetime

                    seconds = (datetime.fromisoformat(str(row["finished_at"])) - datetime.fromisoformat(str(row["started_at"]))).total_seconds()
                    duration = f"（耗时 {seconds:.1f} 秒）"
                except ValueError:
                    duration = ""
            lines = [
                f"时间：{row.get('started_at')} → {row.get('finished_at') or '（未结束）'}{duration}",
                f"操作人：{row.get('operator') or '—'}　文书：{row.get('document_id') or '—'}　关联规则：{row.get('rule_no') or '—'}",
                f"调用类型：{row.get('call_type')}　模型：{row.get('model') or '—'}　是否遮蔽：{'是' if row.get('masked') else '否'}",
                f"Token 用量：输入 {nums['prompt_tokens']} ｜ 输出 {nums['completion_tokens']} ｜ 合计 {nums['total_tokens']}",
                f"结果状态：{row.get('status')}　错误：{row.get('error_message') or '—'}",
            ]
            transcript = ctx.ai.transcript(call_id)
            if transcript:
                lines.append("\n---- 请求（已遮蔽，不含密钥）----")
                lines.append(str(transcript.get("prompt") or ""))
                lines.append("\n---- 响应 ----")
                lines.append(str(transcript.get("answer") or ""))
                if transcript.get("usage"):
                    lines.append("\n---- 用量明细 ----")
                    lines.append(json.dumps(transcript.get("usage"), ensure_ascii=False))
            text.setPlainText("\n".join(lines))
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


def show_ai_call_detail(ctx: Any, call_id: int, parent: QWidget | None = None) -> None:
    AiCallDetailDialog(ctx, call_id, parent).exec()


class AiCallsDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("大模型调用日志")
        self.resize(1380, 660)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.status_label = QLabel(f"当前状态：{ctx.ai.status()}")
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.reload)
        top.addWidget(self.status_label, 1)
        top.addWidget(btn_refresh)
        layout.addLayout(top)
        self.table = make_table(["时间", "调用类型", "操作人", "患者代号", "文书", "关联规则", "模型", "遮蔽", "状态", "Prompt", "Completion", "Total", "耗时", "错误信息"])
        for col, width in ((0, 135), (1, 84), (2, 66), (3, 96), (4, 110), (5, 74), (6, 130), (7, 40), (8, 56), (9, 60), (10, 76), (11, 60), (12, 62), (13, 150)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        self._rows: dict[int, dict[str, Any]] = {}
        btn_detail = QPushButton("查看请求与响应")
        btn_detail.clicked.connect(self._show_detail)
        layout.addWidget(btn_detail)
        tip = QLabel("每次调用记录时间、操作人、患者代号、文书、调用类型、关联规则、模型、是否遮蔽、token 用量、耗时、结果状态和错误信息；请求与响应正文保存在本机数据目录 ai/calls/。API Key 不写入日志、不进入调用记录。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.table.itemDoubleClicked.connect(lambda _i: self._show_detail())
        self.reload()

    def reload(self) -> None:
        rows = self.ctx.ai.calls(limit=500)
        self._rows = {r["id"]: r for r in rows}
        table_rows = []
        for r in rows:
            status_label = {"ok": "成功", "failed": "失败", "running": "进行中"}.get(r.get("status"), r.get("status"))
            duration = f"{r['duration_ms'] / 1000:.1f}s" if r.get("duration_ms") is not None else "—"
            table_rows.append(([(r.get("started_at") or "").replace("T", " "), r.get("type_label") or r.get("call_type"), r.get("operator") or "", r.get("case_code") or "", r.get("document_title") or "", r.get("rule_no") or "", r.get("model") or "", r.get("masked_label"), status_label, str(r.get("prompt_tokens") or 0), str(r.get("completion_tokens") or 0), str(r.get("total_tokens") or 0), duration, r.get("error_message") or ""], r["id"], {8: "#067647" if r.get("status") == "ok" else ("#b42318" if r.get("status") == "failed" else "#b54708")}, None))
        fill_table(self.table, table_rows)
        prompt_total = sum(int(r.get("prompt_tokens") or 0) for r in rows)
        completion_total = sum(int(r.get("completion_tokens") or 0) for r in rows)
        total_tokens = sum(int(r.get("total_tokens") or 0) for r in rows)
        self.status_label.setText(f"当前状态：{self.ctx.ai.status()}　共 {len(rows)} 条调用记录　｜　累计 token：合计 {total_tokens}（输入 {prompt_total} / 输出 {completion_total}）")

    def _show_detail(self) -> None:
        call_id = current_data(self.table)
        if call_id is not None:
            show_ai_call_detail(self.ctx, int(call_id), self)


def open_ai_calls(ctx: Any, parent: QWidget | None = None) -> None:
    AiCallsDialog(ctx, parent).exec()


# ---------------------------------------------------------------------- 备份与恢复
class BackupDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None, *, on_changed: Callable[[], None] | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.on_changed = on_changed
        self.setWindowTitle("备份与恢复")
        self.resize(1000, 560)
        layout = QVBoxLayout(self)
        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)
        self.table = make_table(["类型", "开始时间", "完成时间", "状态", "文件数", "大小", "备份路径"])
        for col, width in ((0, 50), (1, 140), (2, 140), (3, 56), (4, 50), (5, 70), (6, 320)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_backup = QPushButton("立即备份")
        self.btn_verify = QPushButton("校验选中备份")
        self.btn_restore = QPushButton("从选中备份恢复…")
        self.btn_prune = QPushButton("按保留份数清理")
        self.btn_refresh = QPushButton("刷新")
        for btn in (self.btn_backup, self.btn_verify, self.btn_restore, self.btn_prune, self.btn_refresh):
            btns.addWidget(btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("恢复会回到所选备份的时间点：恢复前自动备份当前数据；原始文件、模板/规则/词典配置与数据库一并恢复；模型接口密钥不在备份中，不受影响。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #7a2e0e; font-size: 11px;")
        layout.addWidget(tip)
        self.btn_backup.clicked.connect(self._backup_now)
        self.btn_verify.clicked.connect(self._verify)
        self.btn_restore.clicked.connect(self._restore)
        self.btn_prune.clicked.connect(self._prune)
        self.btn_refresh.clicked.connect(self.reload)
        self._rows: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        self._rows = self.ctx.backup.list_backups()
        self.info_label.setText(f"备份位置：{self.ctx.backup.backup_root()}　保留份数：{self.ctx.backup.keep()}　自动备份：{BACKUP_MODES.get(str(self.ctx.settings.get('backup.mode', 'daily')), '')}")
        table_rows = []
        for r in self._rows:
            status_label = {"ok": "成功", "failed": "失败", "running": "进行中"}.get(r.get("status"), r.get("status"))
            exist = "" if r.get("exists") else "（目录已清理）"
            table_rows.append(([r.get("type_label"), (r.get("started_at") or "").replace("T", " "), (r.get("finished_at") or "").replace("T", " "), status_label, r.get("file_count") or 0, r.get("size_label") or "", str(r.get("backup_path")) + exist], r["id"], {3: "#067647" if r.get("status") == "ok" else "#b42318"}, None))
        fill_table(self.table, table_rows)

    def _selected(self) -> dict[str, Any] | None:
        row_id = current_data(self.table)
        return next((r for r in self._rows if r["id"] == row_id), None) if row_id is not None else None

    def _backup_now(self) -> None:
        try:
            result = self.ctx.backup.backup_now("manual", operator=self.ctx.operator)
        except BackupError as exc:
            warn(self, str(exc))
            return
        info(self, f"备份完成：\n{result['path']}\n文件数 {result['files']}，大小 {result['size_bytes'] / 1024:.0f} KB")
        self.reload()

    def _verify(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一条备份记录。")
            return
        ok, errors = self.ctx.backup.verify(row["backup_path"])
        if ok:
            info(self, "备份校验通过：清单完整，逐文件 SHA-256 一致，数据库完整性检查通过。")
        else:
            warn(self, "备份校验未通过：\n" + "\n".join(errors[:10]))

    def _restore(self) -> None:
        row = self._selected()
        if row is None:
            info(self, "请先选中一条备份记录。")
            return
        if not Path(row["backup_path"]).exists():
            warn(self, "该备份目录已不存在，无法恢复。")
            return
        if not confirm(self, f"从以下备份恢复数据？\n{row['backup_path']}\n\n恢复前会自动备份当前数据；恢复后当前数据将回到该备份时间点。是否继续？", "恢复确认"):
            return
        try:
            result = self.ctx.backup.restore(row["backup_path"], operator=self.ctx.operator)
        except BackupError as exc:
            warn(self, str(exc))
            return
        info(self, f"恢复完成：来自 {Path(result['from']).name}（{result['files']} 个文件）。\n恢复前自动备份：{result.get('auto_backup') or '无'}\n界面已刷新；如个别页面图未刷新，请重新打开对应文书。")
        self.reload()
        if self.on_changed:
            self.on_changed()

    def _prune(self) -> None:
        removed = self.ctx.backup.prune()
        info(self, f"按保留份数清理完成，删除旧备份集 {len(removed)} 个。" + (f"\n{', '.join(removed)}" if removed else ""))
        self.reload()


def open_backup(ctx: Any, parent: QWidget | None = None, *, on_changed: Callable[[], None] | None = None) -> None:
    BackupDialog(ctx, parent, on_changed=on_changed).exec()


# ---------------------------------------------------------------------- 回收站与清理
class RecycleDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None, *, on_changed: Callable[[], None] | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.on_changed = on_changed
        self.setWindowTitle("回收站与数据清理")
        self.resize(900, 520)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        cases_tab = QWidget()
        cl = QVBoxLayout(cases_tab)
        self.cases_table = make_table(["患者代号", "姓名", "住院号", "文书数", "作废时间"])
        for col, width in ((0, 130), (1, 100), (2, 110), (3, 60), (4, 150)):
            self.cases_table.setColumnWidth(col, width)
        cl.addWidget(self.cases_table, 1)
        cb = QHBoxLayout()
        self.btn_case_restore = QPushButton("恢复选中患者组")
        self.btn_case_purge = QPushButton("物理删除选中患者组…")
        cb.addWidget(self.btn_case_restore)
        cb.addWidget(self.btn_case_purge)
        cb.addStretch(1)
        cl.addLayout(cb)
        self.tabs.addTab(cases_tab, "作废的患者组")
        docs_tab = QWidget()
        dl = QVBoxLayout(docs_tab)
        self.docs_table = make_table(["文书", "患者代号", "文书类型", "状态", "作废时间"])
        for col, width in ((0, 220), (1, 130), (2, 80), (3, 90), (4, 140)):
            self.docs_table.setColumnWidth(col, width)
        dl.addWidget(self.docs_table, 1)
        db = QHBoxLayout()
        self.btn_doc_restore = QPushButton("恢复选中文书")
        self.btn_doc_purge = QPushButton("物理删除选中文书…")
        db.addWidget(self.btn_doc_restore)
        db.addWidget(self.btn_doc_purge)
        db.addStretch(1)
        dl.addLayout(db)
        self.tabs.addTab(docs_tab, "作废的文书")
        clean_box = QHBoxLayout()
        self.btn_clean = QPushButton("清理“已处理且超过 N 个月”的文书…")
        self.btn_clean_void = QPushButton("清空回收站（物理删除）…")
        clean_box.addWidget(self.btn_clean)
        clean_box.addWidget(self.btn_clean_void)
        clean_box.addStretch(1)
        layout.addLayout(clean_box)
        tip = QLabel("删除默认采用作废/软删除，原始文件与记录保留，可在此恢复；物理清理需二次确认并记入操作日志。数据默认永久保留，自动清理默认关闭。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.btn_case_restore.clicked.connect(self._restore_case)
        self.btn_case_purge.clicked.connect(self._purge_case)
        self.btn_doc_restore.clicked.connect(self._restore_doc)
        self.btn_doc_purge.clicked.connect(self._purge_doc)
        self.btn_clean.clicked.connect(self._clean_handled)
        self.btn_clean_void.clicked.connect(self._purge_recycle)
        self.reload()

    def reload(self) -> None:
        cases = self.ctx.retention.recycle_cases()
        self._cases = {c["id"]: c for c in cases}
        fill_table(self.cases_table, [([c["case_code"], c.get("patient_name") or "", c.get("inpatient_no") or "", c.get("documents") or 0, (c.get("updated_at") or "").replace("T", " ")], c["id"], None, None) for c in cases])
        docs = self.ctx.retention.void_documents()
        self._docs = {d["id"]: d for d in docs}
        fill_table(self.docs_table, [([d["title"], d.get("case_code") or "", d.get("doc_type_code") or "", d.get("status_label") or d.get("status"), (d.get("updated_at") or "").replace("T", " ")], d["id"], None, None) for d in docs])

    def _after(self) -> None:
        self.reload()
        if self.on_changed:
            self.on_changed()

    def _restore_case(self) -> None:
        case_id = current_data(self.cases_table)
        if case_id is None:
            info(self, "请先选中一个患者组。")
            return
        self.ctx.cases.set_void(int(case_id), False, operator=self.ctx.operator)
        self._after()

    def _purge_case(self) -> None:
        case_id = current_data(self.cases_table)
        if case_id is None:
            info(self, "请先选中一个患者组。")
            return
        if not confirm(self, "物理删除该患者组及其全部文书、工作副本和原始文件？此操作不可恢复，备份中也无法取回未备份的内容。", "物理删除确认"):
            return
        self.ctx.cases.purge(int(case_id), paths=self.ctx.paths, operator=self.ctx.operator)
        self._after()

    def _restore_doc(self) -> None:
        doc_id = current_data(self.docs_table)
        if doc_id is None:
            info(self, "请先选中一份文书。")
            return
        self.ctx.retention.restore_document(int(doc_id), operator=self.ctx.operator)
        self._after()

    def _purge_doc(self) -> None:
        doc_id = current_data(self.docs_table)
        if doc_id is None:
            info(self, "请先选中一份文书。")
            return
        if not confirm(self, "物理删除该文书及其校对结果、工作副本和原始文件？此操作不可恢复。", "物理删除确认"):
            return
        self.ctx.retention.purge_document(int(doc_id), operator=self.ctx.operator)
        self._after()

    def _clean_handled(self) -> None:
        months, ok = _ask_int(self, "清理已处理文书", "清理“已处理且超过 N 个月”的文书（大文档只含本次已处理文书，回收站一并清理）：", default=int(self.ctx.settings.get("retention.months", 24) or 24), minimum=1, maximum=120)
        if not ok:
            return
        preview = self.ctx.retention.clean_handled(months, operator=self.ctx.operator, dry_run=True)
        total = len(preview["handled_documents"]) + len(preview["void_documents"]) + len(preview["void_cases"])
        if total == 0:
            info(self, "没有符合条件的文书或作废患者组。")
            return
        if not confirm(self, f"将物理删除：已处理超期文书 {len(preview['handled_documents'])} 份、作废文书 {len(preview['void_documents'])} 份、作废患者组 {len(preview['void_cases'])} 个（截止时间 {preview['cutoff'][:10]}）。\n此操作不可恢复，是否继续？", "数据清理确认"):
            return
        self.ctx.retention.clean_handled(months, operator=self.ctx.operator)
        info(self, "数据清理完成，已记入操作日志。")
        self._after()

    def _purge_recycle(self) -> None:
        cases = len(self.ctx.retention.recycle_cases())
        docs = len(self.ctx.retention.void_documents())
        if cases + docs == 0:
            info(self, "回收站是空的。")
            return
        if not confirm(self, f"物理清空回收站：作废患者组 {cases} 个、作废文书 {docs} 份？此操作不可恢复。", "清空回收站确认"):
            return
        stats = self.ctx.retention.purge_recycle(operator=self.ctx.operator)
        info(self, f"回收站已清空：患者组 {stats['cases']} 个、文书 {stats['documents']} 份。已记入操作日志。")
        self._after()


def _ask_int(parent: QWidget | None, title: str, label: str, *, default: int, minimum: int, maximum: int) -> tuple[int, bool]:
    from PySide6.QtWidgets import QInputDialog

    return QInputDialog.getInt(parent, title, label, default, minimum, maximum)


def open_recycle(ctx: Any, parent: QWidget | None = None, *, on_changed: Callable[[], None] | None = None) -> None:
    RecycleDialog(ctx, parent, on_changed=on_changed).exec()


# ---------------------------------------------------------------------- 任务队列
class TaskQueueDialog(QDialog):
    """识别/校对任务队列与进度（FR-09）：查看排队与执行情况，取消尚未开始的任务。"""

    def __init__(self, ctx: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("任务队列")
        self.resize(980, 520)
        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        layout.addWidget(self.summary)
        self.table = make_table(["任务ID", "任务类型", "状态", "进度", "当前/失败信息", "标签", "创建时间", "完成时间"])
        for col, width in ((0, 54), (1, 110), (2, 66), (3, 54), (4, 230), (5, 150), (6, 130), (7, 130)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        btns = QHBoxLayout()
        self.btn_cancel = QPushButton("取消选中的未开始任务")
        self.btn_refresh = QPushButton("刷新")
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_refresh)
        btns.addStretch(1)
        layout.addLayout(btns)
        tip = QLabel("任务按提交顺序由后台线程执行（识别并发数可在设置中调整）。只能取消尚未开始的任务；执行中的任务会在页与页之间响应取消请求。程序异常退出后重新打开会继续未完成任务。任务状态写入数据库可追踪。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475467; font-size: 11px;")
        layout.addWidget(tip)
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_refresh.clicked.connect(self.reload)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.reload)
        self._timer.start()
        self.reload()

    def closeEvent(self, event: Any) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def reload(self) -> None:
        from chartproof.services.tasks import STATUS_LABELS

        rows = self.ctx.queue.list(limit=200)
        type_labels = {"proofread_case": "整组校对", "proofread_document": "单份文书校对", "backup": "备份"}
        type_colors = {"queued": "#b54708", "running": "#175cd3", "done": "#067647", "failed": "#b42318", "cancelled": "#667085"}
        table_rows = []
        for row in rows:
            progress = f"{int(float(row.get('progress') or 0) * 100)}%"
            message = row.get("error_message") or row.get("message") or ""
            table_rows.append(([row["id"], type_labels.get(row.get("task_type"), row.get("task_type")), STATUS_LABELS.get(row.get("status"), row.get("status")), progress, message, row.get("label") or "", (row.get("created_at") or "").replace("T", " "), (row.get("finished_at") or "").replace("T", " ")], row["id"], {2: type_colors.get(row.get("status"), "#1f2937")}, None))
        fill_table(self.table, table_rows)
        active = sum(1 for r in rows if r.get("status") in ("queued", "running"))
        failed = sum(1 for r in rows if r.get("status") == "failed")
        self.summary.setText(f"共 {len(rows)} 条任务记录：进行中/排队 {active} 条，失败 {failed} 条。")

    def _cancel(self) -> None:
        task_id = current_data(self.table)
        if task_id is None:
            info(self, "请先选中一条任务。")
            return
        try:
            self.ctx.queue.cancel(int(task_id))
        except Exception as exc:  # noqa: BLE001
            warn(self, f"无法取消：{exc}")
            return
        self.reload()


def open_tasks(ctx: Any, parent: QWidget | None = None) -> None:
    TaskQueueDialog(ctx, parent).exec()


__all__ = [
    "AiCallDetailDialog",
    "AiCallsDialog",
    "BackupDialog",
    "DictEditDialog",
    "DocTypeEditDialog",
    "DocTypesDialog",
    "DictionariesDialog",
    "LogsDialog",
    "RecycleDialog",
    "RosterDialog",
    "SettingsDialog",
    "StaffEditDialog",
    "TaskQueueDialog",
    "open_ai_calls",
    "open_backup",
    "open_dictionaries",
    "open_doc_types",
    "open_ledger",
    "open_logs",
    "open_recycle",
    "open_roster",
    "open_settings",
    "open_tasks",
    "open_templates",
    "show_ai_call_detail",
]
