"""PDF 导入解析（FR-06/FR-08）：逐页判断文字层是否有效，选择“文本层直接提取”或“转 OCR”，并渲染页面图。

- inspect_pdf：每页统计字符数、中文占比、乱码占比，判定状态（ok / none / garbled / low）与解析管线；
  加密、损坏、空文件、非 PDF 给出中文失败原因。
- extract_text：只对 status == "ok" 的页直接提取文字行（不经 OCR），其余页返回空列表。
- render_page / render_pages：pypdfium2 渲染为 BGR 数组 / JPEG 文件。
- verify_text_layer：可选增强，抽样比对文字层与 OCR 结果的字符相似度。
坐标统一为归一化 bbox [x1, y1, x2, y2]（0..1，原点左上），已按 /Rotate 与 CropBox 换算到显示页面。
阈值均为临时值，待真实 HIS 样本到位后校准。
"""

from __future__ import annotations

import difflib
import math
import re
import statistics
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pdfplumber
import pypdfium2 as pdfium
from PIL import Image
from pypdfium2 import raw as pdfium_raw

# ---- 文字层有效性阈值（均为临时值，待真实 HIS 样本到位后校准）----
MIN_OK_CHARS = 30  # 判定“文字层有效、直接提取”所需的最少非空白字符数
MAX_NONE_CHARS = 10  # 非空白字符少于该值视为“无文字层”
MAX_OK_GARBLED = 0.05  # 可直接提取时允许的最高乱码占比
MIN_GARBLED = 0.30  # 乱码占比达到该值直接判“乱码”
MIN_CJK_RATIO = 0.05  # 中文占比低于该值且字母为主时，无法确认文字层可信（疑似编码错乱）
MIN_LETTER_RATIO = 0.50  # 上一条中“字母为主”的字母占比阈值
# ---- 行合并参数（临时值）----
ROW_TOLERANCE = 0.5  # 字符中心（横排看垂直、竖排看水平）相差不超过该倍字号视为同一行
SPLIT_GAP_EM = 1.5  # 同一行内相邻字符间距超过该倍字号则拆成两行（表格列、大空格）
MIN_VERIFY_CHARS = 4  # 比对文字层时忽略过短的行
DEFAULT_DPI = 200
JPEG_QUALITY = 90

_CID_TOKEN = re.compile(r"\(cid:\d+\)")  # pdfminer 对无法映射的字形输出的占位串

STATUS_OK = "ok"
STATUS_NONE = "none"
STATUS_GARBLED = "garbled"
STATUS_LOW = "low"
PIPELINE_TEXT = "text_pdf"
PIPELINE_OCR = "ocr"


@dataclass
class TextLine:
    text: str
    bbox: list[float]  # 归一化
    confidence: float | None = None  # 文本层直接提取时为 None
    source: str = "text_pdf"  # text_pdf / ocr / ai / manual
    index: int = 0  # 页内阅读顺序序号（从 0 开始）


@dataclass
class PageInfo:
    index: int  # 从 1 开始
    width: float  # 点（pt）
    height: float
    char_count: int
    cjk_ratio: float
    garbled_ratio: float
    status: str  # "ok" / "none" / "garbled" / "low"（文字过少）
    pipeline: str  # "text_pdf" / "ocr"
    reason: str = ""  # 中文诊断说明（转 OCR 的原因；直接提取时为空）
    page_type: str = "text_pdf"  # 页面内容类型：text_pdf（仅文字）/ image（无文字）/ mixed（文字+图片）


@dataclass
class PdfInfo:
    path: str
    ok: bool
    error: str = ""  # 失败原因（中文）：加密、损坏、空文件、非 PDF 等
    encrypted: bool = False
    page_count: int = 0
    pages: list[PageInfo] = field(default_factory=list)


# ---- 字符统计 ----


def is_cjk_char(ch: str) -> bool:
    """汉字及中文标点、全角字符。"""
    cp = ord(ch)
    return (
        0x4E00 <= cp <= 0x9FFF  # 基本区
        or 0x3400 <= cp <= 0x4DBF  # 扩展 A
        or 0xF900 <= cp <= 0xFAFF  # 兼容表意文字
        or 0x3001 <= cp <= 0x303F  # 中文标点（、。《》「」）
        or 0xFF01 <= cp <= 0xFF60  # 全角标点、数字、字母
    )


