"""任务队列（V7 FR-09、8.4）：识别、校对、备份等耗时任务在后台线程排队执行。

- 界面线程只提交任务和接收通知，不执行识别、渲染或规则计算；
- 并发数可配置（识别默认 1）；任务按提交顺序执行；
- 只能取消尚未开始的任务，不强杀正在执行的页；执行中的任务在页与页之间检查取消请求；
- 任务状态写入数据库，程序重新打开后可继续未完成的任务；
- 单个任务失败不影响队列中的其他任务。
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from chartproof.db.repo import Repo
from chartproof.util import now_iso

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

STATUS_LABELS = {QUEUED: "排队中", RUNNING: "执行中", DONE: "已完成", FAILED: "失败", CANCELLED: "已取消"}


class TaskCancelled(Exception):
    """任务在执行中被请求取消。"""


@dataclass
class Progress:
    """交给任务处理函数的进度报告器。"""

    task_id: int
    queue: TaskQueue = field(repr=False)
    _cancelled: bool = False

    def report(self, fraction: float, message: str = "") -> None:
        self.queue._progress(self.task_id, fraction, message)

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def check(self) -> None:
        """在可以安全中断的位置调用；已请求取消则抛出 TaskCancelled。"""
        if self._cancelled:
            raise TaskCancelled


Handler = Callable[[dict[str, Any], Progress], Any]
Listener = Callable[[dict[str, Any]], None]


class TaskQueue:
    def __init__(self, repo: Repo, *, workers: int = 1):
        self.repo = repo
        self.handlers: dict[str, Handler] = {}
        self.listeners: list[Listener] = []
        self.workers = max(1, int(workers))
        self._queue: deque[int] = deque()
        self._cv = threading.Condition()
        self._running: dict[int, Progress] = {}
        self._threads: list[threading.Thread] = []
        self._stopped = False
        self.active_count = 0

    # ------------------------------------------------------------------ 注册与提交
    def register(self, task_type: str, handler: Handler) -> None:
        self.handlers[task_type] = handler

    def add_listener(self, listener: Listener) -> None:
        self.listeners.append(listener)

    def _notify(self, task: dict[str, Any]) -> None:
        for listener in list(self.listeners):
            try:
                listener(task)
            except Exception:  # noqa: BLE001  监听器出错不影响任务
                pass

    def submit(self, task_type: str, payload: dict[str, Any] | None = None, *, object_type: str | None = None, object_id: int | str | None = None, label: str = "", start: bool = True) -> int:
        if task_type not in self.handlers:
            raise KeyError(f"没有注册的任务类型：{task_type}")
        task_id = self.repo.insert(
            "task",
            {
                "case_id": payload.get("case_id") if payload else None,
                "document_id": payload.get("document_id") if payload else None,
                "task_type": task_type,
                "status": QUEUED,
                "progress": 0,
                "payload_json": payload or {},
                "label": label or None,
                "created_at": now_iso(),
            },
        )
        self._notify(self.get(task_id))
        if start:
            self.enqueue(task_id)
        return task_id

    def enqueue(self, task_id: int) -> None:
        """把已入库的任务放进执行队列并确保工作线程在运行。"""
        with self._cv:
            self._queue.append(task_id)
            self._stopped = False
            while len(self._threads) < self.workers:
                thread = threading.Thread(target=self._worker, name=f"chartproof-task-{len(self._threads)}", daemon=True)
                thread.start()
                self._threads.append(thread)
            self._cv.notify()

    def cancel(self, task_id: int) -> bool:
        """取消任务。尚未开始的直接取消并返回 True；已在执行的只请求其在下一页前停止，返回 False。"""
        with self._cv:
            if task_id in self._queue:
                self._queue.remove(task_id)
                queued = True
            else:
                queued = False
            progress = self._running.get(task_id)
        if queued:
            self._set(task_id, CANCELLED, error_message="已取消（尚未开始）")
            return True
        if progress is not None:
            progress.cancel()
            self.repo.update("task", task_id, {"cancel_requested": 1, "message": "已请求取消，当前页完成后停止"})
            return False
        row = self.repo.get("task", task_id)
        if row and row["status"] == QUEUED:  # 已入库但还没放进执行队列
            self.repo.update("task", task_id, {"status": CANCELLED, "error_message": "已取消（尚未开始）", "finished_at": now_iso()})
            self._notify(self.get(task_id))
            return True
        return False

    def wait(self, task_id: int | None = None, timeout: float | None = None) -> None:
        """等待某个任务（或全部任务）结束，供测试与同步调用使用。"""
        import time

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._cv:
                if task_id is None:
                    idle = not self._queue and not self._running
                else:
                    idle = task_id not in self._queue and task_id not in self._running
                if idle:
                    return
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("等待任务超时")
            time.sleep(0.02)

    # ------------------------------------------------------------------ 查询
    def get(self, task_id: int) -> dict[str, Any]:
        """任务详情：label 为任务名称，message 为进度说明，error_message 为失败原因。"""
        return self.repo.get("task", task_id) or {}

    def list(self, *, status: str | None = None, task_type: str | None = None, object_type: str | None = None, object_id: Any = None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if task_type:
            clauses.append("task_type = ?")
            params.append(task_type)
        if object_type == "document" and object_id is not None:
            clauses.append("document_id = ?")
            params.append(object_id)
        elif object_type == "case" and object_id is not None:
            clauses.append("case_id = ?")
            params.append(object_id)
        return self.repo.list("task", " AND ".join(clauses) or "1=1", params, order="id DESC", limit=limit)

    def recover(self) -> int:
        """程序重新打开时：上次未完成的任务重新排队。返回重新排队的任务数。"""
        resumed = 0
        for row in self.repo.list("task", "status IN ('queued', 'running')"):
            if row["task_type"] not in self.handlers:
                self.repo.update("task", row["id"], {"status": FAILED, "error_message": "程序不支持该任务类型", "finished_at": now_iso()})
                continue
            self.repo.update("task", row["id"], {"status": QUEUED, "progress": 0, "started_at": None, "cancel_requested": 0, "error_message": None, "message": "上次未完成，已重新排队"})
            self.enqueue(row["id"])
            resumed += 1
        return resumed

    def shutdown(self, wait: bool = False) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify_all()
            threads = list(self._threads)
            self._threads = []
        if wait:
            for thread in threads:
                thread.join(timeout=10)

    # ------------------------------------------------------------------ 执行
    def _set(self, task_id: int, status: str, **fields: Any) -> None:
        data: dict[str, Any] = {"status": status, **fields}
        if status == RUNNING:
            data["started_at"] = now_iso()
        elif status in (DONE, FAILED, CANCELLED):
            data["finished_at"] = now_iso()
            if status == DONE:
                data["progress"] = 1.0
        self.repo.update("task", task_id, data)
        self._notify(self.get(task_id))

    def _progress(self, task_id: int, fraction: float, message: str) -> None:
        self.repo.update("task", task_id, {"progress": max(0.0, min(1.0, fraction)), "message": message or None})
        self._notify(self.get(task_id))

    def _worker(self) -> None:
        while True:
            with self._cv:
                while not self._queue and not self._stopped:
                    self._cv.wait(timeout=1.0)
                if self._stopped and not self._queue:
                    return
                task_id = self._queue.popleft()
                progress = Progress(task_id, self)
                self._running[task_id] = progress
            row = self.repo.get("task", task_id)
            if row is None or row["status"] != QUEUED or row["cancel_requested"]:
                with self._cv:
                    self._running.pop(task_id, None)
                continue
            self.active_count += 1
            try:
                self._set(task_id, RUNNING)
                payload = row.get("payload_json") or {}
                if isinstance(payload, str):
                    from chartproof.util import json_loads

                    payload = json_loads(payload, {})
                self.handlers[row["task_type"]](payload, progress)
                if progress.cancelled:
                    self._set(task_id, CANCELLED, error_message="已取消（未开始的页不再处理）")
                else:
                    self._set(task_id, DONE, error_message=None, message="完成")
            except TaskCancelled:
                self._set(task_id, CANCELLED, error_message="已取消（未开始的页不再处理）")
            except Exception as exc:  # noqa: BLE001  单个任务失败不影响队列
                import logging
                import traceback

                logging.getLogger(__name__).error("任务失败 %s\n%s", row.get("task_type"), traceback.format_exc())
                self._set(task_id, FAILED, error_message=f"{type(exc).__name__}: {exc}"[:500])
            finally:
                self.active_count -= 1
                with self._cv:
                    self._running.pop(task_id, None)
                    self._cv.notify_all()


__all__ = ["CANCELLED", "DONE", "FAILED", "Progress", "QUEUED", "RUNNING", "STATUS_LABELS", "TaskCancelled", "TaskQueue"]
