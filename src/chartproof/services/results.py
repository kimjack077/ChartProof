"""校对结果处理（V7 4.4～4.7）：问题项、复核项、人工检查清单、应有文书确认。

- 问题项：L1 规则自动判定出的问题，人工也可以新增；人工标记（已处理/无需处理/备注）只留痕迹，不改变自动结论；
- 复核项：无法自动判定或“提示”类输出，人工核实（已核实/已修正）后关闭；
- 人工检查清单：现场勾选表 + L3 规则 + 台账里无规则覆盖的问题类型，逐项登记“无问题/有问题/不适用”；
- 应有文书：按病例概况给出建议，人工确认“在场/确认缺/不适用”；确认缺 → 自动出一条问题项；
- 重跑校对：pending 的自动结果删除；已处理项的标记按 loc_key 保留（V7 6.x：loc_key 保留人工处理标记）。
"""

from __future__ import annotations

from typing import Any

from chartproof.operator import Operator
from chartproof.services.audit import (
    EXPECTED_DOC_CONFIRM,
    ISSUE_ADD,
    ISSUE_DONE,
    ISSUE_IGNORED,
    MANUAL_CHECK,
    REVIEW_RESOLVE,
    AuditLog,
)
from chartproof.util import now_iso

PENDING = "pending"
DONE = "done"
IGNORED = "ignored"
ISSUE_STATUS_LABELS = {PENDING: "待处理", DONE: "已处理", IGNORED: "无需处理（误报）"}

REVIEW_CLOSED = "closed"

CHECK_OK = "ok"
CHECK_ISSUE = "issue_found"
CHECK_NA = "na"
CHECK_LABELS = {CHECK_OK: "无问题", CHECK_ISSUE: "发现问题", CHECK_NA: "不适用"}

EXPECTED_PRESENT = "present"
EXPECTED_MISSING = "confirmed_missing"
EXPECTED_NA = "not_applicable"
EXPECTED_SUGGESTED = "suggested"
EXPECTED_LABELS = {EXPECTED_SUGGESTED: "待确认", EXPECTED_PRESENT: "在场", EXPECTED_MISSING: "确认缺（未建立）", EXPECTED_NA: "不适用"}


def reset_document_results(repo: Any, document_id: int) -> dict[str, dict[str, Any]]:
    """清掉一份文书的自动校对结果（重跑前调用）。

    返回已处理问题项的 loc_key → 处理标记，供重跑后回填（V7：loc_key 保留人工处理标记）。
    处理留痕（issue_action_log）保留，不随结果删除。
    """
    markers: dict[str, dict[str, Any]] = {}
    for row in repo.list("issue", "document_id = ? AND status != 'pending' AND loc_key IS NOT NULL", (document_id,)):
        if row["loc_key"]:
            markers[row["loc_key"]] = {"status": row["status"], "handled_by": row.get("handled_by"), "handled_at": row.get("handled_at"), "remark": row.get("remark")}
    with repo.db.write() as conn:
        conn.execute("DELETE FROM rule_run WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM review_item WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM manual_check_record WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM field_value WHERE document_id = ?", (document_id,))
        conn.execute("UPDATE issue SET page_id = NULL WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM issue WHERE document_id = ?", (document_id,))
    return markers


def reset_case_results(repo: Any, case_id: int) -> dict[str, dict[str, Any]]:
    """清掉整个患者组的自动校对结果（整组重跑前调用）。"""
    markers: dict[str, dict[str, Any]] = {}
    for row in repo.list("issue", "case_id = ? AND status != 'pending' AND loc_key IS NOT NULL", (case_id,)):
        if row["loc_key"]:
            markers[row["loc_key"]] = {"status": row["status"], "handled_by": row.get("handled_by"), "handled_at": row.get("handled_at"), "remark": row.get("remark")}
    document_ids = [row["id"] for row in repo.list("document", "case_id = ?", (case_id,))]
    with repo.db.write() as conn:
        if document_ids:
            marks = ",".join("?" for _ in document_ids)
            for table in ("rule_run", "manual_check_record", "field_value"):
                conn.execute(f"DELETE FROM {table} WHERE document_id IN ({marks})", document_ids)
        conn.execute("DELETE FROM review_item WHERE case_id = ?", (case_id,))
        conn.execute("UPDATE issue SET page_id = NULL WHERE case_id = ?", (case_id,))
        conn.execute("DELETE FROM issue WHERE case_id = ?", (case_id,))
    return markers


