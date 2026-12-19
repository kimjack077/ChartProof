"""规则引擎：模型、条件、求值、结论、测试用例。"""

from chartproof.core.rules.conclusion import (
    FAILED,
    NEEDS_REVIEW,
    NO_ISSUE,
    NOT_CHECKABLE,
    case_conclusion,
    case_conclusion_with_reviews,
    document_conclusion,
    rank,
    stronger,
)
from chartproof.core.rules.context import CaseContext, DictionarySet, DocumentContext, PageContext, TextBlock
from chartproof.core.rules.engine import (
    ST_ERROR,
    ST_HINT,
    ST_HIT,
    ST_MANUAL_ONLY,
    ST_MISS,
    ST_NEEDS_REVIEW,
    ST_SKIPPED,
    RuleEngine,
    RuleResult,
)
from chartproof.core.rules.model import Rule
from chartproof.core.rules.testcases import build_case, run_test_case
from chartproof.core.rules.values import FieldValue, normalize

__all__ = [
    "CONCLUSIONS",
    "CaseContext",
    "DictionarySet",
    "DocumentContext",
    "FAILED",
    "FieldValue",
    "NEEDS_REVIEW",
    "NO_ISSUE",
    "NOT_CHECKABLE",
    "PageContext",
    "Rule",
    "RuleEngine",
    "RuleResult",
    "ST_ERROR",
    "ST_HINT",
    "ST_HIT",
    "ST_MANUAL_ONLY",
    "ST_MISS",
    "ST_NEEDS_REVIEW",
    "ST_SKIPPED",
    "TextBlock",
    "build_case",
    "case_conclusion",
    "case_conclusion_with_reviews",
    "document_conclusion",
    "normalize",
    "rank",
    "run_test_case",
    "stronger",
]

CONCLUSIONS = (FAILED, NEEDS_REVIEW, NOT_CHECKABLE, NO_ISSUE)
