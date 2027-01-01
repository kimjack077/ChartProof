"""V8 四项复核回归：仅使用临时数据库、合成 PDF 及本地模拟模型。"""

import json
import logging
import subprocess
import tempfile
import threading
from pathlib import Path

import pymupdf

from chartproof_v8.config import V8Paths
from chartproof_v8.llm import LlmCancelled
from chartproof_v8.server import V8App, create_server


def seed(app: V8App, folder: Path):
    store = app.store
    store.create_llm_call(case_id=None, call_type="audit", model="old", status="ok", started_at="2026-12-31")
    for suffix in "甲乙":
        cid = store.create_case({"patient_name": f"整改示例{suffix}"})["id"]
        did = store.add_document(
            cid, title="护理记录", doc_type="HL", original_name="模拟.pdf", stored_path="originals/test.pdf",
            page_count=1, parse_note="", pages=[{"page_index": 1, "text": "08:00 体温36.5", "blocks": []}],
        )
        rows = store.replace_findings(cid, store.create_audit_run(cid), [
            {"title": "模拟问题", "document_id": did, "severity": "中", "page": 1, "evidence": "08:00 体温36.5"},
        ])
        store.update_finding_status(rows[0]["id"], "accepted")
        store.create_feedback({"case_id": cid, "content": f"请核对整改示例{suffix}的记录"})
    for index, suffix in enumerate("甲乙丙"):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 60), f"护理记录\n姓名：批量样例{suffix} 住院号：SIM00{index}\n08:00 体温36.6", fontname="china-s")
            pdf.save(folder / f"case{index}.pdf")


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-priority-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))

        def mock_post(_provider, _messages, *, cancel_event=None, **_kwargs):
            if (app.progress or {}).get("batch_total"):
                if cancel_event and cancel_event.wait(25):
                    raise LlmCancelled("审核已取消")
                raise AssertionError("未收到跳过或停止请求")
            return json.dumps({
                "target": "knowledge", "title": "模拟草稿", "content": "## 建议\n核对 <测试> 记录", "tags": ["质控"],
            }, ensure_ascii=False), {}

        app.client.providers = lambda: [{"name": "mock", "model": "mock", "key": "mock"}]
        app.client._post_messages = mock_post
        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            seed(app, folder)
            subprocess.run([
                "node", str(Path(__file__).with_name("priority.cjs")), f"http://127.0.0.1:{server.server_port}", str(folder),
            ], check=True, timeout=100)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
