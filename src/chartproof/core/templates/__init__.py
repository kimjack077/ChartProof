"""文书模板：模板与字段模型、按模板提取字段、版式匹配、表头身份识别、文书类型建议。"""

from chartproof.core.templates.extract import ExtractResult, Line, TemplateExtractor, TemplateMatch, adapt
from chartproof.core.templates.identity import (
    DocTypeSuggestion,
    IdentityGuess,
    identity_mismatch,
    recognize_identity,
    suggest_doc_type,
)
from chartproof.core.templates.model import DocTemplate, Extractor, MatchHints, TemplateField

__all__ = [
    "DocTemplate",
    "DocTypeSuggestion",
    "ExtractResult",
    "Extractor",
    "IdentityGuess",
    "Line",
    "MatchHints",
    "TemplateExtractor",
    "TemplateField",
    "TemplateMatch",
    "adapt",
    "identity_mismatch",
    "recognize_identity",
    "suggest_doc_type",
]
