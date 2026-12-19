"""大模型辅助（V7 FR-52、9.6）：默认关闭的“AI 提示”通道，数据不出网的默认原则不破坏。

- 开关在设置里（llm.enabled，默认关）。关闭时不初始化任何网络调用，应用保持纯离线；
- 开启后走 OpenAI 兼容的 /chat/completions：内置主模型 SenseNova、备用模型 XingChi，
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
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chartproof.operator import Operator
from chartproof.services.audit import AI_CALL, AuditLog
from chartproof.util import json_loads, now_iso, write_json_atomic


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
            out.append(LlmProvider(p.get("key", p["model"]), p.get("name", p["model"]), p["base_url"], p["model"], ""))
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
        masked = re.sub(r"\b\d{17}[\dXx]\b", "【身份证号】", masked)  # 身份证号一律遮蔽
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
    ) -> dict[str, Any]:
        """调用大模型（自动遮蔽、逐个尝试主/备模型、留痕）。返回 {text, provider, model, masked, call_id}。"""
        if not self.enabled:
            raise AiDisabledError("大模型辅助未开启（离线模式）。如需 AI 提示，请在“设置 → 大模型”中开启")
        providers = self.providers()
        if not providers:
            raise AiError("没有可用的模型配置")
        masked, changed = self.mask(prompt, identities)
        timeout = int(self.settings.get("llm.timeout", 60)) if self.settings is not None else 60
        call_id = self._record_call(
            call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model="", masked=changed, status="running", operator=operator
        )
        errors: list[str] = []
        for provider in providers:
            started = now_iso()
            try:
                text, usage = self._post(provider, masked, system=system, timeout=timeout, max_tokens=max_tokens)
            except AiError as exc:
                errors.append(f"{provider.name}：{exc}")
                self._record_call(call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model=provider.model, masked=changed, status="failed", error=str(exc), operator=operator, started=started, call_id=call_id)
                continue
            path = self._save_transcript(call_id, provider, masked, text, usage)
            self._record_call(
                call_type=call_type, case_id=case_id, document_id=document_id, rule_no=rule_no, model=provider.model, masked=changed, status="ok",
                request_path=str(path), response_json=usage, operator=operator, started=started, call_id=call_id,
            )
            return {"text": text, "provider": provider.name, "model": provider.model, "masked": changed, "call_id": call_id}
        raise AiError("所有模型都调用失败：" + "；".join(errors))

    def _post(self, provider: LlmProvider, prompt: str, *, system: str | None, timeout: int, max_tokens: int) -> tuple[str, dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self._post_messages(provider, messages, timeout=timeout, max_tokens=max_tokens)

    def _post_messages(self, provider: LlmProvider, messages: list[dict[str, Any]], *, timeout: int, max_tokens: int) -> tuple[str, dict[str, Any]]:
        payload = json.dumps({"model": provider.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.2}, ensure_ascii=False).encode("utf-8")
        url = provider.base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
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
        choices = body.get("choices") or []
        if not choices:
            raise AiError("返回里没有回答内容")
        text = str(choices[0].get("message", {}).get("content") or "").strip()
        return text, {"usage": body.get("usage") or {}, "finish_reason": choices[0].get("finish_reason")}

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
            result = self.complete("这是一次连接测试，请只回复“连接正常”。", call_type="test", max_tokens=32, operator=operator)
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
        prompt = (
            f"检查指令：{instruction}\n\n"
            f"以下是一份护理文书“{document_title}”的识别文字（患者标识已遮蔽）：\n{text[:6000]}\n\n"
            "请按以下固定 JSON 返回，不要输出其他内容："
            '{"verdict":"no_issue|suspected|unknown","evidence":"引用文书原文中的一段文字，未发现问题时可为空","suggestion":"修改建议或需核对的内容","reason":"简要理由"}。'
            "evidence 必须逐字来自上面的文书文字，不得改写或编造。"
        )
        try:
            answer = self.complete(prompt, call_type="semantic", rule_no=getattr(rule, "rule_no", None), document_id=document_id, case_id=case_id, identities=identities, operator=operator, max_tokens=500)
        except AiError:
            return None
        parsed = parse_semantic_answer(answer["text"], text)
        if parsed is None:
            return None
        parsed.update(call_id=answer["call_id"], model=answer["model"])
        return parsed

    # ------------------------------------------------------------------ 调用记录查询
    def calls(self, *, limit: int = 200, case_id: int | None = None, document_id: int | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        if case_id is not None:
            clauses.append("case_id = ?")
            params.append(case_id)
        if document_id is not None:
            clauses.append("document_id = ?")
            params.append(document_id)
        rows = self.repo.list("ai_call", " AND ".join(clauses) or "1=1", params, order="id DESC", limit=limit)
        type_labels = {"multimodal": "多模态识别", "semantic": "语义检查", "ai_hint": "AI 提示", "test": "测试连接"}
        for row in rows:
            row["type_label"] = type_labels.get(row["call_type"], row["call_type"])
            case = self.repo.get("case_group", row["case_id"]) if row.get("case_id") else None
            row["case_code"] = case["case_code"] if case else ""
            doc = self.repo.get("document", row["document_id"]) if row.get("document_id") else None
            row["document_title"] = doc["title"] if doc else ""
            row["masked_label"] = "是" if row.get("masked") else "否"
        return rows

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
    """从模型回答里取 JSON（容忍 ```json 代码块或前后说明文字）。"""
    text = (answer or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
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


__all__ = [
    "AiDisabledError",
    "AiError",
    "AiService",
    "LlmProvider",
    "builtin_providers",
    "load_key_overrides",
    "parse_semantic_answer",
    "parse_vision_blocks",
]
