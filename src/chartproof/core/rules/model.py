"""规则数据模型（V7 6.1）。加载时严格校验：未知字段、类型不符、层级与输出形态矛盾都会报错。"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Tier = Literal["L1", "L2", "L3"]
OutputKind = Literal["issue", "review", "checklist"]
RuleFamily = Literal["single", "cross", "expected_doc", "order_frequency", "fulltext"]
Severity = Literal["严重", "警告", "提示"]
ConfirmationStatus = Literal["待科室确认", "已确认"]


class _Cond(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str


class Manual(_Cond):
    """L3：不做自动判定，只进人工检查清单。"""

    type: Literal["manual"]


class RequiredEmpty(_Cond):
    """必填/空项：列出的字段任一为空即命中；重复记录按行判断。"""

    type: Literal["required_empty"]
    fields: list[str]
    ignore_values: list[str] = Field(default_factory=list)  # 如“卧床”视同已填


class TimeOrder(_Cond):
    type: Literal["time_order"]
    earlier: str
    later: str
    allow_equal: bool = False
    max_gap_minutes: float | None = None


class MaxGap(_Cond):
    """相邻记录的最大间隔（如胎心不超过 4 小时）。"""

    type: Literal["max_gap"]
    field: str
    threshold_minutes: float
    start_field: str | None = None
    end_field: str | None = None


class Frequency(_Cond):
    """固定频次：按间隔或固定时点逐点核对。"""

    type: Literal["frequency"]
    field: str
    every_minutes: float | None = None
    start_field: str | None = None
    end_field: str | None = None
    duration_minutes: float | None = None
    anchor_times: list[str] = Field(default_factory=list)  # ["07:00", "15:00", "21:00"]
    tolerance_minutes: float = 20
    per_day: int | None = None  # 每日至少 N 次（无固定时点时使用）


class OrderFrequency(_Cond):
    """按医嘱频次核对记录（V7 FR-48）。"""

    type: Literal["order_frequency"]
    order_term: str
    order_term_dict: str = "order_terms"
    order_content_field: str = "order_content"
    order_frequency_field: str = "order_frequency"
    order_start_field: str = "order_start"
    order_stop_field: str = "order_stop"
    order_doc_types: list[str] = Field(default_factory=lambda: ["YZ"])
    record_field: str
    default_every_minutes: float | None = None
    default_per_day: int | None = None
    tolerance_minutes: float = 20


class NumericRange(_Cond):
    type: Literal["numeric_range"]
    field: str
    min: float | None = None
    max: float | None = None


class NumericCalc(_Cond):
    type: Literal["numeric_calc"]
    op: Literal["diff", "sum"]
    a: str | None = None
    b: str | None = None
    fields: list[str] = Field(default_factory=list)
    target: str | None = None
    max_abs: float | None = None
    tolerance: float = 0.0


class TextMatch(_Cond):
    type: Literal["text_match"]
    field: str
    mode: Literal["in", "not_in", "contains", "not_contains", "regex", "equals", "not_equals"]
    values: list[str] = Field(default_factory=list)
    pattern: str | None = None


class DictionaryMatch(_Cond):
    """词条在词典中，而取值不在允许列表里 → 命中（如卡孕栓给药途径）。"""

    type: Literal["dictionary_match"]
    term_field: str
    value_field: str
    dict_type: str
    allowed_attr: str = "allowed"


class CrossDocEqual(_Cond):
    type: Literal["cross_doc_equal"]
    field: str
    docs: list[str] = Field(default_factory=list)
    tolerance_minutes: float = 0  # 日期时间类取值的容差（分钟）
    tolerance: float = 0  # 数值类取值的容差
    normalize: Literal["none", "number", "datetime", "text"] = "none"


class RegionPresence(_Cond):
    """勾选框/签名区域是否有标记；判读不确定时转复核。"""

    type: Literal["region_presence"]
    field: str
    expect: Literal["present", "absent"] = "present"


class PersonRelation(_Cond):
    """两处签名图样相似度提示（L2）。"""

    type: Literal["person_relation"]
    left: str
    right: str
    relation: Literal["different", "same"] = "different"
    threshold: float = 0.85


class DocumentPresence(_Cond):
    """应有文书检查（V7 FR-45）。"""

    type: Literal["document_presence"]
    expected: list[str]
    when: dict[str, Any] | None = None
    item_names: dict[str, str] = Field(default_factory=dict)


class FullTextSearch(_Cond):
    type: Literal["fulltext_search"]
    patterns: list[str]
    must: Literal["absent", "present"] = "absent"
    case_sensitive: bool = False


class RequiredWhen(_Cond):
    """同一行里，条件字段满足时，必填字段不能为空。三种触发方式：非空 / 等于任一 / 包含任一。"""

    type: Literal["required_when"]
    when_field: str
    required_field: str
    when_nonempty: bool = False
    equals_any: list[str] = Field(default_factory=list)
    contains_any: list[str] = Field(default_factory=list)
    hit_when_none: bool = False  # 一行都没触发时也判为问题


class Pair(_Cond):
    """成对字段：只能同时有或同时无（如大便次数与量）。"""

    type: Literal["pair"]
    fields: list[str] = Field(min_length=2)


class FollowupRequired(_Cond):
    """触发条件成立的那一行必须有措施，或之后必须有一行复评（如疼痛评分≥4 须复评/止痛措施）。"""

    type: Literal["followup_required"]
    trigger_field: str
    op: Literal[">=", "<=", ">", "<", "==", "!="]
    value: float
    measure_field: str | None = None
    time_field: str | None = None


class Expression(_Cond):
    """自定义组合条件：类 JSON Logic 的小表达式语言，结果为真即命中。"""

    type: Literal["expression"]
    expr: dict[str, Any]


Condition = Annotated[
    Manual | RequiredEmpty | TimeOrder | MaxGap | Frequency | OrderFrequency | NumericRange | NumericCalc | TextMatch | DictionaryMatch | CrossDocEqual | RegionPresence | PersonRelation | DocumentPresence | FullTextSearch | Pair | RequiredWhen | FollowupRequired | Expression,
    Field(discriminator="type"),
]


class Quality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_confidence: float | None = None  # None 表示沿用全局默认（临时值）
    on_low_confidence: Literal["needs_review", "skip"] = "needs_review"


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_no: str = Field(pattern=r"^R-[A-Z]+-\d{2}$")
    name: str
    problem_types: list[int] = Field(default_factory=list)
    rule_family: RuleFamily = "single"
    doc_types: list[str] = Field(default_factory=lambda: ["*"])
    template_versions: list[str] = Field(default_factory=lambda: ["*"])
    tier: Tier
    output_kind: OutputKind
    severity: Severity = "警告"
    premise: str = ""
    requires_profile: list[str] = Field(default_factory=list)
    profile_when: dict[str, Any] | None = None  # 病例概况适用条件，如 {"surgery": true}
    required_fields: list[str] = Field(default_factory=list)
    condition: Condition
    params: dict[str, Any] = Field(default_factory=dict)
    locator: dict[str, Any] = Field(default_factory=dict)  # 原文定位方式：字段区域/关键词锚点/关联文字块
    message: str = ""
    suggestion: str = ""
    quality: Quality = Field(default_factory=Quality)
    exceptions: list[Condition] = Field(default_factory=list)
    ai_assist: bool = False
    ai_instruction: str = ""
    confirmation_status: ConfirmationStatus = "待科室确认"
    basis: str = ""
    owner: str = "待定"
    enabled: bool = True
    draft: bool = False  # 草稿：新建尚未通过测试用例验证，不参与执行
    version: str = "0.1"
    test_cases: list[str] = Field(default_factory=list)
    preset_version: int = 0

    @property
    def status_label(self) -> str:
        """启用状态（V7 6.1）：草稿 / 启用 / 停用。"""
        if self.draft:
            return "草稿"
        return "启用" if self.enabled else "停用"

    @property
    def active(self) -> bool:
        """是否参与执行：启用且非草稿。"""
        return self.enabled and not self.draft

    @model_validator(mode="after")
    def _check(self) -> Rule:
        if self.tier == "L3" and self.output_kind != "checklist":
            raise ValueError("L3 规则的输出形态必须是人工检查清单（checklist）")
        if self.tier == "L2" and self.output_kind != "review":
            raise ValueError("L2 规则的输出形态必须是复核项（review）")
        if self.tier == "L1" and self.output_kind == "checklist":
            raise ValueError("L1 规则不能输出为人工检查清单")
        for no in self.problem_types:
            if no < 1:
                raise ValueError(f"问题类型序号必须为正整数: {no}")  # 预置 1～94，用户可新增
        return self

    # ------------------------------------------------------------------ 数据库映射
    _JSON_COLS: ClassVar[dict[str, str]] = {
        "problem_types": "problem_types_json",
        "doc_types": "doc_types_json",
        "template_versions": "template_versions_json",
        "requires_profile": "requires_profile_json",
        "profile_when": "profile_when_json",
        "required_fields": "required_fields_json",
        "condition": "condition_json",
        "params": "params_json",
        "locator": "locator_json",
        "quality": "quality_requirement_json",
        "exceptions": "exception_json",
    }

    def to_row(self) -> dict[str, Any]:
        data = self.model_dump()
        row: dict[str] = {}
        for key, value in data.items():
            col = self._JSON_COLS.get(key)
            if col:
                row[col] = {} if value is None else value  # profile_when 为空时写 {}，列不允许 NULL
            elif key in ("test_cases", "message", "suggestion"):  # 提示语、建议在库里以 *_template 列保存
                continue
            else:
                row[key] = value
        row["draft"] = int(self.draft)
        row["message_template"] = self.message
        row["suggestion_template"] = self.suggestion
        row["enabled"] = int(self.enabled)
        row["ai_assist"] = int(self.ai_assist)
        # 只保留规则表真实存在的列，避免模型新增字段时把整个同步流程带崩
        if self._TABLE_COLUMNS is not None:
            row = {k: v for k, v in row.items() if k in self._TABLE_COLUMNS}
        return row

    _TABLE_COLUMNS: ClassVar[set[str] | None] = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Rule:
        data = dict(row)
        for key, col in cls._JSON_COLS.items():
            data[key] = row.get(col)
        data["profile_when"] = row.get("profile_when_json") or None  # 空 {} 即“无适用条件”
        data["enabled"] = bool(row.get("enabled", True))
        data["draft"] = bool(row.get("draft", False))
        data["ai_assist"] = bool(row.get("ai_assist", False))
        data["message"] = row.get("message_template") or ""
        data["suggestion"] = row.get("suggestion_template") or ""
        data["test_cases"] = []
        allowed = set(cls.model_fields)
        return cls.model_validate({k: v for k, v in data.items() if k in allowed})


def condition_fields(cond: BaseModel) -> list[str]:
    """条件直接引用的字段编码（不含跨文书规则在别的文书里取的字段）。"""
    t = cond.type
    if t == "required_empty" or t == "pair":
        return list(cond.fields)
    if t == "time_order":
        return [cond.earlier, cond.later]
    if t in ("max_gap", "frequency"):
        return [x for x in (cond.field, getattr(cond, "start_field", None), getattr(cond, "end_field", None)) if x]
    if t == "order_frequency":
        return [cond.record_field]
    if t == "numeric_range" or t == "text_match" or t == "region_presence":
        return [cond.field]
    if t == "numeric_calc":
        return [x for x in ([cond.a, cond.b, cond.target] if cond.op == "diff" else [*cond.fields, cond.target]) if x]
    if t == "dictionary_match":
        return [cond.term_field, cond.value_field]
    if t == "person_relation":
        return [cond.left, cond.right]
    if t == "required_when":
        return [cond.when_field, cond.required_field]
    if t == "followup_required":
        return [x for x in (cond.trigger_field, cond.measure_field, cond.time_field) if x]
    if t == "expression":
        from chartproof.core.rules.expressions import referenced_fields

        return list(referenced_fields(cond.expr))
    return []
