"""操作日志与处理留痕（V7 FR-33、FR-40）。

- operation_log：谁、在哪台机器的哪个 Windows 账号下、何时、做了什么、结果如何；
- issue_action_log：问题项与文书的处理留痕（已处理、无需处理、备注、已在 HIS 修改等）。
两份记录界面都不提供删除功能。日志只记录必要的操作信息，不记录密钥和患者标识（患者只用代号）。
"""

from __future__ import annotations

from typing import Any

from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.util import now_iso

# 操作类型（入库值）
IMPORT = "import"
VOID = "void"
DELETE = "delete"
RESTORE = "restore"
PROOFREAD = "proofread"
CORRECT_TEXT = "correct_text"
CORRECT_FIELD = "correct_field"
RERUN_RULES = "rerun_rules"
PRINT = "print"
EXPORT = "export"
ISSUE_DONE = "issue_done"
ISSUE_IGNORED = "issue_ignored"
ISSUE_ADD = "issue_add"
HIS_MODIFIED = "his_modified"
HIS_MODIFIED_UNDO = "his_modified_undo"
MANUAL_CHECK = "manual_check"
REVIEW_RESOLVE = "review_resolve"
PROFILE_CHANGE = "profile_change"
EXPECTED_DOC_CONFIRM = "expected_doc_confirm"
TEMPLATE_CHANGE = "template_change"
RULE_CHANGE = "rule_change"
RULE_TEST = "rule_test"
DICTIONARY_CHANGE = "dictionary_change"
ROSTER_CHANGE = "roster_change"
OPERATOR_SWITCH = "operator_switch"
BACKUP = "backup"
RESTORE_DATA = "restore_data"
SETTINGS_CHANGE = "settings_change"
DATA_CLEAN = "data_clean"
LLM_TOGGLE = "llm_toggle"
AI_CALL = "ai_call"
CASE_MERGE_SPLIT = "case_merge_split"
DOC_REGROUP = "doc_regroup"

ACTION_LABELS = {
    IMPORT: "导入",
    VOID: "作废",
    DELETE: "物理删除",
    RESTORE: "从回收站恢复",
    PROOFREAD: "开始校对",
    CORRECT_TEXT: "识别文字校正",
    CORRECT_FIELD: "字段值校正",
    RERUN_RULES: "重跑规则",
    PRINT: "打印",
    EXPORT: "导出",
    ISSUE_DONE: "标记已处理",
    ISSUE_IGNORED: "标记无需处理",
    ISSUE_ADD: "人工新增问题",
    HIS_MODIFIED: "标记已在 HIS 修改",
    HIS_MODIFIED_UNDO: "撤销“已在 HIS 修改”",
    MANUAL_CHECK: "人工检查登记",
    REVIEW_RESOLVE: "复核项处理",
    PROFILE_CHANGE: "病例概况修改",
    EXPECTED_DOC_CONFIRM: "应有文书确认",
    TEMPLATE_CHANGE: "模板修改",
    RULE_CHANGE: "规则修改",
    RULE_TEST: "规则测试用例",
    DICTIONARY_CHANGE: "词典修改",
    ROSTER_CHANGE: "名册修改",
    OPERATOR_SWITCH: "操作人切换",
    BACKUP: "备份",
    RESTORE_DATA: "恢复数据",
    SETTINGS_CHANGE: "设置修改",
    DATA_CLEAN: "数据清理",
    LLM_TOGGLE: "大模型开关与配置修改",
    AI_CALL: "模型调用",
    CASE_MERGE_SPLIT: "患者组合并与拆分",
    DOC_REGROUP: "文书调整归组",
}

# 问题/文书处理留痕的动作
ISSUE_ACTIONS = {
    "done": "标记已处理",
    "ignored": "标记无需处理（误报）",
    "reopen": "重新打开为待处理",
    "remark": "填写备注",
    "add": "人工新增",
    "his_modified": "已在 HIS 修改",
    "his_modified_undo": "撤销“已在 HIS 修改”",
    "manual_check": "人工检查登记",
    "review_verified": "复核：已核实",
    "review_corrected": "复核：已修正",
    "review_reopen": "复核：重新打开",
}


