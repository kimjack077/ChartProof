"""SQLite 连接（V7 7.1、FR-38）。

- 每个线程一个连接；写入经全局锁串行化并使用 IMMEDIATE 事务；
- 写事务可重入（嵌套时只在最外层提交）；
- WAL 模式，读不阻塞写。
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._all: list[sqlite3.Connection] = []
        self._all_lock = threading.Lock()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.DatabaseError:
            pass  # 只读介质等情况退回默认日志模式
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 30000")
        with self._all_lock:
            self._all.append(conn)
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open()
            self._local.conn = conn
        return conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """写事务。同一线程内可嵌套，只有最外层负责 BEGIN/COMMIT。"""
        conn = self.conn
        with self._write_lock:
            depth = getattr(self._local, "depth", 0)
            if depth > 0:
                self._local.depth = depth + 1
                try:
                    yield conn
                finally:
                    self._local.depth -= 1
                return
            self._local.depth = 1
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._local.depth = 0

    def close_current(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def close_all(self) -> None:
        with self._all_lock:
            for conn in self._all:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._all.clear()

    def backup_to(self, dest: str | Path) -> None:
        """用 SQLite 在线备份接口生成一致性副本：先写临时文件再原子替换，失败不破坏已有目标文件。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.tmp")
        sidecars = [Path(str(tmp) + suffix) for suffix in ("-journal", "-wal", "-shm")]
        cleanup = [tmp, *sidecars]

        def _cleanup() -> None:
            for item in cleanup:
                try:
                    item.unlink(missing_ok=True)
                except OSError:
                    pass

        _cleanup()
        try:
            target = sqlite3.connect(str(tmp))
            try:
                self.conn.backup(target)
            finally:
                target.close()
            os.replace(tmp, dest)
        except BaseException:
            _cleanup()
            raise
        finally:
            for sidecar in sidecars:
                try:
                    sidecar.unlink(missing_ok=True)
                except OSError:
                    pass

    def integrity_ok(self) -> bool:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row and row[0] == "ok")
