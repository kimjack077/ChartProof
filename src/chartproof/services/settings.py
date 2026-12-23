"""系统设置（V7 FR-39、FR-41、FR-51）。

设置保存在数据库 app_setting 表的“settings”键下，按分组.键名访问。
真实样本到位前使用的阈值标为“临时值”，界面须提示。大模型接口密钥不在这里：
它保存在数据目录的独立文件 config/llm.key，不写库、不写日志、不进备份和导出。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from chartproof.db.repo import Repo
from chartproof.operator import Operator
from chartproof.services.audit import LLM_TOGGLE, SETTINGS_CHANGE, AuditLog
from chartproof.util import now_iso

SETTING_KEY = "settings"

DEFAULTS: dict[str, Any] = {
    "import": {"max_file_mb": 200, "min_short_side": 800},
    "ocr": {
        "backend": "rapidocr",
        "concurrency": 1,
        "deskew": True,
        "crop_borders": True,
        "enhance": True,
        "dpi_text_page": 150,
        "dpi_ocr": 200,
        "max_side": 2600,
        "model_paths": {},
        "verify_text_layer": False,
    },
    "quality": {
        "default_min_confidence": 0.85,
        "page_min_blocks": 5,
        "page_min_mean_confidence": 0.6,
        "min_blur": 60.0,
        "page_number_check": True,
    },
    "backup": {"mode": "daily", "keep": 7, "location": "", "last_auto": ""},
    "print": {"show_name": True, "show_inpatient_no": True, "show_bed_no": True, "orientation": "portrait"},
    "llm": {
        "enabled": False,
        "base_url": "",
        "text_model": "",
        "vision_model": "",
        "timeout": 60,
        "concurrency": 1,
        "mask": True,
        "auto_multimodal": False,
        "acknowledged_by": "",
        "acknowledged_at": "",
        "enabled_by": "",
        "enabled_at": "",
    },
    "operator": {"last_staff_id": None},
    "retention": {"auto_clean": False, "months": 24},
    "rules": {"recheck_profile_rules": True},
}

# 真实样本到位前的临时值（界面标注“临时值”，实测后由双方书面确认）
TEMPORARY_KEYS = {
    "quality.default_min_confidence",
    "quality.page_min_blocks",
    "quality.page_min_mean_confidence",
    "quality.min_blur",
    "import.min_short_side",
}

SETTING_LABELS = {
    "import.max_file_mb": "单文件大小上限（MB）",
    "import.min_short_side": "图片短边下限（像素）",
    "ocr.backend": "识别引擎",
    "ocr.concurrency": "识别并发数",
    "ocr.deskew": "识别前去歪斜",
    "ocr.crop_borders": "识别前裁边",
    "ocr.enhance": "识别前增强",
    "ocr.dpi_text_page": "文本型页面预览分辨率（DPI）",
    "ocr.dpi_ocr": "识别用分辨率（DPI）",
    "ocr.max_side": "照片处理最长边（像素）",
    "ocr.model_paths": "识别模型路径（留空用随包模型）",
    "ocr.verify_text_layer": "文字层 PDF 首页抽样核对（会额外调用一次 OCR）",
    "quality.default_min_confidence": "字段置信度门槛",
    "quality.page_min_blocks": "每页最少文字块数",
    "quality.page_min_mean_confidence": "每页平均置信度下限",
    "quality.min_blur": "清晰度下限",
    "quality.page_number_check": "检查页码连续性",
    "backup.mode": "自动备份时机",
    "backup.keep": "备份保留份数",
    "backup.location": "备份位置（留空为数据目录下 backup）",
    "print.show_name": "打印件显示姓名",
    "print.show_inpatient_no": "打印件显示住院号",
    "print.show_bed_no": "打印件显示床号",
    "print.orientation": "打印方向",
    "llm.enabled": "启用大模型辅助",
    "llm.base_url": "接口地址（Base URL）",
    "llm.text_model": "文本模型名称",
    "llm.vision_model": "多模态模型名称",
    "llm.timeout": "单次超时（秒）",
    "llm.concurrency": "并发数",
    "llm.mask": "发送前遮蔽患者标识",
    "llm.auto_multimodal": "导入后自动执行多模态识别",
    "retention.auto_clean": "自动清理",
    "retention.months": "保留月数",
    "rules.recheck_profile_rules": "病例概况修改后自动重跑依赖规则",
}

BACKUP_MODES = {"daily": "每天首次启动备份一次", "on_exit": "退出时备份", "off": "关闭自动备份"}


def _merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class Settings:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.audit = AuditLog(repo)
        self._data: dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        row = self.repo.find("app_setting", "key = ?", (SETTING_KEY,))
        stored = (row or {}).get("value_json")
        self._data = _merge(DEFAULTS, stored if isinstance(stored, dict) else {})

    # ------------------------------------------------------------------ 读写
    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return copy.deepcopy(node)

    def section(self, name: str) -> dict[str, Any]:
        return copy.deepcopy(self._data.get(name, {}))

    def all(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def is_temporary(self, path: str) -> bool:
        return path in TEMPORARY_KEYS

    @staticmethod
    def label(path: str) -> str:
        return SETTING_LABELS.get(path, path)

    def update(self, changes: Mapping[str, Any], *, operator: Operator | None = None) -> list[str]:
        """修改设置并记入操作日志。返回实际发生变化的键。"""
        changed: list[str] = []
        llm_changed = False
        for path, value in changes.items():
            if self.get(path, object()) == value:
                continue
            node = self._data
            parts = path.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = copy.deepcopy(value)
            changed.append(path)
            llm_changed = llm_changed or path.startswith("llm.")
        if changed:
            self._save()
        if operator is not None and operator.is_set:
            detail = {"changed": [self.label(p) for p in changed]}
            if llm_changed:
                detail["llm"] = {p.removeprefix("llm."): self.get(p) for p in changed if p.startswith("llm.")}
                self.audit.record(LLM_TOGGLE, operator=operator, object_type="settings", detail=detail)
            if [p for p in changed if not p.startswith("llm.")]:
                self.audit.record(SETTINGS_CHANGE, operator=operator, object_type="settings", detail=detail)
        return changed

    def _save(self) -> None:
        payload = {"value_json": self._data, "updated_at": now_iso()}
        if self.repo.find("app_setting", "key = ?", (SETTING_KEY,)):
            self.repo.update("app_setting", SETTING_KEY, payload)
        else:
            self.repo.insert("app_setting", {"key": SETTING_KEY, **payload})

    def without_llm(self) -> dict[str, Any]:
        """用于备份、导出、诊断的设置副本：不含大模型配置。"""
        data = self.all()
        data.pop("llm", None)
        return data

    # ---- 常用项的快捷访问 ----
    @property
    def llm_enabled(self) -> bool:
        return bool(self.get("llm.enabled"))

    def mode_label(self) -> str:
        return "大模型辅助已开启" if self.llm_enabled else "离线模式"


__all__ = ["BACKUP_MODES", "DEFAULTS", "SETTING_LABELS", "TEMPORARY_KEYS", "Settings"]
