"""PDF 导入解析（FR-06/FR-08）：逐页判断文字层是否有效，选择“文本层直接提取”或“转 OCR”，并渲染页面图。

- inspect_pdf：每页统计字符数、中文占比、乱码占比，判定状态（ok / none / garbled / low）与解析管线；
  加密、损坏、空文件、非 PDF 给出中文失败原因。
- extract_text：只对 status == "ok" 的页直接提取文字行（不经 OCR），其余页返回空列表。
- render_page / render_pages：PyMuPDF（MuPDF）渲染为 BGR 数组 / JPEG 文件；无法导入 PyMuPDF 时回退到 pypdfium2。
  HIS 导出的 PDF 常引用未内嵌的中文字体（SimSun 等）+ Identity-H 编码：预览时统一将这类未内嵌中文字体临时替换为
  内嵌仿宋（FangSong）后再用 pdfium 渲染，汉字为仿宋、英文/数字沿用仿宋自带字形，避免缺字、乱码与 LOA 等字母重叠；
  找不到仿宋字体文件或替换失败时回退到 MuPDF 自带 CJK 回退字体，保证仍可显示中文。
- verify_text_layer：可选增强，抽样比对文字层与 OCR 结果的字符相似度。
坐标统一为归一化 bbox [x1, y1, x2, y2]（0..1，原点左上），已按 /Rotate 与 CropBox 换算到显示页面。
阈值均为临时值，待真实 HIS 样本到位后校准。
"""

from __future__ import annotations

import difflib
import math
import os
import re
import statistics
import struct
import sys
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pdfplumber
import pypdfium2 as pdfium
from PIL import Image
from pypdfium2 import raw as pdfium_raw

from .tempsheet import extract_temperature_sheet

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
SPACE_GAP_EM = 0.32  # 同一段内相邻可见字符间距超过该倍字号时补一个空格（被丢弃的叠印空格留下的间距）
SPACE_OVERLAP_RATIO = 0.25  # 空白占位与可见字符重叠超过其宽度该比例时视为叠印占位并丢弃
MIN_VERIFY_CHARS = 4  # 比对文字层时忽略过短的行
DEFAULT_DPI = 200
JPEG_QUALITY = 90

CHECKED_MARK = "√"
UNCHECKED_MARK = "□"
_MIN_CHECKBOXES = 8  # 一页内至少这么多方框才按勾选表单处理，避免把普通小方格当成选项框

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
                result[index - 1] = lines_from_chars(page_chars(page), _display_box(page))
            except Exception:
                continue
            finally:
                page.close()
    return result


def page_chars(page: Any) -> list[dict[str, Any]]:
    """返回页面字符；对核查表类勾选表单，把方框还原成紧贴选项前的“√/□”字符。

    HIS 有两种导出：勾是文字“√”（字号大、会叠到相邻字上），或勾是一张小图片（文字层完全看不到）。
    方框本身都是矢量矩形，因此以方框为准判断框内有没有勾，未勾选的也写成“□”，
    这样“漏勾”与“勾选在否”都能从文本中分辨。
    """
    chars = list(page.chars)
    boxes: list[tuple[float, float, float, float]] = []
    for rect in page.rects:
        x0, top, x1, bottom = (float(rect[k]) for k in ("x0", "top", "x1", "bottom"))
        w, h = x1 - x0, bottom - top
        if not (7 <= w <= 16 and abs(w - h) <= 2.5 and x0 >= 0 and top >= 0 and x1 <= page.width and bottom <= page.height):
            continue
        if any(abs(x0 - b[0]) < 2 and abs(top - b[1]) < 2 for b in boxes):
            continue
        boxes.append((x0, top, x1, bottom))
    if len(boxes) < _MIN_CHECKBOXES:
        return chars

    def owner(cx: float, cy: float) -> int | None:
        hits = [
            (abs(cx - (b[0] + b[2]) / 2) + abs(cy - (b[1] + b[3]) / 2), i)
            for i, b in enumerate(boxes)
            if b[0] - 3 <= cx <= b[2] + 3 and b[1] - 4 <= cy <= b[3] + 4
        ]
        return min(hits)[1] if hits else None

    checked: set[int] = set()
    out: list[dict[str, Any]] = []
    for c in chars:
        if str(c.get("text") or "") in ("√", "✓", "✔", "☑"):
            idx = owner((float(c["x0"]) + float(c["x1"])) / 2, (float(c["top"]) + float(c["bottom"])) / 2)
            if idx is not None:
                checked.add(idx)
                continue
        out.append(c)
    for im in page.images:
        w, h = float(im["x1"]) - float(im["x0"]), float(im["bottom"]) - float(im["top"])
        if 4 <= w <= 14 and 4 <= h <= 14:
            idx = owner((float(im["x0"]) + float(im["x1"])) / 2, (float(im["top"]) + float(im["bottom"])) / 2)
            if idx is not None:
                checked.add(idx)
    if not checked:
        # 框内一个勾都认不出来时，无法区分“全部漏勾”与“勾用了未知画法”，保持原文，不臆造空框
        return chars
    solid = [c for c in out if str(c.get("text") or "").strip()]
    for i, (x0, top, x1, bottom) in enumerate(boxes):
        cy = (top + bottom) / 2
        # 与右侧选项文字对齐到同一行，避免方框略高/略低时被拆成单独一行
        right = [
            c for c in solid
            if x0 + 2 <= (float(c["x0"]) + float(c["x1"])) / 2 <= x1 + 30
            and abs((float(c["top"]) + float(c["bottom"])) / 2 - cy) <= 7
        ]
        if right:
            first = min(right, key=lambda c: float(c["x0"]))
            top, bottom = float(first["top"]), float(first["bottom"])
            x1 = min(x1, float(first["x0"]) - 0.1)
            x0 = min(x0, x1 - 6.0)
        out.append({
            "text": CHECKED_MARK if i in checked else UNCHECKED_MARK,
            "x0": x0, "x1": x1, "top": top, "bottom": bottom, "size": bottom - top, "matrix": None,
        })
    return out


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
                text = _segment_text(segment)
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
    """行内按阅读方向排序，并在间距（算上中间的空白字符）超过 SPLIT_GAP_EM 倍字号处拆开。

    HIS 导出的 PDF 常用一长串空格充当填写下划线，真实文字又叠印在这些空格上；
    与可见字符明显重叠的空白占位会被丢弃，否则会得到“2 0 2 6 - 1 2”这类被拆散的内容。
    """
    ordered = sorted(row, key=lambda g: g.u0)
    visible = [g for g in ordered if not g.text.isspace()]
    used: list[_Glyph] = []
    for glyph in ordered:
        if glyph.text.isspace():
            width = max(glyph.u1 - glyph.u0, 1e-6)
            overlap = 0.0
            for v in visible:
                if v.u1 <= glyph.u0:
                    continue
                if v.u0 >= glyph.u1:
                    break
                overlap = max(overlap, min(glyph.u1, v.u1) - max(glyph.u0, v.u0))
            if overlap > SPACE_OVERLAP_RATIO * width:
                continue
        used.append(glyph)
    segments: list[list[_Glyph]] = [[]]
    last: _Glyph | None = None  # 当前段最后一个非空白字符
    pending: list[_Glyph] = []  # 尚未归段的空白字符
    for glyph in used:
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


