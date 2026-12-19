"""路径与运行配置（V7 3.1、FR-38、7.4）。

数据目录默认在本机固定磁盘的独立目录（D:\\ChartProof，没有 D 盘时 C:\\ChartProof），
首次启动可修改；设置中修改时由设置服务负责迁移。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_icon_path() -> Path:
    """程序图标文件（开发环境在包内 assets；打包后在安装/解包目录的 assets 下）。"""
    if is_frozen():
        return install_dir() / "assets" / "chartproof.ico"
    return package_dir() / "assets" / "chartproof.ico"


def install_dir() -> Path:
    """安装目录：预置模型、预置模板/规则/词典所在。

    打包后（PyInstaller）预置文件随包放在解包目录（sys._MEIPASS，或 onedir 下与 exe 同级），
    优先选含 presets 目录的那一层。
    """
    if is_frozen():
        candidates = []
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass))
        candidates.append(Path(sys.executable).resolve().parent)
        for candidate in candidates:
            if (candidate / "presets").is_dir():
                return candidate
        return Path(sys.executable).resolve().parent
    return package_dir().parent.parent


def bootstrap_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ChartProof" / "paths.json"


def default_data_dir() -> Path:
    if Path("D:/").exists():
        return Path("D:/ChartProof")
    return Path("C:/ChartProof")


def load_configured_data_dir() -> Path | None:
    """读取启动配置里记录的数据目录；不存在或无效返回 None。"""
    f = bootstrap_file()
    if not f.exists():
        return None
    try:
        value = json.loads(f.read_text(encoding="utf-8")).get("data_dir")
    except (OSError, ValueError):
        return None
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else None


def save_configured_data_dir(path: str | Path) -> None:
    f = bootstrap_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"data_dir": str(path)}, ensure_ascii=False, indent=2), encoding="utf-8")


def is_local_fixed_dir(path: str | Path) -> bool:
    """粗略判断目录是否在本机固定磁盘上（排除网络路径）。"""
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        return False
    drive = os.path.splitdrive(os.path.abspath(text))[0].upper()
    if not drive:
        return True
    try:
        import ctypes

        drive_letter = drive[0]
        res = ctypes.windll.kernel32.GetDriveTypeW(f"{drive_letter}:\\")
        return res == 3  # DRIVE_FIXED
    except Exception:
        return True


@dataclass(frozen=True)
class AppPaths:
    data_dir: Path
    install: Path

    @staticmethod
    def detect() -> AppPaths:
        data_dir = load_configured_data_dir() or default_data_dir()
        return AppPaths(data_dir=Path(data_dir), install=install_dir())

    # ---- 数据目录 ----
    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "chartproof.db"

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def working_dir(self) -> Path:
        return self.data_dir / "working"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backup"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def ai_dir(self) -> Path:
        return self.data_dir / "ai" / "calls"

    @property
    def config_dir(self) -> Path:
        return self.data_dir / "config"

    @property
    def llm_key_file(self) -> Path:
        return self.config_dir / "llm.key"

    @property
    def user_templates_dir(self) -> Path:
        return self.data_dir / "templates"

    @property
    def user_rules_dir(self) -> Path:
        return self.data_dir / "rules"

    @property
    def user_dictionaries_dir(self) -> Path:
        return self.data_dir / "dictionaries"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    # ---- 安装目录（只读预置）----
    @property
    def presets_dir(self) -> Path:
        return self.install / "presets" if is_frozen() else package_dir() / "presets"

    @property
    def models_dir(self) -> Path:
        return self.install / "models" if is_frozen() else package_dir().parent.parent / "models"

    def ensure_dirs(self) -> None:
        for d in (
            self.db_path.parent,
            self.originals_dir,
            self.working_dir,
            self.backup_dir,
            self.exports_dir,
            self.ai_dir,
            self.config_dir,
            self.user_templates_dir,
            self.user_rules_dir,
            self.user_dictionaries_dir,
            self.logs_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    # ---- 库里的文件路径：数据目录内的一律记相对路径（正斜杠），搬迁数据目录后不用改库 ----
    def rel(self, path: str | Path | None) -> str | None:
        """绝对路径 → 库内记录用的相对路径；数据目录之外的原样返回。"""
        if path is None:
            return None
        full = os.path.abspath(str(path))
        base = os.path.abspath(str(self.data_dir)).rstrip("\\/")
        if os.path.normcase(full).startswith(os.path.normcase(base) + os.sep):
            return Path(os.path.relpath(full, base)).as_posix()
        return str(path)

    def abs(self, value: str | Path | None) -> Path | None:
        """库内记录 → 实际路径。"""
        if value is None or value == "":
            return None
        candidate = Path(str(value))
        return candidate if candidate.is_absolute() else self.data_dir / candidate

    def original_document_dir(self, case_id: int, document_id: int) -> Path:
        return self.originals_dir / str(case_id) / str(document_id)

    def working_document_dir(self, document_id: int) -> Path:
        return self.working_dir / str(document_id)

    def backup_set_dir(self, timestamp: str) -> Path:
        return self.backup_dir / timestamp
