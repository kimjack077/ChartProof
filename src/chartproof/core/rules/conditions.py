"""规则条件处理器（V7 FR-23）。每种条件一个函数，按 type 登记。

处理器只返回 EvalResult，不直接写库：
- PASS：条件不成立；
- HIT：条件成立，outs 为命中项（L2 规则由引擎降为提示）；
- HINT：仅作辅助提示的成立项（如签名图样相似），始终生成复核项；
- REVIEW：无法确定，reviews 为复核事项；
- SKIP：前提不满足，reason 说明原因。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from chartproof.core.rules.context import CaseContext, DocumentContext, Evidence, evidence_of, loc_key
from chartproof.core.rules.values import FieldValue, format_value, nfkc

HIT = "hit"
HINT = "hint"
PASS = "pass"
REVIEW = "review"
SKIP = "skip"


@dataclass
class Out:
    """一条命中或一条复核事项。"""

    message: str
    suggestion: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    loc_key: str = ""
    related_document_id: int | None = None
    reason_type: str = ""


@dataclass
class EvalResult:
    """条件求值结果。outs 为成立（命中/提示）的条目，reviews 为无法确定、需人工核对的条目；两者可以同时存在。"""

    status: str = PASS
    outs: list[Out] = field(default_factory=list)
    reason: str = ""
    reviews: list[Out] = field(default_factory=list)

    @classmethod
    def pass_(cls) -> EvalResult:
        return cls(PASS)

    @classmethod
    def skip(cls, reason: str) -> EvalResult:
        return cls(SKIP, reason=reason)

    @classmethod
    def hit(cls, out: Out) -> EvalResult:
        return cls(HIT, outs=[out])

    @classmethod
    def review(cls, out: Out) -> EvalResult:
        return cls(REVIEW, reviews=[out])


class EvalContext:
    """供条件处理器使用的求值上下文。"""

    def __init__(self, rule, case: CaseContext, doc: DocumentContext | None, engine):
        self.rule = rule
        self.case = case
        self.doc = doc
        self.engine = engine

    # ---- 字段 ----
    def vals(self, code: str) -> list[FieldValue]:
        return self.doc.field(code) if self.doc else []

    def has(self, code: str) -> bool:
        return self.doc.has_field(code) if self.doc else False

    def first(self, code: str) -> FieldValue | None:
        v = self.vals(code)
        return v[0] if v else None

    def rows(self, codes: list[str]) -> dict[int, dict[str, FieldValue]]:
        return self.doc.rows(codes) if self.doc else {}

    # ---- 输出 ----
    def out(
        self,
        message: str,
        evidence: list[Evidence],
        suggestion: str = "",
        row: int | None = None,
        related_document_id: int | None = None,
        reason_type: str = "",
    ) -> Out:
        page = evidence[0].page_index if evidence else None
        bbox = evidence[0].bbox if evidence else None
        return Out(
            message=message,
            suggestion=suggestion or self.rule.suggestion,
            evidence=evidence,
            loc_key=loc_key(self.rule.rule_no, self.doc.id if self.doc else None, page, bbox, row),
            related_document_id=related_document_id,
            reason_type=reason_type,
        )

    @property
    def dicts(self):
        return self.case.dictionaries

    def fmt(self, template: str, **kwargs: Any) -> str:
        """安全格式化消息模板：占位符缺失时原样返回，不让规则因为模板写错而崩溃。"""
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return template


# --------------------------------------------------------------------------- 时间工具
def as_datetime(f: FieldValue, base: date | None = None) -> tuple[datetime | None, bool]:
    """字段值转 datetime。只有时刻的值借用基准日期，返回 (值, 是否为借用日期的时刻)。"""
    v = f.value
    if isinstance(v, datetime):
        return v, False
    if isinstance(v, time):
        return datetime.combine(base or date.today(), v), True
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day), False
    return None, False


def sequence(values: list[FieldValue], base: date | None = None) -> tuple[list[tuple[datetime, FieldValue]], int]:
    """按出现顺序整理时间序列；时刻值遇到“倒退”时加一天（跨午夜）。返回 (序列, 补日期次数)。"""
    out: list[tuple[datetime, FieldValue]] = []
    wraps = 0
    prev: datetime | None = None
    for f in values:
        dt, borrowed = as_datetime(f, base)
        if dt is None:
            continue
        if prev is not None and dt < prev and (borrowed or prev.date() == dt.date()):
            dt += timedelta(days=1)
            wraps += 1
        out.append((dt, f))
        prev = dt
    return out, wraps


def op_compare(a: float, op: str, b: float) -> bool:
    return {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b, "==": a == b, "!=": a != b}[op]


def parse_hhmm(text: str) -> time | None:
    m = re.match(r"^\s*(\d{1,2})[:：](\d{2})\s*$", nfkc(text))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return time(int(m.group(1)), int(m.group(2)))


def missing_points(
    seq: list[tuple[datetime, FieldValue]],
    start: datetime,
    end: datetime,
    every_minutes: float | None,
    per_day: int | None,
    anchor_times: list[str],
    tolerance_minutes: float,
) -> list[datetime]:
    """按频次逐点核对，返回缺失的时点（per_day 模式下每个不足的日子记一个点）。"""
    tol = timedelta(minutes=tolerance_minutes)
    window = [t for t, _ in seq if start - tol <= t <= end + tol]
    missing: list[datetime] = []
    if anchor_times:
        anchors = [t for t in (parse_hhmm(a) for a in anchor_times) if t]
        day = start.date()
        while day <= end.date():
            for a in anchors:
                point = datetime.combine(day, a)
                if point < start - tol or point > end + tol:
                    continue
                if not any(abs(x - point) <= tol for x in window):
                    missing.append(point)
            day += timedelta(days=1)
    elif every_minutes:
        point = start
        while point <= end + tol:
            if not any(abs(x - point) <= tol for x in window):
                missing.append(point)
            point += timedelta(minutes=every_minutes)
    elif per_day:
        day = start.date()
        while day <= end.date():
            if sum(1 for x in window if x.date() == day) < per_day:
                missing.append(datetime.combine(day, time(23, 59)))
            day += timedelta(days=1)
    return missing


def describe_missing(missing: list[datetime]) -> str:
    shown = "、".join(m.strftime("%m-%d %H:%M") for m in missing[:6])
    return shown + ("…" if len(missing) > 6 else "")


def is_filled(f: FieldValue | None, special_filled: set[str] | None = None) -> bool:
    """字段是否有有效内容。special_filled 里的写法（如“卧床”）即使无法归一化也视同已填。"""
    if f is None:
        return False
    if not f.empty:
        return True
    return bool(special_filled) and nfkc(f.raw or "") in special_filled


# --------------------------------------------------------------------------- 条件处理器
def c_manual(ctx: EvalContext, c) -> EvalResult:
    return EvalResult.skip("L3 仅人工检查")


def c_required_empty(ctx: EvalContext, c) -> EvalResult:
    ignore = {nfkc(x) for x in c.ignore_values}
    if not all(ctx.has(x) for x in c.fields):
        return EvalResult.skip("字段缺失")
    rows = ctx.rows(c.fields)
    row_wise = len(rows) > 1 or any(f.row_index for code in c.fields for f in ctx.vals(code))
    outs: list[Out] = []
    if row_wise:
        for row_no in sorted(rows):
            row = rows[row_no]
            empty_cells = [row.get(code) for code in c.fields if not is_filled(row.get(code), ignore)]
            if empty_cells:
                cells = [x for x in empty_cells if x is not None] or list(row.values())
                names = "、".join(x.name or x.field_code for x in cells)
                outs.append(ctx.out(ctx.fmt(ctx.rule.message, fields=names, row=row_no + 1), [evidence_of(x) for x in cells[:2]], row=row_no))
    else:
        cells = [f for code in c.fields for f in ctx.vals(code) if not is_filled(f, ignore)]
        if cells:
            names = "、".join(f.name or f.field_code for f in cells)
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, fields=names), [evidence_of(f) for f in cells[:3]]))
    return EvalResult(HIT if outs else PASS, outs)


def c_time_order(ctx: EvalContext, c) -> EvalResult:
    a, b = ctx.first(c.earlier), ctx.first(c.later)
    if a is None or b is None or a.empty or b.empty:
        return EvalResult.skip("前提不满足：时间为空")
    da, _ = as_datetime(a)
    db, _ = as_datetime(b)
    if da is None or db is None:
        return EvalResult.skip("时间无法解析")
    bad = da > db or (da == db and not c.allow_equal)
    if not bad and c.max_gap_minutes is not None and (db - da).total_seconds() / 60 > c.max_gap_minutes:
        bad = True
    if bad:
        return EvalResult.hit(ctx.out(ctx.fmt(ctx.rule.message, earlier=a.display(), later=b.display()), [evidence_of(a), evidence_of(b)]))
    return EvalResult.pass_()


def c_max_gap(ctx: EvalContext, c) -> EvalResult:
    values = [f for f in ctx.vals(c.field) if not f.empty]
    if len(values) < 2:
        return EvalResult.skip("前提不满足：记录少于两条")
    base = None
    start_f = ctx.first(c.start_field) if c.start_field else None
    if start_f is not None and not start_f.empty:
        base, _ = as_datetime(start_f)
        base = base.date() if base else None
    seq, wraps = sequence(values, base)
    if wraps:
        return EvalResult.review(ctx.out("记录跨午夜且只有时刻没有日期，无法确认间隔", [evidence_of(f) for _, f in seq], reason_type="跨午夜缺日期"))
    if start_f is not None and not start_f.empty:
        s, _ = as_datetime(start_f)
        if s:
            seq = [(t, f) for t, f in seq if t >= s]
    end_f = ctx.first(c.end_field) if c.end_field else None
    if end_f is not None and not end_f.empty:
        e, _ = as_datetime(end_f, base)
        if e:
            seq = [(t, f) for t, f in seq if t <= e]
    outs: list[Out] = []
    for (t0, f0), (t1, f1) in zip(seq, seq[1:], strict=False):
        gap = (t1 - t0).total_seconds() / 60
        if gap > c.threshold_minutes:
            outs.append(
                ctx.out(
                    ctx.fmt(ctx.rule.message, prev_time=f0.display(), next_time=f1.display(), gap=f"{gap / 60:.1f}小时"),
                    [evidence_of(f0), evidence_of(f1)],
                    row=f0.row_index,
                )
            )
    return EvalResult(HIT if outs else PASS, outs)


def _frequency_core(ctx: EvalContext, c, values: list[FieldValue], start: datetime, end: datetime,
                    every: float | None, per_day: int | None, anchors: list[str], tol: float, prefix: str) -> EvalResult:
    seq, wraps = sequence(values, start.date())
    if wraps:
        return EvalResult.review(ctx.out("记录跨午夜且只有时刻没有日期，无法核对频次", [evidence_of(f) for _, f in seq], reason_type="跨午夜缺日期"))
    missing = missing_points(seq, start, end, every, per_day, anchors, tol)
    if not missing:
        return EvalResult.pass_()
    ev = [evidence_of(f) for _, f in seq[:2]]
    return EvalResult.hit(ctx.out(prefix + ctx.fmt(ctx.rule.message, missing=describe_missing(missing), count=len(missing)), ev))


def c_frequency(ctx: EvalContext, c) -> EvalResult:
    values = [f for f in ctx.vals(c.field) if not f.empty]
    if not values:
        return EvalResult.review(ctx.out("没有任何记录可供核对频次", [evidence_of(f) for f in ctx.vals(c.field)[:1]], reason_type="记录为空"))
    first_dt, _ = as_datetime(values[0])
    base_date = first_dt.date() if first_dt else None
    start = end = None
    if c.start_field:
        sf = ctx.first(c.start_field)
        if sf is None or sf.empty:
            return EvalResult.skip("前提不满足：起始时间为空")
        start, _ = as_datetime(sf, base_date)
    if c.end_field:
        ef = ctx.first(c.end_field)
        if ef is None or ef.empty:
            return EvalResult.skip("前提不满足：结束时间为空")
        end, _ = as_datetime(ef, base_date)
    if start is None:
        start = first_dt
    if end is None and start is not None:
        if c.duration_minutes:
            end = start + timedelta(minutes=c.duration_minutes)
        else:
            seq_all, _ = sequence(values, start.date())
            end = seq_all[-1][0] if seq_all else None
    if start is None or end is None or every_or_per_day(c) is None:
        return EvalResult.skip("频次条件未配置" if every_or_per_day(c) is None else "前提不满足：无法确定核对时间区间")
    return _frequency_core(ctx, c, values, start, end, c.every_minutes, c.per_day, c.anchor_times, c.tolerance_minutes, "")


def every_or_per_day(c) -> tuple[float | None, int | None]:
    return (c.every_minutes, c.per_day)


def _parse_frequency(code: str, dicts) -> tuple[float | None, int | None]:
    """频次代码 → (间隔分钟数, 每日次数)。"""
    entry = dicts.lookup("frequency_codes", code) if dicts else None
    attrs = (entry or {}).get("attrs", {})
    every, per_day = attrs.get("every_minutes"), attrs.get("per_day")
    return (float(every) if every else None), (int(per_day) if per_day else None)


def c_order_frequency(ctx: EvalContext, c) -> EvalResult:
    matched = None
    for d in ctx.case.docs_of(c.order_doc_types):
        rows = d.rows([c.order_content_field, c.order_frequency_field, c.order_start_field, c.order_stop_field])
        for row_no in sorted(rows):
            row = rows[row_no]
            content = row.get(c.order_content_field)
            if content is None or content.empty:
                continue
            entry = ctx.dicts.lookup(c.order_term_dict, content.raw or "")
            if entry is not None:
                matched = (row, entry)
                break
        if matched:
            break
    values = [f for f in ctx.vals(c.record_field) if not f.empty]
    every, per_day = c.default_every_minutes, c.default_per_day
    start = end = None
    prefix = ""
    if matched is None:
        if every is None and per_day is None:
            return EvalResult.skip("医嘱单中未找到对应医嘱")
        prefix = f"默认口径（未见“{c.order_term}”医嘱）："
    else:
        row, entry = matched
        freq = row.get(c.order_frequency_field)
        code = (freq.raw or "").strip() if freq is not None else ""
        every, per_day = _parse_frequency(code, ctx.dicts)
        if every is None and per_day is None:
            return EvalResult.review(
                ctx.out(
                    f"医嘱“{entry['term']}”的频次“{code or '空'}”无法解析，请人工核对",
                    [evidence_of(freq)] if freq is not None else [],
                    reason_type="医嘱频次无法解析",
                )
            )
        prefix = f"医嘱频次“{code}”："
        sf, ef = row.get(c.order_start_field), row.get(c.order_stop_field)
        if sf is not None and not sf.empty:
            start, _ = as_datetime(sf)
        if ef is not None and not ef.empty:
            end, _ = as_datetime(ef)
    if not values:
        return EvalResult.review(ctx.out(f"医嘱要求监测“{c.order_term}”，但本单没有任何记录", [], reason_type="记录为空"))
    first_dt, _ = as_datetime(values[0], start.date() if start else None)
    if start is None:
        start = first_dt
    if start is None:
        return EvalResult.skip("时间无法解析")
    if end is None:
        seq = sequence(values, start.date())[0]
        end = seq[-1][0]
    return _frequency_core(ctx, c, values, start, end, every, per_day, [], c.tolerance_minutes, prefix)


def c_numeric_range(ctx: EvalContext, c) -> EvalResult:
    outs: list[Out] = []
    for f in ctx.vals(c.field):
        if f.empty or isinstance(f.value, bool) or not isinstance(f.value, (int, float)):
            continue
        if (c.min is not None and f.value < c.min) or (c.max is not None and f.value > c.max):
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, value=f.display(), field=f.name or f.field_code), [evidence_of(f)], row=f.row_index))
    return EvalResult(HIT if outs else PASS, outs)


def c_numeric_calc(ctx: EvalContext, c) -> EvalResult:
    if c.op == "diff":
        a, b = ctx.first(c.a), ctx.first(c.b)
        nums = [x for x in (a, b) if x is not None and isinstance(x.value, (int, float)) and not isinstance(x.value, bool)]
        if len(nums) != 2:
            return EvalResult.skip("前提不满足：数值为空")
        if c.max_abs is not None and abs(a.value - b.value) > c.max_abs:
            return EvalResult.hit(
                ctx.out(ctx.fmt(ctx.rule.message, a=a.display(), b=b.display(), diff=format_value(abs(a.value - b.value))), [evidence_of(a), evidence_of(b)])
            )
        return EvalResult.pass_()
    flat = [f for code in c.fields for f in ctx.vals(code) if not f.empty and isinstance(f.value, (int, float)) and not isinstance(f.value, bool)]
    target = ctx.first(c.target) if c.target else None
    if target is None or target.empty or len(flat) < len(c.fields):
        return EvalResult.skip("前提不满足：数值不完整")
    total = sum(f.value for f in flat)
    if abs(total - target.value) > c.tolerance + 1e-9:
        return EvalResult.hit(
            ctx.out(ctx.fmt(ctx.rule.message, total=format_value(total), target=target.display()), [evidence_of(f) for f in flat] + [evidence_of(target)])
        )
    return EvalResult.pass_()


def _text_is_bad(text: str, mode: str, values: list[str], pattern: str | None) -> bool:
    """文本是否触发规则。equals/not_equals 比较第一个取值；regex 使用 pattern。"""
    norm = [nfkc(v) for v in values]
    if mode == "in":
        return text in set(norm)
    if mode == "not_in":
        return text not in set(norm)
    if mode == "contains":
        return any(v in text for v in norm)
    if mode == "not_contains":
        return not any(v in text for v in norm)
    if mode == "regex":
        return re.search(pattern or "", text) is not None
    if mode == "equals":
        return text != (norm[0] if norm else "")
    if mode == "not_equals":
        return text == (norm[0] if norm else "")
    return False


def c_text_match(ctx: EvalContext, c) -> EvalResult:
    outs: list[Out] = []
    for f in ctx.vals(c.field):
        if f.empty:
            continue
        if _text_is_bad(nfkc(str(f.value)), c.mode, c.values, c.pattern):
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, value=f.display(), field=f.name or f.field_code), [evidence_of(f)], row=f.row_index))
    return EvalResult(HIT if outs else PASS, outs)


def c_dictionary_match(ctx: EvalContext, c) -> EvalResult:
    if not ctx.dicts.terms(c.dict_type):
        return EvalResult.skip("词典为空，无法判定")
    outs: list[Out] = []
    reviews: list[Out] = []
    for row_no, row in sorted(ctx.rows([c.term_field, c.value_field]).items()):
        term, value = row.get(c.term_field), row.get(c.value_field)
        if term is None or term.empty:
            continue
        entry = ctx.dicts.lookup(c.dict_type, term.raw or "")
        if entry is None:
            continue
        allowed = [nfkc(x) for x in (entry.get("attrs", {}).get(c.allowed_attr) or [])]
        text = nfkc(value.raw or "") if value is not None else ""
        if not allowed:
            # 词典没有维护允许取值：不硬判，转复核（待科室补充）
            reviews.append(
                ctx.out(f"词典中“{entry['term']}”未维护允许取值，无法判定用法是否正确", [evidence_of(term)], row=row_no, reason_type="词典未维护")
            )
        elif not text:
            outs.append(ctx.out(f"{entry['term']}的{value.name if value is not None else '用法'}为空", [evidence_of(term)], row=row_no))
        elif not any(a and (a in text or text in a) for a in allowed):
            outs.append(
                ctx.out(ctx.fmt(ctx.rule.message, term=entry["term"], value=text, allowed="、".join(allowed)), [evidence_of(term), evidence_of(value)], row=row_no)
            )
    if outs:
        return EvalResult(HIT, outs=outs, reviews=reviews)
    if reviews:
        return EvalResult(REVIEW, reviews=reviews)
    return EvalResult.pass_()


def _norm_key(value: Any, mode: str) -> str | None:
    if value is None:
        return None
    if mode == "number" and isinstance(value, (int, float)):
        return f"{float(value):.3f}"
    if mode == "datetime" and isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if mode == "text":
        return "".join(nfkc(str(value)).split())  # 文本比较忽略空白（如“40 + 2”与“40+2”）
    return format_value(value)


def _minutes(v: Any) -> float | None:
    """日期时间/时刻/日期统一换算为分钟数，供容差比较。"""
    if isinstance(v, datetime):
        return v.timestamp() / 60
    if isinstance(v, time):
        return v.hour * 60 + v.minute + v.second / 60
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day).timestamp() / 60
    return None


def _agree(a: Any, b: Any, mode: str, tol_minutes: float, tol_number: float) -> bool:
    """两个取值是否视为一致：容差为 0 时按归一化键相等；否则数值按数值容差、日期时间按分钟差。"""
    if a is None or b is None:
        return a is None and b is None
    if mode == "number" and tol_number > 0 and isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= tol_number
    if mode == "datetime" and tol_minutes > 0:
        ma, mb = _minutes(a), _minutes(b)
        if ma is not None and mb is not None:
            return abs(ma - mb) <= tol_minutes
    return _norm_key(a, mode) == _norm_key(b, mode)


def c_cross_doc_equal(ctx: EvalContext, c) -> EvalResult:
    docs = ctx.case.docs_of(c.docs or None)
    found: list[tuple[DocumentContext, FieldValue]] = []
    for d in docs:
        for f in d.field(c.field):
            if not f.empty:
                found.append((d, f))
    if len({d.id for d, _ in found}) < 2:
        return EvalResult.skip("前提不满足：该字段只在一份文书中出现")
    # 按出现顺序把取值聚成“一致组”：与某组代表值在容差内即归入该组
    groups: list[tuple[Any, list[tuple[DocumentContext, FieldValue]]]] = []
    for item in found:
        for rep, members in groups:
            if _agree(rep, item[1].value, c.normalize, c.tolerance_minutes, c.tolerance):
                members.append(item)
                break
        else:
            groups.append((item[1].value, [item]))
    if len(groups) <= 1:
        return EvalResult.pass_()
    outs: list[Out] = []
    name = found[0][1].name or c.field
    all_items = [x for _, members in groups for x in members]
    for _, members in groups:
        others = [x for x in all_items if x not in members]
        shown = "、".join(f"{d.doc_type_name or d.doc_type}：{f.display()}" for d, f in members[:1] + others[:2])
        ev = [evidence_of(f) for _, f in members[:1] + others[:2]]
        outs.append(ctx.out(ctx.fmt(ctx.rule.message, field=name, values=shown), ev, related_document_id=others[0][0].id if others else None))
    return EvalResult(HIT, outs)


def c_region_presence(ctx: EvalContext, c) -> EvalResult:
    values = ctx.vals(c.field)
    if not values:
        return EvalResult.skip("字段缺失")
    hits: list[Out] = []
    reviews: list[Out] = []
    for f in values:
        if f.value is None:
            reviews.append(ctx.out(f"“{f.name or f.field_code}”区域无法判读，请人工核对", [evidence_of(f)], row=f.row_index, reason_type="区域无法判读"))
            continue
        marked = bool(f.value)
        if marked != (c.expect == "present"):
            hits.append(ctx.out(ctx.fmt(ctx.rule.message, row=f.row_index + 1), [evidence_of(f)], row=f.row_index))
    if hits:
        return EvalResult(HIT, outs=hits, reviews=reviews)
    if reviews:
        return EvalResult(REVIEW, reviews=reviews)
    return EvalResult.pass_()


def c_person_relation(ctx: EvalContext, c) -> EvalResult:
    left = [f for f in ctx.vals(c.left) if not f.empty and f.value]
    right = [f for f in ctx.vals(c.right) if not f.empty and f.value]
    if not left or not right:
        return EvalResult.skip("前提不满足：签名区域缺失或为空")
    hints: list[Out] = []
    reviews: list[Out] = []
    for a in left:
        for b in right:
            sim = ctx.engine.signature_similarity(a, b)
            if sim is None:
                reviews.append(ctx.out("两处签名区域无法比对，请人工核对是否同一人", [evidence_of(a), evidence_of(b)], reason_type="签名无法比对"))
                continue
            same = sim >= c.threshold
            if same != (c.relation == "same"):
                hints.append(
                    ctx.out(ctx.fmt(ctx.rule.message, similarity=f"{sim:.2f}"), [evidence_of(a), evidence_of(b)], reason_type="签名图样相似")
                )
    if hints:
        return EvalResult(HINT, outs=hints, reviews=reviews)
    if reviews:
        return EvalResult(REVIEW, reviews=reviews)
    return EvalResult.pass_()


def c_document_presence(ctx: EvalContext, c) -> EvalResult:
    ok = ctx.case.matches(c.when)
    if ok is None:
        return EvalResult.skip("病例概况未填写")
    if not ok:
        return EvalResult.skip("不适用于当前病例概况")
    present = {d.doc_type.upper() for d in ctx.case.documents if d.doc_type}
    outs: list[Out] = []
    for code in c.expected:
        if code.upper() not in present:
            label = c.item_names.get(code) or ctx.engine.doc_type_label(code)
            outs.append(ctx.out(f"按病例概况应有《{label}》，但本患者组中没有。请确认是未导出还是未建立", [], reason_type="应有文书待确认"))
    return EvalResult(REVIEW if outs else PASS, reviews=outs)


def c_fulltext_search(ctx: EvalContext, c) -> EvalResult:
    if ctx.doc is None:
        return EvalResult.skip("无文书")
    flags = 0 if c.case_sensitive else re.IGNORECASE
    outs: list[Out] = []
    found: set[str] = set()
    for page in ctx.doc.pages:
        for block in page.blocks:
            for pattern in c.patterns:
                try:
                    m = re.search(pattern, block.text, flags)
                except re.error:
                    continue
                if m:
                    found.add(pattern)
                    if c.must == "absent":
                        outs.append(
                            ctx.out(
                                ctx.fmt(ctx.rule.message, hit=m.group(0), text=block.text[:40]),
                                [Evidence(ctx.doc.id, page.page_index, block.bbox, block.text)],
                            )
                        )
    if c.must == "present":
        absent = [p for p in c.patterns if p not in found]
        if absent:
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, hit="、".join(absent), text=""), []))
    return EvalResult(HIT if outs else PASS, outs)


def c_required_when(ctx: EvalContext, c) -> EvalResult:
    """同一行里，条件字段满足时，必填字段不能为空（如会诊医嘱须有执行时间）。"""
    if not ctx.has(c.when_field) or not ctx.has(c.required_field):
        return EvalResult.skip("字段缺失")
    outs: list[Out] = []
    matched_rows = 0
    for row_no, row in sorted(ctx.rows([c.when_field, c.required_field]).items()):
        when = row.get(c.when_field)
        required = row.get(c.required_field)
        if c.when_nonempty:
            triggered = is_filled(when)
        elif c.equals_any:
            triggered = bool(when and not when.empty and nfkc(str(when.raw or when.display())) in {nfkc(x) for x in c.equals_any})
        else:
            triggered = bool(when and not when.empty and any(nfkc(x) in nfkc(str(when.raw or when.display())) for x in c.contains_any))
        if not triggered:
            continue
        matched_rows += 1
        if not is_filled(required):
            ev = [evidence_of(x) for x in (required, when) if x is not None]
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, row=row_no + 1, when=when.display()), ev, row=row_no))
    if not matched_rows and c.hit_when_none:
        return EvalResult.hit(ctx.out(ctx.rule.message, []))
    return EvalResult(HIT if outs else PASS, outs)


def c_pair(ctx: EvalContext, c) -> EvalResult:
    if not all(ctx.has(x) for x in c.fields):
        return EvalResult.skip("字段缺失")
    outs: list[Out] = []
    for row_no, row in sorted(ctx.rows(c.fields).items()):
        filled = [f for f in row.values() if not f.empty]
        if 0 < len(filled) < len(c.fields):
            outs.append(ctx.out(ctx.fmt(ctx.rule.message, row=row_no + 1), [evidence_of(f) for f in filled], row=row_no))
    return EvalResult(HIT if outs else PASS, outs)


def c_followup_required(ctx: EvalContext, c) -> EvalResult:
    """每次评估占一行（评分、可选的时间、可选的措施）。评分达到触发值后，必须本行有措施，或之后有一行复评。"""
    codes = [x for x in (c.trigger_field, c.measure_field, c.time_field) if x]
    rows = ctx.rows(codes)
    if not rows:
        return EvalResult.skip("字段缺失")
    items = [rows[k] for k in sorted(rows)]
    if c.time_field:
        timed = []
        for row in items:
            t = row.get(c.time_field)
            dt = as_datetime(t)[0] if t is not None and not t.empty else None
            timed.append((dt, row))
        if all(dt is not None for dt, _ in timed):
            items = [r for _, r in sorted(timed, key=lambda x: x[0])]
    hits: list[Out] = []
    reviews: list[Out] = []
    for i, row in enumerate(items):
        score = row.get(c.trigger_field)
        if score is None or score.empty or isinstance(score.value, bool) or not isinstance(score.value, (int, float)):
            continue
        if not op_compare(score.value, c.op, c.value):
            continue
        has_measure = bool(c.measure_field) and is_filled(row.get(c.measure_field))
        later = [r for r in items[i + 1:] if is_filled(r.get(c.trigger_field))]
        if not has_measure and not later:
            hits.append(ctx.out(ctx.fmt(ctx.rule.message, score=score.display()), [evidence_of(score)], row=score.row_index))
        elif not has_measure and later and later[0][c.trigger_field].value == score.value:
            reviews.append(
                ctx.out(
                    f"评分 {score.display()} 分后的复评分值仍为 {later[0][c.trigger_field].display()} 分，且无止痛措施记录，请核对是否真实复评",
                    [evidence_of(score), evidence_of(later[0][c.trigger_field])],
                    reason_type="复评分值相同",
                )
            )
    if hits:
        return EvalResult(HIT, outs=hits, reviews=reviews)
    if reviews:
        return EvalResult(REVIEW, reviews=reviews)
    return EvalResult.pass_()


def c_expression(ctx: EvalContext, c) -> EvalResult:
    """布尔表达式：为真即命中；作为例外条件时，为真即例外成立。"""

    from chartproof.core.rules import expressions

    try:
        result = expressions.evaluate(c.expr, ctx)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        return EvalResult("error", reason=f"表达式求值失败: {exc}")
    if not result:
        return EvalResult.pass_()
    ev = []
    for code in expressions.referenced_fields(c.expr):
        ev.extend(evidence_of(f) for f in ctx.vals(code)[:2])
    if not ev and ctx.doc is not None:
        ev = [Evidence(ctx.doc.id, None, None, (ctx.rule.message or "满足规则条件")[:60])]
    return EvalResult.hit(ctx.out(ctx.rule.message or "满足规则条件", ev))


HANDLERS: dict[str, Callable[[EvalContext, Any], EvalResult]] = {
    "manual": c_manual,
    "required_empty": c_required_empty,
    "time_order": c_time_order,
    "max_gap": c_max_gap,
    "frequency": c_frequency,
    "order_frequency": c_order_frequency,
    "numeric_range": c_numeric_range,
    "numeric_calc": c_numeric_calc,
    "text_match": c_text_match,
    "dictionary_match": c_dictionary_match,
    "cross_doc_equal": c_cross_doc_equal,
    "region_presence": c_region_presence,
    "person_relation": c_person_relation,
    "document_presence": c_document_presence,
    "fulltext_search": c_fulltext_search,
    "required_when": c_required_when,
    "pair": c_pair,
    "followup_required": c_followup_required,
    "expression": c_expression,
}

__all__ = [
    "HIT",
    "PASS",
    "REVIEW",
    "SKIP",
    "EvalContext",
    "EvalResult",
    "Out",
    "HANDLERS",
    "evidence_of",
    "is_filled",
    "missing_points",
    "sequence",
]