def _segment_text(segment: list[_Glyph]) -> str:
    """拼接同段字符；被丢弃的叠印空格留下的间距超过 SPACE_GAP_EM 倍字号时补回一个空格。"""
    parts: list[str] = []
    prev: _Glyph | None = None
    for glyph in segment:
        if glyph.text.isspace():
            parts.append(" ")
            prev = glyph
            continue
        if prev is not None and not prev.text.isspace() and glyph.u0 - prev.u1 > SPACE_GAP_EM * max(glyph.size, prev.size):
            parts.append(" ")
        parts.append(glyph.text)
        prev = glyph
    return "".join(parts).strip()


# ---- 表格转 Markdown（GFM 管道表格）----


def _markdown_cell(value: Any, *, header: bool = False) -> str:
    """规范化单元格文本：合并换行/空白，转义竖线与反斜杠；表头去掉汉字间多余空格。"""
    text = str(value if value is not None else "")
    text = re.sub(r"\s+", " ", text.replace("\r", " ").replace("\n", " ")).strip()
    if header:
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff（(])", "", text)
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _norm_label(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else ""))


_FORM_VALUE_WORDS = {
    "女", "男", "产科", "产房", "低危", "中危", "高危", "无", "有", "是", "否", "未破", "已破", "清",
    "不详", "正常", "已自解小便", "舒适体位", "自主体位", "半卧位", "平卧位", "单胎", "多胎", "初产妇", "经产妇",
}
_FORM_LABEL_SUFFIXES = (
    "时间", "日期", "体重", "评分", "评估", "名称", "方式", "位置", "记录", "措施", "次数", "量", "号",
    "年龄", "性别", "姓名", "科室", "科别", "床号", "体温", "脉搏", "呼吸", "血压", "显示", "开始", "结束",
    "疼痛", "胎次", "孕产次", "预产期", "胎位", "诊断", "确认", "心率", "血氧", "神志", "程度", "颜色", "性状",
    "级别", "反应", "结论", "结果", "效果", "情况", "长度", "重量", "形状", "附着", "绕颈", "窒息", "术", "式",
)
_FORM_LABEL_EXACT = {
    "姓名", "性别", "年龄", "科室", "科别", "床号", "住院号", "病案号", "日期", "时间", "备注", "诊断", "签名",
    "体温", "脉搏", "呼吸", "血压", "血糖", "体重", "身高", "胎位", "胎心", "宫缩", "先露", "神志", "评分",
}


def _looks_like_form_label(text: str) -> bool:
    t = str(text or "").strip()
    if not t or len(t) > 12 or t in _FORM_VALUE_WORDS:
        return False
    if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z()（）%℃/0-9.]+", t):
        return False
    if re.search(r"\d", t):
        # 允许“无痛后30min”“产后2h疼痛”这类带数字的字段标签，不把日期/数值当标签
        return bool(re.fullmatch(r"[\u4e00-\u9fff]{2,6}\d{1,3}(?:min|h|小时|分钟|分|天)[\u4e00-\u9fff]{0,4}", t))
    base = re.sub(r"[\(（][^\)）]{1,8}[\)）]$", "", t)
    if base != t:
        return base in _FORM_LABEL_EXACT or base.endswith(_FORM_LABEL_SUFFIXES)
    if t in _FORM_LABEL_EXACT or t.endswith(_FORM_LABEL_SUFFIXES):
        return True
    return False


