"""ChartProof 本地网页版服务（标准库 http.server，零额外依赖）。

- 只监听本机回环地址 127.0.0.1（除非显式 --allow-lan）；
- 全部业务调用 chartproof.services.*，与桌面版共用同一套 SQLite 数据目录与规则引擎；
- 原生 HTML/CSS/JS 界面，无前端构建步骤、离线可用；
- 通过 `python -m chartproof.web` 或根目录 `启动网页版.bat` 启动。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import socket
import threading
import traceback
import urllib.parse
import uuid
import webbrowser
import zipfile
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from chartproof.config import AppPaths
from chartproof.core.rules.values import format_value
from chartproof.operator import Operator
from chartproof.services.ai import AI_LIVE
from chartproof.services.audit import PROOFREAD, RERUN_RULES
from chartproof.services.demo import load_demo_case
from chartproof.services.exports import ExportService
from chartproof.services.queries import case_stats, document_stats
from chartproof.util import json_loads, now_iso, safe_filename
from chartproof.version import version_info

STATIC_DIR = Path(__file__).resolve().parent / "static"
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BYTES = 500 * 1024 * 1024
HOST = "127.0.0.1"
DEFAULT_PORT = 8765


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Response:
    body: bytes = b""
    status: int = 200
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


def json_response(data: Any, status: int = 200) -> Response:
    body = json.dumps(_jsonable(data), ensure_ascii=False, default=str).encode("utf-8")
    return Response(body=body, status=status, content_type="application/json; charset=utf-8", headers={"Cache-Control": "no-store"})


def text_response(text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> Response:
    return Response(body=text.encode("utf-8"), status=status, content_type=content_type, headers={"Cache-Control": "no-store"})


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _int(value: Any, name: str = "参数", default: int | None = None) -> int:
    if value is None or value == "":
        if default is not None:
            return default
        raise ApiError(400, f"缺少{name}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, f"{name}格式不正确") from exc


def _bool(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off", "否")


def _version_info(ctx: Any) -> dict[str, Any]:
    try:
        info = version_info(ctx)
        return {k: info.get(k) for k in ("app_version", "schema_version", "presets_version", "rules_total", "problem_types", "templates_total")}
    except Exception:  # noqa: BLE001
        return {}


def default_operator(ctx: Any) -> Operator:
    """打开即用：沿用记住的启用名册人员；否则使用本机默认操作人。"""
    ctx.refresh_settings()
    last_id = ctx.settings.get("operator.last_staff_id")
    if last_id:
        row = ctx.repo.get("staff", int(last_id))
        if row and row.get("enabled"):
            try:
                return ctx.session.select(int(last_id), remember=True)
            except Exception:  # noqa: BLE001
                pass
    return Operator(name="本机操作人", temporary=True)


class WebApp:
    """网页版应用对象：无状态路由 + 复用 AppContext 服务。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.lock = threading.RLock()
        ctx.set_operator(default_operator(ctx))

    # ------------------------------------------------------------------ 路由入口
    def handle(self, method: str, path: str, query: dict[str, str], req: BaseHTTPRequestHandler) -> Response:
        if method == "GET":
            return self._get(path, query)
        if method == "POST":
            return self._post(path, query, req)
        if method == "PATCH":
            return self._patch(path, query, req)
        if method == "DELETE":
            return self._delete(path, query)
        raise ApiError(405, "不支持的请求方法")

    # ------------------------------------------------------------------ GET
    def _get(self, path: str, query: dict[str, str]) -> Response:
        ctx = self.ctx
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path == "/favicon.ico":
            return self._static_file(ASSETS_DIR / "chartproof.ico", "image/x-icon")
        if path == "/assets/logo.png":
            return self._static_file(ASSETS_DIR / "chartproof.png", "image/png")
        if path.startswith("/static/"):
            name = path.removeprefix("/static/")
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ApiError(404, "文件不存在")
            return self._static(name)
        if path == "/api/health":
            return json_response({"ok": True, "service": "chartproof-web", "time": now_iso(), "version": _version_info(ctx).get("app_version", "")})
        if path == "/api/overview":
            return json_response(self._overview())
        if path == "/api/cases":
            return json_response({"cases": self._cases(query)})
        m = re.fullmatch(r"/api/cases/(\d+)", path)
        if m:
            return json_response(self._case_workspace(_int(m.group(1), "患者组")))
        m = re.fullmatch(r"/api/documents/(\d+)", path)
        if m:
            return json_response(self._document_detail(_int(m.group(1), "文书")))
        m = re.fullmatch(r"/api/documents/(\d+)/pages/(\d+)/image", path)
        if m:
            return self._page_image(_int(m.group(1), "文书"), _int(m.group(2), "页码"))
        m = re.fullmatch(r"/api/cases/(\d+)/print", path)
        if m:
            return self._print_html([_int(m.group(1), "患者组")], query)
        if path == "/api/print":
            ids = [int(x) for x in (query.get("ids") or "").split(",") if x.strip().isdigit()]
            if not ids:
                raise ApiError(400, "请先选择要打印的患者组")
            return self._print_html(ids, query)
        m = re.fullmatch(r"/api/cases/(\d+)/export", path)
        if m:
            return self._export(_int(m.group(1), "患者组"), query)
        if path == "/api/rules":
            return json_response(self._rules(query))
        if path == "/api/templates":
            return json_response({"templates": self._templates()})
        if path == "/api/settings":
            return json_response(self._settings())
        if path == "/api/backups":
            with self.lock:
                rows = ctx.backup.list_backups()
            return json_response({"backups": rows, "backup_root": str(ctx.backup.backup_root())})
        if path == "/api/dictionaries":
            return json_response(self._dictionaries())
        if path == "/api/staff":
            return json_response({"staff": ctx.staff.list()})
        if path == "/api/logs":
            limit = min(max(_int(query.get("limit"), "limit", 80), 1), 500)
            rows = ctx.audit.list(limit=limit)
            for row in rows:
                row["action_label"] = ctx.audit.describe(row)
            return json_response({"logs": rows})
        if path == "/api/search":
            keyword = (query.get("q") or "").strip()
            case_id = _int(query.get("case_id"), "患者组", 0) or None
            rows = ctx.documents.search_text(keyword, case_id=case_id, limit=100) if keyword else []
            return json_response({"results": rows})
        if path == "/api/ai/live":
            return json_response({"ok": True, **AI_LIVE.snapshot(), "llm_enabled": ctx.settings.llm_enabled})
        if path == "/api/ai/calls":
            return json_response(self._ai_calls_payload(query))
        m = re.fullmatch(r"/api/ai/calls/(\d+)", path)
        if m:
            detail = ctx.ai.call_detail(_int(m.group(1), "模型调用记录"))
            if detail is None:
                raise ApiError(404, "模型调用记录不存在")
            return json_response(detail)
        raise ApiError(404, "接口不存在")

    # ------------------------------------------------------------------ POST
    def _post(self, path: str, query: dict[str, str], req: BaseHTTPRequestHandler) -> Response:
        ctx = self.ctx
        op = ctx.operator
        if path == "/api/cases":
            body = req.read_json()
            with self.lock:
                case_id = ctx.cases.create(body, operator=op)
            return json_response({"ok": True, "case_id": case_id, "case": ctx.cases.get(case_id)})
        if path == "/api/demo":
            with self.lock:
                result = load_demo_case(ctx, operator=op)
            return json_response({"ok": True, **result})
        if path == "/api/import":
            fields, files = req.read_multipart()
            return json_response(self._import_files(fields, files))
        if path == "/api/cases/proofread":
            body = req.read_json()
            ids = [int(i) for i in (body.get("case_ids") or []) if str(i).isdigit()]
            if not ids:
                raise ApiError(400, "请先选择要校对的患者组")
            done = []
            with self.lock:
                for case_id in ids:
                    ctx.audit.record(PROOFREAD, operator=op, object_type="case", object_id=case_id, detail={"source": "网页版批量校对"})
                    summary = ctx.proofreader.proofread_case(case_id, operator=op)
                    done.append({"case_id": case_id, "issues": summary.get("issues"), "reviews": summary.get("reviews"), "elapsed": summary.get("elapsed")})
            return json_response({"ok": True, "results": done})
        m = re.fullmatch(r"/api/cases/(\d+)/proofread", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            body = req.read_json()
            document_id = _int(body.get("document_id"), "文书", 0) or None
            with self.lock:
                ctx.audit.record(PROOFREAD, operator=op, object_type="case", object_id=case_id, detail={"document_id": document_id, "source": "网页版"})
                summary = ctx.proofreader.proofread_case(case_id, only_document=document_id, operator=op)
            return json_response({"ok": True, "summary": self._slim_proofread(summary)})
        m = re.fullmatch(r"/api/cases/(\d+)/profile", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            body = req.read_json()
            with self.lock:
                ctx.cases.set_profile(case_id, body, operator=op)
                rerun = bool(ctx.settings.get("rules.recheck_profile_rules", True))
                if rerun:
                    ctx.proofreader.rerun_rules(case_id, operator=op)
            return json_response({"ok": True, "rerun": rerun})
        m = re.fullmatch(r"/api/cases/(\d+)/expected", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            body = req.read_json()
            doc_type_id = _int(body.get("doc_type_id"), "文书类型")
            status = str(body.get("status") or "")
            note = (body.get("note") or "").strip() or None
            with self.lock:
                ctx.expected.confirm(case_id, doc_type_id, status, operator=op, note=note)
                ctx.proofreader.rerun_rules(case_id, operator=op)
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/cases/(\d+)/issues", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            body = req.read_json()
            description = (body.get("description") or "").strip()
            if not description:
                raise ApiError(400, "问题说明不能为空")
            document_id = _int(body.get("document_id"), "文书", 0) or None
            page_id = _int(body.get("page_id"), "页面", 0) or None
            with self.lock:
                issue_id = ctx.issues.add_manual(
                    case_id,
                    description,
                    document_id=document_id,
                    page_id=page_id,
                    severity=str(body.get("severity") or "警告"),
                    suggestion=str(body.get("suggestion") or ""),
                    remark=(body.get("remark") or "").strip() or None,
                    operator=op,
                )
            return json_response({"ok": True, "issue_id": issue_id})
        m = re.fullmatch(r"/api/cases/(\d+)/void", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            with self.lock:
                ctx.cases.set_void(case_id, True, operator=op)
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/documents/(\d+)/checks", path)
        if m:
            document_id = _int(m.group(1), "文书")
            body = req.read_json()
            rule_no = str(body.get("rule_no") or "").strip()
            status = str(body.get("status") or "")
            if not rule_no:
                raise ApiError(400, "缺少检查项编号")
            doc = ctx.documents.get(document_id)
            if doc is None:
                raise ApiError(404, "文书不存在")
            issue_id = _int(body.get("issue_id"), "问题项", 0) or None
            description = (body.get("description") or "").strip()
            with self.lock:
                if status == "issue_found" and not issue_id:
                    if not description:
                        raise ApiError(400, "请填写发现的问题说明")
                    page = ctx.documents.page(document_id, _int(body.get("page_index"), "页码", 1))
                    issue_id = ctx.issues.add_manual(
                        doc["case_id"], description, document_id=document_id, page_id=page["id"] if page else None, operator=op, remark="人工检查发现"
                    )
                ctx.checks.record(document_id, rule_no, status, operator=op, note=(body.get("note") or "").strip() or None, issue_id=issue_id)
            return json_response({"ok": True, "issue_id": issue_id})
        m = re.fullmatch(r"/api/documents/(\d+)/his-modified", path)
        if m:
            document_id = _int(m.group(1), "文书")
            body = req.read_json()
            with self.lock:
                status = ctx.documents.mark_his_modified(document_id, _bool(body.get("done"), True), operator=op, remark=(body.get("remark") or "").strip() or None)
            return json_response({"ok": True, "status": status})
        if path == "/api/backups":
            with self.lock:
                info = ctx.backup.backup_now("manual", operator=op)
            return json_response({"ok": True, "backup": info})
        if path == "/api/backups/verify":
            body = req.read_json()
            target = self._safe_backup_path(body.get("path"))
            with self.lock:
                ok, errors = ctx.backup.verify(target)
            return json_response({"ok": ok, "errors": errors})
        if path == "/api/backups/restore":
            body = req.read_json()
            target = self._safe_backup_path(body.get("path"))
            with self.lock:
                result = ctx.backup.restore(target, operator=op)
            return json_response({"ok": True, "result": result})
        if path == "/api/ai/test":
            try:
                result = ctx.ai.test_connection(operator=op)
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc), "elapsed": 0}
            return json_response(result)
        raise ApiError(404, "接口不存在")

    # ------------------------------------------------------------------ PATCH / DELETE
    def _patch(self, path: str, query: dict[str, str], req: BaseHTTPRequestHandler) -> Response:
        ctx = self.ctx
        op = ctx.operator
        m = re.fullmatch(r"/api/cases/(\d+)", path)
        if m:
            case_id = _int(m.group(1), "患者组")
            body = req.read_json()
            with self.lock:
                ctx.cases.update(case_id, body, operator=op)
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/documents/(\d+)", path)
        if m:
            document_id = _int(m.group(1), "文书")
            body = req.read_json()
            with self.lock:
                doc = ctx.documents.get(document_id)
                if doc is None:
                    raise ApiError(404, "文书不存在")
                if "doc_type_code" in body:
                    ctx.documents.set_doc_type(document_id, body.get("doc_type_code") or None, operator=op)
                elif "title" in body:
                    title = str(body.get("title") or "").strip()
                    if not title:
                        raise ApiError(400, "文书标题不能为空")
                    ctx.repo.update("document", document_id, {"title": title, "updated_at": now_iso()})
                else:
                    raise ApiError(400, "没有可更新的内容")
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/blocks/(\d+)", path)
        if m:
            block_id = _int(m.group(1), "文字块")
            body = req.read_json()
            text = str(body.get("text") or "").strip()
            if not text:
                raise ApiError(400, "识别文字不能为空")
            with self.lock:
                document_id = ctx.corrections.correct_block(block_id, text, operator=op)
                doc = ctx.documents.get(document_id)
                if doc is None:
                    raise ApiError(404, "文书不存在")
                ctx.proofreader.rerun_rules(doc["case_id"], only_document=document_id, operator=op)
                ctx.audit.record(RERUN_RULES, operator=op, object_type="document", object_id=document_id, detail={"block_id": block_id, "source": "网页版识别校正"})
            return json_response({"ok": True, "document_id": document_id})
        m = re.fullmatch(r"/api/fields/(\d+)", path)
        if m:
            field_id = _int(m.group(1), "字段值")
            body = req.read_json()
            with self.lock:
                if body.get("action") == "confirm":
                    document_id = ctx.corrections.confirm_field(field_id, operator=op)
                else:
                    document_id = ctx.corrections.correct_field(field_id, str(body.get("raw_text") if body.get("raw_text") is not None else ""), operator=op)
                doc = ctx.documents.get(document_id)
                if doc is None:
                    raise ApiError(404, "文书不存在")
                ctx.proofreader.rerun_rules(doc["case_id"], only_document=document_id, operator=op)
                ctx.audit.record(RERUN_RULES, operator=op, object_type="document", object_id=document_id, detail={"field_id": field_id, "source": "网页版字段校正"})
            return json_response({"ok": True, "document_id": document_id})
        m = re.fullmatch(r"/api/issues/(\d+)", path)
        if m:
            issue_id = _int(m.group(1), "问题项")
            body = req.read_json()
            action = str(body.get("action") or "done")
            with self.lock:
                if action == "remark":
                    ctx.issues.remark(issue_id, str(body.get("remark") or "").strip(), operator=op)
                elif action in ("done", "ignored", "reopen"):
                    ctx.issues.mark(issue_id, action, operator=op, remark=(body.get("remark") if "remark" in body else None))
                else:
                    raise ApiError(400, "不支持的处理动作")
            return json_response({"ok": True})
        m = re.fullmatch(r"/api/reviews/(\d+)", path)
        if m:
            review_id = _int(m.group(1), "复核项")
            body = req.read_json()
            outcome = str(body.get("outcome") or "verified")
            with self.lock:
                ctx.reviews.resolve(review_id, outcome, operator=op, note=(body.get("note") or "").strip() or None)
            return json_response({"ok": True})
        if path == "/api/settings":
            body = req.read_json()
            allowed = {"print.show_name": "show_name", "print.show_inpatient_no": "show_inpatient_no", "print.show_bed_no": "show_bed_no"}
            changes = {key: bool(body[field]) for key, field in allowed.items() if field in body}
            if body.get("print_orientation") in ("portrait", "landscape"):
                changes["print.orientation"] = body["print_orientation"]
            if "llm_enabled" in body:
                target = bool(body.get("llm_enabled"))
                currently = ctx.settings.llm_enabled
                changes["llm.enabled"] = target
                if target and not currently:
                    who = op.name if op.is_set else "本机操作人"
                    changes["llm.acknowledged_by"] = who
                    changes["llm.acknowledged_at"] = now_iso()
                    changes["llm.enabled_by"] = who
                    changes["llm.enabled_at"] = now_iso()
                elif not target and currently:
                    changes["llm.enabled_by"] = ""
                    changes["llm.enabled_at"] = ""
            if "llm_mask" in body:
                changes["llm.mask"] = bool(body.get("llm_mask"))
            if "llm_timeout" in body:
                try:
                    changes["llm.timeout"] = max(5, min(600, int(body.get("llm_timeout") or 60)))
                except (TypeError, ValueError) as exc:
                    raise ApiError(400, "大模型单次超时必须是数字（5~600 秒）") from exc
            if "llm_base_url" in body:
                changes["llm.base_url"] = str(body.get("llm_base_url") or "").strip()
            if "llm_text_model" in body:
                changes["llm.text_model"] = str(body.get("llm_text_model") or "").strip()
            with self.lock:
                changed = ctx.settings.update(changes, operator=op)
            return json_response({"ok": True, "changed": changed})
        raise ApiError(404, "接口不存在")

    def _delete(self, path: str, query: dict[str, str]) -> Response:
        raise ApiError(405, "网页版不提供物理删除；请在桌面版“回收站与清理”中处理")

    # ------------------------------------------------------------------ 业务数据组装
    def _overview(self) -> dict[str, Any]:
        ctx = self.ctx
        total = ctx.repo.count("case_group", "is_void = 0")
        return {
            "operator": ctx.operator.name,
            "mode": ctx.settings.mode_label(),
            "llm_enabled": ctx.settings.llm_enabled,
            "data_dir": str(ctx.paths.data_dir),
            "counts": {
                "cases": total,
                "documents": ctx.repo.count("document", "is_void = 0"),
                "issues_pending": ctx.repo.count("issue", "status = 'pending'"),
                "reviews_pending": ctx.repo.count("review_item", "status = 'pending'"),
                "rules": ctx.repo.count("rule", "enabled = 1"),
                "templates": ctx.repo.count("doc_template", "status = 'enabled'"),
                "problem_types": ctx.repo.count("problem_type"),
            },
            "version": _version_info(ctx),
            "doc_types": [{"code": row["code"], "name": row["name"]} for row in ctx.repo.list("doc_type", "enabled = 1", order="sort_order, code")],
        }

    def _cases(self, query: dict[str, str]) -> list[dict[str, Any]]:
        ctx = self.ctx
        keyword = (query.get("keyword") or "").strip()
        conclusion = (query.get("conclusion") or "").strip() or None
        delivery = (query.get("delivery") or "").strip() or None
        rows = ctx.cases.list(keyword=keyword)
        out = []
        for row in rows:
            profile = row.get("profile") or {}
            if conclusion and row["stats"].get("conclusion") != conclusion:
                continue
            if delivery and profile.get("delivery_mode") != delivery:
                continue
            out.append(self._case_brief(row))
        sort = (query.get("sort") or "new").strip()
        if sort == "issues":
            out.sort(key=lambda r: (-sum((r.get("stats") or {}).get("issues", {}).values()), -int(r["id"])))
        return out

    @staticmethod
    def _case_brief(row: dict[str, Any]) -> dict[str, Any]:
        stats = row.get("stats") or {}
        issues = stats.get("issues") or {}
        return {
            "id": row["id"],
            "case_code": row.get("case_code") or "",
            "patient_name": row.get("patient_name") or "",
            "inpatient_no": row.get("inpatient_no") or "",
            "department": row.get("department") or "",
            "bed_no": row.get("bed_no") or "",
            "admission_date": row.get("admission_date") or "",
            "note": row.get("note") or "",
            "profile": row.get("profile") or {},
            "stats": {
                "documents": stats.get("documents", 0),
                "conclusion": stats.get("conclusion") or "未校对",
                "issues": issues,
                "issues_total": sum(issues.values()),
                "issues_pending": issues.get("pending", 0),
                "reviews": stats.get("reviews") or {},
                "reviews_pending": (stats.get("reviews") or {}).get("pending", 0),
                "manual": stats.get("manual") or {},
                "updated_at": stats.get("updated_at") or row.get("updated_at") or "",
            },
        }

    def _case_workspace(self, case_id: int) -> dict[str, Any]:
        ctx = self.ctx
        case = ctx.cases.get(case_id)
        if case is None or case.get("is_void"):
            raise ApiError(404, "患者组不存在或已作废")
        docs = [self._doc_brief(d) for d in ctx.documents.list_for_case(case_id)]
        page_index: dict[int, tuple[int, int]] = {}
        for d in docs:
            for page in ctx.documents.pages(d["id"]):
                page_index[int(page["id"])] = (int(d["id"]), int(page["page_index"]))
        issues = ctx.issues.list(case_id=case_id, limit=1000)
        for row in issues:
            self._locate_fields(row, page_index)
        reviews = ctx.reviews.list(case_id=case_id, limit=1000)
        for row in reviews:
            self._locate_fields(row, page_index)
            row["source_label"] = "AI 提示" if row.get("source") == "ai" else row.get("source") or ""
        expected = ctx.expected.rows(case_id)
        stats = case_stats(ctx.repo, case_id)
        return {
            "case": {
                "id": case["id"],
                "case_code": case.get("case_code") or "",
                "patient_name": case.get("patient_name") or "",
                "inpatient_no": case.get("inpatient_no") or "",
                "department": case.get("department") or "",
                "bed_no": case.get("bed_no") or "",
                "admission_date": case.get("admission_date") or "",
                "note": case.get("note") or "",
                "created_at": case.get("created_at") or "",
                "updated_at": case.get("updated_at") or "",
                "identities": case.get("identities") or [],
            },
            "profile": case.get("profile") or {},
            "stats": {
                "documents": stats.get("documents", 0),
                "conclusion": stats.get("conclusion") or "未校对",
                "issues": stats.get("issues") or {},
                "issues_total": sum((stats.get("issues") or {}).values()),
                "reviews": stats.get("reviews") or {},
                "manual": stats.get("manual") or {},
            },
            "documents": docs,
            "issues": issues,
            "reviews": reviews,
            "expected": expected,
        }

    @staticmethod
    def _locate_fields(row: dict[str, Any], page_index: dict[int, tuple[int, int]]) -> None:
        page_id = row.get("page_id")
        if page_id and int(page_id) in page_index:
            doc_id, idx = page_index[int(page_id)]
            row.setdefault("page_index", idx)
            if not row.get("document_id"):
                row["document_id"] = doc_id
        elif row.get("page_index") is None:
            row["page_index"] = None

    @staticmethod
    def _doc_brief(doc: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": doc["id"],
            "title": doc.get("title") or "",
            "doc_type_id": doc.get("doc_type_id"),
            "doc_type_code": doc.get("doc_type_code"),
            "doc_type_name": doc.get("doc_type_name"),
            "source_type": doc.get("source_type"),
            "page_count": doc.get("page_count") or 0,
            "status": doc.get("status"),
            "status_label": doc.get("status_label"),
            "conclusion": doc.get("conclusion") or "",
            "summary": doc.get("summary_json") or {},
            "import_time": doc.get("import_time") or "",
            "updated_at": doc.get("updated_at") or "",
        }

    def _document_detail(self, document_id: int) -> dict[str, Any]:
        ctx = self.ctx
        doc = ctx.documents.get(document_id)
        if doc is None:
            raise ApiError(404, "文书不存在")
        pages = []
        for page in ctx.documents.pages(document_id):
            blocks = [
                {
                    "id": b["id"],
                    "block_index": b.get("block_index"),
                    "text": b.get("text") or "",
                    "original_text": b.get("original_text"),
                    "confidence": b.get("confidence"),
                    "bbox": b.get("bbox_json") or [],
                    "source": b.get("source") or "",
                    "corrected": bool(b.get("corrected_by")),
                    "corrected_by": b.get("corrected_by"),
                    "corrected_at": b.get("corrected_at"),
                }
                for b in ctx.documents.blocks(page["id"])
            ]
            pipeline = page.get("pipeline") or ("text_pdf" if page.get("is_text_pdf") else "ocr")
            pages.append(
                {
                    "id": page["id"],
                    "page_index": page["page_index"],
                    "width": page.get("width"),
                    "height": page.get("height"),
                    "ocr_status": page.get("ocr_status"),
                    "ocr_status_label": page.get("ocr_status_label") or page.get("ocr_status"),
                    "pipeline": pipeline,
                    "is_text_pdf": pipeline == "text_pdf",
                    "text_layer_status": page.get("text_layer_status") or "",
                    "pipeline_label": "文本层直接提取（无需 OCR）" if pipeline == "text_pdf" else "本地 OCR 识别",
                    "diagnosis": page.get("diagnosis") or "",
                    "has_image": bool(page.get("image_path") or doc.get("source_type") == "pdf"),
                    "blocks": blocks,
                }
            )
        fields = []
        for row in ctx.repo.list("field_value", "document_id = ?", (document_id,), order="field_code, row_index, id"):
            code = row["field_code"]
            value = row.get("normalized_value")
            decoded = json_loads(value, value) if isinstance(value, str) else value
            display = format_value(decoded) if decoded is not None else ""
            if isinstance(decoded, str) and decoded == value and value is not None:
                display = value
            source = row.get("source") or "auto"
            source_label = {"auto": "自动", "ai": "AI（待确认）", "manual": "人工"}.get(source, source)
            if source == "ai" and row.get("confirmed_by"):
                source_label = "AI（已确认）"
            fields.append(
                {
                    "id": row["id"],
                    "field_code": code,
                    "field_label": ctx.presets.field_label(code),
                    "row_index": row.get("row_index") or 0,
                    "raw_text": row.get("raw_text") or "",
                    "display_value": display,
                    "confidence": row.get("confidence"),
                    "quality_ok": row.get("quality_ok"),
                    "source": source,
                    "source_label": source_label,
                    "confirmed_by": row.get("confirmed_by"),
                    "corrected_by": row.get("corrected_by"),
                    "corrected_at": row.get("corrected_at"),
                    "note": row.get("note") or "",
                }
            )
        checks = ctx.checks.checklist(doc) if doc.get("doc_type_code") else []
        runs = []
        for row in ctx.repo.list("rule_run", "case_id = ? AND (document_id = ? OR document_id IS NULL)", (doc["case_id"], document_id), order="id DESC", limit=800):
            runs.append(
                {
                    "id": row["id"],
                    "rule_no": row.get("rule_no") or "",
                    "document_id": row.get("document_id"),
                    "status": row.get("status") or "",
                    "reason": row.get("reason") or "",
                    "run_at": row.get("run_at") or "",
                }
            )
        traces = []
        for row in ctx.audit.traces(document_id=document_id):
            traces.append(
                {
                    "id": row["id"],
                    "operated_at": row.get("operated_at") or "",
                    "action": row.get("action") or "",
                    "action_label": ctx.audit.describe(row),
                    "operator_name": row.get("operator_name") or "",
                    "remark": row.get("remark") or "",
                }
            )
        return {
            "document": self._doc_brief(doc),
            "pages": pages,
            "parse_summary": {
                "pages": len(pages),
                "text_pdf_pages": sum(1 for p in pages if p["is_text_pdf"]),
                "ocr_pages": sum(1 for p in pages if not p["is_text_pdf"]),
            },
            "fields": fields,
            "checks": checks,
            "runs": runs,
            "traces": traces,
            "stats": document_stats(ctx.repo, document_id),
        }

    @staticmethod
    def _slim_proofread(summary: dict[str, Any]) -> dict[str, Any]:
        return {
            "batch_id": summary.get("batch_id"),
            "rules_run": summary.get("rules_run"),
            "issues": summary.get("issues"),
            "reviews": summary.get("reviews"),
            "elapsed": summary.get("elapsed"),
            "documents": summary.get("documents"),
        }

    def _rules(self, query: dict[str, str]) -> dict[str, Any]:
        ctx = self.ctx
        ledger = ctx.rules.ledger()
        keyword = (query.get("keyword") or "").strip().lower()
        tier = (query.get("tier") or "").strip()
        rules = []
        for rule in ledger.rules:
            if keyword and keyword not in rule.rule_no.lower() and keyword not in rule.name.lower():
                continue
            if tier and rule.tier != tier:
                continue
            stat = ledger.stat(rule.rule_no)
            rules.append(
                {
                    "rule_no": rule.rule_no,
                    "name": rule.name,
                    "tier": rule.tier,
                    "rule_family": rule.rule_family,
                    "doc_types": rule.doc_types,
                    "severity": rule.severity,
                    "enabled": rule.enabled,
                    "draft": rule.draft,
                    "status_label": rule.status_label,
                    "confirmation_status": rule.confirmation_status,
                    "problem_types": rule.problem_types,
                    "version": rule.version,
                    "message": rule.message,
                    "suggestion": rule.suggestion,
                    "tests_total": stat.total,
                    "tests_passed": stat.passed,
                    "tests_failed": stat.failed,
                }
            )
        types = []
        for item in ledger.types:
            types.append(
                {
                    "no": item.no,
                    "doc_type_code": item.doc_type_code,
                    "doc_type_name": item.doc_type_name,
                    "name": item.name,
                    "count": item.count,
                    "pct": item.pct,
                    "tier": item.tier,
                    "effective_tier": item.effective_tier,
                    "coverage": item.coverage,
                    "confirmation_status": item.confirmation_status,
                    "rule_nos": [r.rule_no for r in item.rules],
                    "manual_items": item.manual_items,
                }
            )
        return {"summary": ledger.summary(), "rules": rules, "types": types, "quality_standards": ledger.quality_standards}

    def _templates(self) -> list[dict[str, Any]]:
        ctx = self.ctx
        out = []
        for row in ctx.templates.list():
            tpl = row.get("template")
            fields = []
            if tpl is not None:
                fields = [
                    {
                        "field_code": f.field_code,
                        "name": f.name,
                        "data_type": f.data_type,
                        "required": f.required,
                        "repeating": f.repeating,
                        "page_index": f.page_index,
                        "unit": f.unit or "",
                    }
                    for f in tpl.fields
                ]
            out.append(
                {
                    "id": row["id"],
                    "name": row.get("name") or "",
                    "doc_type_code": row.get("doc_type_code") or "",
                    "version": row.get("version") or "",
                    "status": row.get("status") or "",
                    "status_label": row.get("status_label") or "",
                    "is_preset": row.get("is_preset"),
                    "note": row.get("note") or "",
                    "field_count": row.get("field_count") or len(fields),
                    "error": row.get("error") or "",
                    "fields": fields,
                }
            )
        return out

    def _settings(self) -> dict[str, Any]:
        ctx = self.ctx
        return {
            "operator": ctx.operator.name,
            "mode": ctx.settings.mode_label(),
            "llm_enabled": ctx.settings.llm_enabled,
            "data_dir": str(ctx.paths.data_dir),
            "print": ctx.settings.section("print"),
            "quality": ctx.settings.section("quality"),
            "import": ctx.settings.section("import"),
            "backup": {k: v for k, v in ctx.settings.section("backup").items() if k != "location"} | {"location": ctx.settings.get("backup.location", "")},
            "retention": ctx.settings.section("retention"),
            "llm": {
                "enabled": ctx.settings.llm_enabled,
                "timeout": ctx.settings.get("llm.timeout", 60),
                "mask": bool(ctx.settings.get("llm.mask", True)),
                "base_url": ctx.settings.get("llm.base_url", "") or "",
                "text_model": ctx.settings.get("llm.text_model", "") or "",
                "status": ctx.ai.status(),
                "providers": [
                    {"key": p.key, "name": p.name, "model": p.model, "has_key": bool(p.api_key)}
                    for p in ctx.ai.providers()
                ],
            },
            "version": _version_info(ctx),
        }

    def _ai_calls_payload(self, query: dict[str, str]) -> dict[str, Any]:
        ctx = self.ctx
        limit = min(max(_int(query.get("limit"), "条数", 500), 1), 1000)
        rows = ctx.ai.calls(limit=limit)
        summary = {
            "calls": len(rows),
            "ok": sum(1 for r in rows if r.get("status") == "ok"),
            "failed": sum(1 for r in rows if r.get("status") == "failed"),
            "running": sum(1 for r in rows if r.get("status") == "running"),
            "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
            "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in rows),
            "total_tokens": sum(int(r.get("total_tokens") or 0) for r in rows),
        }
        by_type: dict[str, dict[str, Any]] = {}
        for row in rows:
            label = row.get("type_label") or row.get("call_type") or "其他"
            item = by_type.setdefault(label, {"label": label, "calls": 0, "total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0})
            item["calls"] += 1
            item["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
            item["completion_tokens"] += int(row.get("completion_tokens") or 0)
            item["total_tokens"] += int(row.get("total_tokens") or 0)
        return {
            "calls": rows,
            "summary": summary,
            "by_type": sorted(by_type.values(), key=lambda x: -x["total_tokens"]),
            "llm_enabled": ctx.settings.llm_enabled,
            "status": ctx.ai.status(),
            "providers": [
                {"key": p.key, "name": p.name, "model": p.model, "has_key": bool(p.api_key)}
                for p in ctx.ai.providers()
            ],
            "live": AI_LIVE.snapshot(),
        }

    def _dictionaries(self) -> dict[str, Any]:
        ctx = self.ctx
        rows = ctx.dictionaries.list()
        return {"types": ctx.dictionaries.types(), "groups": rows, "count": len(rows)}

    def _safe_backup_path(self, raw: Any) -> Path:
        root = self.ctx.backup.backup_root().resolve()
        if not raw:
            raise ApiError(400, "缺少备份路径")
        target = Path(str(raw)).resolve()
        if not target.is_relative_to(root):
            raise ApiError(400, "只能操作数据目录备份位置内的备份集")
        return target

    # ------------------------------------------------------------------ 上传与导入
    def _import_files(self, fields: dict[str, str], files: list[tuple[str, bytes]]) -> dict[str, Any]:
        ctx = self.ctx
        op = ctx.operator
        if not files:
            raise ApiError(400, "请选择至少一个 PDF 或照片文件")
        case_id = _int(fields.get("case_id"), "患者组", 0) or None
        doc_type = (fields.get("doc_type") or "").strip() or None
        separate = _bool(fields.get("separate_images"), False)
        auto_proofread = _bool(fields.get("auto_proofread"), True)
        tmp = ctx.paths.working_dir / "uploads" / uuid.uuid4().hex[:12]
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            paths: list[Path] = []
            for index, (filename, payload) in enumerate(files):
                base = Path(str(filename).replace("\\", "/")).name or f"file_{index}"
                safe = safe_filename(base, max_len=120, fallback=f"file_{index}")
                target = tmp / f"{index:02d}_{safe}"
                target.write_bytes(payload)
                paths.append(target)
            with self.lock:
                if case_id is None:
                    case_id = ctx.cases.create(
                        {
                            "patient_name": (fields.get("patient_name") or "").strip() or None,
                            "inpatient_no": (fields.get("inpatient_no") or "").strip() or None,
                            "note": "网页版导入时自动新建",
                        },
                        operator=op,
                    )
                results = ctx.documents.import_files(paths, case_id=case_id, operator=op, doc_type=doc_type, separate_images=separate)
                slim = []
                for item in results:
                    slim.append(
                        {
                            "name": item.get("name") or "",
                            "ok": bool(item.get("ok")),
                            "error": item.get("error") or "",
                            "suggestion": item.get("suggestion") or "",
                            "document_id": item.get("document_id"),
                            "suggested_doc_type": item.get("suggested_doc_type"),
                            "page_count": item.get("page_count"),
                        }
                    )
                summary = None
                if auto_proofread and any(item.get("ok") for item in slim):
                    summary = ctx.proofreader.proofread_case(case_id, operator=op)
            return {"ok": any(item["ok"] for item in slim), "case_id": case_id, "results": slim, "proofread": self._slim_proofread(summary) if summary else None}
        finally:
            from chartproof.util import remove_tree

            remove_tree(tmp)

    # ------------------------------------------------------------------ 页面图 / 打印 / 导出
    def _page_image(self, document_id: int, page_index: int) -> Response:
        ctx = self.ctx
        doc = ctx.documents.get(document_id)
        if doc is None:
            raise ApiError(404, "文书不存在")
        page = ctx.documents.page(document_id, page_index)
        if page is None:
            raise ApiError(404, "页面不存在")
        try:
            with self.lock:
                path = ctx.documents.ensure_page_image(doc, page)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(404, f"页面图不可用：{exc}") from exc
        if not path or not Path(path).exists():
            raise ApiError(404, "页面图不存在")
        content_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
        return Response(body=Path(path).read_bytes(), content_type=content_type, headers={"Cache-Control": "no-cache"})

    def _print_html(self, case_ids: list[int], query: dict[str, str]) -> Response:
        ctx = self.ctx
        if len(case_ids) == 1:
            case = ctx.cases.get(case_ids[0])
            if case is None:
                raise ApiError(404, "患者组不存在")
            label = case.get("case_code", "")
        else:
            label = f"批量打印（{len(case_ids)} 个患者组）"
        kinds = [k for k in (query.get("kinds") or "issues,reviews,checks").split(",") if k in ("issues", "reviews", "checks")] or ["issues", "reviews", "checks"]
        show_name = _bool(query.get("show_name"), True)
        show_inpatient = _bool(query.get("show_inpatient_no"), True)
        show_bed = _bool(query.get("show_bed_no"), True)
        orientation = query.get("orientation") if query.get("orientation") in ("portrait", "landscape") else "portrait"
        html = ctx.exports.render_html(
            case_ids,
            kinds=kinds,
            show_name=show_name,
            show_inpatient_no=show_inpatient,
            show_bed_no=show_bed,
            operator_name=ctx.operator.name,
            orientation=orientation,
        )
        bar = (
            "<div class='no-print' style='position:sticky;top:0;background:#0f766e;color:#fff;padding:10px 16px;display:flex;gap:10px;align-items:center;font-family:Microsoft YaHei,sans-serif;'>"
            f"<strong style='font-size:13px;'>打印预览：{label}</strong>"
            "<button onclick='window.print()' style='margin-left:auto;padding:6px 14px;border:0;border-radius:4px;background:#fff;color:#0f766e;font-weight:700;cursor:pointer;'>打印 / 保存为 PDF</button>"
            "<button onclick='window.close()' style='padding:6px 12px;border:1px solid #99f6e4;border-radius:4px;background:transparent;color:#fff;cursor:pointer;'>关闭</button>"
            "</div><style>@media print{.no-print{display:none!important}}</style>"
        )
        if "<body>" in html:
            html = html.replace("<body>", "<body>" + bar, 1)
        return Response(body=html.encode("utf-8"), content_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})

    def _export(self, case_id: int, query: dict[str, str]) -> Response:
        ctx = self.ctx
        op = ctx.operator
        case = ctx.cases.get(case_id)
        if case is None:
            raise ApiError(404, "患者组不存在")
        fmt = (query.get("fmt") or "xlsx").lower()
        include_identity = _bool(query.get("include_identity"), True)
        code = safe_filename(case.get("case_code") or f"case{case_id}", max_len=60)
        out_dir = ctx.paths.exports_dir / "web" / uuid.uuid4().hex[:10]
        out_dir.mkdir(parents=True, exist_ok=True)
        cleanup = True
        try:
            with self.lock:
                if fmt == "pdf":
                    kinds = [k for k in (query.get("kinds") or "issues,reviews,checks").split(",") if k in ("issues", "reviews", "checks")] or ["issues", "reviews", "checks"]
                    orientation = query.get("orientation") if query.get("orientation") in ("portrait", "landscape") else "portrait"
                    name = ExportService.suggest_pdf_name([case.get("case_code") or ""], kinds)
                    path = self._export_pdf_subprocess(case_id, out_dir / name, kinds, include_identity, orientation)
                    return self._download(Path(path), f"chartproof_{code}.pdf", "application/pdf", out_dir)
                if fmt in ("xlsx", "json"):
                    base = ExportService.suggest_structured_name([case.get("case_code") or ""], fmt)
                    written = ctx.exports.export_structured([case_id], out_dir / base, fmt, include_identity=include_identity, operator=op)
                    path = Path(written[0])
                    ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if fmt == "xlsx" else "application/json"
                    return self._download(path, f"chartproof_{code}.{fmt}", ctype, out_dir)
                if fmt == "csv":
                    base = ExportService.suggest_structured_name([case.get("case_code") or ""], "csv")
                    written = ctx.exports.export_structured([case_id], out_dir / base[:-4], "csv", include_identity=include_identity, operator=op)
                    zip_path = out_dir / f"chartproof_{code}_csv.zip"
                    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        for item in written:
                            zf.write(item, arcname=Path(item).name)
                    return self._download(zip_path, f"chartproof_{code}_csv.zip", "application/zip", out_dir)
            raise ApiError(400, "不支持的导出格式")
        finally:
            if cleanup:
                from chartproof.util import remove_tree

                remove_tree(out_dir)

    def _export_pdf_subprocess(self, case_id: int, out_path: Path, kinds: list[str], include_identity: bool, orientation: str) -> Path:
        """Qt 打印引擎只能在主线程使用：用独立子进程导出 PDF，避免在 HTTP 工作线程里调用 Qt。"""
        import subprocess
        import sys

        ctx = self.ctx
        src_dir = Path(__file__).resolve().parents[2]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(src_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        flag = "1" if include_identity else "0"
        cmd = [
            sys.executable,
            "-m",
            "chartproof.web.pdf_export",
            "--data-dir",
            str(ctx.paths.data_dir),
            "--install",
            str(ctx.paths.install),
            "--case-id",
            str(case_id),
            "--out",
            str(out_path),
            "--kinds",
            ",".join(kinds),
            "--show-name",
            flag,
            "--show-inpatient-no",
            flag,
            "--show-bed-no",
            flag,
            "--operator-name",
            ctx.operator.name or "本机操作人",
            "--orientation",
            orientation,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, env=env, cwd=str(src_dir))
        except Exception as exc:  # noqa: BLE001
            raise ApiError(500, f"PDF 导出进程启动失败：{exc}") from exc
        if proc.returncode != 0 or not out_path.exists():
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise ApiError(500, "PDF 导出失败" + (f"：{detail[-1][:200]}" if detail else ""))
        return out_path

    @staticmethod
    def _download(path: Path, download_name: str, content_type: str, _cleanup_dir: Path | None = None) -> Response:
        body = Path(path).read_bytes()
        quoted = urllib.parse.quote(download_name)
        headers = {
            "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        return Response(body=body, content_type=content_type, headers=headers)

    # ------------------------------------------------------------------ 静态文件
    @staticmethod
    def _static(name: str) -> Response:
        target = (STATIC_DIR / name).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            raise ApiError(404, "文件不存在")
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        return Response(body=target.read_bytes(), content_type=content_type, headers={"Cache-Control": "no-cache"})

    @staticmethod
    def _static_file(path: Path, content_type: str) -> Response:
        if not path.is_file():
            raise ApiError(404, "文件不存在")
        return Response(body=path.read_bytes(), content_type=content_type, headers={"Cache-Control": "public, max-age=3600"})


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "ChartProofWeb/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("CHART_PROOF_WEB_DEBUG"):
            super().log_message(fmt, *args)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
            response = self.server.app.handle(method, path, query, self)  # type: ignore[attr-defined]
        except ApiError as exc:
            response = json_response({"ok": False, "error": exc.message}, status=exc.status)
        except KeyError as exc:
            response = json_response({"ok": False, "error": f"对象不存在：{exc.args[0] if exc.args else exc}"}, status=404)
        except ValueError as exc:
            response = json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            response = json_response({"ok": False, "error": f"服务内部错误：{exc}"}, status=500)
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in response.headers.items():
                self.send_header(key, value)
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(response.body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ------------------------------------------------------------------ 请求体读取
    def _content_length(self) -> int:
        try:
            return int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError(400, "Content-Length 格式不正确") from exc

    def _read_body(self, limit: int) -> bytes:
        length = self._content_length()
        if length > limit:
            raise ApiError(413, f"请求体过大（上限 {limit // (1024 * 1024)} MB）")
        return self.rfile.read(length) if length > 0 else b""

    def read_json(self) -> dict[str, Any]:
        body = self._read_body(MAX_JSON_BYTES)
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "请求 JSON 格式不正确") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "请求内容必须是 JSON 对象")
        return data

    def read_multipart(self) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
        content_type = self.headers.get("Content-Type") or ""
        if "multipart/form-data" not in content_type:
            raise ApiError(400, "上传请求必须是 multipart/form-data")
        body = self._read_body(MAX_UPLOAD_BYTES)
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


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: WebApp):
        self.app = app
        super().__init__(server_address, RequestHandler)


def create_server(app: WebApp, host: str = HOST, port: int = DEFAULT_PORT) -> WebServer:
    return WebServer((host, port), app)


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def build_context(data_dir: str | None = None) -> Any:
    from chartproof.ui.context import AppContext

    detected = AppPaths.detect()
    paths = AppPaths(data_dir=Path(data_dir).expanduser().resolve(), install=detected.install) if data_dir else detected
    ctx = AppContext(paths)
    return ctx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chartproof.web", description="ChartProof 本地网页版服务（默认只监听本机 127.0.0.1）")
    parser.add_argument("--host", default=HOST, help="监听地址（默认 127.0.0.1；非回环地址需加 --allow-lan）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"端口（默认 {DEFAULT_PORT}；被占用时自动换下一个端口，除非 --strict-port）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--strict-port", action="store_true", help="端口被占用时直接报错，不自动换端口")
    parser.add_argument("--allow-lan", action="store_true", help="允许监听非回环地址（局域网可访问，请确认网络环境可信）")
    parser.add_argument("--data-dir", default=os.environ.get("CHART_PROOF_DATA_DIR", ""), help="覆盖数据目录（默认读取本机配置或 D:\\ChartProof / C:\\ChartProof）")
    args = parser.parse_args(argv)
    if not _is_loopback(args.host) and not args.allow_lan:
        print("[错误] 默认只允许监听本机 127.0.0.1；如确需局域网访问，请显式加 --allow-lan。", flush=True)
        return 2
    try:
        ctx = build_context(args.data_dir or None)
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 无法打开数据目录或预置数据：{exc}", flush=True)
        return 2
    ctx.startup_maintenance()
    app = WebApp(ctx)
    port = args.port
    server: WebServer | None = None
    last_error: Exception | None = None
    for offset in range(0, 1 if args.strict_port else 30):
        candidate = port + offset
        try:
            server = create_server(app, args.host, candidate)
            port = int(server.server_address[1])
            break
        except OSError as exc:
            last_error = exc
            continue
    if server is None:
        print(f"[错误] 无法监听 {args.host}:{args.port}：{last_error}", flush=True)
        ctx.close()
        return 3
    url = f"http://{args.host}:{port}/"
    print("=" * 60, flush=True)
    print(" ChartProof 护理病例校对审核系统 · 本地网页版", flush=True)
    print(f" 访问地址：{url}", flush=True)
    print(f" 数据目录：{ctx.paths.data_dir}", flush=True)
    print(f" 当前操作人：{ctx.operator.name}　｜　{ctx.settings.mode_label()}", flush=True)
    print(" 只需在浏览器中操作；关闭本窗口或按 Ctrl+C 即停止服务。", flush=True)
    print("=" * 60, flush=True)
    if not args.no_browser and not os.environ.get("CHART_PROOF_WEB_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n正在停止服务…", flush=True)
    finally:
        server.server_close()
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass
    return 0


__all__ = ["ApiError", "RequestHandler", "Response", "WebApp", "WebServer", "build_context", "create_server", "default_operator", "main"]