def is_garbled_char(ch: str) -> bool:
    """乱码字符：替换符、私用区、控制字符、基本平面之外的字符；空白不算。"""
    cp = ord(ch)
    return not ch.isspace() and (
        cp == 0xFFFD
        or 0xE000 <= cp <= 0xF8FF
        or cp <= 0x1F
        or cp == 0x7F
        or 0x80 <= cp <= 0x9F
        or cp > 0xFFFF
    )


def text_stats(text: str) -> tuple[int, float, float, float]:
    """返回 (非空白字符数, 中文占比, 乱码占比, 非中文字母占比)。占比以非空白字符数为分母。"""
    chars = [ch for ch in text if not ch.isspace()]
    total = len(chars)
    if total == 0:
        return 0, 0.0, 0.0, 0.0
    plain = [ch for ch in _CID_TOKEN.sub("", text) if not ch.isspace()]
    garbled = sum(1 for ch in chars if is_garbled_char(ch)) + sum(len(m.group()) for m in _CID_TOKEN.finditer(text))
    cjk = sum(1 for ch in plain if is_cjk_char(ch))
    letters = sum(1 for ch in plain if ch.isalpha() and not is_cjk_char(ch) and not is_garbled_char(ch))
    return total, cjk / total, min(garbled / total, 1.0), letters / total


def cjk_ratio(text: str) -> float:
    return text_stats(text)[1]


def garbled_ratio(text: str) -> float:
    return text_stats(text)[2]


def judge_text_layer(char_count: int, cjk: float, garbled: float, letters: float = 0.0) -> tuple[str, str]:
    """按阈值判定一页文字层的状态，返回 (status, 原因)；可直接提取时原因为空。"""
    if char_count < MAX_NONE_CHARS:
        return STATUS_NONE, "无文字层或文字过少，转 OCR 识别"
    if garbled >= MIN_GARBLED or (char_count < MIN_OK_CHARS and garbled >= MAX_OK_GARBLED):
        return STATUS_GARBLED, f"乱码字符占 {garbled:.0%}，文字层不可信，转 OCR 识别"
    if char_count < MIN_OK_CHARS:
        return STATUS_LOW, f"文字过少（{char_count} 字），转 OCR 识别"
    if cjk < MIN_CJK_RATIO and letters >= MIN_LETTER_RATIO:
        return STATUS_GARBLED, f"中文仅占 {cjk:.0%} 且以字母为主，无法确认文字层可信（疑似编码错乱），转 OCR 识别"
    if garbled >= MAX_OK_GARBLED:
        return STATUS_LOW, f"乱码字符占 {garbled:.0%}，偏高，转 OCR 识别"
    return STATUS_OK, ""


# ---- 文件级检查 ----


def inspect_pdf(path: str | Path) -> PdfInfo:
    """检查 PDF：能否打开、页数、每页文字层统计与解析管线、加密/损坏等失败原因。"""
    path = Path(path)
    info = PdfInfo(path=str(path), ok=False)
    if not path.is_file():
        info.error = "文件不存在或不是一个文件"
        return info
    try:
        if path.stat().st_size == 0:
            info.error = "空文件（0 字节），不是有效的 PDF"
            return info
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError as e:
        info.error = f"无法读取文件：{e}"
        return info
    if b"%PDF-" not in head:
        info.error = "不是 PDF 文件（文件开头没有 %PDF- 标记）"
        return info

    # 1) pdfium：能打开才谈得上渲染与 OCR；加密、损坏在这里报错
    try:
        with _open_pdfium(path) as doc:
            sizes = [doc[i].get_size() for i in range(len(doc))]
    except pdfium.PdfiumError as e:
        info.encrypted = getattr(e, "err_code", None) in (pdfium_raw.FPDF_ERR_PASSWORD, pdfium_raw.FPDF_ERR_SECURITY)
        info.error = _pdfium_error(e)
        return info
    except OSError as e:  # 文件被独占占用、权限不足等
        info.error = f"无法读取文件：{e}"
        return info
    except Exception as e:
        info.error = f"PDF 无法打开：{type(e).__name__}: {e}"
        return info
    info.ok = True
    info.page_count = len(sizes)

    # 2) pdfplumber：文字层统计。整体解析失败不致命——所有页转 OCR
    with _plumber(path) as (pdf, plumber_error):
        if pdf is not None:
            info.encrypted = bool(getattr(pdf.doc, "encryption", None))  # 有 /Encrypt 但空密码可读（仅设了权限口令）
            plumber_pages = _safe(lambda: pdf.pages)
            if isinstance(plumber_pages, str):
                plumber_error, plumber_pages = plumber_pages, []
        else:
            # pdfium 能打开但 pdfminer 解不开（例如不支持的加密方式）：记为加密，全部页转 OCR
            info.encrypted = info.encrypted or "password" in plumber_error.lower()
            plumber_pages = []
        for i, (width, height) in enumerate(sizes, start=1):
            page = plumber_pages[i - 1] if i <= len(plumber_pages) else None
            info.pages.append(_inspect_page(i, width, height, page, plumber_error))
    return info


