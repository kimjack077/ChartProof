"""第二批复核浏览器回归：启动隔离服务，使用合成 PDF、本地模拟模型及模拟签名。"""

import logging
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import pymupdf

from chartproof_v8 import rectification as rc
from chartproof_v8.config import V8Paths
from chartproof_v8.server import V8App, create_server


def seed(app, folder):
    store = app.store
    for collection, key in ((store.skills, "skill-Demo"), (store.knowledge, "KB-Demo")):
        collection.save(key, meta={"name": "示例规则", "title": "示例规则", "enabled": False}, body="旧版细则")
        collection.save(key, meta={"enabled": True}, body="新版细则")
    for i in range(3):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((45, 60), f"护理记录\n姓名：模拟样例 住院号：SIM1234\n08:0{i} 记录内容{i}", fontname="china-s")
            pdf.save(folder / f"test{i}.pdf" if i else app.paths.originals_dir / "demo.pdf")
    cid = store.create_case({"patient_name": "模拟样例", "inpatient_no": "SIM1234"})["id"]
    did = store.add_document(
        cid, title="护理记录", doc_type="HL", original_name="demo.pdf", stored_path="originals/demo.pdf",
        page_count=1, parse_note="", pages=[{"page_index": 1, "text": "08:00 记录内容0", "pipeline": "text_pdf",
                                           "blocks": [{"text": "记录内容0", "bbox": [0.1, 0.2, 0.3, 0.25]}]}],
    )
    run = store.create_audit_run(cid, rule_versions=[{
        "kind": "skill", "id": "skill-Demo", "name": "示例规则", "version": 2, "content": "新版细则 <模拟>",
    }])
    store.replace_findings(cid, run, [
        {"document_id": did, "page": 1, "severity": "低", "title": "匹配样例", "evidence": "记录内容0",
         "evidence_verified": True, "rule_ref": "skill-Demo、其他说明", "reason": "理由"},
        {"document_id": did, "page": 1, "severity": "高", "title": "待核样例", "evidence": "不存在的引文", "reason": "A" * 100},
    ])
    store.finish_audit_run(run, status="ok", pages_included=1, pages_total=1)
    store.create_nurse("王护士")
    cid = store.create_case({"patient_name": "签名样例"})["id"]
    did = store.add_document(cid, title="整改示例", doc_type="TW", original_name="demo.pdf", stored_path="originals/demo.pdf",
                             page_count=1, parse_note="", pages=[{"page_index": 1, "text": "模拟文字", "blocks": []}])
    rows = store.replace_findings(cid, store.create_audit_run(cid), [
        {"document_id": did, "page": 1, "title": name} for name in ("甲乙丙", "丁戊己", rc.UNKNOWN_SIGNER, rc.PENDING_SIGNER)
    ])
    for row in rows:
        store.update_finding_status(row["id"], "accepted")


def signer(paths, store, finding, **kwargs):
    return {"name": finding["title"], "score": 0.92, "source": "row"}


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-followup-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))
        app.client.complete = lambda *args, **kwargs: {"text": '{"findings":[]}', "model": "mock", "usage": {}}
        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            seed(app, folder)
            with patch.object(rc, "resolve_finding_signer", signer), patch.object(rc, "get_page_signers", return_value={"ocr_error": "MockError: <test>"}):
                subprocess.run(["node", str(Path(__file__).with_name("followup.cjs")), f"http://127.0.0.1:{server.server_port}", str(folder)],
                               check=True, timeout=90)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
