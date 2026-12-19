"""规则求值上下文：患者组、文书、页面、词典、名册（Qt 无关，可在测试里直接构造）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chartproof.core.rules.values import FieldValue

PROFILE_KEYS = ("delivery_mode", "analgesia", "critical", "surgery", "newborn_transfer", "discharged", "fetus_count")

PROFILE_LABELS = {
    "delivery_mode": "分娩方式",
    "analgesia": "无痛分娩",
    "critical": "下病重或转 ICU",
    "surgery": "手术",
    "newborn_transfer": "新生儿转科",
    "discharged": "已出院",
    "fetus_count": "胎数",
}


@dataclass
class TextBlock:
    text: str
    bbox: list[float]  # 归一化 [x1, y1, x2, y2]
    confidence: float | None = None
    source: str = "ocr"  # text_pdf / ocr / ai / manual
    index: int = 0


@dataclass
class PageContext:
    page_index: int
    width: int | None = None
    height: int | None = None
    image_path: str | None = None
    blocks: list[TextBlock] = field(default_factory=list)
    is_text_pdf: bool = False
    text_layer_status: str | None = None
    pipeline: str | None = None
    mean_confidence: float | None = None
    quality_flags: list[str] = field(default_factory=list)
    page_id: int | None = None


@dataclass
class DocumentContext:
    id: int
    title: str = ""
    doc_type: str | None = None  # 文书类型编码；None 表示未分类
    doc_type_name: str = ""
    pages: list[PageContext] = field(default_factory=list)
    fields: list[FieldValue] = field(default_factory=list)
    status: str = "pending"
    template_version: str | None = None
    import_time: str | None = None

    def field(self, code: str) -> list[FieldValue]:
        """按字段编码取值；取不到时按跨文书语义角色取。"""
        values = [f for f in self.fields if f.field_code == code]
        if not values:
            values = [f for f in self.fields if f.semantic_role == code]
        return values

    def has_field(self, code: str) -> bool:
        return any(f.field_code == code or f.semantic_role == code for f in self.fields)

    def first(self, code: str) -> FieldValue | None:
        values = self.field(code)
        return values[0] if values else None

    def rows(self, codes: list[str]) -> dict[int, dict[str, FieldValue]]:
        """按行号聚合重复记录（表格行）。"""
        out: dict[int, dict[str, FieldValue]] = {}
        for code in codes:
            for f in self.field(code):
                out.setdefault(f.row_index, {})[code] = f
        return out

    @property
    def text(self) -> str:
        return "\n".join(b.text for p in self.pages for b in p.blocks if b.text)

    def blocks(self) -> list[tuple[PageContext, TextBlock]]:
        return [(p, b) for p in self.pages for b in p.blocks]


@dataclass
class DictionarySet:
    """词典快照：dict_type -> 词条列表。词条：term, aliases, attrs, enabled。"""

    entries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: list[dict[str, Any]]) -> DictionarySet:
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if not r.get("enabled", True):
                continue
            out.setdefault(r["dict_type"], []).append(
                {
                    "term": r["term"],
                    # 预置数据用 aliases/attrs，数据库行用 aliases_json/attrs_json（仓储已解码）
                    "aliases": list(r.get("aliases") if r.get("aliases") is not None else r.get("aliases_json") or []),
                    "attrs": dict(r.get("attrs") if r.get("attrs") is not None else r.get("attrs_json") or {}),
                }
            )
        return cls(entries=out)

    def terms(self, dict_type: str) -> list[dict[str, Any]]:
        return self.entries.get(dict_type, [])

    def lookup(self, dict_type: str, text: str | None) -> dict[str, Any] | None:
        """按词条或别名精确/包含匹配。"""
        if not text:
            return None
        text = text.strip()
        for e in self.entries.get(dict_type, []):
            if text == e["term"] or text in e["aliases"]:
                return e
        for e in self.entries.get(dict_type, []):
            names = [e["term"], *e["aliases"]]
            if any(n and n in text for n in names):
                return e
        return None

    def allowed_values(self, dict_type: str, attr: str) -> list[str]:
        out: list[str] = []
        for e in self.entries.get(dict_type, []):
            out.extend(e["attrs"].get(attr, []) or [])
        return out


@dataclass
class CaseContext:
    case_id: int
    case_code: str = ""
    patient_name: str | None = None
    inpatient_no: str | None = None
    profile: dict[str, Any] = field(default_factory=dict)
    documents: list[DocumentContext] = field(default_factory=list)
    dictionaries: DictionarySet = field(default_factory=DictionarySet)
    roster: list[dict[str, Any]] = field(default_factory=list)
    current_year: int | None = None

    def docs_of(self, type_codes: list[str] | None = None) -> list[DocumentContext]:
        if not type_codes:
            return list(self.documents)
        wanted = {c.upper() for c in type_codes}
        return [d for d in self.documents if d.doc_type and d.doc_type.upper() in wanted]

    def profile_filled(self, keys: list[str]) -> bool:
        return all(self.profile.get(k) is not None for k in keys)

    def matches(self, cond: dict[str, Any] | None) -> bool | None:
        """按病例概况过滤；概况未填写时返回 None（表示无法判断）。"""
        if not cond:
            return True
        for key, expected in cond.items():
            actual = self.profile.get(key)
            if actual is None:
                return None
            if isinstance(expected, list):
                if str(actual) not in {str(x) for x in expected}:
                    return False
            elif isinstance(expected, bool):
                if bool(actual) != expected:
                    return False
            elif str(actual) != str(expected):
                return False
        return True


@dataclass
class Evidence:
    document_id: int | None
    page_index: int | None
    bbox: list[float] | None
    text: str
    source: str = "rule"

    def to_dict(self) -> dict[str, Any]:
        return {"document_id": self.document_id, "page_index": self.page_index, "bbox": self.bbox, "text": self.text}


def evidence_of(f: FieldValue, text: str | None = None) -> Evidence:
    return Evidence(f.document_id, f.page_index, f.bbox, text if text is not None else (f.raw or f.display()))


def loc_key(rule_no: str, document_id: int | None, page_index: int | None, bbox: list[float] | None, row: int | None = None) -> str:
    """问题/复核项的位置键：重跑后用它保留同一位置的人工处理标记。"""
    parts = [rule_no, str(document_id or ""), str(page_index if page_index is not None else "")]
    if bbox:
        parts.append(",".join(f"{v:.3f}" for v in bbox))
    elif row is not None:
        parts.append(f"r{row}")
    else:
        parts.append("doc")
    return ":".join(parts)


def page_pixels(image_path: str | Path | None):
    """按需加载页面图像（灰度 numpy 数组）；只在需要图像判读时调用。"""
    if not image_path:
        return None
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as im:
        return np.asarray(im.convert("L"))