def _inspect_page(i: int, width: float, height: float, page: Any, plumber_error: str) -> PageInfo:
    info = PageInfo(
        index=i, width=float(width), height=float(height), char_count=0, cjk_ratio=0.0, garbled_ratio=0.0,
        status=STATUS_NONE, pipeline=PIPELINE_OCR, reason="无文字层，转 OCR 识别", page_type="image",
    )
    if page is None:
        if plumber_error:
            info.reason = f"文字层无法解析，转 OCR 识别（{plumber_error}）"
        return info
    try:
        box = _display_box(page)
        info.width, info.height = box[2] - box[0], box[3] - box[1]
        chars = page.chars
        count, cjk, garbled, letters = text_stats("".join(str(c.get("text") or "") for c in chars))
        info.char_count, info.cjk_ratio, info.garbled_ratio = count, cjk, garbled
        info.status, info.reason = judge_text_layer(count, cjk, garbled, letters)
        info.pipeline = PIPELINE_TEXT if info.status == STATUS_OK else PIPELINE_OCR
        if info.status != STATUS_NONE:
            info.page_type = "mixed" if page.images else PIPELINE_TEXT
    except Exception as e:
        info.status, info.pipeline = STATUS_NONE, PIPELINE_OCR
        info.reason = f"文字层解析出错，转 OCR 识别（{type(e).__name__}）"
    finally:
        page.close()
    return info


def _display_box(page: Any) -> tuple[float, float, float, float]:
    """显示页面区域 (x0, top, x1, bottom)，单位 pt、原点在媒介框左上。

    pdfplumber 的坐标已按 /Rotate 换算；pdfium 显示的是 CropBox，所以取裁剪框与媒介框的交集。
    """
    crop = _rect(page, "cropbox")
    media = _rect(page, "mediabox")
    box = crop or media
    if box is None:
        return 0.0, 0.0, float(page.width), float(page.height)
    if crop is not None and media is not None:
        inter = (max(box[0], media[0]), max(box[1], media[1]), min(box[2], media[2]), min(box[3], media[3]))
        if inter[2] > inter[0] and inter[3] > inter[1]:
            box = inter
    return box


def _rect(page: Any, name: str) -> tuple[float, float, float, float] | None:
    try:
        x0, top, x1, bottom = (float(v) for v in getattr(page, name))
    except (TypeError, ValueError, AttributeError):
        return None
    if not all(math.isfinite(v) for v in (x0, top, x1, bottom)) or x1 <= x0 or bottom <= top:
        return None
    return x0, top, x1, bottom


def _pdfium_error(e: Exception) -> str:
    code = getattr(e, "err_code", None)
    if code == pdfium_raw.FPDF_ERR_PASSWORD:
        return "PDF 已加密，需要密码才能打开（请先解除密码或另存为未加密副本）"
    if code == pdfium_raw.FPDF_ERR_SECURITY:
        return "PDF 使用了不支持的加密方式，无法打开"
    if code == pdfium_raw.FPDF_ERR_FORMAT:
        return "PDF 文件已损坏或格式不正确，无法解析"
    if code == pdfium_raw.FPDF_ERR_FILE:
        return "无法读取 PDF 文件（文件访问错误）"
    return f"PDF 无法打开：{e}"


def _safe(fn: Any) -> Any:
    """执行 fn；出错时返回错误摘要字符串。"""
    try:
        return fn()
    except Exception as e:
        return f"{type(e).__name__}: {e}"


@contextmanager
def _open_pdfium(path: Path) -> Iterator[pdfium.PdfDocument]:
    with open(path, "rb") as fh:
        with pdfium.PdfDocument(fh) as doc:
            yield doc


@contextmanager
def _plumber(path: Path) -> Iterator[tuple[Any, str]]:
    """打开 pdfplumber；失败时产出 (None, 错误摘要)。文件对象由本函数持有并在用完后关闭。"""
    try:
        fh = open(path, "rb")
    except OSError as e:
        yield None, f"无法读取文件：{e}"
        return
    with fh:
        try:
            pdf = pdfplumber.open(fh)
        except Exception as e:
            yield None, f"{type(e).__name__}: {e}"
            return
        try:
            yield pdf, ""
        finally:
            pdf.close()


