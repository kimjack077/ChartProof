"""字段值与归一化（V7 1.3、FR-18）。

每个字段值带来源、置信度、质量和位置；规则引擎只消费这里的 FieldValue。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

TRUE_WORDS = {"是", "有", "已", "√", "✓", "☑", "●", "■", "×", "x", "X", "*", "1", "y", "yes", "true"}
FALSE_WORDS = {"否", "无", "未", "□", "○", "0", "n", "no", "false"}

_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?")
_DATE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_DATE_COMPACT = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
_TIME = re.compile(r"(\d{1,2})\s*[:：时点]\s*(\d{1,2})")


def nfkc(text: str | None) -> str:
    """全角转半角、兼容字符统一（全角冒号、全角数字等）。"""
    return unicodedata.normalize("NFKC", text or "")


def parse_number(text: str | None) -> float | None:
    m = _NUM.search(nfkc(text))
    return float(m.group(0)) if m else None


def parse_date(text: str | None) -> date | None:
    s = nfkc(text)
    m = _DATE.search(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = _DATE_COMPACT.search(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def parse_time(text: str | None) -> time | None:
    m = _TIME.search(nfkc(text))
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def parse_datetime(text: str | None) -> datetime | None:
    """“2026-11-28 15:44”“2026/11/28 15:44:10”“2026年11月28日15时44分”。"""
    s = nfkc(text)
    d = parse_date(s)
    t = parse_time(s[s.find(str(d.year)):]) if d else None
    if d is None:
        return None
    if t is None:
        return datetime(d.year, d.month, d.day)
    sec = 0
    tail = s[s.find(str(d.year)):]
    m = re.search(r"\d{1,2}:\d{2}:(\d{2})", tail)
    if m:
        sec = int(m.group(1))
    return datetime(d.year, d.month, d.day, t.hour, t.minute, sec)


def parse_bool(text: str | None) -> bool | None:
    s = nfkc(text).strip()
    if not s:
        return None
    if s in TRUE_WORDS:
        return True
    if s in FALSE_WORDS:
        return False
    return None


def normalize(raw: str | None, data_type: str) -> tuple[Any, str | None]:
    """按数据类型归一化；返回 (值, 值类型)。无法解析返回 (None, None)。"""
    if raw is None:
        return None, None
    text = nfkc(raw).strip()
    if text == "":
        return None, None
    if data_type == "number":
        value = parse_number(text)
        return (value, "number") if value is not None else (None, None)
    if data_type == "date":
        value = parse_date(text)
        return (value, "date") if value else (None, None)
    if data_type == "time":
        value = parse_time(text)
        return (value, "time") if value else (None, None)
    if data_type == "datetime":
        value = parse_datetime(text)
        return (value, "datetime") if value else (None, None)
    if data_type == "bool":
        value = parse_bool(text)
        return (value, "bool") if value is not None else (None, None)
    return text, "text"


def format_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M") if (value.hour or value.minute) else value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@dataclass
class FieldValue:
    field_code: str
    name: str = ""
    raw: str | None = None
    value: Any = None
    value_type: str | None = None
    confidence: float | None = None
    quality_ok: bool = True
    source: str = "auto"  # auto / ai / manual
    page_index: int | None = None
    bbox: list[float] | None = None
    row_index: int = 0
    document_id: int | None = None
    semantic_role: str | None = None
    confirmed: bool = True  # AI 来源的值须人工确认后才算可信
    note: str = ""
    block_ids: list[int] = field(default_factory=list)  # 取值来源的文字块（ocr_block.id），校正界面定位用

    @property
    def empty(self) -> bool:
        if self.value is None:
            return True
        return isinstance(self.value, str) and self.value.strip() == ""

    def display(self) -> str:
        return format_value(self.value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_code": self.field_code,
            "name": self.name,
            "raw": self.raw,
            "value": format_value(self.value),
            "value_type": self.value_type,
            "confidence": self.confidence,
            "quality_ok": self.quality_ok,
            "source": self.source,
            "page_index": self.page_index,
            "bbox": self.bbox,
            "row_index": self.row_index,
            "document_id": self.document_id,
            "semantic_role": self.semantic_role,
            "confirmed": self.confirmed,
            "note": self.note,
            "block_ids": list(self.block_ids),
        }


@dataclass
class FieldSpec:
    """模板里的字段定义（提取阶段使用）。"""

    field_code: str
    name: str = ""
    data_type: str = "text"  # text/number/date/time/datetime/bool/enum/repeating_group
    region_type: str = "text"  # text/checkbox/signature/curve
    unit: str | None = None
    required: bool = False
    page_index: int | str = 1
    bbox: list[float] | None = None
    strategy: dict[str, Any] = field(default_factory=dict)
    min_confidence: float | None = None
    on_low_confidence: str = "needs_review"
    semantic_role: str | None = None
    options: list[str] = field(default_factory=list)
    repeating: bool = False


def values_from_dicts(items: list[dict[str, Any]]) -> list[FieldValue]:
    """从数据库行或测试输入构造 FieldValue（值用格式化字符串或原始 JSON 类型）。"""
    out: list[FieldValue] = []
    for item in items:
        value = item.get("value")
        vtype = item.get("value_type")
        if isinstance(value, str) and value and vtype:
            value, _ = normalize(value, vtype)
        out.append(
            FieldValue(
                field_code=item["field_code"],
                name=item.get("name", ""),
                raw=item.get("raw", item.get("value") if isinstance(item.get("value"), str) else None),
                value=value,
                value_type=vtype,
                confidence=item.get("confidence"),
                quality_ok=item.get("quality_ok", True),
                source=item.get("source", "auto"),
                page_index=item.get("page_index"),
                bbox=item.get("bbox"),
                row_index=item.get("row_index", 0),
                document_id=item.get("document_id"),
                semantic_role=item.get("semantic_role"),
                confirmed=item.get("confirmed", True),
                note=item.get("note", ""),
            )
        )
    return out
