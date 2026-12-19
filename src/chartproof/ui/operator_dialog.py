"""当前操作人选择对话框（V7 FR-50）：启动时从名册选择，名册为空时可临时输入姓名。"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from chartproof.operator import Operator

TEMP_LABEL = "（临时输入姓名，不记入名册）"


class OperatorDialog(QDialog):
    def __init__(self, ctx: Any, parent: QWidget | None = None, *, startup: bool = False):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("选择当前操作人")
        self.setMinimumWidth(420)
        self.result_operator: Operator | None = None
        layout = QVBoxLayout(self)
        hint = QLabel("目标机全科共用 Windows 账号。请选择当前操作人，操作日志、识别校正记录和打印件都会记录该姓名。\n这不是账号登录，不设密码，也不做权限控制。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self.combo = QComboBox()
        self.temp_edit = QLineEdit()
        self.temp_edit.setPlaceholderText("输入临时姓名（要求补充到人员名册）")
        form.addRow("操作人", self.combo)
        form.addRow("临时姓名", self.temp_edit)
        layout.addLayout(form)
        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._load()
        self.combo.currentIndexChanged.connect(self._sync_enabled)
        self._sync_enabled()

    def _load(self) -> None:
        self.combo.clear()
        roster = self.ctx.staff.list(enabled_only=True)
        last_id = self.ctx.session.current.staff_id if self.ctx.session.current.is_set else None
        for row in roster:
            label = f"{row['name']}" + (f"（{row['role']}，工号 {row['staff_no']}）" if row.get("staff_no") else f"（{row['role']}）")
            self.combo.addItem(label, row["id"])
        self.combo.addItem(TEMP_LABEL, None)
        if roster:
            index = self.combo.findData(last_id) if last_id is not None else 0
            self.combo.setCurrentIndex(index if index >= 0 else 0)
            self.hint_label.setText("已从人员名册选择；如需新增人员请到“管理 → 人员名册”。")
        else:
            self.combo.setCurrentIndex(self.combo.count() - 1)
            self.hint_label.setText("人员名册为空：请临时输入姓名，之后在“管理 → 人员名册”中补充。")

    def _sync_enabled(self) -> None:
        is_temp = self.combo.currentData() is None
        self.temp_edit.setEnabled(is_temp)
        if is_temp:
            self.temp_edit.setFocus()

    def _accept(self) -> None:
        staff_id = self.combo.currentData()
        try:
            if staff_id is not None:
                operator = self.ctx.session.select(int(staff_id), remember=True)
            else:
                name = self.temp_edit.text().strip()
                if not name:
                    QMessageBox.warning(self, "请选择操作人", "请从名册中选择，或在“临时姓名”中输入姓名。")
                    return
                operator = self.ctx.session.select(None, temporary_name=name, remember=False)
                if not self.ctx.session.roster_empty:
                    QMessageBox.information(self, "临时操作人", f"已使用临时姓名“{name}”。如需长期使用，请到“管理 → 人员名册”中补充该人员。")
        except (ValueError, KeyError) as exc:
            QMessageBox.warning(self, "无法确定操作人", str(exc))
            return
        self.ctx.set_operator(operator)
        self.result_operator = operator
        self.accept()


def choose_operator(ctx: Any, parent: QWidget | None = None, *, startup: bool = False) -> Operator | None:
    dialog = OperatorDialog(ctx, parent, startup=startup)
    dialog.exec()
    return dialog.result_operator


__all__ = ["OperatorDialog", "choose_operator"]
