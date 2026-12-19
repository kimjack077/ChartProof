"""仓储层：对数据表的轻量统一访问。

约定：值为 list/dict 的字段必须以 `_json` 结尾，写入时自动 JSON 编码，读取时自动解码；
布尔写入转为整数。读写都不经过本模块之外的手拼 SQL。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from chartproof.db.connection import Database
from chartproof.util import json_dumps, json_loads


class Repo:
    # 没有自增 id 主键的表：表名 -> 主键列
    PRIMARY_KEYS: dict[str, str] = {"app_setting": "key", "problem_type": "no"}

    def __init__(self, db: Database):
        self.db = db

    @classmethod
    def pk(cls, table: str) -> str:
        return cls.PRIMARY_KEYS.get(table, "id")

    # ------------------------------------------------------------------ 编解码
    @staticmethod
    def _encode_value(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (list, dict, tuple)):
            return json_dumps(value)
        if isinstance(value, Path):
            return str(value)
        return value

    @staticmethod
    def _decode_row(table: str, row: sqlite3.Row) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in row.keys():
            value = row[key]
            if key.endswith("_json") and isinstance(value, str):
                out[key] = json_loads(value, default=None)
            else:
                out[key] = value
        return out

    def _read(self, cursor: Iterable[sqlite3.Row], table: str) -> list[dict[str, Any]]:
        return [self._decode_row(table, r) for r in cursor]

    # ------------------------------------------------------------------ 写
    def insert(self, table: str, data: dict[str, Any], conn: sqlite3.Connection | None = None) -> int:
        encoded = {k: self._encode_value(v) for k, v in data.items() if v is not None or k.endswith("_json")}
        columns = ", ".join(encoded)
        marks = ", ".join("?" for _ in encoded)
        sql = f"INSERT INTO {table} ({columns}) VALUES ({marks})"
        values = tuple(encoded.values())
        if conn is not None:
            cur = conn.execute(sql, values)
        else:
            with self.db.write() as c:
                cur = c.execute(sql, values)
        pk = self.pk(table)
        if pk in encoded:
            return encoded[pk]
        return int(cur.lastrowid)

    def insert_many(self, table: str, rows: Sequence[dict[str, Any]]) -> int:
        count = 0
        with self.db.write() as conn:
            for row in rows:
                self.insert(table, row, conn=conn)
                count += 1
        return count

    def update(self, table: str, row_id: int, data: dict[str, Any], conn: sqlite3.Connection | None = None) -> None:
        if not data:
            return
        encoded = {k: self._encode_value(v) for k, v in data.items()}
        assignments = ", ".join(f"{k} = ?" for k in encoded)
        pk = self.pk(table)
        sql = f"UPDATE {table} SET {assignments} WHERE {pk} = ?"
        params = (*encoded.values(), row_id)
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.db.write() as c:
            c.execute(sql, params)

    def update_where(self, table: str, where: str, data: dict[str, Any], params: Sequence[Any] = ()) -> None:
        if not data:
            return
        encoded = {k: self._encode_value(v) for k, v in data.items()}
        assignments = ", ".join(f"{k} = ?" for k in encoded)
        with self.db.write() as conn:
            conn.execute(f"UPDATE {table} SET {assignments} WHERE {where}", (*encoded.values(), *params))

    def delete(self, table: str, row_id: Any, conn: sqlite3.Connection | None = None) -> None:
        sql = f"DELETE FROM {table} WHERE {self.pk(table)} = ?"
        if conn is not None:
            conn.execute(sql, (row_id,))
            return
        with self.db.write() as c:
            c.execute(sql, (row_id,))

    # ------------------------------------------------------------------ 读
    def get(self, table: str, row_id: Any) -> dict[str, Any] | None:
        row = self.db.conn.execute(f"SELECT * FROM {table} WHERE {self.pk(table)} = ?", (row_id,)).fetchone()
        return self._decode_row(table, row) if row else None

    def find(self, table: str, where: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        row = self.db.conn.execute(f"SELECT * FROM {table} WHERE {where}", tuple(params)).fetchone()
        return self._decode_row(table, row) if row else None

    def list(
        self,
        table: str,
        where: str = "1=1",
        params: Sequence[Any] = (),
        order: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = f"SELECT * FROM {table} WHERE {where}"
        if order:
            sql += f" ORDER BY {order}"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        if offset is not None:
            sql += f" OFFSET {int(offset)}"
        return self._read(self.db.conn.execute(sql, tuple(params)).fetchall(), table)

    def count(self, table: str, where: str = "1=1", params: Sequence[Any] = ()) -> int:
        row = self.db.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", tuple(params)).fetchone()
        return int(row[0])

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.conn.execute(sql, tuple(params)).fetchall()]

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.db.conn.execute(sql, tuple(params)).fetchone()
        return row[0] if row else None
