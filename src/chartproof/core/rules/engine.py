"""规则执行引擎（V7 FR-23、FR-24、6.2）。

执行流程（每条规则、每份文书）：
  层级判断 → 病例概况前提 → 模板版本 → 字段存在性 → 关键字段质量门槛 → 条件求值 → 例外清单 → 输出
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from chartproof.core.rules.conditions import HANDLERS, HINT, HIT, REVIEW, SKIP, EvalContext, Out, c_expression, evidence_of
from chartproof.core.rules.context import (
    PROFILE_LABELS,
    CaseContext,
    DictionarySet,
    DocumentContext,
)
from chartproof.core.rules.model import Rule, condition_fields
from chartproof.core.rules.values import FieldValue

log = logging.getLogger(__name__)

# 规则执行状态（V7 6.2）
ST_HIT = "hit"
ST_MISS = "miss"
ST_SKIPPED = "skipped"
ST_NEEDS_REVIEW = "needs_review"
ST_HINT = "hint"
ST_MANUAL_ONLY = "manual_only"
ST_ERROR = "error"

# 文书在执行记录里“被卡住”的原因类别
BLOCK_TEMPLATE = "template"  # 因模板/字段缺失而跳过


@dataclass
class RuleResult:
    rule_no: str
    rule_version: str
    tier: str
    output_kind: str
    severity: str
    problem_types: list[int]
    confirmation_status: str
    status: str
    document_id: int | None = None
    case_id: int | None = None
    reason: str = ""
    outs: list[Out] = field(default_factory=list)

    @property
    def blocks_template(self) -> bool:
        return self.status == ST_SKIPPED and self.reason.startswith("字段缺失")

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_no": self.rule_no,
            "rule_version": self.rule_version,
            "tier": self.tier,
            "output_kind": self.output_kind,
            "severity": self.severity,
            "problem_types": self.problem_types,
            "confirmation_status": self.confirmation_status,
            "status": self.status,
            "document_id": self.document_id,
            "case_id": self.case_id,
            "reason": self.reason,
            "outs": [
                {
                    "message": o.message,
                    "suggestion": o.suggestion,
                    "evidence": [e.to_dict() for e in o.evidence],
                    "loc_key": o.loc_key,
                    "related_document_id": o.related_document_id,
                    "reason_type": o.reason_type,
                }
                for o in self.outs
            ],
        }


def _out_from_dict(o: dict[str, Any]) -> Out:
    from chartproof.core.rules.context import Evidence

    return Out(
        message=o.get("message", ""),
        suggestion=o.get("suggestion", ""),
        evidence=[Evidence(e.get("document_id"), e.get("page_index"), e.get("bbox"), e.get("text", "")) for e in o.get("evidence", [])],
        loc_key=o.get("loc_key", ""),
        related_document_id=o.get("related_document_id"),
        reason_type=o.get("reason_type", ""),
    )


def result_from_dict(d: dict[str, Any]) -> RuleResult:
    return RuleResult(
        rule_no=d["rule_no"],
        rule_version=d.get("rule_version", ""),
        tier=d.get("tier", "L1"),
        output_kind=d.get("output_kind", "issue"),
        severity=d.get("severity", "警告"),
        problem_types=list(d.get("problem_types", [])),
        confirmation_status=d.get("confirmation_status", "待科室确认"),
        status=d["status"],
        document_id=d.get("document_id"),
        case_id=d.get("case_id"),
        reason=d.get("reason", ""),
        outs=[_out_from_dict(o) for o in d.get("outs", [])],
    )


class RuleEngine:
    def __init__(
        self,
        *,
        dictionaries: DictionarySet | None = None,
        default_min_confidence: float | None = 0.85,
        field_labels: dict[str, str] | None = None,
        doc_type_labels: dict[str, str] | None = None,
        page_image_fn: Callable[[int | None, int | None], Any] | None = None,
    ):
        self.dictionaries = dictionaries or DictionarySet()
        self.default_min_confidence = default_min_confidence
        self.field_labels = field_labels or {}
        self.doc_type_labels = doc_type_labels or {}
        self.page_image_fn = page_image_fn

    # ---- 供条件处理器使用的标签与图像 ----
    def field_label(self, code: str) -> str:
        return self.field_labels.get(code, code)

    def doc_type_label(self, code: str) -> str:
        return self.doc_type_labels.get(code.upper(), code)

    def signature_similarity(self, a: FieldValue, b: FieldValue) -> float | None:
        """两处签名区域的图样相似度；任一缺图像时返回 None。"""
        if self.page_image_fn is None or not a.bbox or not b.bbox:
            return None
        img_a = self.page_image_fn(a.document_id, a.page_index)
        img_b = self.page_image_fn(b.document_id, b.page_index)
        if img_a is None or img_b is None:
            return None
        from chartproof.core.imaging.regions import crop_region, signature_similarity

        return signature_similarity(crop_region(img_a, a.bbox), crop_region(img_b, b.bbox))

    # ---- 单条规则 ----
    def _low_quality_reason(self, f: FieldValue, rule: Rule, empty: bool = False) -> str | None:
        """字段不能作为可信证据的原因；可信返回 None。"""
        if f.source == "ai" and not f.confirmed:
            return "为 AI 识别且未经人工确认" + ("（识别为空）" if empty else "")
        if empty:
            return None
        if f.quality_ok is False:
            return "识别质量未通过"
        threshold = rule.quality.min_confidence if rule.quality.min_confidence is not None else self.default_min_confidence
        if threshold is not None and f.confidence is not None and f.confidence < threshold:
            return f"识别置信度低（{f.confidence:.2f}）"
        return None

    def _target_fields(self, rule: Rule) -> list[str]:
        """规则在本份文书中要用到的字段：条件引用的字段 + 台账里登记的所需字段。"""
        if rule.condition.type in ("document_presence", "cross_doc_equal"):
            return []
        codes = list(condition_fields(rule.condition)) + list(rule.required_fields)
        return list(dict.fromkeys(codes))

    def run_rule(self, rule: Rule, case: CaseContext, doc: DocumentContext | None) -> RuleResult:
        """单条规则的主结果（命中同时伴随无法判读的条目时另有复核结果，见 evaluate）。"""
        return self.evaluate(rule, case, doc)[0]

    def evaluate(self, rule: Rule, case: CaseContext, doc: DocumentContext | None) -> list[RuleResult]:
        """执行一条规则，返回 1～2 条结果：主结果在前；命中且同时有无法判读的条目时，另附一条待复核结果。"""
        base = RuleResult(
            rule_no=rule.rule_no,
            rule_version=rule.version,
            tier=rule.tier,
            output_kind=rule.output_kind,
            severity=rule.severity,
            problem_types=list(rule.problem_types),
            confirmation_status=rule.confirmation_status,
            status=ST_MISS,
            document_id=doc.id if doc else None,
            case_id=case.case_id,
        )

        def finish(status: str, reason: str = "", outs: list[Out] | None = None, reviews: list[Out] | None = None) -> list[RuleResult]:
            base.status = status
            base.reason = reason
            base.outs = list(outs or [])
            results = [base]
            if status == ST_HIT and reviews:
                follow = replace(base, status=ST_NEEDS_REVIEW, reason="部分条目无法判读", outs=list(reviews))
                results.append(follow)
            return results

        try:
            if rule.tier == "L3":
                return finish(ST_MANUAL_ONLY, "L3 仅人工检查")

            missing_profile = [k for k in rule.requires_profile if case.profile.get(k) is None]
            if missing_profile:
                labels = "、".join(PROFILE_LABELS.get(k, k) for k in missing_profile)
                return finish(ST_SKIPPED, f"病例概况未填写：{labels}")

            if rule.profile_when:
                applies = case.matches(rule.profile_when)
                if applies is None:
                    return finish(ST_SKIPPED, "病例概况未填写，无法判断是否适用")
                if not applies:
                    return finish(ST_SKIPPED, "不适用于当前病例概况")

            if doc is not None and rule.template_versions != ["*"] and doc.template_version:
                if doc.template_version not in rule.template_versions:
                    return finish(ST_SKIPPED, f"模板版本不适用（文书 {doc.template_version}）")

            targets = self._target_fields(rule)
            missing = [t for t in targets if doc is None or not doc.has_field(t)]
            if missing:
                labels = "、".join(self.field_labels.get(m, m) for m in missing)
                return finish(ST_SKIPPED, f"字段缺失（模板未建立或未提取）：{labels}")

            if doc is not None and rule.quality.on_low_confidence != "skip":
                low: list[tuple[FieldValue, str]] = []
                for code in targets:
                    for f in doc.field(code):
                        reason = self._low_quality_reason(f, rule, empty=f.empty)
                        if reason:
                            low.append((f, reason))
                if low:
                    ctx0 = EvalContext(rule, case, doc, self)
                    outs = [
                        ctx0.out(f"“{f.name or self.field_label(f.field_code)}”{reason}，请核对原图", [evidence_of(f)], row=f.row_index, reason_type="关键字段低置信")
                        for f, reason in low
                    ]
                    return finish(ST_NEEDS_REVIEW, "关键字段识别质量未达门槛", outs)

            ctx = EvalContext(rule, case, doc, self)
            handler = HANDLERS.get(rule.condition.type)
            if handler is None:
                return finish(ST_ERROR, f"不支持的条件类型: {rule.condition.type}")
            result = handler(ctx, rule.condition)

            if result.status == "error":
                return finish(ST_ERROR, result.reason)
            if result.status == SKIP:
                return finish(ST_SKIPPED, result.reason)
            if result.status == REVIEW:
                outs = result.reviews or [ctx.out("规则条件不完整，请人工核对", [], reason_type="规则待复核")]
                return finish(ST_NEEDS_REVIEW, result.reason or "条件不完整", outs)
            if result.status in (HIT, HINT):
                for exc in rule.exceptions:
                    # 例外用布尔表达式书写：表达式为真即例外成立；其他条件类型判“命中”视为例外成立
                    if exc.type == "expression":
                        r = c_expression(ctx, exc)
                    else:
                        exc_handler = HANDLERS.get(exc.type)
                        if exc_handler is None:
                            continue
                        try:
                            r = exc_handler(ctx, exc)
                        except Exception:  # noqa: BLE001  例外条件出错不应让规则崩溃
                            log.exception("例外条件求值出错 %s", rule.rule_no)
                            continue
                    if r.status in (HIT, HINT):
                        text = "；".join(o.message for o in r.outs[:2]) or "例外条件成立"
                        return finish(ST_SKIPPED, f"命中例外：{text}")
                if result.status == HINT or rule.tier == "L2":
                    return finish(ST_HINT, "L2 辅助提示，请人工确认", result.outs, result.reviews)
                return finish(ST_HIT, "", result.outs, result.reviews)
            return finish(ST_MISS, "")
        except Exception as exc:  # noqa: BLE001  规则缺陷只影响本条规则
            log.exception("规则执行异常 %s", rule.rule_no)
            return finish(ST_ERROR, f"{type(exc).__name__}: {exc}")

    # ---- 整个患者组 ----
    def run_case(self, rules: list[Rule], case: CaseContext, *, include_inactive: bool = False) -> list[RuleResult]:
        """执行规则。默认只跑“启用且非草稿”的规则；测试用例运行时传 include_inactive=True。"""
        results: list[RuleResult] = []
        for rule in rules:
            if not include_inactive and not rule.active:
                continue
            if rule.rule_family in ("cross", "expected_doc") or rule.condition.type in ("cross_doc_equal", "document_presence"):
                results.append(self.run_rule(rule, case, None))
                continue
            if rule.doc_types == ["*"] or not rule.doc_types:
                targets = list(case.documents)
            else:
                wanted = {t.upper() for t in rule.doc_types}
                targets = [d for d in case.documents if d.doc_type and d.doc_type.upper() in wanted]
            for doc in targets:
                results.extend(self.evaluate(rule, case, doc))
        return results


__all__ = [
    "BLOCK_TEMPLATE",
    "ST_ERROR",
    "ST_HINT",
    "ST_HIT",
    "ST_MANUAL_ONLY",
    "ST_MISS",
    "ST_NEEDS_REVIEW",
    "ST_SKIPPED",
    "RuleEngine",
    "RuleResult",
    "result_from_dict",
]
