"""模拟文书的页面版式（左上角原点、单位 pt）。

一页由若干绘图指令组成，用 reportlab 回放到 PDF；文字单元在摆放时登记“字段取值位置”（Tag），
模板（DocTemplate）由同一套版式在“探测模式”下生成，所以模板区域与生成的页面严格对应。

- 单元（cell）：带边框的小格，文字居中或左对齐；标签文字与取值分在两格，取值格里只有值。
- 勾选框、伪签名是真正的图形（不是印刷文字）；按行出现的勾选/签名用“锚点文字＋偏移”定位。
- 伪签名：按人名做种子的随机连笔曲线，同一人处处相同，不同人明显不同。
坐标换算：归一化 bbox = [x/宽, y/高, (x+w)/宽, (y+h)/高]（原点左上），与 pdf.extract_text 一致。
"""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

FONT = "SimHei"
FONT_FILE = Path("C:/Windows/Fonts/simhei.ttf")
ASCENT = 0.86  # 字形框上沿（相对基线，单位 em）
DESCENT = 0.14  # 字形框下沿

PORTRAIT = (A4[0], A4[1])
LANDSCAPE = (A4[1], A4[0])
MARGIN = 36.0
BODY = 9.5  # 表体字号
SMALL = 8.5  # 标签字号
PAD = 7.5  # 单元内左右留白（相邻两格文字间距 2×PAD，须大于 1.5 倍字号，文字层才不会把两格并成一行）
LABEL_GAP = 10.0  # 标签文字与右侧取值格之间的额外间距（同样避免文字层把两者并成一行）
INSET_X = 2.0  # 字段区域内框相对单元的横向内缩
LINE_GRAY = 0.45  # 表格线灰度
LABEL_GRAY = 0.3  # 标签文字灰度
SIGN_W, SIGN_H = 44.0, 15.0  # 伪签名图样尺寸（处处相同，同人图样才可比）
CHECK = 10.0  # 勾选框边长
CHECK_GAP = 5.0  # 勾选框与锚点文字的间距
NOTE_TEXT = "开发自造模拟样本，非真实病历，仅用于开发与回归测试"

Op = tuple[Any, ...]


@dataclass
class Tag:
    """字段取值位置。kind 为 checkbox/signature 且带 anchor 时，按页面上每一处锚点文字取位置（重复记录）。"""

    field: str
    bbox: list[float]  # 归一化内框
    group: str = ""
    repeating: bool = False
    kind: str = "text"  # text / checkbox / signature / curve
    anchor: str | None = None
    offset: list[float] | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class DefectMark:
    """一处人为缺陷在页面上的位置（写进答案卡）。"""

    defect: str
    page: int
    bbox: list[float]
    note: str = ""


@dataclass
class Cell:
    x: float
    y: float
    w: float
    h: float
    text: str
    text_box: list[float]  # 文字字形框（pt，左上原点）

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


def register_font() -> str:
    """登记中文字体（只登记一次）；字体文件缺失时报错。"""
    if not FONT_FILE.is_file():
        raise FileNotFoundError(f"缺少中文字体 {FONT_FILE}，无法生成模拟文书")
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT, str(FONT_FILE)))
    return FONT


def text_width(text: str, size: float) -> float:
    return pdfmetrics.stringWidth(text, FONT, size)


def _seed(person: str) -> random.Random:
    return random.Random(int(hashlib.md5(person.encode("utf-8")).hexdigest()[:12], 16))


def scribble_strokes(person: str) -> list[list[tuple[float, float]]]:
    """某人伪签名的各笔折点（单位坐标 0～1）。同名人必得同一组折点。"""
    rng = _seed(person)
    strokes: list[list[tuple[float, float]]] = []
    for _ in range(rng.randint(2, 3)):
        n = rng.randint(5, 7)
        xs = sorted(rng.uniform(0.05, 0.95) for _ in range(n))
        ys = [rng.uniform(0.12, 0.88) for _ in range(n)]
        strokes.append(list(zip(xs, ys, strict=True)))
    return strokes