def _format_form_row(parts: Sequence[str]) -> str:
    """把同一视觉行的表单片段按“标签：值”配对输出，保留空值占位，避免值/标签分离。"""
    clean = [str(p or "").strip() for p in parts if str(p or "").strip()]
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    out: list[str] = []
    i = 0
    while i < len(clean):
        cur = clean[i]
        if _looks_like_form_label(cur):
            if i + 1 >= len(clean):
                out.append(f"{cur}：（空）")
                i += 1
                continue
            nxt = clean[i + 1]
            if _looks_like_form_label(nxt):
                out.append(f"{cur}：（空）")
                i += 1
                continue
            out.append(f"{cur}：{nxt}")
            i += 2
            continue
        out.append(cur)
        i += 1
    return "  ".join(out)


def join_wrapped_date(value: Any) -> str:
    """还原被窄日期列折行的日期：“2026.1 2.23” → “2026.12.23”。

    只处理去掉空白后恰好是一个合法完整日期的单元格；“2026-12-20 13:04”等日期时间不受影响。
    """
    text = str(value if value is not None else "").strip()
    if not re.search(r"\s", text):
        return text
    compact = re.sub(r"\s+", "", text)
    m = re.fullmatch(r"(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})", compact)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return compact
    return text


def table_rows_to_markdown(rows: Sequence[Sequence[Any]]) -> str:
    """把 pdfplumber 的表格行列表转成 GFM Markdown 表格。

    - 表头优先取含“日期/时间”列名的那一行，并合并紧随其后的多行表头/分组表头；
    - 表头之前的表单字段行保留为表格上方的说明文字；
    - 无时间戳且只有一个非空单元格的续行并入上一数据行（还原表格中折行的备注/病情记录）。
    """
    raw_rows = [list(row) for row in rows or [] if row is not None]
    raw_rows = [r for r in raw_rows if any(str(c if c is not None else "").strip() for c in r)]
    if len(raw_rows) < 2:
        return ""
    width = max(len(r) for r in raw_rows)
    if width < 2 or width > 24:  # 超过 24 列多为体温单等图表网格，不转表格，保留原文本
        return ""
    header_start = -1
    for i, r in enumerate(raw_rows[:12]):
        labels = [_norm_label(c) for c in r]
        if sum(1 for x in labels if x) < 2:
            continue
        if any(x in ("日期", "时间", "序号") for x in labels):
            header_start = i
            break
    if header_start < 0:
        # 整页被外框识别成一张大表时，真正的表头（如“产后时间/血压/心率…”）可能位于页面中后部：
        # 向下寻找“多个短标签 + 下一行有对应数据”的行作为表头，前面的表单字段行保留为表前文字。
        best_i, best_n = -1, 1
        for i in range(min(len(raw_rows) - 1, 40)):
            r = raw_rows[i]
            cells = [_norm_label(c) for c in r if str(c if c is not None else "").strip()]
            n = len(cells)
            if n <= best_n or n < 2:
                continue
            if any(len(cell) > 14 for cell in cells):
                continue
            if any(re.search(r"\d{4}\s*[-/.年]\s*\d{1,2}", cell) for cell in cells):
                continue
            nxt = raw_rows[i + 1]
            if sum(1 for c in nxt if str(c if c is not None else "").strip()) < 2:
                continue
            best_i, best_n = i, n
        if best_i < 0:
            return ""
        header_start = best_i
    first_labels = [_norm_label(c) for c in raw_rows[header_start]]
    dt_cols = {j for j, x in enumerate(first_labels) if x in ("日期", "时间")}
    header_end = header_start
    if dt_cols:
        for i in range(header_start + 1, min(header_start + 3, len(raw_rows))):
            r = raw_rows[i]
            labels = [_norm_label(c) for c in r]
            if sum(1 for x in labels if x) < 2:
                break
            if any(str(r[j] if j < len(r) and r[j] is not None else "").strip() for j in dt_cols):
                break
            header_end = i
    header_rows = raw_rows[header_start:header_end + 1]

    # 记录各列在原始表头行中是否有自身文字（用于区分真实表头列与合并单元格右填出来的空尾列）
    raw_has_header = [
        any(str(hrow[j] if j < len(hrow) and hrow[j] is not None else "").strip() for hrow in header_rows)
        for j in range(width)
    ]

    # 第一行表头把跨列合并单元格的文字向右填充，再与后续子表头逐列合并
    first_row = header_rows[0]
    first_filled = [str(first_row[j] if j < len(first_row) and first_row[j] is not None else "").strip() for j in range(width)]
    last = ""
    for j in range(width):
        if first_filled[j]:
            last = first_filled[j]
        elif last:
            first_filled[j] = last
    headers: list[str] = []
    for j in range(width):
        parts: list[str] = []
        for h_idx, hrow in enumerate(header_rows):
            val = first_filled[j] if h_idx == 0 else str(hrow[j] if j < len(hrow) and hrow[j] is not None else "").strip()
            cleaned = _markdown_cell(val, header=True)
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
        headers.append("-".join(parts))

    caption_lines: list[str] = []
    for r in raw_rows[:header_start]:
        cells = [_markdown_cell(c) for c in r[:width] if _markdown_cell(c)]
        label = _format_form_row(cells)
        if label:
            caption_lines.append(label)

    dt_idx = [j for j, h in enumerate(headers) if any(part.strip() in ("日期", "时间", "日期时间") for part in h.split("-"))]
    data_rows: list[list[str]] = []
    prev: list[str] | None = None
    for r in raw_rows[header_end + 1:]:
        row = [str(r[j] if j < len(r) and r[j] is not None else "").strip() for j in range(width)]
        for j in dt_idx:
            row[j] = join_wrapped_date(row[j])
        if not any(row):
            continue
        nonempty = [j for j, v in enumerate(row) if v]
        has_dt = any(row[j] for j in dt_idx) if dt_idx else False
        if prev is not None and dt_idx and not has_dt and len(nonempty) == 1 and nonempty[0] not in dt_idx:
            j = nonempty[0]
            prev[j] = f"{prev[j]} {row[j]}".strip() if prev[j] else row[j]
            continue
        data_rows.append(row)
        prev = row
    if not data_rows:
        return ""

    last_col = 0
    for j in range(width - 1, -1, -1):
        if raw_has_header[j] or any(str(row[j] if j < len(row) else "").strip() for row in data_rows):
            last_col = j
            break
    width = last_col + 1
    if width < 2:
        return ""
    # 保留所有具有真实表头或包含数据的列（整列漏填的真实字段不得删除，否则模型无法区分“表单无此列”与“整列漏填”）；
    # 仅剔除既无原始表头文字又无任何数据的纯网格空白列。
    keep_cols = [
        j for j in range(width)
        if raw_has_header[j] or any(str(row[j] if j < len(row) else "").strip() for row in data_rows)
    ]
    if len(keep_cols) < 2:
        keep_cols = list(range(width))
    headers = [headers[j] or f"列{j + 1}" for j in keep_cols]
    data_rows = [[row[j] if j < len(row) else "" for j in keep_cols] for row in data_rows]
    width = len(keep_cols)
    lines = list(caption_lines)
    # 注意：不得把解析器合成的“本页全空列”提示句写进原文文本层，真实空列通过保留原表头与空单元格忠实呈现。
    # 紧凑管道表格（单元格两侧不加空格），可显著减少 13~14 列稀疏 HIS 表格的字符量
    lines.append("|" + "|".join(headers) + "|")
    lines.append("|" + "|".join("---" for _ in range(width)) + "|")
    for row in data_rows:
        cells = [_markdown_cell(row[j] if j < len(row) else "") for j in range(width)]
        lines.append("|" + "|".join(c or " " for c in cells) + "|")
    return "\n".join(lines)


