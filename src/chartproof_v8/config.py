"""V8 运行配置与数据目录。

默认数据目录：D:\\ChartProof\\v8（无 D 盘时 C:\\ChartProof\\v8），可用环境变量
CHART_PROOF_V8_DATA_DIR 或 --data-dir 覆盖。
内置云端默认模型清单为包内 llm_defaults.json（不含任何密钥）；用户可在页面中修改
模型清单与填写 API Key：
- 模型清单：<数据目录>/config/llm_defaults.json（自定义时保存，留空则使用内置默认云端模型）
- API Key：<数据目录>/config/llm.key（同时兼容 <数据目录父目录>/config/llm.key 与环境变量）
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LLM_DEFAULTS = Path(__file__).resolve().parent / "llm_defaults.json"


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
    def detect(data_dir: str | Path | None = None) -> V8Paths:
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


def _read_provider_file(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    out: list[dict[str, Any]] = []
    for p in data.get("providers", []):
        if not isinstance(p, dict):
            continue
        base_url = str(p.get("base_url") or "").strip().rstrip("/")
        model = str(p.get("model") or "").strip()
        if not base_url or not model:
            continue
        out.append({**p, "base_url": base_url, "model": model})
    return out


def _custom_provider_file(paths: V8Paths) -> Path:
    return paths.config_dir / "llm_defaults.json"


def _env_provider_file() -> Path | None:
    env_path = (os.environ.get("CHART_PROOF_V8_LLM_DEFAULTS") or "").strip()
    return Path(env_path) if env_path else None


def load_llm_defaults(paths: V8Paths | None = None) -> list[dict[str, Any]]:
    """读取模型接口清单（仅接口地址/模型名；密钥另取）。

    查找顺序：<数据目录>/config/llm_defaults.json → 环境变量 CHART_PROOF_V8_LLM_DEFAULTS
    → 包内默认云端清单 src/chartproof_v8/llm_defaults.json。
    """
    candidates: list[Path] = []
    if paths is not None:
        candidates.append(_custom_provider_file(paths))
    env_path = _env_provider_file()
    if env_path is not None:
        candidates.append(env_path)
    candidates.append(DEFAULT_LLM_DEFAULTS)
    for path in candidates:
        providers = _read_provider_file(path)
        if providers:
            return providers
    return []


def provider_config_source(paths: V8Paths | None = None) -> str:
    if paths is not None and _read_provider_file(_custom_provider_file(paths)):
        return "custom"
    env_path = _env_provider_file()
    if env_path is not None and _read_provider_file(env_path):
        return "env"
    return "default"


def load_key_overrides(paths: V8Paths) -> dict[str, str]:
    out: dict[str, str] = {}
    candidates = [
        paths.config_dir / "llm.key",
        paths.data_dir.parent / "config" / "llm.key",
        ROOT / "config" / "llm.key",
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
                if isinstance(key, str) and key not in out:
                    # 空字符串表示本机明确清空该密钥，可屏蔽后续上级配置文件中的同名密钥
                    out[key] = value.strip() if isinstance(value, str) else ""
    env_key = (os.environ.get("CHART_PROOF_LLM_KEY") or "").strip()
    if env_key:
        out["primary"] = env_key
    return out


def provider_configs(paths: V8Paths) -> list[dict[str, Any]]:
    """返回全部模型配置及密钥是否已配置（不包含任何密钥明文）。"""
    overrides = load_key_overrides(paths)
    out: list[dict[str, Any]] = []
    for p in load_llm_defaults(paths):
        key = str(p.get("key") or p.get("model") or "primary")
        out.append(
            {
                "key": key,
                "name": str(p.get("name") or p.get("model") or key),
                "base_url": str(p.get("base_url") or ""),
                "model": str(p.get("model") or ""),
                "reasoning_effort": str(p.get("reasoning_effort") or ""),
                "has_key": bool(str(overrides.get(key) or "").strip()),
            }
        )
    return out


def save_provider_configs(paths: V8Paths, providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """保存页面提交的模型清单到本机数据目录 config/llm_defaults.json（不含密钥）。"""
    if not isinstance(providers, list):
        raise ValueError("模型配置格式不正确")
    load_llm_defaults_before = load_llm_defaults(paths)
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(providers):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx + 1} 个模型配置格式不正确")
        base_url = str(item.get("base_url") or "").strip().rstrip("/")
        model = str(item.get("model") or "").strip()
        if not base_url or not model:
            raise ValueError(f"第 {idx + 1} 个模型缺少 Base URL 或模型 ID")
        if not re.match(r"^https?://", base_url, re.IGNORECASE):
            raise ValueError(f"第 {idx + 1} 个模型的 Base URL 必须以 http:// 或 https:// 开头")
        raw_key = str(item.get("key") or "").strip()
        key = re.sub(r"[^A-Za-z0-9_\-]", "-", raw_key).strip("-") or f"model-{idx + 1}"
        candidate = key
        n = 2
        while candidate.lower() in seen:
            candidate = f"{key}-{n}"
            n += 1
        seen.add(candidate.lower())
        name = str(item.get("name") or "").strip() or model
        entry: dict[str, Any] = {"key": candidate, "name": name, "base_url": base_url, "model": model}
        effort = str(item.get("reasoning_effort") or "").strip()
        if effort:
            entry["reasoning_effort"] = effort
        cleaned.append(entry)
    if not cleaned:
        raise ValueError("至少需要保留一个模型配置")
    payload = {
        "format": "chartproof-v8-llm-providers",
        "note": "本机自定义模型配置（由页面保存；不包含任何 API Key）。",
        "providers": cleaned,
    }
    path = _custom_provider_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _clear_changed_provider_keys(paths, load_llm_defaults_before, cleaned)
    return cleaned


def _provider_fingerprint(provider: dict[str, Any]) -> tuple[str, str]:
    return (str(provider.get("base_url") or "").strip().rstrip("/").lower(), str(provider.get("model") or "").strip())


def _clear_changed_provider_keys(paths: V8Paths, old_providers: list[dict[str, Any]], new_providers: list[dict[str, Any]]) -> None:
    """Base URL/模型发生变化时清除原 key 的本地密钥绑定，避免把旧供应商密钥套用到新供应商。"""
    old_by_key = {str(p.get("key") or "").strip(): _provider_fingerprint(p) for p in old_providers if str(p.get("key") or "").strip()}
    new_by_key = {str(p.get("key") or "").strip(): _provider_fingerprint(p) for p in new_providers if str(p.get("key") or "").strip()}
    key_path = paths.config_dir / "llm.key"
    existing: dict[str, Any] = {}
    if key_path.is_file():
        try:
            loaded = json.loads(key_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    cleared = False
    for key, old_fp in old_by_key.items():
        new_fp = new_by_key.get(key)
        if new_fp is not None and new_fp != old_fp:
            existing[key] = ""
            cleared = True
    if cleared:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def reset_provider_configs(paths: V8Paths) -> list[dict[str, Any]]:
    """删除本机自定义模型清单，恢复内置默认云端模型列表。"""
    path = _custom_provider_file(paths)
    old_providers = load_llm_defaults(paths)
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise ValueError(f"无法删除本机模型配置文件：{exc}") from exc
    new_providers = load_llm_defaults(paths)
    _clear_changed_provider_keys(paths, old_providers, new_providers)
    return new_providers


def save_api_keys(paths: V8Paths, updates: dict[str, str] | None = None, clear: list[str] | None = None) -> None:
    """把用户填写的 API Key 保存到本机数据目录 config/llm.key；不写入数据库与日志。"""
    path = paths.config_dir / "llm.key"
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                existing = data
        except (OSError, ValueError):
            existing = {}
    for key in clear or []:
        k = str(key or "").strip()
        if k:
            existing[k] = ""
    for key, value in (updates or {}).items():
        k = str(key or "").strip()
        v = str(value or "").strip()
        if k and v:
            existing[k] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def build_providers(paths: V8Paths) -> list[dict[str, Any]]:
    overrides = load_key_overrides(paths)
    out: list[dict[str, Any]] = []
    for p in load_llm_defaults(paths):
        key = str(p.get("key") or p.get("model") or "primary")
        api_key = str(overrides.get(key) or "").strip()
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
    "settings_version": 3,
    "llm_enabled": True,
    "timeout": 120,
    "mask": True,
    "shift_dates": True,
    "max_tokens": 131072,
}


def load_settings(paths: V8Paths) -> dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    if paths.settings_file.is_file():
        try:
            stored = json.loads(paths.settings_file.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                try:
                    stored_version = int(stored.get("settings_version") or 0)
                except (TypeError, ValueError):
                    stored_version = 0
                try:
                    legacy_tokens = int(stored.get("max_tokens") or 0)
                except (TypeError, ValueError):
                    legacy_tokens = 0
                # 历史默认值升级：无版本号的旧版默认 6000、v2 默认 32768，在 v3 统一升级为 131072；
                # v3 已保存的用户自定义值（包括刻意调小）按用户值保留
                if stored_version < 3:
                    legacy_threshold = 6000 if stored_version == 0 else 32768
                    if legacy_tokens <= legacy_threshold:
                        stored = {k: v for k, v in stored.items() if k != "max_tokens"}
                data.update(stored)
                data["settings_version"] = max(3, stored_version)
        except (OSError, ValueError):
            pass
    return data


def save_settings(paths: V8Paths, changes: dict[str, Any]) -> dict[str, Any]:
    data = load_settings(paths)
    data.update(changes)
    data["settings_version"] = 3
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data
