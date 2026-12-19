"""通用工具：时间、用户、哈希、JSON 读写、文件名。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def now_iso() -> str:
    """本机时间，ISO 8601，秒级（V7 7.1）。"""
    return datetime.now().isoformat(timespec="seconds")


def windows_user() -> str:
    """Windows 登录用户名（含域时为 域\\用户）。"""
    name = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    return f"{domain}\\{name}" if domain and name else name


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def remove_tree(path: str | Path) -> None:
    """删除整个目录，包括被设为只读的原始文件（Windows 上只读文件无法被 rmtree 删除）。"""
    target = Path(path)
    if not target.exists():
        return
    for root, _dirs, files in os.walk(target):
        for name in files:
            try:
                os.chmod(os.path.join(root, name), stat.S_IWRITE)
            except OSError:
                pass
    shutil.rmtree(target, ignore_errors=True)


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=False, default=str)


def json_loads(text: str | None, default: Any = None) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def write_json_atomic(path: str | Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str | Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


_UNSAFE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def safe_filename(name: str, max_len: int = 120, fallback: str = "unnamed") -> str:
    """去掉文件名里的非法字符并限长。"""
    cleaned = _UNSAFE.sub("_", (name or "").strip()).strip(" .")
    return (cleaned or fallback)[:max_len]


def to_bool(value: Any) -> bool | None:
    """SQLite 整数、字符串、布尔统一转 bool；None 保持 None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "y", "是"):
            return True
        if low in ("0", "false", "no", "n", "否", ""):
            return False
        return None
    return bool(value)


def human_size(num: int | float | None) -> str:
    num = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
