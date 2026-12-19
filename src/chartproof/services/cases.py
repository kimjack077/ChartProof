"""患者组、身份与病例概况（V7 FR-02、FR-44、FR-43）。

- 患者代号自动生成（可修改）；患者信息可手工填写，也可由文书表头识别后确认；
- 患者组内预留多个身份（母婴归组方式待科室确认）；
- 病例概况记录来源（人工填写/系统建议）、确认人和时间；
- 删除默认为作废（回收站可恢复），物理清理单独确认并记日志；支持合并、拆分、调整文书归组。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from chartproof.core.rules.context import PROFILE_LABELS
from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.audit import CASE_MERGE_SPLIT, DATA_CLEAN, DOC_REGROUP, PROFILE_CHANGE, RESTORE, VOID, AuditLog
from chartproof.services.queries import case_stats
from chartproof.util import now_iso, remove_tree

CASE_FIELDS = ("case_code", "patient_name", "inpatient_no", "department", "bed_no", "admission_date", "note")
PROFILE_BOOLS = ("analgesia", "critical", "surgery", "newborn_transfer", "discharged")
IDENTITY_ROLES = ("母亲", "新生儿", "其他")


class CaseService:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.audit = AuditLog(repo)

    # ------------------------------------------------------------------ 患者组
    def next_case_code(self, today: date | None = None) -> str:
        """患者代号：P + 当天日期 + 当天序号，如 P20260105-0003。"""
        prefix = f"P{(today or date.today()).strftime('%Y%m%d')}-"
        used = {r["case_code"] for r in self.repo.list("case_group", "case_code LIKE ?", (f"{prefix}%",))}
        n = len(used) + 1
        while f"{prefix}{n:04d}" in used:
            n += 1
        return f"{prefix}{n:04d}"

    def create(self, data: dict[str, Any] | None = None, *, operator: Operator | None = None, profile: dict[str, Any] | None = None) -> int:
        data = data or {}
        code = str(data.get("case_code") or "").strip() or self.next_case_code()
        if self.repo.find("case_group", "case_code = ?", (code,)):
            raise ValueError(f"患者代号“{code}”已存在")
        now = now_iso()
        case_id = self.repo.insert(
            "case_group",
            {
                "case_code": code,
                "patient_name": data.get("patient_name") or None,
                "inpatient_no": data.get("inpatient_no") or None,
                "department": data.get("department") or None,
                "bed_no": data.get("bed_no") or None,
                "admission_date": data.get("admission_date") or None,
                "note": data.get("note"),
                "created_by": operator.name if operator and operator.is_set else None,
                "created_by_id": operator.staff_id if operator else None,
                "created_at": now,
                "updated_at": now,
            },
        )
        self.repo.insert("case_profile", {"case_id": case_id, "updated_at": now, "source": "manual"})
        if profile:
            self.set_profile(case_id, profile, operator=operator, source=data.get("profile_source") or "manual")
        return case_id

    def get(self, case_id: int) -> dict[str, Any] | None:
        row = self.repo.get("case_group", case_id)
        if not row:
            return None
        row["profile"] = self.profile(case_id)
        row["identities"] = self.identities(case_id)
        row["stats"] = case_stats(self.repo, case_id)
        return row

    def find_by_code(self, case_code: str) -> dict[str, Any] | None:
        return self.repo.find("case_group", "case_code = ?", (case_code,))

    def update(self, case_id: int, data: dict[str, Any], *, operator: Operator | None = None) -> None:
        changes = {k: (str(data[k]).strip() or None) for k in CASE_FIELDS if k in data}
        if "case_code" in changes:
            taken = self.repo.find("case_group", "case_code = ? AND id != ?", (changes["case_code"], case_id))
            if taken or not changes["case_code"]:
                raise ValueError("患者代号为空或已被使用")
        if changes:
            self.repo.update("case_group", case_id, {**changes, "updated_at": now_iso()})
            self.audit.record(DOC_REGROUP, operator=operator, object_type="case", object_id=case_id, detail={"action": "修改患者信息", "fields": sorted(changes)})

    def list(
        self,
        *,
        include_void: bool = False,
        keyword: str = "",
        conclusion: str | None = None,
        delivery_mode: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        order: str = "updated_at DESC",
    ) -> list[dict[str, Any]]:
        """患者组列表（带结论、问题数、复核数、处理进度），供筛选排序。"""
        clauses, params = [], []
        if not include_void:
            clauses.append("is_void = 0")
        if keyword:
            clauses.append("(case_code LIKE ? OR patient_name LIKE ? OR inpatient_no LIKE ? OR bed_no LIKE ?)")
            params.extend([f"%{keyword}%"] * 4)
        if date_from:
            clauses.append("substr(created_at, 1, 10) >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("substr(created_at, 1, 10) <= ?")
            params.append(date_to)
        where = " AND ".join(clauses) or "1=1"
        allowed = {"updated_at", "created_at", "case_code", "patient_name", "bed_no"}
        order_sql = ", ".join(p if p.replace(" DESC", "").strip() in allowed else "updated_at" for p in order.split(","))
        rows = self.repo.list("case_group", where, params, order=order_sql)
        for row in rows:
            row["stats"] = case_stats(self.repo, row["id"])
            row["profile"] = self.profile(row["id"])
        if conclusion:
            rows = [r for r in rows if r["stats"]["conclusion"] == conclusion]
        if delivery_mode:
            rows = [r for r in rows if r["profile"].get("delivery_mode") == delivery_mode]
        return rows

    def set_void(self, case_id: int, void: bool, *, operator: Operator | None = None) -> None:
        """作废（进回收站）或从回收站恢复。作废后不物理删除原始文件和记录。"""
        self.repo.update("case_group", case_id, {"is_void": int(void), "updated_at": now_iso()})
        code = (self.repo.get("case_group", case_id) or {}).get("case_code")
        self.audit.record(VOID if void else RESTORE, operator=operator, object_type="case", object_id=case_id, detail={"action": "作废" if void else "恢复", "case_code": code})

    def purge(self, case_id: int, *, paths: Any = None, operator: Operator | None = None) -> int:
        """物理删除患者组及其全部文书、工作副本和原始文件。调用方必须已做二次确认；操作记入日志。返回删除的文书数。"""
        row = self.repo.get("case_group", case_id)
        if row is None:
            return 0
        doc_ids = [d["id"] for d in self.repo.list("document", "case_id = ?", (case_id,))]
        with self.repo.db.write() as conn:
            for doc_id in doc_ids:
                conn.execute("DELETE FROM ocr_block WHERE page_id IN (SELECT id FROM document_page WHERE document_id = ?)", (doc_id,))
                for table in ("document_page", "field_value", "issue_action_log", "manual_check_record", "document_source_history"):
                    conn.execute(f"DELETE FROM {table} WHERE document_id = ?", (doc_id,))
            for table in ("issue", "review_item", "rule_run", "ai_call"):
                conn.execute(f"DELETE FROM {table} WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM expected_document WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM task WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM document WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM case_identity WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM case_profile WHERE case_id = ?", (case_id,))
            conn.execute("DELETE FROM case_group WHERE id = ?", (case_id,))
        if paths is not None:
            for path in [paths.originals_dir / str(case_id), *(paths.working_document_dir(d) for d in doc_ids)]:
                remove_tree(path)
        self.audit.record(DATA_CLEAN, operator=operator, object_type="case", object_id=case_id, detail={"action": "物理删除患者组", "case_code": row["case_code"], "documents": len(doc_ids)})
        return len(doc_ids)

    # ------------------------------------------------------------------ 病例概况
    def profile(self, case_id: int) -> dict[str, Any]:
        row = self.repo.find("case_profile", "case_id = ?", (case_id,))
        if not row:
            return {}
        out: dict[str, Any] = {k: row.get(k) for k in ("delivery_mode", "fetus_count")}
        out.update({k: bool(row[k]) for k in PROFILE_BOOLS if row.get(k) is not None})
        out.update(row.get("extra_json") or {})  # 科室增补的概况项
        return {k: v for k, v in out.items() if v is not None}

    def set_profile(self, case_id: int, values: dict[str, Any], *, operator: Operator | None = None, source: str = "manual") -> dict[str, Any]:
        """填写或修改病例概况。未传的项保持不变；传 None 表示清空该项。清单之外的项目作为增补项保存。"""
        if source not in ("manual", "suggested"):
            raise ValueError("概况来源只能是人工填写或系统建议")
        before = self.profile(case_id)
        columns: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        for key, value in values.items():
            if key in PROFILE_BOOLS:
                columns[key] = None if value is None else int(bool(value))
            elif key in ("delivery_mode", "fetus_count"):
                columns[key] = value or None
            elif isinstance(value, (bool, int, float, str)):
                extra[key] = value
        if extra:
            merged = dict((self.repo.find("case_profile", "case_id = ?", (case_id,)) or {}).get("extra_json") or {})
            merged.update(extra)
            columns["extra_json"] = {k: v for k, v in merged.items() if v not in (None, "")}
        if not columns:
            return before
        columns.update(source=source, updated_at=now_iso())
        if source == "manual" and operator is not None and operator.is_set:
            columns.update(confirmed_by=operator.name, confirmed_at=columns["updated_at"])
        self.repo.update("case_profile", case_id, columns)
        after = self.profile(case_id)
        changed = [PROFILE_LABELS.get(k, k) for k in set(before) | set(after) if before.get(k) != after.get(k)]
        self.audit.record(PROFILE_CHANGE, operator=operator, object_type="case", object_id=case_id, detail={"changed": sorted(changed), "source": source})
        return after

    def suggest_profile(self, case_id: int) -> dict[str, Any]:
        """根据已导入的文书给出概况建议（由用户确认或修改）。没有把握的项不给。"""
        docs = self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,))
        types = {self.doc_type_code(d) for d in docs}
        text = "".join(self.document_text(d["id"]) for d in docs)
        suggestion: dict[str, Any] = {}
        if "BZ" in types:
            suggestion["critical"] = True
        if "FM" in types:
            suggestion["delivery_mode"] = "顺产"
        elif "DC" in types:
            suggestion["delivery_mode"] = "剖宫产"
        if "剖宫产" in text or ("DC" in types and "FM" not in types):
            suggestion["surgery"] = True
        if "无痛" in text or "镇痛分娩" in text:
            suggestion["analgesia"] = True
        if "转儿科" in text or "转新生儿科" in text:
            suggestion["newborn_transfer"] = True
        return suggestion

    def doc_type_code(self, document: dict[str, Any]) -> str | None:
        if not document.get("doc_type_id"):
            return None
        row = self.repo.get("doc_type", document["doc_type_id"])
        return row["code"] if row else None

    def document_text(self, document_id: int) -> str:
        rows = self.repo.query(
            "SELECT b.text FROM ocr_block b JOIN document_page p ON p.id = b.page_id WHERE p.document_id = ? ORDER BY p.page_index, b.block_index",
            (document_id,),
        )
        return "\n".join(r["text"] or "" for r in rows)

    # ------------------------------------------------------------------ 组内身份（母婴归组预留）
    def identities(self, case_id: int) -> list[dict[str, Any]]:
        return self.repo.list("case_identity", "case_id = ?", (case_id,), order="id")

    def save_identity(self, case_id: int, data: dict[str, Any], *, identity_id: int | None = None, operator: Operator | None = None) -> int:
        role = data.get("role") or "母亲"
        if role not in IDENTITY_ROLES:
            raise ValueError(f"身份应为 {'/'.join(IDENTITY_ROLES)}")
        payload = {
            "case_id": case_id,
            "role": role,
            "patient_name": data.get("patient_name") or None,
            "inpatient_no": data.get("inpatient_no") or None,
            "baby_no": data.get("baby_no"),
            "gender": data.get("gender") or None,
            "birth_time": data.get("birth_time") or None,
            "note": data.get("note"),
            "updated_at": now_iso(),
        }
        if identity_id is None:
            identity_id = self.repo.insert("case_identity", payload)
        else:
            self.repo.update("case_identity", identity_id, payload)
        return identity_id

    # ------------------------------------------------------------------ 合并、拆分、调整归组
    def move_documents(self, document_ids: list[int], target_case_id: int, *, operator: Operator | None = None) -> int:
        """把文书调整到另一个患者组（归组以人工确认为准）。问题项、复核项随之改挂到目标组。"""
        if self.repo.get("case_group", target_case_id) is None:
            raise KeyError("目标患者组不存在")
        moved = 0
        with self.repo.db.write() as conn:
            for document_id in document_ids:
                doc = self.repo.get("document", document_id)
                if doc is None or doc["case_id"] == target_case_id:
                    continue
                conn.execute("UPDATE document SET case_id = ?, updated_at = ? WHERE id = ?", (target_case_id, now_iso(), document_id))
                for table in ("issue", "review_item", "rule_run", "ai_call"):
                    conn.execute(f"UPDATE {table} SET case_id = ? WHERE document_id = ?", (target_case_id, document_id))
                conn.execute("UPDATE expected_document SET status = 'present', note = '文书已调整到其他患者组' WHERE case_id = ? AND status = 'confirmed_missing'", (doc["case_id"],))
                moved += 1
        if moved:
            self.audit.record(DOC_REGROUP, operator=operator, object_type="case", object_id=target_case_id, detail={"action": "调整文书归组", "documents": document_ids, "moved": moved})
            for document_id in document_ids:
                self.audit.trace("regroup", document_id=document_id, remark=f"调整到患者组 {target_case_id}", operator=operator)
        return moved

    def merge(self, case_ids: list[int], target_case_id: int | None = None, *, operator: Operator | None = None) -> int:
        """合并多个患者组：文书并入目标组，其余组作废。"""
        case_ids = [c for c in dict.fromkeys(case_ids) if self.repo.get("case_group", c)]
        if len(case_ids) < 2:
            raise ValueError("合并至少需要两个患者组")
        target = target_case_id or case_ids[0]
        if target not in case_ids:
            raise KeyError("目标患者组不在要合并的组里")
        for case_id in case_ids:
            if case_id == target:
                continue
            docs = [d["id"] for d in self.repo.list("document", "case_id = ? AND is_void = 0", (case_id,))]
            self.move_documents(docs, target, operator=None)
            self.set_void(case_id, True, operator=None)
        self.audit.record(CASE_MERGE_SPLIT, operator=operator, object_type="case", object_id=target, detail={"action": "合并", "merged": [c for c in case_ids if c != target]})
        return target

    def split(self, case_id: int, document_ids: list[int], *, operator: Operator | None = None, new_code: str = "") -> int:
        """把部分文书拆出去另成一个患者组（患者信息复制）。"""
        source = self.repo.get("case_group", case_id)
        if not source or not document_ids:
            raise ValueError("请选择要拆出的文书")
        new_id = self.create({k: source.get(k) for k in CASE_FIELDS if k != "case_code"} | {"case_code": new_code or None}, operator=operator)
        profile = self.profile(case_id)
        if profile:
            self.set_profile(new_id, profile, operator=operator, source="manual")
        self.move_documents(document_ids, new_id, operator=None)
        self.audit.record(CASE_MERGE_SPLIT, operator=operator, object_type="case", object_id=new_id, detail={"action": "拆分", "from": case_id, "documents": document_ids})
        return new_id


__all__ = ["CASE_FIELDS", "IDENTITY_ROLES", "CaseService"]