def _draw_scribble(canvas: Any, x: float, y: float, w: float, h: float, person: str) -> None:
    """把折点连成平滑曲线（Catmull-Rom → 三次贝塞尔）。"""
    canvas.setLineWidth(1.2)
    canvas.setLineJoin(1)
    canvas.setLineCap(1)
    for pts in scribble_strokes(person):
        path = canvas.beginPath()
        path.moveTo(x + pts[0][0] * w, y + pts[0][1] * h)
        n = len(pts)
        for i in range(n - 1):
            p0, p1, p2 = pts[max(i - 1, 0)], pts[i], pts[i + 1]
            p3 = pts[min(i + 2, n - 1)]
            c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
            c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
            path.curveTo(x + c1[0] * w, y + c1[1] * h, x + c2[0] * w, y + c2[1] * h, x + p2[0] * w, y + p2[1] * h)
        canvas.drawPath(path)


def _draw_tick(canvas: Any, x: float, y: float, size: float) -> None:
    """方框内的对勾（折线图形）。"""
    canvas.setLineWidth(1.1)
    canvas.setLineJoin(1)
    canvas.setLineCap(1)
    path = canvas.beginPath()
    path.moveTo(x + 0.2 * size, y + 0.55 * size)
    path.lineTo(x + 0.42 * size, y + 0.8 * size)
    path.lineTo(x + 0.86 * size, y + 0.2 * size)
    canvas.drawPath(path)


def wrap_text(text: str, size: float, width: float) -> list[str]:
    """按可用宽度把文字折成若干行（逐字累加，适用于中英混排）。"""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for ch in paragraph:
            if current and text_width(current + ch, size) > width:
                lines.append(current)
                current = ch
            else:
                current += ch
        lines.append(current)
    return lines


