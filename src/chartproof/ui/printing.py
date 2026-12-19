"""打印预览、直接打印与打印文档构建（V7 FR-34、FR-35）。

打印版式复用 services/exports.py 生成的 HTML；这里只负责用 Qt 显示预览和调用系统打印对话框。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QMarginsF
from PySide6.QtGui import QFont, QPageLayout, QPageSize, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrintPreviewDialog
from PySide6.QtWidgets import QDialog, QWidget

FONT_FAMILY = "Microsoft YaHei"


def make_document(html: str, parent: QWidget | None = None) -> QTextDocument:
    doc = QTextDocument(parent)
    font = QFont(FONT_FAMILY, 9)
    doc.setDefaultFont(font)
    doc.setDocumentMargin(0)
    doc.setHtml(html)
    return doc


def _make_printer(*, landscape: bool = False, pdf_path: str | None = None) -> QPrinter:
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    if pdf_path:
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(pdf_path)
    printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    printer.setPageOrientation(QPageLayout.Orientation.Landscape if landscape else QPageLayout.Orientation.Portrait)
    printer.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
    return printer


def print_preview(parent: QWidget | None, html: str, *, landscape: bool = False, title: str = "打印预览") -> None:
    """打开 Qt 打印预览窗口（可调整纸张、方向，预览里可直接打印）。"""
    printer = _make_printer(landscape=landscape)
    dialog = QPrintPreviewDialog(printer, parent)
    dialog.setWindowTitle(title)
    dialog.resize(1050, 760)
    keep: list[QTextDocument] = []

    def on_paint(pr: QPrinter) -> None:
        doc = make_document(html)
        keep.append(doc)
        doc.print_(pr)

    dialog.paintRequested.connect(on_paint)
    try:
        dialog.exec()
    finally:
        keep.clear()


def print_direct(parent: QWidget | None, html: str, *, landscape: bool = False) -> bool:
    """弹出系统打印对话框并直接打印；用户取消返回 False。"""
    printer = _make_printer(landscape=landscape)
    dialog = QPrintDialog(printer, parent)
    dialog.setWindowTitle("打印")
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    doc = make_document(html)
    doc.print_(printer)
    return True


def print_lists(
    parent: QWidget | None,
    html: str,
    *,
    landscape: bool = False,
    mode: str = "preview",
    on_direct_printed: Callable[[], None] | None = None,
) -> bool:
    """mode='preview' 打开打印预览；mode='direct' 直接调用系统打印对话框。"""
    if mode == "direct":
        ok = print_direct(parent, html, landscape=landscape)
        if ok and on_direct_printed:
            on_direct_printed()
        return ok
    print_preview(parent, html, landscape=landscape)
    return True


__all__ = ["make_document", "print_direct", "print_lists", "print_preview"]
