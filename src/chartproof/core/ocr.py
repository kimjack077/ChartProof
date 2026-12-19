"""OCR 后端封装（FR-08）：RapidOCR 离线 CPU 识别、模型走本地显式路径、按阅读顺序排序。

- RapidOcrBackend：懒加载 rapidocr（随包模型或显式给出的本地模型文件），运行时不联网。
- NullOcrBackend：OCR 不可用/被禁用时的空后端。
- sort_reading_order：纯函数，按阅读顺序排序并编号。
坐标统一为归一化 bbox [x1, y1, x2, y2]（0..1，原点左上）。实例不做线程安全保证，由调用方保证串行使用。
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, is_dataclass, replace
from pathlib import Path
from typing import Any, Protocol, TypeVar

import numpy as np

# rapidocr 3.10.1 随包模型文件名（rapidocr/models/ 目录）。离线运行只认这些本地文件，缺失即视为 OCR 不可用。
_BUNDLED_MODELS = {"det": "PP-OCRv6_det_small.onnx", "rec": "PP-OCRv6_rec_small.onnx", "cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx"}
_ROW_TOLERANCE = 0.5  # 两行的垂直中心相差不超过半个行高视为同一行（临时值）


@dataclass
class OcrLine:
    text: str
    bbox: list[float]  # 归一化 [x1,y1,x2,y2]
    confidence: float
    source: str = "ocr"
    index: int = 0  # 页内阅读顺序序号（从 0 开始）


class OcrBackend(Protocol):
    name: str

    def recognize(self, image: np.ndarray) -> list[OcrLine]: ...

    def recognize_file(self, path: str | Path) -> list[OcrLine]: ...


class _Boxed(Protocol):
    """带归一化 bbox 与 index 的行（OcrLine、TextLine 都满足）。"""

    bbox: list[float]
    index: int


_T = TypeVar("_T", bound=_Boxed)


def sort_reading_order(lines: Sequence[_T]) -> list[_T]:
    """按阅读顺序排序：垂直中心相差不超过半个行高的视为同一行，行内从左到右，行间从上到下。

    返回带新 index（从 0 开始）的新对象列表，不修改入参。
    """
    if not lines:
        return []
    order = sorted(range(len(lines)), key=lambda i: (_cy(lines[i]), lines[i].bbox[0]))
    rows: list[list[int]] = []
    heights: list[float] = []
    sums: list[float] = []  # 各行垂直中心之和（中心 = 和 / 行数）
    for i in order:
        cy, height = _cy(lines[i]), _height(lines[i])
        if rows and abs(cy - sums[-1] / len(rows[-1])) <= _ROW_TOLERANCE * max(height, heights[-1]):
            rows[-1].append(i)
            sums[-1] += cy
            heights[-1] = max(heights[-1], height)
            continue
        rows.append([i])
        sums.append(cy)
        heights.append(height)
    out: list[_T] = []
    for row in rows:
        out.extend(lines[i] for i in sorted(row, key=lambda i: lines[i].bbox[0]))
    return [_reindex(line, n) for n, line in enumerate(out)]


def _reindex(line: _T, index: int) -> _T:
    """返回改了 index 的副本（dataclass 用 replace，其他对象浅拷贝），不动入参。"""
    if is_dataclass(line) and not isinstance(line, type):
        return replace(line, index=index)
    clone = copy.copy(line)
    clone.index = index  # type: ignore[attr-defined]
    return clone


def _cy(line: _Boxed) -> float:
    return (line.bbox[1] + line.bbox[3]) / 2


def _height(line: _Boxed) -> float:
    return max(line.bbox[3] - line.bbox[1], 1e-6)


def _rapidocr_models_dir() -> Path | None:
    """rapidocr 包内的 models 目录；未安装返回 None（只定位文件，不导入 rapidocr）。"""
    try:
        spec = importlib.util.find_spec("rapidocr")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(list(spec.submodule_search_locations)[0]) / "models"


def default_model_paths() -> dict[str, Path | None]:
    """rapidocr 随包模型文件路径（det / rec / cls）；找不到为 None。"""
    root = _rapidocr_models_dir()
    out: dict[str, Path | None] = {}
    for key, name in _BUNDLED_MODELS.items():
        path = root / name if root is not None else None
        out[key] = path if path is not None and path.is_file() else None
    return out


def ocr_ready() -> bool:
    """本机是否能加载 RapidOCR：rapidocr、onnxruntime 已安装且随包模型文件齐全；不实际加载模型。"""
    if importlib.util.find_spec("onnxruntime") is None:
        return False
    return all(path is not None for path in default_model_paths().values())


class RapidOcrBackend:
    """RapidOCR（onnxruntime CPU）。模型路径未给出时用 rapidocr 随包模型；显式给出的路径必须存在。"""

    name = "rapidocr"

    def __init__(
        self,
        *,
        det_model_path: str | Path | None = None,
        rec_model_path: str | Path | None = None,
        cls_model_path: str | Path | None = None,
        limit_side_len: int = 1280,
        intra_op_threads: int | None = None,
    ) -> None:
        bundled = default_model_paths()
        self.det_model_path = _resolve_model(det_model_path, bundled["det"], "检测")
        self.rec_model_path = _resolve_model(rec_model_path, bundled["rec"], "识别")
        self.cls_model_path = _resolve_model(cls_model_path, bundled["cls"], "方向分类")
        self.limit_side_len = int(limit_side_len)
        self.intra_op_threads = int(intra_op_threads) if intra_op_threads else None
        self.last_elapsed = 0.0  # 最近一次 recognize 的秒数（含首次调用的模型加载）
        self._engine: Any = None

    @property
    def loaded(self) -> bool:
        """引擎是否已构建（模型在 rapidocr 内部仍可能等到首次识别才载入）。"""
        return self._engine is not None

    def recognize(self, image: np.ndarray) -> list[OcrLine]:
        if not isinstance(image, np.ndarray):
            raise TypeError(f"OCR 输入必须是 numpy 数组，收到 {type(image).__name__}")
        img = np.ascontiguousarray(image)
        if img.dtype != np.uint8:
            img = img.astype(np.uint8)
        if img.ndim not in (2, 3) or img.size == 0:
            raise ValueError(f"OCR 输入图像为空或维度不对：shape={img.shape}")
        engine = self._get_engine()
        start = time.perf_counter()
        try:
            with _no_download():
                result = engine(img)
        finally:
            self.last_elapsed = time.perf_counter() - start
        return sort_reading_order(result_to_lines(result, img.shape[1], img.shape[0]))

    def recognize_file(self, path: str | Path) -> list[OcrLine]:
        return self.recognize(load_image(path))

    def _get_engine(self) -> Any:
        """懒加载：第一次识别时才构建 RapidOCR。模型一律传显式本地路径，rapidocr 不会去下载。"""
        if self._engine is None:
            params: dict[str, Any] = {
                "Det.model_path": str(self.det_model_path),
                "Rec.model_path": str(self.rec_model_path),
                "Cls.model_path": str(self.cls_model_path),
                "Det.limit_side_len": self.limit_side_len,
                "Global.log_level": "warning",
            }
            if self.intra_op_threads:
                params["EngineConfig.onnxruntime.intra_op_num_threads"] = self.intra_op_threads
            with _no_download():
                self._engine = _rapidocr_class()(params=params)
        return self._engine


def _rapidocr_class() -> Any:
    from rapidocr import RapidOCR  # 懒导入：首次识别时才加载 rapidocr

    return RapidOCR


def _resolve_model(given: str | Path | None, bundled: Path | None, label: str) -> Path:
    path = Path(given) if given is not None else bundled
    if path is None or not path.is_file():
        detail = str(path) if path is not None else "rapidocr 随包模型缺失，请重新安装 rapidocr 或显式指定模型路径"
        raise FileNotFoundError(f"OCR {label}模型文件不存在：{detail}")
    return path


def result_to_lines(result: Any, width: int, height: int) -> list[OcrLine]:
    """把 RapidOCR 输出（txts / scores / boxes 像素四点框）转成 OcrLine（未排序）；无结果返回空列表。"""
    txts = getattr(result, "txts", None)
    boxes = getattr(result, "boxes", None)
    scores = getattr(result, "scores", None)
    if txts is None or boxes is None or scores is None or len(txts) == 0:
        return []
    lines: list[OcrLine] = []
    for text, box, score in zip(txts, boxes, scores, strict=False):
        text = str(text).strip()
        if not text:
            continue
        points = np.asarray(box, dtype=float).reshape(-1, 2)
        x1, y1 = (float(v) for v in points.min(axis=0))
        x2, y2 = (float(v) for v in points.max(axis=0))
        lines.append(
            OcrLine(
                text=text,
                bbox=[round(v, 4) for v in (x1 / width, y1 / height, x2 / width, y2 / height)],
                confidence=float(score),
            )
        )
    return lines


def load_image(path: str | Path) -> np.ndarray:
    """读取本地图片为 BGR 数组（支持中文路径；按 EXIF 摆正；装了 pillow-heif 时可读 HEIC）。"""
    from PIL import Image, ImageOps

    try:
        import pillow_heif

        register = getattr(pillow_heif, "register_heif_opener", None) or getattr(pillow_heif, "register_opener", None)
        if register is not None:
            register()
    except ImportError:
        pass
    with open(path, "rb") as f:
        with Image.open(f) as im:
            rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
    return np.ascontiguousarray(rgb[:, :, ::-1])


class NullOcrBackend:
    """OCR 不可用或被禁用时的空后端。"""

    name = "null"

    def __init__(self) -> None:
        self.last_elapsed = 0.0

    def recognize(self, image: np.ndarray) -> list[OcrLine]:
        return []

    def recognize_file(self, path: str | Path) -> list[OcrLine]:
        return []


def create_backend(kind: str = "rapidocr", **kwargs: Any) -> OcrBackend:
    """按名称创建 OCR 后端：rapidocr / null。"""
    name = (kind or "rapidocr").lower()
    if name == "rapidocr":
        return RapidOcrBackend(**kwargs)
    if name in ("null", "none", "disabled"):
        return NullOcrBackend()
    raise ValueError(f"未知的 OCR 后端：{kind}")


# ---- 离线保护 ----
_download_run: Any = None  # rapidocr DownloadFile.run 的原始实现（首次使用时记录）


def _blocked_download(*args: Any, **kwargs: Any) -> None:
    raise RuntimeError("OCR 引擎试图联网下载模型或字典文件，已阻止：本程序必须离线运行")


@contextlib.contextmanager
def _no_download() -> Iterator[None]:
    """期间若 rapidocr 试图下载模型/字典（自定义识别模型未内嵌字符表时会这样），立即报错而不是联网。"""
    global _download_run
    from rapidocr.utils.download_file import DownloadFile

    if _download_run is None:
        _download_run = DownloadFile.run
    DownloadFile.run = _blocked_download
    try:
        yield
    finally:
        DownloadFile.run = _download_run


__all__ = [
    "OcrLine",
    "OcrBackend",
    "RapidOcrBackend",
    "NullOcrBackend",
    "create_backend",
    "ocr_ready",
    "default_model_paths",
    "sort_reading_order",
    "result_to_lines",
    "load_image",
]