def _is_cjk_letter(ch: str) -> bool:
    cp = ord(ch)
    return 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0xF900 <= cp <= 0xFAFF


def _cell_text(chars: Sequence[dict[str, Any]], bbox: Sequence[float]) -> str:
    """取落在单元格内的字符并按行合并，避免 pdfplumber 把叠印空格保留成“2 0 2 6”这类拆散文本。"""
    x0, top, x1, bottom = (float(v) for v in bbox)
    inside = [
        c
        for c in chars
        if x0 - 0.5 <= (float(c["x0"]) + float(c["x1"])) / 2 <= x1 + 0.5
        and top - 0.5 <= (float(c["top"]) + float(c["bottom"])) / 2 <= bottom + 0.5
    ]
    if not inside:
        return ""
    lines = lines_from_chars(inside, (x0, top, x1, bottom))
    # 先按行分组：同一行内被大空格拆开的片段属于不同字段，上下相邻的行可能是折行或分栏字段
    rows: list[tuple[float, list[str]]] = []
    for line in lines:
        part = line.text.strip()
        if not part:
            continue
        line_top = float(line.bbox[1]) if line.bbox else 0.0
        if rows and abs(line_top - rows[-1][0]) <= 0.01:
            rows[-1][1].append(part)
        else:
            rows.append((line_top, [part]))
    text = ""
    prev_multi = False
    for _, parts in rows:
        row_text = parts[0]
        for part in parts[1:]:
            # 同一行内：单字相邻（如“全 身”分散对齐）直接拼接，其余字段间补空格
            if len(parts[parts.index(part) - 1]) == 1 and len(part) == 1 and _is_cjk_letter(row_text[-1]) and _is_cjk_letter(part[0]):
                row_text += part
            else:
                row_text += " " + part
        multi_field = len(parts) > 1 and not all(len(p) == 1 for p in parts)
        if not text:
            text = row_text
        elif prev_multi:
            # 上一行是多个并排字段：下一行属于新字段，补空格分隔
            text += " " + row_text
        elif _is_cjk_letter(text[-1]) and _is_cjk_letter(row_text[0]) and len(text) >= 4 and len(row_text) >= 2:
            # 长句折行（如“妊娠合并高血”+“压、…”）：两侧都是汉字且不是“是/否”这类单字选项时直接拼接
            text += row_text
        else:
            text += " " + row_text
        prev_multi = multi_field
    return text


def _table_rows_from_chars(table: Any, page_chars: Sequence[dict[str, Any]]) -> list[list[str | None]]:
    """按表格单元格框从页面字符重建每行文本（合并单元格的从属格返回 None）。"""
    tx0, ty0, tx1, ty1 = (float(v) for v in table.bbox)
    table_chars = [
        c
        for c in page_chars
        if tx0 - 0.5 <= (float(c["x0"]) + float(c["x1"])) / 2 <= tx1 + 0.5
        and ty0 - 0.5 <= (float(c["top"]) + float(c["bottom"])) / 2 <= ty1 + 0.5
    ]
    rows: list[list[str | None]] = []
    for row in table.rows:
        cells: list[str | None] = []
        for bbox in row.cells:
            cells.append(_cell_text(table_chars, bbox) if bbox else None)
        rows.append(cells)
    return rows


