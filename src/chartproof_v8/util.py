"""V8 基础工具：时间与安全文件名。"""

from __future__ import annotations

import re
from datetime import datetime

_UNSAFE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def now_iso() -> str:
    """本机时间，ISO 8601，秒级。"""
    return datetime.now().isoformat(timespec="seconds")


def safe_filename(name: str, max_len: int = 120, fallback: str = "unnamed") -> str:
    """去掉文件名里的非法字符并限长。"""
    cleaned = _UNSAFE.sub("_", (name or "").strip()).strip(" .")
    return (cleaned or fallback)[:max_len]
