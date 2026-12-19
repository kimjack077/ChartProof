"""标准测试用例生成（V7 6.7、FR-21）。

每条自动规则（L1、L2）按条件类型自动生成用例，输入全部是自造的结构化字段值，不经过识别：
- 四类基本用例：应命中、不应命中、边界/例外、正常样本（防止规则只会报错）；
- 医嘱频次规则另加：频次无法解析、无对应医嘱、医嘱起止区间、跨午夜（有/无日期）、记录跨页；
- 应有文书规则另加：情形不适用；依赖词典的规则另加：词典为空、未维护允许取值、词条不在词典中；
- 表达式等无法按结构生成的条件，在少量候选取值中搜索出各状态的输入。

规则参数修改后重新生成即可，用例随参数自动变化。L3 规则不做命中测试，只验证人工检查清单条目。
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from chartproof.core.rules.context import DictionarySet
from chartproof.core.rules.expressions import referenced_fields
from chartproof.core.rules.model import Rule
from chartproof.core.rules.regexgen import regex_near, regex_sample
from chartproof.core.rules.samples import sample_raw

HIT = "hit"
MISS = "miss"
BOUNDARY = "boundary"
NORMAL = "normal"
STANDARD_TYPES = (HIT, MISS, BOUNDARY, NORMAL)

CASE_LABELS = {
    HIT: "应命中",
    MISS: "不应命中",
    BOUNDARY: "边界/例外",
    NORMAL: "正常样本",
    "profile_missing": "病例概况未填写",
    "precondition": "前提不满足",
    "over_gap": "超过最大间隔",
    "no_records": "没有任何记录",
    "non_numeric": "无法解析为数值",
    "freq_unparseable": "频次无法解析",
    "no_order": "无对应医嘱",
    "order_window": "医嘱起止区间",
    "cross_midnight": "跨午夜（有日期）",
    "cross_midnight_time_only": "跨午夜（只有时刻）",
    "cross_page": "记录跨页",
    "dict_empty": "词典为空",
    "no_allowed": "词典未维护允许取值",
    "term_not_in_dict": "词条不在词典中",
    "single_doc": "仅一份文书有该字段",
    "not_applicable": "情形不适用",
    "no_image": "签名图像不可用",
    "reassessed": "之后有复评",
    "format_variant": "写法不同但取值相同",
}

BASE = datetime(2026, 1, 5, 8, 0)
FULL_PROFILE: dict[str, Any] = {
    "delivery_mode": "顺产",
    "analgesia": True,
    "critical": True,
    "surgery": True,
    "newborn_transfer": True,
    "discharged": True,
    "fetus_count": 1,
}
DELIVERY_MODES = ("顺产", "剖宫产", "顺转剖")

RawCases = dict[str, tuple[dict[str, Any], str, str]]  # 用例类型 → (输入, 期望状态, 说明)


@dataclass
class StdCase:
    rule_no: str
    case_type: str
    title: str
    spec: dict[str, Any]
    expected: str
    note: str = ""
    source: str = "auto"  # auto 标准用例 / manual 人工用例
    case_id: str = ""  # 指定用例编号；留空按“TC-规则编号-用例类型”生成

    @property
    def case_no(self) -> str:
        return self.case_id or f"TC-{self.rule_no}-{self.case_type}"


# --------------------------------------------------------------------------- 小工具
def _t(minutes: float, base: datetime = BASE) -> str:
    return (base + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M")


def _dt(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M")


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def _mark(present: bool | None) -> dict[str, Any]:
    """勾选/签名区域的判读结果：True 有标记，False 空，None 无法判读。"""
    return {"value": present, "value_type": "bool", "raw": {True: "√", False: "", None: ""}[present]}


def _unparsable(raw: str, value_type: str = "number") -> dict[str, Any]:
    """有原文但按字段类型无法归一化的值（如体重栏写“卧床”）。"""
    return {"raw": raw, "value": None, "value_type": value_type}


def _sig(page: int) -> dict[str, Any]:
    """签名区域：取值“有签名”，位置在第 page 页中部（样图整幅即签名）。"""
    return {"value": True, "value_type": "bool", "raw": "签名", "bbox": [0.05, 0.1, 0.95, 0.9], "page_index": page}


def _hit_status(rule: Rule) -> str:
    return "hint" if rule.tier == "L2" else "hit"


def _conditions(rule: Rule, cond: Any = None) -> list[tuple[str, Any]]:
    """规则的全部适用条件：规则自带的 profile_when，加上条件自带的 when（应有文书）。"""
    items = list((rule.profile_when or {}).items())
    when = (getattr(cond, "when", None) or {}) if cond is not None else {}
    return items + list(when.items())


def _profile_for(rule: Rule, cond: Any = None) -> dict[str, Any]:
    """让规则适用的病例概况。"""
    profile = {k: FULL_PROFILE[k] for k in rule.requires_profile}
    for key, expected in _conditions(rule, cond):
        profile[key] = expected[0] if isinstance(expected, list) else expected
    return profile


def _profile_against(rule: Rule, cond: Any = None) -> dict[str, Any] | None:
    """让规则“情形不适用”的病例概况；规则没有适用条件时返回 None。"""
    conditions = _conditions(rule, cond)
    if not conditions:
        return None
    profile = _profile_for(rule, cond)
    for key, expected in conditions:
        options = expected if isinstance(expected, list) else [expected]
        if isinstance(options[0], bool):
            profile[key] = not options[0]
        else:
            pool = DELIVERY_MODES if key == "delivery_mode" else (*options, "其他")
            profile[key] = next((x for x in pool if x not in options), options[0])
    return profile


def _profile_keys(rule: Rule, cond: Any = None) -> list[str]:
    """判断是否适用时必须填写的病例概况项。"""
    return list(dict.fromkeys([*rule.requires_profile, *(k for k, _ in _conditions(rule, cond))]))


def _doc(
    doc_type: str,
    fields: dict[str, Any] | None = None,
    *,
    id: int = 1,
    text: str | None = None,
    pages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    d: dict[str, Any] = {"id": id, "doc_type": doc_type, "title": doc_type}
    if fields is not None:
        d["fields"] = fields
    if text is not None:
        d["text"] = text
    if pages is not None:
        d["pages"] = pages
    return d


def _spec(rule: Rule, *docs: dict[str, Any], profile: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"case_id": 1, "case_code": "TEST", "profile": _profile_for(rule) if profile is None else profile, "documents": list(docs)}
    spec.update(extra)
    return spec


def _main_type(rule: Rule, c: Any) -> str:
    if rule.doc_types and rule.doc_types != ["*"]:
        return rule.doc_types[0]
    docs = getattr(c, "docs", None) or getattr(c, "order_doc_types", None)
    return docs[0] if docs else "TW"


# --------------------------------------------------------------------------- 各条件类型的生成器
def _required_empty(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    row_wise = "{row}" in rule.message
    n = 3 if row_wise else 1
    first = c.fields[0]

    def values(code: str, value: Any) -> Any:
        return [value] * n if row_wise else value

    def fields(alt: bool = False, **over: Any) -> dict[str, Any]:
        out = {f: values(f, sample_raw(f, alt)) for f in c.fields}
        out.update(over)
        return out

    def one_row(code: str, value: Any) -> Any:
        rows = [sample_raw(code)] * n
        rows[min(1, n - 1)] = value
        return rows

    def spec(f: dict[str, Any]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), f))

    out: RawCases = {
        HIT: (spec(fields(**{first: one_row(first, "")})), _hit_status(rule), f"“{first}”为空"),
        MISS: (spec(fields()), "miss", "全部已填"),
        NORMAL: (spec(fields(alt=True)), "miss", "典型完整记录"),
    }
    special = _unparsable(c.ignore_values[0]) if c.ignore_values else "0"
    out[BOUNDARY] = (spec(fields(**{first: one_row(first, special)})), "miss", f"“{special if isinstance(special, str) else special['raw']}”不算空项")
    if row_wise:
        out["precondition"] = (spec({f: [""] for f in c.fields}), _hit_status(rule), "只有一行且为空")
    return out


def _time_order(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    def spec(earlier: str, later: str) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {c.earlier: earlier, c.later: later}))

    out: RawCases = {
        HIT: (spec("2026-01-05 13:00", "2026-01-05 12:00"), _hit_status(rule), "前项晚于后项"),
        MISS: (spec(_t(0), _t(240)), "miss", "前项早于后项"),
        BOUNDARY: (spec(_t(0), _t(0)), "miss" if c.allow_equal else _hit_status(rule), "两者相等"),
        NORMAL: (spec(_t(0), _t(30)), "miss", "间隔 30 分钟"),
        "precondition": (spec("", _t(240)), "skipped", "时间为空时不判定"),
    }
    if c.max_gap_minutes is not None:
        out["over_gap"] = (spec(_t(0), _t(c.max_gap_minutes + 1)), _hit_status(rule), "间隔超过最大间隔")
    return out


def _max_gap(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    threshold = c.threshold_minutes
    extra: dict[str, Any] = {}
    if c.start_field:
        extra[c.start_field] = _t(-60)
    if c.end_field:
        extra[c.end_field] = _t(threshold * 2 + 180)

    def spec(times: list[str]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {**extra, c.field: times}))

    step = threshold / 4
    return {
        HIT: (spec([_t(0), _t(threshold + 30)]), _hit_status(rule), "相邻间隔超过阈值"),
        MISS: (spec([_t(0), _t(threshold - 30)]), "miss", "间隔在阈值内"),
        BOUNDARY: (spec([_t(0), _t(threshold)]), "miss", "间隔恰等于阈值（不超过）"),
        NORMAL: (spec([_t(k * step) for k in range(4)]), "miss", "多条连续记录"),
        "precondition": (spec([_t(0)]), "skipped", "少于两条记录"),
    }


def _frequency(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    field = c.field
    tol = c.tolerance_minutes
    start = BASE
    extra: dict[str, Any] = {}
    if c.start_field:
        extra[c.start_field] = _dt(start)
    if c.end_field:
        extra[c.end_field] = _dt(start + timedelta(days=2, hours=13))  # 终点留出余量，末尾时点加偏移仍在区间内

    def spec(times: list[Any]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {**extra, field: times}))

    def interval_cases(points: list[datetime]) -> RawCases:
        """按间隔/固定时点核对的四类用例：points 为应记录的全部时点。"""
        all_points = [_dt(p) for p in points]
        sparse = [_dt(p) for k, p in enumerate(points) if k % 2 == 0]
        offset = list(all_points)
        k = min(1, len(points) - 1)
        offset[k] = _dt(points[k] + timedelta(minutes=tol))
        jitter = min(5, tol)
        return {
            HIT: (spec(sparse), _hit_status(rule), "缺少部分应记录时点"),
            MISS: (spec(all_points), "miss", "时点齐全"),
            BOUNDARY: (spec(offset), "miss", "记录偏移恰等于容差"),
            NORMAL: (spec([_dt(p + timedelta(minutes=jitter)) for p in points]), "miss", "时点齐全（略有偏移）"),
            "no_records": (spec([""]), "needs_review", "没有任何记录可供核对"),
        }

    if c.anchor_times:
        if c.end_field:
            end = start + timedelta(days=2, hours=13)
        elif c.duration_minutes:
            end = start + timedelta(minutes=c.duration_minutes)
        else:  # 区间终点取末条记录
            end = start + timedelta(days=3)
        points: list[datetime] = []
        day = start.date()
        while day <= end.date():
            for anchor in c.anchor_times:
                point = datetime.combine(day, time(int(anchor[:2]), int(anchor[-2:])))
                if start - timedelta(minutes=tol) <= point <= end + timedelta(minutes=tol):
                    points.append(point)
            day += timedelta(days=1)
        return interval_cases(points or [start])

    if c.every_minutes:
        every = c.every_minutes
        if c.duration_minutes and not c.end_field:
            end = start + timedelta(minutes=c.duration_minutes)
        else:
            end = start + timedelta(minutes=3 * every)
            if c.end_field:
                extra[c.end_field] = _dt(end)
        points = []
        point = start
        while point <= end + timedelta(minutes=tol):
            points.append(point)
            point += timedelta(minutes=every)
        return interval_cases(points)

    per_day = c.per_day or 1
    end = start + timedelta(hours=36)
    if c.end_field:
        extra[c.end_field] = _dt(end)

    def day_records(day_offset: int, count: int, with_seconds: bool = False) -> list[str]:
        """某一天里 count 条记录，均匀落在 08:00～18:00（保证落在记录区间内）。"""
        hours = [8] if count == 1 else [8 + int(10 * k / (count - 1)) for k in range(count)]
        base = start.date() + timedelta(days=day_offset)
        fmt = "%Y-%m-%d %H:%M:00" if with_seconds else "%Y-%m-%d %H:%M"
        return [datetime.combine(base, time(hour=h)).strftime(fmt) for h in hours]

    fewer = per_day - 1 if c.end_field else max(0, per_day - 2)
    return {
        HIT: (spec(day_records(0, per_day) + day_records(1, fewer)), _hit_status(rule), "末日记录条数不足"),
        MISS: (spec(day_records(0, per_day + 1) + day_records(1, per_day + 1)), "miss", "每日条数多于要求"),
        BOUNDARY: (spec(day_records(0, per_day) + day_records(1, per_day)), "miss", "每日条数恰等于要求"),
        NORMAL: (spec(day_records(0, per_day, True) + day_records(1, per_day, True)), "miss", "每日条数恰等于要求（带秒的写法）"),
        "no_records": (spec([""]), "needs_review", "没有任何记录可供核对"),
    }


def _pick_frequency_code(dicts: DictionarySet) -> tuple[str | None, float | None]:
    """从频次词典里选一个可换算为间隔分钟数的代码。"""
    codes = dicts.terms("frequency_codes")
    for want in (120, 60):
        entry = next((e for e in codes if e["attrs"].get("every_minutes") == want), None)
        if entry:
            return entry["term"], float(want)
    entry = next((e for e in codes if e["attrs"].get("every_minutes")), None)
    return (entry["term"], float(entry["attrs"]["every_minutes"])) if entry else (None, None)


def _order_frequency(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    record_type = _main_type(rule, c)
    order_type = (c.order_doc_types or ["YZ"])[0]
    code, every = _pick_frequency_code(dicts)
    terms = dicts.terms(c.order_term_dict)
    term = next((e["term"] for e in terms if e["term"] == c.order_term), c.order_term)

    def order(content: str = term, freq: str | None = code, start: str | None = None, stop: str | None = None) -> dict[str, Any]:
        rows: dict[str, Any] = {c.order_content_field: [content], c.order_frequency_field: [freq]}
        if start is not None:
            rows[c.order_start_field] = [start]
        if stop is not None:
            rows[c.order_stop_field] = [stop]
        return _doc(order_type, rows, id=2)

    def spec(records: list[Any], order_doc: dict[str, Any]) -> dict[str, Any]:
        return _spec(rule, _doc(record_type, {c.record_field: records}), order_doc)

    if code is None or every is None:
        # 词典里没有可换算的频次代码：只能生成不依赖间隔的用例
        recs = [_t(0), _t(120), _t(240)]
        return {
            "freq_unparseable": (spec(recs, order(freq="__无法解析__")), "needs_review", "频次代码不在词典中"),
            "no_order": (spec(recs, order(content="会阴擦洗")), "skipped" if c.default_every_minutes is None and c.default_per_day is None else "miss", "无对应医嘱"),
            "no_records": (spec([""], order()), "needs_review", "有医嘱但没有任何记录"),
        }

    tol = c.tolerance_minutes
    start = BASE
    points = [start + timedelta(minutes=k * every) for k in range(4)]
    all_recs = [_dt(p) for p in points]
    boundary = list(all_recs)
    boundary[1] = _dt(points[1] + timedelta(minutes=tol))
    has_default = c.default_every_minutes is not None or c.default_per_day is not None
    out: RawCases = {
        HIT: (spec([all_recs[k] for k in (0, 2)], order()), _hit_status(rule), "缺少部分应记录时点"),
        MISS: (spec(all_recs, order()), "miss", "时点齐全"),
        BOUNDARY: (spec(boundary, order()), "miss", "记录偏移恰等于容差"),
        NORMAL: (spec([_dt(p + timedelta(minutes=5)) for p in points], order()), "miss", "时点齐全（略有偏移）"),
        "freq_unparseable": (spec(all_recs, order(freq="__无法解析__")), "needs_review", "频次代码不在词典中"),
        "no_records": (spec([""], order()), "needs_review", "有医嘱但没有任何记录"),
        "order_window": (
            spec([_dt(points[0] - timedelta(minutes=every))] + all_recs + [_dt(points[-1] + timedelta(minutes=every))], order()),
            "miss",
            "医嘱起止区间外的记录不参与核对",
        ),
        "cross_page": (
            spec([{"value": _dt(p), "page_index": 1 if k < 2 else 2} for k, p in enumerate(points)], order()),
            "miss",
            "记录分布在两页",
        ),
    }
    if not has_default:
        out["no_order"] = (spec(all_recs, order(content="会阴擦洗")), "skipped", "医嘱单中没有对应医嘱且无默认口径")
    night = datetime(2026, 1, 5, 22, 0)
    periods = max(2, min(4, int(8 * 60 / every)))
    night_points = [night + timedelta(minutes=k * every) for k in range(periods + 1)]
    night_order = order(start=_dt(night), stop=_dt(night_points[-1]))
    out["cross_midnight"] = (spec([_dt(p) for p in night_points], night_order), "miss", "带完整日期，可正确核对")
    out["cross_midnight_time_only"] = (spec([p.strftime("%H:%M") for p in night_points], night_order), "needs_review", "只有时刻、跨午夜时无法确认")
    return out


def _numeric_range(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    lo, hi = c.min, c.max
    span = (hi - lo) if lo is not None and hi is not None else 10.0

    def spec(value: str) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {c.field: value}))

    mid = (lo + hi) / 2 if lo is not None and hi is not None else (lo + span / 2 if lo is not None else hi - span / 2)
    out: RawCases = {MISS: (spec(_num(mid)), "miss", "取值在范围内"), NORMAL: (spec(_num(mid + span / 10)), "miss", "另一在范围内的取值")}
    if lo is not None:
        out[HIT] = (spec(_num(lo - span / 10)), _hit_status(rule), "低于下限")
        out[BOUNDARY] = (spec(_num(lo)), "miss", "恰等于下限")
    else:
        out[HIT] = (spec(_num(hi + span / 10)), _hit_status(rule), "高于上限")
        out[BOUNDARY] = (spec(_num(hi)), "miss", "恰等于上限")
    out["non_numeric"] = (spec("拒测"), "miss", "无法解析为数值时不判定")
    return out


def _numeric_calc(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    doc_type = _main_type(rule, c)

    def spec(fields: dict[str, Any]) -> dict[str, Any]:
        return _spec(rule, _doc(doc_type, fields))

    if c.op == "diff":
        limit = c.max_abs if c.max_abs is not None else 10.0
        base = 10.0

        def both(b: float) -> dict[str, Any]:
            return {c.a: _num(base), c.b: _num(b)}

        return {
            HIT: (spec(both(base + limit + 1)), _hit_status(rule), "差值超过允许范围"),
            MISS: (spec(both(base + limit - 1)), "miss", "差值在允许范围内"),
            BOUNDARY: (spec(both(base + limit)), "miss", "差值恰等于允许范围"),
            NORMAL: (spec(both(base + 2)), "miss", "差值在允许范围内"),
            "precondition": (spec({c.a: _num(base), c.b: ""}), "skipped", "数值不完整"),
        }
    count = len(c.fields)
    target = 10 * count
    tol = c.tolerance

    def values(delta_field: int | None, delta: float) -> dict[str, Any]:
        return {f: _num(10 + (delta if k == delta_field else 0)) for k, f in enumerate(c.fields)}

    varied = {f: 10 + k for k, f in enumerate(c.fields)}  # 各项取值不同，合计仍然正确
    return {
        HIT: (spec({**values(0, tol + 1), c.target: _num(target)}), _hit_status(rule), "合计与目标不符"),
        MISS: (spec({**values(0, 0), c.target: _num(target)}), "miss", "合计等于目标"),
        BOUNDARY: (spec({**values(0, tol), c.target: _num(target)}), "miss", "偏差恰等于容差"),
        NORMAL: (spec({**{f: _num(v) for f, v in varied.items()}, c.target: _num(sum(varied.values()))}), "miss", "各项取值不同但合计正确"),
        "precondition": (spec({**values(None, 0), c.fields[-1]: ""}), "skipped", "数值不完整"),
    }


def _text_match(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    field = c.field
    good = sample_raw(field)

    def spec(value: str) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {field: value}))

    if c.mode == "regex":
        bad = regex_sample(c.pattern or "")
        if bad is None:
            return {}
        near = regex_near(c.pattern or "", bad) or bad + "（近似）"
        return {
            HIT: (spec(bad), _hit_status(rule), "匹配正则"),
            MISS: (spec(good), "miss", "不匹配正则"),
            BOUNDARY: (spec(near), "miss", "与匹配串相近但不匹配"),
            NORMAL: (spec(good), "miss", "典型取值"),
        }
    if not c.values:
        return {}
    v0 = c.values[0]
    spaced = " ".join(v0) if len(v0) > 1 else "（无）"  # 中间插空格：包含关系不再成立
    table = {
        "in": (v0, good, v0 + "（已说明）", "miss"),
        "not_in": (good, v0, v0 + "（已说明）", _hit_status(rule)),
        "contains": (f"{good}，{v0}", good, f"{good}，{spaced}", "miss"),
        "not_contains": (good, f"{good}，{v0}", f"{good}，{spaced}", _hit_status(rule)),
        "equals": (good, v0, v0 + " ", _hit_status(rule)),
        "not_equals": (v0, good, v0 + " ", _hit_status(rule)),
    }
    bad, ok, near, near_expected = table[c.mode]
    return {
        HIT: (spec(bad), _hit_status(rule), "触发条件"),
        MISS: (spec(ok), "miss", "不触发条件"),
        BOUNDARY: (spec(near), near_expected, "与触发写法相近"),
        NORMAL: (spec(ok), "miss", "典型取值"),
    }


def _dictionary_match(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    doc_type = _main_type(rule, c)

    def spec(rows: list[tuple[str, str]], **extra: Any) -> dict[str, Any]:
        fields = {c.term_field: [r[0] for r in rows], c.value_field: [r[1] for r in rows]}
        return _spec(rule, _doc(doc_type, fields), **extra)

    entries = dicts.terms(c.dict_type)
    if not entries:
        return {"dict_empty": (spec([("任意药名", "口服")], drop_dicts=[c.dict_type]), "skipped", "词典为空时跳过")}
    entry = next((e for e in entries if e["attrs"].get(c.allowed_attr)), None)
    if entry is None:
        return {"no_allowed": (spec([(entries[0]["term"], "口服")]), "needs_review", "词典未维护允许取值时转复核")}
    term, allowed = entry["term"], [str(x) for x in entry["attrs"][c.allowed_attr]]
    bad = "其他途径"
    while any(a in bad or bad in a for a in allowed):
        bad += "X"
    unknown = "未收录词条"
    while dicts.lookup(c.dict_type, unknown) is not None:  # 词典按“包含”匹配，须确认确实匹配不到
        unknown += "X"
    out: RawCases = {
        HIT: (spec([(term, bad)]), _hit_status(rule), "取值不在允许范围"),
        MISS: (spec([(term, allowed[0])]), "miss", "取值在允许范围"),
        BOUNDARY: (spec([(term, "")]), _hit_status(rule), "取值为空"),
        NORMAL: (spec([(term, allowed[0]), (term, allowed[-1])]), "miss", "多行均为允许取值"),
        "dict_empty": (spec([(term, bad)], drop_dicts=[c.dict_type]), "skipped", "词典为空时跳过"),
        "no_allowed": (spec([(term, "口服")], dictionaries=[{"dict_type": c.dict_type, "term": term, "aliases": [], "attrs": {}}]), "needs_review", "未维护允许取值时转复核"),
        "term_not_in_dict": (spec([(unknown, bad)]), "miss", "词条不在词典中不判定"),
    }
    return out


def _cross_doc_equal(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    docs = list(c.docs)
    if len(docs) < 2:
        docs = (docs + ["FM", "XSE"])[:2]
    mode = c.normalize
    if mode == "number":
        value, other, variant = "3250", "3260", "3250.0"
    elif mode == "datetime":
        value, other, variant = "2026-01-05 13:20", "2026-01-05 13:40", "2026/01/05 13:20:00"
    else:
        value = sample_raw(c.field)
        other = sample_raw(c.field, alt=True) if sample_raw(c.field, alt=True) != value else value + "乙"
        variant = f" {value} " if mode == "text" else value

    def spec(values: dict[str, str | None], **extra: Any) -> dict[str, Any]:
        return _spec(rule, *[_doc(code, {c.field: values[code]} if values.get(code) is not None else None, id=k + 1) for k, code in enumerate(docs)], **extra)

    same = {code: value for code in docs}
    if mode == "datetime" and c.tolerance_minutes > 0:
        close = (datetime.strptime(value, "%Y-%m-%d %H:%M") + timedelta(minutes=c.tolerance_minutes)).strftime("%Y-%m-%d %H:%M")
    elif mode == "number" and c.tolerance > 0:
        close = _num(float(value) + c.tolerance)
    else:
        close = variant
    out: RawCases = {
        HIT: (spec({**same, docs[1]: other}), _hit_status(rule), "两份文书取值不同"),
        MISS: (spec(same), "miss", "各文书取值相同"),
        BOUNDARY: (spec({**same, docs[1]: close}), "miss", "在容差内或写法不同但取值相同"),
        NORMAL: (spec(same), "miss", "各文书取值相同"),
        "single_doc": (spec({docs[0]: value}), "skipped", "只有一份文书有该字段时不比对"),
    }
    return out


def _region_presence(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    field = c.field
    want = c.expect == "present"

    def spec(marks: list[bool | None]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {field: [_mark(m) for m in marks]}))

    return {
        HIT: (spec([want, not want, want]), _hit_status(rule), "有一行与预期不符"),
        MISS: (spec([want, want, want]), "miss", "各行均符合预期"),
        BOUNDARY: (spec([want, None, want]), "needs_review", "有一行无法判读"),
        NORMAL: (spec([want, want]), "miss", "典型记录"),
    }


def _person_relation(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    same_expected = c.relation == "same"

    def spec(same: bool | None) -> dict[str, Any]:
        kinds = ("A", "A") if same else ("A", "B")
        fields = {c.left: [_sig(1)], c.right: [_sig(2)]}
        pages = [{"page_index": 1}, {"page_index": 2}]
        images = {"1": kinds[0], "2": kinds[1]} if same is not None else None
        return _spec(rule, _doc(_main_type(rule, c), fields, pages=pages), page_images=images)

    out: RawCases = {
        HIT: (spec(not same_expected), "hint", "两处签名图样与关系要求不符"),
        MISS: (spec(same_expected), "miss", "两处签名图样符合关系要求"),
        BOUNDARY: (spec(None), "needs_review", "签名图像不可用，无法比对"),
        NORMAL: (spec(same_expected), "miss", "典型记录"),
        "precondition": (
            _spec(rule, _doc(_main_type(rule, c), {c.left: [_sig(1)], c.right: [_mark(False)]})),
            "skipped",
            "签名区域为空时不比对",
        ),
    }
    return out


def _document_presence(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    expected = list(c.expected)
    applies = _profile_for(rule, c)

    def spec(present: list[str], profile: dict[str, Any] | None = None) -> dict[str, Any]:
        return _spec(rule, *[_doc(code, id=k + 1) for k, code in enumerate(dict.fromkeys(present))], profile=profile)

    out: RawCases = {
        HIT: (spec(expected[1:], applies), "needs_review", "缺少应有文书，待确认"),
        MISS: (spec(expected, applies), "miss", "应有文书齐全"),
        NORMAL: (spec([*expected, "HL", "BZ"], applies), "miss", "应有文书齐全且有其他文书"),
    }
    against = _profile_against(rule, c)
    if against is not None:
        out["not_applicable"] = (spec([], against), "skipped", "病例概况不属于该情形")
    keys = [k for k in _profile_keys(rule, c)]
    if keys:
        out[BOUNDARY] = (spec([], {k: v for k, v in applies.items() if k not in keys}), "skipped", "病例概况未填写时只提示不判定")
    else:
        out[BOUNDARY] = (spec([], applies), "needs_review", "患者组内没有任何文书")
    return out


def _fulltext_search(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    doc_type = _main_type(rule, c)
    samples = [(p, regex_sample(p)) for p in c.patterns]
    if any(s is None for _, s in samples):
        return {}
    absent = c.must == "absent"
    plain = ["姓名 测试患者甲", "住院号 T000001", "入院日期 2026-01-05", "科别 产房 床位 12"]

    def spec(lines: list[str]) -> dict[str, Any]:
        return _spec(rule, _doc(doc_type, text="\n".join(lines)))

    hits = [s for _, s in samples]
    nears = [regex_near(p, s) or s + "（近似）" for p, s in samples]
    if absent:
        return {
            HIT: (spec([*plain, *hits]), _hit_status(rule), "全文出现检索内容"),
            MISS: (spec([*plain, *nears]), "miss", "有相近文字但不匹配"),
            BOUNDARY: (spec([*plain, " ".join(hits[0])]), "miss", "检索词被拆开后不匹配（按文字块匹配）"),
            NORMAL: (spec(plain), "miss", "典型正文"),
        }
    # must == present：检索内容必须出现
    boundary = [*plain, *(s.upper() for _, s in samples)] if not c.case_sensitive else [*plain, *nears]
    return {
        HIT: (spec([*plain, *hits[1:]]), _hit_status(rule), "缺少应出现的检索内容"),
        MISS: (spec([*plain, *hits]), "miss", "检索内容齐全"),
        BOUNDARY: (spec(boundary), "miss", "大小写不同（不区分大小写时仍算出现）" if not c.case_sensitive else "有相近文字但不匹配"),
        NORMAL: (spec([*plain, "护理记录：入院一般护理记录已书写", *hits]), "miss", "典型正文"),
    }


def _required_when(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    when_field, required_field = c.when_field, c.required_field
    typical = sample_raw(when_field)
    if c.when_nonempty:
        trigger, idle = typical, ""
    elif c.equals_any:
        trigger, idle = c.equals_any[0], typical
    else:
        trigger, idle = f"{typical} {c.contains_any[0]}", typical
    value = sample_raw(required_field)

    def spec(when: list[str], required: list[str]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {when_field: when, required_field: required}))

    out: RawCases = {
        HIT: (spec([trigger] * 3, [value, "", value]), _hit_status(rule), "触发行的必填项为空"),
        MISS: (spec([trigger] * 3, [value] * 3), "miss", "触发行的必填项已填"),
        NORMAL: (spec([trigger, idle, trigger], [value] * 3), "miss", "混合行均符合要求"),
    }
    if c.hit_when_none:
        out[BOUNDARY] = (spec([idle] * 3, ["", "", ""]), _hit_status(rule), "应触发而没有任何触发行")
    else:
        out[BOUNDARY] = (spec([idle] * 3, ["", "", ""]), "miss", "未触发行的必填项为空不算问题")
    return out


def _pair(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    values = {f: sample_raw(f) for f in c.fields}
    first = c.fields[0]

    def spec(rows: list[list[str | None]]) -> dict[str, Any]:
        return _spec(rule, _doc(_main_type(rule, c), {f: [row[k] for row in rows] for k, f in enumerate(c.fields)}))

    complete = [values[f] for f in c.fields]
    half = [values[first]] + [None] * (len(c.fields) - 1)
    return {
        HIT: (spec([half, complete]), _hit_status(rule), "一行只填了一部分"),
        MISS: (spec([complete, complete]), "miss", "各行成对填写"),
        BOUNDARY: (spec([[None] * len(c.fields), complete]), "miss", "整行为空不算问题"),
        NORMAL: (spec([complete, complete, complete]), "miss", "典型记录"),
    }


def _followup_required(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    trigger, op, threshold = c.trigger_field, c.op, c.value
    # (触发值, 不触发值)
    high, low = {
        ">=": (threshold, threshold - 1),
        ">": (threshold + 1, threshold),
        "<=": (threshold, threshold + 1),
        "<": (threshold - 1, threshold),
        "==": (threshold, threshold + 1),
        "!=": (threshold + 1, threshold),
    }[op]
    high, low = _num(high), _num(low)
    measure = sample_raw(c.measure_field) if c.measure_field else ""

    def spec(scores: list[str], measures: list[str] | None = None) -> dict[str, Any]:
        fields: dict[str, Any] = {trigger: scores}
        if c.measure_field:
            fields[c.measure_field] = measures or [""] * len(scores)
        if c.time_field:
            fields[c.time_field] = [_t(30 * k) for k in range(len(scores))]
        return _spec(rule, _doc(_main_type(rule, c), fields))

    out: RawCases = {
        HIT: (spec([low, high]), _hit_status(rule), "达到触发值后既无措施也无复评"),
        NORMAL: (spec([low, low, low]), "miss", "均未达到触发值"),
        "reassessed": (spec([high, low]), "miss", "之后有复评"),
    }
    if c.measure_field:
        out[MISS] = (spec([low, high], ["", measure]), "miss", "本行有措施")
        out[BOUNDARY] = (spec([high, high, low]), "needs_review", "复评分值与上次相同且无措施")
    else:
        out[MISS] = (spec([high, low]), "miss", "之后有复评")
        out[BOUNDARY] = (spec([high, high, low]), "needs_review", "复评分值与上次相同")
        del out["reassessed"]
    return out


def _expression(rule: Rule, c, dicts: DictionarySet) -> RawCases:
    """表达式：在少量候选取值中搜索出各状态的输入。"""
    from chartproof.core.rules.engine import RuleEngine
    from chartproof.core.rules.testcases import build_case

    fields = referenced_fields(c.expr)
    if not fields or len(fields) > 8:
        return {}
    doc_type = _main_type(rule, c)
    engine = RuleEngine(dictionaries=dicts)
    absent = object()

    def doc_of(assignment: dict[str, Any]) -> dict[str, Any]:
        return _doc(doc_type, {k: v for k, v in assignment.items() if v is not absent})

    def run(assignment: dict[str, Any]) -> str:
        results = engine.run_case([rule], build_case(_spec(rule, doc_of(assignment)), dicts), include_inactive=True)
        return results[0].status if results else "skipped"

    def emptiness(assignment: dict[str, Any]) -> int:
        return sum(1 for v in assignment.values() if v is absent or v == "")

    def distance(a: dict[str, Any], b: dict[str, Any]) -> int:
        return sum(1 for f in fields if a[f] != b[f])

    found: dict[str, list[dict[str, Any]]] = {}
    for combo in itertools.product((absent, "", "typical"), repeat=len(fields)):
        assignment = {f: (absent if choice is absent else (sample_raw(f) if choice == "typical" else "")) for f, choice in zip(fields, combo, strict=True)}
        found.setdefault(run(assignment), []).append(assignment)

    want_hit = _hit_status(rule)
    hits = found.get(want_hit, [])
    if not hits:
        return {}
    hit_case = min(hits, key=emptiness)
    normal = {f: sample_raw(f) for f in fields}
    normal_status = run(normal)
    others = [m for status, group in found.items() if status != want_hit for m in group]
    near = min(others, key=lambda m: distance(m, hit_case)) if others else normal
    out: RawCases = {
        HIT: (_spec(rule, doc_of(hit_case)), want_hit, "表达式成立"),
        BOUNDARY: (_spec(rule, doc_of(near)), run(near), "与命中输入相差的字段最少"),
        NORMAL: (_spec(rule, doc_of(normal)), normal_status, "各字段取典型值"),
    }
    misses = sorted(found.get("miss", []), key=emptiness)
    out[MISS] = (_spec(rule, doc_of(misses[0] if misses else near)), "miss" if misses else run(near), "表达式不成立")
    return out


_BUILDERS = {
    "required_empty": _required_empty,
    "time_order": _time_order,
    "max_gap": _max_gap,
    "frequency": _frequency,
    "order_frequency": _order_frequency,
    "numeric_range": _numeric_range,
    "numeric_calc": _numeric_calc,
    "text_match": _text_match,
    "dictionary_match": _dictionary_match,
    "cross_doc_equal": _cross_doc_equal,
    "region_presence": _region_presence,
    "person_relation": _person_relation,
    "document_presence": _document_presence,
    "fulltext_search": _fulltext_search,
    "required_when": _required_when,
    "pair": _pair,
    "followup_required": _followup_required,
    "expression": _expression,
}


def standard_cases(rule: Rule, dictionaries: DictionarySet | None = None) -> list[StdCase]:
    """为一条规则生成标准用例。L3 规则不做命中测试，返回空列表。"""
    if rule.tier == "L3" or rule.condition.type == "manual":
        return []
    dicts = dictionaries or DictionarySet()
    builder = _BUILDERS.get(rule.condition.type)
    raw: RawCases = builder(rule, rule.condition, dicts) if builder else {}
    keys = _profile_keys(rule, rule.condition)
    if keys and HIT in raw:
        spec = copy.deepcopy(raw[HIT][0])
        for key in keys:
            spec["profile"].pop(key, None)
        raw["profile_missing"] = (spec, "skipped", "病例概况未填写时不判定")
    return [StdCase(rule.rule_no, case_type, CASE_LABELS.get(case_type, case_type), spec, expected, note) for case_type, (spec, expected, note) in raw.items()]


__all__ = ["CASE_LABELS", "RawCases", "STANDARD_TYPES", "StdCase", "standard_cases"]
