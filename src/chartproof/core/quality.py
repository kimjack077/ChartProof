"""识别质量检查（V7 FR-10）：页级与字段级。

阈值在真实样本到位前为临时值（界面标注“临时值”），按文书类型和字段分别配置。
质量不通过只生成复核项或标黄，不自动判错。
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from chartproof.core.templates.extract import Line

PAGE_NUMBER = re.compile(r"第\s*(\d{1,3})\s*页")
TOTAL_PAGES = re.compile(r"共\s*(\d{1,3})\s*页")

FLAG_LABELS = {
    "empty_page": "空文本页",
    "few_blocks": "文字块过少",
    "low_confidence": "平均置信度过低",
    "blurry": "页面模糊",
    "low_resolution": "分辩率不足（短边偏小）",
    "skewed": "页面歪斜",
    "text_layer_absent": "无文本层（已转图片识别）",
    "text_layer_garbled": "文本层无效（已转图片识别）",
    "page_number_gap": "页码不连续",
    "double_page_split": "一图两页，已拆分",
}

# 临时默认值（真实样本到位前）
DEFAULTS = {
    "page_min_blocks": 5,
    "page_min_mean_confidence": 0.6,
    "min_blur": 60.0,
    "min_short_side": 800,
    "max_skew": 1.5,
}


def page_quality(
    lines: Sequence[Line],
    *,
    image: Any = None,
    settings: Mapping[str, Any] | None = None,
    extra_flags: Sequence[str] = (),
) -> list[str]:
    """页级检查，返回质量标记列表（空列表表示通过）。

    image 给出时才做模糊和分辨率检查（灰度或 BGR 数组）。
    """
    cfg = {**DEFAULTS, **{k: v for k, v in (settings or {}).items() if v is not None}}
    flags: list[str] = []
    texts = [ln.text.strip() for ln in lines if ln.text and ln.text.strip()]
    if not texts:
        flags.append("empty_page")
    elif len(texts) < int(cfg["page_min_blocks"]):
        flags.append("few_blocks")
    confidences = [ln.confidence for ln in lines if ln.confidence is not None]
    if confidences and statistics.fmean(confidences) < float(cfg["page_min_mean_confidence"]):
        flags.append("low_confidence")
    if image is not None:
        from chartproof.core.imaging.preprocess import estimate_blur, to_gray

        gray = to_gray(image)
        short = min(gray.shape[:2])
        if short < int(cfg["min_short_side"]):
            flags.append("low_resolution")
        if texts and estimate_blur(gray) < float(cfg["min_blur"]):
            flags.append("blurry")
    flags.extend(f for f in extra_flags if f not in flags)
    return flags


def describe_flags(flags: Sequence[str]) -> str:
    return "、".join(FLAG_LABELS.get(f, f) for f in flags)


def page_number_problems(pages: Mapping[int, Sequence[Line]]) -> list[str]:
    """按页面上印制的页码检查连续性（没有印页码时不判断）。"""
    printed: list[tuple[int, int]] = []  # (文书页序号, 印制的页码)
    total: int | None = None
    for page_index in sorted(pages):
        for ln in pages[page_index]:
            m_total = TOTAL_PAGES.search(ln.text)
            if m_total and total is None:
                total = int(m_total.group(1))
            m = PAGE_NUMBER.search(ln.text)
            if m:
                printed.append((page_index, int(m.group(1))))
                break
    if len(printed) < 2:
        return []
    numbers = [n for _, n in printed]
    problems: list[str] = []
    if numbers != sorted(numbers) or len(set(numbers)) != len(numbers):
        problems.append("页码顺序不对或重复")
    gaps = [(a, b) for a, b in zip(numbers, numbers[1:], strict=False) if b - a != 1]
    if gaps:
        problems.append("页码不连续：" + "、".join(f"{a}→{b}" for a, b in gaps[:4]))
    if total is not None and (numbers[-1] < total or any(n > total for n in numbers)):
        problems.append(f"印刷页码共 {total} 页，实际只见到第 {numbers[-1]} 页")
    return problems


def mean_confidence(lines: Sequence[Line]) -> float | None:
    values = [ln.confidence for ln in lines if ln.confidence is not None]
    return round(statistics.fmean(values), 4) if values else None


__all__ = ["DEFAULTS", "FLAG_LABELS", "describe_flags", "mean_confidence", "page_number_problems", "page_quality"]
