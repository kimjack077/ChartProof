"""第三轮复审补充的真实浏览器回归：快速切病例、移入高风险卡片、跨窗口排队取消、导入/审核进度。

在临时目录启动 V8，使用模拟模型和合成 PDF，不读取现有病例或真实数据。
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pymupdf

import chartproof_v8.audit as audit_mod
from chartproof_v8.config import V8Paths
from chartproof_v8.llm import LlmCancelled
from chartproof_v8.server import V8App, create_server


def _add_doc(app: V8App, case_id: int, *, title: str = "护理记录", text: str = "08:00 胎心140", doc_type: str = "HL") -> int:
    return app.store.add_document(
        case_id,
        title=title,
        doc_type=doc_type,
        original_name=f"{title}.pdf",
        stored_path="originals/test.pdf",
        page_count=1,
        parse_note="",
        pages=[{"page_index": 1, "text": text, "blocks": [], "pipeline": "text_pdf", "text_layer_status": "ok", "reason": ""}],
    )


def seed(app: V8App, folder: Path) -> dict[str, int]:
    store = app.store
    fast_a = store.create_case({"patient_name": "快速切换甲", "inpatient_no": "FAST-A"})["id"]
    _add_doc(app, fast_a, text="08:00 胎心140")
    fast_b = store.create_case({"patient_name": "快速切换乙", "inpatient_no": "FAST-B"})["id"]
    _add_doc(app, fast_b, text="08:00 胎心150")

    source = store.create_case({"patient_name": "高风险原病例", "inpatient_no": "HIGH-S"})["id"]
    doc_id = _add_doc(app, source, text="08:00 胎心140")
    run_id = store.create_audit_run(source)
    store.finish_audit_run(run_id, status="ok", pages_total=1, pages_included=1)
    store.replace_findings(
        source,
        run_id,
        [{"title": "移入的高风险问题", "category": "临床逻辑", "severity": "高", "document_id": doc_id, "document_title": "护理记录", "page": 1, "evidence": "08:00 胎心140"}],
    )
    target = store.create_case({"patient_name": "高风险移入目标", "inpatient_no": "HIGH-T"})["id"]
    store.move_document(doc_id, target)

    queue_a = store.create_case({"patient_name": "队列甲患者", "inpatient_no": "QUEUE-A"})["id"]
    _add_doc(app, queue_a, text="08:00 体温36.5")
    queue_b = store.create_case({"patient_name": "队列乙患者", "inpatient_no": "QUEUE-B"})["id"]
    _add_doc(app, queue_b, text="08:00 体温36.8")

    for filename, name, number in [("import1.pdf", "导入进度甲", "IMP001"), ("import2.pdf", "导入进度乙", "IMP002")]:
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 60), f"护理记录\n姓名：{name} 住院号：{number}\n08:00 胎心140", fontname="china-s")
            pdf.save(folder / filename)

    return {"fastA": fast_a, "fastB": fast_b, "target": target, "queueA": queue_a, "queueB": queue_b}


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-round3-browser-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))
        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        state = {"queue_blocked": False, "batch_calls": 0}
        original_prepare = audit_mod._prepare_pdf_upload

        def fake_complete(_prompt, *, cancel_event=None, **_kwargs):
            prog = app.progress or {}
            if prog.get("batch_total"):
                # 批量导入后的自动审核：第一例等待用户点击“跳过”，第二例稍慢以便核对进度文案。
                state["batch_calls"] += 1
                if state["batch_calls"] == 1:
                    if cancel_event and cancel_event.wait(8.0):
                        raise LlmCancelled("审核已取消")
                else:
                    time.sleep(1.0)
                return {"text": '{"findings":[]}', "model": "mock", "usage": {}, "call_id": 1}
            if not state["queue_blocked"]:
                # 跨窗口场景中的甲窗口审核：持续等待，验证乙窗口取消排队不会误停甲。
                state["queue_blocked"] = True
                if cancel_event and cancel_event.wait(5.0):
                    raise LlmCancelled("审核已取消")
            return {"text": '{"findings":[]}', "model": "mock", "usage": {}, "call_id": 1}

        def slow_prepare(paths, filename, data):
            if filename == "import2.pdf":
                time.sleep(2.5)
            return original_prepare(paths, filename, data)

        try:
            app.client.complete = fake_complete
            audit_mod._prepare_pdf_upload = slow_prepare
            ids = seed(app, folder)
            subprocess.run(
                [
                    "node",
                    str(Path(__file__).with_name("round3.cjs")),
                    f"http://127.0.0.1:{server.server_port}",
                    str(folder),
                    json.dumps(ids),
                ],
                check=True,
                timeout=90,
            )
        finally:
            audit_mod._prepare_pdf_upload = original_prepare
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
