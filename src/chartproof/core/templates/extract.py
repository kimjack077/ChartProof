"""按模板从页面文字行与页面图像中提取字段（V7 FR-18、FR-20）。

输入：各页的文字行（文本层直接提取或 OCR 结果，统一为 Line）以及按需取页面图像的函数。
输出：每个字段的 FieldValue（原文、归一化值、置信度、位置、页码、行号）和提取说明；重复记录组按行对齐。
坐标为归一化 [x1, y1, x2, y2]。勾选、签名、曲线依赖页面图像判读，取不到图像时值记为“无法判读”。
"""

from __future__ import annotations

import json
import re
import statistics
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from chartproof.core.rules.values import FieldValue, normalize
from chartproof.core.templates.model import EXTRACTOR_KIND_LABELS, DocTemplate, Extractor, TemplateField

IMAGE_KINDS = ("checkbox", "signature", "curve_points")
MIN_COVERAGE = 0.5


def compact(text: str | None) -> str:
    """去掉全部空白并做全半角统一，用于文字比对（OCR 可能把“入院日期”拆成两行或中间加空格）。"""
    return "".join(unicodedata.normalize("NFKC", text or "").split())


@dataclass
class Line:
    """页面上的一行文字。"""

    text: str
    bbox: list[float]
    page_index: int = 1
    confidence: float | None = None
    source: str = "ocr"  # text_pdf / ocr / ai / manual
    index: int = 0
    block_id: int | None = None  # 对应的 ocr_block.id，校正时定位用

    @property
    def x1(self) -> float:
        return self.bbox[0]

    @property
    def y1(self) -> float:
        return self.bbox[1]

    @property
    def x2(self) -> float:
        return self.bbox[2]

    @property
    def y2(self) -> float:
        return self.bbox[3]

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2

    @property
    def height(self) -> float:
        return max(self.y2 - self.y1, 1e-4)

    @property
    def width(self) -> float:
        return max(self.x2 - self.x1, 1e-4)

    def union(self, other: Line) -> list[float]:
        return [min(self.x1, other.x1), min(self.y1, other.y1), max(self.x2, other.x2), max(self.y2, other.y2)]


def adapt(pages: Mapping[int, Sequence[Any]], block_ids: Mapping[tuple[int, int], int] | None = None) -> dict[int, list[Line]]:
    """把 pdf.TextLine / ocr.OcrLine 等统一成 Line。block_ids：(页, 行序号) → ocr_block.id。"""
    out: dict[int, list[Line]] = {}
    for page_index, lines in pages.items():
        adapted: list[Line] = []
        for k, item in enumerate(lines):
            if isinstance(item, Line):
                adapted.append(item)
            else:
                adapted.append(
                    Line(
                        text=str(getattr(item, "text", "") or ""),
                        bbox=[float(v) for v in getattr(item, "bbox", [0, 0, 0, 0])],
                        page_index=int(page_index),
                        confidence=getattr(item, "confidence", None),
                        source=getattr(item, "source", "ocr") or "ocr",
                        index=int(getattr(item, "index", k) or k),
                        block_id=(block_ids or {}).get((int(page_index), int(getattr(item, "index", k) or k))),
                    )
                )
        out[int(page_index)] = adapted
    return out


def union_bbox(boxes: Sequence[Sequence[float]]) -> list[float] | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def shift_bbox(bbox: Sequence[float], offset: Sequence[float]) -> list[float]:
    return [bbox[0] + offset[0], bbox[1] + offset[1], bbox[2] + offset[2], bbox[3] + offset[3]]


def _same_row(a: Line, b: Line, factor: float = 0.6) -> bool:
    return abs(a.cy - b.cy) <= factor * max(a.height, b.height)


def _coverage(line: Line, bbox: Sequence[float]) -> float:
    """文字行落在区域内的面积占比。"""
    ix = max(0.0, min(line.x2, bbox[2]) - max(line.x1, bbox[0]))
    iy = max(0.0, min(line.y2, bbox[3]) - max(line.y1, bbox[1]))
    return ix * iy / (line.width * line.height)