class IssueService:
    """问题项清单与人工处理。"""

    def __init__(self, repo: Any):
        self.repo = repo
        self.audit = AuditLog(repo)

    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        row["status_label"] = ISSUE_STATUS_LABELS.get(row["status"], row["status"])
        if row.get("problem_type"):
            pt = self.repo.get("problem_type", row["problem_type"])
            row["problem_type_name"] = pt["name"] if pt else None
        doc = self.repo.get("document", row["document_id"]) if row.get("document_id") else None
        row["document_title"] = doc["title"] if doc else None
        return row

    def list(
        self,
        *,
        case_id: int | None = None,
        document_id: int | None = None,
        status: str | None = None,
        source: str | None = None,
        problem_type: int | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if case_id is not None:
            clauses.append("case_id = ?")
            params.append(case_id)
        if document_id is not None:
            clauses.append("document_id = ?")
            params.append(document_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if source:
            clauses.append("source = ?")
            params.append(source)
        if problem_type is not None:
            clauses.append("problem_type = ?")
            params.append(problem_type)
        rows = self.repo.list("issue", " AND ".join(clauses) or "1=1", params, order="id DESC", limit=limit)
        return [self._decorate(row) for row in rows]

    def get(self, issue_id: int) -> dict[str, Any] | None:
        row = self.repo.get("issue", issue_id)
        return self._decorate(row) if row else None

    def mark(self, issue_id: int, action: str, *, operator: Operator | None = None, remark: str | None = None) -> dict[str, Any]:
        """人工处理问题项：done=已处理、ignored=无需处理（误报）、reopen=重新打开。不改变自动结论。"""
        actions = {"done": (DONE, ISSUE_DONE, "done"), "ignored": (IGNORED, ISSUE_IGNORED, "ignored"), "reopen": (PENDING, ISSUE_DONE, "reopen")}
        if action not in actions:
            raise ValueError(f"不支持的处理动作：{action}")
        status, audit_action, trace_action = actions[action]
        issue = self.repo.get("issue", issue_id)
        if issue is None:
            raise KeyError("问题项不存在")
        data: dict[str, Any] = {"status": status, "remark": remark if remark is not None else issue.get("remark")}
        if action == "reopen":
            data["handled_by"] = None
            data["handled_at"] = None
        else:
            data["handled_by"] = operator.name if operator and operator.is_set else None
            data["handled_at"] = now_iso()
        self.repo.update("issue", issue_id, data)
        self.audit.trace(trace_action, issue_id=issue_id, document_id=issue.get("document_id"), remark=remark, operator=operator)
        self.audit.record(audit_action, operator=operator, object_type="issue", object_id=issue_id, detail={"action": action, "description": issue["description"][:120]})
        return self.get(issue_id)  # type: ignore[return-value]

    def remark(self, issue_id: int, remark: str, *, operator: Operator | None = None) -> dict[str, Any]:
        issue = self.repo.get("issue", issue_id)
        if issue is None:
            raise KeyError("问题项不存在")
        self.repo.update("issue", issue_id, {"remark": remark})
        self.audit.trace("remark", issue_id=issue_id, document_id=issue.get("document_id"), remark=remark, operator=operator)
        return self.get(issue_id)  # type: ignore[return-value]

    def add_manual(
        self,
        case_id: int,
        description: str,
        *,
        document_id: int | None = None,
        page_id: int | None = None,
        severity: str = "警告",
        suggestion: str = "",
        remark: str | None = None,
        operator: Operator | None = None,
    ) -> int:
        """人工新增问题项（自动规则没覆盖、人工读出来的问题）。"""
        issue_id = self.repo.insert(
            "issue",
            {
                "case_id": case_id,
                "document_id": document_id,
                "page_id": page_id,
                "severity": severity or "警告",
                "source": "manual",
                "description": description.strip(),
                "suggestion": suggestion or None,
                "status": PENDING,
                "created_at": now_iso(),
            },
        )
        self.audit.trace("add", issue_id=issue_id, document_id=document_id, remark=remark, operator=operator)
        self.audit.record(ISSUE_ADD, operator=operator, object_type="issue", object_id=issue_id, detail={"description": description[:120], "document_id": document_id})
        return issue_id


class ReviewService:
    """复核项（无法自动判定 / L2 提示）的人工核实。"""

    def __init__(self, repo: Any):
        self.repo = repo
        self.audit = AuditLog(repo)

    def list(self, *, case_id: int | None = None, document_id: int | None = None, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        clauses, params = [], []
        if case_id is not None:
            clauses.append("case_id = ?")
            params.append(case_id)
        if document_id is not None:
            clauses.append("document_id = ?")
            params.append(document_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        rows = self.repo.list("review_item", " AND ".join(clauses) or "1=1", params, order="id DESC", limit=limit)
        for row in rows:
            row["status_label"] = "待复核" if row["status"] == PENDING else "已关闭"
            doc = self.repo.get("document", row["document_id"]) if row.get("document_id") else None
            row["document_title"] = doc["title"] if doc else None
        return rows

    def resolve(self, review_id: int, outcome: str, *, operator: Operator | None = None, note: str | None = None) -> dict[str, Any]:
        """人工核实复核项：verified=已核实（无需处理）、corrected=已修正、reopen=重新打开。"""
        if outcome not in ("verified", "corrected", "reopen"):
            raise ValueError(f"不支持的复核结论：{outcome}")
        item = self.repo.get("review_item", review_id)
        if item is None:
            raise KeyError("复核项不存在")
        status = PENDING if outcome == "reopen" else REVIEW_CLOSED
        self.repo.update(
            "review_item",
            review_id,
            {"status": status, "resolved_by": operator.name if operator and operator.is_set else None, "resolved_at": now_iso() if status == REVIEW_CLOSED else None, "note": note if note is not None else item.get("note")},
        )
        self.audit.trace(f"review_{outcome}", issue_id=None, document_id=item.get("document_id"), remark=note, operator=operator)
        self.audit.record(REVIEW_RESOLVE, operator=operator, object_type="review_item", object_id=review_id, detail={"outcome": outcome, "description": item["description"][:120]})
        row = self.repo.get("review_item", review_id)
        row["status_label"] = "待复核" if row["status"] == PENDING else "已关闭"
        return row


class ManualCheckService:
    """人工检查清单（V7 4.6）：勾选表 + L3 规则 + 无规则覆盖的问题类型，逐项登记。"""

    def __init__(self, repo: Any, ledger: Any | None = None):
        self.repo = repo
        self.ledger = ledger  # RuleService，用于取台账覆盖情况
        self.audit = AuditLog(repo)

    def items_for_document(self, document: dict[str, Any]) -> list[dict[str, str]]:
        """一份文书应人工检查的条目（不含已登记的）。rule_no 为清单条目的稳定键。"""
        code = document.get("doc_type_code")
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        if code:
            for row in self.repo.list("check_item", "doc_type_code = ? AND enabled = 1", (code,), order="seq"):
                rule_no = f"CK-{code}-{int(row['seq']):02d}"
                if rule_no not in seen:
                    seen.add(rule_no)
                    items.append({"rule_no": rule_no, "text": row["text"], "how_to": row.get("how_to") or "", "kind": "勾选表"})
            for row in self.repo.list("quality_standard", "doc_type_code = ? AND disposition = 'manual' AND enabled = 1", (code,), order="seq"):
                key = row.get("preset_key") or f"QS-{int(row['seq']):02d}"
                if key not in seen:
                    seen.add(key)
                    items.append(
                        {
                            "rule_no": key,
                            "text": row["text"],
                            "how_to": row.get("note") or "按质量评价标准人工核对（待科室确认）",
                            "kind": "质量评价标准",
                        }
                    )
            if self.ledger is not None:
                try:
                    data = self.ledger.ledger()
                except Exception:
                    data = None
                if data is not None:
                    for t in data.types:
                        if t.doc_type_code not in (code, "ALL") or t.rules:
                            continue  # 有规则的类型由自动判定负责，无规则且不在勾选表的才补人工检查
                        rule_no = f"PT-{t.no:02d}"
                        if rule_no not in seen:
                            seen.add(rule_no)
                            items.append({"rule_no": rule_no, "text": f"{t.name}（该问题类型暂无自动规则，通读全文人工核对）", "how_to": "；".join(t.manual_items[:3]) or "", "kind": "台账补项"})
                    for rule in data.rules:
                        if rule.tier == "L3" and rule.active and code in [c.upper() for c in rule.doc_types]:
                            if rule.rule_no not in seen:
                                seen.add(rule.rule_no)
                                items.append({"rule_no": rule.rule_no, "text": rule.name, "how_to": (getattr(rule, "message", "") or getattr(rule, "suggestion", "") or ""), "kind": "L3 规则"})
        return items

    def list_for_document(self, document_id: int) -> list[dict[str, Any]]:
        rows = self.repo.list("manual_check_record", "document_id = ?", (document_id,))
        for row in rows:
            row["status_label"] = CHECK_LABELS.get(row["status"], row["status"])
        return rows

    def checklist(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        """清单视图：应查条目 + 已登记状态合并。"""
        recorded = {r["rule_no"]: r for r in self.list_for_document(document["id"])}
        out: list[dict[str, Any]] = []
        for item in self.items_for_document(document):
            rec = recorded.pop(item["rule_no"], None)
            out.append({**item, "status": rec["status"] if rec else "unchecked", "status_label": rec["status_label"] if rec else "未检查", "note": rec.get("note") if rec else None, "operator": rec.get("operator") if rec else None, "checked_at": rec.get("checked_at") if rec else None, "record_id": rec["id"] if rec else None})
        for rec in recorded.values():  # 条目已不在清单里（勾选表/规则被删）的历史登记保留显示
            out.append({"rule_no": rec["rule_no"], "text": rec.get("note") or rec["rule_no"], "how_to": "", "kind": "历史条目", "status": rec["status"], "status_label": rec["status_label"], "note": rec.get("note"), "operator": rec.get("operator"), "checked_at": rec.get("checked_at"), "record_id": rec["id"]})
        return out

    def record(self, document_id: int, rule_no: str, status: str, *, operator: Operator | None = None, note: str | None = None, issue_id: int | None = None) -> None:
        """登记一条人工检查结果：ok=无问题、issue=发现问题（挂问题项 id）、na=不适用。"""
        if status not in (CHECK_OK, CHECK_ISSUE, CHECK_NA):
            raise ValueError(f"不支持的检查结果：{status}")
        if status == CHECK_ISSUE and not issue_id:
            raise ValueError("登记“发现问题”时须挂对应的问题项")
        row = self.repo.find("manual_check_record", "document_id = ? AND rule_no = ?", (document_id, rule_no))
        data = {"status": status, "issue_id": issue_id, "operator": operator.name if operator and operator.is_set else None, "checked_at": now_iso(), "note": note}
        if row:
            self.repo.update("manual_check_record", row["id"], data)
        else:
            self.repo.insert("manual_check_record", {"document_id": document_id, "rule_no": rule_no, **data})
        self.audit.trace("manual_check", document_id=document_id, remark=note or f"{rule_no} → {CHECK_LABELS.get(status, status)}", operator=operator)
        self.audit.record(MANUAL_CHECK, operator=operator, object_type="document", object_id=document_id, detail={"rule_no": rule_no, "status": status, "note": note})


class ExpectedDocService:
    """应有文书确认（V7 4.6、6.9）：按病例概况建议，人工确认在场/确认缺/不适用。

    初始清单取自 V7 6.9（待科室确认）：
    - 所有病例：体温单、医嘱单、新生儿单；
    - 顺产：另有分娩单、产程单、核查单、体征单；剖宫产：另有待产单；顺转剖：顺产组合＋待产单（待科室确认）；
    - 按情形：催产单（profile.oxytocin）、血糖单（profile.blood_glucose）、病重单（critical）；
    - 护理单适用条件待科室确认，不自动列入。
    """

    BASE_EXPECTED = ["TW", "YZ", "XSE"]
    NATURAL_DELIVERY = ["FM", "CC", "HC", "TZ"]
    CESAREAN = ["DC"]
    OTHER_CONDITIONS = (("oxytocin", "CY", "催产"), ("blood_glucose", "XT", "血糖监测"))

    def __init__(self, repo: Any):
        self.repo = repo
        self.audit = AuditLog(repo)

    def type_name(self, code: str) -> str:
        row = self.repo.find("doc_type", "code = ?", (code.upper(),))
        return row["name"] if row else code

    def suggest(self, profile: dict[str, Any]) -> list[dict[str, str]]:
        """按病例概况给出应有文书的建议（V7 6.9 初拟口径，待科室确认）。"""
        codes = list(self.BASE_EXPECTED)
        reasons = {c: "所有病例" for c in codes}
        mode = str(profile.get("delivery_mode") or "")
        extra: list[str] = []
        if mode == "顺产":
            extra = list(self.NATURAL_DELIVERY)
            reason = "顺产"
        elif mode == "剖宫产":
            extra = list(self.CESAREAN)
            reason = "剖宫产"
        elif mode == "顺转剖":
            extra = [*self.CESAREAN, *self.NATURAL_DELIVERY]
            reason = "顺转剖（待科室确认）"
        else:
            reason = ""
        for c in extra:
            if c not in codes:
                codes.append(c)
                reasons[c] = reason
        for key, code, label in self.OTHER_CONDITIONS:
            if profile.get(key) and code not in codes:
                codes.append(code)
                reasons[code] = f"按情形：{label}"
        if profile.get("critical") and "BZ" not in codes:
            codes.append("BZ")
            reasons["BZ"] = "按情形：下病重或转 ICU"
        return [{"doc_type": c, "name": self.type_name(c), "reason": reasons[c]} for c in codes]

    def rows(self, case_id: int) -> list[dict[str, Any]]:
        rows = self.repo.list("expected_document", "case_id = ?", (case_id,))
        out = []
        for row in rows:
            row["status_label"] = EXPECTED_LABELS.get(row["status"], row["status"])
            dt = self.repo.get("doc_type", row["doc_type_id"])
            row["doc_type_code"] = dt["code"] if dt else ""
            row["doc_type_name"] = dt["name"] if dt else ""
            out.append(row)
        return out

    def _missing_issue(self, case_id: int, doc_type_id: int) -> dict[str, Any] | None:
        rows = self.repo.list("issue", "case_id = ? AND source = 'expected'", (case_id,))
        for row in rows:
            pt = row.get("confidence_meta_json") or {}
            if isinstance(pt, dict) and pt.get("doc_type_id") == doc_type_id:
                return row
        return None

    def confirm(self, case_id: int, doc_type_id: int, status: str, *, operator: Operator | None = None, note: str | None = None) -> None:
        """登记应有文书确认结果。确认缺 → 自动出一条问题项；改回在场/不适用 → 关闭对应问题项。"""
        if status not in (EXPECTED_PRESENT, EXPECTED_MISSING, EXPECTED_NA):
            raise ValueError(f"不支持的确认状态：{status}")
        dt = self.repo.get("doc_type", doc_type_id)
        if dt is None:
            raise KeyError("文书类型不存在")
        row = self.repo.find("expected_document", "case_id = ? AND doc_type_id = ?", (case_id, doc_type_id))
        data = {"status": status, "confirmed_by": operator.name if operator and operator.is_set else None, "confirmed_at": now_iso(), "note": note, "updated_at": now_iso()}
        if row:
            self.repo.update("expected_document", row["id"], data)
        else:
            self.repo.insert("expected_document", {"case_id": case_id, "doc_type_id": doc_type_id, **data})
        existing = self._missing_issue(case_id, doc_type_id)
        if status == EXPECTED_MISSING:
            if existing is None or existing["status"] != PENDING:
                issue_id = self.repo.insert(
                    "issue",
                    {
                        "case_id": case_id,
                        "severity": "严重",
                        "source": "expected",
                        "problem_type": 70,
                        "rule_no": "R-HC-01",
                        "confirmation_status": "待科室确认",
                        "description": f"应有文书缺失：{dt['name']}" + (f"（{note}）" if note else ""),
                        "suggestion": "确认是否漏打印/漏导出；补导出后重新校对，或确认该患者确无此类文书",
                        "status": PENDING,
                        "confidence_meta_json": {"doc_type_id": doc_type_id},
                        "created_at": now_iso(),
                    },
                )
                self.audit.trace("add", issue_id=issue_id, remark="应有文书确认缺", operator=operator)
        elif existing is not None and existing["status"] == PENDING:
            self.repo.update("issue", existing["id"], {"status": DONE, "handled_by": operator.name if operator and operator.is_set else None, "handled_at": now_iso(), "remark": f"应有文书确认为“{EXPECTED_LABELS[status]}”"})
            self.audit.trace("done", issue_id=existing["id"], remark="应有文书不再缺", operator=operator)
        self.audit.record(EXPECTED_DOC_CONFIRM, operator=operator, object_type="case", object_id=case_id, detail={"doc_type": dt["code"], "status": status, "note": note})


__all__ = [
    "CHECK_ISSUE",
    "CHECK_LABELS",
    "CHECK_NA",
    "CHECK_OK",
    "EXPECTED_LABELS",
    "EXPECTED_MISSING",
    "EXPECTED_NA",
    "EXPECTED_PRESENT",
    "IGNORED",
    "ISSUE_STATUS_LABELS",
    "PENDING",
    "ExpectedDocService",
    "IssueService",
    "ManualCheckService",
    "ReviewService",
    "reset_case_results",
    "reset_document_results",
]