class Page:
    """一页：绘图指令＋字段位置＋缺陷位置。"""

    def __init__(self, index: int = 1, *, size: tuple[float, float] = PORTRAIT):
        self.index = index
        self.width, self.height = size
        self.ops: list[Op] = []
        self.tags: list[Tag] = []
        self.defects: list[DefectMark] = []
        self._texts: list[tuple[str, list[float], int]] = []  # 页面文字清单（文字, pt 字形框, 字号），供定位与核对

    # ---------------------------------------------------------------- 坐标
    def norm(self, x1: float, y1: float, x2: float, y2: float) -> list[float]:
        return [x1 / self.width, y1 / self.height, x2 / self.width, y2 / self.height]

    # ---------------------------------------------------------------- 图元
    def line(self, x1: float, y1: float, x2: float, y2: float, *, width: float = 0.5, gray: float = LINE_GRAY) -> None:
        self.ops.append(("line", x1, y1, x2, y2, width, gray))

    def rect(self, x: float, y: float, w: float, h: float, *, width: float = 0.5, gray: float = LINE_GRAY, fill: float | None = None) -> None:
        self.ops.append(("rect", x, y, w, h, width, gray, fill))

    def text(self, x: float, baseline: float, text: str, *, size: float = BODY, gray: float = 0.0) -> None:
        self.ops.append(("text", x, baseline, text, size, gray))
        self._texts.append((text, [x, baseline - ASCENT * size, x + text_width(text, size), baseline + DESCENT * size], size))

    def circle(self, cx: float, cy: float, r: float, *, gray: float = 0.0, rgb: tuple[float, float, float] | None = None) -> None:
        self.ops.append(("circle", cx, cy, r, gray, rgb))

    def polyline(self, points: Sequence[tuple[float, float]], *, width: float = 0.6, gray: float = 0.0, rgb: tuple[float, float, float] | None = None) -> None:
        self.ops.append(("polyline", list(points), width, gray, rgb))

    def scribble(self, x: float, y: float, person: str, *, w: float = SIGN_W, h: float = SIGN_H) -> list[float]:
        """在 (x, y, w, h) 内画某人的伪签名，返回其归一化框。"""
        self.ops.append(("scribble", x, y, w, h, person))
        return self.norm(x, y, x + w, y + h)

    def checkbox(self, x: float, y: float, checked: bool, *, size: float = CHECK) -> list[float]:
        """画一个方框，勾选时带对勾；返回方框归一化框（略外扩）。"""
        self.rect(x, y, size, size, width=0.7, gray=0.25)
        if checked:
            self.ops.append(("tick", x, y, size))
        return self.norm(x - 1.5, y - 1.5, x + size + 1.5, y + size + 1.5)

    # ---------------------------------------------------------------- 文字单元
    def cell(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        text: str | None = "",
        *,
        size: float = BODY,
        pad: float = PAD,
        align: str = "center",
        gray: float = 0.0,
        field: str | Sequence[str] | None = None,
        group: str = "",
        repeating: bool = False,
        border: bool = True,
        fill: float | None = None,
        wrap: bool = False,
        tag: bool = True,
    ) -> Cell:
        """一个文字单元。text 为 None 或空串时画空格（“漏填”就是这样表现的）。

        field 给出字段编码（或一组编码，同一格对应多个字段，如“转科时间”与“新生儿转科时间”）；
        group/repeating 标记重复记录列。登记的内框 = 单元四周各内缩一点，相邻格的文字不会落进来。
        """
        if border:
            self.rect(x, y, w, h, fill=fill)
        box = [x, y, x, y]
        if text:
            avail = w - 2 * pad
            lines = wrap_text(str(text), size, avail) if wrap else [str(text)]
            if not wrap and text_width(str(text), size) > avail + 0.5:
                raise ValueError(f"文字“{text}”超出单元宽度 {avail:.0f}pt")
            line_h = size * 1.25
            block_h = line_h * (len(lines) - 1) + size
            top = y + (h - block_h) / 2
            for k, line in enumerate(lines):
                baseline = top + k * line_h + ASCENT * size
                tw = text_width(line, size)
                tx = x + pad if align == "left" else x + (w - tw) / 2 if align == "center" else x + w - pad - tw
                self.text(tx, baseline, line, size=size, gray=gray)
                if k == 0:
                    box = [tx, baseline - ASCENT * size, tx + tw, baseline + DESCENT * size]
        cell = Cell(x, y, w, h, str(text or ""), box)
        codes = [field] if isinstance(field, str) else list(field or [])
        if tag and codes:
            inner = self.norm(x + INSET_X, y + 0.5, x + w - INSET_X, y + h - 0.5)
            for code in codes:
                self.tags.append(Tag(code, inner, group, repeating))
        return cell

    def label(self, x: float, y: float, w: float, h: float, text: str, *, size: float = SMALL, gray: float = LABEL_GRAY) -> None:
        """无框的标签文字（右对齐，紧挨着右侧的取值格）。"""
        self.cell(x, y, w, h, text, size=size, pad=3, align="right", gray=gray, border=False, tag=False)

    # ---------------------------------------------------------------- 成组摆放
    def xs(self, x: float, widths: Sequence[float]) -> list[float]:
        out, cur = [], x
        for w in widths:
            out.append(cur)
            cur += w
        return out

    def header_cells(self, x: float, y: float, widths: Sequence[float], h: float, titles: Sequence[str], *, size: float = 9) -> None:
        """表头：浅灰底、居中。"""
        for cx, w, title in zip(self.xs(x, widths), widths, titles, strict=True):
            self.cell(cx, y, w, h, title, size=size, pad=3, fill=0.88, tag=False)

    def data_cells(
        self,
        x: float,
        y: float,
        widths: Sequence[float],
        h: float,
        values: Sequence[str | None],
        fields: Sequence[str | Sequence[str] | None] | None = None,
        *,
        group: str = "",
        repeating: bool = False,
        size: float = BODY,
        aligns: Sequence[str] | None = None,
        **kw: Any,
    ) -> list[Cell]:
        """一行数据：values 与 widths 一一对应，None 为空格；fields 给出各列字段编码。"""
        out: list[Cell] = []
        for k, (cx, w, value) in enumerate(zip(self.xs(x, widths), widths, values, strict=True)):
            code = fields[k] if fields else None
            align = aligns[k] if aligns else "center"
            out.append(self.cell(cx, y, w, h, value, size=size, align=align, field=code, group=group, repeating=repeating, **kw))
        return out

    def table(
        self,
        x: float,
        y: float,
        widths: Sequence[float],
        titles: Sequence[str],
        rows: Sequence[Sequence[str | None]],
        fields: Sequence[str | Sequence[str] | None] | None = None,
        *,
        group: str = "",
        repeating: bool = True,
        row_h: float = 15.0,
        head_h: float = 17.0,
        size: float = BODY,
        min_rows: int = 0,
        **kw: Any,
    ) -> float:
        """带表头的表格；行数不足 min_rows 时补空行（版式稳定，模板才通用）。返回表格下沿 y。"""
        self.header_cells(x, y, widths, head_h, titles)
        shown = [list(r) for r in rows] + [[None] * len(widths) for _ in range(max(0, min_rows - len(rows)))]
        for r, values in enumerate(shown):
            self.data_cells(x, y + head_h + r * row_h, widths, row_h, values, fields, group=group, repeating=repeating, size=size, **kw)
        return y + head_h + len(shown) * row_h

    def kv(self, x: float, y: float, pairs: Sequence[tuple[str, str | None, float, str | Sequence[str] | None]], *, h: float = 17.0, size: float = BODY, label_w: float | Sequence[float] | None = None, group: str = "", repeating: bool = False) -> float:
        """“标签｜取值”并排的一行：pairs = [(标签, 值, 取值格宽, 字段编码)，…]。返回下沿 y。"""
        cur = x
        for k, (label, value, vw, code) in enumerate(pairs):
            lw = label_w[k] if isinstance(label_w, Sequence) and not isinstance(label_w, str) else (label_w or text_width(label, SMALL) + 10)
            self.label(cur, y, lw, h, label)
            self.cell(cur + lw + LABEL_GAP, y, vw, h, value, size=size, align="left", field=code, group=group, repeating=repeating)
            cur += lw + LABEL_GAP + vw
        return y + h

    def after_text(self, cell: Cell, *, gap: float = CHECK_GAP) -> float:
        """单元内文字右侧再留 gap 的 x 坐标（放勾选框用）。"""
        return cell.text_box[2] + gap

    def check_cell(self, cell: Cell, checked: bool, field: str, *, group: str = "", repeating: bool = False, size: float = CHECK) -> list[float]:
        """在单元文字右侧放勾选框，并以该文字为锚点登记位置（每出现一处锚点取一次）。"""
        x = self.after_text(cell)
        y = cell.cy - size / 2
        box = self.checkbox(x, y, checked, size=size)
        tb = cell.text_box
        self.tags.append(Tag(field, box, group, repeating, "checkbox", cell.text, self._offset(tb, [x - 1.5, y - 1.5, x + size + 1.5, y + size + 1.5])))
        return box

    def sign_cell(self, x: float, y: float, w: float, h: float, person: str | None, field: str, *, anchor: Cell | None = None, group: str = "", repeating: bool = False, border: bool = True) -> list[float]:
        """签名格：有 person 时画伪签名，否则留空。不给 anchor 时按格子的固定区域取；给了则按锚点文字逐行取。"""
        if border:
            self.rect(x, y, w, h)
        sx, sy = x + (w - SIGN_W) / 2, y + (h - SIGN_H) / 2
        box = self.norm(sx - 1.5, sy - 1.5, sx + SIGN_W + 1.5, sy + SIGN_H + 1.5)
        if person:
            self.scribble(sx, sy, person)
        if anchor is None:
            self.tags.append(Tag(field, box, group, repeating, "signature"))
        else:
            self.tags.append(Tag(field, box, group, repeating, "signature", anchor.text, self._offset(anchor.text_box, [sx - 1.5, sy - 1.5, sx + SIGN_W + 1.5, sy + SIGN_H + 1.5])))
        return box

    def _offset(self, text_box: Sequence[float], box: Sequence[float]) -> list[float]:
        a = self.norm(*text_box)
        b = self.norm(*box)
        return [b[0] - a[0], b[1] - a[1], b[2] - a[2], b[3] - a[3]]

    # ---------------------------------------------------------------- 版面通用部分
    def header(self, identity: dict[str, str], *, page_no: int = 1, page_count: int = 1, tag: bool = True, extra: str | None = None) -> float:
        """每页共有的表头：姓名/性别/年龄/科室/床号/住院号/入院日期。返回表头下沿 y。"""
        x = MARGIN
        h = 16.0
        pairs1 = [
            ("姓名", identity["patient_name"], 66, "patient_name"),
            ("性别", identity["sex"], 28, "sex"),
            ("年龄", identity["age"] + "岁", 34, "age"),
            ("科室", identity["department"], 44, "department"),
            ("床号", identity["bed_no"], 28, "bed_no"),
        ]
        y = 20.0
        cur = x
        for label, value, vw, code in pairs1:
            lw = text_width(label, SMALL) + 10
            self.label(cur, y, lw, h, label)
            self.cell(cur + lw + LABEL_GAP, y, vw, h, value, size=BODY, align="left", field=code if tag else None)
            cur += lw + LABEL_GAP + vw + 2
        lw = text_width("住院号", SMALL) + 10
        rx = self.width - MARGIN - 76
        self.label(rx - lw - LABEL_GAP, y, lw, h, "住院号")
        self.cell(rx, y, 76, h, identity["inpatient_no"], size=BODY, align="left", field="inpatient_no" if tag else None)
        y2 = y + h + 3
        lw = text_width("入院日期", SMALL) + 10
        self.label(x, y2, lw, h, "入院日期")
        self.cell(x + lw + LABEL_GAP, y2, 100, h, identity["admission_datetime"], size=BODY, align="left", field=["admission_date", "admission_datetime"] if tag else None)
        if extra:
            self.cell(x + lw + LABEL_GAP + 106, y2, text_width(extra, BODY) + 2 * PAD, h, extra, size=BODY, border=False, align="left", tag=False)
        pn = f"第 {page_no} 页 共 {page_count} 页"
        pn_w = text_width(pn, SMALL) + 2 * PAD + 6
        self.cell(self.width - MARGIN - pn_w, y2, pn_w, h, pn, size=SMALL, border=False, gray=LABEL_GRAY, tag=False)
        self.line(x, y2 + h + 1, self.width - MARGIN, y2 + h + 1, width=1.0, gray=0.0)
        return y2 + h + 4

    def title(self, text: str, y: float, *, size: float = 15.0) -> float:
        """居中大标题，返回下沿 y。"""
        tw = text_width(text, size)
        self.text((self.width - tw) / 2, y + ASCENT * size + 2, text, size=size)
        return y + size + 8

    def section(self, x: float, y: float, w: float, text: str, *, h: float = 15.0) -> float:
        """小节标题条（浅灰底、左对齐），返回下沿 y。"""
        self.cell(x, y, w, h, text, size=9.5, align="left", fill=0.88, tag=False)
        return y + h

    def footer(self) -> None:
        self.text((self.width - text_width(NOTE_TEXT, 7.5)) / 2, self.height - 16, NOTE_TEXT, size=7.5, gray=0.5)

    def mark(self, defect: str, bbox: Sequence[float], note: str = "") -> None:
        self.defects.append(DefectMark(defect, self.index, [round(float(v), 4) for v in bbox], note))

    # ---------------------------------------------------------------- 回放
    def render(self, canvas: Any) -> None:
        """把绘图指令回放到 reportlab 画布（reportlab 原点在左下，y 取反）。"""
        flip = self.height
        canvas.setLineWidth(0.5)
        for op in self.ops:
            kind = op[0]
            if kind == "line":
                _, x1, y1, x2, y2, width, gray = op
                canvas.setStrokeGray(gray)
                canvas.setLineWidth(width)
                canvas.line(x1, flip - y1, x2, flip - y2)
            elif kind == "rect":
                _, x, y, w, h, width, gray, fill = op
                canvas.setStrokeGray(gray)
                canvas.setLineWidth(width)
                if fill is None:
                    canvas.rect(x, flip - y - h, w, h)
                else:
                    canvas.setFillGray(fill)
                    canvas.rect(x, flip - y - h, w, h, fill=1, stroke=1)
            elif kind == "text":
                _, x, baseline, text, size, gray = op
                canvas.setFont(FONT, size)
                canvas.setFillGray(gray)
                canvas.drawString(x, flip - baseline, text)
            elif kind == "circle":
                _, cx, cy, r, gray, rgb = op
                if rgb:
                    canvas.setStrokeColorRGB(*rgb)
                    canvas.setFillColorRGB(*rgb)
                else:
                    canvas.setStrokeGray(gray)
                    canvas.setFillGray(gray)
                canvas.circle(cx, flip - cy, r, fill=1, stroke=0)
            elif kind == "polyline":
                _, points, width, gray, rgb = op
                if rgb:
                    canvas.setStrokeColorRGB(*rgb)
                else:
                    canvas.setStrokeGray(gray)
                canvas.setLineWidth(width)
                path = canvas.beginPath()
                path.moveTo(points[0][0], flip - points[0][1])
                for px, py in points[1:]:
                    path.lineTo(px, flip - py)
                canvas.drawPath(path)
            elif kind == "scribble":
                _, x, y, w, h, person = op
                canvas.setStrokeGray(0.0)
                _draw_scribble(canvas, x, flip - y - h, w, h, person)
            elif kind == "tick":
                _, x, y, size = op
                canvas.setStrokeGray(0.0)
                _draw_tick(canvas, x, flip - y - size, size)


