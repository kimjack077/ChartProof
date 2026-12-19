"""原页预览控件（V7 FR-12、FR-31）：缩放、拖动、旋转、文字块叠加、低置信标色、点击定位、框选区域。"""

from __future__ import annotations

from typing import Any

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsRectItem, QGraphicsScene, QGraphicsView

LOW_CONFIDENCE = 0.85
COLOR_NORMAL = QColor(37, 99, 235)
COLOR_LOW = QColor(217, 119, 6)
COLOR_AI = QColor(142, 68, 173)
COLOR_MANUAL = QColor(22, 163, 74)
COLOR_SELECTED = QColor(22, 163, 74)
COLOR_HIGHLIGHT = QColor(255, 214, 0, 110)


def bgr_to_pixmap(image: Any) -> QPixmap:
    """numpy 图像（BGR 或灰度）→ QPixmap。"""
    if image is None:
        return QPixmap()
    arr = np.asarray(image)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    if arr.shape[2] == 4:
        rgb = np.ascontiguousarray(arr[:, :, 2::-1])
    else:
        rgb = np.ascontiguousarray(arr[:, :, ::-1])
    h, w = rgb.shape[:2]
    qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
    return QPixmap.fromImage(qimg)


class ImagePreview(QGraphicsView):
    block_clicked = Signal(int)
    box_selected = Signal(list)

    def __init__(self, parent: Any = None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor("#4b5563"))
        self.setMinimumSize(300, 260)
        self._pix_item = None
        self._image_size = (1, 1)
        self._block_items: dict[int, QGraphicsRectItem] = {}
        self._highlight_items: list[QGraphicsRectItem] = []
        self._auto_fit = True
        self.select_mode = False
        self._select_start: QPointF | None = None
        self._select_rect: QGraphicsRectItem | None = None

    # ------------------------------------------------------------------ 图像与叠加
    def clear(self) -> None:
        self._scene.clear()
        self._pix_item = None
        self._block_items.clear()
        self._highlight_items.clear()

    def set_image(self, image: Any, blocks: list[dict[str, Any]] | None = None, *, highlight: list[float] | None = None) -> None:
        self.clear()
        pixmap = bgr_to_pixmap(image)
        if pixmap.isNull():
            self._scene.setSceneRect(0, 0, 10, 10)
            return
        self._pix_item = self._scene.addPixmap(pixmap)
        self._pix_item.setZValue(0)
        w, h = pixmap.width(), pixmap.height()
        self._image_size = (max(w, 1), max(h, 1))
        self._scene.setSceneRect(0, 0, w, h)
        self._draw_blocks(blocks or [])
        if highlight:
            self.set_highlight(highlight)
        self._auto_fit = True
        self.fit()

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        for item in self._block_items.values():
            self._scene.removeItem(item)
        self._block_items.clear()
        self._draw_blocks(blocks)

    def _draw_blocks(self, blocks: list[dict[str, Any]]) -> None:
        w, h = self._image_size
        for block in blocks:
            bbox = block.get("bbox") or []
            if len(bbox) != 4:
                continue
            x1, y1, x2, y2 = (float(v) for v in bbox)
            conf = block.get("confidence")
            source = block.get("source") or "ocr"
            if source == "manual" or block.get("corrected"):
                color = COLOR_MANUAL
            elif source == "ai":
                color = COLOR_AI
            elif conf is not None and float(conf) < LOW_CONFIDENCE:
                color = COLOR_LOW
            elif source == "text_pdf":
                color = COLOR_NORMAL
            else:
                color = COLOR_NORMAL
            pen = QPen(color)
            pen.setWidth(3 if source == "manual" else 2)
            pen.setCosmetic(True)
            rect = QGraphicsRectItem(QRectF(x1 * w, y1 * h, max((x2 - x1) * w, 2.0), max((y2 - y1) * h, 2.0)))
            rect.setPen(pen)
            rect.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 26)))
            rect.setZValue(2)
            rect.setToolTip(f"{block.get('text', '')}\n置信度：{conf if conf is not None else '文本层直接提取'} · 来源：{source}")
            rect.setData(0, block.get("id"))
            self._scene.addItem(rect)
            if block.get("id") is not None:
                self._block_items[int(block["id"])] = rect

    def select_block(self, block_id: int | None) -> None:
        for bid, item in self._block_items.items():
            conf_item = item
            pen = QPen(COLOR_SELECTED if bid == block_id else COLOR_NORMAL)
            pen.setWidth(4 if bid == block_id else 2)
            pen.setCosmetic(True)
            conf_item.setPen(pen)
        if block_id is not None and block_id in self._block_items:
            self.ensureVisible(self._block_items[block_id], 60, 60)

    def set_highlight(self, bbox: list[float] | None, *, text: str = "") -> None:
        for item in self._highlight_items:
            self._scene.removeItem(item)
        self._highlight_items.clear()
        if not bbox or len(bbox) != 4:
            return
        w, h = self._image_size
        x1, y1, x2, y2 = (float(v) for v in bbox)
        rect = QGraphicsRectItem(QRectF(min(x1, x2) * w - 2, min(y1, y2) * h - 2, max((x2 - x1) * w + 4, 6), max((y2 - y1) * h + 4, 6)))
        pen = QPen(QColor("#f59e0b"))
        pen.setWidth(3)
        pen.setCosmetic(True)
        rect.setPen(pen)
        rect.setBrush(QBrush(COLOR_HIGHLIGHT))
        rect.setZValue(3)
        if text:
            rect.setToolTip(text)
        self._scene.addItem(rect)
        self._highlight_items.append(rect)
        self.ensureVisible(rect, 60, 60)

    def clear_highlight(self) -> None:
        self.set_highlight(None)

    # ------------------------------------------------------------------ 缩放与旋转
    def fit(self) -> None:
        if self._pix_item is not None:
            self.fitInView(self._pix_item, Qt.AspectRatioMode.KeepAspectRatio)

    def zoom(self, factor: float) -> None:
        self._auto_fit = False
        self.scale(factor, factor)

    def rotate_view(self, degrees: int = 90) -> None:
        self.rotate(degrees)

    def reset_view(self) -> None:
        self.resetTransform()
        self._auto_fit = True
        self.fit()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._auto_fit:
            self.fit()

    def wheelEvent(self, event: Any) -> None:
        delta = event.angleDelta().y()
        if delta:
            self.zoom(1.15 if delta > 0 else 1 / 1.15)
            event.accept()
        else:
            super().wheelEvent(event)

    # ------------------------------------------------------------------ 鼠标交互
    def _scene_to_norm(self, pos: QPointF) -> list[float]:
        w, h = self._image_size
        return [min(1.0, max(0.0, pos.x() / w)), min(1.0, max(0.0, pos.y() / h))]

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.select_mode:
            self._select_start = self.mapToScene(event.position().toPoint())
            self._select_rect = QGraphicsRectItem()
            pen = QPen(QColor("#16a34a"))
            pen.setWidth(3)
            pen.setCosmetic(True)
            self._select_rect.setPen(pen)
            self._select_rect.setBrush(QBrush(QColor(22, 163, 74, 40)))
            self._select_rect.setZValue(5)
            self._scene.addItem(self._select_rect)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and not self.select_mode:
            pos = self.mapToScene(event.position().toPoint())
            for item in self._scene.items(pos):
                if isinstance(item, QGraphicsRectItem) and item.data(0) is not None:
                    self.block_clicked.emit(int(item.data(0)))
                    break
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self.select_mode and self._select_start is not None and self._select_rect is not None:
            cur = self.mapToScene(event.position().toPoint())
            self._select_rect.setRect(QRectF(self._select_start, cur).normalized())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        if self.select_mode and self._select_start is not None and self._select_rect is not None:
            cur = self.mapToScene(event.position().toPoint())
            rect = QRectF(self._select_start, cur).normalized()
            self._scene.removeItem(self._select_rect)
            self._select_rect = None
            self._select_start = None
            (x1, y1), (x2, y2) = self._scene_to_norm(rect.topLeft()), self._scene_to_norm(rect.bottomRight())
            if x2 - x1 > 0.005 and y2 - y1 > 0.003:
                self.box_selected.emit([round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)])
            event.accept()
            return
        super().mouseReleaseEvent(event)


__all__ = ["COLOR_AI", "COLOR_LOW", "COLOR_MANUAL", "COLOR_NORMAL", "ImagePreview", "bgr_to_pixmap"]