def diagnose(info: PdfInfo) -> str:
    """导入后给用户看的诊断说明：共几页；哪几页直接提取、哪几页转 OCR 及各自原因。多行中文。"""
    if not info.ok:
        return f"无法读取 PDF：{info.error}"
    direct = [p.index for p in info.pages if p.pipeline == PIPELINE_TEXT]
    ocr = [p for p in info.pages if p.pipeline != PIPELINE_TEXT]
    lines = [f"共 {info.page_count} 页：{len(direct)} 页文字层有效、直接提取，{len(ocr)} 页转 OCR 识别。"]
    if info.encrypted:
        lines.append("文件带有加密标记，但无需密码即可读取。")
    if direct:
        lines.append(f"直接提取：第 {'、'.join(map(str, direct))} 页。")
    if ocr:
        lines.append("转 OCR 识别：")
        lines.extend(f"  第 {p.index} 页：{p.reason}" for p in ocr)
    return "\n".join(lines)


# ---- 文字行提取 ----


def extract_text(path: str | Path, info: PdfInfo | None = None) -> list[list[TextLine]]:
    """逐页提取文字行（只对 status == "ok" 的页；其余页返回空列表）。

    行 = 同一 y 上相邻字符的合并；按 (y, x) 阅读顺序排序并编号。
    """
    if info is None:
        info = inspect_pdf(path)
    result: list[list[TextLine]] = [[] for _ in range(info.page_count)]
    if not info.ok:
        return result
    wanted = [p.index for p in info.pages if p.status == STATUS_OK and p.pipeline == PIPELINE_TEXT]
    if not wanted:
        return result
    with _plumber(path) as (pdf, _):
        if pdf is None:
            return result
        for index in wanted:
            if index > len(pdf.pages):
                continue
            page = pdf.pages[index - 1]
            try:
                result[index - 1] = lines_from_chars(page.chars, _display_box(page))
            except Exception:
                continue
            finally:
                page.close()
    return result


@dataclass
class _Glyph:
    text: str
    cross: float  # 归行用的中心：横排为垂直中心，竖排为水平中心
    size: float  # 字号（字符框垂直于书写方向的长度）
    u0: float  # 阅读方向上的起止坐标
    u1: float
    x0: float
    x1: float
    top: float
    bottom: float
    angle: int = 0  # 书写方向：显示坐标下顺时针角度 0/90/180/270


_ANGLE_ORDER = (0, 180, 90, 270)  # 正常横排 → 倒置 → 顺时针侧排 → 逆时针侧排


def lines_from_chars(chars: Sequence[dict[str, Any]], box: tuple[float, float, float, float]) -> list[TextLine]:
    """把 pdfplumber 的 page.chars 合并成文字行，bbox 相对 box（显示页面区域，pt）归一化。

    横排字符按垂直中心聚成行，侧排（旋转 90°/270° 的文字）按水平中心聚成列；行内按阅读方向排序，
    间距（含空白字符）超过 SPLIT_GAP_EM 倍字号则拆成两行；最后按 (y, x) 阅读顺序排序编号，
    侧排、倒置的文字排在正常横排之后，各自按旋转后视角下的阅读顺序排列。
    """
    bx0, by0, bx1, by1 = box
    bw, bh = max(bx1 - bx0, 1e-6), max(by1 - by0, 1e-6)
    buckets: dict[int, list[_Glyph]] = {}
    for ch in chars:
        glyph = _glyph(ch)
        if glyph is not None:
            buckets.setdefault(glyph.angle, []).append(glyph)
    placed: list[tuple[tuple[int, float, float], TextLine]] = []
    for rank, angle in enumerate(_ANGLE_ORDER):
        for row in _cluster(buckets.get(angle, [])):
            centre = statistics.fmean(g.cross for g in row)
            for segment in _split(row):
                text = "".join(g.text for g in segment).strip()
                if not text:
                    continue
                solid = [g for g in segment if not g.text.isspace()] or segment  # 空白字符不撑大行框
                x0, x1 = min(g.x0 for g in solid), max(g.x1 for g in solid)
                top, bottom = min(g.top for g in solid), max(g.bottom for g in solid)
                bbox = [
                    round(_unit((v - origin) / scale), 4)
                    for v, origin, scale in ((x0, bx0, bw), (top, by0, bh), (x1, bx0, bw), (bottom, by0, bh))
                ]
                # 行（列）序：0°/270° 自上而下（自左而右）；180°/90° 的文字要转正后再读，方向相反
                placed.append(((rank, centre if angle in (0, 270) else -centre, segment[0].u0), TextLine(text, bbox)))
    placed.sort(key=lambda item: item[0])
    lines = [item[1] for item in placed]
    for n, line in enumerate(lines):
        line.index = n
    return lines