# ---------------------------------------------------------------- 曲线网格
RED = (1.0, 0.0, 0.0)


def curve_grid(page: Page, x: float, y: float, w: float, h: float, values: Sequence[float], *, y_values: Sequence[float] = (42, 40, 38, 36, 34), field: str | None = None, labels: Sequence[str] = ()) -> None:
    """体温曲线网格：横线为刻度（自上而下对应 y_values），红线连接红点；values 为各点读数。

    登记曲线字段时把刻度位置（相对网格区域）写进 options.y_pixels，读数不依赖横线检测。
    """
    n = len(values)
    lo, hi = float(y_values[-1]), float(y_values[0])
    for k, v in enumerate(y_values):
        yy = y + k * h / (len(y_values) - 1)
        page.line(x, yy, x + w, yy, width=0.5, gray=LINE_GRAY)
        page.text(x - text_width(str(int(v)), 7.5) - 3, yy + 2.5, str(int(v)), size=7.5, gray=LABEL_GRAY)
    for k in range(n + 1):
        xx = x + k * w / n
        page.line(xx, y, xx, y + h, width=0.4, gray=0.7)
    for k, label in enumerate(labels):
        xx = x + (k + 0.5) * w / n
        page.text(xx - text_width(label, 7) / 2, y + h + 9, label, size=7, gray=LABEL_GRAY)
    pts = [(x + (k + 0.5) * w / n, y + (hi - min(max(v, lo), hi)) / (hi - lo) * h) for k, v in enumerate(values)]
    if len(pts) > 1:
        page.polyline(pts, width=0.6, rgb=RED)
    for px, py in pts:
        page.circle(px, py, 1.6, rgb=RED)
    if field:
        options = {"y_values": [float(v) for v in y_values], "y_pixels": [k / (len(y_values) - 1) for k in range(len(y_values))], "color": "red", "join_lines": True}
        page.tags.append(Tag(field, page.norm(x, y, x + w, y + h), field if False else "", True, "curve", options=options))


def new_page(index: int, total: int, *, landscape: bool = False) -> Page:
    page = Page(index, size=LANDSCAPE if landscape else PORTRAIT)
    page._total = total  # type: ignore[attr-defined]
    return page


def bbox_union(boxes: Sequence[Sequence[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def pt_box(page: Page, x: float, y: float, w: float, h: float) -> list[float]:
    return page.norm(x, y, x + w, y + h)


__all__ = [
    "ASCENT",
    "BODY",
    "CHECK",
    "Cell",
    "DefectMark",
    "FONT",
    "INSET_X",
    "LANDSCAPE",
    "MARGIN",
    "NOTE_TEXT",
    "Op",
    "PAD",
    "PORTRAIT",
    "Page",
    "SIGN_H",
    "SIGN_W",
    "SMALL",
    "Tag",
    "bbox_union",
    "curve_grid",
    "new_page",
    "pt_box",
    "register_font",
    "scribble_strokes",
    "text_width",
    "wrap_text",
]

_ = math
