"""结构版本迁移（V7 FR-38、8.7）。"""

from __future__ import annotations

import sqlite3

from chartproof.db.connection import Database
from chartproof.db.schema import MIGRATIONS
from chartproof.util import now_iso


def _statements(script: str) -> list[str]:
    out: list[str] = []
    for raw in script.split(";"):
        text = raw.strip()
        if text:
            out.append(text)
    return out


def current_version(db: Database) -> int:
    row = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if not row:
        return 0
    value = db.conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    return int(value or 0)


def migrate(db: Database) -> list[int]:
    """应用未执行过的迁移，返回本次应用的版本号列表。"""
    applied: list[int] = []
    with db.write() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        current = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
        for version, script in MIGRATIONS:
            if version <= current:
                continue
            for stmt in _statements(script):
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_version(version, applied_at) VALUES (?, ?)", (version, now_iso())
            )
            applied.append(version)
    return applied


def table_names(db: Database) -> list[str]:
    rows = db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    return [r[0] for r in rows]


def column_names(db: Database, table: str) -> list[str]:
    rows = db.conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [r[1] for r in rows]


def foreign_key_violations(db: Database) -> list[sqlite3.Row]:
    return db.conn.execute("PRAGMA foreign_key_check").fetchall()