_GLUED_GRAVIDA_RE = re.compile(r"(G\s?\d{1,2}\s?P\s?\d{1,2}\s?A\s?\d{1,2}\s?L\s?\d)(?=\d{1,2}[.、．][\u4e00-\u9fff])")


def split_glued_gravida(text: str) -> str:
    """“G2P0A1L03.妊娠合并糖尿病”是“L0”与诊断序号“3.”粘连，补出空格，避免被读成 L03。"""
    return _GLUED_GRAVIDA_RE.sub(r"\1 ", text)


def pages_to_markdown(
    path: str | Path, lines_by_page: Sequence[Sequence[TextLine]], *, admission: Any = None,
) -> tuple[list[str], int]:
    """把每页文字行转为 Markdown：识别出的表格输出为 GFM 管道表格，表格外文字保持原顺序。

    返回 (每页 Markdown 文本列表, 识别到的表格总数)。没有识别到表格的页面保持逐行纯文本。
    """
    path = Path(path)
    out, total_tables = _pages_to_markdown(path, lines_by_page, admission=admission)
    return [split_glued_gravida(text) for text in out], total_tables


def _pages_to_markdown(
    path: Path, lines_by_page: Sequence[Sequence[TextLine]], *, admission: Any = None,
) -> tuple[list[str], int]:
    out = ["\n".join(line.text for line in lines) for lines in lines_by_page]
    total_tables = 0
    if not any(lines_by_page):
        return out, 0
    with _plumber(path) as (pdf, _error):
        if pdf is None:
            return out, 0
        for page_index, lines in enumerate(lines_by_page, start=1):
            if not lines or page_index > len(pdf.pages):
                continue
            page = pdf.pages[page_index - 1]
            try:
                sheet = None
                try:
                    sheet = extract_temperature_sheet(page, admission=admission)
                except Exception:  # 版面与预期不符时保留原文本，不影响导入
                    sheet = None
                if sheet is not None:
                    out[page_index - 1] = sheet.to_markdown()
                    total_tables += 1
                    continue
                chars = page_chars(page)
                bx0, by0, bx1, by1 = _display_box(page)
                bw, bh = max(bx1 - bx0, 1e-6), max(by1 - by0, 1e-6)
                tables: list[tuple[tuple[float, float, float, float], str]] = []
                try:
                    found = page.find_tables()
                except Exception:
                    found = []
                for table in found:
                    try:
                        tbox = tuple(float(v) for v in table.bbox)
                        md = ""
                        try:
                            md = table_rows_to_markdown(_table_rows_from_chars(table, chars))
                        except Exception:
                            md = ""
                        if not md:
                            md = table_rows_to_markdown(table.extract())
                    except Exception:
                        continue
                    if md:
                        tables.append((tbox, md))  # type: ignore[arg-type]
                if not tables:
                    continue

                free: list[TextLine] = []
                for line in lines:
                    x1, y1, x2, y2 = line.bbox
                    cx = bx0 + ((x1 + x2) / 2) * bw
                    cy = by0 + ((y1 + y2) / 2) * bh
                    if not any(tx0 - 2 <= cx <= tx1 + 2 and ty0 - 2 <= cy <= ty1 + 2 for (tx0, ty0, tx1, ty1), _ in tables):
                        free.append(line)
                # 按视觉行聚类（同一行标签/值的基线常相差 0.5~1pt，不能按精确 y 排序，否则会把值排到标签前面），
                # 行内再按 x 从左到右排列并配对成“标签：值”。
                free_items: list[tuple[float, float, str, int]] = []
                for seq, line in enumerate(free):
                    x1, y1, x2, y2 = line.bbox
                    abs_x = bx0 + x1 * bw
                    abs_y = by0 + ((y1 + y2) / 2) * bh
                    free_items.append((abs_y, abs_x, line.text, seq))
                free_items.sort(key=lambda it: (it[0], it[1], it[3]))
                clusters: list[list[tuple[float, float, str, int]]] = []
                for it in free_items:
                    if clusters and abs(it[0] - clusters[-1][0][0]) <= 3.0:
                        clusters[-1].append(it)
                    else:
                        clusters.append([it])
                items: list[tuple[float, int, str]] = []
                offset = len(free) + 1000
                for cidx, cluster in enumerate(clusters):
                    cluster_sorted = sorted(cluster, key=lambda it: (it[1], it[3]))
                    row_text = _format_form_row([it[2] for it in cluster_sorted])
                    if row_text:
                        items.append((min(it[0] for it in cluster), offset + cidx, row_text))
                for k, (tbox, md) in enumerate(tables):
                    items.append((tbox[1], offset + k, md))
                items.sort(key=lambda item: (item[0], item[1]))
                parts: list[str] = []
                for _, _, value in items:
                    if "\n" in value and "\n|" in value and "|---" in value:
                        if parts and parts[-1] != "":
                            parts.append("")
                        parts.append(value)
                        parts.append("")
                    else:
                        parts.append(value)
                text = "\n".join(parts).strip()
                if text:
                    out[page_index - 1] = text
                    total_tables += len(tables)
            except Exception:
                continue
            finally:
                try:
                    page.close()
                except Exception:
                    pass
    return out, total_tables


