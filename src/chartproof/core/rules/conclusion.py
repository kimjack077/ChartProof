"""审核结论（V7 4.4）。"""

from __future__ import annotations

NOT_CHECKABLE = "无法校对"
FAILED = "不合格"
NEEDS_REVIEW = "待人工复核"
NO_ISSUE = "未发现已配置规则问题"

CONCLUSIONS = (FAILED, NEEDS_REVIEW, NOT_CHECKABLE, NO_ISSUE)
_RANK = {FAILED: 3, NEEDS_REVIEW: 2, NOT_CHECKABLE: 1, NO_ISSUE: 0}

DISCLAIMER = "“未发现已配置规则问题”只表示本次已配置的规则未发现问题，不等同于绝对合格。"


def document_conclusion(
    *,
    has_text: bool,
    doc_type_known: bool,
    hits: int,
    pending_reviews: int,
    ran_any: bool,
    blocked_by_template: bool,
) -> str:
    """单份文书的结论。

    - 没有可用文字 → 无法校对；
    - 有 L1 可信命中 → 不合格（不论严重程度）；
    - 有未处理复核项 → 待人工复核；
    - 文书类型未知：有规则跑过 → 待人工复核，否则 → 无法校对；
    - 因缺模板跳过字段类规则，或没有任何规则执行 → 待人工复核；
    - 其余 → 未发现已配置规则问题。
    """
    if not has_text:
        return NOT_CHECKABLE
    if hits > 0:
        return FAILED
    if pending_reviews > 0:
        return NEEDS_REVIEW
    if not doc_type_known:
        return NEEDS_REVIEW if ran_any else NOT_CHECKABLE
    if blocked_by_template or not ran_any:
        return NEEDS_REVIEW
    return NO_ISSUE


def case_conclusion(conclusions: list[str]) -> str:
    """患者组结论取各文书中最严重的一种：不合格 > 待人工复核 > 无法校对 > 未发现。"""
    if not conclusions:
        return NOT_CHECKABLE
    return max(conclusions, key=lambda c: _RANK.get(c, 0))


def rank(conclusion: str) -> int:
    """结论的严重程度序号，越大越严重。"""
    return _RANK.get(conclusion, 0)


def stronger(a: str, b: str) -> str:
    """两种结论中较严重的一种。"""
    return a if rank(a) >= rank(b) else b


def case_conclusion_with_reviews(conclusions: list[str], case_level_pending_reviews: int) -> str:
    """患者组结论：组内各文书结论里最严重的一种；另有患者组级的未处理复核项（如应有文书待确认）时至少为“待人工复核”。"""
    base = case_conclusion(conclusions) if conclusions else NOT_CHECKABLE
    if case_level_pending_reviews and rank(base) < rank(NEEDS_REVIEW):
        return NEEDS_REVIEW
    return base
