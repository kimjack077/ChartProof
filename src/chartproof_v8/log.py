"""V8 运行日志：按数据目录写入 logs/v8.log，记录接口错误、模型调用失败与审核异常。"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from .config import V8Paths

_LOGGERS: dict[str, logging.Logger] = {}


def get_logger(paths: V8Paths) -> logging.Logger:
    key = str(paths.logs_dir)
    if key in _LOGGERS:
        return _LOGGERS[key]
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("chartproof_v8." + str(abs(hash(key))))
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(Path(paths.logs_dir) / "v8.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    _LOGGERS[key] = logger
    return logger


def log_info(paths: V8Paths, message: str) -> None:
    try:
        get_logger(paths).info(message)
    except Exception:  # noqa: BLE001
        pass


def log_warning(paths: V8Paths, message: str) -> None:
    try:
        get_logger(paths).warning(message)
    except Exception:  # noqa: BLE001
        pass


def log_error(paths: V8Paths, message: str, exc: BaseException | None = None) -> None:
    try:
        logger = get_logger(paths)
        if exc is not None:
            logger.error("%s | %s: %s\n%s", message, type(exc).__name__, exc, "".join(traceback.format_exception(exc)))
        else:
            logger.error("%s", message)
    except Exception:  # noqa: BLE001
        pass


def recent_log_lines(paths: V8Paths, lines: int = 200) -> list[str]:
    path = paths.logs_dir / "v8.log"
    if not path.is_file():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return content[-max(1, min(2000, int(lines))) :]
