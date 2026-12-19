"""OCR 测试：空后端、后端工厂、模型路径、阅读顺序与结果转换（快）；真实 RapidOCR 识别、离线运行（慢）。"""

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from chartproof.core import ocr, pdf

needs_ocr = pytest.mark.skipif(not ocr.ocr_ready(), reason="本机未安装 rapidocr/onnxruntime 或随包模型缺失")

FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
CN_FONT = ""
if FONT_PATH.is_file():
    try:
        pdfmetrics.registerFont(TTFont("SimHei", str(FONT_PATH)))
        CN_FONT = "SimHei"
    except Exception:
        CN_FONT = ""
needs_cn_font = pytest.mark.skipif(not CN_FONT, reason="本机没有 simhei.ttf，无法生成中文 PDF")

CN_LINES = [
    "护理记录单",
    "患者姓名：张三    性别：女    年龄：45岁",
    "入院日期：2026-11-28    科室：心内科    床号：12",
    "体温 36.8℃    脉搏 78次/分    呼吸 18次/分    血压 120/80mmHg",
    "2026-11-28 15:44  患者神志清楚，生命体征平稳，遵医嘱给予一级护理。",
]
EXPECTED = [
    "护理记录单", "患者姓名：张三", "性别：女", "年龄：45岁", "入院日期：2026-11-28", "科室：心内科", "床号：12",
    "体温36.8", "脉搏78次/分", "呼吸18次/分", "血压120/80mmHg", "一级护理",
]


def _line(text: str, x1: float, y1: float, x2: float, y2: float) -> ocr.OcrLine:
    return ocr.OcrLine(text, [x1, y1, x2, y2], 0.9)


def _output(texts: Any, boxes: Any, scores: Any) -> SimpleNamespace:
    """模拟 rapidocr 的 RapidOCROutput：没有结果时三个字段都是 None。"""
    return SimpleNamespace(
        txts=None if texts is None else tuple(texts),
        boxes=None if boxes is None else np.asarray(boxes, dtype=np.float32),
        scores=None if scores is None else tuple(scores),
    )


def _chinese_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont(CN_FONT, 12)
    for i, text in enumerate(CN_LINES):
        c.drawString(72, A4[1] - 100 - i * 28, text)
    c.showPage()
    c.save()


class _FakeEngine:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.images: list[tuple[int, ...]] = []

    def __call__(self, image: np.ndarray) -> Any:
        self.images.append(image.shape)
        return self.result


# ---- 快速测试 ----


def test_null_backend_returns_nothing():
    backend = ocr.NullOcrBackend()
    assert backend.name == "null" and backend.last_elapsed == 0.0
    assert backend.recognize(np.zeros((4, 4, 3), np.uint8)) == []
    assert backend.recognize_file("不存在的文件.png") == []


def test_create_backend():
    assert isinstance(ocr.create_backend("null"), ocr.NullOcrBackend)
    assert isinstance(ocr.create_backend("NULL"), ocr.NullOcrBackend)
    assert ocr.create_backend("null") is not ocr.create_backend("null")
    with pytest.raises(ValueError, match="未知的 OCR 后端"):
        ocr.create_backend("tesseract")


def test_ocr_ready_is_bool_and_does_not_load_model():
    def tracked() -> set[str]:
        return {k for k in sys.modules if k == "rapidocr.main" or k.startswith("onnxruntime")}

    before = tracked()
    assert isinstance(ocr.ocr_ready(), bool)
    if ocr.ocr_ready():
        assert ocr.RapidOcrBackend().loaded is False  # 构造后端不构建引擎
    if not before:
        assert tracked() == set()  # 没有导入推理引擎，更没有加载模型


