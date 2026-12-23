"""V8 运行配置与数据目录。

默认数据目录：D:\\ChartProof\\v8（无 D 盘时 C:\\ChartProof\\v8），可用环境变量
CHART_PROOF_V8_DATA_DIR 或 --data-dir 覆盖。
大模型接口清单复用仓库内开发配置 src/chartproof/llm_defaults.json，密钥读取顺序：
环境变量 CHART_PROOF_LLM_KEY → <数据目录>/config/llm.key → <数据目录父目录>/config/llm.key。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OLD_LLM_DEFAULTS = ROOT / "src" / "chartproof" / "llm_defaults.json"


def default_data_dir() -> Path:
    env = (os.environ.get("CHART_PROOF_V8_DATA_DIR") or "").strip()
    if env:
        return Path(env)
    if Path("D:/").exists():
        return Path("D:/ChartProof/v8")
    return Path("C:/ChartProof/v8")


@dataclass(frozen=True)
class V8Paths:
    data_dir: Path

    @staticmethod
    def detect(data_dir: str | Path | None = None) -> "V8Paths":
        return V8Paths(data_dir=Path(data_dir).expanduser().resolve() if data_dir else default_data_dir())

    @property
    def db_path(self) -> Path:
        return self.data_dir / "v8.db"

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def working_dir(self) -> Path:
        return self.data_dir / "working"

    @property
    def pages_dir(self) -> Path:
        return self.working_dir / "pages"

    @property
    def calls_dir(self) -> Path:
        return self.working_dir / "calls"

    @property
    def skills_dir(self) -> Path:
        return self.data_dir / "skills"

    @property
    def knowledge_dir(self) -> Path:
        return self.data_dir / "knowledge"

    @property
    def versions_dir(self) -> Path:
        return self.data_dir / "versions"

    @property
    def feedback_dir(self) -> Path:
        return self.data_dir / "feedback"

    @property
    def config_dir(self) -> Path:
        return self.data_dir / "config"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.json"

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.db_path.parent,
            self.originals_dir,
            self.working_dir,
            self.pages_dir,
            self.calls_dir,
            self.skills_dir,
            self.knowledge_dir,
            self.versions_dir / "skills",
            self.versions_dir / "knowledge",
            self.feedback_dir,
            self.config_dir,
            self.logs_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def load_llm_defaults(paths: V8Paths | None = None) -> list[dict[str, Any]]:
    """读取本地接口清单（仅接口地址/模型名；密钥另取）。

    查找顺序：<数据目录>/config/llm_defaults.json → 环境变量 CHART_PROOF_V8_LLM_DEFAULTS
    → 仓库开发配置 src/chartproof/llm_defaults.json。
    """
    candidates: list[Path] = []
    if paths is not None:
        candidates.append(paths.config_dir / "llm_defaults.json")
    env_path = (os.environ.get("CHART_PROOF_V8_LLM_DEFAULTS") or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(OLD_LLM_DEFAULTS)
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        providers = [dict(p) for p in data.get("providers", []) if isinstance(p, dict) and p.get("base_url") and p.get("model")]
        if providers:
            return providers
    return []


def load_key_overrides(paths: V8Paths) -> dict[str, str]:
    out: dict[str, str] = {}
    candidates = [
        paths.config_dir / "llm.key",
        paths.data_dir.parent / "config" / "llm.key",
        ROOT / "config" / "llm.key",
        Path("D:/ChartProof/config/llm.key"),
        Path("C:/ChartProof/config/llm.key"),
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, str) and value and key not in out:
                    out[key] = value
    env_key = (os.environ.get("CHART_PROOF_LLM_KEY") or "").strip()
    if env_key:
        out["primary"] = env_key
    return out


def build_providers(paths: V8Paths) -> list[dict[str, Any]]:
    overrides = load_key_overrides(paths)
    out: list[dict[str, Any]] = []
    for p in load_llm_defaults(paths):
        key = str(p.get("key") or p.get("model") or "primary")
        api_key = overrides.get(key, "")
        if not api_key:
            continue
        out.append(
            {
                "key": key,
                "name": str(p.get("name") or p.get("model")),
                "base_url": str(p["base_url"]),
                "model": str(p["model"]),
                "api_key": api_key,
                "reasoning_effort": str(p.get("reasoning_effort") or ""),
            }
        )
    return out


DEFAULT_SETTINGS = {
    "llm_enabled": True,
    "timeout": 120,
    "mask": True,
    "shift_dates": True,
    "max_tokens": 6000,
}


def load_settings(paths: V8Paths) -> dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    if paths.settings_file.is_file():
        try:
            stored = json.loads(paths.settings_file.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                data.update(stored)
        except (OSError, ValueError):
            pass
    return data


def save_settings(paths: V8Paths, changes: dict[str, Any]) -> dict[str, Any]:
    data = load_settings(paths)
    data.update(changes)
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data
