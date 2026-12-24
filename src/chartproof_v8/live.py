"""V8 大模型实时调用状态仓库：供前端轮询展示流式输出、耗时与 token。"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from .util import now_iso

CALL_TYPE_LABELS = {
    "audit": "智能审核",
    "feedback_draft": "反馈纠偏草稿",
    "test": "测试连接",
}


def extract_usage_numbers(usage: Any) -> dict[str, int]:
    """从各家 OpenAI 兼容 usage 结构中提取 prompt/completion/total tokens。"""
    if not isinstance(usage, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    src = usage.get("usage") if isinstance(usage.get("usage"), dict) else usage

    def _num(*keys: str) -> int:
        for key in keys:
            value = src.get(key)
            if isinstance(value, (int, float)):
                return int(value)
        return 0

    prompt = _num("prompt_tokens", "input_tokens")
    completion = _num("completion_tokens", "output_tokens")
    total = _num("total_tokens") or (prompt + completion)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


class AiLiveHub:
    """线程安全的实时调用状态仓库：供网页轮询展示流式输出与耗时/token。"""

    def __init__(self, recent_limit: int = 20):
        self._lock = threading.Lock()
        self._active: dict[int, dict[str, Any]] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=recent_limit)
        self._seq = 0

    def begin(
        self,
        call_id: int,
        *,
        call_type: str,
        label: str = "",
        case_id: int | None = None,
        document_id: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            item = {
                "call_id": call_id,
                "seq": self._seq,
                "call_type": call_type,
                "label": label or CALL_TYPE_LABELS.get(call_type, call_type),
                "provider": "",
                "model": "",
                "text": "",
                "status": "running",
                "started_at": now_iso(),
                "finished_at": None,
                "case_id": case_id,
                "document_id": document_id,
                "usage": None,
                "error": "",
            }
            self._active[call_id] = item
            return dict(item)

    def provider(self, call_id: int, provider_name: str, model: str, *, reset_text: bool = False, error: str | None = None) -> None:
        with self._lock:
            item = self._active.get(call_id)
            if item is None:
                return
            item["provider"] = provider_name
            item["model"] = model
            if reset_text:
                item["text"] = ""
                if not error:
                    item["error"] = ""
            if error:
                item["error"] = f"{provider_name}：{error}"

    def delta(self, call_id: int, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            item = self._active.get(call_id)
            if item is None:
                return
            text = item["text"] + chunk
            if len(text) > 60000:
                # 超长推理输出保留最近片段并标明已省略前文，避免达到上限后实时区不再刷新、看起来像卡死
                text = "…（前面内容已省略，以下为最新输出）\n" + text[-55000:]
            item["text"] = text

    def finish(self, call_id: int, *, status: str, usage: Any = None, error: str = "", text: str | None = None) -> None:
        with self._lock:
            item = self._active.pop(call_id, None)
            if item is None:
                return
            item["status"] = status
            item["finished_at"] = now_iso()
            item["usage"] = extract_usage_numbers(usage) if usage is not None else None
            item["error"] = error or item.get("error") or ""
            if text is not None:
                item["text"] = text[:4000]
            else:
                item["text"] = item["text"][:4000]
            self._seq += 1
            item["seq"] = self._seq
            self._recent.appendleft(item)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            active = [dict(item) for item in sorted(self._active.values(), key=lambda x: x["seq"])]
            recent = [dict(item) for item in self._recent]
            return {"active": active, "recent": recent, "seq": self._seq}

    def clear(self) -> None:
        with self._lock:
            self._active.clear()
            self._recent.clear()


AI_LIVE = AiLiveHub()