def test_default_model_paths():
    paths = ocr.default_model_paths()
    assert {"det", "rec", "cls"} <= set(paths)
    for key, path in paths.items():
        assert path is None or (path.is_file() and path.stat().st_size > 0), key
    if ocr.ocr_ready():
        assert all(path is not None for path in paths.values())
        assert {path.name for path in paths.values() if path} == {
            "PP-OCRv6_det_small.onnx",
            "PP-OCRv6_rec_small.onnx",
            "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        }


def test_missing_explicit_model_path_raises(tmp_path):
    with pytest.raises(FileNotFoundError, match="模型文件不存在"):
        ocr.RapidOcrBackend(det_model_path=tmp_path / "missing.onnx")
    with pytest.raises(FileNotFoundError, match="识别模型"):
        ocr.RapidOcrBackend(rec_model_path=tmp_path / "missing.onnx")


def test_backend_passes_explicit_paths_and_options(tmp_path, monkeypatch):
    created: list[dict[str, Any]] = []

    class FakeRapidOCR:
        def __init__(self, params: dict[str, Any] | None = None) -> None:
            created.append(params or {})

        def __call__(self, image: np.ndarray) -> Any:
            return _output(None, None, None)

    monkeypatch.setattr(ocr, "_rapidocr_class", lambda: FakeRapidOCR)
    det, rec, cls = (tmp_path / f"{name}.onnx" for name in ("det", "rec", "cls"))
    for path in (det, rec, cls):
        path.write_bytes(b"model")
    image = np.zeros((8, 8, 3), np.uint8)
    backend = ocr.RapidOcrBackend(det_model_path=det, rec_model_path=rec, cls_model_path=cls, limit_side_len=1000, intra_op_threads=3)
    assert backend.recognize(image) == [] and backend.last_elapsed >= 0
    (params,) = created
    assert params["Det.model_path"] == str(det) and params["Rec.model_path"] == str(rec) and params["Cls.model_path"] == str(cls)
    assert params["Det.limit_side_len"] == 1000
    assert params["EngineConfig.onnxruntime.intra_op_num_threads"] == 3

    if ocr.ocr_ready():  # 未显式给出：用随包模型，不改线程数
        created.clear()
        ocr.RapidOcrBackend().recognize(image)
        (params,) = created
        bundled = ocr.default_model_paths()
        assert params["Det.model_path"] == str(bundled["det"]) and params["Rec.model_path"] == str(bundled["rec"])
        assert "EngineConfig.onnxruntime.intra_op_num_threads" not in params


def test_sort_reading_order():
    assert ocr.sort_reading_order([]) == []
    lines = [
        _line("年龄：45岁", 0.6, 0.101, 0.8, 0.119),
        _line("入院日期", 0.1, 0.3, 0.3, 0.32),
        _line("姓名：张三", 0.1, 0.1, 0.4, 0.12),
        _line("护理记录单", 0.1, 0.0, 0.3, 0.02),
        _line("性别：女", 0.45, 0.095, 0.58, 0.125),  # 框略高、中心略偏，仍在同一行
    ]
    ordered = ocr.sort_reading_order(lines)
    assert [line.text for line in ordered] == ["护理记录单", "姓名：张三", "性别：女", "年龄：45岁", "入院日期"]
    assert [line.index for line in ordered] == [0, 1, 2, 3, 4]
    assert all(line.index == 0 for line in lines) and ordered[1] is not lines[2]  # 入参不变，返回新对象

    same_row = [_line("a", 0.2, 0.0, 0.3, 0.10), _line("b", 0.0, 0.03, 0.1, 0.13)]  # 中心相差 0.03 ≤ 半个行高 0.05
    assert [line.text for line in ocr.sort_reading_order(same_row)] == ["b", "a"]
    diff_row = [_line("a", 0.2, 0.0, 0.3, 0.10), _line("b", 0.0, 0.061, 0.1, 0.161)]  # 相差 0.061 > 0.05
    assert [line.text for line in ocr.sort_reading_order(diff_row)] == ["a", "b"]


def test_result_to_lines_normalizes_boxes():
    out = _output(["b", "a"], [[[10, 5], [40, 5], [40, 15], [10, 15]], [[60, 30], [99, 30], [99, 49], [60, 49]]], [0.5, 0.9])
    lines = ocr.result_to_lines(out, 100, 50)
    assert [(line.text, line.bbox, line.confidence, line.source, line.index) for line in lines] == [
        ("b", [0.1, 0.1, 0.4, 0.3], 0.5, "ocr", 0),
        ("a", [0.6, 0.6, 0.99, 0.98], 0.9, "ocr", 0),
    ]
    assert all(type(v) is float for line in lines for v in line.bbox) and type(lines[0].confidence) is float  # 纯 Python 数值
    assert ocr.result_to_lines(_output(None, None, None), 100, 50) == []  # 空白图：rapidocr 返回的字段全是 None
    assert ocr.result_to_lines(_output([], [], []), 100, 50) == []
    assert ocr.result_to_lines(SimpleNamespace(), 100, 50) == []
    assert ocr.result_to_lines(_output([" "], [[[0, 0], [5, 0], [5, 5], [0, 5]]], [0.9]), 100, 50) == []  # 空白文本丢弃


@needs_ocr
def test_recognize_with_fake_engine(monkeypatch):
    backend = ocr.RapidOcrBackend()
    engine = _FakeEngine(_output(["x"], [[[0, 0], [10, 0], [10, 10], [0, 10]]], [0.7]))
    monkeypatch.setattr(backend, "_engine", engine)  # 不加载真实模型
    image = np.zeros((20, 40, 3), dtype=np.uint8)
    lines = backend.recognize(image)
    assert [(line.text, line.bbox, line.index) for line in lines] == [("x", [0.0, 0.0, 0.25, 0.5], 0)]
    assert engine.images == [(20, 40, 3)] and backend.last_elapsed >= 0 and backend.loaded
    with pytest.raises(TypeError):
        backend.recognize("not an image")
    with pytest.raises(ValueError):
        backend.recognize(np.zeros((0, 0, 3), np.uint8))


def test_download_guard_blocks_rapidocr_downloads():
    from rapidocr.utils.download_file import DownloadFile

    original = DownloadFile.run
    with pytest.raises(RuntimeError, match="离线"):
        with ocr._no_download():
            DownloadFile.run(None)
    assert DownloadFile.run is original  # 退出后恢复原实现


# ---- 慢速测试：加载真实模型 ----


@pytest.fixture(scope="module")
def backend() -> ocr.OcrBackend:
    return ocr.create_backend("rapidocr")  # 整个模块只加载一次模型


@pytest.mark.slow
@pytest.mark.ocr
@needs_ocr
@needs_cn_font
def test_real_ocr_on_rendered_pdf_page(tmp_path, backend):
    path = tmp_path / "护理记录单.pdf"
    _chinese_pdf(path)
    image = pdf.render_page(path, 1, dpi=200)
    assert image.shape == (2339, 1654, 3)
    lines = backend.recognize(image)  # 第一次含模型加载
    first = backend.last_elapsed
    lines = backend.recognize(image)
    print(f"\nRapidOCR A4@200dpi 识别耗时：首次（含加载模型）{first:.2f}s，第二次 {backend.last_elapsed:.2f}s，共 {len(lines)} 行")
    print("识别结果：", " | ".join(line.text for line in lines))

    joined = "".join("".join(line.text.split()) for line in lines)
    missing = [item for item in EXPECTED if item not in joined]
    print("未识别出的片段：", missing)
    assert len(EXPECTED) - len(missing) >= int(len(EXPECTED) * 0.75)
    assert backend.last_elapsed > 0
    assert [line.index for line in lines] == list(range(len(lines)))
    # 自上而下：相邻两行要么同一行（中心相差不超过半个行高，按从左到右排），要么中心在下
    for above, below in zip(lines, lines[1:], strict=False):
        dy = (below.bbox[1] + below.bbox[3]) / 2 - (above.bbox[1] + above.bbox[3]) / 2
        assert dy > 0 or abs(dy) <= 0.5 * max(below.bbox[3] - below.bbox[1], above.bbox[3] - above.bbox[1])
    for line in lines:
        x1, y1, x2, y2 = line.bbox
        assert 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1 and 0 <= line.confidence <= 1 and line.source == "ocr"
    # 位置与文字层对得上（同一套归一化坐标）
    text_lines = pdf.extract_text(path, pdf.inspect_pdf(path))[0]
    reference = next(line for line in text_lines if line.text == "护理记录单")
    hit = next(line for line in lines if "护理记录单" in line.text)
    assert abs((hit.bbox[0] + hit.bbox[2]) / 2 - (reference.bbox[0] + reference.bbox[2]) / 2) < 0.03
    assert abs((hit.bbox[1] + hit.bbox[3]) / 2 - (reference.bbox[1] + reference.bbox[3]) / 2) < 0.03
    # 文字层与 OCR 结果抽样比对：同一页应高度一致
    similarity = pdf.verify_text_layer(image, text_lines, backend)
    print(f"文字层抽样比对相似度：{similarity}")
    assert similarity is not None and similarity > 0.9


@pytest.mark.slow
@pytest.mark.ocr
@needs_ocr
@needs_cn_font
def test_real_ocr_runs_offline(tmp_path, monkeypatch):
    def no_socket(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("测试期间禁止联网")

    monkeypatch.setattr(socket, "socket", no_socket)
    paths = ocr.default_model_paths()
    engine = ocr.RapidOcrBackend(
        det_model_path=paths["det"], rec_model_path=paths["rec"], cls_model_path=paths["cls"], intra_op_threads=2
    )
    source = tmp_path / "offline.pdf"
    _chinese_pdf(source)
    image = pdf.render_page(source, 1, dpi=200)
    result: list[list[ocr.OcrLine]] = []

    def run_in_background() -> None:  # 模型加载与识别放在后台线程，不依赖 Qt 事件循环
        result.append(engine.recognize(image))

    worker = threading.Thread(target=run_in_background)
    worker.start()
    worker.join(timeout=120)
    assert not worker.is_alive() and result and any("护理记录单" in line.text for line in result[0])

    jpg = tmp_path / "中文 目录" / "页面 图像.jpg"
    jpg.parent.mkdir()
    Image.fromarray(image[:, :, ::-1]).save(jpg, "JPEG", quality=92)
    lines = engine.recognize_file(jpg)
    assert any("张三" in line.text for line in lines) and engine.last_elapsed > 0
    print(f"\n离线（已禁用 socket）识别：PDF 页面图 + 中文路径 JPEG，耗时 {engine.last_elapsed:.2f}s")
