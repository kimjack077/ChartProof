"""重审沿用结论、文书新旧版本、责任人候选的浏览器回归：隔离服务、合成 PDF、模拟模型与签名。"""

import json
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import pymupdf

from chartproof_v8 import audit
from chartproof_v8 import rectification as rc
from chartproof_v8.config import V8Paths
from chartproof_v8.server import V8App, create_server

ROWS = ["2026-12-20 08:00 胎心110 心慌", "2026-12-20 09:00 胎心140 平稳", "2026-12-20 10:00 胎心150 腹痛"]


def finding(title, evidence, reason):
    return {"severity": "中", "category": "记录缺失", "title": title, "document_title": "待产记录", "page": 1,
            "evidence": evidence, "reason": reason, "suggestion": "核对"}


FIRST = [
    finding("心慌处理后无复评记录", ROWS[0], "08:00 心慌后未见症状缓解复评"),
    finding("腹痛汇报后无转归记录", ROWS[2], "10:00 腹痛后未记录转归"),
    finding("平稳时段记录过简", ROWS[1], "09:00 仅写平稳"),
]
SECOND = [
    finding("心慌处理后缺少复评", ROWS[0], "处理后未记录心慌是否缓解，没有复评"),
    finding("腹痛汇报后缺转归记录", ROWS[2], "腹痛后转归未记录"),
]


def add_doc(app, cid, name):
    path = app.paths.originals_dir / f"{name}.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((45, 60), "待产记录\n" + "\n".join(ROWS), fontname="china-s")
        pdf.save(path)
    return app.store.add_document(
        cid, title="待产记录", doc_type="DC", original_name="待产记录.pdf", stored_path=f"originals/{name}.pdf", page_count=1,
        parse_note=audit.MARKDOWN_FORMAT_MARK, file_hash=name,
        pages=[{"page_index": 1, "text": "\n".join(ROWS), "pipeline": "text_pdf",
                "blocks": [{"text": r, "bbox": [0.1, 0.1 + i * 0.05, 0.6, 0.13 + i * 0.05]} for i, r in enumerate(ROWS)]}],
    )


def main():
    with tempfile.TemporaryDirectory(prefix="chartproof-versions-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))
        answers = [FIRST, SECOND, SECOND, []]
        app.client.complete = lambda *a, **k: {"text": json.dumps({"findings": answers.pop(0)}, ensure_ascii=False), "model": "mock", "usage": {}}
        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        signers = [{"name": "王护士", "score": 0.9, "bbox": [0, 0, 1, 1]}, {"name": "李护士", "score": 0.9, "bbox": [0, 2, 1, 3]}]
        try:
            cid = app.store.create_case({"patient_name": "模拟样例", "inpatient_no": "SIM1", "admission_date": "2026-12-20"})["id"]
            add_doc(app, cid, "v1")
            app.store.add_nurses(["王护士", "李护士"])
            with patch.object(rc, "get_page_signers", return_value={"row_signers": signers, "record_signers": signers, "bottom_signers": []}):
                proc = subprocess.Popen(["node", str(Path(__file__).with_name("versions.cjs")), f"http://127.0.0.1:{server.server_port}", os.environ.get("CHARTPROOF_SHOT_DIR", "")],
                                        stdout=subprocess.PIPE, text=True, encoding="utf-8")
                for line in proc.stdout:
                    print(line, end="", flush=True)
                    if line.strip() == "NEED_V2":  # 模拟 HIS 更正后重新导出并上传
                        add_doc(app, cid, "v2")
                assert proc.wait(timeout=90) == 0
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
