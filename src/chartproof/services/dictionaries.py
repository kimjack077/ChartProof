"""词典维护（V7 FR-46）：查看、检索、新增、修改、停用、CSV 导入导出，保留版本、修改人和时间并记入操作日志。

预置词典只含历年汇总和勾选表中出现的词，标“待科室确认”；其余由维护人员逐步添加。
用户修改过的词条同时写入数据目录 dictionaries/，升级或重装数据库后自动重新套用。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.presets import PresetPack
from chartproof.services.audit import DICTIONARY_CHANGE, AuditLog
from chartproof.util import now_iso, read_json, write_json_atomic

# 预置的词典类别；界面可扩展新类别
DICT_TYPES: dict[str, str] = {
    "drug_route": "药名与给药途径",
    "order_terms": "医嘱项目名称",
    "frequency_codes": "频次代码",
    "synonyms": "术语与同义词",
    "forbidden_terms": "不应出现的写法",
    "special_values": "视同已填的说明",
    "unit": "单位",
    "diagnosis_keywords": "诊断与手术名称关键词",
    "exception_terms": "例外情形用词",
}
ATTR_HINTS = {
    "drug_route": "attrs.allowed = 允许的给药途径（列表）",
    "order_terms": "attrs.records = 对应的记录字段（列表）",
    "frequency_codes": "attrs.every_minutes = 间隔分钟数，或 attrs.per_day = 每日次数",
    "special_values": "attrs.fields = 适用的字段编码（列表）",
    "forbidden_terms": "attrs.context = 出现的上下文说明",
}
# 取值为列表的属性名（CSV 里用英文逗号分隔多个值）
LIST_ATTRS = {"allowed", "records", "fields"}


class DictionaryService:
    def __init__(self, repo: Repo, paths: Any = None):
        self.repo = repo
        self.paths = paths
        self.audit = AuditLog(repo)

    # ------------------------------------------------------------------ 查询
    def types(self) -> dict[str, str]:
        known = dict(DICT_TYPES)
        for row in self.repo.query("SELECT DISTINCT dict_type FROM dictionary"):
            known.setdefault(row["dict_type"], row["dict_type"])
        return known

    def list(self, *, dict_type: str | None = None, keyword: str = "", enabled_only: bool = False, pending_only: bool = False) -> list[dict[str, Any]]:
        clauses, params = [], []
        if dict_type:
            clauses.append("dict_type = ?")
            params.append(dict_type)
        if enabled_only:
            clauses.append("enabled = 1")
        if pending_only:
            clauses.append("confirmation_status != '已确认'")
        if keyword:
            clauses.append("(term LIKE ? OR aliases_json LIKE ? OR note LIKE ?)")
            params.extend([f"%{keyword}%"] * 3)
        rows = self.repo.list("dictionary", " AND ".join(clauses) or "1=1", params, order="dict_type, term")
        for row in rows:
            row["enabled"] = bool(row["enabled"])
        return rows

    def get(self, dict_id: int) -> dict[str, Any] | None:
        return self.repo.get("dictionary", dict_id)

    # ------------------------------------------------------------------ 维护
    def save(self, data: dict[str, Any], *, dict_id: int | None = None, operator: Operator | None = None) -> int:
        """新增或修改词条。修改递增版本，记入操作日志，并写入数据目录。"""
        dict_type = str(data.get("dict_type") or "").strip()
        term = str(data.get("term") or "").strip()
        if not dict_type or not term:
            raise ValueError("词典类别和词条不能为空")
        aliases = [str(a).strip() for a in (data.get("aliases") if data.get("aliases") is not None else data.get("aliases_json") or []) if str(a).strip()]
        attrs = data.get("attrs") if data.get("attrs") is not None else data.get("attrs_json") or {}
        if not isinstance(attrs, dict):
            raise ValueError("属性（attrs）应为“键: 值”形式")
        existing = self.repo.get("dictionary", dict_id) if dict_id is not None else None
        if existing is None:
            clash = self.repo.find("dictionary", "dict_type = ? AND term = ?", (dict_type, term))
            if clash:
                raise ValueError(f"“{dict_type}”里已有词条“{term}”")
        now = now_iso()
        payload = {
            "dict_type": dict_type,
            "term": term,
            "aliases_json": aliases,
            "attrs_json": attrs,
            "note": data.get("note"),
            "confirmation_status": data.get("confirmation_status") or (existing or {}).get("confirmation_status") or "待科室确认",
            "version": int((existing or {}).get("version") or 0) + 1,
            "user_modified": 1,
            "updated_by": operator.name if operator and operator.is_set else None,
            "updated_at": now,
        }
        if existing is None:
            dict_id = self.repo.insert("dictionary", {**payload, "enabled": int(data.get("enabled", True)), "source": data.get("source") or "人工维护", "preset_version": 0})
        else:
            if "enabled" in data:
                payload["enabled"] = int(bool(data["enabled"]))
            self.repo.update("dictionary", dict_id, payload)
        self.write_type_file(dict_type)
        self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", object_id=dict_id, detail={"dict_type": dict_type, "term": term, "version": payload["version"]})
        return dict_id

    def set_enabled(self, dict_id: int, enabled: bool, *, operator: Operator | None = None) -> None:
        row = self.repo.get("dictionary", dict_id)
        if not row:
            raise KeyError("词条不存在")
        self.repo.update("dictionary", dict_id, {"enabled": int(enabled), "user_modified": 1, "updated_by": operator.name if operator else None, "updated_at": now_iso()})
        self.write_type_file(row["dict_type"])
        self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", object_id=dict_id, detail={"dict_type": row["dict_type"], "term": row["term"], "action": "启用" if enabled else "停用"})

    def set_confirmed(self, dict_ids: list[int], confirmed: bool, *, operator: Operator | None = None) -> int:
        for dict_id in dict_ids:
            self.repo.update("dictionary", dict_id, {"confirmation_status": "已确认" if confirmed else "待科室确认", "user_modified": 1, "updated_by": operator.name if operator else None, "updated_at": now_iso()})
        types = {r["dict_type"] for r in self.repo.query(f"SELECT DISTINCT dict_type FROM dictionary WHERE id IN ({','.join('?' * len(dict_ids))})", tuple(dict_ids))} if dict_ids else set()
        for dict_type in types:
            self.write_type_file(dict_type)
        if dict_ids:
            self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", detail={"action": "确认" if confirmed else "取消确认", "count": len(dict_ids)})
        return len(dict_ids)

    def delete(self, dict_id: int, *, operator: Operator | None = None) -> None:
        """删除词条。预置词条不能删除（可停用或恢复预置）。"""
        row = self.repo.get("dictionary", dict_id)
        if row is None:
            return
        if row.get("preset_version"):
            raise ValueError("预置词条不能删除；可停用，或恢复为预置内容")
        self.repo.delete("dictionary", dict_id)
        self.write_type_file(row["dict_type"])
        self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", object_id=dict_id, detail={"dict_type": row["dict_type"], "term": row["term"], "action": "删除"})

    def restore_preset(self, dict_id: int, pack: PresetPack, *, operator: Operator | None = None) -> None:
        row = self.repo.get("dictionary", dict_id)
        preset = next((d for d in pack.dictionaries if f"{d['dict_type']}|{d['term']}" == (row or {}).get("preset_key")), None)
        if row is None or preset is None:
            return
        key = f"{preset['dict_type']}|{preset['term']}"
        self.repo.update(
            "dictionary",
            dict_id,
            {
                "aliases_json": preset.get("aliases") or [],
                "attrs_json": preset.get("attrs") or {},
                "enabled": int(preset.get("enabled", 1)),
                "confirmation_status": preset.get("confirmation_status", "待科室确认"),
                "note": preset.get("note"),
                "version": int(preset.get("version", 1)),
                "user_modified": 0,
                "updated_by": None,
                "updated_at": now_iso(),
            },
        )
        self.write_type_file(preset["dict_type"])
        self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", object_id=dict_id, detail={"dict_type": key, "action": "恢复预置"})

    # ------------------------------------------------------------------ 数据目录中的用户修改
    def type_file(self, dict_type: str) -> Path | None:
        return None if self.paths is None else self.paths.user_dictionaries_dir / f"{dict_type}.json"

    def write_type_file(self, dict_type: str) -> None:
        """把该类别里用户修改过或新增的词条存入数据目录。"""
        path = self.type_file(dict_type)
        if path is None:
            return
        rows = self.repo.list("dictionary", "dict_type = ? AND user_modified = 1", (dict_type,))
        write_json_atomic(path, [{"dict_type": r["dict_type"], "term": r["term"], "aliases": r["aliases_json"], "attrs": r["attrs_json"], "enabled": bool(r["enabled"]), "confirmation_status": r["confirmation_status"], "source": r.get("source"), "note": r.get("note"), "version": r["version"], "updated_by": r.get("updated_by"), "updated_at": r.get("updated_at")} for r in rows])
        if not rows and path.exists():
            path.unlink()

    def apply_user_files(self, pack: PresetPack | None = None) -> int:
        """启动时把数据目录里的用户词条套用到数据库（升级或重建后不丢用户修改）。"""
        if self.paths is None or not self.paths.user_dictionaries_dir.exists():
            return 0
        applied = 0
        for path in sorted(self.paths.user_dictionaries_dir.glob("*.json")):
            try:
                items = read_json(path)
            except (OSError, ValueError):
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or not item.get("term") or not item.get("dict_type"):
                    continue
                key = f"{item['dict_type']}|{item['term']}"
                existing = self.repo.find("dictionary", "dict_type = ? AND term = ?", (item["dict_type"], item["term"]))
                payload = {
                    "preset_key": key if existing is None and any(f"{d['dict_type']}|{d['term']}" == key for d in (pack.dictionaries if pack else [])) else (existing or {}).get("preset_key"),
                    "dict_type": item["dict_type"],
                    "term": item["term"],
                    "aliases_json": item.get("aliases") or [],
                    "attrs_json": item.get("attrs") or {},
                    "enabled": int(item.get("enabled", True)),
                    "confirmation_status": item.get("confirmation_status") or "待科室确认",
                    "source": item.get("source") or "人工维护",
                    "note": item.get("note"),
                    "version": int(item.get("version") or 1),
                    "user_modified": 1,
                    "updated_by": item.get("updated_by"),
                    "updated_at": item.get("updated_at") or now_iso(),
                }
                if existing:
                    self.repo.update("dictionary", existing["id"], payload)
                else:
                    self.repo.insert("dictionary", {**payload, "preset_version": 0})
                applied += 1
        return applied

    # ------------------------------------------------------------------ CSV
    def export_csv(self, path: str | Path, *, dict_type: str | None = None) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["词典类别", "词条", "别名（用|分隔）", "属性（键=值，用|分隔）", "启用", "确认状态", "备注"])
            for row in self.list(dict_type=dict_type):
                attrs = "|".join(f"{k}={','.join(map(str, v)) if isinstance(v, list) else v}" for k, v in (row["attrs_json"] or {}).items())
                writer.writerow([row["dict_type"], row["term"], "|".join(row["aliases_json"] or []), attrs, "是" if row["enabled"] else "否", row["confirmation_status"], row.get("note") or ""])
        return path

    def import_csv(self, path: str | Path, *, operator: Operator | None = None, overwrite: bool = True) -> dict[str, int]:
        """导入 CSV（列顺序与导出一致）。同名词条默认覆盖，可改为保留已有。"""
        stats = {"created": 0, "updated": 0, "skipped": 0, "errors": 0}
        with open(path, encoding="utf-8-sig", newline="") as f:
            for cells in csv.reader(f):
                cells = [c.strip() for c in cells]
                if not cells or not cells[0] or cells[0] == "词典类别":
                    continue
                try:
                    attrs = {}
                    for part in filter(None, (cells[3] if len(cells) > 3 else "").split("|")):
                        key, _, value = part.partition("=")
                        if key.strip() in LIST_ATTRS:
                            attrs[key.strip()] = [v for v in value.split(",") if v]
                        else:
                            attrs[key.strip()] = _typed(value)
                    data = {
                        "dict_type": cells[0],
                        "term": cells[1],
                        "aliases": [a for a in (cells[2] if len(cells) > 2 else "").split("|") if a],
                        "attrs": attrs,
                        "enabled": len(cells) <= 4 or cells[4] not in ("否", "0", "false"),
                        "confirmation_status": (cells[5] if len(cells) > 5 and cells[5] else "") or "待科室确认",
                        "note": (cells[6] if len(cells) > 6 else "") or None,
                    }
                    existing = self.repo.find("dictionary", "dict_type = ? AND term = ?", (data["dict_type"], data["term"]))
                    if existing and not overwrite:
                        stats["skipped"] += 1
                        continue
                    self.save(data, dict_id=existing["id"] if existing else None, operator=operator)
                    stats["updated" if existing else "created"] += 1
                except (ValueError, IndexError, KeyError) as exc:
                    stats["errors"] += 1
                    self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", detail={"action": "CSV 导入失败", "row": cells[:2], "error": str(exc)}, result="failed")
        self.audit.record(DICTIONARY_CHANGE, operator=operator, object_type="dictionary", detail={"action": "CSV 导入", **stats})
        return stats


def _typed(text: str) -> Any:
    """属性值里的数字按数字保存（间隔分钟数、每日次数等）。"""
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text


__all__ = ["ATTR_HINTS", "DICT_TYPES", "DictionaryService"]