def _unit(v: float) -> float:
    return min(max(v, 0.0), 1.0)


def _glyph(ch: dict[str, Any]) -> _Glyph | None:
    text = str(ch.get("text") or "")
    try:
        x0, x1, top, bottom = (float(ch[k]) for k in ("x0", "x1", "top", "bottom"))
    except (KeyError, TypeError, ValueError):
        return None
    if not text or not all(math.isfinite(v) for v in (x0, x1, top, bottom)):
        return None
    angle = _char_angle(ch.get("matrix"))
    if angle in (90, 270):  # 侧排：90° 自上而下读，270° 自下而上读；阅读方向上的起止坐标统一成 u0 < u1
        size = max(abs(x1 - x0), 1e-3)
        u0, u1 = (top, bottom) if angle == 90 else (-bottom, -top)
        cross = (x0 + x1) / 2
    else:  # 横排：0° 从左到右，180° 从右到左
        size = max(abs(bottom - top), 1e-3)
        u0, u1 = (x0, x1) if angle == 0 else (-x1, -x0)
        cross = (top + bottom) / 2
    return _Glyph(text, cross, size, u0, u1, x0, x1, top, bottom, angle)


def _char_angle(matrix: Any) -> int:
    """由字符变换矩阵求书写方向（显示坐标下顺时针角度 0/90/180/270）；非正向取最近的 90° 倍数。"""
    try:
        a, b = float(matrix[0]), float(matrix[1])
    except (TypeError, ValueError, IndexError):
        return 0
    if a == 0 and b == 0:
        return 0
    degrees = math.degrees(math.atan2(-b, a))  # pdfminer 的 y 轴向上，取负换成屏幕坐标
    return int(round(degrees / 90.0)) * 90 % 360


def _cluster(glyphs: list[_Glyph]) -> list[list[_Glyph]]:
    """按中心坐标聚成行（列）：与当前行中心相差不超过 ROW_TOLERANCE × 较大字号则归入该行。"""
    ordered = sorted(glyphs, key=lambda g: (g.cross, g.u0))
    rows: list[list[_Glyph]] = []
    sums: list[float] = []  # 各行中心坐标之和（中心 = 和 / 个数）
    sizes: list[float] = []  # 各行最大字号
    for g in ordered:
        if rows and abs(g.cross - sums[-1] / len(rows[-1])) <= ROW_TOLERANCE * max(g.size, sizes[-1]):
            rows[-1].append(g)
            sums[-1] += g.cross
            sizes[-1] = max(sizes[-1], g.size)
        else:
            rows.append([g])
            sums.append(g.cross)
            sizes.append(g.size)
    return rows


def _split(row: list[_Glyph]) -> list[list[_Glyph]]:
    """行内按阅读方向排序，并在间距（算上中间的空白字符）超过 SPLIT_GAP_EM 倍字号处拆开。"""
    segments: list[list[_Glyph]] = [[]]
    last: _Glyph | None = None  # 当前段最后一个非空白字符
    pending: list[_Glyph] = []  # 尚未归段的空白字符
    for glyph in sorted(row, key=lambda g: g.u0):
        if glyph.text.isspace():
            pending.append(glyph)
            continue
        if last is not None and glyph.u0 - last.u1 > SPLIT_GAP_EM * max(glyph.size, last.size):
            segments.append([])
            pending = []
        segments[-1].extend(pending)
        pending = []
        segments[-1].append(glyph)
        last = glyph
    return [segment for segment in segments if segment]


# ---- 渲染 ----


def render_page(path: str | Path, page_index: int, *, dpi: int = DEFAULT_DPI) -> np.ndarray:
    """渲染单页为 BGR 数组（page_index 从 1 开始）。"""
    with _open_pdfium(Path(path)) as doc:
        return _render(doc, page_index, dpi)


