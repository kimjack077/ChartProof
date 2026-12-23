"""识别（V7 FR-06～FR-08）：文本层有效的页面直接提取文字和位置；其余页面和照片在本机离线识别。

- PDF：逐页判定文本层是否有效；有效页直接提取、不调用 OCR；无效页转图片识别。
  默认不再对文字层有效页额外跑 OCR 抽样（可在设置 ocr.verify_text_layer 显式开启首页抽样核对）。
- 照片：按 EXIF 校正方向、裁边、（可选）去歪斜、增强后识别；一图两页时拆成两页。
- 原始文件不动；工作副本（页面图）存入 working/<document_id>/pages/，并记录变换参数。
- 识别模型在应用生命周期内只加载一次；运行时不联网。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chartproof.core import pdf
from chartproof.core.ocr import OcrBackend, create_backend
from chartproof.core.templates.extract import Line, adapt
from chartproof.util import now_iso

TEXT_PDF = "text_pdf"
OCR = "ocr"
VERIFY_MIN_SIMILARITY = 0.5  # 临时值：首页抽样核对低于此相似度时认为文本层不可信


@dataclass
class PageOutput:
    """一页的识别结果。"""

    page_index: int
    pipeline: str  # text_pdf / ocr
    text_layer_status: str  # ok / none / garbled / low / na（照片）
    reason: str = ""
    lines: list[Line] = field(default_factory=list)
    image_path: Path | None = None
    width: int = 0
    height: int = 0
    mean_confidence: float | None = None
    elapsed: float = 0.0
    transform: dict[str, Any] = field(default_factory=dict)
    sheet_index: str | None = None  # 一图两页拆分后：left / right
    source_page: int | None = None  # 原始页序号
    flags: list[str] = field(default_factory=list)

    @property
    def is_text_pdf(self) -> bool:
        return self.pipeline == TEXT_PDF

    def to_row(self) -> dict[str, Any]:
        from chartproof.core.quality import mean_confidence

        return {
            "page_index": self.page_index,
            "image_path": str(self.image_path) if self.image_path else None,
            "original_page_no": self.source_page,
            "sheet_index": self.sheet_index,
            "rotation": int(self.transform.get("rotation", 0)),
            "width": self.width,
            "height": self.height,
            "is_text_pdf": int(self.is_text_pdf),
            "text_layer_status": self.text_layer_status,
            "pipeline": self.pipeline,
            "transform_json": self.transform,
            "ocr_status": "done",
            "mean_confidence": self.mean_confidence if self.mean_confidence is not None else mean_confidence(self.lines),
            "quality_flags_json": list(self.flags),
        }


class Recognizer:
    def __init__(self, settings: Any, *, backend: OcrBackend | None = None, verify_text_layer: bool | None = None):
        self.settings = settings
        # None：跟随设置 ocr.verify_text_layer（默认关闭，文字层有效的 PDF 全程不调用 OCR）
        self._verify_text_layer_override = verify_text_layer
        self._backend = backend
        self._lock = threading.Lock()
        self.last_elapsed = 0.0

    @property
    def verify_text_layer(self) -> bool:
        if self._verify_text_layer_override is not None:
            return bool(self._verify_text_layer_override)
        if self.settings is None:
            return False
        return bool(self.settings.get("ocr.verify_text_layer", False))

    # ------------------------------------------------------------------ 识别后端
    @property
    def backend(self) -> OcrBackend:
        if self._backend is None:
            ocr = self.settings.get("ocr") or {}
            paths = ocr.get("model_paths") or {}
            self._backend = create_backend(
                ocr.get("backend") or "rapidocr",
                det_model_path=paths.get("det") or None,
                rec_model_path=paths.get("rec") or None,
                cls_model_path=paths.get("cls") or None,
            )
        return self._backend

    def recognize(self, image: Any, *, page_index: int = 1, enhance: bool | None = None) -> list[Line]:
        """对一张页面图做本地识别，返回按阅读顺序排列的文字行。"""
        import numpy as np

        from chartproof.core.imaging.preprocess import enhance_for_ocr

        do_enhance = self.settings.get("ocr.enhance", True) if enhance is None else enhance
        work = enhance_for_ocr(image) if do_enhance else image
        with self._lock:  # 识别引擎实例不做线程安全保证，串行使用
            started = time.perf_counter()
            try:
                raw = self.backend.recognize(np.ascontiguousarray(work))
            finally:
                self.last_elapsed = time.perf_counter() - started
        return adapt({page_index: raw})[page_index]

    # ------------------------------------------------------------------ PDF
    def pdf_pages(
        self,
        pdf_path: str | Path,
        out_dir: str | Path,
        *,
        progress: Callable[[int, int, str], None] | None = None,
        check_cancel: Callable[[], None] | None = None,
    ) -> list[PageOutput]:
        info = pdf.inspect_pdf(pdf_path)
        if not info.ok:
            raise ValueError(info.error or "PDF 无法打开")
        texts = pdf.extract_text(pdf_path, info)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        forced_reason = ""
        if self.verify_text_layer and any(p.status == "ok" for p in info.pages):
            first = next(p.index for p in info.pages if p.status == "ok")
            image = pdf.render_page(pdf_path, first, dpi=int(self.settings.get("ocr.dpi_ocr", 200)))
            sample = adapt({first: texts[first - 1]})[first]
            with self._lock:  # 与 recognize 共用同一把锁，避免多线程同时使用 OCR 后端
                similarity = pdf.verify_text_layer(image, sample, self.backend, sample=5)
            if similarity is not None and similarity < VERIFY_MIN_SIMILARITY:
                forced_reason = f"文本层与页面显示不符（首页抽样相似度 {similarity:.2f}），整份转图片识别"
        outputs: list[PageOutput] = []
        for page in info.pages:
            if check_cancel:
                check_cancel()
            started = time.perf_counter()
            idx = page.index
            direct = page.status == "ok" and not forced_reason
            dpi = int(self.settings.get("ocr.dpi_text_page" if direct else "ocr.dpi_ocr", 150 if direct else 200))
            image = pdf.render_page(pdf_path, idx, dpi=dpi)
            image_path = self._save(image, out_dir / f"p{idx:03d}.jpg")
            flags: list[str] = []
            if direct:
                lines = adapt({idx: texts[idx - 1]})[idx]
                pipeline, status, reason = TEXT_PDF, "ok", ""
            else:
                lines = self.recognize(image, page_index=idx)
                pipeline, status = OCR, page.status
                reason = forced_reason or page.reason
                flags.append("text_layer_garbled" if page.status == "garbled" else "text_layer_absent")
            height, width = image.shape[:2]
            outputs.append(
                PageOutput(
                    page_index=idx,
                    pipeline=pipeline,
                    text_layer_status=status,
                    reason=reason,
                    lines=lines,
                    image_path=image_path,
                    width=width,
                    height=height,
                    elapsed=round(time.perf_counter() - started, 3),
                    transform={"source": "pdf", "dpi": dpi},
                    source_page=idx,
                    flags=flags,
                )
            )
            if progress:
                progress(idx, info.page_count, f"第 {idx}/{info.page_count} 页")
        return outputs

    @staticmethod
    def _save(image: Any, path: Path) -> Path:
        from chartproof.core.imaging.preprocess import save_jpeg

        return save_jpeg(image, path, quality=90)

    # ------------------------------------------------------------------ 照片
    def photo_pages(
        self,
        image_path: str | Path,
        out_dir: str | Path,
        *,
        page_index: int = 1,
        check_cancel: Callable[[], None] | None = None,
    ) -> list[PageOutput]:
        """一张照片 → 一页或两页（一图两页并排时自动拆分）。"""
        from chartproof.core.imaging.preprocess import crop_borders, deskew, load_image
        from chartproof.core.imaging.regions import split_double_page

        started = time.perf_counter()
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        image = load_image(image_path, max_side=int(self.settings.get("ocr.max_side", 2600)))
        transform: dict[str, Any] = {"source": "photo", "rotation": 0}
        if self.settings.get("ocr.crop_borders", True):
            image, crop = crop_borders(image)
            if crop:
                transform["crop"] = list(crop)
        pieces: list[tuple[Any, str | None]] = [(image, None)]
        flags: list[str] = []
        left, right, info = split_double_page(image)
        if left is not None and right is not None:
            pieces = [(left, "left"), (right, "right")]
            flags.append("double_page_split")
            transform["split_gutter_x"] = info.get("gutter_x")
        outputs: list[PageOutput] = []
        for k, (piece, sheet) in enumerate(pieces):
            if check_cancel:
                check_cancel()
            if self.settings.get("ocr.deskew", True):
                piece, angle = deskew(piece)
                if angle:
                    transform.setdefault("angles", []).append(round(angle, 2))
                    if abs(angle) > 1.5:
                        flags.append("skewed")
            height, width = piece.shape[:2]
            image_out = self._save(piece, out_dir / f"p{page_index + k:03d}.jpg")
            lines = self.recognize(piece, page_index=page_index + k)
            outputs.append(
                PageOutput(
                    page_index=page_index + k,
                    pipeline=OCR,
                    text_layer_status="na",
                    lines=lines,
                    image_path=image_out,
                    width=width,
                    height=height,
                    elapsed=round(time.perf_counter() - started, 3),
                    transform=transform,
                    sheet_index=sheet,
                    source_page=page_index,
                    flags=list(flags),
                )
            )
        return outputs

    def diagnostics(self, pdf_path: str | Path) -> str:
        """导入后给用户看的解析诊断：哪些页直接提取、哪些页转识别及原因。"""
        return pdf.diagnose(pdf.inspect_pdf(pdf_path))


def stamp() -> str:
    return now_iso()


__all__ = ["OCR", "TEXT_PDF", "PageOutput", "Recognizer"]
