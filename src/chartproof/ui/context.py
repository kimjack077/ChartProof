"""界面运行上下文：装配全部应用服务、任务队列与当前操作人。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Signal

from chartproof.config import AppPaths
from chartproof.db import Database, Repo, migrate
from chartproof.ledger import RuleService
from chartproof.operator import Operator
from chartproof.presets import load_presets, load_templates
from chartproof.services.ai import AiService
from chartproof.services.audit import AuditLog
from chartproof.services.backup import BackupError, BackupService, RetentionService
from chartproof.services.cases import CaseService
from chartproof.services.corrections import CorrectionService
from chartproof.services.dictionaries import DictionaryService
from chartproof.services.documents import DocumentService
from chartproof.services.exports import ExportService
from chartproof.services.pipeline import Proofreader, register_tasks
from chartproof.services.recognize import Recognizer
from chartproof.services.results import ExpectedDocService, IssueService, ManualCheckService, ReviewService
from chartproof.services.settings import Settings
from chartproof.services.staff import OperatorSession, StaffService
from chartproof.services.tasks import TaskQueue
from chartproof.services.templates import TemplateService


class UiBridge(QObject):
    """把后台任务的进度/完成通知转成 Qt 信号（跨线程安全）。"""

    task_updated = Signal(dict)

    def notify(self, task: dict) -> None:
        self.task_updated.emit(dict(task))


class AppContext:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        paths.ensure_dirs()
        self.db = Database(paths.db_path)
        migrate(self.db)
        self.repo = Repo(self.db)
        self.settings = Settings(self.repo)
        self.audit = AuditLog(self.repo)

        self.presets = load_presets(paths.presets_dir)
        self.rules = RuleService(self.repo, paths)
        self.rules.sync_presets(self.presets)
        self.templates = TemplateService(self.repo, paths)
        self.templates.sync_presets(load_templates(paths.presets_dir / "templates"), version=self.presets.pack_version)
        self.dictionaries = DictionaryService(self.repo, paths)
        try:
            self.dictionaries.apply_user_files(self.presets)
        except Exception:  # noqa: BLE001
            pass

        self.cases = CaseService(self.repo)
        self.documents = DocumentService(self.repo, paths, self.settings, self.templates)
        self.issues = IssueService(self.repo)
        self.reviews = ReviewService(self.repo)
        self.checks = ManualCheckService(self.repo, self.rules)
        self.expected = ExpectedDocService(self.repo)
        self.staff = StaffService(self.repo)
        self.session = OperatorSession(self.repo)
        self.corrections = CorrectionService(self.repo)
        self.ai = AiService(self.repo, paths, self.settings)
        self.exports = ExportService(self.repo, paths, self.settings, self.rules)
        self.backup = BackupService(self.repo, paths, self.settings)
        self.retention = RetentionService(self.repo, paths, self.cases, self.settings)

        self.recognizer = Recognizer(self.settings)
        self.proofreader = Proofreader(
            self.repo, paths, self.settings,
            documents=self.documents, templates=self.templates, ledger=self.rules, ai=self.ai, recognizer=self.recognizer,
        )
        self.queue = TaskQueue(self.repo, workers=1)
        register_tasks(self.queue, self.proofreader)
        self.bridge = UiBridge()
        self.queue.add_listener(self.bridge.notify)
        self.operator: Operator = Operator(name="")
        self.startup_notes: list[str] = []
        self._closed = False
        try:
            self.queue.recover()
        except Exception as exc:  # noqa: BLE001
            self.startup_notes.append(f"恢复未完成任务失败：{exc}")

    # ------------------------------------------------------------------ 操作人与启动维护
    def set_operator(self, operator: Operator) -> None:
        self.operator = operator

    def startup_maintenance(self) -> None:
        """启动时的自动备份与自动清理（默认关闭自动清理）。失败只记录，不阻塞使用。"""
        try:
            self.backup.maybe_auto_backup()
        except BackupError as exc:
            self.startup_notes.append(str(exc))
        try:
            self.retention.maybe_auto_clean(operator=self.operator)
        except Exception as exc:  # noqa: BLE001
            self.startup_notes.append(f"自动清理失败：{exc}")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.backup.maybe_auto_backup(on_exit=True)
        except BackupError:
            pass
        try:
            self.queue.shutdown(wait=True)
        finally:
            self.db.close_all()

    def refresh_settings(self) -> None:
        self.settings.load()


def open_context(paths: AppPaths) -> AppContext:
    return AppContext(paths)


def context_info(ctx: AppContext) -> dict[str, Any]:
    return {
        "data_dir": str(ctx.paths.data_dir),
        "presets": len(ctx.presets.rules),
        "mode": ctx.settings.mode_label(),
        "operator": ctx.operator.name,
    }
