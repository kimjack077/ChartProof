"""V8 大模型客户端：流式输出、主备模型切换、prompt/响应留存与 token 日志。"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextvars import ContextVar
from typing import Any

from .config import V8Paths, build_providers, load_settings, save_settings
from .live import AiLiveHub, extract_usage_numbers
from .log import log_error, log_info, log_warning
from .store import V8Store
from .util import now_iso

LIVE = AiLiveHub()
# 每次 complete() 调用绑定独立的流式用量容器，避免并发调用互相覆盖 self._stream_usage。
_STREAM_USAGE: ContextVar[dict[str, Any] | None] = ContextVar("chartproof_stream_usage", default=None)

CALL_TYPE_LABELS = {
    "audit": "智能审核",
    "feedback_draft": "反馈纠偏草稿",
    "test": "测试连接",
}


class LlmError(RuntimeError):
    """大模型调用失败。"""


class LlmCancelled(LlmError):
    """用户主动取消了本次审核。"""


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_NON_RETRYABLE_HTTP_RE = re.compile(r"接口返回\s*(?:400|401|403|404|405|422)\b")


def _is_retryable_error(message: str) -> bool:
    """判断模型失败是否值得整轮重试：401/403/404/400 等配置类错误直接切换，不重复空等。"""
    text = str(message or "")
    if "取消" in text:
        return False
    if _NON_RETRYABLE_HTTP_RE.search(text):
        return False
    lowered = text.lower()
    if "模型不存在" in text or "model not found" in lowered or "does not exist" in lowered:
        return False
    # 配额/限流类错误（429、tpm exhausted、quota_exceeded）在 1.5 秒后重试同一批 provider 只会再次失败，
    # 直接按“本轮不再重试”处理，让整次调用尽快失败并提示用户稍后再试
    if "接口返回 429" in text or "quota_exceeded" in lowered or "tpm exhausted" in lowered or "rate limit" in lowered:
        return False
    return True


def _raise_if_cancelled(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise LlmCancelled("审核已取消")


_STREAM_UNSUPPORTED_PATTERNS = (
    re.compile(r"\bstream(?:ing)?\b.{0,40}?(?:must\s+be\s+false|not\s+support|unsupported|not\s+allowed|is\s+disabled|\bdisabled\b|not\s+available|unavailable|only\s+non[- ]?stream)"),
    re.compile(r"(?:not\s+support|do\s+not\s+support|does\s+not\s+support|unsupported|only\s+support\s+non[- ]?stream).{0,40}?\bstream(?:ing)?\b"),
    re.compile(r"(?:unknown|invalid|extra|unrecognized)[^\n。]{0,30}?\bstream\b"),
)
_STREAM_UNSUPPORTED_CN = ("不支持", "未开启", "未启用", "已禁用", "被禁用", "不可用", "必须关闭", "只能为非流式", "仅支持非流式", "必须为 false", "须为 false")


def _is_stream_unsupported_message(message: str) -> bool:
    """严格识别“接口不支持 stream 参数”的 400 报错，避免把流式内部异常（如 Assertion）误判为非流式降级。"""
    compact = re.sub(r"\s+", " ", str(message or "").lower())
    if not compact:
        return False
    if any(p.search(compact) for p in _STREAM_UNSUPPORTED_PATTERNS):
        return True
    if ("stream" in compact or "流式" in compact) and any(k in compact for k in _STREAM_UNSUPPORTED_CN):
        return True
    return False


def _open_url(request: urllib.request.Request, timeout: float) -> Any:
    """访问本机模型网关时强制直连，避免被系统代理（如 v2rayN）转发后残留孤儿连接。"""
    try:
        host = (urllib.parse.urlsplit(request.full_url).hostname or "").lower()
    except ValueError:
        host = ""
    if host in _LOCAL_HOSTS:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


class LlmClient:
    def __init__(self, paths: V8Paths, store: V8Store):
        self.paths = paths
        self.store = store

    # ------------------------------------------------------------------ 配置
    @property
    def settings(self) -> dict[str, Any]:
        return load_settings(self.paths)

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("llm_enabled", True))

    def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        allowed: dict[str, Any] = {}
        if "llm_enabled" in changes:
            allowed["llm_enabled"] = bool(changes.get("llm_enabled"))
        if "timeout" in changes:
            try:
                allowed["timeout"] = max(10, min(600, int(changes.get("timeout") or 120)))
            except (TypeError, ValueError) as exc:
                raise ValueError("超时时间必须是数字") from exc
        if "max_tokens" in changes:
            try:
                allowed["max_tokens"] = max(1024, min(131072, int(changes.get("max_tokens") or 131072)))
            except (TypeError, ValueError) as exc:
                raise ValueError("输出 token 上限必须是数字") from exc
        if "mask" in changes:
            if not isinstance(changes["mask"], bool):
                raise ValueError("脱敏开关必须是布尔值")
            if not changes["mask"] and changes.get("confirm_disable_mask") is not True:
                raise ValueError("关闭脱敏前必须确认患者信息外发和本地日志留存风险")
            allowed["mask"] = changes["mask"]
        if "shift_dates" in changes:
            allowed["shift_dates"] = bool(changes.get("shift_dates"))
        return save_settings(self.paths, allowed)

    def providers(self) -> list[dict[str, Any]]:
        return build_providers(self.paths)

    def status(self) -> str:
        if not self.enabled:
            return "大模型辅助未开启"
        items = self.providers()
        if not items:
            return "未配置可用大模型接口或密钥"
        return "大模型已开启（" + "、".join(p["name"] for p in items) + "）"

    # ------------------------------------------------------------------ 请求
    @staticmethod
    def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with _open_url(request, timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:300]
            except OSError:
                pass
            raise LlmError(f"接口返回 {exc.code}{('：' + detail) if detail else ''}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LlmError(f"网络错误：{exc}") from exc
        except ValueError as exc:
            raise LlmError(f"返回内容不是 JSON：{exc}") from exc

    @staticmethod
    def _validate_text(text: str, finish: Any, model: str, max_tokens: int) -> None:
        if finish == "length":
            if not text:
                raise LlmError(f"模型输出被截断：max_tokens={max_tokens} 被推理过程耗尽，未返回正文（模型={model}）")
            raise LlmError(f"模型输出不完整（finish_reason=length，max_tokens={max_tokens}，模型={model}）")
        if not text:
            raise LlmError(f"模型返回了空内容（模型={model}）")

    def _read_stream(self, url: str, payload_obj: dict[str, Any], headers: dict[str, str], timeout: int, on_delta, provider: dict[str, Any], max_tokens: int, cancel_event: Any = None) -> tuple[str, dict[str, Any]]:
        data = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        parts: list[str] = []
        usage: dict[str, Any] = {}
        finish: Any = None
        done_seen = False
        reasoning_started = False
        content_started = False
        deadline = time.monotonic() + max(1, int(timeout))
        _raise_if_cancelled(cancel_event)

        def _emit(text_piece: str) -> None:
            try:
                on_delta(text_piece)
            except Exception:  # noqa: BLE001
                pass
        try:
            with _open_url(request, timeout) as resp:
                for raw_line in resp:
                    _raise_if_cancelled(cancel_event)
                    now = time.monotonic()
                    if now > deadline:
                        raise LlmError(f"模型响应超时（超过 {timeout} 秒未收到新输出，已接收 {len(''.join(parts))} 字）")
                    line = raw_line.decode("utf-8", "ignore").strip()
                    # SSE 心跳(: keepalive)、空行与纯 usage 尾包不算模型新输出，不得重置空闲超时
                    if not line or line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        chunk_text = line[5:].strip()
                    elif line.startswith("{"):
                        chunk_text = line
                    else:
                        continue
                    if chunk_text == "[DONE]":
                        done_seen = True
                        break
                    try:
                        obj = json.loads(chunk_text)
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and obj.get("error"):
                        raise LlmError(f"接口返回错误：{json.dumps(obj.get('error'), ensure_ascii=False)[:240]}")
                    if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
                        usage = obj["usage"]
                        usage_state = _STREAM_USAGE.get()
                        if usage_state is not None:
                            try:
                                usage_state.update(usage)
                            except Exception:  # noqa: BLE001
                                pass
                    got_output = False
                    for choice in (obj.get("choices") or []) if isinstance(obj, dict) else []:
                        if choice.get("finish_reason"):
                            finish = choice.get("finish_reason")
                        delta = choice.get("delta") or {}
                        # 推理型模型（如 DeepSeek/GLM）先流式返回 reasoning/reasoning_content/thinking，
                        # 再返回 content；思考过程实时展示给用户，但只把 content 作为最终答案。
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                        if reasoning:
                            reasoning_piece = reasoning if isinstance(reasoning, str) else str(reasoning)
                            if not reasoning_started:
                                reasoning_started = True
                                _emit("【深度思考】\n")
                            _emit(reasoning_piece)
                            got_output = True
                        piece = delta.get("content")
                        if piece is None and not reasoning:
                            piece = (choice.get("message") or {}).get("content")
                        if piece:
                            text_piece = piece if isinstance(piece, str) else str(piece)
                            if reasoning_started and not content_started:
                                content_started = True
                                _emit("\n\n【正式输出】\n")
                            parts.append(text_piece)
                            _emit(text_piece)
                            got_output = True
                    if got_output:
                        # 空闲超时：只有收到真实模型 token 才重置计时，不能因心跳保活而永不超时
                        deadline = now + max(1, int(timeout))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:300]
            except OSError:
                pass
            raise LlmError(f"接口返回 {exc.code}{('：' + detail) if detail else ''}") from exc
        except LlmError:
            raise
        except TimeoutError as exc:
            raise LlmError(f"模型响应超时（超过 {timeout} 秒未收到新输出，已接收 {len(''.join(parts))} 字）") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise LlmError(f"模型响应超时（超过 {timeout} 秒未收到新输出，已接收 {len(''.join(parts))} 字）") from exc
            raise LlmError(f"流式连接中断：{type(exc).__name__}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001  # 包含 IncompleteRead / RemoteDisconnected / SSL 断连等中途中断
            raise LlmError(f"流式连接中断：{type(exc).__name__}: {exc}") from exc
        if not done_seen and finish is None:
            raise LlmError(f"模型流式中途中断（已收到 {len(''.join(parts))} 字，但未收到完成标记）")
        text = "".join(parts).strip()
        self._validate_text(text, finish, str(provider.get("model") or ""), max_tokens)
        return text, {"usage": usage, "finish_reason": finish}

    def _post_messages(self, provider: dict[str, Any], messages: list[dict[str, Any]], *, timeout: int, max_tokens: int, on_delta, cancel_event: Any = None, on_reset=None) -> tuple[str, dict[str, Any]]:
        base_payload: dict[str, Any] = {"model": provider["model"], "messages": messages, "max_tokens": max_tokens, "temperature": 0.0}
        effort = str(provider.get("reasoning_effort") or "").strip()
        if effort.lower() in ("default", "auto"):
            effort = ""
        # 仅按配置显式发送 reasoning_effort，不再默认强塞参数，避免不兼容的 OpenAI 网关 400
        if effort:
            base_payload["reasoning_effort"] = effort
        url = provider["base_url"].rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if provider.get("api_key"):
            headers["Authorization"] = f"Bearer {provider['api_key']}"
        stream_payload = {**base_payload, "stream": True, "stream_options": {"include_usage": True}}

        def _read_non_stream(payload: dict[str, Any], cause: LlmError) -> tuple[str, dict[str, Any]]:
            non_stream_payload = {k: v for k, v in payload.items() if k not in ("stream", "stream_options")}
            body = self._post_json(url, non_stream_payload, headers, timeout)
            choices = body.get("choices") or []
            if not choices:
                raise LlmError("返回里没有回答内容") from cause
            choice = choices[0]
            text = str((choice.get("message") or {}).get("content") or "").strip()
            self._validate_text(text, choice.get("finish_reason"), provider["model"], max_tokens)
            if text:
                try:
                    on_delta(text)
                except Exception:  # noqa: BLE001
                    pass
            return text, {"usage": body.get("usage") or {}, "finish_reason": choice.get("finish_reason")}

        removed_effort = "reasoning_effort" not in stream_payload
        removed_stream_options = "stream_options" not in stream_payload
        tried_non_stream = False

        # 状态机循环：reasoning_effort、stream_options 与流式开关的不兼容可依次叠加降级，最多 6 次避免死循环
        for _attempt in range(6):
            _raise_if_cancelled(cancel_event)
            try:
                return self._read_stream(url, stream_payload, headers, timeout, on_delta, provider, max_tokens, cancel_event)
            except LlmError as exc:
                if isinstance(exc, LlmCancelled):
                    raise
                msg = str(exc)
                msg_low = msg.lower()
                if not tried_non_stream and any(k in msg for k in ("模型响应超时", "流式中途中断", "流式连接中断")):
                    # 流式超时/中途僵死：先降级一次非流式请求，仍失败再换 provider
                    _raise_if_cancelled(cancel_event)
                    tried_non_stream = True
                    if on_reset:
                        on_reset()
                    non_stream_base = dict(base_payload)
                    try:
                        return _read_non_stream(non_stream_base, exc)
                    except LlmError as non_stream_exc:
                        ns_msg = str(non_stream_exc).lower()
                        if "reasoning_effort" in non_stream_base and "reasoning_effort" in ns_msg and "400" in ns_msg:
                            non_stream_base.pop("reasoning_effort", None)
                            return _read_non_stream(non_stream_base, non_stream_exc)
                        raise
                if "400" not in msg:
                    raise

                if not removed_effort and "reasoning_effort" in stream_payload:
                    effort_mentioned = "reasoning_effort" in msg_low or ("reasoning" in msg_low and "effort" in msg_low)
                    effort_rejected = any(k in msg_low for k in ("not support", "unsupported", "不支持", "invalid", "unknown", "unrecognized", "extra", "not allowed", "must be"))
                    if effort_mentioned and effort_rejected:
                        _raise_if_cancelled(cancel_event)
                        stream_payload.pop("reasoning_effort", None)
                        base_payload.pop("reasoning_effort", None)
                        removed_effort = True
                        if on_reset:
                            on_reset()
                        continue

                if not removed_stream_options and "stream_options" in stream_payload:
                    opts_mentioned = "stream_options" in msg_low or "stream options" in msg_low
                    opts_rejected = any(k in msg_low for k in ("not support", "unsupported", "不支持", "invalid", "unknown", "unrecognized", "extra", "not allowed", "parameter", "field"))
                    if opts_mentioned and opts_rejected:
                        _raise_if_cancelled(cancel_event)
                        stream_payload = {k: v for k, v in stream_payload.items() if k != "stream_options"}
                        removed_stream_options = True
                        if on_reset:
                            on_reset()
                        continue

                if not tried_non_stream and _is_stream_unsupported_message(msg):
                    _raise_if_cancelled(cancel_event)
                    tried_non_stream = True
                    if on_reset:
                        on_reset()
                    non_stream_base = dict(base_payload)
                    try:
                        return _read_non_stream(non_stream_base, exc)
                    except LlmError as non_stream_exc:
                        ns_msg = str(non_stream_exc).lower()
                        if "reasoning_effort" in non_stream_base and "reasoning_effort" in ns_msg and "400" in ns_msg:
                            non_stream_base.pop("reasoning_effort", None)
                            return _read_non_stream(non_stream_base, non_stream_exc)
                        raise
                raise
        raise LlmError("模型接口参数兼容性降级次数超限")

    # ------------------------------------------------------------------ 对外调用
    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        call_type: str = "audit",
        mask_enabled: bool | None = None,
        case_id: int | None = None,
        label: str | None = None,
        max_tokens: int | None = None,
        on_delta=None,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            raise LlmError("大模型辅助未开启，请在“模型日志与设置”页中开启")
        providers = self.providers()
        if not providers:
            raise LlmError("没有可用的模型配置：请先在“模型日志与设置 → 模型接口与 API Key”页面填写 API Key，或配置本机 config/llm.key / 环境变量")
        settings = self.settings
        timeout = int(settings.get("timeout") or 120)
        tokens = int(max_tokens or settings.get("max_tokens") or 131072)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        started_at = now_iso()
        started = time.perf_counter()
        # 使用组装这份提示词时的脱敏开关；请求、重试期间全局设置可能已经改变。
        call_id = self.store.create_llm_call(
            case_id=case_id, call_type=call_type, model="", status="running", started_at=started_at, mask_enabled=mask_enabled,
        )
        LIVE.begin(call_id, call_type=call_type, label=label or CALL_TYPE_LABELS.get(call_type, call_type), case_id=case_id)
        errors: list[str] = []
        retried = False
        # 单次调用局部用量：并发调用（如审核期间测试连接）不能互相覆盖
        partial_usage: dict[str, Any] = {}
        try:
            for round_idx in range(2):
                _raise_if_cancelled(cancel_event)
                round_retryable = False
                for idx, provider in enumerate(providers):
                    _raise_if_cancelled(cancel_event)
                    reset_text = round_idx > 0 or idx > 0
                    partial_usage.clear()
                    LIVE.provider(call_id, provider["name"], provider["model"], reset_text=reset_text)

                    def emit(chunk: str) -> None:
                        LIVE.delta(call_id, chunk)
                        if on_delta is not None:
                            try:
                                on_delta(chunk)
                            except Exception:  # noqa: BLE001
                                pass

                    def reset_emit(p: dict[str, Any] = provider) -> None:
                        LIVE.provider(call_id, p["name"], p["model"], reset_text=True)

                    usage_token = _STREAM_USAGE.set(partial_usage)
                    try:
                        text, usage = self._post_messages(
                            provider,
                            messages,
                            timeout=timeout,
                            max_tokens=tokens,
                            on_delta=emit,
                            cancel_event=cancel_event,
                            on_reset=reset_emit,
                        )
                    except Exception as exc:  # noqa: BLE001
                        if isinstance(exc, LlmCancelled):
                            raise
                        msg = str(exc) if isinstance(exc, LlmError) else f"{type(exc).__name__}: {exc}"
                        if _is_retryable_error(msg):
                            round_retryable = True
                        errors.append(f"第{round_idx + 1}轮 {provider['name']}：{msg}")
                        log_warning(self.paths, f"LLM 调用失败 call_id={call_id} 第{round_idx + 1}轮 provider={provider['name']} model={provider['model']} error={msg}")
                        LIVE.provider(call_id, provider["name"], provider["model"], error=msg)
                        continue
                    finally:
                        _STREAM_USAGE.reset(usage_token)
                    elapsed_ms = int((time.perf_counter() - started) * 1000)
                    nums = extract_usage_numbers(usage.get("usage") or {})
                    rel = f"working/calls/call_{call_id:06d}.json"
                    path = self.paths.data_dir / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(
                        json.dumps(
                            {
                                "call_id": call_id,
                                "mask_enabled": mask_enabled,
                                "provider": provider["name"],
                                "model": provider["model"],
                                "prompt": prompt,
                                "answer": text,
                                "usage": usage.get("usage") or {},
                                "finish_reason": usage.get("finish_reason"),
                                "finished_at": now_iso(),
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    self.store.finish_llm_call(
                        call_id,
                        status="ok",
                        model=provider["model"],
                        prompt_tokens=nums["prompt_tokens"],
                        completion_tokens=nums["completion_tokens"],
                        total_tokens=nums["total_tokens"],
                        duration_ms=elapsed_ms,
                        request_path=rel,
                    )
                    LIVE.finish(call_id, status="ok", usage=usage.get("usage") or {}, text=text)
                    log_info(self.paths, f"LLM 调用成功 call_id={call_id} type={call_type} provider={provider['name']} model={provider['model']} duration_ms={elapsed_ms} tokens={nums.get('total_tokens')}")
                    return {
                        "text": text,
                        "provider": provider["name"],
                        "model": provider["model"],
                        "call_id": call_id,
                        "usage": nums,
                    }
                if round_idx == 0:
                    if not round_retryable:
                        # 全部是 401/403/404/400 等配置错误，直接失败，不再无意义地重试一轮
                        break
                    retried = True
                    time.sleep(1.5)
            prefix = "所有模型都调用失败（已自动重试一轮）：" if retried else "所有模型都调用失败："
            final_err = prefix + "；".join(errors)
            log_error(self.paths, final_err)
            raise LlmError(final_err)
        except BaseException as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            cancelled = isinstance(exc, LlmCancelled)
            status = "cancelled" if cancelled else "failed"
            nums_exc = extract_usage_numbers(partial_usage)
            error_text = "审核已取消" if cancelled else str(exc)
            try:
                self.store.finish_llm_call(
                    call_id,
                    status=status,
                    error=error_text,
                    duration_ms=elapsed_ms,
                    prompt_tokens=nums_exc["prompt_tokens"],
                    completion_tokens=nums_exc["completion_tokens"],
                    total_tokens=nums_exc["total_tokens"],
                )
            finally:
                LIVE.finish(call_id, status=status, error=error_text)
            raise

    def test_connection(self) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            res = self.complete("这是一次连接测试，请只回复“连接正常”。", call_type="test", max_tokens=64, label="测试连接")
        except LlmError as exc:
            return {"ok": False, "error": str(exc), "elapsed": round(time.perf_counter() - started, 2)}
        return {
            "ok": True,
            "text": res["text"],
            "model": res["model"],
            "provider": res["provider"],
            "call_id": res["call_id"],
            "usage": res["usage"],
            "elapsed": round(time.perf_counter() - started, 2),
        }

    def live_snapshot(self) -> dict[str, Any]:
        snap = LIVE.snapshot()
        snap["llm_enabled"] = self.enabled
        return snap

    # ------------------------------------------------------------------ 日志查询
    @staticmethod
    def usage_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        summary = {
            "calls": len(rows),
            "ok": sum(1 for r in rows if r.get("status") == "ok"),
            "failed": sum(1 for r in rows if r.get("status") == "failed"),
            "cancelled": sum(1 for r in rows if r.get("status") == "cancelled"),
            "running": sum(1 for r in rows if r.get("status") == "running"),
            "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
            "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in rows),
            "total_tokens": sum(int(r.get("total_tokens") or 0) for r in rows),
        }
        by_type: dict[str, dict[str, Any]] = {}
        for row in rows:
            label = CALL_TYPE_LABELS.get(str(row.get("call_type") or ""), str(row.get("call_type") or "其他"))
            item = by_type.setdefault(label, {"label": label, "calls": 0, "total_tokens": 0})
            item["calls"] += 1
            item["total_tokens"] += int(row.get("total_tokens") or 0)
        summary["by_type"] = sorted(by_type.values(), key=lambda x: -x["total_tokens"])
        return summary
