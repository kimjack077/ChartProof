"""整改文档“未导出 / 已导出 / 全部病例”选项卡、导出自动归类与手动标记浏览器回归。"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from chartproof_v8 import rectification as rc
from chartproof_v8.config import V8Paths
from chartproof_v8.server import V8App, create_server


def _add_case(app: V8App, name: str, inpatient_no: str, bed_no: str, issues: list[tuple[str, str, str]]) -> tuple[int, list[int]]:
    store = app.store
    cid = store.create_case(
        {"patient_name": name, "inpatient_no": inpatient_no, "department": "产科一病区", "bed_no": bed_no}
    )["id"]
    did = store.add_document(
        cid,
        title="待产记录",
        doc_type="DC",
        original_name=f"{name}.pdf",
        stored_path="originals/mock.pdf",
        page_count=1,
        parse_note="",
        pages=[{"page_index": 1, "text": "\n".join(ev for _, ev, _ in issues) or "08:00 胎心140", "blocks": []}],
    )
    if not issues:
        return cid, []
    rid = store.create_audit_run(cid)
    rows = store.replace_findings(
        cid,
        rid,
        [
            {"title": title, "document_id": did, "severity": "中", "page": 1, "category": "记录缺失", "evidence": ev}
            for title, ev, _ in issues
        ],
    )
    fids: list[int] = []
    for row, (_, _, status) in zip(rows, issues, strict=True):
        store.update_finding_status(row["id"], status)
        fids.append(int(row["id"]))
    return cid, fids


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="chartproof-rc-tabs-") as tmp:
        folder = Path(tmp)
        app = V8App(V8Paths(data_dir=folder / "data"))
        nurses = {name: app.store.create_nurse(name)["id"] for name in ("张甲", "李乙")}

        # 病例 1：2 条已确认问题分属两名护士（用于验证单人导出后的“部分已导出”与全部导出后移入“已导出”）
        _c1, f1s = _add_case(
            app,
            "导出样例甲",
            "SIM101",
            "BX01",
            [("胎心记录不连续", "08:00 胎心140", "accepted"), ("未记录宫缩频率", "09:00 宫缩规律", "accepted")],
        )
        app.store.assign_findings_nurse([f1s[0]], nurses["张甲"])
        app.store.assign_findings_nurse([f1s[1]], nurses["李乙"])

        # 病例 2：1 条已确认问题，用于第二批在“未导出”中一键全选导出
        _c2, f2s = _add_case(
            app,
            "导出样例乙",
            "SIM102",
            "BX02",
            [("产后血压未复测", "10:00 血压120/80", "accepted")],
        )
        app.store.assign_findings_nurse([f2s[0]], nurses["张甲"])

        # 病例 3：1 条已确认问题，用于验证手动“标为已导出 / 移回未导出”
        _c3, f3s = _add_case(
            app,
            "导出样例丙",
            "SIM103",
            "BX03",
            [("入室评估缺体温", "11:00 入产房", "accepted")],
        )
        app.store.assign_findings_nurse([f3s[0]], nurses["李乙"])

        # 病例 4：无问题病例（无可导出），只在“全部病例”中可见，不干扰“未导出”列表
        _add_case(app, "无问题样例丁", "SIM104", "BX04", [])

        # 病例 5：仅 1 条待确认问题（用于验证切换问题范围时不向“已导出”残留不可勾选的灰卡）
        _c5, f5s = _add_case(
            app,
            "待确认样例戊",
            "SIM105",
            "BX05",
            [("待确认产后记录缺项", "12:00 产后观察", "pending")],
        )
        app.store.assign_findings_nurse([f5s[0]], nurses["张甲"])

        server = create_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(rc, "get_page_signers", return_value={"row_signers": [], "record_signers": [], "bottom_signers": []}):
                subprocess.run(
                    [
                        "node",
                        str(Path(__file__).with_name("rectification_tabs.cjs")),
                        f"http://127.0.0.1:{server.server_port}",
                        os.environ.get("CHARTPROOF_SHOT_DIR", ""),
                    ],
                    check=True,
                    timeout=90,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.close()
            logging.shutdown()


if __name__ == "__main__":
    main()
