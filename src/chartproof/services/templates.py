"""文书模板管理（V7 FR-17、FR-19、FR-20、8.7）。

- 每份模板归属一个文书类型，带版本和状态（草稿/启用/已停用）；同一文书类型同一时间只有一个启用版本；
- 历史文书继续绑定其校对时使用的版本；
- 预置模板随安装包只读发布，升级时更新；用户修改的模板存入数据目录 templates/，升级不覆盖；
- 维护界面可用样本页测试提取结果。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from chartproof.config import AppPaths
from chartproof.core.templates import DocTemplate, ExtractResult, TemplateExtractor, TemplateField
from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.audit import TEMPLATE_CHANGE, AuditLog
from chartproof.util import json_dumps, now_iso, read_json, write_json_atomic

ENABLED = "enabled"
RETIRED = "retired"
DRAFT = "draft"
STATUS_LABELS = {ENABLED: "启用", RETIRED: "已停用", DRAFT: "草稿"}


class TemplateService:
    def __init__(self, repo: Repo, paths: AppPaths | None = None):
        self.repo = repo
        self.paths = paths
        self.audit = AuditLog(repo)
        self.load_errors: list[str] = []

    # ------------------------------------------------------------------ 读取
    def doc_type_id(self, code: str) -> int | None:
        row = self.repo.find("doc_type", "code = ?", (code.upper(),))
        return row["id"] if row else None

    def doc_type_code(self, doc_type_id: int | None) -> str | None:
        if doc_type_id is None:
            return None
        row = self.repo.get("doc_type", doc_type_id)
        return row["code"] if row else None

    def get(self, template_id: int) -> DocTemplate | None:
        row = self.repo.get("doc_template", template_id)
        return self.from_row(row) if row else None

    def enabled_for(self, doc_type_code: str | None) -> DocTemplate | None:
        """某文书类型当前启用的模板版本。"""
        if not doc_type_code:
            return None
        row = self.repo.find("doc_template", "doc_type_id = ? AND status = 'enabled' ORDER BY id DESC", (self.doc_type_id(doc_type_code),))
        return self.from_row(row) if row else None

    def list(self, *, doc_type_code: str | None = None, include_retired: bool = True) -> list[dict[str, Any]]:
        """模板列表行（含解析后的模板对象）。"""
        clauses, params = [], []
        if doc_type_code:
            clauses.append("doc_type_id = ?")
            params.append(self.doc_type_id(doc_type_code))
        if not include_retired:
            clauses.append("status != 'retired'")
        rows = self.repo.list("doc_template", " AND ".join(clauses) or "1=1", params, order="doc_type_id, id DESC")
        out = []
        for row in rows:
            row["doc_type_code"] = self.doc_type_code(row["doc_type_id"])
            row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
            try:
                row["template"] = self.from_row(row)
                row["field_count"] = len(row["template"].fields)
            except ValidationError as exc:
                row["template"] = None
                row["field_count"] = 0
                row["error"] = f"模板数据校验失败：{exc.errors()[0]['msg'] if exc.errors() else exc}"
            out.append(row)
        return out

    def from_row(self, row: Mapping[str, Any]) -> DocTemplate:
        config = dict(row.get("config_json") or {})
        field_rows = self.repo.list("template_field", "template_id = ?", (row["id"],), order="sort_order, id")
        fields = []
        for fr in field_rows:
            quality = dict(fr.get("quality_rule_json") or {})
            fields.append(
                TemplateField(
                    field_code=fr["field_code"],
                    name=fr.get("name") or "",
                    data_type=fr.get("data_type") or "text",
                    region_type=fr.get("region_type") or "text",
                    unit=fr.get("unit"),
                    required=bool(fr.get("required")),
                    page_index=fr.get("page_index", 1),
                    bbox=fr.get("bbox_json"),
                    extractors=fr.get("extract_strategy_json") or [],
                    min_confidence=quality.get("min_confidence"),
                    on_low_confidence=quality.get("on_low_confidence", "needs_review"),
                    value_range=quality.get("value_range"),
                    semantic_role=fr.get("semantic_role"),
                    options=quality.get("options") or [],
                    repeating=bool(quality.get("repeating")),
                    group=quality.get("group") or "",
                    min_rows=int(quality.get("min_rows") or 0),
                    sort_order=fr.get("sort_order") or 0,
                )
            )
        return DocTemplate(
            doc_type_code=self.doc_type_code(row["doc_type_id"]) or "XX",
            name=row["name"],
            version=row["version"],
            status=row["status"],
            layout=row.get("layout") or "single",
            page_count_hint=row.get("page_count_hint"),
            note=row.get("note") or "",
            sample_page_size=config.get("sample_page_size"),
            match=config.get("match") or {},
            fields=fields,
            preset_key=row.get("preset_key"),
            preset_version=row.get("preset_version") or 0,
        )

    # ------------------------------------------------------------------ 保存
    def save(
        self,
        template: DocTemplate,
        *,
        operator: Operator | None = None,
        template_id: int | None = None,
        change_note: str = "",
        user_modified: bool = True,
    ) -> int:
        """新增或整体替换一个模板版本。启用时，同类型的其他启用版本转为停用。"""
        template = DocTemplate.model_validate(template.model_dump(mode="json")) if not isinstance(template, DocTemplate) else template
        existing = self.repo.get("doc_template", template_id) if template_id is not None else None
        if existing is None:
            clash = self.repo.find("doc_template", "doc_type_id = ? AND name = ? AND version = ?", (self.doc_type_id(template.doc_type_code), template.name, template.version))
            if clash:
                raise ValueError(f"同一文书类型下已有同名同版本的模板“{template.name} {template.version}”")
        now = now_iso()
        operator_name = operator.name if operator and operator.is_set else None
        preset_key = (existing or {}).get("preset_key")
        preset_version = (existing or {}).get("preset_version") or 0
        with self.repo.db.write() as conn:
            if template.status == ENABLED:
                conn.execute(
                    "UPDATE doc_template SET status = 'retired' WHERE doc_type_id = ? AND status = 'enabled' AND id != ?",
                    (self.doc_type_id(template.doc_type_code), existing["id"] if existing else -1),
                )
            row = {
                "doc_type_id": self.doc_type_id(template.doc_type_code),
                "name": template.name,
                "version": template.version,
                "status": template.status,
                "page_count_hint": template.page_count_hint,
                "layout": template.layout,
                "config_json": {"sample_page_size": template.sample_page_size, "match": template.match.model_dump(mode="json")},
                "note": template.note,
                "preset_key": preset_key,
                "preset_version": preset_version,
                "user_modified": int(user_modified),
                "created_by": (existing or {}).get("created_by") or operator_name,
                "created_at": (existing or {}).get("created_at") or now,
            }
            old_fields: list[Any] = []
            if existing:
                row["id"] = existing["id"]
                self.repo.update("doc_template", existing["id"], row, conn=conn)
                tid = existing["id"]
                old_fields = conn.execute("SELECT id, field_code FROM template_field WHERE template_id = ?", (tid,)).fetchall()
            else:
                tid = self.repo.insert("doc_template", row, conn=conn)
            # 按字段编码原地更新，保留 template_field.id —— field_value.template_field_id 有外键引用，
            # 直接整表删了重建会导致再次启动时 FOREIGN KEY constraint failed（且会丢失已有字段的关联）。
            old_by_code = {r["field_code"]: r["id"] for r in old_fields}
            kept_ids: set[int] = set()
            for order, fld in enumerate(sorted(template.fields, key=lambda f: f.sort_order)):
                field_row = self._field_row(tid, fld, order)
                old_id = old_by_code.get(fld.field_code)
                if old_id is not None and old_id not in kept_ids:
                    self.repo.update("template_field", int(old_id), field_row, conn=conn)
                    kept_ids.add(int(old_id))
                else:
                    self.repo.insert("template_field", field_row, conn=conn)
            for old in old_fields:
                if int(old["id"]) not in kept_ids:
                    conn.execute("UPDATE field_value SET template_field_id = NULL WHERE template_field_id = ?", (int(old["id"]),))
                    conn.execute("DELETE FROM template_field WHERE id = ?", (int(old["id"]),))
        if user_modified:
            self.write_file(self.get(tid), template_id=tid)
        self.audit.record(
            TEMPLATE_CHANGE,
            operator=operator,
            object_type="template",
            object_id=tid,
            detail={"name": template.name, "doc_type": template.doc_type_code, "version": template.version, "status": template.status, "fields": len(template.fields), "note": change_note},
        )
        return tid

    def _field_row(self, template_id: int, fld: TemplateField, order: int) -> dict[str, Any]:
        quality = {
            "min_confidence": fld.min_confidence,
            "on_low_confidence": fld.on_low_confidence,
            "value_range": fld.value_range,
            "options": fld.options,
            "repeating": fld.repeating,
            "group": fld.group,
            "min_rows": fld.min_rows,
        }
        return {
            "template_id": template_id,
            "field_code": fld.field_code,
            "name": fld.name,
            "data_type": fld.data_type,
            "region_type": fld.region_type,
            "unit": fld.unit,
            "required": int(fld.required),
            "page_index": fld.page_index if isinstance(fld.page_index, int) else 1,
            "bbox_json": fld.bbox,
            "extract_strategy_json": [e.model_dump(mode="json") for e in fld.extractors],
            "quality_rule_json": {k: v for k, v in quality.items() if v not in (None, "", [], False, 0)},
            "semantic_role": fld.semantic_role,
            "sort_order": order,
        }

    def _new_version_label(self, old: str) -> str:
        digits = "".join(ch for ch in old if ch.isdigit())
        prefix = old[: -len(digits)] if digits else old
        return f"{prefix}{int(digits or 0) + 1}"

    def new_version(self, template_id: int, changes: Mapping[str, Any], *, operator: Operator | None = None, change_note: str = "") -> int:
        """基于已有模板保存新版本（旧版本停用但只读保留）。changes 为要覆盖的模板属性。"""
        current = self.get(template_id)
        if current is None:
            raise KeyError("模板不存在")
        data = {**current.model_dump(mode="json"), **changes}
        data["version"] = str(changes.get("version") or self._new_version_label(current.version))
        data["status"] = changes.get("status", ENABLED)
        return self.save(DocTemplate.model_validate(data), operator=operator, change_note=change_note or f"基于 {current.name} {current.version} 保存新版本")

    def set_status(self, template_id: int, status: str, *, operator: Operator | None = None) -> None:
        if status not in STATUS_LABELS:
            raise ValueError("模板状态只能是草稿、启用或已停用")
        template = self.get(template_id)
        if template is None:
            raise KeyError("模板不存在")
        self.save(template.model_copy(update={"status": status}), template_id=template_id, operator=operator, change_note=f"状态改为“{STATUS_LABELS[status]}”")

    def delete(self, template_id: int, *, operator: Operator | None = None) -> None:
        row = self.repo.get("doc_template", template_id)
        if row is None:
            return
        if row.get("preset_version"):
            raise ValueError("预置模板不能删除；可停用，或恢复为预置内容")
        used = self.repo.count("document", "template_id = ?", (template_id,))
        if used:
            raise ValueError(f"有 {used} 份历史文书使用了这个模板，不能删除（可停用）")
        with self.repo.db.write() as conn:
            conn.execute("DELETE FROM template_field WHERE template_id = ?", (template_id,))
            conn.execute("DELETE FROM doc_template WHERE id = ?", (template_id,))
        self._remove_file(template_id)
        self.audit.record(TEMPLATE_CHANGE, operator=operator, object_type="template", object_id=template_id, detail={"action": "删除", "name": row["name"]})

    def duplicate(self, template_id: int, *, name: str, version: str = "v1", operator: Operator | None = None) -> int:
        source = self.get(template_id)
        if source is None:
            raise KeyError("模板不存在")
        copy = source.model_copy(update={"name": name, "version": version, "status": DRAFT, "preset_key": None, "preset_version": 0})
        return self.save(copy, operator=operator, change_note=f"复制自 {source.name} {source.version}")

    # ------------------------------------------------------------------ 预置同步与数据目录
    def sync_presets(self, templates: Sequence[DocTemplate], version: int = 1) -> dict[str, int]:
        """预置模板入库：没有则新增；用户改过的保留；否则更新为预置内容。"""
        stats = {"inserted": 0, "updated": 0, "kept": 0}
        for template in templates:
            key = f"{template.doc_type_code}@{template.version}"
            row = self.repo.find("doc_template", "preset_key = ?", (key,))
            if row is not None and row.get("user_modified"):
                stats["kept"] += 1
                continue
            tid = self.save(template, template_id=row["id"] if row else None, operator=None, user_modified=False, change_note="预置同步")
            if row is None:
                self.repo.update("doc_template", tid, {"preset_key": key, "preset_version": version})
                stats["inserted"] += 1
            else:
                self.repo.update("doc_template", tid, {"preset_key": key, "preset_version": version, "created_by": None})
                stats["updated"] += 1
        self.apply_user_files()
        return stats

    def restore_preset(self, template_id: int, templates: Sequence[DocTemplate], *, operator: Operator | None = None) -> bool:
        row = self.repo.get("doc_template", template_id)
        if row is None or not row.get("preset_key"):
            return False
        preset = next((t for t in templates if f"{t.doc_type_code}@{t.version}" == row["preset_key"]), None)
        if preset is None:
            return False
        self.save(preset, template_id=template_id, operator=operator, user_modified=False, change_note="恢复为预置模板")
        self._remove_file(template_id)
        return True

    def file_path(self, template_id: int) -> Path | None:
        return None if self.paths is None else self.paths.user_templates_dir / f"template_{template_id}.json"

    def write_file(self, template: DocTemplate, *, template_id: int) -> None:
        """用户修改过的模板存入数据目录（升级、重装时不丢）。"""
        path = self.file_path(template_id)
        if path is not None:
            write_json_atomic(path, {"format": "chartproof-template", "saved_at": now_iso(), "template": template.model_dump(mode="json")})

    def _remove_file(self, template_id: int) -> None:
        path = self.file_path(template_id)
        if path is not None and path.exists():
            path.unlink()

    def apply_user_files(self) -> int:
        if self.paths is None or not self.paths.user_templates_dir.exists():
            return 0
        applied = 0
        for path in sorted(self.paths.user_templates_dir.glob("*.json")):
            try:
                data = read_json(path)
                template = DocTemplate.model_validate(data["template"])
            except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
                self.load_errors.append(f"用户模板文件 {path.name} 无法读取：{exc}")
                continue
            stored_id = int(path.stem.split("_")[-1]) if path.stem.split("_")[-1].isdigit() else None
            row = self.repo.get("doc_template", stored_id) if stored_id else None
            if row is None:
                row = self.repo.find("doc_template", "doc_type_id = ? AND name = ? AND version = ?", (self.doc_type_id(template.doc_type_code), template.name, template.version))
            self.save(template, template_id=row["id"] if row else None, operator=None, change_note="套用数据目录中的用户模板")
            applied += 1
        return applied

    # ------------------------------------------------------------------ 样本测试与套用
    def test_extract(
        self,
        template: DocTemplate,
        pages: Mapping[int, Sequence[Any]],
        *,
        page_image_fn: Callable[[int], Any] | None = None,
        page_sizes: Mapping[int, tuple[float, float]] | None = None,
    ) -> ExtractResult:
        """用样本页测试模板的提取结果（模板维护界面使用）。"""
        return TemplateExtractor(template, page_image_fn=page_image_fn, page_sizes=page_sizes).extract({p: list(lines) for p, lines in pages.items()})

    def apply_to_document(self, document_id: int, template_id: int | None, *, operator: Operator | None = None) -> None:
        """为文书指定模板（同时指定文书类型）；传 None 表示取消模板。"""
        doc = self.repo.get("document", document_id)
        if doc is None:
            raise KeyError("文书不存在")
        template = self.get(template_id) if template_id is not None else None
        self.repo.update(
            "document",
            document_id,
            {
                "template_id": template_id,
                "template_version": template.version if template else None,
                "doc_type_id": self.doc_type_id(template.doc_type_code) if template else doc.get("doc_type_id"),
                "updated_at": now_iso(),
            },
        )
        self.audit.record(TEMPLATE_CHANGE, operator=operator, object_type="document", object_id=document_id, detail={"action": "指定模板", "template": f"{template.name} {template.version}" if template else "取消模板"})

    def suggest_for(self, doc_type_code: str | None) -> list[dict[str, Any]]:
        """某文书类型可选的模板（启用的在前）。"""
        if not doc_type_code:
            return []
        rows = self.list(doc_type_code=doc_type_code)
        return sorted(rows, key=lambda r: (r["status"] != ENABLED, -r["id"]))

    def to_json(self, template_id: int) -> str:
        template = self.get(template_id)
        if template is None:
            raise KeyError("模板不存在")
        return json_dumps({"format": "chartproof-template", "template": template.model_dump(mode="json")})

    def import_json(self, text: str, *, operator: Operator | None = None) -> int:
        """从 JSON 文本导入模板（复制、迁移用）。同名同版本已存在时作为新版本保存。"""
        from chartproof.util import json_loads

        data = json_loads(text, None)
        if not isinstance(data, dict) or "template" not in data:
            raise ValueError("不是模板文件")
        template = DocTemplate.model_validate({**data["template"], "preset_key": None, "preset_version": 0})
        existing = self.repo.find("doc_template", "doc_type_id = ? AND name = ? AND version = ?", (self.doc_type_id(template.doc_type_code), template.name, template.version))
        if existing:
            template = template.model_copy(update={"version": self._new_version_label(template.version)})
        return self.save(template, operator=operator, change_note="导入模板文件")


__all__ = ["DRAFT", "ENABLED", "RETIRED", "STATUS_LABELS", "TemplateService"]
