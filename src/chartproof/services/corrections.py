"""识别校正（V7 FR-13、FR-14）：人工修正 OCR 文字或字段值，保留原值、修正人与时间。

识别校正属于提高识别准确性的操作，不等同于业务复核；校正后由界面调用 Proofreader.rerun_rules
按库里已校正的文字块与字段重新执行本地规则。
"""

from __future__ import annotations

from typing import Any

from chartproof.core.rules.values import normalize
from chartproof.operator import Operator
from chartproof.services.audit import CORRECT_FIELD, CORRECT_TEXT, AuditLog
from chartproof.util import json_dumps, now_iso


class CorrectionService:
    def __init__(self, repo: Any):
        self.repo = repo
        self.audit = AuditLog(repo)

    @staticmethod
    def _name(operator: Operator | None) -> str | None:
        return operator.name if operator and operator.is_set else None

    # ------------------------------------------------------------------ OCR 文字块
    def correct_block(self, block_id: int, new_text: str, *, operator: Operator | None = None) -> int:
        """修改一个文字块的识别文字；首次修改时保留 original_text。返回所属文书 id。"""
        row = self.repo.get("ocr_block", block_id)
        if row is None:
            raise KeyError("文字块不存在")
        page = self.repo.get("document_page", row["page_id"])
        if page is None:
            raise KeyError("文字块所属页面不存在")
        text = str(new_text or "").strip()
        if not text:
            raise ValueError("识别文字不能为空")
        data: dict[str, Any] = {"text": text, "corrected_by": self._name(operator), "corrected_at": now_iso()}
        if row.get("original_text") is None and text != row["text"]:
            data["original_text"] = row["text"]  # 保留原始识别文字
        if text != row["text"]:
            data["source"] = "manual"
            self.repo.update("ocr_block", block_id, data)
            self.audit.record(CORRECT_TEXT, operator=operator, object_type="ocr_block", object_id=block_id, detail={"document_id": page["document_id"], "before": row["text"][:80], "after": text[:80]})
        return int(page["document_id"])

    # ------------------------------------------------------------------ 字段值
    def _data_type(self, row: dict[str, Any]) -> str:
        if row.get("template_field_id"):
            tf = self.repo.get("template_field", row["template_field_id"])
            if tf and tf.get("data_type"):
                return str(tf["data_type"])
        doc = self.repo.get("document", row.get("document_id"))
        if doc and doc.get("template_id"):
            tf = self.repo.find("template_field", "template_id = ? AND field_code = ?", (doc["template_id"], row["field_code"]))
            if tf and tf.get("data_type"):
                return str(tf["data_type"])
        return "text"

    def _normalize(self, row: dict[str, Any], raw: str) -> tuple[Any, str | None, int]:
        if raw == "":
            return None, None, 1
        data_type = self._data_type(row)
        if data_type == "text":
            return raw, "text", 1
        value, value_type = normalize(raw, data_type)
        if value is None:
            return raw, data_type, 0  # 人填的内容保留，但标记格式不合法，相关规则转复核
        return value, value_type, 1

    def correct_field(self, field_value_id: int, raw_text: str, *, operator: Operator | None = None) -> int:
        """修改字段的原始文字并重新归一化；保留修正人与时间。返回所属文书 id。"""
        row = self.repo.get("field_value", field_value_id)
        if row is None:
            raise KeyError("字段值不存在")
        raw = "" if raw_text is None else str(raw_text).strip()
        value, value_type, quality_ok = self._normalize(row, raw)
        data = {
            "raw_text": raw if raw != "" else None,
            "normalized_value": json_dumps(value) if value is not None else None,
            "value_type": value_type,
            "quality_ok": quality_ok,
            "source": "manual",
            "corrected_by": self._name(operator),
            "corrected_at": now_iso(),
            "confirmed_by": self._name(operator),
            "confirmed_at": now_iso(),
        }
        self.repo.update("field_value", field_value_id, data)
        self.audit.record(CORRECT_FIELD, operator=operator, object_type="field_value", object_id=field_value_id, detail={"document_id": row["document_id"], "field": row["field_code"], "before": (row.get("raw_text") or "")[:80], "after": raw[:80]})
        return int(row["document_id"])

    def confirm_field(self, field_value_id: int, *, operator: Operator | None = None) -> int:
        """确认 AI 来源的字段值（确认后才作为可信字段参与 L1 判定）。"""
        row = self.repo.get("field_value", field_value_id)
        if row is None:
            raise KeyError("字段值不存在")
        self.repo.update("field_value", field_value_id, {"confirmed_by": self._name(operator), "confirmed_at": now_iso()})
        self.audit.record(CORRECT_FIELD, operator=operator, object_type="field_value", object_id=field_value_id, detail={"document_id": row["document_id"], "field": row["field_code"], "action": "确认 AI 字段"})
        return int(row["document_id"])

    def add_field_value(self, document_id: int, field_code: str, raw_text: str, *, row_index: int | None = None, operator: Operator | None = None) -> int:
        """为重复记录组或其他字段人工补一行取值（如漏识别的一行胎心记录）。"""
        doc = self.repo.get("document", document_id)
        if doc is None:
            raise KeyError("文书不存在")
        code = field_code.strip()
        if not code:
            raise ValueError("字段编码不能为空")
        tf = self.repo.find("template_field", "template_id = ? AND field_code = ?", (doc.get("template_id"), code)) if doc.get("template_id") else None
        row: dict[str, Any] = {"document_id": document_id, "template_field_id": tf["id"] if tf else None, "field_code": code}
        raw = str(raw_text or "").strip()
        value, value_type, quality_ok = self._normalize(row, raw)
        if row_index is None:
            existing = self.repo.list("field_value", "document_id = ? AND field_code = ?", (document_id, code))
            row_index = max((int(r.get("row_index") or 0) for r in existing), default=-1) + 1
        page = self.repo.find("document_page", "document_id = ?", (document_id,)) if doc.get("page_count") else None
        now = now_iso()
        field_id = self.repo.insert(
            "field_value",
            {
                "document_id": document_id,
                "template_field_id": tf["id"] if tf else None,
                "page_id": page["id"] if page else None,
                "field_code": code,
                "row_index": row_index,
                "raw_text": raw if raw else None,
                "normalized_value": json_dumps(value) if value is not None else None,
                "value_type": value_type,
                "quality_ok": quality_ok,
                "source": "manual",
                "confirmed_by": self._name(operator),
                "confirmed_at": now,
                "corrected_by": self._name(operator),
                "corrected_at": now,
            },
        )
        self.audit.record(CORRECT_FIELD, operator=operator, object_type="field_value", object_id=field_id, detail={"document_id": document_id, "field": code, "action": "新增记录行", "value": raw[:80]})
        return field_id

    def delete_field_value(self, field_value_id: int, *, operator: Operator | None = None) -> int:
        row = self.repo.get("field_value", field_value_id)
        if row is None:
            return 0
        self.repo.delete("field_value", field_value_id)
        self.audit.record(CORRECT_FIELD, operator=operator, object_type="field_value", object_id=field_value_id, detail={"document_id": row["document_id"], "field": row["field_code"], "action": "删除记录行", "value": (row.get("raw_text") or "")[:80]})
        return int(row["document_id"])


__all__ = ["CorrectionService"]
