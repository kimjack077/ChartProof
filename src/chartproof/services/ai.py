"""大模型辅助（V7 FR-52、9.6）：默认关闭的“AI 提示”通道，数据不出网的默认原则不破坏。

- 开关在设置里（llm.enabled，默认关）。关闭时不初始化任何网络调用，应用保持纯离线；
- 开启后走 OpenAI 兼容的 /chat/completions：内置主模型 SenseNova，备用模型 AMD（DeepSeek）、TokenFuture（DeepSeek），
  也可在设置里改为医院自己的服务（llm.base_url / llm.text_model 覆盖主模型）；
- 发送前遮蔽患者标识（姓名、住院号、床号等 → 占位符），默认开启（llm.mask）；
- 每次调用写 ai_call 留痕（不含密钥）；请求与响应原文存数据目录 ai/calls/；
- 密钥只来自数据目录 config/llm.key（JSON：{"primary": "...", "fallback": "..."}，任一项可省略）或环境变量
  CHART_PROOF_LLM_KEY；安装包与仓库默认不内置任何密钥，密钥不写库、不写日志、不进备份和导出。
- 开发机本地若有可选的 llm_defaults.json，仅取其接口地址/模型名，文件中的 api_key 字段一律忽略。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chartproof.operator import Operator
from chartproof.services.audit import AI_CALL, AuditLog
from chartproof.util import json_loads, now_iso, write_json_atomic

log = logging.getLogger(__name__)

CALL_TYPE_LABELS = {
    "multimodal": "多模态识别",
    "semantic": "语义检查",
    "semantic_rag": "跨文书语义审核",
    "ai_hint": "AI 提示",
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
    """线程安全的实时调用状态仓库：供网页版/桌面版轮询展示流式输出与耗时/token。"""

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
                item["text"] = text[:20000]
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


_LOCAL_LLM_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _open_llm_url(request: urllib.request.Request, timeout: float) -> Any:
    """访问本机模型网关时强制直连，避免绕经系统代理。"""
    try:
        host = (urllib.parse.urlsplit(request.full_url).hostname or "").lower()
    except ValueError:
        host = ""
    if host in _LOCAL_LLM_HOSTS:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


class AiError(RuntimeError):
    """模型调用失败（网络、接口、超时）。"""


class AiDisabledError(AiError):
    """大模型辅助未开启（离线模式）。"""


@dataclass
class LlmProvider:
    key: str
    name: str
    base_url: str
    model: str
    api_key: str
    reasoning_effort: str = ""


def builtin_providers() -> list[LlmProvider]:
    """可选的本地接口地址/模型名清单（不读取也不使用其中的 api_key；安装包默认不包含该文件）。"""
    path = Path(__file__).resolve().parents[1] / "llm_defaults.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[LlmProvider] = []
    for p in data.get("providers", []):
        if p.get("base_url") and p.get("model"):
            out.append(
                LlmProvider(
                    p.get("key", p["model"]),
                    p.get("name", p["model"]),
                    p["base_url"],
                    p["model"],
                    "",
                    str(p.get("reasoning_effort") or ""),
                )
            )
    return out


def load_key_overrides(paths: Any) -> dict[str, str]:
    """读数据目录 config/llm.key（JSON：{"primary": "...", "fallback": "..."}）及环境变量 CHART_PROOF_LLM_KEY。"""
    out: dict[str, str] = {}
    f = getattr(paths, "llm_key_file", None)
    if f is not None and Path(f).exists():
        try:
            data = json_loads(Path(f).read_text(encoding="utf-8"), {})
        except OSError:
            data = {}
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if isinstance(v, str) and v})
    env_key = (os.environ.get("CHART_PROOF_LLM_KEY") or "").strip()
    if env_key:
        out["primary"] = env_key
    return out


def _mask_label(text: str, value: str, label: str) -> str:
    if not value or len(value) < 2 or value not in text:
        return text
    return text.replace(value, f"【{label}】")


class AiService:
    def __init__(self, repo: Any, paths: Any, settings: Any):
        self.repo = repo
        self.paths = paths
        self.settings = settings

    # ------------------------------------------------------------------ 开关与配置
    @property
    def enabled(self) -> bool:
        return bool(self.settings.llm_enabled) if self.settings is not None else False

    def providers(self) -> list[LlmProvider]:
        """生效的模型列表：自定义接口（base_url+text_model）优先，密钥只取本机 config/llm.key 或环境变量。"""
        overrides = load_key_overrides(self.paths)
        custom_base = str(self.settings.get("llm.base_url") or "").strip() if self.settings is not None else ""
        custom_model = str(self.settings.get("llm.text_model") or "").strip() if self.settings is not None else ""
        custom = bool(custom_base and custom_model)
        providers = builtin_providers()
        if custom:
            primary = LlmProvider("primary", "自定义服务", custom_base, custom_model, "")
            providers = [primary, *[p for p in providers if p.key != "primary"]]
        out: list[LlmProvider] = []
        for p in providers:
            key = overrides.get(p.key, "")
            # 自定义院内部署接口允许无密钥；其余内置地址必须由用户本机提供密钥
            if key or (custom and p.key == "primary"):
                out.append(LlmProvider(p.key, p.name, p.base_url, p.model, key))
        return out

    def status(self) -> str:
        if not self.enabled:
            return "大模型辅助未开启（离线模式）"
        names = "、".join(p.name for p in self.providers()) or "未配置可用模型"
        return f"大模型辅助已开启（{names}）"

    # ------------------------------------------------------------------ 遮蔽
    def mask(self, text: str, identities: list[dict[str, Any]] | None = None) -> tuple[str, bool]:
        """遮蔽患者标识。返回 (遮蔽后的文本, 是否有替换)。"""
        if self.settings is not None and not self.settings.get("llm.mask", True):
            return text, False
        masked = text or ""
        changed = False
        seen: set[str] = set()
        for i, identity in enumerate(identities or [], start=1):
            for field, label in (("patient_name", f"患者{i}姓名"), ("inpatient_no", f"患者{i}住院号"), ("bed_no", f"患者{i}床号")):
                value = str(identity.get(field) or "").strip()
                if value and value not in seen:
                    seen.add(value)
                    new = _mask_label(masked, value, label)
                    changed = changed or new != masked
                    masked = new
        masked = re.sub(r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])", "【身份证号】", masked)  # 身份证号一律遮蔽（汉字紧邻也算命中）
        changed = changed or masked != (text or "")
        return masked, changed

    # ------------------------------------------------------------------ 调用
    def complete(
        self,
        prompt: str,
        *,
        call_type: str = "ai_hint",
        system: str | None = None,
        case_id: int | None = None,
        document_id: int | None = None,
        rule_no: str | None = None,
        identities: list[dict[str, Any]] | None = None,
        operator: Operator | None = None,
        max_tokens: int = 800,
        already_masked: bool = False,
        on_delta: Callable[[str], None] | None = None,
        label: str | None = None,
    ) -> dict[str, Any]:
        """调用大模型（自动遮蔽、流式输出、逐个尝试主/备模型、留痕）。返回 {text, provider, model, masked, call_id, usage}。"""
        if not self.enabled:
            raise AiDisabledError("大模型辅助未开启（离线模式）。如需 AI 提示，请在“设置 → 大模型”中开启")
        providers = self.providers()
        if not providers:
            raise AiError("没有可用的模型配置")
        masked, changed = self.mask(prompt, identities)
        changed = changed or already_masked
        timeout = int(self.settings.get("llm.timeout", 60)) if self.settings is not None else 60
        call_id = self._record_call(
            call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model="", masked=changed, status="running", operator=operator
        )
        AI_LIVE.begin(call_id, call_type=call_type, label=label or CALL_TYPE_LABELS.get(call_type, call_type), case_id=case_id, document_id=document_id)
        errors: list[str] = []
        try:
            for idx, provider in enumerate(providers):
                started = now_iso()
                AI_LIVE.provider(call_id, provider.name, provider.model, reset_text=idx > 0)

                def emit(chunk: str) -> None:
                    AI_LIVE.delta(call_id, chunk)
                    if on_delta is not None:
                        try:
                            on_delta(chunk)
                        except Exception:  # noqa: BLE001
                            pass

                try:
                    text, usage = self._post(provider, masked, system=system, timeout=timeout, max_tokens=max_tokens, on_delta=emit)
                except AiError as exc:
                    errors.append(f"{provider.name}：{exc}")
                    AI_LIVE.provider(call_id, provider.name, provider.model, error=str(exc))
                    self._record_call(call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model=provider.model, masked=changed, status="failed", error=str(exc), operator=operator, started=started, call_id=call_id)
                    continue
                path = self._save_transcript(call_id, provider, masked, text, usage)
                self._record_call(
                    call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model=provider.model, masked=changed, status="ok",
                    request_path=str(path), response_json=usage, usage_json=usage.get("usage") or {}, operator=operator, started=started, call_id=call_id,
                )
                nums = extract_usage_numbers(usage)
                AI_LIVE.finish(call_id, status="ok", usage=usage.get("usage") or {}, text=text)
                return {"text": text, "provider": provider.name, "model": provider.model, "masked": changed, "call_id": call_id, "usage": nums}
            raise AiError("所有模型都调用失败：" + "；".join(errors))
        except BaseException as exc:
            AI_LIVE.finish(call_id, status="failed", error=str(exc))
            raise

    def _post(
        self,
        provider: LlmProvider,
        prompt: str,
        *,
        system: str | None,
        timeout: int,
        max_tokens: int,
        on_delta: Callable[[str], None] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        if on_delta is None:
            return self._post_messages(provider, messages, timeout=timeout, max_tokens=max_tokens)
        return self._post_messages(provider, messages, timeout=timeout, max_tokens=max_tokens, on_delta=on_delta)

    def _reasoning_effort(self, provider: LlmProvider) -> str:
        """默认推理强度为 low；SenseNova flash 默认关闭深度思考，避免 max_tokens 全耗在推理上。"""
        if provider.reasoning_effort:
            return "" if provider.reasoning_effort.lower() in ("default", "auto") else provider.reasoning_effort
        if self.settings is not None:
            configured = str(self.settings.get("llm.reasoning_effort") or "").strip()
            if configured:
                return "" if configured.lower() in ("default", "auto") else configured
        model_base = f"{provider.model} {provider.base_url}".lower()
        if "sensenova" in model_base:
            return "none"
        return "low"

    @staticmethod
    def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with _open_llm_url(request, timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:300]
            except OSError:
                pass
            raise AiError(f"接口返回 {exc.code}{('：' + detail) if detail else ''}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AiError(f"网络错误：{exc}") from exc
        except ValueError as exc:
            raise AiError(f"返回内容不是 JSON：{exc}") from exc

    @staticmethod
    def _validate_completion_text(text: str, finish: Any, provider: LlmProvider, max_tokens: int) -> None:
        if finish == "length":
            if not text:
                raise AiError(f"模型输出被截断：max_tokens={max_tokens} 全部耗在推理过程，未返回正文（模型={provider.model}）")
            raise AiError(f"模型输出不完整（finish_reason=length，max_tokens={max_tokens}，模型={provider.model}）")
        if not text:
            raise AiError(f"模型返回了空内容（模型={provider.model}）")

    def _completion_from_body(self, body: dict[str, Any], provider: LlmProvider, max_tokens: int) -> tuple[str, dict[str, Any]]:
        choices = body.get("choices") or []
        if not choices:
            raise AiError("返回里没有回答内容")
        choice = choices[0]
        finish = choice.get("finish_reason")
        text = str((choice.get("message") or {}).get("content") or "").strip()
        self._validate_completion_text(text, finish, provider, max_tokens)
        return text, {"usage": body.get("usage") or {}, "finish_reason": finish}

    def _read_stream(
        self,
        url: str,
        payload_obj: dict[str, Any],
        headers: dict[str, str],
        timeout: int,
        on_delta: Callable[[str], None],
        provider: LlmProvider,
        max_tokens: int,
    ) -> tuple[str, dict[str, Any]]:
        data = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        parts: list[str] = []
        usage: dict[str, Any] = {}
        finish: Any = None
        reasoning_started = False
        content_started = False

        def _emit(text_piece: str) -> None:
            try:
                on_delta(text_piece)
            except Exception:  # noqa: BLE001
                pass

        try:
            with _open_llm_url(request, timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "ignore").strip()
                    if not line or line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        chunk_text = line[5:].strip()
                    elif line.startswith("{"):
                        chunk_text = line
                    else:
                        continue
                    if chunk_text == "[DONE]":
                        break
                    try:
                        obj = json.loads(chunk_text)
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and obj.get("error"):
                        raise AiError(f"接口返回错误：{json.dumps(obj.get('error'), ensure_ascii=False)[:240]}")
                    if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
                        usage = obj["usage"]
                    for choice in (obj.get("choices") or []) if isinstance(obj, dict) else []:
                        if choice.get("finish_reason"):
                            finish = choice.get("finish_reason")
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                        if reasoning:
                            reasoning_piece = reasoning if isinstance(reasoning, str) else str(reasoning)
                            if not reasoning_started:
                                reasoning_started = True
                                _emit("【深度思考】\n")
                            _emit(reasoning_piece)
                        piece = delta.get("content")
                        if piece is None and not reasoning:
                            message = choice.get("message") or {}
                            piece = message.get("content")
                        if piece:
                            text_piece = piece if isinstance(piece, str) else str(piece)
                            if reasoning_started and not content_started:
                                content_started = True
                                _emit("\n\n【正式输出】\n")
                            parts.append(text_piece)
                            _emit(text_piece)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:300]
            except OSError:
                pass
            raise AiError(f"接口返回 {exc.code}{('：' + detail) if detail else ''}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AiError(f"网络错误：{exc}") from exc
        text = "".join(parts).strip()
        self._validate_completion_text(text, finish, provider, max_tokens)
        return text, {"usage": usage, "finish_reason": finish}

    def _post_messages(
        self,
        provider: LlmProvider,
        messages: list[dict[str, Any]],
        *,
        timeout: int,
        max_tokens: int,
        on_delta: Callable[[str], None] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        base_payload: dict[str, Any] = {"model": provider.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.2}
        effort = self._reasoning_effort(provider)
        if effort:
            base_payload["reasoning_effort"] = effort
        url = provider.base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        if on_delta is not None:
            stream_payload = {**base_payload, "stream": True, "stream_options": {"include_usage": True}}
            try:
                return self._read_stream(url, stream_payload, headers, timeout, on_delta, provider, max_tokens)
            except AiError as exc:
                msg = str(exc)
                # 兼容不认识 reasoning_effort 参数的院内兼容接口：去掉该参数重试一次
                if "reasoning_effort" in stream_payload and "400" in msg and "reasoning_effort" in msg.lower():
                    stream_payload.pop("reasoning_effort", None)
                    base_payload.pop("reasoning_effort", None)
                    return self._read_stream(url, stream_payload, headers, timeout, on_delta, provider, max_tokens)
                # 兼容不支持 stream_options 的接口
                if "400" in msg and "stream_options" in msg.lower():
                    stream_payload = {k: v for k, v in stream_payload.items() if k != "stream_options"}
                    return self._read_stream(url, stream_payload, headers, timeout, on_delta, provider, max_tokens)
                # 兼容完全不支持流式的接口：退回一次性返回，再把全文发给界面
                if "400" in msg and "stream" in msg.lower():
                    body = self._post_json(url, base_payload, headers, timeout)
                    text, info = self._completion_from_body(body, provider, max_tokens)
                    try:
                        on_delta(text)
                    except Exception:  # noqa: BLE001
                        pass
                    return text, info
                raise
        try:
            body = self._post_json(url, base_payload, headers, timeout)
        except AiError as exc:
            # 兼容不认识 reasoning_effort 参数的院内兼容接口：去掉该参数重试一次
            if "reasoning_effort" in base_payload and "400" in str(exc) and "reasoning_effort" in str(exc).lower():
                base_payload.pop("reasoning_effort", None)
                body = self._post_json(url, base_payload, headers, timeout)
            else:
                raise
        return self._completion_from_body(body, provider, max_tokens)

    # ------------------------------------------------------------------ 留痕
    def _record_call(
        self,
        *,
        call_type: str,
        case_id: int | None,
        document_id: int | None,
        rule_no: str | None,
        model: str,
        masked: bool,
        status: str,
        operator: Operator | None = None,
        error: str | None = None,
        request_path: str | None = None,
        response_json: Any = None,
        usage_json: Any = None,
        started: str | None = None,
        finished_at: str | None = None,
        call_id: int | None = None,
    ) -> int:
        finished = finished_at or (now_iso() if status in ("ok", "failed") else None)
        data = {
            "operator": operator.name if operator and operator.is_set else None,
            "case_id": case_id,
            "document_id": document_id,
            "call_type": call_type,
            "rule_no": rule_no,
            "model": model or None,
            "masked": int(masked),
            "request_path": request_path,
            "response_json": response_json,
            "usage_json": usage_json,
            "status": status,
            "error_message": error,
            "started_at": started or now_iso(),
            "finished_at": finished,
        }
        if call_id is not None:
            self.repo.update("ai_call", call_id, data)
            result_id = call_id
        else:
            result_id = self.repo.insert("ai_call", data)
        if status in ("ok", "failed"):
            case_code = (self.repo.get("case_group", case_id) or {}).get("case_code") if case_id else None
            doc_title = (self.repo.get("document", document_id) or {}).get("title") if document_id else None
            # 日志不记录请求正文、响应正文和密钥，只记录调用要素
            AuditLog(self.repo).record(
                AI_CALL,
                operator=operator,
                object_type="ai_call",
                object_id=result_id,
                detail={"call_type": call_type, "case_code": case_code, "document": doc_title, "rule_no": rule_no, "model": model or "", "masked": bool(masked), "status": status, "error": (error or "")[:200]},
                result="ok" if status == "ok" else "failed",
            )
        return result_id

    # ------------------------------------------------------------------ 测试连接（FR-51）
    def test_connection(self, *, operator: Operator | None = None) -> dict[str, Any]:
        """发送一条不含患者数据的固定测试消息，返回是否连通、模型返回和耗时。"""
        if not self.enabled:
            raise AiDisabledError("大模型辅助未开启（离线模式）。请先在“设置 → 大模型辅助”中开启并确认知情提示")
        started = time.perf_counter()
        try:
            result = self.complete("这是一次连接测试，请只回复“连接正常”。", call_type="test", max_tokens=32, operator=operator, label="测试连接")
        except AiError as exc:
            return {"ok": False, "error": str(exc), "elapsed": round(time.perf_counter() - started, 2)}
        return {"ok": True, "text": result["text"], "model": result["model"], "provider": result["provider"], "call_id": result["call_id"], "elapsed": round(time.perf_counter() - started, 2)}

    # ------------------------------------------------------------------ 多模态识别（FR-52）
    def vision_available(self) -> bool:
        """开关开启且配置了多模态模型名（或内置主模型可当多模态用时由用户显式指定）时才可用。"""
        if not self.enabled or self.settings is None:
            return False
        return bool(str(self.settings.get("llm.vision_model") or "").strip())

    def _vision_provider(self) -> LlmProvider:
        base = self.providers()
        if not base:
            raise AiError("没有可用的模型配置")
        primary = next((p for p in base if p.key == "primary"), base[0])
        model = str(self.settings.get("llm.vision_model") or "").strip() if self.settings is not None else ""
        if not model:
            raise AiError("未配置多模态模型名称，请在“设置 → 大模型辅助”中填写")
        return LlmProvider("vision", f"{primary.name}（多模态）", primary.base_url, model, primary.api_key)

    @staticmethod
    def mask_image(image: Any, boxes: list[list[float]] | None) -> Any:
        """在图片副本上把标识区域涂白（boxes 为归一化 [x1,y1,x2,y2]）。"""
        out = image.copy()
        height, width = out.shape[:2]
        for box in boxes or []:
            x1, y1, x2, y2 = box
            left = max(0, int((min(x1, x2) - 0.01) * width))
            top = max(0, int((min(y1, y2) - 0.01) * height))
            right = min(width, int((max(x1, x2) + 0.01) * width))
            bottom = min(height, int((max(y1, y2) + 0.01) * height))
            if right > left and bottom > top:
                out[top:bottom, left:right] = 255
        return out

    def vision_extract(
        self,
        image: Any,
        *,
        mask_boxes: list[list[float]] | None = None,
        identities: list[dict[str, Any]] | None = None,
        case_id: int | None = None,
        document_id: int | None = None,
        operator: Operator | None = None,
    ) -> dict[str, Any]:
        """多模态识别一页：返回 {blocks:[{text,confidence,bbox}], text, model, call_id, masked}；格式不符抛 AiError。

        发送前按设置做标识遮蔽：默认开启时用 mask_boxes 遮挡识别到的标识区域；没有可遮挡区域则不发图片。
        AI 结果一律标记为未确认，调用方须转复核项。
        """
        if not self.enabled:
            raise AiDisabledError("大模型辅助未开启（离线模式）")
        provider = self._vision_provider()
        mask_on = bool(self.settings.get("llm.mask", True)) if self.settings is not None else True
        if mask_on and not mask_boxes:
            raise AiError("无法定位患者标识区域，按标识遮蔽要求未发送图片；可关闭遮蔽或先人工核对标识位置")
        masked_image = self.mask_image(image, mask_boxes) if mask_on else image
        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover
            raise AiError("缺少图片编码组件") from exc
        pil_image = Image.fromarray(masked_image[:, :, ::-1])  # BGR → RGB
        buffer = io.BytesIO()
        pil_image.save(buffer, format="JPEG", quality=85)
        data_url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        prompt = (
            "请识别这张护理文书页面图片中的全部文字和数字，输出 JSON："
            '{"blocks":[{"text":"识别文字","confidence":0.0,"bbox":[x1,y1,x2,y2]}]}。'
            "bbox 为相对整页宽高的归一化坐标（0~1）。只输出 JSON，不要解释。"
        )
        messages = [
            {"role": "system", "content": "你是护理文书印刷体/手写体识别助手，只输出严格 JSON。"},
            {"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": data_url}}]},
        ]
        timeout = int(self.settings.get("llm.timeout", 60)) if self.settings is not None else 60
        call_id = self._record_call(call_type="multimodal", case_id=case_id, document_id=document_id, rule_no=None, model=provider.model, masked=mask_on, status="running", operator=operator)
        started = now_iso()
        t0 = time.perf_counter()
        try:
            answer, usage = self._post_messages(provider, messages, timeout=timeout, max_tokens=1800)
            blocks = parse_vision_blocks(answer)
        except AiError as exc:
            self._record_call(call_type="multimodal", case_id=case_id, document_id=document_id, rule_no=None, model=provider.model, masked=mask_on, status="failed", error=str(exc), operator=operator, started=started, call_id=call_id)
            raise
        elapsed = round(time.perf_counter() - t0, 2)
        path = self._save_transcript(call_id, provider, prompt + "\n[图片已遮蔽发送]", answer, usage)
        self._record_call(
            call_type="multimodal", case_id=case_id, document_id=document_id, rule_no=None, model=provider.model, masked=mask_on, status="ok",
            request_path=str(path), response_json={"blocks": len(blocks), "usage": usage.get("usage") or {}}, usage_json=usage.get("usage") or {}, operator=operator, started=started, call_id=call_id,
        )
        return {"blocks": blocks, "text": "\n".join(b["text"] for b in blocks), "model": provider.model, "call_id": call_id, "masked": mask_on, "elapsed": elapsed, "usage": usage.get("usage") or {}}

    # ------------------------------------------------------------------ 语义检查（FR-53）
    def semantic_check(
        self,
        rule: Any,
        text: str,
        *,
        identities: list[dict[str, Any]] | None = None,
        case_id: int | None = None,
        document_id: int | None = None,
        document_title: str = "",
        operator: Operator | None = None,
    ) -> dict[str, Any] | None:
        """按规则的检查指令做语义检查；返回校验后的 {verdict, evidence, suggestion, reason, call_id, model}，不合格式返回 None。"""
        if not self.enabled:
            return None
        instruction = getattr(rule, "ai_instruction", "") or getattr(rule, "name", "")
        masked_text, _ = self.mask(text[:6000], identities)
        prompt = (
            f"检查指令：{instruction}\n\n"
            f"以下是一份护理文书“{document_title}”的识别文字（患者标识已遮蔽）：\n{masked_text}\n\n"
            "请按以下固定 JSON 返回，不要输出其他内容："
            '{"verdict":"no_issue|suspected|unknown","evidence":"引用文书原文中的一段文字，未发现问题时可为空","suggestion":"修改建议或需核对的内容","reason":"简要理由"}。'
            "evidence 必须逐字来自上面的文书文字，不得改写或编造。"
        )
        try:
            answer = self.complete(
                prompt,
                call_type="semantic",
                rule_no=getattr(rule, "rule_no", None),
                document_id=document_id,
                case_id=case_id,
                identities=identities,
                operator=operator,
                max_tokens=500,
                label=f"语义检查：{getattr(rule, 'name', '') or getattr(rule, 'rule_no', '')}",
            )
        except AiError as exc:
            log.warning("AI 语义检查调用失败（%s）：%s", getattr(rule, "rule_no", ""), exc)
            return None
        # 必须拿脱敏后的文本（模型实际看到的文本）回验引用，避免含占位符的合法引用被误丢弃
        parsed = parse_semantic_answer(answer["text"], masked_text)
        if parsed is None:
            return None
        parsed.update(call_id=answer["call_id"], model=answer["model"])
        return parsed

    # ------------------------------------------------------------------ 跨文书 + RAG 语义审核
    def semantic_audit_case(
        self,
        digest: Any,
        kb_chunks: list[Any],
        *,
        identities: list[dict[str, Any]] | None = None,
        staff_names: list[str] | None = None,
        admission_date: str | None = None,
        case_id: int | None = None,
        operator: Operator | None = None,
        shift_dates: bool = True,
        max_tokens: int = 6000,
    ) -> dict[str, Any]:
        """跨文书统一时间线 + 护理规范 RAG 语义审核，输出经四重防幻觉校验的发现列表。

        返回：{findings, rejected_count, call_id, model, mask_summary}。
        """
        if not self.enabled:
            raise AiDisabledError("大模型辅助未开启（离线模式）")
        from chartproof.services.deidentify import Deidentifier

        mask_on = bool(self.settings.get("llm.mask", True)) if self.settings is not None else True
        session = Deidentifier(enabled=mask_on, shift_dates=shift_dates).create_session(
            identities=identities,
            staff_names=staff_names,
            admission_date=admission_date,
        )

        # 脱敏患者摘要包（表头对照 + 确定性指标 + 跨文书时间线）
        raw_digest_text = digest.to_prompt_text()
        masked_digest_text = session.mask(raw_digest_text)

        # 逐页脱敏文本索引，用于精准定位回验
        masked_page_texts: dict[tuple[str, int], str] = {}
        for key, page_txt in getattr(digest, "doc_page_texts", {}).items():
            masked_page_texts[key] = session.mask(page_txt)

        kb_block = "\n".join(c.to_prompt_line() for c in kb_chunks) if kb_chunks else "（无挂载条款）"
        prompt = (
            "你是医院护理质控审核助手。请严格依据下方挂载的【评价标准与规范条款】，"
            "审查【患者跨文书摘要包】中的跨文书矛盾、临床逻辑错误、记录缺失与不规范书写。\n\n"
            f"### 评价标准与规范条款（引用 chunk_id 与 quote 必须逐字来自此处）\n{kb_block}\n\n"
            f"### 患者跨文书摘要包（已脱敏）\n{masked_digest_text}\n\n"
            "请只输出严格 JSON：\n"
            '{"findings":[{"issue_type":"cross_doc_conflict|clinical_logic|missing_required|terminology",'
            '"rule_ref":{"chunk_id":"条款编号","quote":"条款原文子串"},'
            '"evidences":[{"doc_code":"文书代码","page":1,"quote":"摘要包或文书中的逐字原文"}],'
            '"missing_check":{"metric":"统计指标名","actual":0},'
            '"severity":"高|中|提示","reason":"简要理由","suggestion":"回 HIS 核对/修改建议"}]}\n'
            "要求：\n"
            "1. cross_doc_conflict 必须提供至少 2 份不同 doc_code 的逐字证据；\n"
            "2. 凡 issue_type 为 missing_required，必须填写 missing_check.metric（只能原样使用“本地确定性统计指标”里的英文指标名，如 bz_shift_summary_count、pain_score_mentions、gpal_conflict、typo_counts）"
            "与 missing_check.actual（必须与第二节列出的本地数值完全一致），不得省略，否则会被系统拦截；\n"
            "3. 所有 quote 必须逐字复制，严禁编造或改写；\n"
            "4. 只输出证据最确凿、临床最需要核实的发现，最多 8 条，按严重程度排序；没有明确问题时输出 {\"findings\":[]}。"
        )

        # 已手动应用可逆脱敏会话，不再传 identities 重复替换
        answer = self.complete(
            prompt,
            call_type="semantic_rag",
            case_id=case_id,
            identities=None,
            operator=operator,
            max_tokens=max_tokens,
            already_masked=mask_on,
            label="跨文书语义审核（脱敏摘要 + 评价标准 RAG）",
        )
        valid, rejected = parse_audit_findings(
            answer["text"],
            kb_chunks=kb_chunks,
            masked_digest_text=masked_digest_text,
            masked_page_texts=masked_page_texts,
            metrics=getattr(digest, "metrics", {}) or {},
        )
        # 模型偶发输出非 JSON / 漏掉 findings 数组：自动用更严格的格式提醒重试一次
        parsed_raw = _json_from_answer(answer["text"])
        if not isinstance(parsed_raw, dict) or not isinstance(parsed_raw.get("findings"), list):
            retry_prompt = (
                prompt
                + "\n\n注意：上一次输出无法解析为合法 JSON。这一次只允许输出一个严格 JSON 对象，"
                "以 {\"findings\": 开头，不要 markdown 代码块、不要任何解释文字。"
            )
            try:
                retry = self.complete(
                    retry_prompt,
                    call_type="semantic_rag",
                    case_id=case_id,
                    identities=None,
                    operator=operator,
                    max_tokens=max_tokens,
                    already_masked=mask_on,
                    label="跨文书语义审核（格式重试）",
                )
            except AiError as exc:
                log.warning("AI 跨文书语义审核重试失败：%s", exc)
            else:
                valid2, rejected2 = parse_audit_findings(
                    retry["text"],
                    kb_chunks=kb_chunks,
                    masked_digest_text=masked_digest_text,
                    masked_page_texts=masked_page_texts,
                    metrics=getattr(digest, "metrics", {}) or {},
                )
                parsed_retry = _json_from_answer(retry["text"])
                if (isinstance(parsed_retry, dict) and isinstance(parsed_retry.get("findings"), list)) or len(rejected2) < len(rejected):
                    answer = retry
                    valid, rejected = valid2, rejected2
        # 校验通过后还原脱敏占位符，供本机质控人员查看与原页定位
        for f in valid:
            for ev in f["evidences"]:
                ev["quote"] = session.restore(ev["quote"])
            f["reason"] = session.restore(f["reason"])
            f["suggestion"] = session.restore(f["suggestion"])
        return {
            "findings": valid,
            "rejected_count": len(rejected),
            "rejected": rejected,
            "call_id": answer["call_id"],
            "model": answer["model"],
            "mask_summary": session.mapping_summary(),
        }

    # ------------------------------------------------------------------ 调用记录查询
    def _decorate_call(self, row: dict[str, Any]) -> dict[str, Any]:
        row["type_label"] = CALL_TYPE_LABELS.get(row["call_type"], row["call_type"])
        case = self.repo.get("case_group", row["case_id"]) if row.get("case_id") else None
        row["case_code"] = case["case_code"] if case else ""
        doc = self.repo.get("document", row["document_id"]) if row.get("document_id") else None
        row["document_title"] = doc["title"] if doc else ""
        row["masked_label"] = "是" if row.get("masked") else "否"
        usage = row.get("usage_json") if isinstance(row.get("usage_json"), dict) else None
        if not usage and isinstance(row.get("response_json"), dict):
            usage = row["response_json"].get("usage") or row["response_json"]
        row.update(extract_usage_numbers(usage))
        row["duration_ms"] = _duration_ms(row.get("started_at"), row.get("finished_at"))
        return row

    def calls(self, *, limit: int = 200, case_id: int | None = None, document_id: int | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        if case_id is not None:
            clauses.append("case_id = ?")
            params.append(case_id)
        if document_id is not None:
            clauses.append("document_id = ?")
            params.append(document_id)
        rows = self.repo.list("ai_call", " AND ".join(clauses) or "1=1", params, order="id DESC", limit=limit)
        return [self._decorate_call(row) for row in rows]

    def call_detail(self, call_id: int) -> dict[str, Any] | None:
        row = self.repo.get("ai_call", call_id)
        if row is None:
            return None
        row = self._decorate_call(row)
        transcript = self.transcript(call_id)
        return {"call": row, "transcript": transcript}

    def transcript(self, call_id: int) -> dict[str, Any] | None:
        row = self.repo.get("ai_call", call_id)
        if row is None or not row.get("request_path"):
            return None
        path = Path(row["request_path"])
        if not path.is_absolute():
            path = self.paths.data_dir / path
        if not path.exists():
            return None
        data = json_loads(path.read_text(encoding="utf-8"), None)
        return data if isinstance(data, dict) else None

    def _save_transcript(self, call_id: int, provider: LlmProvider, prompt: str, answer: str, usage: dict[str, Any]) -> Path:
        """请求与响应原文存 ai/calls/（已遮蔽的提示词；不含密钥）。"""
        path = self.paths.ai_dir / f"call_{call_id:06d}.json"
        write_json_atomic(path, {"call_id": call_id, "provider": provider.name, "model": provider.model, "prompt": prompt, "answer": answer, **usage, "finished_at": now_iso()})
        return path


def _json_from_answer(answer: str) -> Any:
    """从模型回答里取 JSON（容忍 ```json 代码块、前后说明文字或多个 JSON 片段）。"""
    text = (answer or "").strip().lstrip("\ufeff")
    if not text:
        return None
    candidates = [text]
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.IGNORECASE)
    if fence:
        candidates.insert(0, fence.group(1).strip())
    for cand in candidates:
        try:
            return json.loads(cand)
        except ValueError:
            continue
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[i:])
        except ValueError:
            continue
        if isinstance(obj, dict) and ({"findings", "verdict", "blocks"} & set(obj.keys())):
            return obj
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except ValueError:
            return None
    return None


def _compact(text: str) -> str:
    return "".join(str(text or "").split())


def parse_vision_blocks(answer: str) -> list[dict[str, Any]]:
    """校验多模态识别的 JSON 输出；格式不符抛 AiError。"""
    data = _json_from_answer(answer)
    raw = data.get("blocks") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise AiError("多模态返回格式不符：缺少 blocks 数组")
    blocks: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        bbox = item.get("bbox")
        if not text or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        try:
            box = [min(1.0, max(0.0, float(v))) for v in bbox]
            confidence = float(item.get("confidence", 0.8))
        except (TypeError, ValueError):
            continue
        blocks.append({"text": text, "confidence": min(1.0, max(0.0, confidence)), "bbox": box, "source": "ai"})
    if not blocks:
        raise AiError("多模态返回格式不符：没有可用的文字块")
    return blocks


_SEMANTIC_VERDICTS = {
    "no_issue": "no_issue",
    "未发现问题": "no_issue",
    "suspected": "suspected",
    "发现疑似问题": "suspected",
    "unknown": "unknown",
    "无法判断": "unknown",
}


def parse_semantic_answer(answer: str, source_text: str) -> dict[str, Any] | None:
    """校验语义检查返回：结构固定；引用的原文必须在文书文字中存在，否则丢弃（返回 None）。"""
    data = _json_from_answer(answer)
    if not isinstance(data, dict):
        return None
    verdict = _SEMANTIC_VERDICTS.get(str(data.get("verdict") or "").strip())
    if verdict is None:
        return None
    evidence = str(data.get("evidence") or "").strip()
    source_compact = _compact(source_text)
    if verdict != "no_issue":
        if not evidence or _compact(evidence) not in source_compact:
            return None
    elif evidence and _compact(evidence) not in source_compact:
        evidence = ""
    return {
        "verdict": verdict,
        "evidence": evidence,
        "suggestion": str(data.get("suggestion") or "").strip(),
        "reason": str(data.get("reason") or "").strip(),
    }


def _strip_punct_and_ws(text: str) -> str:
    return re.sub(r"[\s，。；：、（）()【】\[\],.;:!?！？\"'“”‘’]", "", str(text or ""))


_VALID_ISSUE_TYPES = {"cross_doc_conflict", "clinical_logic", "missing_required", "terminology"}


def parse_audit_findings(
    answer: str,
    *,
    kb_chunks: list[Any],
    masked_digest_text: str,
    masked_page_texts: dict[tuple[str, int], str] | None = None,
    metrics: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """四重防幻觉校验器：返回 (通过校验的发现列表, 被拦截的发现及原因列表)。

    四道硬门槛：
    1. 条款防幻觉（Rule Grounding）：rule_ref.chunk_id 必须在本次挂载的 kb_chunks 中，且 quote 是该条款原文子串；
    2. 文书原文防幻觉（Document Grounding）：每条 evidence.quote 必须存在于脱敏后摘要包或对应 (doc_code, page) 原文中；
    3. 跨文书双证据要求：cross_doc_conflict 至少包含 2 份不同 doc_code 的有效证据；
    4. 缺失类指标核验（Absence Grounding）：missing_required 必须绑定本地确定性指标 metrics 且 actual 完全一致。
    """
    data = _json_from_answer(answer)
    raw_list = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(raw_list, list):
        return [], [{"raw": str(answer)[:200], "reject_reason": "返回 JSON 缺少 findings 数组"}]

    kb_map = {str(getattr(c, "chunk_id", "")): str(getattr(c, "text", "")) for c in kb_chunks or []}
    digest_norm = _strip_punct_and_ws(masked_digest_text)
    page_norms = {k: _strip_punct_and_ws(v) for k, v in (masked_page_texts or {}).items()}
    known_doc_codes = {str(k[0]).upper() for k in page_norms}
    metrics = metrics or {}

    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for item in raw_list:
        if not isinstance(item, dict):
            rejected.append({"item": item, "reject_reason": "发现项不是对象"})
            continue

        issue_type = str(item.get("issue_type") or "").strip()
        if issue_type not in _VALID_ISSUE_TYPES:
            rejected.append({"item": item, "reject_reason": f"未知问题类型：{issue_type}"})
            continue

        # 门槛 1：条款防幻觉
        rule_ref = item.get("rule_ref") if isinstance(item.get("rule_ref"), dict) else {}
        chunk_id = str(rule_ref.get("chunk_id") or "").strip()
        rule_quote = str(rule_ref.get("quote") or "").strip()
        if chunk_id not in kb_map:
            rejected.append({"item": item, "reject_reason": f"条款 chunk_id 未在本次挂载知识库中：{chunk_id}"})
            continue
        if not rule_quote or _strip_punct_and_ws(rule_quote) not in _strip_punct_and_ws(kb_map[chunk_id]):
            rejected.append({"item": item, "reject_reason": f"条款 quote 与 {chunk_id} 原文不符"})
            continue

        # 门槛 2：文书原文防幻觉
        raw_evs = item.get("evidences") if isinstance(item.get("evidences"), list) else []
        verified_evs: list[dict[str, Any]] = []
        ev_failed = False
        for ev in raw_evs:
            if not isinstance(ev, dict):
                continue
            doc_code = str(ev.get("doc_code") or "").strip().upper()
            try:
                page_no = int(ev.get("page") or 1)
            except (TypeError, ValueError):
                page_no = 1
            quote = str(ev.get("quote") or "").strip()
            q_norm = _strip_punct_and_ws(quote)
            if not doc_code or not q_norm:
                ev_failed = True
                break
            if known_doc_codes and doc_code not in known_doc_codes:
                ev_failed = True
                rejected.append({"item": item, "reject_reason": f"证据引用了不存在的文书代码：{doc_code}"})
                break
            in_page = (doc_code, page_no) in page_norms and q_norm in page_norms[(doc_code, page_no)]
            in_digest = q_norm in digest_norm
            if not (in_page or in_digest):
                ev_failed = True
                rejected.append({"item": item, "reject_reason": f"原文证据未在脱敏文本中找到：{doc_code} P{page_no}「{quote[:40]}」"})
                break
            verified_evs.append({"doc_code": doc_code, "page": page_no, "quote": quote})
        if ev_failed:
            continue

        # 门槛 3：跨文书双证据硬校验
        if issue_type == "cross_doc_conflict":
            distinct_docs = {ev["doc_code"] for ev in verified_evs}
            if len(distinct_docs) < 2:
                rejected.append({"item": item, "reject_reason": "cross_doc_conflict 必须包含至少 2 份不同文书的有效证据"})
                continue

        # 门槛 4：缺失类指标硬校验
        missing_check = item.get("missing_check") if isinstance(item.get("missing_check"), dict) else None
        if issue_type == "missing_required":
            metric_name = str((missing_check or {}).get("metric") or "").strip()
            if not metric_name or metric_name not in metrics:
                rejected.append({"item": item, "reject_reason": f"missing_required 缺少有效的本地统计指标：{metric_name}"})
                continue
            if (missing_check or {}).get("actual") != metrics[metric_name]:
                rejected.append({
                    "item": item,
                    "reject_reason": f"missing_check 数值不符：{metric_name} 模型报 {(missing_check or {}).get('actual')}，本地实际为 {metrics[metric_name]}",
                })
                continue
        elif not verified_evs:
            rejected.append({"item": item, "reject_reason": "缺少有效的原文证据"})
            continue

        valid.append({
            "issue_type": issue_type,
            "rule_ref": {"chunk_id": chunk_id, "quote": rule_quote},
            "evidences": verified_evs,
            "missing_check": missing_check if issue_type == "missing_required" else None,
            "severity": str(item.get("severity") or "提示").strip(),
            "reason": str(item.get("reason") or "").strip(),
            "suggestion": str(item.get("suggestion") or "").strip(),
        })

    return valid, rejected


def _duration_ms(started_at: Any, finished_at: Any) -> int | None:
    if not started_at or not finished_at:
        return None
    try:
        from datetime import datetime

        start = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(finished_at).replace("Z", "+00:00"))
        return max(0, int((end - start).total_seconds() * 1000))
    except ValueError:
        return None


__all__ = [
    "AI_LIVE",
    "CALL_TYPE_LABELS",
    "AiDisabledError",
    "AiError",
    "AiLiveHub",
    "AiService",
    "LlmProvider",
    "builtin_providers",
    "extract_usage_numbers",
    "load_key_overrides",
    "parse_audit_findings",
    "parse_semantic_answer",
    "parse_vision_blocks",
]