class AuditLog:
    def __init__(self, repo: Repo):
        self.repo = repo

    # ------------------------------------------------------------------ 操作日志
    def record(
        self,
        action_type: str,
        *,
        operator: Operator | None = None,
        object_type: str | None = None,
        object_id: str | int | None = None,
        detail: dict[str, Any] | None = None,
        result: str = "ok",
    ) -> int:
        operator = operator or Operator(name="")
        payload = {**(detail or {}), **{f"op_{k}": v for k, v in operator.snapshot().items()}}
        return self.repo.insert(
            "operation_log",
            {
                "operator_id": operator.staff_id,
                "operator_name": operator.name or "（未选择操作人）",
                "windows_user": operator.windows_user,
                "operated_at": now_iso(),
                "action_type": action_type,
                "object_type": object_type,
                "object_id": None if object_id is None else str(object_id),
                "detail_json": payload,
                "result": result,
            },
        )

    def _where(
        self,
        *,
        action_type: str | None = None,
        operator_name: str | None = None,
        since: str | None = None,
        until: str | None = None,
        keyword: str | None = None,
        object_type: str | None = None,
        object_id: str | int | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("action_type", action_type),
            ("operator_name", operator_name),
            ("object_type", object_type),
        ):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        if since:
            clauses.append("operated_at >= ?")
            params.append(since)
        if until:
            clauses.append("operated_at <= ?")
            params.append(until)
        if object_id is not None:
            clauses.append("object_id = ?")
            params.append(str(object_id))
        if keyword:
            clauses.append("(detail_json LIKE ? OR object_id LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
        return " AND ".join(clauses) or "1=1", params

    def list(self, limit: int = 500, offset: int = 0, **filters: Any) -> list[dict[str, Any]]:
        """按时间倒序查询。筛选键：action_type、operator_name、since、until、keyword、object_type、object_id。"""
        where, params = self._where(**filters)
        return self.repo.list("operation_log", where, params, order="id DESC", limit=limit, offset=offset)

    def count(self, **filters: Any) -> int:
        where, params = self._where(**filters)
        return self.repo.count("operation_log", where, params)

    def for_object(self, object_type: str, object_id: int | str) -> list[dict[str, Any]]:
        return self.repo.list("operation_log", "object_type = ? AND object_id = ?", (object_type, str(object_id)), order="id")

    # ------------------------------------------------------------------ 处理留痕
    def trace(
        self,
        action: str,
        *,
        issue_id: int | None = None,
        document_id: int | None = None,
        remark: str | None = None,
        operator: Operator | None = None,
    ) -> int:
        operator = operator or Operator(name="")
        return self.repo.insert(
            "issue_action_log",
            {
                "issue_id": issue_id,
                "document_id": document_id,
                "action": action,
                "remark": remark,
                "operator_name": operator.name or "（未选择操作人）",
                "windows_user": operator.windows_user,
                "operated_at": now_iso(),
            },
        )

    def traces(self, document_id: int | None = None, issue_id: int | None = None) -> list[dict[str, Any]]:
        if issue_id is not None:
            return self.repo.list("issue_action_log", "issue_id = ?", (issue_id,), order="id")
        return self.repo.list("issue_action_log", "document_id = ?", (document_id,), order="id")

    @staticmethod
    def describe(entry: dict[str, Any]) -> str:
        """留痕条目的中文动作名（问题处理留痕或操作日志）。"""
        labels = ISSUE_ACTIONS if "action" in entry else ACTION_LABELS
        action = entry.get("action") or entry.get("action_type") or ""
        return labels.get(action, action)


__all__ = ["ACTION_LABELS", "ISSUE_ACTIONS", "AuditLog"]