def render_pages(
    path: str | Path,
    out_dir: str | Path,
    *,
    dpi: int = 150,
    indices: Sequence[int] | None = None,
    prefix: str = "page",
) -> list[Path]:
    """渲染页面为 JPEG 文件（{prefix}_001.jpg …），返回路径列表；indices 为空时渲染全部页。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    with _open_pdfium(Path(path)) as doc:
        wanted = range(1, len(doc) + 1) if indices is None else sorted({int(i) for i in indices})
        for index in wanted:
            image = _render(doc, index, dpi)
            out = out_dir / f"{prefix}_{index:03d}.jpg"
            Image.fromarray(np.ascontiguousarray(image[:, :, ::-1])).save(out, "JPEG", quality=JPEG_QUALITY)
            paths.append(out)
    return paths


def _render(doc: pdfium.PdfDocument, page_index: int, dpi: int) -> np.ndarray:
    if not 1 <= page_index <= len(doc):
        raise IndexError(f"页码超出范围：{page_index}（共 {len(doc)} 页）")
    page = doc[page_index - 1]
    try:
        bitmap = page.render(scale=dpi / 72.0)
        try:
            pixels = np.array(bitmap.to_numpy(), dtype=np.uint8, copy=True)  # 位图关闭后视图失效，先复制
        finally:
            bitmap.close()
    finally:
        page.close()
    if pixels.ndim == 2:
        return np.repeat(pixels[:, :, None], 3, axis=2)
    return np.ascontiguousarray(pixels[:, :, :3])  # pdfium 输出 BGR（可能带 x/A 第四通道）


# ---- 可选增强：文字层抽样比对 ----


def verify_text_layer(page_image: np.ndarray, lines: Sequence[TextLine], ocr_backend: Any, *, sample: int = 5) -> float | None:
    """抽样比对：整页做一次 OCR，取若干文字行所在行的区域，与落在该区域内的 OCR 结果计算字符相似度，返回平均相似度。

    没有可比对的行、OCR 无结果或未提供后端时返回 None。（可选增强，调用方决定是否使用）
    """
    if ocr_backend is None or not isinstance(page_image, np.ndarray) or page_image.ndim != 3:
        return None
    height, width = float(page_image.shape[0]), float(page_image.shape[1])
    rows = _cluster(_row_glyphs(lines, width, height))
    if not rows:
        return None
    count = max(int(sample), 1)
    picked = rows[:: max(1, len(rows) // count)][:count]  # 均匀抽样
    ocr_lines = ocr_backend.recognize(page_image)
    if not ocr_lines:
        return None
    scores: list[float] = []
    for row in picked:
        top, bottom = min(g.top for g in row), max(g.bottom for g in row)
        pad = 0.5 * max(bottom - top, 1e-6)  # 行上下各放宽半个行高，容纳 OCR 偏大的框
        inside = [line for line in ocr_lines if top - pad <= (line.bbox[1] + line.bbox[3]) / 2 * height <= bottom + pad]
        ocr_text = _squash("".join(line.text for line in sorted(inside, key=lambda line: line.bbox[0])))
        reference = _squash("".join(g.text for g in sorted(row, key=lambda g: g.u0)))
        scores.append(difflib.SequenceMatcher(None, reference, ocr_text, autojunk=False).ratio())
    return statistics.fmean(scores)


def _row_glyphs(lines: Sequence[TextLine], width: float, height: float) -> list[_Glyph]:
    """把横排文字行换算成像素坐标的行归并单元（过短的行和竖排的行不参与比对）。"""
    glyphs: list[_Glyph] = []
    for line in lines:
        x1, y1, x2, y2 = line.bbox
        if len("".join(line.text.split())) < MIN_VERIFY_CHARS or (y2 - y1) * height > (x2 - x1) * width:
            continue
        glyphs.append(
            _Glyph(line.text, (y1 + y2) / 2 * height, max((y2 - y1) * height, 1e-6), x1 * width, x2 * width,
                   x1 * width, x2 * width, y1 * height, y2 * height)
        )
    return glyphs


def _squash(text: str) -> str:
    """比对前统一：全半角归一、去掉全部空白。"""
    return "".join(unicodedata.normalize("NFKC", text).split())


__all__ = [
    "TextLine",
    "PageInfo",
    "PdfInfo",
    "inspect_pdf",
    "extract_text",
    "render_page",
    "render_pages",
    "diagnose",
    "verify_text_layer",
    "lines_from_chars",
    "judge_text_layer",
    "text_stats",
    "cjk_ratio",
    "garbled_ratio",
    "is_cjk_char",
    "is_garbled_char",
]
