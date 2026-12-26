"""在临时目录启动 V8，使用模拟响应与合成 PDF 运行浏览器回归；不读取现有病例、不调用模型。"""

from __future__ import annotations

import logging
import subprocess
import tempfile
import threading
from pathlib import Path

import pymupdf

from chartproof_v8.audit import run_audit
from chartproof_v8.config import V8Paths
from chartproof_v8.llm import LlmCancelled
from chartproof_v8.server import V8App, create_server


def seed(app: V8App, folder: Path):
    store = app.store
    cid = store.create_case({"patient_name": "部分审核样例"})["id"]
    for title in ("待产记录", "待产记录续表"):
        did = store.add_document(cid, title=title, doc_type="DC", original_name=f"{title}.pdf", stored_path="originals/test.pdf",
                                 page_count=1, parse_note="", pages=[{"page_index": 1, "text": "08:00 胎心140", "blocks": []}])
    run_audit(app.paths, store, app.client, cid, document_id=did)
    case = store.create_case({"patient_name": "整改样例"})
    did = store.add_document(case["id"], title="待产记录", doc_type="DC", original_name="待产记录.pdf", stored_path="originals/test.pdf",
                             page_count=1, parse_note="", pages=[{"page_index": 1, "text": "08:00 胎心140", "blocks": []}])
    rows = store.replace_findings(case["id"], store.create_audit_run(case["id"]), [
        {"title": title, "document_id": did, "severity": "中", "page": 1, "category": "临床逻辑", "evidence": "08:00 胎心140"}
        for title in ("整改项目甲", "整改项目乙")
    ])
    for row in rows:
        store.update_finding_status(row["id"], "accepted")
    for name in ("张甲", "李乙"):
        store.create_nurse(name)
    for index, suffix in enumerate("甲乙丙"):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 60), f"待产记录\n姓名：模拟患者{suffix}\n体温正常", fontname="china-s")
            pdf.save(folder / f"case{index}.pdf")
    return rows[0]["id"]


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-browser-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))
        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def fake_complete(_prompt, *, cancel_event=None, **_kwargs):
                progress = app.progress or {}
                if progress.get("batch_index") in (1, 2):
                    if not cancel_event.wait(20):
                        raise AssertionError("未收到本次跳过请求")
                    raise LlmCancelled("审核已取消")
                return {"text": '{"findings":[]}', "model": "mock", "usage": {}, "call_id": 1}

            app.client.complete = fake_complete
            fid = seed(app, folder)
            subprocess.run(["node", str(Path(__file__).with_name("workflow.cjs")), f"http://127.0.0.1:{server.server_port}", str(folder), str(fid)], check=True, timeout=90)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
