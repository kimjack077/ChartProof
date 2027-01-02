"""V8 本地 Web 服务（标准库 ThreadingHTTPServer，原生前端）。"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .audit import (
    apply_feedback_draft,
    auto_import_pdf_batch,
    ensure_page_image,
    generate_feedback_draft,
    run_audit,
)
from .config import (
    V8Paths,
    load_settings,
    provider_config_source,
    provider_configs,
    reset_provider_configs,
    save_api_keys,
    save_provider_configs,
)
from .llm import CALL_TYPE_LABELS, LlmCancelled, LlmClient, LlmError
from .log import log_error, log_warning, recent_log_lines
from .rectification import build_rectification_preview, export_rectification
from .store import DOC_TYPE_NAMES, DOC_TYPES, V8Store, builtin_knowledge_ids, builtin_skill_ids, parse_markdown

STATIC_DIR = Path(__file__).resolve().parent / "static"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
HOST = "127.0.0.1"
DEFAULT_PORT = 8770
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BYTES = 500 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def json_response(data: Any, status: int = 200) -> tuple[int, bytes, str, dict[str, str]]:
    body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    return status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"}


def _format_llm_call(call: dict[str, Any]) -> None:
    call_type = str(call.get("call_type") or "")
    call["type_label"] = CALL_TYPE_LABELS.get(call_type, call_type)
    if call.get("mask_enabled") is not None:
        call["mask_enabled"] = bool(call["mask_enabled"])


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _int(value: Any, default: int | None = None) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


class V8App:
    def __init__(self, paths: V8Paths):
        self.paths = paths
        self.store = V8Store(paths)
        self.client = LlmClient(paths, self.store)
        self.lock = threading.RLock()
        # 智能审核耗时 1-2 分钟，单独用一把锁串行化审核请求，避免阻塞反馈/知识库等短操作
        self.audit_lock = threading.RLock()
        self.progress: dict[str, Any] | None = None
        self._cancel_event: threading.Event | None = None
        self._cancel_pending_until: float = 0.0
        # 按 task_id 跟踪多窗口审核任务：排队状态、队列位置和取消目标互相隔离
        self._audit_tasks: dict[str, dict[str, Any]] = {}
        self._audit_tasks_lock = threading.RLock()
        self._audit_task_seq = 0

    def _set_progress(self, info: dict[str, Any] | None) -> None:
        self.progress = info

    def _audit_task_update(self, task_id: str | None, **fields: Any) -> None:
        if not task_id:
            return
        with self._audit_tasks_lock:
            task = self._audit_tasks.get(task_id)
            if task is not None:
                task.update(fields)

    def _audit_task_mark_cancelled(self, task_id: str | None, message: str = "审核已取消") -> None:
        """把排队任务标记为已取消；/api/audit/cancel 已标记过的保留其原始取消时间。"""
        if not task_id:
            return
        from .util import now_iso

        with self._audit_tasks_lock:
            task = self._audit_tasks.get(task_id)
            if task is None or str(task.get("state") or "") == "cancelled":
                return
            task["state"] = "cancelled"
            task["message"] = message
            task["finished_at"] = now_iso()
            task["finished_ts"] = time.monotonic()

    def _prune_audit_tasks_locked(self) -> None:
        finished = sorted(
            (t for t in self._audit_tasks.values() if t.get("state") in ("completed", "cancelled", "failed")),
            key=lambda t: float(t.get("finished_ts") or 0.0),
            reverse=True,
        )
        for task in finished[40:]:
            self._audit_tasks.pop(str(task.get("task_id") or ""), None)

    def _audit_tasks_snapshot(self) -> list[dict[str, Any]]:
        with self._audit_tasks_lock:
            self._prune_audit_tasks_locked()
            queued = sorted(
                (t for t in self._audit_tasks.values() if t.get("state") == "queued"),
                key=lambda t: int(t.get("seq") or 0),
            )
            positions = {str(t.get("task_id")): idx for idx, t in enumerate(queued, start=1)}
            items: list[dict[str, Any]] = []
            for task in sorted(self._audit_tasks.values(), key=lambda t: int(t.get("seq") or 0)):
                state = str(task.get("state") or "queued")
                items.append(
                    {
                        "task_id": str(task.get("task_id") or ""),
                        "stage": "audit",
                        "case_id": task.get("case_id"),
                        "case_code": str(task.get("case_code") or ""),
                        "patient_name": str(task.get("patient_name") or ""),
                        "scope_label": str(task.get("scope_label") or ""),
                        "state": state,
                        "position": positions.get(str(task.get("task_id"))) if state == "queued" else None,
                        "cancellable": state in ("queued", "running") and not bool(task.get("cancel_requested")),
                        "cancel_requested": bool(task.get("cancel_requested")),
                        "message": str(task.get("message") or ""),
                        "error": str(task.get("error") or ""),
                        "batch_index": task.get("batch_index"),
                        "batch_total": task.get("batch_total"),
                        "batch_success": int(task.get("batch_success") or 0),
                        "batch_skipped": int(task.get("batch_skipped") or 0),
                        "batch_failed": int(task.get("batch_failed") or 0),
                        "batch_processed": task.get("batch_processed"),
                        "created_at": task.get("created_at"),
                        "started_at": task.get("started_at"),
                        "finished_at": task.get("finished_at"),
                    }
                )
            return items

    def _run_audit_locked(
        self,
        *,
        case_id: int,
        case_row: dict[str, Any],
        doc_id: int | None,
        cancel_event: threading.Event,
        batch_index: int | None,
        batch_total: int | None,
        batch_success: int,
        batch_skipped: int,
        batch_processed: int | None,
        batch_failed: int,
        batch_prefix: str,
        scope_label: str,
        task_id: str,
    ) -> tuple[int, bytes, str, dict[str, str]]:
        """在已持有 audit_lock 的前提下执行审核并维护进度/任务状态。"""
        from .util import now_iso

        if task_id and cancel_event.is_set():
            self._audit_task_mark_cancelled(task_id)
            return json_response({"ok": True, "cancelled": True, "error": "审核已取消", "task_id": task_id})
        self._cancel_pending_until = 0.0
        self._cancel_event = cancel_event
        progress_info = {
            "stage": "audit",
            "task_id": task_id or None,
            "case_id": case_id,
            "cancellable": True,
            "batch_index": batch_index,
            "batch_total": batch_total,
            "batch_success": batch_success,
            "batch_skipped": batch_skipped,
            "batch_processed": batch_processed,
            "batch_failed": batch_failed,
            "message": f"正在智能审核{batch_prefix}病例 {case_row.get('case_code') or ''} {case_row.get('patient_name') or ''}（{scope_label}，模型可能耗时 1-2 分钟）…",
        }
        self._set_progress(progress_info)

        if task_id:
            with self._audit_tasks_lock:
                task = self._audit_tasks.get(task_id)
                if task is not None:
                    task.update(
                        state="running",
                        started_at=now_iso(),
                        message=progress_info["message"],
                        batch_success=batch_success,
                        batch_skipped=batch_skipped,
                        batch_processed=batch_processed,
                        batch_failed=batch_failed,
                    )
        task_state = "completed"
        task_error = ""
        task_message = "审核完成"
        try:
            try:
                result = run_audit(self.paths, self.store, self.client, case_id, document_id=doc_id, cancel_event=cancel_event)
            except LlmCancelled:
                task_state = "cancelled"
                task_message = "审核已取消"
                log_warning(self.paths, f"智能审核已取消 case_id={case_id}")
                # 用 200 + cancelled 标记返回，避免浏览器控制台把主动取消记成 HTTP 4xx 错误
                return json_response({"ok": True, "cancelled": True, "error": "审核已取消", "task_id": task_id or None})
            except LlmError as exc:
                task_state = "failed"
                task_error = str(exc)
                task_message = f"审核失败：{exc}"
                log_error(self.paths, f"智能审核失败 case_id={case_id}", exc)
                raise ApiError(502, str(exc)) from exc
            except ValueError as exc:
                task_state = "failed"
                task_error = str(exc)
                task_message = f"审核失败：{exc}"
                log_warning(self.paths, f"智能审核失败 case_id={case_id}: {exc}")
                raise ApiError(400, str(exc)) from exc
            task_message = f"审核完成：发现 {int(result.get('findings_count') or 0)} 条问题"
            return json_response({"ok": True, "result": result, "task_id": task_id or None})
        except Exception as exc:  # noqa: BLE001
            if task_state == "completed":
                task_state = "failed"
                task_error = str(exc)
                task_message = f"审核失败：{exc}"
            raise
        finally:
            if task_id:
                self._audit_task_update(
                    task_id,
                    state=task_state,
                    error=task_error,
                    message=task_message,
                    finished_at=now_iso(),
                    finished_ts=time.monotonic(),
                )
            if self._cancel_event is cancel_event:
                self._cancel_event = None
            self._set_progress(None)

    def close(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 分发
    def handle(self, method: str, path: str, query: dict[str, str], req: RequestHandler) -> tuple[int, bytes, str, dict[str, str]]:
        try:
            if method == "GET":
                return self._get(path, query, req)
            if method == "POST":
                return self._post(path, query, req)
            if method == "PUT":
                return self._put(path, query, req)
            if method == "PATCH":
                return self._patch(path, query, req)
            if method == "DELETE":
                return self._delete(path, query)
            raise ApiError(405, "不支持的请求方法")
        except ApiError as exc:
            log_warning(self.paths, f"API {method} {path} -> {exc.status}: {exc.message}")
            return json_response({"ok": False, "error": exc.message}, exc.status)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            log_error(self.paths, f"API {method} {path} 未处理异常", exc)
            return json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    # ------------------------------------------------------------------ 静态
    @staticmethod
    def _static(name: str) -> tuple[int, bytes, str, dict[str, str]]:
        target = (STATIC_DIR / name).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            raise ApiError(404, "文件不存在")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        return 200, target.read_bytes(), ctype, {"Cache-Control": "no-cache"}

    # ------------------------------------------------------------------ GET
    def _get(self, path: str, query: dict[str, str], req: Any = None) -> tuple[int, bytes, str, dict[str, str]]:
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            name = path.removeprefix("/static/")
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ApiError(404, "文件不存在")
            return self._static(name)
        if path == "/assets/logo.png":
            logo = ASSETS_DIR / "chartproof.png"
            if logo.is_file():
                return 200, logo.read_bytes(), "image/png", {"Cache-Control": "public, max-age=3600"}
            raise ApiError(404, "图标不存在")
        if path == "/api/health":
            return json_response({"ok": True, "service": "chartproof-v8", "version": __version__})
        if path == "/api/overview":
            cases = self.store.list_cases()
            feedback = self.store.list_feedback()
            stats = self.store.llm_call_stats()
            configured = bool(self.client.providers())
            return json_response(
                {
                    "ok": True,
                    "data_dir": str(self.paths.data_dir),
                    "cases": len(cases),
                    "documents": sum(int(c.get("documents") or 0) for c in cases),
                    "findings_pending": sum(int(c.get("findings_pending") or 0) for c in cases),
                    "findings_total": sum(int(c.get("findings_total") or 0) for c in cases),
                    "feedback_pending": sum(1 for f in feedback if f.get("status") == "pending"),
                    "feedback_total": len(feedback),
                    "skills": len(self.store.skills.list()),
                    "skills_enabled": len(self.store.skills.list(enabled_only=True)),
                    "knowledge": len(self.store.knowledge.list()),
                    "knowledge_enabled": len(self.store.knowledge.list(enabled_only=True)),
                    "llm_enabled": self.client.enabled,
                    "llm_configured": configured,
                    "llm_ready": bool(self.client.enabled and configured),
                    "llm_status": self.client.status(),
                    "total_tokens": stats["total_tokens"],
                    "doc_types": [{"code": code, "name": name} for code, name in DOC_TYPES],
                }
            )
        m = re.fullmatch(r"/api/audit-rule-snapshots/(\d+)", path)
        if m:
            snapshot = self.store.get_rule_snapshot(int(m.group(1)))
            if not snapshot:
                raise ApiError(404, "此审核批次的规则原文不可用")
            return json_response(snapshot)
        if path == "/api/cases":
            return json_response({"cases": self.store.list_cases()})
        if path == "/api/nurses":
            return json_response({"ok": True, "nurses": self.store.list_nurses()})
        m = re.fullmatch(r"/api/cases/(\d+)", path)
        if m:
            case_id = _int(m.group(1), 0) or 0
            case = self.store.get_case(case_id)
            if case is None:
                raise ApiError(404, "病例不存在")
            return json_response(
                {
                    "case": case,
                    "documents": self.store.list_documents(case_id),
                    "superseded_documents": self.store.list_superseded_documents(case_id),
                    "findings": self.store.list_findings(case_id),
                    "last_audit": self.store.last_audit_run(case_id),
                }
            )
        m = re.fullmatch(r"/api/documents/(\d+)", path)
        if m:
            doc_id = _int(m.group(1), 0) or 0
            doc = self.store.get_document(doc_id)
            if doc is None:
                raise ApiError(404, "文书不存在")
            pages = self.store.list_pages(doc_id, include_blocks=False)
            return json_response({"document": doc, "pages": pages})
        m = re.fullmatch(r"/api/documents/(\d+)/pages/(\d+)", path)
        if m:
            doc_id, page_index = _int(m.group(1), 0) or 0, _int(m.group(2), 1) or 1
            page = self.store.get_page(doc_id, page_index)
            if page is None:
                raise ApiError(404, "页面不存在")
            doc = self.store.get_document(doc_id) or {}
            return json_response({"document": doc, "page": page})
        m = re.fullmatch(r"/api/documents/(\d+)/pages/(\d+)/image", path)
        if m:
            doc_id, page_index = _int(m.group(1), 0) or 0, _int(m.group(2), 1) or 1
            try:
                image_path = ensure_page_image(self.paths, self.store, doc_id, page_index)
            except (KeyError, ValueError) as exc:
                raise ApiError(404, str(exc)) from exc
            try:
                st = image_path.stat()
                etag = f'"{image_path.name}-{st.st_size}-{st.st_mtime_ns}"'
            except OSError:
                etag = f'"{image_path.name}"'
            cache_headers = {"Cache-Control": "private, max-age=3600", "ETag": etag}
            req_headers = getattr(req, "headers", None)
            inm = str(req_headers.get("If-None-Match") or "").strip() if req_headers is not None else ""
            if inm and (inm == etag or inm == f"W/{etag}" or etag in [p.strip() for p in inm.split(",")]):
                return 304, b"", "image/jpeg", cache_headers
            return 200, image_path.read_bytes(), "image/jpeg", cache_headers
        if path == "/api/skills":
            builtin_ids = builtin_skill_ids()
            all_items = [{**s, "builtin": s["id"] in builtin_ids} for s in self.store.skills.list()]
            items = all_items
            doc_type = (query.get("doc_type") or "").strip().upper()
            enabled_filter = (query.get("enabled") or "").strip().lower()
            if doc_type:
                items = [s for s in items if "*" in s.get("doc_types", []) or doc_type in [str(x).upper() for x in s.get("doc_types", [])]]
            if enabled_filter in ("true", "1", "yes"):
                items = [s for s in items if s.get("enabled", True)]
            elif enabled_filter in ("false", "0", "no"):
                items = [s for s in items if not s.get("enabled", True)]
            return json_response({"skills": items, "total": len(all_items), "filtered": len(items)})
        m = re.fullmatch(r"/api/skills/([^/]+)", path)
        if m:
            entry = self.store.skills.get(urllib.parse.unquote(m.group(1)))
            if entry is None:
                raise ApiError(404, "技能不存在")
            entry = {**entry, "builtin": entry["id"] in builtin_skill_ids()}
            return json_response({"skill": entry, "versions": self.store.skills.versions(entry["id"])})
        m = re.fullmatch(r"/api/skills/([^/]+)/versions", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            return json_response({"versions": self.store.skills.versions(entry_id)})
        if path == "/api/kb":
            builtin_kb_ids = builtin_knowledge_ids()
            items = [{**e, "builtin": e["id"] in builtin_kb_ids} for e in self.store.knowledge.list()]
            keyword = (query.get("keyword") or "").strip().lower()
            doc_type = (query.get("doc_type") or "").strip().upper()
            enabled_filter = (query.get("enabled") or "").strip().lower()
            out = []
            for item in items:
                if doc_type and not ("*" in item.get("doc_types", []) or doc_type in [str(x).upper() for x in item.get("doc_types", [])]):
                    continue
                if enabled_filter in ("true", "1", "yes") and not item.get("enabled", True):
                    continue
                if enabled_filter in ("false", "0", "no") and item.get("enabled", True):
                    continue
                haystack = (item["id"] + " " + item["title"] + " " + item["category"] + " " + item["body"] + " " + " ".join(item.get("tags") or [])).lower()
                if keyword and keyword not in haystack:
                    continue
                out.append(item)
            return json_response({"knowledge": out, "total": len(items)})
        m = re.fullmatch(r"/api/kb/([^/]+)", path)
        if m:
            entry = self.store.knowledge.get(urllib.parse.unquote(m.group(1)))
            if entry is None:
                raise ApiError(404, "知识条目不存在")
            entry = {**entry, "builtin": entry["id"] in builtin_knowledge_ids()}
            return json_response({"entry": entry, "versions": self.store.knowledge.versions(entry["id"])})
        m = re.fullmatch(r"/api/kb/([^/]+)/versions", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            return json_response({"versions": self.store.knowledge.versions(entry_id)})
        if path == "/api/feedback":
            status = (query.get("status") or "").strip() or None
            items = self.store.list_feedback(status=status)
            for item in items:
                if item.get("finding_id") and not item.get("finding_title"):
                    f = self.store.get_finding(int(item["finding_id"]))
                    if f:
                        item["finding_title"] = f.get("title")
                        item["finding_reason"] = f.get("reason")
                        item["finding_evidence"] = f.get("evidence")
                item["doc_type_name"] = DOC_TYPE_NAMES.get(str(item.get("doc_type") or ""), str(item.get("doc_type") or ""))
            return json_response({"feedback": items})
        if path == "/api/live":
            snap = self.client.live_snapshot()
            return json_response({"ok": True, "progress": self.progress, "tasks": self._audit_tasks_snapshot(), **snap})
        if path == "/api/settings":
            return json_response(self._settings_payload())
        if path == "/api/llm/calls":
            limit = max(1, min(1000, _int(query.get("limit"), 500) or 500))
            rows = self.store.list_llm_calls(limit=limit)
            for row in rows:
                _format_llm_call(row)
                if row.get("case_id"):
                    case = self.store.get_case(int(row["case_id"]))
                    row["case_code"] = (case or {}).get("case_code") or ""
            return json_response({"calls": rows, "summary": self.store.llm_call_stats(), "status": self.client.status(), "llm_enabled": self.client.enabled})
        if path == "/api/logs":
            lines = max(1, min(1000, _int(query.get("lines"), 200) or 200))
            return json_response({"lines": recent_log_lines(self.paths, lines), "path": str(self.paths.logs_dir / "v8.log")})
        m = re.fullmatch(r"/api/llm/calls/(\d+)", path)
        if m:
            detail = self.store.llm_call_detail(_int(m.group(1), 0) or 0)
            if detail is None:
                raise ApiError(404, "调用记录不存在")
            _format_llm_call(detail["call"])
            return json_response(detail)
        raise ApiError(404, "接口不存在")

    # ------------------------------------------------------------------ 写操作公共
    def _settings_payload(self) -> dict[str, Any]:
        settings = load_settings(self.paths)
        providers = self.client.providers()
        configs = provider_configs(self.paths)
        return {
            "settings": settings,
            "status": self.client.status(),
            # 当前实际生效（已配置密钥）的模型
            "providers": [
                {"key": p["key"], "name": p["name"], "model": p["model"], "base_url": p.get("base_url") or "", "has_key": True}
                for p in providers
            ],
            # 配置文件中全部模型（含未填密钥），不返回任何密钥明文
            "all_provider_configs": configs,
            "provider_source": provider_config_source(self.paths),
            "provider_config_path": str(self.paths.config_dir / "llm_defaults.json"),
            "key_file": str(self.paths.config_dir / "llm.key"),
            "data_dir": str(self.paths.data_dir),
            "doc_types": [{"code": code, "name": name} for code, name in DOC_TYPES],
            "call_type_labels": CALL_TYPE_LABELS,
        }

    def _read_upload(self, req: RequestHandler) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
        content_type = req.headers.get("Content-Type") or ""
        if "multipart/form-data" not in content_type:
            raise ApiError(400, "上传请求必须是 multipart/form-data")
        body = req.read_body(MAX_UPLOAD_BYTES)
        header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8", errors="replace")
        try:
            message = BytesParser(policy=email_policy).parsebytes(header + body)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(400, "上传内容无法解析") from exc
        if not message.is_multipart():
            raise ApiError(400, "上传内容无法解析")
        fields: dict[str, str] = {}
        files: list[tuple[str, bytes]] = []
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if filename is not None:
                files.append((str(filename), payload))
            elif name:
                fields[str(name)] = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        return fields, files

    # ------------------------------------------------------------------ POST
    def _post(self, path: str, query: dict[str, str], req: RequestHandler) -> tuple[int, bytes, str, dict[str, str]]:
        if path == "/api/import":
            _fields, files = self._read_upload(req)
            if not files:
                raise ApiError(400, "请选择至少一个 PDF 文件")
            with self.lock:
                self._set_progress({"stage": "import", "current": 0, "total": len(files), "message": f"正在解析并导入 {len(files)} 份 PDF…"})
                try:
                    payload = auto_import_pdf_batch(self.paths, self.store, files, on_progress=self._set_progress)
                finally:
                    self._set_progress(None)
            return json_response(payload)
        if path == "/api/cases":
            data = req.read_json()
            with self.lock:
                case = self.store.create_case(data)
            return json_response({"ok": True, "case": case})
        m = re.fullmatch(r"/api/cases/(\d+)/documents", path)
        if m:
            case_id = _int(m.group(1), 0) or 0
            if self.store.get_case(case_id) is None:
                raise ApiError(404, "病例不存在")
            _fields, files = self._read_upload(req)
            if not files:
                raise ApiError(400, "请选择至少一个 PDF 文件")
            with self.lock:
                try:
                    payload = auto_import_pdf_batch(self.paths, self.store, files, on_progress=self._set_progress, fallback_case_id=case_id)
                finally:
                    self._set_progress(None)
            return json_response(payload)
        m = re.fullmatch(r"/api/cases/(\d+)/audit", path)
        if m:
            from .util import now_iso

            case_id = _int(m.group(1), 0) or 0
            case_row = self.store.get_case(case_id)
            if case_row is None:
                raise ApiError(404, "病例不存在")
            body = req.read_json()
            doc_id: int | None = None
            if body.get("document_id") not in (None, ""):
                doc_id = _int(body.get("document_id"), None)
                if doc_id is None:
                    raise ApiError(400, "文书参数不正确")
            batch_index = _int(body.get("batch_index"), None)
            batch_total = _int(body.get("batch_total"), None)
            batch_success = max(0, _int(body.get("batch_success"), 0) or 0)
            batch_skipped = max(0, _int(body.get("batch_skipped"), 0) or 0)
            batch_failed = max(0, _int(body.get("batch_failed"), 0) or 0)
            batch_processed = _int(body.get("batch_processed"), None)
            batch_prefix = ""
            if batch_index and batch_total and batch_total >= 1 and 1 <= batch_index <= batch_total:
                batch_prefix = f"第 {batch_index}/{batch_total} 个新病例："
            task_id = str(body.get("task_id") or "").strip()
            if task_id:
                task_id = re.sub(r"[^A-Za-z0-9_.:-]", "", task_id)[:80] or uuid.uuid4().hex
            cancel_event = threading.Event()
            focus_doc = self.store.get_document(doc_id) if doc_id else None
            scope_label = f"《{focus_doc.get('title') or ''}》" if focus_doc else "全量"
            if task_id:
                with self._audit_tasks_lock:
                    self._prune_audit_tasks_locked()
                    self._audit_task_seq += 1
                    self._audit_tasks[task_id] = {
                        "task_id": task_id,
                        "seq": self._audit_task_seq,
                        "case_id": case_id,
                        "case_code": str(case_row.get("case_code") or ""),
                        "patient_name": str(case_row.get("patient_name") or ""),
                        "scope_label": scope_label,
                        "state": "queued",
                        "cancel_event": cancel_event,
                        "cancel_requested": False,
                        "message": f"{batch_prefix}已进入审核队列，等待前一个审核完成…" if batch_prefix else "已进入审核队列，等待前一个审核完成…",
                        "batch_index": batch_index,
                        "batch_total": batch_total,
                        "batch_success": batch_success,
                        "batch_skipped": batch_skipped,
                        "batch_failed": batch_failed,
                        "batch_processed": batch_processed,
                        "created_at": now_iso(),
                        "started_at": None,
                        "finished_at": None,
                        "finished_ts": 0.0,
                        "error": "",
                    }
            else:
                # 兼容旧接口/旧客户端：无 task_id 时沿用全局取消事件与提前取消竞态窗口
                if time.monotonic() < self._cancel_pending_until:
                    cancel_event.set()
            common = {
                "case_id": case_id,
                "case_row": case_row,
                "doc_id": doc_id,
                "cancel_event": cancel_event,
                "batch_index": batch_index,
                "batch_total": batch_total,
                "batch_success": batch_success,
                "batch_skipped": batch_skipped,
                "batch_processed": batch_processed,
                "batch_failed": batch_failed,
                "batch_prefix": batch_prefix,
                "scope_label": scope_label,
            }
            if task_id:
                # 排队任务使用可中断的加锁等待：取消排队后本请求立即返回 cancelled，不阻塞到前一个审核结束
                acquired = False
                try:
                    while not cancel_event.is_set():
                        if self.audit_lock.acquire(timeout=0.1):
                            acquired = True
                            break
                    if cancel_event.is_set():
                        # 包括“刚拿到锁的瞬间被取消”：不能进入审核，且 finally 必须释放已持有的锁
                        self._audit_task_mark_cancelled(task_id)
                        return json_response({"ok": True, "cancelled": True, "error": "审核已取消", "task_id": task_id})
                    return self._run_audit_locked(**common, task_id=task_id)
                finally:
                    if acquired:
                        self.audit_lock.release()
            # 取消事件与进度必须在持有 audit_lock 后登记：否则排队的第二个审核请求会换掉正在运行的取消事件，
            # 先结束的请求还会清掉后一个请求的进度。
            with self.audit_lock:
                return self._run_audit_locked(**common, task_id="")
        m = re.fullmatch(r"/api/cases/(\d+)/findings/adopt", path)
        if m:
            case_id = _int(m.group(1), 0) or 0
            if self.store.get_case(case_id) is None:
                raise ApiError(404, "病例不存在")
            ids = [n for n in (_int(x, 0) for x in (req.read_json().get("finding_ids") or [])) if n]
            if not ids:
                raise ApiError(400, "请选择要沿用上次结论的问题")
            with self.lock:
                try:
                    result = self.store.adopt_prior_decisions(case_id, ids)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, **result})
        m = re.fullmatch(r"/api/documents/(\d+)/supersede", path)
        if m:
            old_id = _int(req.read_json().get("old_document_id"), 0) or 0
            with self.lock:
                try:
                    result = self.store.supersede_document(_int(m.group(1), 0) or 0, old_id)
                except KeyError as exc:
                    raise ApiError(404, str(exc.args[0] if exc.args else exc)) from exc
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, **result})
        if path == "/api/audit/cancel":
            body = req.read_json()
            task_id = str(body.get("task_id") or "").strip()
            if task_id:
                from .util import now_iso

                with self._audit_tasks_lock:
                    task = self._audit_tasks.get(task_id)
                    if task is None or task.get("state") not in ("queued", "running"):
                        return json_response({"ok": True, "cancelled": False, "task_id": task_id, "error": "审核任务不存在或已结束"})
                    event = task.get("cancel_event")
                    if isinstance(event, threading.Event):
                        event.set()
                    task["cancel_requested"] = True
                    if task.get("state") == "queued":
                        task["state"] = "cancelled"
                        task["message"] = "审核已取消"
                        task["finished_at"] = now_iso()
                        task["finished_ts"] = time.monotonic()
                    # 运行中的任务由 _run_audit_locked 结束时写入最终的 cancelled 状态
                    state = str(task.get("state") or "")
                return json_response({"ok": True, "cancelled": True, "task_id": task_id, "state": state})
            event = self._cancel_event
            if event is not None:
                event.set()
            else:
                self._cancel_pending_until = time.monotonic() + 10.0
            return json_response({"ok": True, "cancelled": event is not None})
        if path == "/api/feedback":
            data = req.read_json()
            try:
                with self.lock:
                    fb = self.store.create_feedback(data)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "feedback": fb})
        m = re.fullmatch(r"/api/feedback/(\d+)/draft", path)
        if m:
            fid = _int(m.group(1), 0) or 0
            if self.store.get_feedback(fid) is None:
                raise ApiError(404, "反馈不存在")
            # 反馈草稿调用远端大模型耗时较长，不占用全局写锁，避免阻塞新建病例/上传/改状态
            try:
                draft = generate_feedback_draft(self.paths, self.store, self.client, fid)
            except LlmError as exc:
                raise ApiError(502, str(exc)) from exc
            except (ValueError, KeyError) as exc:
                raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "draft": draft})
        m = re.fullmatch(r"/api/feedback/(\d+)/apply", path)
        if m:
            fid = _int(m.group(1), 0) or 0
            body = req.read_json()
            draft = body.get("draft") if isinstance(body.get("draft"), dict) else body
            with self.lock:
                try:
                    result = apply_feedback_draft(self.store, fid, draft)
                except KeyError as exc:
                    raise ApiError(404, str(exc)) from exc
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "result": result})
        if path == "/api/skills":
            body = req.read_json()
            from .store import normalize_doc_types

            with self.lock:
                try:
                    doc_types = normalize_doc_types(body.get("doc_types"), strict=True, default=["*"])
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                entry = self.store.skills.save(
                    None,
                    meta={
                        "name": str(body.get("name") or "审核技能").strip() or "审核技能",
                        "doc_types": doc_types,
                        "enabled": bool(body.get("enabled", True)),
                    },
                    body=str(body.get("body") or ""),
                )
            return json_response({"ok": True, "skill": entry})
        if path == "/api/kb":
            body = req.read_json()
            from .store import normalize_doc_types

            with self.lock:
                try:
                    doc_types = normalize_doc_types(body.get("doc_types"), strict=True, default=["*"])
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                entry = self.store.knowledge.save(
                    None,
                    meta={
                        "title": str(body.get("title") or "知识条目").strip() or "知识条目",
                        "category": str(body.get("category") or "专科经验").strip() or "专科经验",
                        "doc_types": doc_types,
                        "tags": body.get("tags") or [],
                        "enabled": bool(body.get("enabled", True)),
                    },
                    body=str(body.get("body") or ""),
                )
            return json_response({"ok": True, "entry": entry})
        m = re.fullmatch(r"/api/(skills|kb)/([^/]+)/restore", path)
        if m:
            skill = m.group(1) == "skills"
            collection = self.store.skills if skill else self.store.knowledge
            entry_id = urllib.parse.unquote(m.group(2))
            body = req.read_json()
            version = _int(body.get("version"), 0) or 0
            with self.lock:
                current = collection.get(entry_id)
                content = collection.version_content(entry_id, version)
                if not current or not content:
                    raise ApiError(404, "版本不存在")
                if "expected_version" in body and _int(body["expected_version"], 0) != current["version"]:
                    raise ApiError(409, "当前版本已变化，请重新打开条目核对后再回滚")
                meta, md_body = parse_markdown(content["content"], default_id=entry_id)
                # 与历史列表的确认提示一致，未记录启停状态的旧版本沿用当前状态。
                restore_meta = {"doc_types": meta.get("doc_types") or ["*"], "enabled": content["enabled"]}
                if skill:
                    restored_name = str(meta.get("name") or meta.get("title") or "").strip()
                    if restored_name:
                        restore_meta["name"] = restored_name
                else:
                    restore_meta.update({
                        "title": meta.get("title") or meta.get("name") or entry_id,
                        "category": meta.get("category") or "专科经验",
                        "tags": meta.get("tags") or [],
                    })
                entry = collection.save(entry_id, meta=restore_meta, body=md_body, note=f"回滚到 v{version}")
            return json_response({"ok": True, "skill" if skill else "entry": entry})
        if path == "/api/nurses":
            body = req.read_json()
            with self.lock:
                try:
                    if "names" in body:
                        created, skipped = self.store.add_nurses(body.get("names") or [])
                        return json_response({"ok": True, "nurses": self.store.list_nurses(), "created": created, "skipped": skipped})
                    nurse = self.store.create_nurse(str(body.get("name") or ""), body.get("aliases") or [])
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "nurse": nurse, "nurses": self.store.list_nurses()})
        if path == "/api/rectification/preview":
            body = req.read_json()
            # 整改预览需执行多页 OCR，内部已有 _OCR_LOCK/_SIGNATURE_CACHE_LOCK/store._lock，不占用全局写锁
            try:
                payload = build_rectification_preview(
                    self.paths,
                    self.store,
                    body.get("case_ids") or [],
                    body.get("statuses"),
                    unexported_only=bool(body.get("unexported_only")),
                )
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            return json_response(payload)
        if path == "/api/rectification/assign":
            body = req.read_json()
            finding_ids = body.get("finding_ids")
            if finding_ids is None and body.get("finding_id") is not None:
                finding_ids = [body.get("finding_id")]
            nurse_id = body.get("nurse_id")
            add_aliases = body.get("add_aliases") or []
            with self.lock:
                try:
                    updated_ids = self.store.assign_findings_nurse(finding_ids or [], nurse_id)
                    nurse = None
                    if nurse_id is not None and str(nurse_id).strip() != "":
                        target_nid = int(nurse_id)
                        if add_aliases:
                            nurse = self.store.update_nurse(target_nid, add_aliases=add_aliases, assigned_ids=updated_ids)
                        else:
                            nurse = self.store.get_nurse(target_nid)
                except KeyError as exc:
                    raise ApiError(404, str(exc)) from exc
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response(
                {
                    "ok": True,
                    "finding_ids": updated_ids,
                    "nurse": nurse,
                    "nurses": self.store.list_nurses(),
                }
            )
        if path == "/api/rectification/pdf":
            body = req.read_json()
            # 整改 PDF 渲染耗时较长，不占用全局写锁；导出成功后通过 store._lock 原子写入问题导出时间
            try:
                data, content_type, filename = export_rectification(
                    self.paths,
                    self.store,
                    str(body.get("mode") or "zip"),
                    body.get("groups"),
                    body.get("statuses"),
                )
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            headers = {
                "Content-Disposition": f"attachment; filename=\"rectification\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
                "Cache-Control": "no-store",
            }
            return 200, data, content_type, headers
        if path == "/api/rectification/export-status":
            body = req.read_json()
            if not isinstance(body.get("exported"), bool):
                raise ApiError(400, "缺少有效的导出状态参数")
            with self.lock:
                try:
                    result = self.store.set_cases_export_status(
                        body.get("case_ids") or [],
                        exported=bool(body["exported"]),
                        statuses=body.get("statuses"),
                    )
                except KeyError as exc:
                    raise ApiError(404, str(exc)) from exc
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, **result, "cases": self.store.list_cases()})
        if path == "/api/settings/test":
            result = self.client.test_connection()
            return json_response(result)
        raise ApiError(404, "接口不存在")

    # ------------------------------------------------------------------ PUT
    def _put(self, path: str, query: dict[str, str], req: RequestHandler) -> tuple[int, bytes, str, dict[str, Any]]:
        if path == "/api/llm/providers":
            body = req.read_json()
            with self.lock:
                try:
                    if body.get("reset_providers"):
                        reset_provider_configs(self.paths)
                    elif "providers" in body:
                        save_provider_configs(self.paths, body.get("providers") or [])
                    keys = body.get("keys") if isinstance(body.get("keys"), dict) else {}
                    clear_keys = body.get("clear_keys") if isinstance(body.get("clear_keys"), list) else []
                    save_api_keys(
                        self.paths,
                        {str(k): str(v) for k, v in keys.items() if isinstance(v, str) and v.strip()},
                        [str(k) for k in clear_keys],
                    )
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "settings": self._settings_payload()})
        return self._update_skill_or_kb(path, req.read_json())

    def _update_skill_or_kb(self, path: str, body: dict[str, Any]) -> tuple[int, bytes, str, dict[str, Any]]:
        from .store import normalize_doc_types

        m = re.fullmatch(r"/api/skills/([^/]+)", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            if self.store.skills.get(entry_id) is None:
                raise ApiError(404, "技能不存在")
            doc_types_meta: dict[str, Any] = {}
            if "doc_types" in body:
                try:
                    doc_types_meta["doc_types"] = normalize_doc_types(body.get("doc_types"), strict=True, default=["*"])
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            with self.lock:
                entry = self.store.skills.save(
                    entry_id,
                    meta={
                        **({"name": str(body.get("name") or "").strip()} if body.get("name") else {}),
                        **doc_types_meta,
                        **({"enabled": bool(body.get("enabled"))} if "enabled" in body else {}),
                    },
                    body=str(body.get("body")) if "body" in body else None,
                )
            return json_response({"ok": True, "skill": entry})
        m = re.fullmatch(r"/api/kb/([^/]+)", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            if self.store.knowledge.get(entry_id) is None:
                raise ApiError(404, "知识条目不存在")
            meta: dict[str, Any] = {}
            if body.get("title"):
                meta["title"] = str(body.get("title")).strip()
            if body.get("category"):
                meta["category"] = str(body.get("category")).strip()
            if "doc_types" in body:
                try:
                    meta["doc_types"] = normalize_doc_types(body.get("doc_types"), strict=True, default=["*"])
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            if "tags" in body:
                meta["tags"] = body.get("tags") or []
            if "enabled" in body:
                meta["enabled"] = bool(body.get("enabled"))
            with self.lock:
                entry = self.store.knowledge.save(entry_id, meta=meta, body=str(body.get("body")) if "body" in body else None)
            return json_response({"ok": True, "entry": entry})
        raise ApiError(404, "接口不存在")

    # ------------------------------------------------------------------ PATCH / DELETE
    def _patch(self, path: str, query: dict[str, str], req: RequestHandler) -> tuple[int, bytes, str, dict[str, Any]]:
        m = re.fullmatch(r"/api/nurses/(\d+)", path)
        if m:
            nurse_id = _int(m.group(1), 0) or 0
            if self.store.get_nurse(nurse_id) is None:
                raise ApiError(404, "护士不存在")
            body = req.read_json()
            with self.lock:
                try:
                    nurse = self.store.update_nurse(
                        nurse_id,
                        name=body.get("name") if "name" in body else None,
                        aliases=body.get("aliases") if "aliases" in body else None,
                        add_aliases=body.get("add_aliases"),
                        remove_aliases=body.get("remove_aliases"),
                    )
                except (ValueError, KeyError) as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "nurse": nurse, "nurses": self.store.list_nurses()})
        if path == "/api/settings":
            body = req.read_json()
            try:
                settings = self.client.update_settings(body)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "settings": settings, "status": self.client.status()})
        m = re.fullmatch(r"/api/cases/(\d+)", path)
        if m:
            case_id = _int(m.group(1), 0) or 0
            if self.store.get_case(case_id) is None:
                raise ApiError(404, "病例不存在")
            with self.lock:
                self.store.update_case(case_id, req.read_json())
            return json_response({"ok": True, "case": self.store.get_case(case_id)})
        m = re.fullmatch(r"/api/documents/(\d+)", path)
        if m:
            doc_id = _int(m.group(1), 0) or 0
            if self.store.get_document(doc_id) is None:
                raise ApiError(404, "文书不存在")
            body = req.read_json()
            with self.lock:
                update_body = {k: v for k, v in body.items() if k != "case_id"}
                has_target = body.get("case_id") not in (None, "")
                target_case_id: int | None = None
                if has_target:
                    target_case_id = _int(body.get("case_id"), None)
                    if target_case_id is None:
                        raise ApiError(400, "目标病例参数不正确")
                # 先校验全部字段再落库：移动文书后若字段非法，不能留下“已移动但返回 400”的半提交状态
                try:
                    self.store.validate_document_update(update_body)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
                if has_target:
                    try:
                        self.store.move_document(doc_id, int(target_case_id))
                    except KeyError as exc:
                        raise ApiError(404, str(exc)) from exc
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
                if update_body:
                    try:
                        self.store.update_document(doc_id, update_body)
                    except ValueError as exc:
                        raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "document": self.store.get_document(doc_id)})
        m = re.fullmatch(r"/api/findings/(\d+)", path)
        if m:
            fid = _int(m.group(1), 0) or 0
            if self.store.get_finding(fid) is None:
                raise ApiError(404, "问题不存在")
            body = req.read_json()
            with self.lock:
                try:
                    if "status" in body or "assigned_nurse_id" not in body:
                        self.store.update_finding_status(fid, str(body.get("status") or "pending"))
                    if "assigned_nurse_id" in body:
                        self.store.assign_findings_nurse([fid], body.get("assigned_nurse_id"))
                except KeyError as exc:
                    raise ApiError(404, str(exc)) from exc
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            return json_response({"ok": True, "finding": self.store.get_finding(fid)})
        m = re.fullmatch(r"/api/feedback/(\d+)", path)
        if m:
            fid = _int(m.group(1), 0) or 0
            if self.store.get_feedback(fid) is None:
                raise ApiError(404, "反馈不存在")
            body = req.read_json()
            changes: dict[str, Any] = {}
            if body.get("status"):
                status_val = str(body.get("status"))
                if status_val not in ("pending", "processed", "dismissed"):
                    raise ApiError(400, "无效的反馈处理状态")
                changes["status"] = status_val
            if body.get("resolution_note") is not None:
                changes["resolution_note"] = str(body.get("resolution_note") or "")
            if body.get("status") in ("processed", "dismissed"):
                from .util import now_iso

                changes["processed_at"] = now_iso()
            elif body.get("status") == "pending":
                # 重新打开反馈：恢复待处理并清空处理时间与上一次处理结果，避免“待处理却显示已处理结果”
                changes["processed_at"] = None
                changes["resolution_target"] = None
                changes["resolution_id"] = None
                changes["resolution_version"] = None
                changes["resolution_note"] = None
                changes["resolution_summary"] = None
            fb = self.store.update_feedback(fid, changes)
            return json_response({"ok": True, "feedback": fb})
        raise ApiError(404, "接口不存在")

    def _delete(self, path: str, query: dict[str, str]) -> tuple[int, bytes, str, dict[str, Any]]:
        m = re.fullmatch(r"/api/nurses/(\d+)", path)
        if m:
            nurse_id = _int(m.group(1), 0) or 0
            with self.lock:
                deleted = self.store.delete_nurse(nurse_id)
            if not deleted:
                raise ApiError(404, "护士不存在")
            return json_response({"ok": True, "nurses": self.store.list_nurses()})
        m = re.fullmatch(r"/api/cases/(\d+)", path)
        if m:
            case_id = _int(m.group(1), 0) or 0
            with self.lock:
                self.store.delete_case(case_id)
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/documents/(\d+)", path)
        if m:
            doc_id = _int(m.group(1), 0) or 0
            with self.lock:
                self.store.delete_document(doc_id)
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/skills/([^/]+)", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            entry = self.store.skills.get(entry_id)
            if entry is None:
                raise ApiError(404, "技能不存在")
            if entry["id"] in builtin_skill_ids():
                raise ApiError(400, "内置技能不可删除，可改为停用")
            with self.lock:
                self.store.skills.delete(entry["id"])
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/kb/([^/]+)", path)
        if m:
            entry_id = urllib.parse.unquote(m.group(1))
            entry = self.store.knowledge.get(entry_id)
            if entry is None:
                raise ApiError(404, "知识条目不存在")
            if entry["id"] in builtin_knowledge_ids():
                raise ApiError(400, "内置知识条目不可删除，可改为停用")
            with self.lock:
                self.store.knowledge.delete(entry["id"])
            return json_response({"ok": True})
        raise ApiError(404, "接口不存在")


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "ChartProofV8/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("CHART_PROOF_V8_DEBUG"):
            super().log_message(fmt, *args)

    def read_body(self, limit: int) -> bytes:
        # 每个请求体只读一次并缓存，确保即使接口没有显式读取 body 也会被排空，
        # 避免 HTTP/1.1 Keep-Alive 连接上残留请求体导致下一个请求出现 501 "Unsupported method"。
        cached = getattr(self, "_body_cache", None)
        if cached is None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0:
                length = 0
            if length > MAX_UPLOAD_BYTES:
                self.close_connection = True
                raise ApiError(413, "请求体过大")
            cached = self.rfile.read(length) if length > 0 else b""
            self._body_cache = cached
        if len(cached) > limit:
            raise ApiError(413, "请求体过大")
        return cached

    def read_json(self) -> dict[str, Any]:
        body = self.read_body(MAX_JSON_BYTES)
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "请求 JSON 格式不正确") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "请求内容必须是 JSON 对象")
        return data

    def _send(self, method: str, status: int, body: bytes, content_type: str, headers: dict[str, str]) -> None:
        try:
            self.send_response(status)
            if status != 304:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in headers.items():
                self.send_header(key, value)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if method != "HEAD" and status != 304:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        self._body_cache = None
        # 先完整读取请求体（缓存），避免任何接口未消费 body 时污染 Keep-Alive 连接
        try:
            self.read_body(MAX_UPLOAD_BYTES)
        except ApiError as exc:
            status, body, content_type, headers = json_response({"ok": False, "error": exc.message}, exc.status)
            self._send(method, status, body, content_type, headers)
            return
        try:
            status, body, content_type, headers = self.server.app.handle(method, parsed.path, query, self)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            status, body, content_type, headers = json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)
        self._send(method, status, body, content_type, headers)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")


class V8Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app: V8App):
        self.app = app
        super().__init__(address, RequestHandler)


def create_server(app: V8App, host: str = HOST, port: int = DEFAULT_PORT) -> V8Server:
    return V8Server((host, port), app)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chartproof_v8", description="ChartProof V8 本地 Web 服务（本地知识库 + 大语言模型）")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data-dir", default=os.environ.get("CHART_PROOF_V8_DATA_DIR", ""))
    args = parser.parse_args(argv)
    paths = V8Paths.detect(args.data_dir or None)
    paths.ensure_dirs()
    app = V8App(paths)
    try:
        server = create_server(app, args.host, args.port)
    except OSError as exc:
        print(f"[错误] 无法监听 {args.host}:{args.port}：{exc}", flush=True)
        app.close()
        return 3
    port = int(server.server_address[1])
    url = f"http://{args.host}:{port}/"
    print("=" * 60, flush=True)
    print(" ChartProof V8 · 护理文书智能审核（本地知识库 + 大语言模型）", flush=True)
    print(f" 访问地址：{url}", flush=True)
    print(f" 数据目录：{paths.data_dir}", flush=True)
    print(f" 模型状态：{app.client.status()}", flush=True)
    print(" 使用期间请保持本窗口开启；按 Ctrl+C 或关闭窗口停止服务。", flush=True)
    print("=" * 60, flush=True)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
