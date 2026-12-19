"""测试夹具：离屏 Qt、临时数据库、仓储。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 测试期间不弹窗；所有 Qt 测试走离屏平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from chartproof.db import Database, Repo, migrate  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _qt_app():
    """整个测试会话共用一个 QApplication（离屏），避免 PDF 导出与 pytest-qt 各自创建 Qt 应用导致退出崩溃。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "db" / "chartproof.db")
    migrate(database)
    yield database
    database.close_all()


@pytest.fixture
def repo(db):
    return Repo(db)
