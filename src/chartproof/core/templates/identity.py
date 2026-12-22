"""表头身份识别与文书类型建议（V7 FR-02、FR-05）。

不依赖模板：按常见表头写法在首页文字里找姓名、住院号、床号、科室、入院日期。
识别结果只作建议：归组以人工确认为准；表头身份与患者组登记信息不一致时生成复核项“疑似非本患者文书”，不自动判为问题。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from chartproof.core.templates.extract import Line

# 字段 → 正则（在“用空格连起来的表头文字”上匹配）
IDENTITY_PATTERNS: dict[str, str] = {
    # 姓名长度不定：从标签后起做最短匹配，直到遇到空白或下一个标签（性别、年龄、床号……）为止
    "patient_name": r"姓\s*名\s*[:：]?\s*([\u4e00-\u9fa5]{1,6}?[·•・]?[\u4e00-\u9fa5]{0,4}?)(?=\s|性\s*别|年\s*龄|床|科|住\s*院|入\s*院|$)",
    "inpatient_no": r"(?:住院号|病案号|住院病历号|登记号)\s*[:：]?\s*([A-Za-z0-9_\-]{4,20})",
    "bed_no": r"(?:床\s*位\s*号|床\s*号|床\s*位)\s*[:：]?\s*([A-Za-z0-9\u4e00-\u9fa5]{1,8}?)(?=\s|病案|姓名|年龄|性别|科室|病区|$)",
    "department": r"(?:科\s*室|病\s*区|病\s*房|科\s*别)\s*[:：]?\s*([\u4e00-\u9fa5A-Za-z0-9]{2,16}?)(?=\s|住|床|姓|性|年|入|$)",
    "admission_datetime": r"入\s*院(?:日\s*期|时\s*间)\s*[:：]?\s*([0-9](?:\s*[0-9]){3}\s*[-/.年]\s*[0-9](?:\s*[0-9])?\s*[-/.月]\s*[0-9](?:\s*[0-9])?\s*日?(?:\s*[0-9](?:\s*[0-9])?\s*时(?:\s*[0-9](?:\s*[0-9])?\s*分?)?)?)",
    "sex": r"性\s*别\s*[:：]?\s*(男|女)",
    "age": r"年\s*龄\s*[:：]?\s*([0-9](?:\s*[0-9]){0,2})\s*岁?",
}

IDENTITY_LABELS = {
    "patient_name": "姓名",
    "inpatient_no": "住院号",
    "bed_no": "床号",
    "department": "科室/病区",
    "admission_datetime": "入院时间",
    "sex": "性别",
    "age": "年龄",
}

# 归组时比对的标识字段：不一致即提示“疑似非本患者文书”
MATCH_KEYS = ("patient_name", "inpatient_no")

# 文书类型 → 标题、表头里的特征词（HIS 导出的标题常为图形文字，需同时覆盖表头栏目名与常用文件名）
DOC_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "TW": ("体温单", "体温记录单", "体温脉搏记录", "体温记录"),
    "YZ": ("医嘱单", "长期医嘱", "临时医嘱", "医嘱记录"),
    "FM": ("分娩记录", "分娩单", "分娩记录单", "宫缩规律时间", "胎儿娩出时间", "接生者"),
    "CC": ("产程记录", "产程单", "产程图", "先露位置", "先露", "宫颈扩张", "宫口扩张"),
    "CY": ("催产引产记录", "催产引产", "引产记录", "催产素静滴", "催产素", "催产单", "催产记录", "用药后", "滴数"),
    "XSE": ("新生儿出生记录", "出生记录", "新生儿记录", "新生儿出生", "新生儿", "婴儿记录", "出生时间", "阿氏积分"),
    "DC": ("住院待产护理记录", "待产记录", "待产单", "入院方式", "生育史"),
    "HC": ("产房分娩安全核查表", "安全核查", "护理核查单", "核查单", "护理核查", "确定临产", "准备接产", "分娩后2小时"),
    "HL": ("一般护理记录", "护理记录单"),
    "TZ": ("生命体征记录单", "生命体征观察单", "生命体征记录", "生命体征观察", "生命体征", "心电监护", "体征单", "监护记录", "瞳孔变化"),
    "XT": ("血糖（POCT）报告单", "血糖(POCT)报告单", "血糖记录单", "血糖监测", "血糖记录", "血糖单", "血糖"),
    "BZ": ("病重（病危）患者护理记录单", "病重(病危)患者护理记录单", "病情变化及护理记录", "危重患者护理记录", "病重患者护理记录", "病危患者护理记录", "病重护理", "病危护理", "危重单", "病重单", "病重", "病危"),
}

_COMPILED = {k: re.compile(v) for k, v in IDENTITY_PATTERNS.items()}


@dataclass
class IdentityGuess:
    values: dict[str, str] = field(default_factory=dict)  # 字段 → 识别出的原文
    boxes: dict[str, list[float]] = field(default_factory=dict)  # 命中位置（归一化）
    confidences: dict[str, float] = field(default_factory=dict)
    page_index: int = 1

    def filled(self) -> dict[str, str]:
        return {k: v for k, v in self.values.items() if v}

    def __bool__(self) -> bool:
        return bool(self.filled())


def _squash(text: str) -> str:
    """全半角统一；标签内的空白保留（正则已允许），其余多余空白压成一个。"""
    import unicodedata

    return re.sub(r"[ \t\u3000]+", " ", unicodedata.normalize("NFKC", text or ""))


def recognize_identity(pages: Mapping[int, Sequence[Line]]) -> IdentityGuess:
    """从首页识别患者标识：先看页面上部 30%（表头通常在这里），识别不全再看整页。"""
    guess = IdentityGuess()
    if not pages:
        return guess
    first_page = min(pages)
    lines = _reading_order(pages[first_page])
    guess.page_index = first_page
    top = min((ln.y1 for ln in lines), default=0.0)
    bottom = max((ln.y2 for ln in lines), default=0.0)
    header = [ln for ln in lines if ln.cy <= top + 0.3 * (bottom - top)]
    for region_lines in ([header] if header else []) + [lines]:
        text = _squash(" ".join(ln.text for ln in region_lines))
        for key, rx in _COMPILED.items():
            if guess.values.get(key):
                continue
            match = rx.search(text)
            if not match or not match.group(1).strip():
                continue
            guess.values[key] = re.sub(r"\s+", "", match.group(1).strip()) if key == "age" else match.group(1).strip()
            hit_lines = _lines_of_match(region_lines, match.group(0))
            if hit_lines:
                guess.boxes[key] = [min(ln.x1 for ln in hit_lines), min(ln.y1 for ln in hit_lines), max(ln.x2 for ln in hit_lines), max(ln.y2 for ln in hit_lines)]
                confs = [ln.confidence for ln in hit_lines if ln.confidence is not None]
                guess.confidences[key] = sum(confs) / len(confs) if confs else 1.0
        if all(guess.values.get(k) for k in ("patient_name", "inpatient_no")):
            break
    return guess


def _reading_order(lines: Sequence[Line]) -> list[Line]:
    """按“行（同一水平线）→ 从左到右”排序；不同字号的标签与取值在同一行内不会被拆开看错顺序。"""
    rows: list[list[Any]] = []
    for line in sorted(lines, key=lambda ln: (ln.cy, ln.x1)):
        if rows and abs(line.cy - rows[-1][0]) <= max(0.006, 0.6 * max(line.height, 0.001)):
            rows[-1][1].append(line)
        else:
            rows.append([line.cy, [line]])
    ordered: list[Line] = []
    for _, row in rows:
        ordered.extend(sorted(row, key=lambda ln: ln.x1))
    return ordered


def _lines_of_match(lines: Sequence[Line], matched: str) -> list[Line]:
    """命中文字落在哪几行：优先取命中串里最后一段（取值所在的那一行）。"""
    parts = matched.strip().split()
    tail = parts[-1][-2:] if parts else matched.strip()[-2:]
    hits = [ln for ln in lines if tail and tail in ln.text]
    if hits:
        return hits
    head = matched.strip()[:2]
    return [ln for ln in lines if head and head in ln.text] or []


def _norm(value: Any) -> str:
    import unicodedata

    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).upper()


def identity_mismatch(guess: IdentityGuess | None, registered: Mapping[str, Any]) -> list[dict[str, Any]]:
    """表头标识与患者组登记信息的差异（两者都有值且不相同才算）。"""
    if not guess:
        return []
    out = []
    for key in MATCH_KEYS:
        seen = _norm(guess.values.get(key))
        expected = _norm(registered.get(key))
        if seen and expected and seen != expected:
            out.append({"key": key, "label": IDENTITY_LABELS[key], "seen": guess.values[key], "registered": registered.get(key)})
    return out


@dataclass
class DocTypeSuggestion:
    code: str
    name: str
    score: float
    reason: str

    @property
    def confidence(self) -> str:
        return "高" if self.score >= 3 else ("中" if self.score >= 1.5 else "低")


def suggest_doc_type(filename: str, pages: Mapping[int, Sequence[Line]], doc_types: Mapping[str, str]) -> list[DocTypeSuggestion]:
    """按文书标题、表头特征词和文件名给出文书类型建议，得分高的在前；没有线索时返回空列表。"""
    from pathlib import Path

    stem = _norm(Path(filename).stem) if filename else ""
    first_page = min(pages, default=None)
    header_text = body_text = ""
    if first_page is not None:
        lines = sorted(pages[first_page], key=lambda ln: ln.y1)
        if lines:
            top = lines[0].y1 + 0.2 * (max(ln.y2 for ln in lines) - lines[0].y1)
            header_text = _norm(" ".join(ln.text for ln in lines if ln.y1 <= top))
            body_text = _norm(" ".join(ln.text for ln in lines))
    suggestions: list[DocTypeSuggestion] = []
    for code, keywords in DOC_TYPE_KEYWORDS.items():
        if code not in doc_types:
            continue
        score, reasons = 0.0, []
        # 标题里的特征词最可信：越靠前、越具体、命中的特征词越多，得分越高；文件名和正文只作旁证
        hits = [k for k in keywords if k in header_text]
        if hits:
            distinct = [k for k in hits if not any(k != other and k in other for other in hits)]  # “护理记录”包含在“护理记录单”里，只算一个
            position = min(header_text.index(k) for k in hits)
            score += 3 + max(0.0, 1 - position / 10) + min(len(max(hits, key=len)), 6) / 20 + 0.5 * (len(distinct) - 1)
            reasons.append(f"标题含“{hits[0]}”")
        else:
            body_hits = [k for k in keywords if k in body_text]
            if body_hits:
                distinct = [k for k in body_hits if not any(k != other and k in other for other in body_hits)]
                score += min(2.0, 0.75 + 0.25 * (len(distinct) - 1))
                reasons.append("正文含特征词")
        named = next((k for k in keywords if k in stem), None)
        if named:
            score += 0.8 + (0.7 if len(named) >= 3 and stem == _norm(named) else 0.0)
            reasons.append(f"文件名含“{named}”")
        if score > 0:
            suggestions.append(DocTypeSuggestion(code, doc_types[code], round(score, 2), "；".join(reasons)))
    return sorted(suggestions, key=lambda s: -s.score)


__all__ = [
    "DOC_TYPE_KEYWORDS",
    "IDENTITY_LABELS",
    "IDENTITY_PATTERNS",
    "MATCH_KEYS",
    "DocTypeSuggestion",
    "IdentityGuess",
    "identity_mismatch",
    "recognize_identity",
    "suggest_doc_type",
]