# ---- 渲染 ----

FANGSONG_FONT_ENV = "CHART_PROOF_V8_FANGSONG_FONT"
_FANGSONG_FONT_NAMES = ("simfang.ttf", "FangSong.ttf", "fangsong.ttf", "FangSong_GB2312.ttf", "STFANGSO.TTF")
_NON_EMBEDDED_CJK_RE = re.compile(
    r"simsun|nsimsun|song|宋体|kaiti|楷体|fangsong|仿宋|simhei|黑体|yahei|微软雅黑|dengxian|等线|stsong|stkaiti|stfangsong",
    re.IGNORECASE,
)


def fangsong_font_path() -> Path | None:
    """定位仿宋字体文件：环境变量 → 系统字体目录 → 仓库根目录 fonts/。找不到时返回 None（走原有回退渲染）。"""
    candidates: list[Path] = []
    env_path = (os.environ.get(FANGSONG_FONT_ENV) or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    if sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        candidates.extend([Path(windir) / "Fonts" / "simfang.ttf", Path(windir) / "Fonts" / "STFANGSO.TTF"])
    else:
        home = Path.home()
        font_dirs = [home / ".local" / "share" / "fonts", home / ".fonts", Path("/usr/share/fonts"), Path("/usr/local/share/fonts")]
        candidates.extend([d / name for d in font_dirs for name in _FANGSONG_FONT_NAMES])
        for d in font_dirs:
            try:
                if d.is_dir():
                    for name in _FANGSONG_FONT_NAMES:
                        candidates.extend(d.rglob(name))
            except OSError:
                continue
    candidates.append(Path(__file__).resolve().parents[2] / "fonts" / "simfang.ttf")
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size > 10000:
                return path
        except OSError:
            continue
    return None


# 仿宋没有的符号用字形相近、仿宋自带的字符代替，否则预览显示成空心方框（体温单的体温符号 ✘ 即如此）
_GLYPH_FALLBACKS = {0x2718: 0x00D7, 0x2717: 0x00D7, 0x2715: 0x00D7, 0x2716: 0x00D7, 0x2713: 0x221A, 0x2714: 0x221A, 0x2611: 0x221A}


def _parse_ttf_font(data: bytes) -> tuple[dict[int, int], dict[str, Any]]:
    """轻量解析 TrueType（cmap Unicode→GID 与基础度量），仅用于预览时内嵌仿宋，不依赖 fontTools。"""
    if len(data) < 12 or data[:4] not in (b"\x00\x01\x00\x00", b"true"):
        raise ValueError("不是 TrueType 字体")
    num_tables = struct.unpack(">H", data[4:6])[0]
    tables: dict[str, tuple[int, int]] = {}
    for i in range(num_tables):
        off = 12 + i * 16
        tag = data[off : off + 4].decode("latin1")
        offset, length = struct.unpack(">II", data[off + 8 : off + 16])
        tables[tag] = (offset, length)
    if "head" not in tables or "hhea" not in tables or "cmap" not in tables:
        raise ValueError("字体缺少必要表")
    head = tables["head"][0]
    units = struct.unpack(">H", data[head + 18 : head + 20])[0] or 1000
    xmin, ymin, xmax, ymax = struct.unpack(">hhhh", data[head + 36 : head + 44])
    hhea = tables["hhea"][0]
    ascent, descent = struct.unpack(">hh", data[hhea + 4 : hhea + 8])
    cmap_off = tables["cmap"][0]
    count = struct.unpack(">H", data[cmap_off + 2 : cmap_off + 4])[0]
    subtables: list[tuple[int, int, int, int]] = []
    for i in range(count):
        rec = cmap_off + 4 + i * 8
        plat, enc, sub = struct.unpack(">HHI", data[rec : rec + 8])
        fmt = struct.unpack(">H", data[cmap_off + sub : cmap_off + sub + 2])[0]
        subtables.append((fmt, plat, enc, cmap_off + sub))
    if not subtables:
        raise ValueError("字体缺少 cmap 子表")
    # 优先 format 12 (Unicode 全表)，其次 format 4 (BMP)
    fmt, _plat, _enc, sub = min(subtables, key=lambda x: (0 if x[0] == 12 else (1 if x[0] == 4 else 9), 0 if x[1] == 3 else 1))
    mapping: dict[int, int] = {}
    if fmt == 12:
        groups = struct.unpack(">I", data[sub + 12 : sub + 16])[0]
        for i in range(groups):
            start, end, start_gid = struct.unpack(">III", data[sub + 16 + i * 12 : sub + 16 + i * 12 + 12])
            for cp in range(start, end + 1):
                mapping[cp] = start_gid + (cp - start)
    elif fmt == 4:
        seg_count = struct.unpack(">H", data[sub + 6 : sub + 8])[0] // 2
        end_off = sub + 14
        start_off = end_off + seg_count * 2 + 2
        delta_off = start_off + seg_count * 2
        range_off = delta_off + seg_count * 2
        for k in range(seg_count):
            end = struct.unpack(">H", data[end_off + k * 2 : end_off + k * 2 + 2])[0]
            start = struct.unpack(">H", data[start_off + k * 2 : start_off + k * 2 + 2])[0]
            if start == 0xFFFF:
                continue
            delta = struct.unpack(">h", data[delta_off + k * 2 : delta_off + k * 2 + 2])[0]
            rel = struct.unpack(">H", data[range_off + k * 2 : range_off + k * 2 + 2])[0]
            for cp in range(start, end + 1):
                if rel == 0:
                    gid = (cp + delta) & 0xFFFF
                else:
                    addr = range_off + k * 2 + rel + (cp - start) * 2
                    gid = struct.unpack(">H", data[addr : addr + 2])[0]
                    if gid:
                        gid = (gid + delta) & 0xFFFF
                if gid:
                    mapping[cp] = gid
    else:
        raise ValueError(f"不支持的 cmap 格式：{fmt}")

    def scaled(v: int) -> int:
        return round(v * 1000 / units)

    return mapping, {
        "ascent": scaled(ascent),
        "descent": scaled(descent),
        "bbox": [scaled(xmin), scaled(ymin), scaled(xmax), scaled(ymax)],
        "cap_height": scaled(ascent * 0.8),
    }


def _parse_tounicode_cmap(text: str) -> dict[int, str]:
    """解析 PDF ToUnicode CMap（bfchar / bfrange），返回 CID→Unicode 文本。"""
    out: dict[int, str] = {}

    def _decode(hexstr: str) -> str:
        try:
            return bytes.fromhex(hexstr).decode("utf-16-be")
        except ValueError:
            return ""

    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            decoded = _decode(dst)
            if decoded:
                out[int(src, 16)] = decoded
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for line in re.findall(r"<[0-9A-Fa-f]+>\s*<[0-9A-Fa-f]+>\s*(?:<[0-9A-Fa-f]+>|\[[^\]]*\])", block):
            m = re.match(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(.+)$", line, re.S)
            if not m:
                continue
            start, end = int(m.group(1), 16), int(m.group(2), 16)
            tail = m.group(3).strip()
            if tail.startswith("["):
                for idx, hexval in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", tail)):
                    decoded = _decode(hexval)
                    if decoded and start + idx <= end:
                        out[start + idx] = decoded
            else:
                hm = re.match(r"<([0-9A-Fa-f]+)>", tail)
                if hm:
                    try:
                        base = int(hm.group(1), 16)
                    except ValueError:
                        continue
                    for cp in range(start, end + 1):
                        try:
                            out[cp] = chr(base + (cp - start))
                        except ValueError:
                            continue
    return out


def _patch_nonembedded_simsun_fonts(doc: Any, ttf_bytes: bytes, gid_map: dict[int, int], metrics: dict[str, Any]) -> int:
    """把文档中未内嵌的中文 Type0 字体统一替换为内嵌仿宋（保持原 CID 与 /W 宽度），返回替换数量。"""
    patched = 0
    seen: set[int] = set()
    for page in doc:
        for info in page.get_fonts(full=True):
            xref, base, typ = int(info[0]), str(info[3]), str(info[2])
            if xref in seen:
                continue
            seen.add(xref)
            if typ != "Type0" or not _NON_EMBEDDED_CJK_RE.search(base):
                continue
            desc_m = re.search(r"(\d+) 0 R", doc.xref_get_key(xref, "DescendantFonts")[1])
            tu_m = re.search(r"(\d+) 0 R", doc.xref_get_key(xref, "ToUnicode")[1])
            if not desc_m or not tu_m:
                continue
            desc_xref = int(desc_m.group(1))
            fd_m = re.search(r"(\d+) 0 R", doc.xref_get_key(desc_xref, "FontDescriptor")[1])
            if not fd_m:
                continue
            fd_xref = int(fd_m.group(1))
            if any(doc.xref_get_key(fd_xref, key)[0] != "null" for key in ("FontFile", "FontFile2", "FontFile3")):
                continue
            try:
                cmap_text = doc.xref_stream(int(tu_m.group(1))).decode("latin-1", "ignore")
            except Exception:  # noqa: BLE001
                continue
            cid_unicode = _parse_tounicode_cmap(cmap_text)
            if not cid_unicode:
                continue
            max_cid = max(cid_unicode)
            if max_cid > 0xFFFF:
                continue
            cid_map = bytearray((max_cid + 1) * 2)
            mapped = 0
            for cid, uni_text in cid_unicode.items():
                if not uni_text:
                    continue
                code = ord(uni_text[0])
                gid = gid_map.get(code) or gid_map.get(_GLYPH_FALLBACKS.get(code, -1), 0)
                if gid:
                    struct.pack_into(">H", cid_map, cid * 2, min(gid, 0xFFFF))
                    mapped += 1
            if mapped == 0:
                continue
            font_xref = doc.get_new_xref()
            doc.update_object(font_xref, f"<< /Length1 {len(ttf_bytes)} >>")
            doc.update_stream(font_xref, ttf_bytes, compress=False)
            map_xref = doc.get_new_xref()
            doc.update_object(map_xref, "<<>>")
            doc.update_stream(map_xref, bytes(cid_map), compress=False)
            doc.xref_set_key(desc_xref, "CIDToGIDMap", f"{map_xref} 0 R")
            doc.xref_set_key(fd_xref, "FontFile2", f"{font_xref} 0 R")
            doc.xref_set_key(fd_xref, "FontName", "/FangSong")
            doc.xref_set_key(fd_xref, "Ascent", str(metrics["ascent"]))
            doc.xref_set_key(fd_xref, "Descent", str(metrics["descent"]))
            doc.xref_set_key(fd_xref, "CapHeight", str(metrics["cap_height"]))
            doc.xref_set_key(fd_xref, "FontBBox", "[" + " ".join(str(v) for v in metrics["bbox"]) + "]")
            patched += 1
    return patched


@lru_cache(maxsize=4)
def _fangsong_render_pdf(path_str: str, mtime_ns: int, size: int) -> bytes | None:
    """为含未内嵌中文字体的 PDF 生成临时替换仿宋的内存副本；不修改原 PDF。"""
    del mtime_ns, size  # 仅用于缓存键，源文件变化时自动失效
    try:
        import pymupdf
    except ImportError:
        return None
    font_path = fangsong_font_path()
    if font_path is None:
        return None
    try:
        ttf_bytes = font_path.read_bytes()
        gid_map, metrics = _parse_ttf_font(ttf_bytes)
    except Exception:  # noqa: BLE001
        return None
    if not gid_map:
        return None
    try:
        doc = pymupdf.open(path_str)
    except Exception:  # noqa: BLE001
        return None
    try:
        patched = _patch_nonembedded_simsun_fonts(doc, ttf_bytes, gid_map, metrics)
        if not patched:
            return None
        # 仅用于内存传给 pdfium 渲染，不做 deflate 压缩以缩短预览首次渲染耗时
        return doc.tobytes(garbage=3, deflate=False)
    except Exception:  # noqa: BLE001
        return None
    finally:
        doc.close()


def _fangsong_pdf_bytes(path: Path) -> bytes | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return _fangsong_render_pdf(str(path), st.st_mtime_ns, st.st_size)


def render_page(path: str | Path, page_index: int, *, dpi: int = DEFAULT_DPI) -> np.ndarray:
    """渲染单页为 BGR 数组（page_index 从 1 开始）。

    医院 HIS 导出的 PDF 常有未内嵌的中文字体（SimSun 等，Identity-H 编码），预览时统一将这类字体替换为内嵌仿宋
    （FangSong）后用 pdfium 渲染；找不到仿宋字体或替换失败时回退到 PyMuPDF（MuPDF）自带 CJK 回退字体。
    未安装 PyMuPDF 时回退到 pypdfium2。
    """
    path_obj = Path(path)
    fangsong_data = _fangsong_pdf_bytes(path_obj)
    if fangsong_data is not None:
        try:
            with pdfium.PdfDocument(fangsong_data) as doc:
                return _render(doc, page_index, dpi)
        except IndexError:
            raise
        except Exception:  # noqa: BLE001
            pass
    try:
        import pymupdf
    except ImportError:
        with _open_pdfium(path_obj) as doc:
            return _render(doc, page_index, dpi)
    with pymupdf.open(str(path_obj)) as doc:
        return _mupdf_render(doc, page_index, dpi)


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
    path_obj = Path(path)
    fangsong_data = _fangsong_pdf_bytes(path_obj)
    if fangsong_data is not None:
        try:
            with pdfium.PdfDocument(fangsong_data) as doc:
                wanted = range(1, len(doc) + 1) if indices is None else sorted({int(i) for i in indices})
                for index in wanted:
                    image = _render(doc, index, dpi)
                    out = out_dir / f"{prefix}_{index:03d}.jpg"
                    Image.fromarray(np.ascontiguousarray(image[:, :, ::-1])).save(out, "JPEG", quality=JPEG_QUALITY)
                    paths.append(out)
            return paths
        except IndexError:
            raise
        except Exception:  # noqa: BLE001
            paths = []
    try:
        import pymupdf
    except ImportError:
        pymupdf = None
    if pymupdf is not None:
        with pymupdf.open(str(path_obj)) as doc:
            wanted = range(1, len(doc) + 1) if indices is None else sorted({int(i) for i in indices})
            for index in wanted:
                image = _mupdf_render(doc, index, dpi)
                out = out_dir / f"{prefix}_{index:03d}.jpg"
                Image.fromarray(np.ascontiguousarray(image[:, :, ::-1])).save(out, "JPEG", quality=JPEG_QUALITY)
                paths.append(out)
        return paths
    with _open_pdfium(path_obj) as doc:
        wanted = range(1, len(doc) + 1) if indices is None else sorted({int(i) for i in indices})
        for index in wanted:
            image = _render(doc, index, dpi)
            out = out_dir / f"{prefix}_{index:03d}.jpg"
            Image.fromarray(np.ascontiguousarray(image[:, :, ::-1])).save(out, "JPEG", quality=JPEG_QUALITY)
            paths.append(out)
    return paths


def _mupdf_render(doc: Any, page_index: int, dpi: int) -> np.ndarray:
    """用已打开的 PyMuPDF 文档渲染单页为 BGR 数组（形状与 pdfium 渲染一致）。"""
    if not 1 <= page_index <= len(doc):
        raise IndexError(f"页码超出范围：{page_index}（共 {len(doc)} 页）")
    pix = doc[page_index - 1].get_pixmap(dpi=dpi)
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return np.ascontiguousarray(pixels[:, :, 2::-1])  # RGB(A) → BGR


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
    "table_rows_to_markdown",
    "pages_to_markdown",
    "judge_text_layer",
    "text_stats",
    "cjk_ratio",
    "garbled_ratio",
    "is_cjk_char",
    "is_garbled_char",
]