def _reading_order(lines: Sequence[Line]) -> list[Line]:
    return sorted(lines, key=lambda ln: (round(ln.cy / max(ln.height, 1e-3) / 0.6), ln.x1))


def _cluster_rows(lines: Sequence[Line], factor: float = 0.6) -> list[list[Line]]:
    """按纵向位置把文字行聚成表格行。"""
    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda ln: ln.cy):
        if rows and abs(statistics.mean(ln.cy for ln in rows[-1]) - line.cy) <= factor * line.height:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(r, key=lambda ln: ln.x1) for r in rows]


def _suffix_after_anchor(text: str, anchor: str) -> str:
    """锚点文字后面的同行文字（容忍 HIS 文本层在标签字符之间插入的空格）。"""
    chars = [ch for ch in anchor if not ch.isspace()]
    if not chars or not text:
        return ""
    pattern = r"\s*".join(re.escape(ch) for ch in chars)
    match = re.search(pattern, text)
    if not match:
        return ""
    return text[match.end():].lstrip("：:·. \t\u3000")


@dataclass
class TemplateMatch:
    ok: bool
    score: float
    missing: list[str] = field(default_factory=list)
    page_map: dict[int, int] = field(default_factory=dict)  # 模板页 → 文书页
    aspect_ok: bool | None = None
    notes: list[str] = field(default_factory=list)

    def describe(self) -> str:
        if self.ok:
            return "版式与模板一致"
        parts = []
        if self.missing:
            parts.append("缺少模板应有的文字：" + "、".join(self.missing[:5]))
        if self.aspect_ok is False:
            parts.append("页面长宽比与模板样本相差较大")
        return "；".join(parts) or "版式匹配得分偏低"


@dataclass
class ExtractResult:
    fields: list[FieldValue] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)  # 字段编码 → 提取情况说明
    match: TemplateMatch | None = None

    def by_code(self, code: str) -> list[FieldValue]:
        return [f for f in self.fields if f.field_code == code]


