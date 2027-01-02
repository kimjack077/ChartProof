"""程序确定性核对：体温单逐日漏项、安全核查表勾选与清点、催产/待产记录整列未填。

这几类文书的漏项可以直接数出来，不依赖大模型；同一份文书每次核对得到完全相同的条目，
重审时能稳定沿用护士长已确认/已忽略的结论。对应技能停用后不执行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .timeline import _markdown_tables

_CHECKED, _UNCHECKED = "√", "□"


def _finding(doc: dict[str, Any], page: int, severity: str, category: str, title: str, evidence: str, reason: str, suggestion: str, refs: tuple[str, ...], valid_refs: set[str]) -> dict[str, Any]:
    return {
        "severity": severity,
        "category": category,
        "title": title[:120],
        "document_id": doc.get("id"),
        "document_title": str(doc.get("title") or ""),
        "page": page,
        "evidence": evidence,
        "reason": reason,
        "suggestion": suggestion,
        "rule_ref": next((r for r in refs if r in valid_refs), ""),
        "evidence_verified": True,  # 引文由程序直接取自该页文本
        "related_docs": [],
        "matched_finding_id": None,
    }


# ------------------------------------------------------------------ 体温单

_VITALS = ("体温℃", "脉搏(次/分)", "呼吸(次/分)", "血压(mmHg)")
_ADMISSION_ITEMS = (*_VITALS, "疼痛评分", "大便(次/日)", "体重(Kg)", "身高(cm)")


def _plain(name: str) -> str:
    return re.sub(r"[(（℃].*$", "", name)


def _names(columns: list[str]) -> str:
    return "、".join(_plain(c) for c in columns)


@dataclass
class _Day:
    page: int
    date: str
    stay: str
    row: dict[str, str]
    line: str


def _sheet_days(pages: list[tuple[int, str]]) -> list[_Day]:
    """逐页读取还原后的每日表；直接按原表头取列，整列为空的必查项也要保留下来判断漏记。"""
    days: list[_Day] = []
    for page_no, text in pages:
        headers: list[str] = []
        for line in str(text or "").splitlines():
            if not line.startswith("|"):
                headers = []
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if "体温℃" in cells and "大便(次/日)" in cells:
                headers = cells
            elif headers and not set(line) <= set("|-"):
                row = {h: (cells[i] if i < len(cells) else "") for i, h in enumerate(headers)}
                days.append(_Day(page_no, row.get("日期", ""), row.get("住院天数", ""), row, line))
    return days


def check_temperature_sheet(doc: dict[str, Any], pages: list[tuple[int, str]], valid_refs: set[str]) -> list[dict[str, Any]]:
    days = _sheet_days(pages)
    if not days:
        return []
    out: list[dict[str, Any]] = []
    last = days[-1]

    def add(day: _Day, severity: str, title: str, reason: str, suggestion: str, refs: tuple[str, ...], evidence: str | None = None) -> None:
        out.append(_finding(doc, day.page, severity, "记录缺失", title, evidence or day.line, f"程序按体温单逐日核对：{reason}", suggestion, refs, valid_refs))

    first = next((d for d in days if d.stay == "1"), None)
    if first is not None:
        missing = [c for c in _ADMISSION_ITEMS if c in first.row and not first.row[c]]
        if missing:
            tail = "该日为导出文书的最后一天，若当日尚未录完请忽略。" if first is last else ""
            add(first, "低" if first is last else "中", f"入院当日（{first.date}）体温单缺{_names(missing)}记录",
                f"入院当日应有体温、脉搏、呼吸、血压、疼痛、大便、体重、身高，本日未见{_names(missing)}。{tail}",
                "回 HIS 核对入院评估并补录；体重因卧床不能测量时应写“卧床”。", ("QS-02", "QS-22", "skill-TW"))

    for day in days:
        event = day.row.get("事件", "")
        procedure = next((w for w in ("手术", "分娩", "清宫") if w in event), "手术" if day.row.get("手术后天数") == "0" else "")
        if not procedure or day is first:
            continue
        missing = [c for c in ("体重(Kg)", "疼痛评分") if c in day.row and not day.row[c]]
        if missing:
            tail = "该日为导出文书的最后一天，若当日尚未录完请忽略。" if day is last else ""
            add(day, "低" if day is last else "中", f"{procedure}当日（{day.date}）体温单缺{_names(missing)}记录",
                f"{procedure}当日应记录体重和疼痛评分，本日未见{_names(missing)}。{tail}",
                "回 HIS 核对当日记录并补录；体重因卧床不能测量时应写“卧床”。", ("skill-TW", "QS-02"))

    middle = [d for d in days if d is not last and d is not first]
    for column, severity, refs in (("大便(次/日)", "中", ("QS-22", "skill-TW")), ("体温℃", "中", ("skill-TW", "QS-02"))):
        missing_days = [d for d in middle if column in d.row and not d.row[column]]
        if not missing_days:
            continue
        label = _plain(column)
        dates = "、".join(d.date for d in missing_days)
        add(missing_days[0], severity, f"体温单{label}漏记（{dates}）",
            f"{dates} 共 {len(missing_days)} 天的{label}栏为空，而当日其他项目已有记录。",
            f"回 HIS 核对并补录{label}。", refs, "\n".join(d.line for d in missing_days))

    if last is not first and all(c in last.row and not last.row[c] for c in _VITALS):
        present = _names([c for c in ("疼痛评分", "大便(次/日)", "体重(Kg)", "入量(ml)", "总出量(ml)") if last.row.get(c)])
        if present:
            add(last, "低", f"体温单最后一日（{last.date}）体温、脉搏、呼吸、血压均为空",
                f"{last.date} 已有{present}记录，但体温、脉搏、呼吸、血压整行为空。该日为导出文书的最后一天，若当日尚未录完请忽略。",
                "核对当日生命体征是否已测量并录入。", ("skill-TW", "QS-02"))
    return out


# ------------------------------------------------------------------ 安全核查表

@dataclass
class _Option:
    label: str
    checked: bool


@dataclass
class _Group:
    title: str
    options: list[_Option]
    text: str

    def checked(self, label: str) -> bool:
        return any(o.checked and o.label == label for o in self.options)


_OPTION_RE = re.compile(r"\s*(是|否|不需使用|Ⅰ类|Ⅱ类|Ⅲ类|未涉及|单胎|多胎|初产妇|经产妇)")
_GROUP_END = {"否", "不需使用", "未涉及", "多胎", "经产妇"}


def _clean_title(value: str) -> str:
    text = re.sub(r"\s+", "", value)
    # 阶段小标题（“二.孕妇治疗 1.是否…”）只保留最近一个项目名
    parts = re.split(r"(?:^|(?<=[^\d]))\d{1,2}\.", text)
    text = parts[-1] if len(parts) > 1 and parts[-1] else text
    text = re.sub(r"^[一二三四五六七八九十]+[.、]", "", text)
    return text.strip("：:，,。;； ")


def parse_check_groups(text: str) -> list[_Group]:
    """把“标题 □是 √否 …”拆成项目；标题为空表示该项目名是图片、文字层读不到。"""
    marks = list(re.finditer(f"[{_CHECKED}{_UNCHECKED}]", text))
    groups: list[_Group] = []
    title_start = 0
    options: list[_Option] = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        label_text = text[mark.end(): end]
        m = _OPTION_RE.match(label_text)
        if not m:
            options = []
            title_start = end
            continue
        if not options:
            title = _clean_title(text[title_start: mark.start()])
            group_start = title_start
        options.append(_Option(m.group(1), mark.group(0) == _CHECKED))
        tail = label_text[m.end():]
        next_label = _OPTION_RE.match(text[marks[i + 1].end():]) if i + 1 < len(marks) else None
        if m.group(1) in _GROUP_END and not (next_label and next_label.group(1) == "不需使用" and not tail.strip()):
            stop = mark.end() + m.end()
            groups.append(_Group(title, options, text[group_start: stop].strip()))
            options = []
            title_start = stop
    return groups


def _gauze_counts(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"分娩前纱布\s*(\d+)\s*块?\s*术中增加纱布\s*(\d+)\s*块?\s*分娩后纱布\s*(\d+)", text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def check_safety_checklist(doc: dict[str, Any], pages: list[tuple[int, str]], valid_refs: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    refs = ("QS-103", "skill-HC")

    def add(page: int, severity: str, category: str, title: str, evidence: str, reason: str, suggestion: str) -> None:
        out.append(_finding(doc, page, severity, category, title, evidence, f"程序核对勾选框：{reason}", suggestion, refs, valid_refs))

    for page_no, text in pages:
        text = str(text or "")
        if _CHECKED not in text or _UNCHECKED not in text:
            continue  # 没有可靠的勾选信息时不判断
        sections: list[tuple[str, str]] = [("", "\n".join(ln for ln in text.splitlines() if not ln.startswith("|")))]
        for headers, rows in _markdown_tables(text):
            for i, head in enumerate(headers):
                sections.append((head, " ".join(row[i] for row in rows if i < len(row))))
        for stage, body in sections:
            groups = [g for g in parse_check_groups(body) if len(g.options) >= 2]
            if not groups:
                continue
            where = f"“{stage}”阶段" if stage else "表头"
            blank = [g for g in groups if not any(o.checked for o in g.options)]
            if stage and len(blank) == len(groups) and len(groups) >= 3:
                add(page_no, "中", "记录缺失", f"安全核查表{where}整列未勾选", groups[0].text,
                    f"{where}共 {len(groups)} 个核查项，全部没有勾选。", "核对该阶段是否已实际核查，并在 HIS 补全；尚未到该阶段时可忽略。")
            else:
                for g in blank:
                    name = g.title or "/".join(o.label for o in g.options)
                    if not stage or g.title:
                        add(page_no, "中", "记录缺失", f"安全核查表漏勾：{name}", g.text,
                            f"{where}“{name}”各选项均未勾选。", "核对实际情况后在 HIS 补勾。")
            for g in groups:
                name = g.title or "/".join(o.label for o in g.options)
                if sum(o.checked for o in g.options if o.label in ("是", "否")) > 1 and g.checked("是") and g.checked("否"):
                    add(page_no, "中", "临床逻辑", f"安全核查表同时勾选是和否：{name}", g.text,
                        f"{where}“{name}”同时勾选了“是”和“否”。", "核对实际情况，只保留一个选项。")
                if "清点物品无误" in g.title:
                    counts = _gauze_counts(body)
                    balanced = counts is not None and counts[0] + counts[1] == counts[2]
                    detail = f"纱布分娩前 {counts[0]} 块、术中增加 {counts[1]} 块、分娩后 {counts[2]} 块" if counts else "未取得纱布数量"
                    if g.checked("否"):
                        add(page_no, "高", "临床逻辑", "安全核查表“清点物品无误”勾选为“否”", g.text,
                            f"{detail}，" + ("数量相符，疑似误勾。" if balanced else "请立即核实清点结果。"),
                            "核对清点记录：数量相符应改勾“是”；确有不符须补充处理经过。")
                    elif g.checked("是") and counts is not None and not balanced:
                        add(page_no, "高", "临床逻辑", "安全核查表纱布数量与“清点无误”矛盾", g.text,
                            f"已勾选清点无误，但{detail}，前后不相符。", "核对纱布清点数量并更正。")
    return out


# ------------------------------------------------------------------ 整列未填

# 文书类型 → (核对的列名前缀, 严重度, 依据, 说明)。只核对表单实际印有的列。
_BLANK_COLUMNS: dict[str, tuple[tuple[str, ...], str, tuple[str, ...], str]] = {
    "CY": (("血压",), "中", ("QS-96", "skill-CY"), "缩宫素使用期间应观察并记录血压。"),
    "DC": (("血压", "先露"), "低", ("QS-100", "skill-DC"), "若科室规定在体温单或产程记录中填写，可忽略。"),
}
_NO_VALUE_RE = re.compile(r"[\s/／\\\-—－]*")
_MIN_BLANK_ROWS = 3


def check_blank_columns(doc: dict[str, Any], pages: list[tuple[int, str]], valid_refs: set[str]) -> list[dict[str, Any]]:
    """表单印有该列、全部记录行都为空或只填“/”时，合并报告一条。"""
    prefixes, severity, refs, note = _BLANK_COLUMNS[str(doc.get("doc_type") or "").upper()]
    total: dict[str, int] = {}
    valued: set[str] = set()
    first: dict[str, tuple[int, str]] = {}
    slashed: set[str] = set()
    for page_no, text in pages:
        columns: dict[int, str] | None = None
        for line in str(text or "").splitlines():
            if not line.startswith("|"):
                columns = None
                continue
            cells = [c.strip() for c in line.strip()[1:-1].split("|")]
            if columns is None:
                columns = {i: _plain(c) for i, c in enumerate(cells) if c.startswith(prefixes)}
                continue
            if set(line) <= set("|-: ") or not any(c for i, c in enumerate(cells) if i not in columns):
                continue
            for i, name in columns.items():
                value = cells[i] if i < len(cells) else ""
                total[name] = total.get(name, 0) + 1
                first.setdefault(name, (page_no, line))
                if not _NO_VALUE_RE.fullmatch(value):
                    valued.add(name)
                elif value:
                    slashed.add(name)
    blank = [n for n, count in total.items() if count >= _MIN_BLANK_ROWS and n not in valued]
    if not blank:
        return []
    page_no, line = first[blank[0]]
    names = "、".join(blank)
    state = "均为空或“/”" if slashed & set(blank) else "均为空"
    return [_finding(
        doc, page_no, severity, "记录缺失", f"{doc.get('title') or '记录单'}{names}栏全程未记录", line,
        f"程序逐行核对：表单印有{names}栏，全部 {max(total[n] for n in blank)} 行记录{state}。{note}",
        f"核对{names}是否已测量，并按实际情况补录。", refs, valid_refs,
    )]


_CHECKS = {"TW": check_temperature_sheet, "HC": check_safety_checklist, "CY": check_blank_columns, "DC": check_blank_columns}


def run_prechecks(docs: list[dict[str, Any]], pages_by_doc: dict[Any, list[tuple[int, str]]], skills: list[dict[str, Any]], valid_refs: set[str]) -> list[dict[str, Any]]:
    """对本次送审文书执行程序核对；对应文书没有启用的专属技能时跳过，便于科室停用。"""
    active = {str(code).upper() for s in skills for code in s.get("doc_types") or []}
    out: list[dict[str, Any]] = []
    for doc in docs:
        code = str(doc.get("doc_type") or "").upper()
        check = _CHECKS.get(code)
        if check is not None and code in active:
            out.extend(check(doc, pages_by_doc.get(doc.get("id")) or [], valid_refs))
    return out


# ------------------------------------------------------------------ 与模型结果去重

_SHEET_ITEMS = ("体温", "脉搏", "呼吸", "血压", "疼痛", "大便", "体重", "身高")
_FORM_ITEMS = ("胎心", "宫缩", "胎动", "宫口", "胎位", "检查方式", "胎膜", "剂量", "滴", *_SHEET_ITEMS, "先露")
_MISSING_RE = re.compile(r"未记录|漏记|漏测|缺|空白|未测|未填|仅记录|频次|中断|均为空|未见")
_FOLLOW_UP_RE = re.compile(r"复测|复评|复查|降温|处理|止痛")
_DATE_RE = re.compile(r"20\d{2}-\d{2}-\d{2}")


def _items(text: str, vocabulary: tuple[str, ...]) -> set[str]:
    return {w for w in vocabulary if w in text}


def _covered_by(program: dict[str, Any], code: str, title: str) -> bool:
    """模型问题的标题是否只是在重复这条程序问题；涉及程序没有报告的栏目时一律保留。"""
    known = str(program.get("title") or "")
    if code in _BLANK_COLUMNS:
        named = _items(title, _FORM_ITEMS)
        whole = re.search(r"全程|整列|全部|均为空|均为“/”|空白", title)
        return bool(whole and named and named <= _items(known, _FORM_ITEMS))
    if code == "HC":
        if "清点" in known or "纱布" in known:
            return "清点" in title or "纱布" in title
        name = known.partition("：")[2]
        return bool(name) and name in title and bool(re.search(r"未勾|漏勾|同时勾选", title))
    if code == "TW":
        named, dates = _items(title, _SHEET_ITEMS), set(_DATE_RE.findall(title))
        return bool(
            named and dates and _MISSING_RE.search(title) and not _FOLLOW_UP_RE.search(title)
            and named <= _items(known + str(program.get("reason") or ""), _SHEET_ITEMS) and dates <= set(_DATE_RE.findall(known))
        )
    return False


def drop_repeated(
    findings: list[dict[str, Any]], program_findings: list[dict[str, Any]], docs: list[dict[str, Any]],
    pages_by_doc: dict[Any, list[tuple[int, str]]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """去掉模型重复报告的程序问题，以及把体温单导出当日（最后一天）未录完当成漏记的问题。

    返回 (保留的问题, 被去掉的标题)。跨文书问题不参与去重。
    """
    codes = {d.get("id"): str(d.get("doc_type") or "").upper() for d in docs}
    last_days: dict[Any, str] = {}
    for doc_id, code in codes.items():
        days = _sheet_days(pages_by_doc.get(doc_id) or []) if code == "TW" else []
        if days:
            last_days[doc_id] = days[-1].date
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    for f in findings:
        doc_id, title = f.get("document_id"), str(f.get("title") or "")
        code = codes.get(doc_id, "")
        repeated = any(p.get("document_id") == doc_id and _covered_by(p, code, title) for p in program_findings)
        if not repeated and last_days.get(doc_id):
            dates = set(_DATE_RE.findall(title)) or set(_DATE_RE.findall(str(f.get("evidence") or "")))
            repeated = dates == {last_days[doc_id]} and bool(_MISSING_RE.search(title)) and not _FOLLOW_UP_RE.search(title)
        if repeated:
            dropped.append(title)
        else:
            kept.append(f)
    return kept, dropped


__all__ = ["drop_repeated", "check_blank_columns", "check_safety_checklist", "check_temperature_sheet", "parse_check_groups", "run_prechecks"]
