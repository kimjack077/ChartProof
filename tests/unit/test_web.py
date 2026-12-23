"""本地网页版：静态页面、核心接口、上传/校对/处理/打印导出/备份/设置与安全边界。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chartproof.config import AppPaths
from chartproof.simdocs import DEFECT_OVERRIDES, build_document, render_pdf
from chartproof.ui.context import AppContext
from chartproof.web.server import WebApp, create_server

FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
needs_cn_font = pytest.mark.skipif(not FONT_PATH.is_file(), reason="本机没有 simhei.ttf，无法生成中文 PDF 模拟样本")


def _http(base: str, path: str, method: str = "GET", body: bytes | None = None, headers: dict[str, str] | None = None):
    req = urllib.request.Request(base + path, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def _json(base: str, path: str, method: str = "GET", payload: dict | None = None):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, data, resp_headers = _http(base, path, method, body, headers)
    try:
        parsed = json.loads(data.decode("utf-8"))
    except ValueError:
        parsed = None
    return status, parsed, resp_headers


def _multipart(fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = "----ChartProofWebTestBoundary7MA4YWxkTrZu0gW"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    for field_name, filename, data in files:
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
            + data
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


@pytest.fixture
def web(tmp_path):
    paths = AppPaths(data_dir=tmp_path / "data", install=Path(__file__).resolve().parents[2])
    ctx = AppContext(paths)
    app = WebApp(ctx)
    server = create_server(app, "127.0.0.1", 0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield {"base": f"http://127.0.0.1:{port}", "ctx": ctx}
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
    ctx.close()


def test_web_static_pages_and_meta(web, tmp_path):
    base = web["base"]
    status, body, headers = _http(base, "/")
    html = body.decode("utf-8")
    assert status == 200 and "护理病例校对审核系统" in html and "/static/app.js" in html and "/static/app.css" in html
    assert "text/html" in headers.get("Content-Type", "")

    status, body, _ = _http(base, "/static/app.js")
    js = body.decode("utf-8")
    assert status == 200 and "load-demo" in js and "api/import" in js
    status, body, _ = _http(base, "/static/app.css")
    assert status == 200 and "detail-grid" in body.decode("utf-8")
    status, body, headers = _http(base, "/assets/logo.png")
    assert status == 200 and body[:4] == b"\x89PNG"

    status, payload, _ = _json(base, "/api/health")
    assert status == 200 and payload["ok"] is True and payload["service"] == "chartproof-web"
    status, payload, _ = _json(base, "/api/overview")
    assert status == 200
    assert payload["operator"] == "本机操作人"  # 打开即用：默认操作人
    assert payload["mode"] == "离线模式" and payload["llm_enabled"] is False
    assert payload["counts"]["problem_types"] == 94 and payload["counts"]["rules"] >= 70
    assert len(payload["doc_types"]) == 12

    # 静态目录穿越与不存在的接口
    status, _body, _ = _http(base, "/static/..%2Fserver.py")
    assert status == 404
    status, payload, _ = _json(base, "/api/cases/99999")
    assert status == 404
    # 备份校验只允许数据目录备份位置内的备份集
    status, payload, _ = _json(base, "/api/backups/verify", "POST", {"path": str(tmp_path / "outside")})
    assert status == 400
    status, payload, _ = _json(base, "/api/not-exists")
    assert status == 404


def test_web_ai_logs_live_and_llm_settings(web):
    from chartproof.services.ai import AI_LIVE

    base = web["base"]
    ctx = web["ctx"]
    status, payload, _ = _json(base, "/api/ai/live")
    assert status == 200 and payload["ok"] is True and payload["llm_enabled"] is False
    assert payload["active"] == [] and "recent" in payload

    # 实时流式状态接口：大模型分析过程中可看到模型名与增量输出
    AI_LIVE.begin(987654, call_type="semantic_rag", label="测试跨文书语义审核")
    AI_LIVE.provider(987654, "SenseNova", "sensenova-6.9-flash")
    AI_LIVE.delta(987654, "正在分析跨文书矛盾")
    status, payload, _ = _json(base, "/api/ai/live")
    assert status == 200 and len(payload["active"]) == 1
    assert payload["active"][0]["text"] == "正在分析跨文书矛盾"
    assert payload["active"][0]["model"] == "sensenova-6.9-flash"
    AI_LIVE.finish(987654, status="ok", usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}, text="分析完成")
    status, payload, _ = _json(base, "/api/ai/live")
    assert payload["active"] == [] and payload["recent"][0]["usage"]["total_tokens"] == 8

    status, payload, _ = _json(base, "/api/ai/calls")
    assert status == 200 and payload["summary"]["calls"] == 0 and payload["summary"]["total_tokens"] == 0
    assert payload["calls"] == [] and "providers" in payload

    status, payload, _ = _json(base, "/api/settings")
    assert status == 200 and payload["llm"]["enabled"] is False and "providers" in payload["llm"]

    # 离线时测试连接给出明确错误，不发起网络请求
    status, payload, _ = _json(base, "/api/ai/test", "POST", {})
    assert status == 200 and payload["ok"] is False and "离线" in payload["error"]

    status, payload, _ = _json(base, "/api/settings", "PATCH", {"llm_enabled": True, "llm_mask": True, "llm_timeout": 120})
    assert status == 200 and "llm.enabled" in payload["changed"]
    status, payload, _ = _json(base, "/api/settings")
    assert payload["llm_enabled"] is True and payload["llm"]["timeout"] == 120
    assert ctx.settings.get("llm.acknowledged_by")
    status, body, _ = _http(base, "/")
    assert "aiLiveBox" in body.decode("utf-8") and "大模型日志" in body.decode("utf-8")

    status, payload, _ = _json(base, "/api/settings", "PATCH", {"llm_enabled": False})
    assert status == 200
    status, payload, _ = _json(base, "/api/settings")
    assert payload["llm_enabled"] is False and ctx.settings.get("llm.enabled_by") == ""

    # 不存在 / 尚未产生的调用详情
    status, payload, _ = _json(base, "/api/ai/calls/99999")
    assert status == 404


@needs_cn_font
def test_web_import_proofread_actions_print_export_backup(web, tmp_path):
    base = web["base"]
    ctx = web["ctx"]
    doc = build_document("TW", DEFECT_OVERRIDES.get("TW", {}))
    pdf_path = render_pdf(doc.pages, tmp_path / "体温单.pdf", title="体温单")
    body, content_type = _multipart(
        {"patient_name": "网页患者", "inpatient_no": "W0001", "auto_proofread": "0"},
        [("files", "体温单.pdf", pdf_path.read_bytes())],
    )
    status, raw, _ = _http(base, "/api/import", "POST", body, {"Content-Type": content_type})
    assert status == 200, raw
    imported = json.loads(raw.decode("utf-8"))
    assert imported["ok"] is True and imported["case_id"]
    assert imported["results"][0]["ok"] is True
    case_id = imported["case_id"]
    doc_id = imported["results"][0]["document_id"]
    # 该测试用的是自造模拟版式 PDF，明确绑定模拟样本 v1 模板后校对（真实 HIS 版式启用 v2）
    v1 = ctx.repo.find("doc_template", "preset_key = ?", ("TW@v1",))
    ctx.documents.set_doc_type(doc_id, "TW", operator=ctx.operator, template_id=v1["id"])
    status, proof, _ = _json(base, f"/api/cases/{case_id}/proofread", "POST", {})
    assert status == 200 and proof["summary"]["issues"] >= 1

    # 患者组工作区：文书、结论、问题
    status, ws, _ = _json(base, f"/api/cases/{case_id}")
    assert status == 200
    assert ws["case"]["patient_name"] == "网页患者" and len(ws["documents"]) == 1
    assert ws["stats"]["conclusion"] == "不合格" and len(ws["issues"]) >= 1
    doc_id = ws["documents"][0]["id"]
    first_issue = next(i for i in ws["issues"] if i["status"] == "pending")

    # 文书详情：页面/文字块/字段/人工检查/规则执行
    status, detail, _ = _json(base, f"/api/documents/{doc_id}")
    assert status == 200
    assert detail["pages"] and detail["pages"][0]["blocks"] and detail["fields"] and detail["checks"] and detail["runs"]
    assert any(c.get("kind") == "质量评价标准" for c in detail["checks"])
    page_no = detail["pages"][0]["page_index"]
    status, image, headers = _http(base, f"/api/documents/{doc_id}/pages/{page_no}/image")
    assert status == 200 and image[:2] == b"\xff\xd8" and headers.get("Content-Type") == "image/jpeg"

    # 问题处理
    status, payload, _ = _json(base, f"/api/issues/{first_issue['id']}", "PATCH", {"action": "done"})
    assert status == 200 and ctx.repo.get("issue", first_issue["id"])["status"] == "done"
    status, ws2, _ = _json(base, f"/api/cases/{case_id}")
    assert ws2["stats"]["issues"]["done"] == 1

    # 识别文字校正并重跑本地规则
    block = detail["pages"][0]["blocks"][0]
    status, payload, _ = _json(base, f"/api/blocks/{block['id']}", "PATCH", {"text": block["text"] + "（网页校正）"})
    assert status == 200 and payload["document_id"] == doc_id
    saved_block = ctx.repo.get("ocr_block", block["id"])
    assert saved_block["text"].endswith("（网页校正）") and saved_block["corrected_by"] == "本机操作人"

    # 字段校正
    status, detail2, _ = _json(base, f"/api/documents/{doc_id}")
    field_row = next(f for f in detail2["fields"] if f["field_code"] == "adm_T")
    status, payload, _ = _json(base, f"/api/fields/{field_row['id']}", "PATCH", {"raw_text": "36.8"})
    assert status == 200
    status, detail3, _ = _json(base, f"/api/documents/{doc_id}")
    adm = next(f for f in detail3["fields"] if f["field_code"] == "adm_T")
    assert adm["raw_text"] == "36.8" and adm["source"] == "manual"

    # 人工检查登记
    check = next((c for c in detail2["checks"] if c["status"] == "unchecked"), None)
    if check:
        status, payload, _ = _json(base, f"/api/documents/{doc_id}/checks", "POST", {"rule_no": check["rule_no"], "status": "ok"})
        assert status == 200

    # 标记已在 HIS 修改
    status, payload, _ = _json(base, f"/api/documents/{doc_id}/his-modified", "POST", {"done": True})
    assert status == 200 and ctx.repo.get("document", doc_id)["status"] == "handled"

    # 打印预览（含打印按钮）与批量打印
    status, html, _ = _http(base, f"/api/cases/{case_id}/print?kinds=issues,reviews,checks")
    text = html.decode("utf-8")
    assert status == 200 and "打印 / 保存为 PDF" in text and "体温单" in text
    status, html, _ = _http(base, f"/api/print?ids={case_id}")
    assert status == 200 and "打印 / 保存为 PDF" in html.decode("utf-8")

    # 结构化导出 xlsx / json / csv + PDF（PDF 走独立子进程，避免在请求线程调用 Qt）
    for fmt in ("xlsx", "json", "csv"):
        status, exported, headers = _http(base, f"/api/cases/{case_id}/export?fmt={fmt}")
        assert status == 200 and len(exported) > 100, (fmt, exported[:200])
    status, exported, headers = _http(base, f"/api/cases/{case_id}/export?fmt=pdf")
    assert status == 200 and exported[:4] == b"%PDF" and "application/pdf" in headers.get("Content-Type", "")

    # 打印隐私设置
    status, payload, _ = _json(base, "/api/settings", "PATCH", {"show_name": False})
    assert status == 200 and ctx.settings.get("print.show_name") is False

    # 备份、列表与校验
    status, payload, _ = _json(base, "/api/backups", "POST", {})
    assert status == 200 and payload["ok"] is True
    status, payload, _ = _json(base, "/api/backups")
    backups = payload["backups"]
    assert backups and backups[0]["exists"] is True
    status, payload, _ = _json(base, "/api/backups/verify", "POST", {"path": backups[0]["backup_path"]})
    assert status == 200 and payload["ok"] is True

    # 规则台账与模板（只读）
    status, ledger, _ = _json(base, "/api/rules")
    assert status == 200 and len(ledger["types"]) == 94 and len(ledger["rules"]) >= 70
    assert len(ledger["quality_standards"]) == 95 and ledger["quality_standards"][0]["id"] == "QS-01"
    assert ledger["summary"]["quality_standards_by_disposition"]["mapped"] == 19
    status, templates, _ = _json(base, "/api/templates")
    assert status == 200 and len(templates["templates"]) == 22
    assert len([t for t in templates["templates"] if t["status"] == "enabled"]) == 12
    assert all(t["field_count"] > 0 for t in templates["templates"])


@needs_cn_font
def test_web_expected_profile_and_case_create(web):
    base = web["base"]
    status, payload, _ = _json(base, "/api/cases", "POST", {"patient_name": "接口患者", "inpatient_no": "A001", "delivery_mode": "顺产"})
    assert status == 200 and payload["ok"] is True
    case_id = payload["case_id"]
    status, payload, _ = _json(base, f"/api/cases/{case_id}/profile", "POST", {"delivery_mode": "顺产", "fetus_count": 1})
    assert status == 200 and payload["ok"] is True
    status, ws, _ = _json(base, f"/api/cases/{case_id}")
    assert ws["profile"]["delivery_mode"] == "顺产" and ws["profile"]["fetus_count"] == 1
    # 没有文书也可以新增人工问题与作废
    status, payload, _ = _json(base, f"/api/cases/{case_id}/issues", "POST", {"description": "人工发现的问题", "severity": "警告"})
    assert status == 200 and payload["issue_id"]
    status, ws, _ = _json(base, f"/api/cases/{case_id}")
    assert any(i["description"] == "人工发现的问题" and i["source"] == "manual" for i in ws["issues"])
    status, payload, _ = _json(base, f"/api/cases/{case_id}/void", "POST", {})
    assert status == 200
    status, payload, _ = _json(base, f"/api/cases/{case_id}")
    assert status == 404