class TemplateExtractor:
    def __init__(
        self,
        template: DocTemplate,
        *,
        page_image_fn: Callable[[int], Any] | None = None,
        page_sizes: Mapping[int, tuple[float, float]] | None = None,
    ):
        self.template = template
        self.page_image_fn = page_image_fn
        self.page_sizes = dict(page_sizes or {})

    # ------------------------------------------------------------------ 版式匹配
    def match(self, pages: dict[int, list[Line]]) -> TemplateMatch:
        hints = self.template.match
        page_numbers = sorted(pages)
        page_text = {p: "\n".join(ln.text for ln in lines) for p, lines in pages.items()}
        compact_pages = {p: compact(text) for p, text in page_text.items()}
        page_map: dict[int, int] = {}
        notes: list[str] = []
        wanted = {int(f.page_index) for f in self.template.fields if isinstance(f.page_index, int)}
        wanted |= set(hints.page_markers)
        for template_page in wanted:
            marker = hints.page_markers.get(template_page)
            if marker:
                found = [p for p in page_numbers if compact(marker) in compact_pages[p]]
                page_map[template_page] = found[0] if found else template_page
            else:
                page_map[template_page] = template_page
        missing = [t for t in hints.required_texts if not any(compact(t) in text for text in compact_pages.values())]
        score = 1.0 - len(missing) / len(hints.required_texts) if hints.required_texts else 1.0
        aspect_ok: bool | None = None
        if self.template.aspect_ratio and self.page_sizes:
            ratios = [self.page_sizes[p][0] / self.page_sizes[p][1] for p in page_map.values() if self.page_sizes.get(p)]
            if ratios:
                aspect_ok = all(abs(r / self.template.aspect_ratio - 1) <= 0.08 for r in ratios)
                if not aspect_ok:
                    notes.append("页面长宽比与模板样本相差较大，可能缩放或裁切过")
        if not page_numbers:
            notes.append("没有任何页面文字")
        return TemplateMatch(
            ok=bool(page_numbers) and score >= hints.min_match_ratio and aspect_ok is not False,
            score=score,
            missing=missing,
            page_map=page_map,
            aspect_ok=aspect_ok,
            notes=notes,
        )

    # ------------------------------------------------------------------ 提取
    def extract(self, pages: dict[int, list[Line]]) -> ExtractResult:
        match = self.match(pages)
        result = ExtractResult(match=match)
        group_values: dict[str, list[FieldValue]] = {}
        for tpl_field in sorted(self.template.fields, key=lambda f: f.sort_order):
            values, note = self._extract_field(tpl_field, pages, match.page_map)
            if tpl_field.repeating:
                for row, value in enumerate(values):
                    value.row_index = row
            result.notes[tpl_field.field_code] = note
            result.fields.extend(values)
            if tpl_field.repeating and tpl_field.group:
                group_values.setdefault(tpl_field.group, []).extend(values)
        for members in group_values.values():
            self._align_rows(members)
        return result

    def _candidate_pages(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], page_map: Mapping[int, int]) -> list[int]:
        ref = ex.page_index if ex.page_index is not None else tpl_field.page_index
        numbers = sorted(pages)
        if ref == "*":
            return numbers
        if ref == "last":
            return numbers[-1:]
        page = page_map.get(int(ref), int(ref))
        return [page] if page in pages else [page]

    def _extract_field(self, tpl_field: TemplateField, pages: dict[int, list[Line]], page_map: Mapping[int, int]) -> tuple[list[FieldValue], str]:
        attempts: list[str] = []
        for ex in tpl_field.extractors:
            values, info = self._run_extractor(tpl_field, ex, pages, page_map)
            if values:
                return values, f"{EXTRACTOR_KIND_LABELS[ex.kind]}：{info}" if info else EXTRACTOR_KIND_LABELS[ex.kind]
            attempts.append(info or f"{EXTRACTOR_KIND_LABELS[ex.kind]}未取到")
        first_page = self._candidate_pages(tpl_field, tpl_field.extractors[0], pages, page_map)[0]
        # 一个值都没取到：仍给一行空值，让“必填/空项”类规则能够判定，而不是因“字段缺失”直接跳过
        note = "；".join(attempts) if attempts else "没有配置提取方式"
        if tpl_field.min_rows > 1:
            note += f"（模板要求至少 {tpl_field.min_rows} 行）"
        return [self._empty_value(tpl_field, first_page, note="未取到记录")], note

    def _run_extractor(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], page_map: Mapping[int, int]) -> tuple[list[FieldValue], str]:
        candidates = self._candidate_pages(tpl_field, ex, pages, page_map)
        if ex.kind in IMAGE_KINDS:
            return self._extract_image(tpl_field, ex, pages, candidates)
        if ex.kind == "anchor":
            return self._extract_anchor(tpl_field, ex, pages, candidates)
        if ex.kind == "table_cells":
            return self._extract_table(tpl_field, ex, pages, candidates)
        return self._extract_region(tpl_field, ex, pages, candidates)

    # ---- 文字类 ----
    def _extract_region(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], candidates: list[int]) -> tuple[list[FieldValue], str]:
        if ex.bbox is None:
            return [], "未配置区域"
        merge_boxes = [b for b in (ex.options.get("merge_bboxes") or []) if isinstance(b, (list, tuple)) and len(b) == 4]
        require_boxes = [b for b in (ex.options.get("require_bboxes") or []) if isinstance(b, (list, tuple)) and len(b) == 4]
        repeat = tpl_field.repeating or ex.occurrence == -1
        sep = str(ex.options.get("merge_sep", " "))
        inherit_year = bool(ex.options.get("inherit_year"))
        last_year: str | None = None
        values: list[FieldValue] = []
        for page in candidates:
            main = [ln for ln in pages.get(page, []) if ln.text.strip() and _coverage(ln, ex.bbox) >= MIN_COVERAGE]
            if merge_boxes:
                # 同行的多个列合并成一条记录（如“日期”列 + “时间”列 → 完整日期时间，HIS 文本层常把两列拆成两行文字）
                lines = list(main)
                for box in merge_boxes:
                    lines.extend(ln for ln in pages.get(page, []) if ln.text.strip() and _coverage(ln, box) >= MIN_COVERAGE and ln not in lines)
                if not lines:
                    continue
                required_lines = [
                    ln for ln in pages.get(page, [])
                    if ln.text.strip() and any(_coverage(ln, box) >= MIN_COVERAGE for box in require_boxes)
                ] if require_boxes else None
                for row in _cluster_rows(lines, factor=0.8):
                    if required_lines is not None:
                        row_cy = statistics.fmean(ln.cy for ln in row)
                        row_h = max(ln.height for ln in row)
                        if not any(abs(ln.cy - row_cy) <= 0.8 * max(row_h, ln.height) for ln in required_lines):
                            continue
                    raw = sep.join(ln.text.strip() for ln in row if ln.text.strip())
                    if inherit_year:
                        year_match = re.search(r"(20\d{2})", raw)
                        if year_match:
                            last_year = year_match.group(1)
                        elif last_year and re.match(r"^\d{1,2}-\d{1,2}(?:\s|$)", raw):
                            raw = f"{last_year}-{raw}"
                    values.append(self._text_value(tpl_field, ex, row, page, raw_override=raw))
                if not repeat:
                    if not values:
                        continue
                    idx = ex.occurrence if ex.occurrence >= 0 else 0
                    if idx >= len(values):
                        return [], f"第 {page} 页只有 {len(values)} 行"
                    return [values[idx]], f"第 {page} 页，{len(values)} 行"
                continue
            if not main:
                continue
            ordered = _reading_order(main)
            if repeat:
                values.extend(self._text_value(tpl_field, ex, [line], page, raw_override=line.text) for line in ordered)
            else:
                return [self._text_value(tpl_field, ex, ordered, page)], f"第 {page} 页"
        if values:
            pages_hit = sorted({v.page_index for v in values if v.page_index})
            if len(pages_hit) > 1:
                shown = "、".join(map(str, pages_hit[:6])) + ("等" if len(pages_hit) > 6 else "")
                return values, f"第 {shown} 页，共 {len(values)} 行"
            return values, f"第 {pages_hit[0] if pages_hit else candidates[0]} 页，{len(values)} 行"
        return [], f"第 {'、'.join(map(str, candidates))} 页区域内没有文字"

    def _extract_anchor(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], candidates: list[int]) -> tuple[list[FieldValue], str]:
        assert ex.anchor is not None
        needle = compact(ex.anchor)
        hits = [line for page in candidates for line in pages.get(page, []) if needle in compact(line.text)]
        if not hits:
            return [], f"页面上没有找到“{ex.anchor}”"
        if ex.occurrence == -1:
            chosen = hits
        elif ex.occurrence < len(hits):
            chosen = [hits[ex.occurrence]]
        else:
            return [], f"“{ex.anchor}”只出现 {len(hits)} 次"
        values: list[FieldValue] = []
        for hit in chosen:
            suffix = _suffix_after_anchor(hit.text, ex.anchor)
            if suffix:
                # 标签与取值在同一行（如“姓名:张三 年龄:28岁”）：优先取标签后面的文字，避免误取右侧下一个标签
                raw_override = suffix
                if ex.regex and not re.search(ex.regex, suffix) and re.search(ex.regex, hit.text):
                    raw_override = hit.text
                values.append(self._text_value(tpl_field, ex, [hit], hit.page_index, raw_override=raw_override))
                continue
            value = self._neighbor(hit, pages.get(hit.page_index, []), ex)
            if value is not None:
                values.append(self._text_value(tpl_field, ex, [value], hit.page_index))
            else:
                values.append(self._empty_value(tpl_field, hit.page_index, bbox=hit.bbox, note=f"“{ex.anchor}”旁没有取值"))
        return values, f"{len(values)} 处" if ex.occurrence == -1 else f"第 {chosen[0].page_index} 页"

    def _neighbor(self, hit: Line, lines: Sequence[Line], ex: Extractor) -> Line | None:
        """锚点文字旁的取值行：按方向找最近的一行，且不超过最大距离。"""
        best, best_key = None, None
        for line in lines:
            if line is hit or not line.text.strip():
                continue
            if ex.direction in ("right", "left") and not _same_row(hit, line):
                continue
            if ex.direction in ("below", "above") and (min(line.x2, hit.x2) - max(line.x1, hit.x1)) <= 0:
                continue
            if ex.direction == "right":
                if line.x1 < hit.x2 - 0.6 * hit.height:
                    continue
                key = line.x1 - hit.x2
            elif ex.direction == "left":
                if line.x2 > hit.x1 + 0.6 * hit.height:
                    continue
                key = hit.x1 - line.x2
            elif ex.direction == "below":
                if line.y1 < hit.y2 - 0.3 * hit.height:
                    continue
                key = line.y1 - hit.y2
            else:
                if line.y2 > hit.y1 + 0.3 * hit.height:
                    continue
                key = hit.y1 - line.y2
            if key <= ex.max_distance and (best_key is None or key < best_key):
                best, best_key = line, key
        return best

    def _extract_table(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], candidates: list[int]) -> tuple[list[FieldValue], str]:
        if ex.bbox is None:
            return [], "表格提取需要区域"
        for page in candidates:
            lines = [ln for ln in pages.get(page, []) if _coverage(ln, ex.bbox) >= MIN_COVERAGE]
            if not lines:
                continue
            if ex.row_anchor:
                needle = compact(ex.row_anchor)
                labels = [ln for ln in _reading_order(lines) if needle in compact(ln.text)]
                if not labels:
                    continue
                values = []
                for label in labels:
                    line = self._neighbor(label, pages.get(page, []), ex)
                    if line is None:
                        tail = compact_keep(label.text).split(ex.row_anchor, 1)
                        suffix = (tail[1] if len(tail) > 1 else "").lstrip("：:·.　 ")
                        values.append(self._text_value(tpl_field, ex, [label], page, raw_override=suffix) if suffix else self._empty_value(tpl_field, page, bbox=label.bbox))
                    else:
                        values.append(self._text_value(tpl_field, ex, [line], page))
                return values, f"第 {page} 页，{len(values)} 行"
            column = self._column_range(ex, lines)
            cells = [ln for ln in lines if ln.text.strip() and column[0] <= ln.cx <= column[1]]
            if ex.column_anchor:
                header = next((ln for ln in lines if compact(ex.column_anchor) in compact(ln.text)), None)
                if header is not None:
                    cells = [ln for ln in cells if not _same_row(ln, header)]
            rows = _cluster_rows(cells)
            if tpl_field.repeating or ex.occurrence == -1:
                return [self._text_value(tpl_field, ex, row, page) for row in rows], f"第 {page} 页，{len(rows)} 行"
            index = ex.occurrence if ex.occurrence < len(rows) else -1
            return [self._text_value(tpl_field, ex, rows[index], page)], f"第 {page} 页"
        return [], "表格区域内没有文字"

    def _column_range(self, ex: Extractor, lines: Sequence[Line]) -> tuple[float, float]:
        """表头文字所在的列的横向范围：到左右相邻表头的中点为止；找不到表头时取整个区域宽。"""
        assert ex.bbox is not None
        header = next((ln for ln in lines if ex.column_anchor and compact(ex.column_anchor) in compact(ln.text)), None)
        if header is None:
            return ex.bbox[0], ex.bbox[2]
        siblings = sorted((ln for ln in lines if _same_row(ln, header)), key=lambda ln: ln.x1)
        index = siblings.index(header)
        left = (siblings[index - 1].x2 + header.x1) / 2 if index > 0 else ex.bbox[0]
        right = (header.x2 + siblings[index + 1].x1) / 2 if index + 1 < len(siblings) else ex.bbox[2]
        return left, right

    # ---- 图像判读类 ----
    def _extract_image(self, tpl_field: TemplateField, ex: Extractor, pages: dict[int, list[Line]], candidates: list[int]) -> tuple[list[FieldValue], str]:
        boxes: list[tuple[int, list[float]]] = []
        if ex.bbox is not None:
            boxes = [(page, ex.bbox) for page in candidates]
        else:
            needle = compact(ex.anchor or "")
            hits = [line for page in candidates for line in pages.get(page, []) if needle and needle in compact(line.text)]
            if ex.occurrence != -1:
                hits = hits[ex.occurrence : ex.occurrence + 1] if len(hits) > ex.occurrence else []
            boxes = [(hit.page_index, shift_bbox(hit.bbox, ex.offset or [0, 0, 0, 0])) for hit in hits]
        if not boxes:
            return [], "没有找到判读位置"
        values: list[FieldValue] = []
        notes: list[str] = []
        for page, box in boxes:
            image = self.page_image_fn(page) if self.page_image_fn else None
            if image is None:
                values.append(self._image_value(tpl_field, None, page, box, "缺少页面图像，无法判读"))
                notes.append("缺少页面图像")
                continue
            from chartproof.core.imaging.regions import crop_region

            crop = crop_region(image, box)
            if ex.kind == "curve_points":
                from chartproof.core.imaging.curves import read_curve_points

                y_values = ex.options.get("y_values")
                if not y_values:
                    values.append(self._image_value(tpl_field, None, page, box, "曲线字段未配置刻度"))
                    notes.append("未配置刻度")
                    continue
                points, info = read_curve_points(
                    crop,
                    [0.0, 0.0, 1.0, 1.0],
                    y_values=y_values,
                    y_pixels=ex.options.get("y_pixels"),
                    color=ex.options.get("color", "red"),
                    join_lines=ex.options.get("join_lines", True),
                )
                width, height = box[2] - box[0], box[3] - box[1]
                for point in points:
                    bbox = [box[0] + point.bbox[0] * width, box[1] + point.bbox[1] * height, box[0] + point.bbox[2] * width, box[1] + point.bbox[3] * height]
                    values.append(
                        FieldValue(
                            field_code=tpl_field.field_code,
                            name=tpl_field.label,
                            raw=f"{point.value:g}",
                            value=float(point.value),
                            value_type="number",
                            confidence=float(point.confidence),
                            quality_ok=True,
                            source="auto",
                            page_index=page,
                            bbox=bbox,
                            document_id=None,
                            semantic_role=tpl_field.semantic_role,
                            note="曲线读数",
                        )
                    )
                curve_notes = info.get("notes") or []
                notes.append("；".join(str(n) for n in curve_notes) if curve_notes else f"读到 {len(points)} 个点")
                continue
            from chartproof.core.imaging.regions import checkbox_state, signature_present

            if ex.kind == "checkbox":
                state, info = checkbox_state(crop)
            else:
                state, info = signature_present(crop, ex.options.get("noise_ratio"))
            values.append(self._image_value(tpl_field, state, page, box, json.dumps(info, ensure_ascii=False, default=str)))
        summary = f"{len(values)} 处"
        if notes:
            summary += "（" + "；".join(dict.fromkeys(notes)) + "）"
        return values, summary

    # ------------------------------------------------------------------ 值的构造
    def _text_value(self, tpl_field: TemplateField, ex: Extractor, lines: Sequence[Line], page: int, raw_override: str | None = None) -> FieldValue:
        ordered = _reading_order(lines)
        raw = raw_override if raw_override is not None else " ".join(ln.text.strip() for ln in ordered if ln.text.strip())
        bbox = union_bbox([ln.bbox for ln in ordered]) or ex.bbox
        confidences = [ln.confidence for ln in ordered if ln.confidence is not None]
        confidence = min(confidences) if confidences else None
        if confidence is None and all(ln.source == "text_pdf" for ln in ordered):
            confidence = 1.0  # 文本层直接提取，不存在识别置信度问题
        return self._make_value(tpl_field, ex, raw, page, bbox, confidence, ordered)

    def _make_value(
        self,
        tpl_field: TemplateField,
        ex: Extractor,
        raw: str,
        page: int,
        bbox: list[float] | None,
        confidence: float | None,
        lines: Sequence[Line],
    ) -> FieldValue:
        note = ""
        if ex.regex:
            match = re.search(ex.regex, raw)
            raw = match.group(ex.value_group) if match and ex.value_group <= (match.lastindex or 0) else ""
            if not match:
                note = f"正则未匹配：{ex.regex}"
        value, value_type = normalize(raw, tpl_field.data_type) if tpl_field.data_type != "enum" else (raw.strip() or None, "text")
        quality_ok = True
        if tpl_field.data_type == "enum" and value:
            matched = next((o for o in tpl_field.options if compact(o) == compact(str(value))), None)
            if matched is None:
                matched = next((o for o in tpl_field.options if compact(o) in compact(str(value))), None)
            quality_ok = matched is not None
            value = matched or value
            note = note or ("" if matched else f"不在可选值内：{'、'.join(tpl_field.options)}")
        elif raw.strip() and value is None:
            quality_ok = False
            kind = {"number": "数值", "date": "日期", "time": "时间", "datetime": "日期时间", "bool": "是/否"}.get(tpl_field.data_type, "该类型")
            note = note or f"无法解析为{kind}：“{raw.strip()}”"
        if tpl_field.value_range and isinstance(value, (int, float)) and not isinstance(value, bool):
            low, high = tpl_field.value_range
            if not low <= value <= high:
                quality_ok = False
                note = note or f"超出合法范围 {low:g}～{high:g}"
        sources = {ln.source for ln in lines}
        source = "ai" if sources == {"ai"} else "auto"
        return FieldValue(
            field_code=tpl_field.field_code,
            name=tpl_field.label,
            raw=raw,
            value=value,
            value_type=value_type,
            confidence=confidence,
            quality_ok=quality_ok,
            source=source,
            page_index=page,
            bbox=bbox,
            document_id=None,
            semantic_role=tpl_field.semantic_role,
            confirmed=source != "ai",
            note=note,
            block_ids=[ln.block_id for ln in lines if ln.block_id is not None],
        )

    def _image_value(self, tpl_field: TemplateField, state: bool | None, page: int, bbox: list[float] | None, note: str) -> FieldValue:
        return FieldValue(
            field_code=tpl_field.field_code,
            name=tpl_field.label,
            raw={True: "√", False: "", None: ""}.get(state, "") if state is not None else "",
            value=state,
            value_type="bool" if state is not None else None,
            confidence=0.9 if state is not None else None,
            quality_ok=state is not None,
            source="auto",
            page_index=page,
            bbox=bbox,
            semantic_role=tpl_field.semantic_role,
            note=note,
        )

    def _empty_value(self, tpl_field: TemplateField, page: int, *, bbox: list[float] | None = None, note: str = "") -> FieldValue:
        return FieldValue(
            field_code=tpl_field.field_code,
            name=tpl_field.label,
            raw=None,
            value=None,
            value_type=None,
            confidence=None,
            quality_ok=True,
            source="auto",
            page_index=page,
            bbox=bbox,
            semantic_role=tpl_field.semantic_role,
            note=note,
        )

    # ------------------------------------------------------------------ 行对齐
    def _align_rows(self, values: Sequence[FieldValue]) -> None:
        """同一重复记录组的各字段按纵向位置对齐到同一套行号（医嘱行：内容、频次、执行时间各在一行）。"""
        heights = [f.bbox[3] - f.bbox[1] for f in values if f.bbox]
        tolerance = 0.6 * (statistics.median(heights) if heights else 0.01)
        rows: list[tuple[int, float]] = []  # (页, 行中心)：聚类得到的表格行
        for value in sorted(values, key=lambda v: (v.page_index or 0, _center_y(v))):
            if not value.bbox:
                continue  # 没有坐标的值保留原来的顺序号
            page, cy = value.page_index or 0, _center_y(value)
            nearest = min(rows, key=lambda r: abs(r[1] - cy) + (0 if r[0] == page else 10), default=None)
            if nearest is None or nearest[0] != page or abs(nearest[1] - cy) > tolerance:
                rows.append((page, cy))
        rows.sort()
        for value in values:
            if value.bbox:
                page, cy = value.page_index or 0, _center_y(value)
                value.row_index = rows.index(min(rows, key=lambda r: abs(r[1] - cy) + (0 if r[0] == page else 10)))


def _center_y(value: FieldValue) -> float:
    return (value.bbox[1] + value.bbox[3]) / 2 if value.bbox else 0.0


def compact_keep(text: str) -> str:
    """全半角统一但保留原有字符（用于在锚点后截取取值）。"""
    return unicodedata.normalize("NFKC", text or "")


__all__ = ["ExtractResult", "Line", "TemplateExtractor", "TemplateMatch", "adapt", "compact", "shift_bbox", "union_bbox"]
