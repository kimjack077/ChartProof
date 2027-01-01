"""V8 复测的四个边界场景。独立运行，不加入默认 pytest 集合；仅用临时库、模拟数据和本机服务。"""

import json
import logging
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pymupdf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from chartproof_v8.audit import auto_import_pdf  # noqa: E402
from chartproof_v8.config import V8Paths  # noqa: E402
from chartproof_v8.server import V8App, create_server  # noqa: E402


def request(app, method, url, data=None):
    status, raw, *_ = app.handle(method, url, {}, SimpleNamespace(read_json=lambda: data or {}))
    return status, json.loads(raw)


def check_pdf(app):
    patient, number = "模拟秋竹", "SIM810288"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 70), f"护理记录\n姓名：{patient}   住院号：{number}\n08:30 体温36.5", fontname="china-s")
        data = auto_import_pdf(app.paths, app.store, "HL.pdf", pdf.tobytes())
    cid, did = data["case"]["id"], data["document"]["id"]
    case = app.store.get_case(cid)
    assert case["patient_name"] == patient and case["inpatient_no"] == number
    sent = []

    def fake_post(_provider, messages, **_options):
        sent.append(messages[-1]["content"])
        return '{"findings":[]}', {}

    app.client.providers = lambda: [{"name": "mock", "model": "mock", "key": "mock"}]
    app.client._post_messages = fake_post
    result = []
    for change in (False, True):
        if change:
            assert request(app, "PATCH", f"/api/cases/{cid}", {"patient_name": "模拟更正", "inpatient_no": "SIM771166"})[0] == 200
        for scope, args in (("全量", {}), ("单文书", {"document_id": did})):
            label = f"17 PDF {'更正后' if change else '初始'}{scope}"
            sent.clear()
            status, body = request(app, "POST", f"/api/cases/{cid}/audit", args)
            if status != 200 or not sent:
                result.append((label, False, f"未发出审核请求，请确认是否为主动阻止：{status} {body.get('error', '')}"))
                continue
            assert body["result"]["pages_included"] == 1
            row = app.store.list_llm_calls()[0]
            _, detail = request(app, "GET", f"/api/llm/calls/{row['id']}")
            assert detail["transcript"]["prompt"] == sent[-1]
            enabled = detail["call"]["mask_enabled"]
            flags = {
                "请求及日志含原姓名": patient in "".join(sent[-1].split()),
                "请求及日志含原住院号": number in "".join(sent[-1].split()),
            }
            result.append((label, enabled is True and not any(flags.values()), {"脱敏开关": enabled, **flags}))
    return result


def check_history(app):
    patient, number = "模拟秋竹", "SIM810288"
    sent = []

    def fake_post(_provider, messages, **_options):
        sent.append(messages[-1]["content"])
        return '{"target":"knowledge","title":"模拟","content":"模拟规则"}', {}

    app.client.providers = lambda: [{"name": "mock", "model": "mock", "key": "mock"}]
    app.client._post_messages = fake_post
    assert app.client.settings["mask"] is True
    result = []
    for action in ("不变", "更正身份", "删除病例"):
        cid = app.store.create_case({"patient_name": patient, "inpatient_no": number})["id"]
        fb = app.store.create_feedback({"case_id": cid, "content": f"请核对{patient}的记录，住院号：{number}。"})
        if action == "更正身份":
            assert request(app, "PATCH", f"/api/cases/{cid}", {"patient_name": "模拟更正", "inpatient_no": "SIM771166"})[0] == 200
        if action == "删除病例":
            assert request(app, "DELETE", f"/api/cases/{cid}")[0] == 200
        sent.clear()
        status, body = request(app, "POST", f"/api/feedback/{fb['id']}/draft")
        if status != 200 or not sent:
            result.append((f"17 {action}", False, f"未生成草稿，手工复核是否按设计阻止：{status} {body.get('error', '')}"))
            continue
        row = app.store.list_llm_calls()[0]
        _, detail = request(app, "GET", f"/api/llm/calls/{row['id']}")
        stored = detail["transcript"]["prompt"]
        enabled = detail["call"]["mask_enabled"]
        flags = {
            "请求含原姓名": any(patient in text for text in sent), "请求含原住院号": any(number in text for text in sent),
            "日志含原姓名": patient in stored, "日志含原住院号": number in stored,
        }
        result.append((f"17 {action}", enabled is True and not any(flags.values()), {"脱敏开关": enabled, **flags}))
    app.client.providers = lambda: []
    status, body = request(app, "POST", "/api/feedback/1/draft")
    error = body.get("error", "")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    result.append(("16 设置入口", status >= 400 and "模型日志与设置" in error and "模型日志 →" not in readme,
                   {"未配置模型时提示": error, "README 含旧路径": "模型日志 →" in readme}))
    return result


def check_browser(app):
    store = app.store
    cid = store.create_case({"patient_name": "模拟历史高风险"})["id"]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 70), "模拟定位样本", fontname="china-s")
        pdf.save(app.paths.originals_dir / "sample.pdf")
    did = store.add_document(
        cid, title="护理记录", doc_type="HL", original_name="sample.pdf", stored_path="originals/sample.pdf",
        page_count=1, parse_note="", pages=[{"page_index": 1, "text": "模拟定位样本", "blocks": []}],
    )
    run = store.create_audit_run(cid)
    store.replace_findings(cid, run, [
        {"title": "引文样例", "severity": "低", "document_id": did, "page": 1, "evidence": "模拟定位样本", "evidence_verified": True},
        {"title": "历史严重待确认", "severity": "严重", "document_id": did, "page": 1, "evidence": "另有样本", "evidence_verified": False},
    ])
    store.finish_audit_run(run, status="ok", pages_included=1, pages_total=1)
    server = create_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        raw = subprocess.check_output(
            ["node", str(Path(__file__).with_suffix(".cjs")), f"http://127.0.0.1:{server.server_port}"], timeout=60,
        )
        return json.loads(raw)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-recheck-") as tmp:
        app = V8App(V8Paths(data_dir=Path(tmp) / "data"))
        try:
            results = check_pdf(app) + check_history(app) + check_browser(app)
        finally:
            app.close()
            logging.shutdown()
    for name, ok, evidence in results:
        print("PASS" if ok else "CHECK", name, json.dumps(evidence, ensure_ascii=False))
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
