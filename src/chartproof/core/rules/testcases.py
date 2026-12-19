"""规则测试用例的运行（V7 6.7、FR-21）。

用例输入是自造的结构化数据，不经过识别：
    {
      "profile": {"delivery_mode": "顺产"},
      "documents": [
        {"id": 1, "doc_type": "DC", "text": "待产单 ……",
         "fields": {"fetal_heart_times": ["2026-01-01 08:00", "2026-01-01 13:00"]}}
      ]
    }
字段值可写成字符串（自动推断类型，置信度 0.95）或完整字典（value/confidence/row_index/…）。
可选键：drop_dicts / dictionaries 覆盖词典；page_images 指定各页的签名样图类别（签名比对用）。
"""

from __future__ import annotations

import copy
import hashlib
import random
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from chartproof.core.rules.context import CaseContext, DictionarySet, DocumentContext, PageContext, TextBlock
from chartproof.core.rules.values import FieldValue, normalize, parse_date, parse_datetime, parse_number, parse_time


def infer_value(text: str) -> tuple[Any, str]:
    s = text.strip()
    if (v := parse_datetime(s)) is not None and ("-" in s or "/" in s or "年" in s):
        return v, "datetime"
    if (v := parse_date(s)) is not None:
        return v, "date"
    if (v := parse_time(s)) is not None:
        return v, "time"
    if (v := parse_number(s)) is not None and s.replace(".", "", 1).lstrip("+-").isdigit():
        return v, "number"
    return s, "text"


def _field_values(code: str, spec: Any, doc_id: int | None) -> list[FieldValue]:
    items = spec if isinstance(spec, list) else [spec]
    multiple = isinstance(spec, list) and len(spec) > 1
    out: list[FieldValue] = []
    for i, item in enumerate(items):
        if isinstance(item, dict):
            raw = item.get("raw", item.get("value"))
            value = item.get("value")
            if isinstance(value, str):
                value, vtype = (normalize(value, item["value_type"]) if item.get("value_type") else infer_value(value))
                if value is None and item.get("value_type"):
                    vtype = item["value_type"]
            else:
                vtype = item.get("value_type") or (type(value).__name__ if value is not None else None)
            out.append(
                FieldValue(
                    field_code=item.get("field_code", code),
                    name=item.get("name", code),
                    raw=raw if isinstance(raw, str) else None,
                    value=value,
                    value_type=vtype,
                    confidence=item.get("confidence", 0.95),
                    quality_ok=item.get("quality_ok", True),
                    source=item.get("source", "auto"),
                    page_index=item.get("page_index", 1),
                    bbox=item.get("bbox"),
                    row_index=item.get("row_index", i if multiple else 0),
                    document_id=doc_id,
                    semantic_role=item.get("semantic_role"),
                    confirmed=item.get("confirmed", True),
                    note=item.get("note", ""),
                )
            )
        else:
            text = "" if item is None else str(item)
            value, vtype = infer_value(text) if text else (None, None)
            out.append(
                FieldValue(
                    field_code=code,
                    name=code,
                    raw=text,
                    value=value,
                    value_type=vtype,
                    confidence=0.95,
                    page_index=1,
                    row_index=i if multiple else 0,
                    document_id=doc_id,
                )
            )
    return out


