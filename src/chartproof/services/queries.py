"""供各服务与界面共用的统计查询（数量、结论、处理进度）。"""

from __future__ import annotations

from typing import Any

from chartproof.core.rules.conclusion import NEEDS_REVIEW, case_conclusion_with_reviews
from chartproof.db.repo import Repo

ISSUE_STATUSES = ("pending", "done", "ignored")
ISSUE_STATUS_LABELS = {"pending": "待处理", "done": "已处理", "ignored": "无需处理"}
REVIEW_STATUSES = ("pending", "verified", "corrected")
REVIEW_STATUS_LABELS = {"pending": "待复核", "verified": "已核实", "corrected": "已修正"}
REVIEW_SOURCE_LABELS = {"quality": "识别质量", "rule": "规则待复核", "l2": "L2 提示", "expected_doc": "应有文书待确认", "ai": "AI 提示", "identity": "归组待确认", "template": "模板不匹配"}
CHECK_STATUSES = ("unchecked", "ok", "issue_found", "na")
CHECK_STATUS_LABELS = {"unchecked": "未检查", "ok": "无问题", "issue_found": "发现问题", "na": "不适用"}
SEVERITY_ORDER = {"严重": 0, "警告": 1, "提示": 2}


def _counts(rows: list[dict[str, Any]], key: str, statuses: tuple[str, ...]) -> dict[str, int]:
    out = {s: 0 for s in statuses}
    for row in rows:
        if row[key] in out:
            out[row[key]] += 1
    return out


def case_stats(repo: Repo, case_id: int, *, include_void: bool = False) -> dict[str, Any]:
    """患者组的数量、结论与处理进度。"""
    docs = repo.list("document", "case_id = ? AND is_void = 0" if not include_void else "case_id = ?", (case_id,))
    doc_ids = [d["id"] for d in docs]
    issues = repo.list("issue", "case_id = ?", (case_id,))
    reviews = repo.list("review_item", "case_id = ?", (case_id,))
    manual = [r for d in doc_ids for r in repo.list("manual_check_record", "document_id = ?", (d,))]
    conclusions = [d["conclusion"] for d in docs if d.get("conclusion")]
    case_level_pending = sum(1 for r in reviews if r["status"] == "pending" and r.get("document_id") is None)
    return {
        "documents": len(docs),
        "conclusion": case_conclusion_with_reviews(conclusions, case_level_pending),
        "document_conclusions": conclusions,
        "issues": _counts(issues, "status", ISSUE_STATUSES),
        "reviews": _counts(reviews, "status", REVIEW_STATUSES),
        "manual": _counts(manual, "status", CHECK_STATUSES),
        "updated_at": max((d.get("updated_at") or "" for d in docs), default=""),
    }


def document_stats(repo: Repo, document_id: int) -> dict[str, Any]:
    issues = repo.list("issue", "document_id = ?", (document_id,))
    reviews = repo.list("review_item", "document_id = ?", (document_id,))
    manual = repo.list("manual_check_record", "document_id = ?", (document_id,))
    return {
        "issues": _counts(issues, "status", ISSUE_STATUSES),
        "reviews": _counts(reviews, "status", REVIEW_STATUSES),
        "manual": _counts(manual, "status", CHECK_STATUSES),
        "hits": sum(1 for i in issues if i.get("source") == "rule"),
        "pending_reviews": sum(1 for r in reviews if r["status"] == "pending"),
    }


__all__ = [
    "CHECK_STATUS_LABELS",
    "CHECK_STATUSES",
    "ISSUE_STATUS_LABELS",
    "ISSUE_STATUSES",
    "NEEDS_REVIEW",
    "REVIEW_SOURCE_LABELS",
    "REVIEW_STATUS_LABELS",
    "REVIEW_STATUSES",
    "SEVERITY_ORDER",
    "case_stats",
    "document_stats",
]
