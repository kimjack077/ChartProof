"""备份与恢复、回收站清理、数据目录迁移（V7 FR-38、FR-39、FR-43）。

- 备份集：backup/<时间戳>/，含 db/chartproof.db（SQLite 在线备份）、originals/、config/（不含 llm.key）、
  templates/、rules/、dictionaries/ 与 manifest.json（逐文件 SHA-256，可校验）；
- 原始文件按内容增量：备份根目录 .blobs/<sha256> 保存首次出现的内容，备份集里只放实际文件；
  若 .blobs 中已有同内容文件则直接复用，不再重复读源文件；
- 排除 working/、ai/、exports/、backup/、config/llm.key；
- 恢复前自动备份当前数据；恢复后回到备份时点；
- 默认每天首次启动备份一次，保留最近 7 份；可配置位置与份数。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from chartproof.config import AppPaths, is_local_fixed_dir, save_configured_data_dir
from chartproof.operator import Operator
from chartproof.services.audit import BACKUP, DATA_CLEAN, RESTORE_DATA, AuditLog
from chartproof.util import human_size, now_iso, remove_tree, sha256_file, write_json_atomic

MANIFEST_NAME = "manifest.json"
BLOB_DIR = ".blobs"
BACKUP_FORMAT = "chartproof-backup"
EXCLUDED = ("working", "ai", "exports", "backup", "logs", "config/llm.key", BLOB_DIR)


class BackupError(RuntimeError):
    pass


def _app_version() -> str:
    try:
        from chartproof import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return "0.1.0"


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


class BackupService:
    def __init__(self, repo: Any, paths: AppPaths, settings: Any = None):
        self.repo = repo
        self.paths = paths
        self.settings = settings
        self.audit = AuditLog(repo)

    # ------------------------------------------------------------------ 位置与策略
    def backup_root(self) -> Path:
        location = ""
        if self.settings is not None:
            location = str(self.settings.get("backup.location") or "").strip()
        if location:
            return Path(location)
        return self.paths.backup_dir

    def keep(self) -> int:
        if self.settings is None:
            return 7
        return max(1, int(self.settings.get("backup.keep", 7) or 7))

    # ------------------------------------------------------------------ 备份
    def backup_now(self, backup_type: str = "manual", *, operator: Operator | None = None) -> dict[str, Any]:
        started = now_iso()
        root = self.backup_root()
        root.mkdir(parents=True, exist_ok=True)
        stamp = _timestamp()
        dest = root / stamp
        n = 1
        while dest.exists():
            n += 1
            dest = root / f"{stamp}-{n}"
        record_id = self.repo.insert(
            "backup_record",
            {"backup_type": backup_type, "backup_path": str(dest), "started_at": started, "status": "running"},
        )
        try:
            manifest = self._write_backup(dest, root, backup_type, started)
            kept = self.prune()
            self.repo.update(
                "backup_record",
                record_id,
                {"status": "ok", "finished_at": now_iso(), "size_bytes": manifest["total_bytes"], "file_count": len(manifest["files"])},
            )
            self.audit.record(BACKUP, operator=operator, object_type="backup", object_id=dest.name, detail={"type": backup_type, "path": str(dest), "files": len(manifest["files"]), "size": human_size(manifest["total_bytes"]), "pruned": kept})
            if backup_type == "auto" and self.settings is not None:
                self.settings.update({"backup.last_auto": now_iso()[:10]})
            return {"id": record_id, "path": str(dest), "files": len(manifest["files"]), "size_bytes": manifest["total_bytes"], "created_at": manifest["created_at"], "pruned": kept}
        except Exception as exc:  # noqa: BLE001
            self.repo.update("backup_record", record_id, {"status": "failed", "finished_at": now_iso(), "error_message": str(exc)})
            self.audit.record(BACKUP, operator=operator, object_type="backup", object_id=dest.name, detail={"type": backup_type, "path": str(dest), "error": str(exc)[:200]}, result="failed")
            remove_tree(dest)
            raise BackupError(f"备份失败：{exc}") from exc

    def _write_backup(self, dest: Path, root: Path, backup_type: str, created_at: str) -> dict[str, Any]:
        dest.mkdir(parents=True, exist_ok=True)
        blob_dir = root / BLOB_DIR
        blob_dir.mkdir(parents=True, exist_ok=True)
        entries: list[dict[str, Any]] = []

        # 1. 数据库（SQLite 在线备份接口，保证一致性）
        db_dest = dest / "db" / "chartproof.db"
        self.repo.db.backup_to(db_dest)
        entries.append(self._entry("db/chartproof.db", db_dest))

        # 2. 原始文件（按内容增量：内容没变的直接复用 .blobs 中的文件）
        originals = self.paths.originals_dir
        if originals.exists():
            for file in sorted(originals.rglob("*")):
                if not file.is_file():
                    continue
                rel = file.relative_to(self.paths.data_dir).as_posix()
                digest = sha256_file(file)
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                blob = blob_dir / digest
                if not blob.exists():
                    shutil.copy2(file, blob)
                shutil.copy2(blob, target)
                entries.append({"path": rel, "sha256": digest, "size": target.stat().st_size})

        # 3. 用户配置：templates/rules/dictionaries（不含 working、ai、exports 等缓存）
        for name in ("templates", "rules", "dictionaries"):
            directory = self.paths.data_dir / name
            if not directory.exists():
                continue
            for file in sorted(directory.rglob("*")):
                if not file.is_file():
                    continue
                rel = file.relative_to(self.paths.data_dir).as_posix()
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, target)
                entries.append(self._entry(rel, target))

        # 4. 设置快照（不含大模型配置与密钥）
        settings_snapshot = self.settings.without_llm() if self.settings is not None else {}
        settings_path = dest / "config" / "settings.json"
        write_json_atomic(settings_path, settings_snapshot)
        entries.append(self._entry("config/settings.json", settings_path))

        # 5. 清单
        manifest = {
            "format": BACKUP_FORMAT,
            "version": 1,
            "app_version": _app_version(),
            "backup_type": backup_type,
            "created_at": created_at,
            "source_data_dir": str(self.paths.data_dir),
            "excluded": list(EXCLUDED),
            "files": entries,
            "total_bytes": sum(e["size"] for e in entries),
        }
        write_json_atomic(dest / MANIFEST_NAME, manifest)
        return manifest

    @staticmethod
    def _entry(rel: str, file: Path) -> dict[str, Any]:
        return {"path": rel, "sha256": sha256_file(file), "size": file.stat().st_size}

    # ------------------------------------------------------------------ 校验
    def verify(self, backup_dir: str | Path) -> tuple[bool, list[str]]:
        """校验备份集：清单完整、逐文件存在且 SHA-256 一致、数据库可打开且完整。"""
        backup_dir = Path(backup_dir)
        errors: list[str] = []
        manifest_path = backup_dir / MANIFEST_NAME
        if not manifest_path.is_file():
            return False, ["缺少 manifest.json，不是有效的备份集"]
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return False, [f"manifest.json 无法读取：{exc}"]
        if manifest.get("format") != BACKUP_FORMAT:
            return False, ["备份格式标识不符"]
        for entry in manifest.get("files", []):
            file = backup_dir / entry["path"]
            if not file.is_file():
                errors.append(f"缺少文件：{entry['path']}")
                continue
            if sha256_file(file) != entry["sha256"]:
                errors.append(f"内容校验不一致：{entry['path']}")
        db_file = backup_dir / "db" / "chartproof.db"
        if db_file.is_file():
            try:
                conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True)
                try:
                    result = conn.execute("PRAGMA integrity_check").fetchone()
                    if not result or result[0] != "ok":
                        errors.append("备份数据库完整性检查未通过")
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                errors.append(f"备份数据库无法打开：{exc}")
        return not errors, errors

    # ------------------------------------------------------------------ 列出与清理份数
    def list_backups(self) -> list[dict[str, Any]]:
        rows = self.repo.list("backup_record", "1=1", order="id DESC", limit=200)
        out: list[dict[str, Any]] = []
        for row in rows:
            path = Path(row["backup_path"])
            exists = path.exists()
            out.append({**row, "exists": exists, "size_label": human_size(row.get("size_bytes")), "type_label": "自动" if row.get("backup_type") == "auto" else "手动"})
        return out

    def prune(self) -> list[str]:
        """按保留份数删除最旧的备份集（只删目录，记录保留；列表里会显示为备份文件缺失）。"""
        ok = [r for r in self.repo.list("backup_record", "status = 'ok'", order="id DESC") if Path(r["backup_path"]).exists()]
        removed: list[str] = []
        keep = self.keep()
        for row in ok[keep:]:
            path = Path(row["backup_path"])
            remove_tree(path)
            removed.append(path.name)
        return removed

    # ------------------------------------------------------------------ 恢复
    def restore(self, backup_dir: str | Path, *, operator: Operator | None = None, auto_backup: bool = True) -> dict[str, Any]:
        backup_dir = Path(backup_dir)
        ok, errors = self.verify(backup_dir)
        if not ok:
            raise BackupError("备份集校验未通过：" + "；".join(errors[:5]))
        db_src = backup_dir / "db" / "chartproof.db"
        if not db_src.is_file():
            raise BackupError("备份集缺少数据库文件")
        auto_info: dict[str, Any] | None = None
        if auto_backup:
            try:
                auto_info = self.backup_now("auto", operator=operator)
            except BackupError:
                auto_info = None  # 恢复前的自动备份失败不阻断恢复（备份记录已留痕）
        manifest = json.loads((backup_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
        data_dir = self.paths.data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        # 先完整复制到数据目录内的暂存区（同盘），确认无误后再切换；任何一步失败都回滚，原数据不受影响
        staging = data_dir / ".restore_tmp"
        rollback = data_dir / ".restore_rollback"
        remove_tree(staging)
        remove_tree(rollback)
        try:
            for name in ("templates", "rules", "dictionaries"):
                src = backup_dir / name
                dst = staging / name
                if src.exists():
                    shutil.copytree(src, dst)
                else:
                    dst.mkdir(parents=True, exist_ok=True)
            src_originals = backup_dir / "originals"
            dst_originals = staging / "originals"
            if src_originals.exists():
                shutil.copytree(src_originals, dst_originals, copy_function=self._copy_readonly)
            else:
                dst_originals.mkdir(parents=True, exist_ok=True)
            staged_db = staging / "db" / "chartproof.db"
            staged_db.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(db_src, staged_db)
            # 关闭数据库连接，让出文件句柄
            self.repo.db.close_current()
            self.repo.db.close_all()
            db_dst = self.paths.db_path
            db_dst.parent.mkdir(parents=True, exist_ok=True)
            rollback.mkdir(parents=True, exist_ok=True)
            tmp_db = db_dst.with_name(db_dst.name + ".restore-tmp")
            moved_dirs: list[tuple[Path, Path | None]] = []
            try:
                for name in ("templates", "rules", "dictionaries", "originals"):
                    dst = data_dir / name
                    old = rollback / name
                    had_old = dst.exists()
                    if had_old:
                        os.replace(dst, old)
                    try:
                        os.replace(staging / name, dst)
                    except Exception:
                        if had_old:
                            os.replace(old, dst)
                        raise
                    moved_dirs.append((dst, old if had_old else None))
                # 旧库与 WAL/SHM 先移到回滚区，再原子替换新库（避免旧日志污染或半写）
                old_db = rollback / "chartproof.db"
                if db_dst.exists():
                    os.replace(db_dst, old_db)
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(db_dst) + suffix)
                    if sidecar.exists():
                        os.replace(sidecar, rollback / (db_dst.name + suffix))
                shutil.copy2(staged_db, tmp_db)
                os.replace(tmp_db, db_dst)
            except Exception:
                # 尽量回滚到恢复前状态（恢复前自动备份也已留痕）
                try:
                    try:
                        tmp_db.unlink(missing_ok=True)
                    except OSError:
                        pass
                    old_db = rollback / "chartproof.db"
                    if old_db.exists():
                        try:
                            db_dst.unlink(missing_ok=True)
                        except OSError:
                            pass
                        os.replace(old_db, db_dst)
                    for suffix in ("-wal", "-shm"):
                        old_side = rollback / (db_dst.name + suffix)
                        cur_side = Path(str(db_dst) + suffix)
                        if cur_side.exists():
                            cur_side.unlink()
                        if old_side.exists():
                            os.replace(old_side, cur_side)
                    for dst, old in reversed(moved_dirs):
                        if dst.exists():
                            remove_tree(dst)
                        if old is not None and old.exists():
                            os.replace(old, dst)
                except Exception:  # noqa: BLE001
                    pass
                raise
        except BackupError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BackupError(f"恢复失败（已尽量保持原数据不变）：{exc}") from exc
        finally:
            remove_tree(staging)
            remove_tree(rollback)
        # 恢复前自动生成的备份集是在旧库之后创建的，恢复后把它的记录补回新库，便于在备份列表里找到
        if auto_info:
            self.repo.insert(
                "backup_record",
                {
                    "backup_type": "auto",
                    "backup_path": auto_info["path"],
                    "started_at": auto_info["created_at"],
                    "finished_at": now_iso(),
                    "size_bytes": auto_info["size_bytes"],
                    "file_count": auto_info["files"],
                    "status": "ok",
                },
            )
        if self.settings is not None:
            self.settings.load()
        self.audit.record(RESTORE_DATA, operator=operator, object_type="backup", object_id=backup_dir.name, detail={"from": str(backup_dir), "files": len(manifest.get("files", [])), "auto_backup": auto_info["path"] if auto_info else None})
        return {"from": str(backup_dir), "files": len(manifest.get("files", [])), "created_at": manifest.get("created_at"), "auto_backup": auto_info["path"] if auto_info else None}

    @staticmethod
    def _copy_readonly(src: str, dst: str) -> str:
        shutil.copy2(src, dst)
        try:
            os.chmod(dst, stat.S_IREAD)
        except OSError:
            pass
        return dst

    # ------------------------------------------------------------------ 自动备份
    def maybe_auto_backup(self, *, on_exit: bool = False) -> dict[str, Any] | None:
        """按设置执行自动备份：daily=每天首次启动一次；on_exit=退出时；off=关闭。"""
        if self.settings is None:
            return None
        mode = str(self.settings.get("backup.mode", "daily"))
        if mode == "off":
            return None
        if mode == "daily":
            if on_exit:
                return None
            today = now_iso()[:10]
            if str(self.settings.get("backup.last_auto") or "") == today:
                return None
            return self.backup_now("auto")
        if mode == "on_exit" and on_exit:
            return self.backup_now("auto")
        return None


# ---------------------------------------------------------------------- 回收站与数据清理
class RetentionService:
    """作废/回收站查看、物理清理、按状态的保留清理（V7 FR-43）。"""

    def __init__(self, repo: Any, paths: AppPaths, cases: Any = None, settings: Any = None):
        self.repo = repo
        self.paths = paths
        self.cases = cases
        self.settings = settings
        self.audit = AuditLog(repo)

    def recycle_cases(self) -> list[dict[str, Any]]:
        rows = self.repo.list("case_group", "is_void = 1", order="updated_at DESC")
        for row in rows:
            row["documents"] = self.repo.count("document", "case_id = ?", (row["id"],))
        return rows

    def void_documents(self) -> list[dict[str, Any]]:
        rows = self.repo.list("document", "is_void = 1", order="updated_at DESC")
        for row in rows:
            case = self.repo.get("case_group", row["case_id"]) if row.get("case_id") else None
            row["case_code"] = case["case_code"] if case else ""
        return rows

    def restore_document(self, document_id: int, *, operator: Operator | None = None) -> None:
        row = self.repo.get("document", document_id)
        if row is None:
            raise KeyError("文书不存在")
        self.repo.update("document", document_id, {"is_void": 0, "updated_at": now_iso()})
        self.audit.record("restore", operator=operator, object_type="document", object_id=document_id, detail={"action": "从回收站恢复文书", "title": row["title"]})

    def purge_document(self, document_id: int, *, operator: Operator | None = None) -> None:
        """物理删除一份文书（调用方须已二次确认）：清结果、页面、文字块、原始文件与工作目录。"""
        row = self.repo.get("document", document_id)
        if row is None:
            return
        with self.repo.db.write() as conn:
            conn.execute("DELETE FROM ocr_block WHERE page_id IN (SELECT id FROM document_page WHERE document_id = ?)", (document_id,))
            for table in ("document_page", "field_value", "issue_action_log", "manual_check_record", "document_source_history"):
                conn.execute(f"DELETE FROM {table} WHERE document_id = ?", (document_id,))
            conn.execute("UPDATE issue SET document_id = NULL, page_id = NULL WHERE document_id = ?", (document_id,))
            conn.execute("UPDATE review_item SET document_id = NULL, page_id = NULL WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM rule_run WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM task WHERE document_id = ?", (document_id,))
            conn.execute("DELETE FROM document WHERE id = ?", (document_id,))
        remove_tree(self.paths.working_document_dir(document_id))
        if row.get("case_id") is not None:
            remove_tree(self.paths.original_document_dir(int(row["case_id"]), document_id))
        self.audit.record(DATA_CLEAN, operator=operator, object_type="document", object_id=document_id, detail={"action": "物理删除文书", "title": row["title"]})

    def purge_recycle(self, *, operator: Operator | None = None) -> dict[str, int]:
        """物理清空回收站中的患者组与文书。"""
        stats = {"cases": 0, "documents": 0}
        for doc in self.void_documents():
            self.purge_document(doc["id"], operator=operator)
            stats["documents"] += 1
        for case in self.recycle_cases():
            (self.cases.purge(case["id"], paths=self.paths, operator=operator) if self.cases is not None else self._purge_case(case["id"], operator=operator))
            stats["cases"] += 1
        return stats

    def _purge_case(self, case_id: int, *, operator: Operator | None = None) -> int:
        from chartproof.services.cases import CaseService

        return CaseService(self.repo).purge(case_id, paths=self.paths, operator=operator)

    def clean_handled(self, months: int, *, include_void: bool = True, operator: Operator | None = None, dry_run: bool = False) -> dict[str, Any]:
        """清理“已处理且超过 N 个月”的文书（及其原始文件）；以及（可选）回收站里的作废文书与患者组。"""
        months = max(1, int(months))
        cutoff = (datetime.now() - timedelta(days=30 * months)).isoformat(timespec="seconds")
        handled = [d for d in self.repo.list("document", "status = 'handled' AND updated_at < ?", (cutoff,))]
        void_docs = self.void_documents() if include_void else []
        void_cases = self.recycle_cases() if include_void else []
        result = {"cutoff": cutoff, "handled_documents": [d["id"] for d in handled], "void_documents": [d["id"] for d in void_docs], "void_cases": [c["id"] for c in void_cases]}
        if dry_run:
            return result
        for doc in handled:
            self.purge_document(doc["id"], operator=operator)
        for doc in void_docs:
            self.purge_document(doc["id"], operator=operator)
        for case in void_cases:
            self._purge_case(case["id"], operator=operator)
        self.audit.record(DATA_CLEAN, operator=operator, object_type="retention", object_id=f"{months}m", detail={"months": months, "documents": len(handled) + len(void_docs), "cases": len(void_cases), "cutoff": cutoff})
        return result

    def maybe_auto_clean(self, *, operator: Operator | None = None) -> dict[str, Any] | None:
        if self.settings is None or not self.settings.get("retention.auto_clean", False):
            return None
        months = int(self.settings.get("retention.months", 24) or 24)
        return self.clean_handled(months, include_void=False, operator=operator)


# ---------------------------------------------------------------------- 数据目录迁移
def migrate_data_dir(old_paths: AppPaths, new_dir: str | Path, *, operator: Operator | None = None, repo: Any = None, settings: Any = None, save_bootstrap: bool = True) -> AppPaths:
    """把数据目录整体迁移到新的本机固定目录，校验数据库完整性，并记录到启动配置。

    迁移完成后当前进程仍用旧路径；界面提示重启软件生效（新目录的 paths 在下次启动读取）。
    """
    new_dir = Path(new_dir)
    if not is_local_fixed_dir(new_dir):
        raise ValueError("数据目录必须位于本机固定磁盘（不能是网络路径）")
    old = old_paths.data_dir.resolve()
    new = new_dir.resolve()
    if new == old:
        raise ValueError("新目录与当前数据目录相同")
    if old in new.parents or new in old.parents:
        raise ValueError("新目录不能与当前数据目录互相包含")
    new.mkdir(parents=True, exist_ok=True)
    # 数据库用在线备份接口写到新目录，保证事务一致
    from chartproof.db.connection import Database

    new_db = Database(new / "db" / "chartproof.db")
    migrated = False
    try:
        if repo is not None:
            repo.db.backup_to(new / "db" / "chartproof.db")
        elif old_paths.db_path.exists():
            shutil.copy2(old_paths.db_path, new / "db" / "chartproof.db")
        if not new_db.integrity_ok():
            raise BackupError("新数据目录的数据库完整性检查未通过，迁移已中止")
        migrated = True
    finally:
        new_db.close_all()
        if not migrated:  # 校验失败时清理写到新目录的半成品数据库文件，避免留下坏库
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(new / "db" / "chartproof.db") + suffix).unlink(missing_ok=True)
                except OSError:
                    pass
    # 其他文件：原始文件、工作副本、用户配置、导出、AI 记录；备份目录、数据库与运行锁不重复搬
    skip = {"db", "backup", ".chartproof.lock", ".restore_tmp", ".restore_rollback"}
    for child in old.iterdir():
        if child.name in skip:
            continue
        target = new / child.name
        if child.is_dir():
            shutil.copytree(child, target, dirs_exist_ok=True)
        elif child.is_file():
            shutil.copy2(child, target)
    # 新数据库对应新的 db 路径；旧 backup 目录保留在原处
    if save_bootstrap:
        save_configured_data_dir(new)
    if repo is not None:
        AuditLog(repo).record("settings_change", operator=operator, object_type="data_dir", object_id=str(new), detail={"action": "迁移数据目录", "from": str(old), "to": str(new)})
    return AppPaths(data_dir=new, install=old_paths.install)


__all__ = ["BACKUP_FORMAT", "EXCLUDED", "MANIFEST_NAME", "BackupError", "BackupService", "RetentionService", "migrate_data_dir"]
