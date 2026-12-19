"""人员名册与当前操作人（V7 FR-47、FR-50）。

目标机全科共用一个 Windows 账号，软件启动时从名册中选择当前操作人；名册为空时可临时输入姓名并提示补充名册。
不是账号体系：不设密码、不做权限控制，只为留痕和打印件署名。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.audit import OPERATOR_SWITCH, ROSTER_CHANGE, AuditLog
from chartproof.util import now_iso

ROLES = ("医师", "护士", "其他")


class StaffService:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.audit = AuditLog(repo)

    # ------------------------------------------------------------------ 名册
    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        rows = self.repo.list("staff", "enabled = 1" if enabled_only else "1=1", order="role, name")
        for row in rows:
            row["enabled"] = bool(row["enabled"])
        return rows

    def get(self, staff_id: int) -> dict[str, Any] | None:
        row = self.repo.get("staff", staff_id)
        if row:
            row["enabled"] = bool(row["enabled"])
        return row

    def save(self, data: dict[str, Any], *, staff_id: int | None = None, operator: Operator | None = None) -> int:
        """新增或修改名册人员，返回 id。"""
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("姓名不能为空")
        role = data.get("role") or "护士"
        if role not in ROLES:
            raise ValueError(f"岗位类别应为 {'/'.join(ROLES)}")
        payload: dict[str, Any] = {"name": name, "staff_no": str(data.get("staff_no") or "").strip() or None, "role": role, "note": data.get("note"), "updated_at": now_iso()}
        if staff_id is None:
            payload["enabled"] = int(data.get("enabled", True))
            staff_id = self.repo.insert("staff", payload)
            action = "新增"
        else:
            if "enabled" in data:
                payload["enabled"] = int(bool(data["enabled"]))
            self.repo.update("staff", staff_id, payload)
            action = "修改"
        self.audit.record(ROSTER_CHANGE, operator=operator, object_type="staff", object_id=staff_id, detail={"action": action, "name": name, "staff_no": payload["staff_no"], "role": role})
        return staff_id

    def set_enabled(self, staff_id: int, enabled: bool, *, operator: Operator | None = None) -> None:
        self.repo.update("staff", staff_id, {"enabled": int(enabled), "updated_at": now_iso()})
        row = self.repo.get("staff", staff_id) or {}
        self.audit.record(ROSTER_CHANGE, operator=operator, object_type="staff", object_id=staff_id, detail={"action": "启用" if enabled else "停用", "name": row.get("name")})

    def find(self, text: str) -> list[dict[str, Any]]:
        """按姓名或工号查找：完全相同的排前面，其次是包含（选择操作人、核对签名时的参照）。"""
        needle = (text or "").strip()
        if not needle:
            return []
        rows = self.repo.list("staff", "name = ? OR staff_no = ?", (needle, needle))
        rows += [r for r in self.repo.list("staff", "name LIKE ? OR staff_no LIKE ?", (f"%{needle}%", f"%{needle}%")) if r["id"] not in {x["id"] for x in rows}]
        for row in rows:
            row["enabled"] = bool(row["enabled"])
        return rows

    # ------------------------------------------------------------------ CSV
    def export_csv(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["姓名", "工号", "岗位类别", "启用", "备注"])
            for row in self.list():
                writer.writerow([row["name"], row.get("staff_no") or "", row["role"], "是" if row["enabled"] else "否", row.get("note") or ""])
        return path

    def import_csv(self, path: str | Path, *, operator: Operator | None = None) -> dict[str, int]:
        """导入名册。列顺序与导出一致：姓名、工号、岗位类别、启用、备注。姓名已存在则更新，否则新增。"""
        stats = {"created": 0, "updated": 0, "skipped": 0}
        with open(path, encoding="utf-8-sig", newline="") as f:
            for cells in csv.reader(f):
                cells = [c.strip() for c in cells]
                if not cells or not cells[0] or cells[0] == "姓名":
                    if cells and not cells[0]:
                        stats["skipped"] += 1
                    continue
                name = cells[0]
                staff_no = cells[1] if len(cells) > 1 else ""
                role = cells[2] if len(cells) > 2 and cells[2] in ROLES else "护士"
                enabled = len(cells) <= 3 or cells[3] not in ("否", "0", "false", "False", "停用")
                note = (cells[4] if len(cells) > 4 else "") or None
                payload = {"staff_no": staff_no or None, "role": role, "enabled": int(enabled), "note": note, "updated_at": now_iso()}
                existing = self.repo.find("staff", "name = ?", (name,))
                if existing:
                    self.repo.update("staff", existing["id"], payload)
                    stats["updated"] += 1
                else:
                    self.repo.insert("staff", {"name": name, **payload})
                    stats["created"] += 1
        self.audit.record(ROSTER_CHANGE, operator=operator, object_type="staff", detail={"action": "CSV 导入", **stats})
        return stats


class OperatorSession:
    """当前操作人。记住上次的选择；名册为空时可临时输入姓名。"""

    def __init__(self, repo: Repo):
        self.repo = repo
        self.staff = StaffService(repo)
        self.current = Operator(name="")
        self._settings = None
        self._load_last()

    def _settings_store(self):
        if self._settings is None:
            from chartproof.services.settings import Settings

            self._settings = Settings(self.repo)
        return self._settings

    def _load_last(self) -> None:
        last = self._settings_store().get("operator.last_staff_id")
        row = self.staff.get(int(last)) if last is not None else None
        if row and row["enabled"]:
            self.current = self.operator_of(row)

    @staticmethod
    def operator_of(row: dict[str, Any]) -> Operator:
        return Operator(name=row["name"], staff_id=row["id"], staff_no=row.get("staff_no") or "", role=row.get("role") or "")

    def select(self, staff_id: int | None = None, *, temporary_name: str = "", remember: bool = True) -> Operator:
        """选择当前操作人：按名册 id；名册为空时用 temporary_name 临时输入。"""
        if staff_id is not None:
            row = self.staff.get(staff_id)
            if row is None:
                raise KeyError("名册里没有这个人")
            operator = self.operator_of(row)
        else:
            name = temporary_name.strip()
            if not name:
                raise ValueError("请选择操作人，或输入临时姓名")
            operator = Operator(name=name, temporary=True)
        changed = (operator.name, operator.staff_id) != (self.current.name, self.current.staff_id)
        self.current = operator
        if remember and changed:
            self._settings_store().update({"operator.last_staff_id": staff_id})
        if changed and operator.is_set:
            AuditLog(self.repo).record(OPERATOR_SWITCH, operator=operator, object_type="operator", detail={"name": operator.name, "temporary": operator.temporary})
        return operator

    def candidates(self) -> list[dict[str, Any]]:
        return self.staff.list(enabled_only=True)

    @property
    def roster_empty(self) -> bool:
        return self.repo.count("staff") == 0

    def reset(self) -> None:
        self.current = Operator(name="")


__all__ = ["ROLES", "OperatorSession", "StaffService"]
