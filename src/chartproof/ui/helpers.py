"""界面通用小工具：表格构建、确认框、状态标签颜色等。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMessageBox, QTableWidget, QTableWidgetItem, QWidget

CONCLUSION_COLORS = {
    "不合格": "#b42318",
    "待人工复核": "#b54708",
    "无法校对": "#475467",
    "未发现已配置规则问题": "#067647",
}
SEVERITY_COLORS = {"严重": "#b42318", "警告": "#b54708", "提示": "#175cd3"}
STATUS_COLORS = {"pending": "#b54708", "done": "#067647", "ignored": "#667085", "ok": "#067647", "issue_found": "#b42318", "na": "#667085", "unchecked": "#667085"}
RULE_STATUS_LABELS = {"hit": "命中", "miss": "未命中", "skipped": "跳过", "needs_review": "待复核", "hint": "提示", "manual_only": "仅人工检查", "error": "执行失败"}
PRIMARY_BUTTON_STYLE = (
    "QPushButton { background: #0f766e; color: white; border: none; border-radius: 4px; padding: 5px 12px; font-weight: 600; }"
    "QPushButton:hover { background: #115e59; }"
    "QPushButton:disabled { background: #98a2b3; color: #f2f4f7; }"
)


def primary_button(button: Any) -> Any:
    """主操作按钮统一样式（青绿色实心），帮助用户一眼找到下一步。"""
    button.setStyleSheet(PRIMARY_BUTTON_STYLE)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def make_table(headers: list[str], *, multi: bool = False, parent: QWidget | None = None) -> QTableWidget:
    table = QTableWidget(0, len(headers), parent)
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi else QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setWordWrap(True)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.setStyleSheet("QTableWidget { gridline-color: #d0d5dd; }")
    return table


def set_cell(table: QTableWidget, row: int, col: int, value: Any, *, color: str | None = None, data: Any = None, tooltip: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem("" if value is None else str(value))
    if color:
        item.setForeground(QColor(color))
    if tooltip:
        item.setToolTip(tooltip)
    if data is not None:
        item.setData(Qt.ItemDataRole.UserRole, data)
    table.setItem(row, col, item)
    return item


def add_row(table: QTableWidget, values: list[Any], *, data: Any = None, colors: dict[int, str] | None = None, tooltips: dict[int, str] | None = None) -> int:
    row = table.rowCount()
    table.insertRow(row)
    for col, value in enumerate(values):
        set_cell(table, row, col, value, color=(colors or {}).get(col), data=data if col == 0 else None, tooltip=(tooltips or {}).get(col))
    return row


def current_data(table: QTableWidget) -> Any:
    row = table.currentRow()
    if row < 0:
        return None
    item = table.item(row, 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def selected_data(table: QTableWidget) -> list[Any]:
    ids: list[Any] = []
    for index in table.selectionModel().selectedRows() if table.selectionModel() else []:
        item = table.item(index.row(), 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            ids.append(item.data(Qt.ItemDataRole.UserRole))
    if not ids:
        cur = current_data(table)
        if cur is not None:
            ids.append(cur)
    return ids


def fill_table(table: QTableWidget, rows: list[tuple[list[Any], Any, dict[int, str] | None, dict[int, str] | None]]) -> None:
    """rows: (values, data, colors, tooltips)。用 setUpdatesEnabled 避免重绘闪烁。"""
    table.setUpdatesEnabled(False)
    try:
        table.setRowCount(0)
        for values, data, colors, tooltips in rows:
            add_row(table, values, data=data, colors=colors, tooltips=tooltips)
    finally:
        table.setUpdatesEnabled(True)


def info(parent: QWidget | None, text: str, title: str = "提示") -> None:
    QMessageBox.information(parent, title, text)


def warn(parent: QWidget | None, text: str, title: str = "提示") -> None:
    QMessageBox.warning(parent, title, text)


def confirm(parent: QWidget | None, text: str, title: str = "请确认") -> bool:
    return QMessageBox.question(parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


def yes_no(parent: QWidget | None, text: str, title: str = "请确认") -> bool:
    return QMessageBox.question(parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes) == QMessageBox.StandardButton.Yes


__all__ = [
    "CONCLUSION_COLORS",
    "RULE_STATUS_LABELS",
    "SEVERITY_COLORS",
    "STATUS_COLORS",
    "add_row",
    "confirm",
    "primary_button",
    "current_data",
    "fill_table",
    "info",
    "make_table",
    "selected_data",
    "set_cell",
    "warn",
    "yes_no",
]