def synthetic_signature(kind: str, width: int = 192, height: int = 72) -> Any:
    """按类别画一幅“签名”样图（灰度）：白底上若干条随机折线。同一类别总是同一幅图。"""
    import numpy as np
    from PIL import Image, ImageDraw

    seed = int(hashlib.md5(kind.encode("utf-8")).hexdigest()[:8], 16)  # noqa: S324  只用于取种子
    rng = random.Random(seed)
    img = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(img)
    for _ in range(rng.randint(4, 7)):
        x, y = rng.randint(6, width // 4), rng.randint(8, height - 8)
        points = [(x, y)]
        for _ in range(rng.randint(5, 10)):
            x += rng.randint(8, 24)
            y = min(height - 5, max(5, y + rng.randint(-20, 20)))
            points.append((min(x, width - 6), y))
        draw.line(points, fill=0, width=rng.choice((2, 2, 3)), joint="curve")
    return np.asarray(img)


def build_case(spec: dict[str, Any], dictionaries: DictionarySet | None = None) -> CaseContext:
    dicts = dictionaries or DictionarySet()
    if spec.get("drop_dicts") or spec.get("dictionaries"):
        dicts = replace(dicts, entries=dict(dicts.entries))
        for dict_type in spec.get("drop_dicts", []):
            dicts.entries.pop(dict_type, None)
        for entry in spec.get("dictionaries", []):
            dicts.entries[entry["dict_type"]] = [{"term": entry["term"], "aliases": list(entry.get("aliases") or []), "attrs": dict(entry.get("attrs") or {})}]
    docs: list[DocumentContext] = []
    for i, d in enumerate(spec.get("documents", [])):
        fields: list[FieldValue] = []
        for code, fspec in (d.get("fields") or {}).items():
            fields.extend(_field_values(code, fspec, d.get("id", i + 1)))
        pages: list[PageContext] = []
        for p in d.get("pages", []):
            blocks = [
                TextBlock(b["text"], b.get("bbox", [0, 0, 1, 1]), b.get("confidence"), b.get("source", "ocr"), j)
                for j, b in enumerate(p.get("blocks", []))
            ]
            pages.append(PageContext(p.get("page_index", len(pages) + 1), p.get("width"), p.get("height"), p.get("image_path"), blocks))
        if not pages and d.get("text"):
            lines = d["text"].split("\n")
            pages = [PageContext(1, 1000, 1400, None, [TextBlock(line, [0.05, 0.02, 0.95, 0.98], 0.95, "text_pdf", j) for j, line in enumerate(lines)])]
        docs.append(
            DocumentContext(
                id=d.get("id", i + 1),
                title=d.get("title", d.get("doc_type", "")),
                doc_type=d.get("doc_type"),
                doc_type_name=d.get("doc_type_name", d.get("doc_type", "")),
                pages=pages,
                fields=fields,
                template_version=d.get("template_version"),
            )
        )
    return CaseContext(
        case_id=spec.get("case_id", 1),
        case_code=spec.get("case_code", "TEST"),
        profile=dict(spec.get("profile") or {}),
        documents=docs,
        dictionaries=dicts,
        current_year=spec.get("current_year", date.today().year),
    )


@dataclass
class CaseRun:
    """用例运行结果：主状态、原因说明、成立条目的消息（用于差异原因）。"""

    status: str
    reason: str = ""
    messages: list[str] = field(default_factory=list)


def run_test_case_detail(engine, rule, spec: dict[str, Any]) -> CaseRun:
    """运行一个用例。草稿、停用的规则在测试里照常执行。"""
    case = build_case(spec, getattr(engine, "dictionaries", None))
    runner = engine
    images = spec.get("page_images")
    if images:
        runner = copy.copy(engine)
        runner.page_image_fn = lambda _doc_id, page_index: synthetic_signature(images[str(page_index)]) if str(page_index) in images else None
    results = runner.run_case([rule], case, include_inactive=True)
    order = {"error": 0, "hit": 1, "needs_review": 2, "hint": 3, "skipped": 4, "miss": 5}
    if not results:
        return CaseRun("skipped", "没有产生执行结果")
    best = min(results, key=lambda r: order.get(r.status, 9))
    return CaseRun(best.status, best.reason, [o.message for o in best.outs])


def run_test_case(engine, rule, spec: dict[str, Any]) -> str:
    """返回规则状态：hit / miss / needs_review / hint / skipped / error。"""
    return run_test_case_detail(engine, rule, spec).status


__all__ = ["CaseRun", "build_case", "infer_value", "run_test_case", "run_test_case_detail", "synthetic_signature"]
