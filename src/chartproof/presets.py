"""预置数据加载（V7 FR-16、FR-21、FR-46、8.7）。

预置包随安装包发布：文书类型、94 类问题类型、现场勾选表、字段名称、词典、规则台账、质量评价标准台账。
启动时逐个文件校验数据结构；任何一处不合格都抛出 PresetError，指明文件与原因，不静默使用错误配置。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from chartproof.core.rules.context import DictionarySet
from chartproof.core.rules.model import Rule
from chartproof.core.templates.model import DocTemplate


class PresetError(Exception):
    """预置数据不合格。file 为文件名，reason 为中文原因。"""

    def __init__(self, file: str, reason: str):
        super().__init__(f"{file}：{reason}")
        self.file = file
        self.reason = reason


QUALITY_DISPOSITION_LABELS = {
    "mapped": "已映射现有规则",
    "candidate": "候选新增规则（待确认）",
    "manual": "仅人工检查",
    "out_of_scope": "不适用/超出范围",
}
QUALITY_DISPOSITIONS = tuple(QUALITY_DISPOSITION_LABELS)


@dataclass
class PresetPack:
    directory: Path
    version: int = 0
    doc_types: list[dict[str, Any]] = field(default_factory=list)
    problem_types: list[dict[str, Any]] = field(default_factory=list)
    check_items: list[dict[str, Any]] = field(default_factory=list)
    field_names: dict[str, str] = field(default_factory=dict)
    dictionaries: list[dict[str, Any]] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    quality_standards: list[dict[str, Any]] = field(default_factory=list)

    @property
    def pack_version(self) -> int:
        return self.version

    def field_label(self, code: str) -> str:
        return self.field_names.get(code, code)

    def doc_type_label(self, code: str) -> str:
        return next((d["name"] for d in self.doc_types if d["code"] == code.upper()), code)

    def doc_type_name(self, code: str) -> str:
        return self.doc_type_label(code)

    def dictionary_set(self, extra_rows: list[dict[str, Any]] | None = None) -> DictionarySet:
        rows = [*self.dictionaries, *(extra_rows or [])]
        return DictionarySet.from_rows([{**r, "aliases": r.get("aliases"), "attrs": r.get("attrs")} for r in rows])

    def rule_by_no(self, rule_no: str) -> Rule | None:
        return next((r for r in self.rules if r.rule_no == rule_no), None)


def _read_json(directory: Path, filename: str) -> Any:
    path = directory / filename
    if not path.exists():
        raise PresetError(filename, "文件不存在")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PresetError(filename, f"不是有效的 JSON 文件（{exc}）") from exc


def _require(data: Any, filename: str, key: str, kind: type) -> list | dict:
    if not isinstance(data, dict) or key not in data:
        raise PresetError(filename, f"缺少顶层字段“{key}”")
    value = data[key]
    if not isinstance(value, kind):
        raise PresetError(filename, f"顶层字段“{key}”的类型应为 {kind.__name__}")
    return value


def _check_keys(items: list, filename: str, section: str, keys: tuple[str, ...]) -> None:
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise PresetError(filename, f"{section}第 {index} 项不是对象")
        missing = [k for k in keys if item.get(k) in (None, "")]
        if missing:
            raise PresetError(filename, f"{section}第 {index} 项缺少必填字段 {missing}")


def _unique(items: list, filename: str, section: str, key: str) -> None:
    seen: set[Any] = set()
    for item in items:
        value = item.get(key)
        if value in seen:
            raise PresetError(filename, f"{section}的“{key}”重复：{value}")
        seen.add(value)


def _validation_message(exc: ValidationError, limit: int = 3) -> str:
    parts: list[str] = []
    for err in exc.errors()[:limit]:
        where = ".".join(str(x) for x in err["loc"]) or "(根)"
        parts.append(f"{where}：{err['msg']}")
    more = exc.error_count() - limit
    return "；".join(parts) + (f"（另有 {more} 处）" if more > 0 else "")


def load_presets(directory: str | Path) -> PresetPack:
    """读取并校验预置包。校验失败抛 PresetError。"""
    directory = Path(directory)
    if not directory.is_dir():
        raise PresetError(str(directory), "预置数据目录不存在")

    doc_data = _read_json(directory, "doc_types.json")
    doc_types = _require(doc_data, "doc_types.json", "doc_types", list)
    _check_keys(doc_types, "doc_types.json", "文书类型", ("code", "abbreviation", "name"))
    _unique(doc_types, "doc_types.json", "文书类型", "code")
    codes = {d["code"] for d in doc_types}

    pt_data = _read_json(directory, "problem_types.json")
    problem_types = _require(pt_data, "problem_types.json", "problem_types", list)
    _check_keys(problem_types, "problem_types.json", "问题类型", ("no", "doc_type_code", "name", "tier"))
    _unique(problem_types, "problem_types.json", "问题类型", "no")
    type_nos = {p["no"] for p in problem_types}

    ci_data = _read_json(directory, "check_items.json")
    check_items = _require(ci_data, "check_items.json", "check_items", list)
    _check_keys(check_items, "check_items.json", "勾选表", ("id", "doc_type_code", "seq", "text"))
    _unique(check_items, "check_items.json", "勾选表", "id")

    fn_data = _read_json(directory, "field_names.json")
    field_names = _require(fn_data, "field_names.json", "field_names", dict)
    if not all(isinstance(k, str) and isinstance(v, str) and k for k, v in field_names.items()):
        raise PresetError("field_names.json", "字段名称表应为“编码 → 中文名”的字典")

    dc_data = _read_json(directory, "dictionaries.json")
    dictionaries = _require(dc_data, "dictionaries.json", "dictionaries", list)
    _check_keys(dictionaries, "dictionaries.json", "词典", ("dict_type", "term"))
    for d in dictionaries:
        if not isinstance(d.get("aliases", []), list) or not isinstance(d.get("attrs", {}), dict):
            raise PresetError("dictionaries.json", f"词条“{d['term']}”的 aliases 应为列表、attrs 应为字典")

    ru_data = _read_json(directory, "rules.json")
    raw_rules = _require(ru_data, "rules.json", "rules", list)
    rules: list[Rule] = []
    for index, raw in enumerate(raw_rules, start=1):
        label = f"第 {index} 条规则（{raw.get('rule_no', '无编号') if isinstance(raw, dict) else '格式错误'}）"
        try:
            rule = Rule.model_validate(raw)
        except ValidationError as exc:
            raise PresetError("rules.json", f"{label}结构校验失败：{_validation_message(exc)}") from exc
        unknown_docs = [code for code in rule.doc_types if code != "*" and code.upper() not in codes]
        unknown_types = [no for no in rule.problem_types if no not in type_nos]
        if unknown_docs:
            raise PresetError("rules.json", f"{label}引用了不存在的文书类型 {unknown_docs}")
        if unknown_types:
            raise PresetError("rules.json", f"{label}引用了不存在的问题类型 {unknown_types}")
        rules.append(rule)
    _unique([r.model_dump() for r in rules], "rules.json", "规则", "rule_no")

    rule_nos = {r.rule_no for r in rules}
    for item in check_items:
        missing = [x for x in item.get("rules", []) if x not in rule_nos]
        if missing:
            raise PresetError("check_items.json", f"勾选表第 {item['id']} 项引用了不存在的规则 {missing}")
    for p in problem_types:
        if p["doc_type_code"] not in codes:
            raise PresetError("problem_types.json", f"问题类型第 {p['no']} 项的文书类型“{p['doc_type_code']}”不存在")
    for item in check_items:
        if item["doc_type_code"] not in codes:
            raise PresetError("check_items.json", f"勾选表第 {item['id']} 项的文书类型“{item['doc_type_code']}”不存在")

    qs_data = _read_json(directory, "quality_standards.json")
    quality_standards = _require(qs_data, "quality_standards.json", "standards", list)
    _check_keys(quality_standards, "quality_standards.json", "质量评价标准", ("id", "seq", "category", "text", "disposition"))
    _unique(quality_standards, "quality_standards.json", "质量评价标准", "id")
    _unique(quality_standards, "quality_standards.json", "质量评价标准", "seq")
    for item in quality_standards:
        disposition = item.get("disposition")
        if disposition not in QUALITY_DISPOSITIONS:
            raise PresetError("quality_standards.json", f"质量评价标准第 {item['id']} 项的处置方式“{disposition}”无效")
        code = item.get("doc_type_code")
        if code and code not in codes:
            raise PresetError("quality_standards.json", f"质量评价标准第 {item['id']} 项引用了不存在的文书类型“{code}”")
        missing = [x for x in (item.get("rule_nos") or []) if x not in rule_nos]
        if missing:
            raise PresetError("quality_standards.json", f"质量评价标准第 {item['id']} 项引用了不存在的规则 {missing}")
        if disposition == "mapped" and not item.get("rule_nos"):
            raise PresetError("quality_standards.json", f"质量评价标准第 {item['id']} 项标为已映射现有规则但未列出规则编号")

    return PresetPack(
        directory=directory,
        version=int(doc_data.get("pack_version", 1)),
        doc_types=doc_types,
        problem_types=problem_types,
        check_items=check_items,
        field_names=field_names,
        dictionaries=dictionaries,
        rules=rules,
        quality_standards=quality_standards,
    )


def load_templates(directory: str | Path) -> list[DocTemplate]:
    """读取并校验预置模板目录下的全部 *.json（每个文件一份模板）。任何一份不合格都抛 PresetError。"""
    directory = Path(directory)
    templates: list[DocTemplate] = []
    if not directory.is_dir():
        return templates
    seen: set[tuple[str, str]] = set()
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            template = DocTemplate.model_validate(data.get("template", data) if isinstance(data, dict) else data)
        except (OSError, ValueError) as exc:
            raise PresetError(path.name, f"不是有效的 JSON 文件（{exc}）") from exc
        except ValidationError as exc:
            raise PresetError(path.name, f"模板结构校验失败：{_validation_message(exc)}") from exc
        key = (template.doc_type_code, template.version)
        if key in seen:
            raise PresetError(path.name, f"同一文书类型下模板版本重复：{template.doc_type_code} {template.version}")
        seen.add(key)
        templates.append(template)
    return templates


__all__ = ["PresetError", "PresetPack", "load_presets", "load_templates"]
